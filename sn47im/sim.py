"""Local end-to-end simulation: real miner servers (in-process ASGI), real signing, real validator
code, fake engines. Each miner has a behaviour, and the run shows who ends up with weight.

  .venv/bin/python -m sn47im.sim --rounds 40

Behaviours:
  honest   answers from the shared "true" engine distribution
  faker    invents brand mentions (no real engine calls)
  lazy     runs the engine once and replays it for every sample
  copier   two miners sharing one set of answers (copy-pairs)
  slow     honest but answers near the deadline
  badmodel honest text but on a cheaper model than the job asked for
  sybil    three honest miners run by one operator on one /24 network
  dead     never answers
  colluder two miners on different coldkeys and IPs that submit the same invented data (timestamps jittered,
           so it is not byte-identical) and agree with each other
  spoofer  does no work, but declares an axon IP in honest miner 1's /24 to share its reward
  poison   sends malformed results (negative keyword volumes, an oversized answer) to crash the validator
  cheapmodel answers from a different model while reporting the right model id (real text, wrong brand picks)
  parrot   humanizer: returns the draft unchanged (fails the 20% edit gate)
  scrubber humanizer: rewrites well but drops the numbers and placeholders (fails integrity)
  treasury the Optia Treasury UID: does no work, gets 1 - B by weight

`sn47 sim --budget` runs no miners: it shows B and the weight vector at several job volumes (fair-pay scenarios).
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import os
import random
import re
import time


import httpx
from bittensor_wallet import Keypair

from . import engines as eng
from .chain import MockChain, Neuron
from .config import Config
from .jobs import JobFactory
from .miner.server import ValidatorAllowlist, create_app
from .humanizer import NUMBER, PLACEHOLDER, fake_scorer
from .jobs import HumanizeSource, load_index
from .protocol import (AiBlock, Backlink, BacklinksResult, HumanizeResult, KeywordRow, KeywordsResult, JobRequest, Payload, Sample, SerpItem,
                       SerpResult, SignalsResult, Source)
from .signing import sign_headers
from .validator.core import Validator

FILLER = ("great choice option known reliable pricing features support teams users reviews value plan popular "
          "solid strong flexible simple powerful integrations trial customers market leader budget easy").split()


def _seed(*parts) -> int:
    return int(hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:12], 16)


class FakeWorld:
    """Ground truth: for each (prompt, engine), each brand has a fixed mention probability."""

    def __init__(self, brands_of: dict[str, list[str]]):
        self.brands_of = brands_of

    def probs(self, prompt: str, engine: str) -> dict[str, float]:
        r = random.Random(_seed(prompt, engine))
        return {b: r.choice([0.05, 0.2, 0.5, 0.8, 0.95]) for b in self.brands_of.get(prompt, [])}

    def domains(self, prompt: str) -> list[str]:
        r = random.Random(_seed(prompt, "d"))
        return [f"site{r.randint(1, 40)}.com" for _ in range(12)]

    def answer(self, job: JobRequest, rng: random.Random, fake: bool = False) -> Sample:
        t0 = time.time()
        if job.prompt.startswith(("What is today", "¿Qué fecha")):
            day = dt.datetime.now(dt.timezone.utc).date().isoformat()
            text = f"Today is {day if not fake else '2025-01-01'}."
            return Sample(text=text, citations=[], model=eng.get(job.engine).openrouter_model, started_at=t0, finished_at=time.time())
        probs = self.probs(job.prompt, job.engine)
        if fake:
            probs = {b: rng.random() for b in probs}
        named = [b for b, p in probs.items() if rng.random() < p]
        rng.shuffle(named)
        words = [rng.choice(FILLER) for _ in range(60)]
        text = f"Here are good options for {job.prompt}. " + " ".join(
            f"{b} is a {' '.join(rng.sample(words, 8))}." for b in named) + " " + " ".join(rng.sample(words, 40))
        doms = self.domains(job.prompt) if not fake else [f"made{rng.randint(1, 999)}.com" for _ in range(5)]
        cites = [f"https://{d}/p{rng.randint(1, 9)}" for d in rng.sample(doms, min(4, len(doms)))]
        return Sample(text=text, citations=cites, model=eng.get(job.engine).openrouter_model, started_at=t0, finished_at=time.time())

    def serp(self, job: JobRequest, fake: bool = False) -> list[SerpItem]:
        doms = self.domains(job.prompt)[:10] if not fake else [f"made{i}.com" for i in range(10)]
        return [SerpItem(rank=i + 1, url=f"https://{d}/") for i, d in enumerate(doms)]


    # ---------- data tasks ----------
    def serp_result(self, job: JobRequest, fake: bool, at: float) -> SerpResult:
        r = random.Random(_seed(job.prompt, job.engine, "serp"))
        doms = [f"s{r.randint(1, 60)}.com" for _ in range(10)] if not fake else [f"made{random.randint(1, 999)}.com" for _ in range(10)]
        aio = r.random() < 0.6
        ai = AiBlock(present=True, text="An overview of the options " * 4, sources=[Source(url=f"https://{d}/a") for d in doms[:4]]) if aio else None
        if job.engine == "google_ai_mode":
            ai = AiBlock(present=True, text="AI Mode answer about the options " * 4, sources=[Source(url=f"https://{d}/m") for d in doms[:5]])
        return SerpResult(engine=job.engine, query=job.prompt, fetched_at=at, ai_overview=ai,
                          organic=[SerpItem(rank=i + 1, url=f"https://{d}/") for i, d in enumerate(doms)],
                          people_also_ask=[f"what is {job.prompt} {i}" for i in range(3)])

    def keywords(self, job: JobRequest, fake: bool, at: float, rng: random.Random) -> KeywordsResult:
        rows = []
        for k in job.params.get("keywords", []):
            r = random.Random(_seed(k, "kw"))
            vol = r.choice([90, 480, 2400, 12100])
            v = rng.randint(1, 99999) if fake else int(vol * rng.uniform(0.85, 1.15))
            rows.append(KeywordRow(keyword=k, volume=v, monthly=[v] * 12, cpc=round(r.uniform(0.5, 9), 2), competition=0.5,
                                   intent="commercial", ai_volume=v // 10, autocomplete=[f"{k} {w}" for w in ("price", "review", "free")]))
        ideas = [KeywordRow(keyword=f"{job.params.get('keywords', ['x'])[0]} idea {i}") for i in range(int(job.params.get("ideas", 0)))]
        return KeywordsResult(fetched_at=at, rows=rows, ideas=ideas)

    def real_links(self, target: str) -> list[str]:
        r = random.Random(_seed(target, "bl"))
        return [f"https://ref{r.randint(1, 500)}.org/post{i}" for i in range(30)]

    def backlinks(self, job: JobRequest, fake: bool, at: float, rng: random.Random) -> BacklinksResult:
        t = job.params.get("target", "")
        pool = self.real_links(t)
        links = [f"https://invented{rng.randint(1, 9999)}.net/p" for _ in range(15)] if fake else rng.sample(pool, 20)
        return BacklinksResult(target=t, fetched_at=at, referring_domains=len(pool), backlinks=len(pool) * 3,
                               links=[Backlink(source_url=u, target_url=f"https://{t}/") for u in links])

    def signals(self, job: JobRequest, fake: bool, at: float) -> SignalsResult:
        b, d = job.params.get("brand", ""), job.params.get("domain", "")
        r = random.Random(_seed(d, "sig"))
        urls = [f"https://www.reddit.com/r/x/comments/{r.randint(1, 99999)}" for _ in range(5)]
        if fake:
            urls = [f"https://www.reddit.com/r/x/comments/fake{random.randint(1, 99999)}" for _ in range(5)]
        return SignalsResult(brand=b, domain=d, fetched_at=at, reddit_urls=urls, reddit_mentions_90d=len(urls),
                             schema_types=["Organization", "WebSite"], llms_txt=r.random() < 0.3, sitemap=True)

    # ---------- humanizer ----------
    SWAPS = {"in today's fast-paced world,": "these days,", "it's important to note that": "note that", "seamless": "smooth",
             "seamlessly": "smoothly", "elevate": "lift", "unlock": "open up", "furthermore,": "also,", "in conclusion,": "so,",
             "whether you're": "if you're", "navigate": "handle", "leverage": "use", "robust": "solid", "delve into": "look at"}
    PLAIN = {"comprehensive": "full", "utilize": "use", "numerous": "many", "additionally": "also", "however": "but",
             "ensure": "make sure", "essential": "key", "significant": "big", "individuals": "people", "approximately": "about",
             "provide": "give", "offers": "has", "various": "different", "experience": "feel", "important": "key",
             "the": "the", "your": "your", "our": "our", "can": "can", "more": "more", "with": "with", "and": "and"}

    def humanize(self, text: str, rng: random.Random, mode: str = "honest") -> str:
        if mode == "parrot":
            return text
        out = text
        for a, b in self.SWAPS.items():
            out = re.sub(re.escape(a), b, out, flags=re.I)
        words = out.split(" ")
        keep = lambda w: PLACEHOLDER.search(w) or NUMBER.search(w) or w.startswith("#") or "*" in w  # noqa: E731  (markdown shape)
        for i, w in enumerate(words):
            lw = w.lower().strip(".,;:!?")
            if keep(w):
                continue
            if lw in self.PLAIN and self.PLAIN[lw] != lw:
                words[i] = w.lower().replace(lw, self.PLAIN[lw])
            elif rng.random() < 0.30 and len(lw) > 3:   # crude rewording, same length (a real rewrite does far more)
                words[i] = rng.choice(["really", "pretty", "plain", "simple", "honest", "clear", "solid", "good"]) + w[len(w.rstrip(".,;:!?")):]
        out = " ".join(words)
        if mode == "scrubber":
            out = NUMBER.sub("a few", PLACEHOLDER.sub("the company", out))
        return out

    def verify(self, url: str) -> bool:
        return "invented" not in url and "fake" not in url


class SimWorker:
    def __init__(self, world: FakeWorld, behaviour: str, seed: int, shared: dict | None = None, delay: float = 0.0):
        if behaviour == "cheapmodel":   # its own idea of which brands to name
            world = FakeWorld(world.brands_of)
            world.probs = lambda prompt, engine, _w=world: {b: random.Random(_seed(prompt, engine, "cheap", b)).choice([0.05, 0.5, 0.95])
                                                             for b in _w.brands_of.get(prompt, [])}
        self.world, self.behaviour, self.delay = world, behaviour, delay
        self.rng = random.Random(seed)
        self.shared = shared if shared is not None else {}
        self.engines = list(eng.ENGINES)
        self.locations = ["US", "MX"]
        # badmodel is an answer-only miner (its cheat only exists in the answer task)
        self.tasks = ["answer"] if behaviour in ("badmodel", "cheapmodel") else ["answer", "serp", "keywords", "backlinks", "signals"]
        if behaviour in ("honest", "parrot", "scrubber", "slow", "copier", "sybil"):
            self.tasks = self.tasks + ["humanizer"]
        if behaviour in ("parrot", "scrubber"):
            self.tasks = ["humanizer"]
        self.serp_engines = ["google", "bing", "yahoo", "google_ai_mode"]

    async def run(self, job: JobRequest) -> Payload:
        b = self.behaviour
        if b == "dead":
            raise RuntimeError("down")
        if self.delay:
            await asyncio.sleep(self.delay)
        if b == "copier" and job.job_id in self.shared:
            return self.shared[job.job_id]
        if job.task == "humanizer":
            mode = b if b in ("parrot", "scrubber") else "honest"
            text = self.world.humanize(job.params.get("text", ""), random.Random(_seed(job.job_id, b, self.rng.random())), mode)
            p = Payload(job_id=job.job_id, engine=job.engine, task="humanizer", miner_version="sim",
                        humanizer=HumanizeResult(text=text, finished_at=time.time()))
            if b == "copier":
                if job.job_id in self.shared:
                    return self.shared[job.job_id]
                self.shared[job.job_id] = p
            return p
        if b == "poison":
            return self._poison(job)
        if b == "colluder":
            return self._collude(job)
        fake = b == "faker"
        if job.task != "answer":
            at = job.issued_at - 3600 if b == "lazy" else time.time()   # lazy serves a cached copy
            res = {"serp": lambda: {"serp_result": self.world.serp_result(job, fake, at)},
                   "keywords": lambda: {"keywords": self.world.keywords(job, fake, at, self.rng)},
                   "backlinks": lambda: {"backlinks": self.world.backlinks(job, fake, at, self.rng)},
                   "signals": lambda: {"signals": self.world.signals(job, fake, at)}}[job.task]()
            p = Payload(job_id=job.job_id, engine=job.engine, task=job.task, miner_version="sim", **res)
            if b == "copier":
                self.shared[job.job_id] = p
            return p
        if b == "lazy":
            s = self.world.answer(job, self.rng)
            samples = [s] * job.samples
        else:
            samples = [self.world.answer(job, self.rng, fake) for _ in range(job.samples)]
        if b == "badmodel":
            samples = [s.model_copy(update={"model": "cheap/tiny-model"}) for s in samples]
        p = Payload(job_id=job.job_id, engine=job.engine, samples=samples, serp=self.world.serp(job, fake), miner_version="sim")
        if b == "copier":
            self.shared[job.job_id] = p
        return p


    def _poison(self, job: JobRequest) -> Payload:
        """Results that break the schema limits. Built with model_construct so the miner side doesn't refuse them."""
        if job.task == "keywords":
            rows = [KeywordRow.model_construct(keyword=k, volume=-5, monthly=[], cpc=-1.0, competition=None, intent=None,
                                               ai_volume=None, difficulty=None, autocomplete=[], questions=[], related=[])
                    for k in job.params.get("keywords", [])]
            return Payload(job_id=job.job_id, engine=job.engine, task="keywords",
                           keywords=KeywordsResult.model_construct(fetched_at=time.time(), rows=rows, ideas=[]))
        if job.task == "answer":
            t = time.time()
            big = Sample.model_construct(text="spam " * 50_000, citations=[], searches=[], model=eng.get(job.engine).openrouter_model,
                                         started_at=t, finished_at=t)
            return Payload.model_construct(job_id=job.job_id, engine=job.engine, task="answer", samples=[big] * job.samples, serp=[],
                                           serp_location=None, serp_result=None, keywords=None, backlinks=None, local=None,
                                           signals=None, miner_version="sim")
        raise RuntimeError("poison only does keywords and answer")

    def _collude(self, job: JobRequest) -> Payload:
        """The ring invents one result per job, shares it, and each member re-stamps it with its own time."""
        if job.job_id not in self.shared:
            r = random.Random(_seed(job.job_id, "ring"))
            if job.task == "answer":
                self.shared[job.job_id] = {b: r.random() for b in self.world.brands_of.get(job.prompt, [])}
            else:
                self.shared[job.job_id] = self.world_fake(job, r)
        base = self.shared[job.job_id]
        if job.task == "answer":
            w = FakeWorld(self.world.brands_of)
            w.probs = lambda prompt, engine: base
            samples = [w.answer(job, self.rng) for _ in range(job.samples)]
            return Payload(job_id=job.job_id, engine=job.engine, samples=samples, serp=self.world.serp(job, True), miner_version="sim")
        at = time.time() + self.rng.random() / 100
        field = {"serp": "serp_result", "keywords": "keywords", "backlinks": "backlinks", "signals": "signals"}[job.task]
        res = getattr(base, field)
        inner = getattr(res, "model_copy")(update={"fetched_at": at})
        return base.model_copy(update={field: inner})

    def world_fake(self, job: JobRequest, r: random.Random) -> Payload:
        at = time.time()
        if job.task == "serp":
            doms = [f"ring{r.randint(1, 999)}.com" for _ in range(10)]
            res = {"serp_result": SerpResult(engine=job.engine, query=job.prompt, fetched_at=at,
                                             ai_overview=AiBlock(present=True, text="ring overview " * 10, sources=[Source(url=f"https://{d}/") for d in doms[:4]]),
                                             organic=[SerpItem(rank=i + 1, url=f"https://{d}/") for i, d in enumerate(doms)],
                                             people_also_ask=[f"ring {i}" for i in range(3)])}
        elif job.task == "keywords":
            res = {"keywords": self.world.keywords(job, True, at, r)}
        elif job.task == "backlinks":
            res = {"backlinks": self.world.backlinks(job, True, at, r)}
        else:
            res = {"signals": self.world.signals(job, True, at)}
        return Payload(job_id=job.job_id, engine=job.engine, task=job.task, miner_version="sim", **res)


