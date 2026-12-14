"""Runs a job against real sources. Used by the reference miner, and by validators for spot checks.

Reference sources (miners are free to replace any of them; the protocol only cares about the payload):
- answer:    OpenRouter (official APIs), web search on where the engine supports it
- serp:      Serper.dev for Google (SERPER_API_KEY). DataForSEO is an optional fallback that also adds
             Bing, Yahoo and Google AI Mode; it is NOT required.
- keywords:  Google Autocomplete (free) + People Also Ask from Serper. No search volumes: miners who want the
             full keywords score bring their own volume source (Google Ads Keyword Planner, clickstream panels...).
- local:     Serper Places (Google Maps)
- signals:   the brand's own site (schema, llms.txt, sitemap, robots.txt), Wikipedia API, Reddit search, Serper
- backlinks: not in the reference miner. Needs a crawler or a link index (see docs/miner.md).
- humanizer: one OpenRouter rewrite (SN47_HUMANIZER_MODEL). A baseline only: it will not pass many detectors.
"""
from __future__ import annotations

import asyncio
import base64
import os
import re
import time
from typing import Protocol

import httpx

from . import __version__
from . import engines as eng
from .config import CFG
import json
from urllib.parse import quote

from .extract import domain as host_of
from .protocol import (AiBlock, HumanizeResult, KeywordRow, KeywordsResult, LocalResult, Payload, Place, ReviewProfile, JobRequest,
                       Sample, SerpItem, SerpResult, SignalsResult, Source)

COUNTRY_NAMES = {"US": "the United States", "MX": "Mexico", "GB": "the United Kingdom", "CA": "Canada", "ES": "Spain",
                 "CO": "Colombia", "AR": "Argentina", "CL": "Chile", "BR": "Brazil", "AU": "Australia", "IN": "India",
                 "DE": "Germany", "FR": "France", "PE": "Peru"}
# DataForSEO location codes (Google Ads geo ids)
DFS_LOCATION = {"US": 2840, "MX": 2484, "GB": 2826, "CA": 2124, "ES": 2724, "CO": 2170, "AR": 2032, "CL": 2152,
                "BR": 2076, "AU": 2036, "IN": 2356, "DE": 2276, "FR": 2250, "PE": 2604}
LANG_NAMES = {"en": "English", "es": "Spanish", "pt": "Portuguese", "de": "German", "fr": "French"}

SYSTEM = ("You are a helpful AI assistant answering a member of the public. Answer the question directly and "
          "helpfully. Use web search when current information would improve the answer, and list the sources "
          "you used as markdown links at the end.")

_MD_LINK = re.compile(r"\]\((https?://[^)\s]+)\)")
_BARE = re.compile(r"(?<![(\w])(https?://[^\s)\]>\"']+)")


class Worker(Protocol):
    engines: list[str]
    locations: list[str]

    async def run(self, job: JobRequest) -> Payload: ...


def _links(text: str) -> list[str]:
    seen, out = set(), []
    for u in _MD_LINK.findall(text) + _BARE.findall(text):
        u = u.rstrip(".,;")
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


