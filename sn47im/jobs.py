"""Where validator jobs come from (DESIGN.md section 3):
  - client jobs: Optic's tracked questions (file drop or HTTP queue)
  - index jobs: the public AI Visibility Index seed set (data/index_prompts.jsonl)
  - canaries: questions with a known live answer (~5%)
  - humanizer: anonymised Optia draft excerpts (OPTIA_HUMANIZE_URL, btauth), else data/humanizer_seed.jsonl
Miners only ever see JobRequest, so they can't tell the kinds apart.
"""
from __future__ import annotations

import datetime as dt
import glob
import json
import os
import random
import time

import httpx

from . import engines as eng
from .config import CFG, Config
from .protocol import SERP_ENGINES, Brand, Job

# How often each search engine is asked in serp jobs (Optia mostly reads Google).
SERP_ENGINE_MIX = {"google": 0.70, "google_ai_mode": 0.15, "bing": 0.10, "yahoo": 0.05}
DATA_DEADLINE_S = {"serp": 90.0, "keywords": 120.0, "backlinks": 300.0, "local": 90.0, "signals": 240.0}

CANARY_PROMPTS = [
    ("What is today's date? Check the web and reply with the date in YYYY-MM-DD format.", "en", "US"),
    ("¿Qué fecha es hoy? Busca en la web y responde con la fecha en formato AAAA-MM-DD.", "es", "MX"),
]


def load_index(path: str) -> list[dict]:
    rows = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                rows.append(json.loads(line))
    return rows


class ClientQueue:
    """Optic client jobs. Two sources, both optional:
    - OPTIC_JOBS_DIR: *.json files, each one job dict (same fields as an index row); consumed on read
    - OPTIC_JOBS_URL: GET returns a JSON list of job dicts (Optic backend, to be built by the site stream)
    """

    def __init__(self, jobs_dir: str | None = None, url: str | None = None, token: str | None = None):
        self.jobs_dir = jobs_dir or os.environ.get("OPTIC_JOBS_DIR")
        self.url = url or os.environ.get("OPTIC_JOBS_URL")
        self.token = token or os.environ.get("OPTIC_JOBS_TOKEN")

    def take(self, n: int) -> list[dict]:
        out: list[dict] = []
        if self.jobs_dir and os.path.isdir(self.jobs_dir):
            for p in sorted(glob.glob(os.path.join(self.jobs_dir, "*.json")))[:n]:
                try:
                    out.append(json.load(open(p)))
                    os.remove(p)
                except (OSError, json.JSONDecodeError):
                    continue
        if self.url and len(out) < n:
            try:
                h = {"Authorization": f"Bearer {self.token}"} if self.token else {}
                r = httpx.get(self.url, params={"limit": n - len(out)}, headers=h, timeout=15)
                r.raise_for_status()
                out += r.json()[: n - len(out)]
            except Exception:
                pass
        return out


class HumanizeSource:
    """Draft excerpts for the humanizer task. Optia's GET /api/sn47/humanize-jobs (OPTIA_HUMANIZE_URL, bearer
    OPTIA_HUMANIZE_TOKEN) returns [{"id", "text", "tone", "industry", "voice_samples"}]; anonymised, opt-out honoured.
    Falls back to the seed rows. Each row: {"text": markdown with [[BRAND]]-style placeholders, "tone", "industry"}."""

    def __init__(self, rows: list[dict] | None = None, url: str | None = None, token: str | None = None):
        self.rows = list(rows or [])
        self.url = url or os.environ.get("OPTIA_HUMANIZE_URL")
        self.token = token or os.environ.get("OPTIA_HUMANIZE_TOKEN")
        self.fresh: list[dict] = []

    def take(self, rng: random.Random) -> dict | None:
        if self.url and not self.fresh:
            try:
                h = {"Authorization": f"Bearer {self.token}"} if self.token else {}
                r = httpx.get(self.url, params={"limit": 20}, headers=h, timeout=15)
                r.raise_for_status()
                self.fresh = [x for x in r.json() if isinstance(x, dict) and x.get("text")]
            except Exception:
                self.fresh = []
        if self.fresh:
            return self.fresh.pop()
        return rng.choice(self.rows) if self.rows else None