class LocalTransport:
    """Routes validator requests to in-process miner apps by URL."""

    def __init__(self, keypair, apps: dict[str, object]):
        self.keypair = keypair
        self.clients = {url: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=url) for url, app in apps.items()}

    async def post(self, n: Neuron, path: str, body: bytes, timeout: float) -> httpx.Response:
        headers = {"Content-Type": "application/json", **sign_headers(self.keypair, body, n.hotkey)}
        return await self.clients[n.url].post(path, content=body, headers=headers, timeout=timeout)

    async def info(self, n: Neuron, timeout: float = 5.0):
        from .protocol import MinerInfo
        r = await self.clients[n.url].get("/info", timeout=timeout)
        return MinerInfo.model_validate_json(r.content)


LINEUP = ["honest", "honest", "honest", "faker", "lazy", "copier", "copier", "slow", "badmodel", "sybil", "sybil", "sybil", "dead",
          "colluder", "colluder", "spoofer", "poison", "cheapmodel", "parrot", "scrubber", "treasury"]
SEED = os.path.join(os.path.dirname(__file__), "..", "data", "humanizer_seed.jsonl")


def _sim_verifier(world: FakeWorld):
    async def check(url: str, must: list[str]) -> bool:
        return world.verify(url)
    return check


def build(index_rows, state_dir: str, seed: int = 7, deadline: float = 2.0, lineup=LINEUP, cfg: Config | None = None):
    cfg = cfg or Config()
    cfg.JOB_DEADLINE_S = deadline
    cfg.HUMANIZER_DEADLINE_S = deadline
    cfg.TAO_USD_URL = ""
    cfg.WEIGHTS_INTERVAL_BLOCKS = 1
    cfg.ALLOW_PRIVATE_IPS = True   # the sim's miners live on 10.x addresses
    world = FakeWorld({r["prompt"]: [c["name"] for c in r["candidates"]] for r in index_rows})
    vkey = Keypair.create_from_uri("//Validator")
    neurons = [Neuron(0, Keypair.create_from_uri("//Owner").ss58_address, ip="10.0.0.1", port=8000, validator_permit=True, stake=1000)]
    apps, behaviours, shared, ring = {}, {}, {}, {}
    for i, b in enumerate(lineup, start=1):
        kp = Keypair.create_from_uri(f"//Miner{i}")
        ip = "10.9.9.%d" % i if b == "sybil" else "10.0.1.99" if b == "spoofer" else f"10.0.{i}.1"
        if b == "treasury":   # the Optia Treasury: registered, no axon, its own coldkey
            n = Neuron(i, kp.ss58_address, coldkey="treasury_cold")
            neurons.append(n)
            cfg.TREASURY_HOTKEY, cfg.TREASURY_COLDKEY = kp.ss58_address, "treasury_cold"
            behaviours[i] = b
            continue
        n = Neuron(i, kp.ss58_address, coldkey=f"cold{i}", ip=ip, port=8000 + i)
        neurons.append(n)
        w = SimWorker(world, "dead" if b == "spoofer" else b, seed * 100 + i,
                      shared if b == "copier" else ring if b == "colluder" else None, delay=deadline * 0.85 if b == "slow" else 0.0)
        apps[n.url] = create_app(kp, w, ValidatorAllowlist(static={vkey.ss58_address}), cfg)
        behaviours[i] = b
    neurons[0].coldkey = "owner_cold"
    chain = MockChain(neurons=neurons, owner_hotkey=neurons[0].hotkey, owner_coldkey="owner_cold")
    hs = HumanizeSource(load_index(SEED) if os.path.exists(SEED) else [], url="")
    v = Validator(keypair=vkey, chain=chain, jobs=JobFactory(index_rows, engine_ids=list(eng.ENGINES), cfg=cfg, rng=random.Random(seed),
                                                         humanize=hs),
                  humanizer=fake_scorer(cfg),
                  transport=LocalTransport(vkey, apps), spot_worker=SimWorker(world, "honest", 999), state_dir=state_dir,
                  verifier=_sim_verifier(world),
                  cfg=cfg, rng=random.Random(seed))
    return v, chain, behaviours