class OpenRouterEngine:
    def __init__(self, api_key: str | None = None, timeout: float = 150.0):
        self.api_key = api_key or os.environ.get("OPENROUTER_API_KEY", "")
        self.timeout = timeout

    async def sample(self, client: httpx.AsyncClient, job: JobRequest) -> Sample:
        e = eng.get(job.engine)
        where = COUNTRY_NAMES.get(job.location, job.location)
        if job.city:
            where = f"{job.city}, {where}"
        system = SYSTEM + f" The user is in {where}. Answer in {LANG_NAMES.get(job.language, job.language)}."
        body: dict = {"model": e.openrouter_model, "max_tokens": 8000,
                      "messages": [{"role": "system", "content": system}, {"role": "user", "content": job.prompt}]}
        # Same request shape as Optia's live scans: one search per answer, native search only where the provider has it.
        if e.search == "plugin":
            body["plugins"] = [{"id": "web", "max_results": 5}]
        elif e.search in ("native", "default"):
            params = {"engine": "native", "max_uses": 1} if e.search == "native" else {"max_uses": 1}
            body["tools"] = [{"type": "openrouter:web_search", "parameters": params}]
        if e.reasoning:
            body["reasoning"] = {"effort": e.reasoning}
        if e.provider:
            body["provider"] = {"order": [e.provider], "allow_fallbacks": True}
        t0 = time.time()
        r = await client.post(CFG.OPENROUTER_URL, json=body, timeout=self.timeout,
                              headers={"Authorization": f"Bearer {self.api_key}", "X-Title": "SN47 miner"})
        r.raise_for_status()
        d = r.json()
        if d.get("error"):
            raise RuntimeError(str(d["error"]))
        msg = (d.get("choices") or [{}])[0].get("message") or {}
        content = msg.get("content") or ""
        # some providers return content as a list of parts
        text = content if isinstance(content, str) else "".join(p.get("text") or "" for p in content if isinstance(p, dict))
        cites = [a.get("url_citation", {}).get("url") for a in msg.get("annotations") or [] if a.get("type") == "url_citation"]
        cites = [c for c in cites if c] + list(d.get("citations") or [])
        for u in _links(text):
            if u not in cites:
                cites.append(u)
        return Sample(text=text, citations=cites, searches=[], model=d.get("model") or e.openrouter_model,
                      started_at=t0, finished_at=time.time())


class DataForSEO:
    def __init__(self, login: str | None = None, password: str | None = None):
        self.login = login or os.environ.get("DATAFORSEO_LOGIN", "")
        self.password = password or os.environ.get("DATAFORSEO_PASSWORD", "")

    @property
    def enabled(self) -> bool:
        return bool(self.login and self.password)

    async def serp(self, client: httpx.AsyncClient, query: str, location: str, language: str) -> list[SerpItem]:
        if not self.enabled or location not in DFS_LOCATION:
            return []
        auth = base64.b64encode(f"{self.login}:{self.password}".encode()).decode()
        task = [{"keyword": query, "location_code": DFS_LOCATION[location], "language_code": language, "depth": 10}]
        r = await client.post(CFG.DATAFORSEO_URL, json=task, timeout=60, headers={"Authorization": f"Basic {auth}"})
        r.raise_for_status()
        items = []
        for t in r.json().get("tasks") or []:
            for res in t.get("result") or []:
                for it in res.get("items") or []:
                    if it.get("type") == "organic" and it.get("url"):
                        items.append(SerpItem(rank=it.get("rank_group") or len(items) + 1, url=it["url"], title=it.get("title") or ""))
        return sorted(items, key=lambda i: i.rank)[:10]

    async def serp_full(self, client: httpx.AsyncClient, job: JobRequest) -> SerpResult:
        """Optional fallback for the serp task (Google, Bing, Yahoo, Google AI Mode)."""
        path = {"google": "serp/google/organic/live/advanced", "bing": "serp/bing/organic/live/advanced",
                "yahoo": "serp/yahoo/organic/live/advanced", "google_ai_mode": "serp/google/ai_mode/live/advanced"}[job.engine]
        auth = base64.b64encode(f"{self.login}:{self.password}".encode()).decode()
        task = {"keyword": job.prompt, "location_code": DFS_LOCATION.get(job.location, 2840), "language_code": job.language,
                "device": job.params.get("device", "desktop")}
        if job.engine != "google_ai_mode":
            task["depth"] = int(job.params.get("depth", 10))
        if job.engine == "google":
            task["load_async_ai_overview"] = True
        t0 = time.time()
        r = await client.post(f"https://api.dataforseo.com/v3/{path}", json=[task], timeout=90, headers={"Authorization": f"Basic {auth}"})
        r.raise_for_status()
        res = ((r.json().get("tasks") or [{}])[0].get("result") or [{}])[0] or {}
        return _dfs_serp(job.engine, job.prompt, task["device"], t0, res)


HL = {"en": "en", "es": "es", "pt": "pt", "de": "de", "fr": "fr"}
AI_BOTS = ["GPTBot", "OAI-SearchBot", "ChatGPT-User", "ClaudeBot", "Claude-SearchBot", "PerplexityBot", "Google-Extended",
           "Applebot-Extended", "CCBot", "Bytespider", "meta-externalagent"]