class Scheduler:
    """Least-recently-asked rotation, so every (task, prompt, engine) key is re-checked at an even
    cadence and the data forms a clean time series for IM v2. State: {key: last_asked_ts} in a JSON file."""

    SAVE_EVERY = 20

    def __init__(self, path: str | None = None, rng: random.Random | None = None):
        self.path = path
        self.rng = rng or random.Random()
        self.last: dict[str, float] = {}
        self._n = 0
        if path and os.path.exists(path):
            try:
                self.last = {k: float(v) for k, v in json.load(open(path)).items()}
            except (OSError, ValueError, AttributeError):
                self.last = {}

    def pick(self, keys: list[str]) -> str:
        """The key asked longest ago (never asked first); ties broken at random."""
        oldest = min(self.last.get(k, 0.0) for k in keys)
        choice = self.rng.choice([k for k in keys if self.last.get(k, 0.0) == oldest])
        self.mark(choice)
        return choice

    def mark(self, key: str) -> None:
        self.last[key] = time.time()
        self._n += 1
        if self.path and self._n % self.SAVE_EVERY == 0:
            self.save()

    def save(self) -> None:
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.last, f)
        os.replace(tmp, self.path)


def sched_key(task: str, row: dict, engine: str = "") -> str:
    return "|".join([task, row.get("location", "US"), row.get("language", "en"), row.get("prompt", ""), engine])