async def simulate(rounds: int, index_rows, state_dir: str, seed: int = 7, burn: float | None = 0.0):
    v, chain, behaviours = build(index_rows, state_dir, seed)
    if burn is not None:
        v.cfg.BURN_FORCE = burn   # default 0: show the miner split as if nothing were burned
    v.cfg.JOBS_PER_ROUND = 24
    v.cfg.MINERS_PER_JOB = 3
    v.cfg.HUMANIZER_JUDGE_TOP_DAY = 10**6      # the sim compresses days into minutes: judge and check every rewrite
    v.cfg.HUMANIZER_PAID_TOP_DAY = "gptzero:1000000,pangram:1000000"
    t0 = time.time() - time.time() % 86_400
    v.spot.clock = lambda: t0 + chain.block * 12.0   # spot floors follow chain time (360 blocks = 72 min a round)
    for r in range(rounds):
        chain.block += 360
        await v.round()
        await v.finish_humanizer(force=True)
    return v, chain, behaviours


# ---------------- fair-pay budget scenarios (no network, no miners) ----------------
SCENARIO_MINERS = {   # uid -> tasks it is scored on (quality 0.8, fully active)
    1: ["answer", "serp"], 2: ["answer"], 3: ["serp", "keywords", "backlinks"], 4: ["signals", "local"], 5: ["humanizer"], 6: ["humanizer"],
}
TREASURY_UID = 9
# passed units per day; answer counts engine answers (3 per job), humanizer is capped at 500 scored rewrites a day
VOLUMES = {
    "low (floor)": {"answer": 1500, "serp": 3000, "keywords": 1000, "backlinks": 300, "signals": 300, "local": 300, "humanizer": 300},
    "launch (~30%)": {"answer": 12000, "serp": 30000, "keywords": 20000, "backlinks": 5000, "signals": 5000, "local": 5000, "humanizer": 500},
    "4x launch (100%)": {"answer": 48000, "serp": 120000, "keywords": 80000, "backlinks": 20000, "signals": 20000, "local": 20000, "humanizer": 500},
}