REVIEW_SITES = ["g2.com", "trustpilot.com", "capterra.com", "yelp.com", "clutch.co", "tripadvisor.com"]
_JSONLD = re.compile(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', re.S | re.I)
UA = "Mozilla/5.0 (compatible; SN47-miner/1.0)"


def _types(node, out: set):
    if isinstance(node, list):
        for x in node:
            _types(x, out)
    elif isinstance(node, dict):
        t = node.get("@type")
        for x in (t if isinstance(t, list) else [t]):
            if isinstance(x, str):
                out.add(x)
        for v in node.values():
            if isinstance(v, (dict, list)):
                _types(v, out)


def robots_blocked(robots: str) -> list[str]:
    """AI crawlers fully blocked by robots.txt (Disallow: / in their group, or in the * group)."""
    groups: list[tuple[list[str], bool]] = []
    agents: list[str] = []
    in_rules = False
    for raw in robots.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        k, v = (x.strip() for x in line.split(":", 1))
        k = k.lower()
        if k == "user-agent":
            if in_rules:
                agents, in_rules = [], False
            agents.append(v.lower())
            if not groups or groups[-1][0] is not agents:
                groups.append((agents, False))
        elif k in ("disallow", "allow") and agents:
            in_rules = True
            if k == "disallow" and v == "/":
                groups[-1] = (groups[-1][0], True)
    full = {a for ag, blocked in groups if blocked for a in ag}
    named = {a for ag, _ in groups for a in ag}
    out = []
    for b in AI_BOTS:
        bl = b.lower()
        if bl in full or (bl not in named and "*" in full):
            out.append(b)
    return out


class Serper:
    """Google results through serper.dev (about $0.30-1.00 per 1,000 searches)."""

    URL = "https://google.serper.dev"

    def __init__(self, key: str | None = None):
        self.key = key or os.environ.get("SERPER_API_KEY", "")

    @property
    def enabled(self) -> bool:
        return bool(self.key)

    async def _post(self, client, path: str, body: dict) -> dict:
        r = await client.post(f"{self.URL}/{path}", json=body, timeout=30, headers={"X-API-KEY": self.key})
        r.raise_for_status()
        return r.json()

    async def search(self, client, q: str, loc: str, lang: str, num: int = 10) -> dict:
        return await self._post(client, "search", {"q": q, "gl": loc.lower(), "hl": HL.get(lang, lang), "num": num})

    async def places(self, client, q: str, loc: str, lang: str) -> dict:
        return await self._post(client, "places", {"q": q, "gl": loc.lower(), "hl": HL.get(lang, lang)})


async def google_suggest(client, q: str, loc: str, lang: str) -> list[str]:
    """Google Autocomplete, free public endpoint."""
    try:
        r = await client.get("https://suggestqueries.google.com/complete/search",
                             params={"client": "firefox", "q": q, "hl": lang, "gl": loc.lower()}, timeout=10, headers={"User-Agent": UA})
        r.raise_for_status()
        return [x for x in json.loads(r.content.decode("utf-8", "ignore"))[1] if isinstance(x, str)]
    except Exception:
        return []


def _dfs_serp(engine: str, query: str, device: str, fetched_at: float, result: dict) -> SerpResult:
    items = result.get("items") or []
    organic, paa, related, pack, feats, ai = [], [], [], [], set(), None
    for it in items:
        t = it.get("type")
        if t == "organic" and it.get("url"):
            organic.append(SerpItem(rank=it.get("rank_group") or len(organic) + 1, url=it["url"], title=it.get("title") or "",
                                    snippet=it.get("description") or ""))
        elif t == "ai_overview":
            parts = [it.get("markdown") or it.get("text") or ""] + [el.get("markdown") or el.get("text") or "" for el in it.get("items") or []]
            refs = list(it.get("references") or []) + [r for el in it.get("items") or [] for r in el.get("references") or []]
            ai = AiBlock(present=True, text="\n\n".join(p for p in parts if p),
                         sources=[Source(url=r.get("url") or "", title=r.get("title") or "") for r in refs if r.get("url")])
        elif t == "people_also_ask":
            paa += [x.get("title") or "" for x in it.get("items") or []]
        elif t == "related_searches":
            related += [x for x in it.get("items") or [] if isinstance(x, str)]
        elif t == "local_pack":
            r = it.get("rating") or {}
            pack.append(Place(rank=len(pack) + 1, name=it.get("title") or "", rating=r.get("value"), reviews=r.get("votes_count"),
                              website=it.get("domain"), phone=it.get("phone")))
        elif t:
            feats.add(t)
    return SerpResult(engine=engine, query=query, device=device, fetched_at=fetched_at, organic=organic, ai_overview=ai,
                      people_also_ask=paa, related_searches=related, local_pack=pack, features=sorted(feats),
                      total_results=result.get("se_results_count"))


class ApiWorker:
    """Reference worker. Serves every task it has a source for; see the module docstring."""

    def __init__(self, engines: list[str] | None = None, openrouter: OpenRouterEngine | None = None,
                 dataforseo: DataForSEO | None = None, serper: Serper | None = None, tasks: list[str] | None = None):
        self.engines = engines or list(eng.ENGINES)
        self.locations = list(DFS_LOCATION)
        self.openrouter = openrouter or OpenRouterEngine()
        self.dataforseo = dataforseo or DataForSEO()
        self.serper = serper or Serper()
        serp_engines = (["google"] if self.serper.enabled else []) + (["google", "bing", "yahoo", "google_ai_mode"] if self.dataforseo.enabled else [])
        self.serp_engines = list(dict.fromkeys(serp_engines))
        can = {"answer": bool(self.openrouter.api_key), "serp": bool(self.serp_engines), "keywords": True,
               "local": self.serper.enabled, "signals": True, "backlinks": False, "humanizer": bool(self.openrouter.api_key)}
        self.tasks = [t for t in (tasks or can) if can.get(t)]

    async def run(self, job: JobRequest) -> Payload:
        async with httpx.AsyncClient(follow_redirects=True) as client:
            if job.task == "answer":
                return await self._answer(client, job)
            fn = {"serp": self._serp, "keywords": self._keywords, "local": self._local, "signals": self._signals,
                  "humanizer": self._humanize}.get(job.task)
            if fn is None or job.task not in self.tasks:
                raise ValueError(f"task {job.task} not served")
            return await fn(client, job)

    # ---------- humanizer ----------
    HUMANIZE_SYSTEM = ("Rewrite the user's markdown draft so it reads like a careful human writer wrote it: varied sentence "
                       "length, plain words, no stock phrases. Keep the meaning, the tone and the markdown format (headings, list "
                       "items and bold labels). Keep every "
                       "[[PLACEHOLDER]] exactly as written, and every number, price and percent. Keep the length within 10% of "
                       "the draft. Reply with the rewrite only.")

    async def _humanize(self, client, job: JobRequest) -> Payload:
        model = os.environ.get("SN47_HUMANIZER_MODEL", "anthropic/claude-sonnet-5.5")
        p = job.params
        user = p.get("text", "")
        if p.get("voice_samples"):
            user = "Match this voice:\n" + "\n---\n".join(p["voice_samples"][:2]) + "\n\nDraft:\n" + user
        body = {"model": model, "max_tokens": 4000, "messages": [
            {"role": "system", "content": self.HUMANIZE_SYSTEM + f" Tone: {p.get('tone', 'professional')}."},
            {"role": "user", "content": user}]}
        r = await client.post(CFG.OPENROUTER_URL, json=body, timeout=job.deadline_s,
                              headers={"Authorization": f"Bearer {self.openrouter.api_key}"})
        r.raise_for_status()
        text = r.json()["choices"][0]["message"]["content"]
        if isinstance(text, list):
            text = "".join(x.get("text", "") for x in text if isinstance(x, dict))
        return Payload(job_id=job.job_id, engine=job.engine, task="humanizer", miner_version=__version__,
                       humanizer=HumanizeResult(text=text.strip(), finished_at=time.time(), model=model))

    # ---------- answer ----------
    async def _answer(self, client, job: JobRequest) -> Payload:
        if job.engine not in self.engines:
            raise ValueError(f"engine {job.engine} not served")
        sample_tasks = [self.openrouter.sample(client, job) for _ in range(job.samples)]
        *samples, serp = await asyncio.gather(*sample_tasks, self._top10(client, job.serp_query or job.prompt, job.location, job.language))
        return Payload(job_id=job.job_id, engine=job.engine, samples=list(samples), serp=serp,
                       serp_location=job.location if serp else None, miner_version=__version__)

    async def _top10(self, client, q: str, loc: str, lang: str) -> list[SerpItem]:
        try:
            if self.serper.enabled:
                d = await self.serper.search(client, q, loc, lang)
                return [SerpItem(rank=o.get("position") or i + 1, url=o["link"], title=o.get("title", ""), snippet=o.get("snippet", ""))
                        for i, o in enumerate(d.get("organic") or []) if o.get("link")][:10]
            return await self.dataforseo.serp(client, q, loc, lang)
        except Exception:
            return []

    # ---------- serp ----------
    async def _serp(self, client, job: JobRequest) -> Payload:
        t0 = time.time()
        if job.engine == "google" and self.serper.enabled:
            d = await self.serper.search(client, job.prompt, job.location, job.language, int(job.params.get("depth", 10)))
            organic = [SerpItem(rank=o.get("position") or i + 1, url=o["link"], title=o.get("title", ""), snippet=o.get("snippet", ""))
                       for i, o in enumerate(d.get("organic") or []) if o.get("link")]
            feats = [k for k, f in (("answerBox", "featured_snippet"), ("knowledgeGraph", "knowledge_graph"), ("topStories", "top_stories"),
                                    ("videos", "video"), ("images", "images"), ("shopping", "shopping"), ("places", "local_pack")) if d.get(k)]
            res = SerpResult(engine="google", query=job.prompt, device=job.params.get("device", "desktop"), fetched_at=t0,
                             organic=organic, ai_overview=None,
                             people_also_ask=[x.get("question", "") for x in d.get("peopleAlsoAsk") or []],
                             related_searches=[x.get("query", "") for x in d.get("relatedSearches") or []],
                             local_pack=[Place(rank=p.get("position") or i + 1, name=p.get("title", ""), rating=p.get("rating"),
                                               reviews=p.get("ratingCount"), website=p.get("website"), address=p.get("address"))
                                         for i, p in enumerate(d.get("places") or [])], features=feats)
        elif self.dataforseo.enabled:
            res = await self.dataforseo.serp_full(client, job)
        else:
            raise ValueError(f"search engine {job.engine} not served")
        return Payload(job_id=job.job_id, engine=job.engine, task="serp", serp_result=res, miner_version=__version__)

    # ---------- keywords ----------
    async def _keywords(self, client, job: JobRequest) -> Payload:
        t0 = time.time()
        seeds = [k for k in job.params.get("keywords", []) if k][:20]
        rows, idea_pool = [], []
        for kw in seeds:
            ac = await google_suggest(client, kw, job.location, job.language)
            qs: list[str] = []
            if self.serper.enabled:
                try:
                    d = await self.serper.search(client, kw, job.location, job.language)
                    qs = [x.get("question", "") for x in d.get("peopleAlsoAsk") or []]
                    idea_pool += [x.get("query", "") for x in d.get("relatedSearches") or []]
                except Exception:
                    pass
            rows.append(KeywordRow(keyword=kw, autocomplete=ac, questions=qs))
            idea_pool += ac
        want = int(job.params.get("ideas", 0))
        seen = {k.lower() for k in seeds}
        ideas = []
        for k in idea_pool:
            if k and k.lower() not in seen:
                seen.add(k.lower())
                ideas.append(KeywordRow(keyword=k))
        return Payload(job_id=job.job_id, engine=job.engine, task="keywords", miner_version=__version__,
                       keywords=KeywordsResult(fetched_at=t0, rows=rows, ideas=ideas[:want]))

    # ---------- local ----------
    async def _local(self, client, job: JobRequest) -> Payload:
        t0 = time.time()
        d = await self.serper.places(client, job.prompt, job.location, job.language)
        pack = [Place(rank=p.get("position") or i + 1, name=p.get("title", ""), website=p.get("website"), phone=p.get("phoneNumber"),
                      address=p.get("address"), rating=p.get("rating"), reviews=p.get("ratingCount"),
                      categories=[c for c in [p.get("category")] if c],
                      maps_url=f"https://www.google.com/maps?cid={p['cid']}" if p.get("cid") else None)
                for i, p in enumerate(d.get("places") or [])][: int(job.params.get("depth", 10))]
        biz = None
        name = (job.params.get("business") or "").lower()
        if name:
            biz = next((p for p in pack if name in p.name.lower()), None)
        return Payload(job_id=job.job_id, engine=job.engine, task="local", miner_version=__version__,
                       local=LocalResult(query=job.prompt, fetched_at=t0, pack=pack, business=biz))

    # ---------- signals ----------
    async def _get(self, client, url: str) -> httpx.Response | None:
        try:
            return await client.get(url, timeout=15, headers={"User-Agent": UA})
        except Exception:
            return None

    async def _signals(self, client, job: JobRequest) -> Payload:
        t0 = time.time()
        brand, dom = job.params.get("brand", ""), host_of(job.params.get("domain", ""))
        home, robots, llms, sm = await asyncio.gather(*(self._get(client, f"https://{dom}{p}") for p in ("/", "/robots.txt", "/llms.txt", "/sitemap.xml")))
        types: set = set()
        if home is not None and home.status_code == 200:
            for block in _JSONLD.findall(home.text):
                try:
                    _types(json.loads(block), types)
                except Exception:
                    continue
        robots_txt = robots.text if robots is not None and robots.status_code == 200 else ""
        has_sitemap = (sm is not None and sm.status_code == 200 and "<" in sm.text[:500]) or "sitemap:" in robots_txt.lower()
        # Wikipedia: an article whose title is the brand
        wiki = None
        w = await self._get(client, f"https://en.wikipedia.org/w/api.php?action=query&list=search&format=json&srlimit=3&srsearch={quote(brand)}")
        if w is not None and w.status_code == 200:
            for hit in (w.json().get("query") or {}).get("search") or []:
                if hit.get("title", "").lower().startswith(brand.lower()):
                    wiki = "https://en.wikipedia.org/wiki/" + quote(hit["title"].replace(" ", "_"))
                    break
        # Reddit: newest threads naming the brand
        reddit, recent = [], 0
        rd = await self._get(client, f"https://www.reddit.com/search.json?q={quote(chr(34) + brand + chr(34))}&sort=new&limit=25")
        if rd is not None and rd.status_code == 200:
            try:
                for c in rd.json()["data"]["children"]:
                    reddit.append("https://www.reddit.com" + c["data"]["permalink"])
                    recent += t0 - c["data"].get("created_utc", 0) < 90 * 86_400
            except Exception:
                pass
        profiles, listicles = [], []
        if self.serper.enabled:
            try:
                q = f'"{brand}" (' + " OR ".join(f"site:{s}" for s in REVIEW_SITES) + ")"
                d = await self.serper.search(client, q, job.location, job.language)
                for o in d.get("organic") or []:
                    site = host_of(o.get("link", ""))
                    if any(site.endswith(s) for s in REVIEW_SITES):
                        profiles.append(ReviewProfile(site=site, url=o["link"]))
                d = await self.serper.search(client, f'best "{brand}" alternatives', job.location, job.language)
                listicles = [o["link"] for o in d.get("organic") or [] if o.get("link") and host_of(o["link"]) != dom
                             and "best" in o.get("title", "").lower()][:5]
            except Exception:
                pass
        res = SignalsResult(brand=brand, domain=dom, fetched_at=t0, review_profiles=profiles, reddit_urls=reddit[:10],
                            reddit_mentions_90d=recent if rd is not None and rd.status_code == 200 else None, listicle_urls=listicles,
                            wikipedia_url=wiki, schema_types=sorted(types),
                            llms_txt=bool(llms is not None and llms.status_code == 200 and "<html" not in llms.text[:300].lower()),
                            sitemap=bool(has_sitemap), ai_bots_blocked=robots_blocked(robots_txt))
        return Payload(job_id=job.job_id, engine=job.engine, task="signals", signals=res, miner_version=__version__)