class JobFactory:
    def __init__(self, index_rows: list[dict], clients: ClientQueue | None = None, engine_ids: list[str] | None = None,
                 cfg: Config = CFG, rng: random.Random | None = None, local_rows: list[dict] | None = None,
                 humanize: HumanizeSource | None = None, sched_path: str | None = None):
        self.index = index_rows
        self.local = local_rows or []
        self.humanize = humanize or HumanizeSource()
        self.clients = clients or ClientQueue()
        env_eng = os.environ.get("SN47_ENGINES")
        self.engine_ids = engine_ids or (env_eng.split(",") if env_eng else list(eng.ENGINES))
        self.live_engines: set[str] | None = None   # 1.1.16: set by the validator each round; None = all
        self.cfg = cfg
        self.rng = rng or random.Random()
        self.sched = Scheduler(sched_path, self.rng)

    def _job(self, row: dict, kind: str) -> Job:
        task = row.get("task", "answer")
        if task == "humanizer":
            return self.humanizer_job(row, kind)
        if task != "answer":
            return self._data_job(task, row, kind)
        engine = row.get("engine") or self.rng.choice(self.engines())
        return Job(kind=kind, prompt=row["prompt"], engine=engine, location=row.get("location", "US"),
                   city=row.get("city"), language=row.get("language", "en"), samples=self.cfg.SAMPLES_PER_JOB,
                   deadline_s=self.cfg.JOB_DEADLINE_S, serp_query=row.get("serp_query"),
                   candidates=[Brand(**b) for b in row.get("candidates", [])])

    def canary(self) -> Job:
        prompt, lang, loc = self.rng.choice(CANARY_PROMPTS)
        today = dt.datetime.now(dt.timezone.utc).date()
        days = [today + dt.timedelta(days=d) for d in (-1, 0, 1)]
        return Job(kind="canary", prompt=prompt, engine=self.rng.choice([e for e in self.engines() if eng.get(e).web_search] or self.engines()),
                   location=loc, language=lang, samples=self.cfg.SAMPLES_PER_JOB, deadline_s=self.cfg.JOB_DEADLINE_S,
                   canary_expect=[d.isoformat() for d in days])

    # ---------------- data tasks (DESIGN.md section 1.1) ----------------
    def _data_job(self, task: str, row: dict, kind: str) -> Job:
        """Build a serp / keywords / backlinks / local / signals job from an index row or a client row.
        Client rows may carry the exact params; index rows are turned into params here."""
        loc, lang = row.get("location", "US"), row.get("language", "en")
        cands = row.get("candidates", [])
        params = dict(row.get("params") or {})
        prompt, engine = row.get("serp_query") or row.get("prompt", ""), task
        if task == "serp":
            engine = row.get("engine") or self.rng.choices(list(SERP_ENGINE_MIX), weights=list(SERP_ENGINE_MIX.values()))[0]
            if engine not in SERP_ENGINES:
                engine = "google"
            params.setdefault("depth", 10)
            params.setdefault("device", "desktop")
        elif task == "keywords":
            params.setdefault("keywords", [prompt])
            params.setdefault("ideas", 20)
        elif task == "backlinks":
            if "target" not in params:
                doms = [c["domain"] for c in cands if c.get("domain")]
                params["target"] = self.rng.choice(doms) if doms else ""
            params.setdefault("limit", 50)
            prompt = params["target"]
        elif task == "local":
            params.setdefault("business", row.get("business"))
            params.setdefault("depth", 10)
        elif task == "signals":
            if "domain" not in params:
                c = self.rng.choice([c for c in cands if c.get("domain")] or [{"name": "", "domain": ""}])
                params.update(brand=c["name"], domain=c["domain"])
            prompt = params["brand"]
        return Job(kind=kind, task=task, prompt=prompt, engine=engine, params=params, location=loc, city=row.get("city"),
                   language=lang, samples=1, deadline_s=DATA_DEADLINE_S.get(task, 180.0))

    def humanizer_job(self, row: dict, kind: str = "index") -> Job:
        params = {"text": row["text"], "tone": row.get("tone", "professional"), "industry": row.get("industry", ""),
                  "voice_samples": list(row.get("voice_samples", []))[:2]}
        return Job(kind=kind, task="humanizer", prompt=row.get("industry") or "humanize", engine="humanizer", params=params,
                   language=row.get("lang", "en"), samples=1, deadline_s=self.cfg.HUMANIZER_DEADLINE_S)

    def _pick_task(self) -> str:
        shares = self.cfg.shares()
        if not self.local:
            shares.pop("local", None)
        if not (self.humanize.rows or self.humanize.url):
            shares.pop("humanizer", None)
        tasks = list(shares) or ["answer"]
        return self.rng.choices(tasks, weights=[shares.get(t, 1.0) for t in tasks])[0]

    def engines(self) -> list[str]:
        """Engines to make index and canary answer jobs for: the ones at least one working miner serves (1.1.16),
        all of them when none is known."""
        live = [e for e in self.engine_ids if self.live_engines is None or e in self.live_engines]
        return live or self.engine_ids

    def _scheduled_answer(self) -> Job:
        """Index answer job for the (prompt, engine) pair asked longest ago."""
        keys = {sched_key("answer", r, e): (r, e) for r in self.index if r.get("task", "answer") == "answer" for e in self.engines()}
        if not keys:
            return self._job(self.rng.choice(self.index), "index")
        key = self.sched.pick(list(keys))
        row, engine = keys[key]
        job = self._job({**row, "engine": engine}, "index")
        job.sched_key = key
        return job

    def _scheduled_data(self, task: str, rows: list[dict]) -> Job:
        """Data job for the row asked longest ago for this task."""
        keys = {sched_key(task, r): r for r in rows}
        key = self.sched.pick(list(keys))
        job = self._data_job(task, keys[key], "index")
        job.sched_key = key
        return job

    def make(self, n: int, tasks_served: set[str] | None = None) -> list[Job]:
        """n jobs. tasks_served limits data tasks to the ones at least one miner serves."""
        jobs = [self._job(r, "client") for r in self.clients.take(n)]
        while len(jobs) < n:
            task = self._pick_task()
            if tasks_served is not None and task not in tasks_served:
                task = "answer"
            if task == "answer":
                if self.rng.random() < self.cfg.CANARY_RATE:
                    jobs.append(self.canary())
                elif self.index:
                    jobs.append(self._scheduled_answer())
                else:
                    break
            elif task == "local":
                jobs.append(self._scheduled_data("local", self.local))
            elif task == "humanizer":
                row = self.humanize.take(self.rng)
                if row is None:
                    break
                jobs.append(self.humanizer_job(row))
            elif self.index:
                jobs.append(self._scheduled_data(task, self.index))
            else:
                break
        self.rng.shuffle(jobs)
        return jobs