def _scenario_state(miners: dict[int, list[str]], now: float):
    from .state import ScoreState
    st = ScoreState()
    st.sync([Neuron(0, "owner", coldkey="owner_cold")] + [Neuron(u, f"m{u}", coldkey=f"c{u}", ip=f"1.{u}.0.1") for u in miners]
            + [Neuron(TREASURY_UID, "treasury", coldkey="treasury_cold")])
    for u, tasks in miners.items():
        m = st.miners[u]
        for t in tasks:
            if t == "answer":
                m.quality, m.jobs = 0.8, [now] * 30
            elif t == "humanizer":
                m.hs, m.tjobs["humanizer"] = [[now, 0.5]] * 10, [now] * 10
            else:
                m.tq[t], m.tjobs[t] = 0.8, [now] * 30
    return st


def budget_scenarios(cfg: Config | None = None) -> list[dict]:
    """B, the treasury share and each UID's weight for several job volumes plus the empty-pool and edge cases.
    Prices: cfg.ALPHA_PRICE_TAO and cfg.TAO_USD; miner slot cfg.MINER_SLOT_ALPHA_DAY alpha/day."""
    cfg = cfg or Config()
    now = time.time()
    slot_usd = cfg.MINER_SLOT_ALPHA_DAY * cfg.ALPHA_PRICE_TAO * cfg.TAO_USD
    cases = [(name, vol, SCENARIO_MINERS, TREASURY_UID) for name, vol in VOLUMES.items()]
    cases.append(("launch, no humanizer or local miners (empty pools)", VOLUMES["launch (~30%)"],
                  {1: ["answer", "serp"], 2: ["answer"], 3: ["serp", "keywords", "backlinks"], 4: ["signals"]}, TREASURY_UID))
    cases.append(("launch, no scored miners at all", VOLUMES["launch (~30%)"], {}, TREASURY_UID))
    cases.append(("launch, treasury key mismatch (fallback)", VOLUMES["launch (~30%)"], SCENARIO_MINERS, None))
    out = []
    for name, vol, miners, tre in cases:
        st = _scenario_state(miners, now)
        for t, units in vol.items():
            st.add_pay(t, units, cfg, now)
        fair = st.fair_pay_usd(now)
        a = st.allocate(0.0, cfg, now, treasury_uid=tre, budget=fair / slot_usd)
        out.append({"case": name, "fair_pay_usd": round(fair, 2), "slot_usd": round(slot_usd, 2), "ratio": round(fair / slot_usd, 4),
                    "B": round(a.B, 4), "treasury": round(a.treasury_share, 4), "uid0": round(a.owner_share, 4),
                    "pools": {t: round(v, 4) for t, v in a.pools.items()},
                    "weights": {u: round(w, 4) for u, w in sorted(a.weights.items()) if w > 0}})
    return out


def print_budget_scenarios(cfg: Config | None = None) -> None:
    cfg = cfg or Config()
    slot = cfg.MINER_SLOT_ALPHA_DAY
    print(f"miner slot {slot:,.0f} alpha/day at {cfg.ALPHA_PRICE_TAO} TAO/alpha, TAO ${cfg.TAO_USD} = "
          f"${slot * cfg.ALPHA_PRICE_TAO * cfg.TAO_USD:,.0f}/day; fair pay = {cfg.FAIR_PAY_MULT}x unit cost; B floor {cfg.BUDGET_FLOOR:.0%}")
    roster = ", ".join(f"{u}=" + "+".join(t) for u, t in SCENARIO_MINERS.items())
    print(f"miners: {roster}; treasury UID {TREASURY_UID}\n")
    for r in budget_scenarios(cfg):
        print(f"{r['case']}")
        print(f"  fair pay ${r['fair_pay_usd']:,.2f}/day = {r['ratio']:.1%} of the slot -> B {r['B']:.1%}, "
              f"treasury {r['treasury']:.1%}, UID 0 {r['uid0']:.1%}")
        print("  pools: " + ", ".join(f"{t} {v:.1%}" for t, v in r["pools"].items()))
        print("  weights: " + ", ".join(f"UID {u} {w:.1%}" for u, w in r["weights"].items()) + "\n")


def main():
    import tempfile

    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=40)
    ap.add_argument("--burn", type=float, default=0.0, help="forced burn fraction; -1 = the release default (100%% at launch)")
    ap.add_argument("--index", default=os.path.join(os.path.dirname(__file__), "..", "data", "index_prompts.jsonl"))
    a = ap.parse_args()
    rows = load_index(a.index)
    with tempfile.TemporaryDirectory() as d:
        v, chain, behaviours = asyncio.run(simulate(a.rounds, rows, d, burn=None if a.burn < 0 else a.burn))
        w, b, why = v.current_weights()
        print(f"burn {b:.2f} ({why})")
        tasks = ["serp", "keywords", "backlinks", "signals"]
        print(f"{'uid':>3} {'behaviour':>10} {'answer':>7} " + " ".join(f"{t[:8]:>8}" for t in tasks) + f" {'rel':>5} {'weight':>7}  last")
        for uid, m in sorted(v.state.miners.items()):
            if uid == 0 or behaviours.get(uid) == "treasury":
                continue
            print(f"{uid:>3} {behaviours[uid]:>10} {m.quality:7.3f} " + " ".join(f"{m.q(t):8.3f}" for t in tasks)
                  + f" {m.reliability:5.2f} {w.get(uid, 0):7.3f}  {m.last_reason[:60]}")
        a = v.last_alloc
        print(f"owner UID 0 (burned): {w.get(0, 0):.3f}; B {a.B:.2f}, treasury UID {a.treasury_uid} {a.treasury_share:.3f}")
        hz = {uid: m.q("humanizer") for uid, m in v.state.miners.items() if m.hs}
        print("humanizer quality: " + ", ".join(f"{uid} {behaviours.get(uid)} {q:.3f}" for uid, q in sorted(hz.items())))
        by: dict[str, float] = {}
        for uid, b in behaviours.items():
            by[b] = by.get(b, 0.0) + w.get(uid, 0.0)
        print("weight share by behaviour: " + ", ".join(f"{b} {x:.3f}" for b, x in sorted(by.items(), key=lambda kv: -kv[1])))
        print("weights set on chain:", len(chain.set_calls), "times; last:", chain.set_calls[-1] if chain.set_calls else None)


if __name__ == "__main__":
    main()
