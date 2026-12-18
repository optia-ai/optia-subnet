"""SN47 validator: send jobs, collect commits then reveals, score, keep state, set weights.

One round = JOBS_PER_ROUND jobs, each sent to k miners at once. On ~15% of jobs the validator
runs the job itself (spot check). Weights go on chain once per tempo through btcli (hotkey only).
Every valid answer is also written to answers.jsonl, and every valid data-task result to data.jsonl:
those files are the product data Optia consumes (they replace its DataForSEO calls).

Jobs only go to miners that serve them: each miner's GET /info (tasks, engines) is re-read every CAPS_TTL_S.

Rev 5 (1.1.0): weights = fair-pay budget B to outside miners (by score, data 70 / humanizer 30), 1 - B to the
Optia Treasury UID (pinned in config.py, validated against the chain every round). Each weights call also writes
public/daily.json + public/latest.json (publish.py) for the staff dashboard, also in shadow mode (--no-weights).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import time
from urllib.parse import urljoin
from dataclasses import dataclass, field

import httpx

from ..burn import PoolHistory, burn_fraction
from ..chain import Neuron
from ..config import CFG, Config
from ..extract import domain, mentions
from ..netsafe import is_public_ip, read_capped, safe_get
from .. import MIN_PROTOCOL
from .. import publish
from ..costs import CostMeter
from ..humanizer_bar import ImprovementBar
from ..humanizer import HumanizerScorer
from .spot import SpotPlanner
from .. import engines as eng
from ..protocol import TASKS, CommitResponse, Job, MinerInfo, Payload, RevealRequest, RevealResponse, commit_hash
from ..runner import Worker
from ..scoring import MinerResult, Reference, score_job
from ..tasks import evidence_must_contain, evidence_urls, score_task
from ..signing import sign_headers
from ..state import WRONG_STRIKES, Allocation, ScoreState, to_u16

log = logging.getLogger("sn47.validator")


class HttpTransport:
    """Talks to miners over signed HTTP. Tests swap in an in-process ASGI transport.
    Replies are read with a size cap and a total time limit, so a miner can't stall or flood the validator."""

    def __init__(self, keypair, client: httpx.AsyncClient | None = None, max_bytes: int | None = None):
        self.keypair = keypair
        self.client = client or httpx.AsyncClient()
        self.max_bytes = max_bytes or CFG.MAX_RESPONSE_BYTES

    async def _send(self, method: str, url: str, timeout: float, max_bytes: int, **kw) -> httpx.Response:
        async def go() -> httpx.Response:
            async with self.client.stream(method, url, timeout=timeout, follow_redirects=False, **kw) as r:
                content = await read_capped(r, max_bytes)
                return httpx.Response(r.status_code, content=content, request=r.request)
        return await asyncio.wait_for(go(), timeout + 5)

    async def post(self, n: Neuron, path: str, body: bytes, timeout: float) -> httpx.Response:
        headers = {"Content-Type": "application/json", **sign_headers(self.keypair, body, n.hotkey)}
        return await self._send("POST", n.url + path, timeout, self.max_bytes, content=body, headers=headers)

    async def info(self, n: Neuron, timeout: float = 5.0) -> MinerInfo:
        r = await self._send("GET", n.url + "/info", timeout, 100_000)
        r.raise_for_status()
        return MinerInfo.model_validate_json(r.content)


class EvidenceChecker:
    """Fetches evidence URLs that miners return (backlink source pages, review profiles, Reddit threads...).
    Returns True if the page loads and holds the evidence, False if it is gone (404/410) or loads without it,
    and None when it can't tell (blocked, timeout, 5xx). A must entry "link:<domain>" (backlinks) needs a real
    <a href> to that domain or a subdomain; any other entry is a plain text match (signals: brand or domain).
    A page that blocks the validator (401/403/429/503) is retried once with a browser user agent."""

    UA = "SN47-validator/1.0 (+https://tryoptia.com/ai-info)"
    BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0 Safari/537.36")
    RETRY_STATUS = (401, 403, 429, 503)

    def __init__(self, client: httpx.AsyncClient | None = None, timeout: float = 15.0, max_bytes: int = 3_000_000,
                 allow_private: bool = False):
        self.client = client or httpx.AsyncClient(headers={"User-Agent": self.UA})
        self.timeout, self.max_bytes, self.allow_private = timeout, max_bytes, allow_private

    async def _get(self, url: str, headers: dict | None = None):
        try:
            return await asyncio.wait_for(safe_get(self.client, url, self.max_bytes, self.timeout, self.allow_private,
                                                   headers=headers), self.timeout * 2)
        except Exception:
            return None

    async def __call__(self, url: str, must: list[str]) -> bool | None:
        got = await self._get(url)
        if got is not None and got[0] in self.RETRY_STATUS:
            got = await self._get(url, {"User-Agent": self.BROWSER_UA}) or got
        if got is None:          # refused (private address, bad scheme, redirect loop) or unreachable: unknown
            return None
        status, body = got
        if status in (404, 410):
            return False
        if status != 200:
            return None
        return page_has_evidence(url, body.decode("utf-8", "ignore"), must)


_HREF = re.compile(r"""<a\b[^>]*?\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I)


def links_to(page_url: str, html: str, target: str) -> bool:
    """True if the page has an <a href> pointing at target (a bare domain) or one of its subdomains."""
    t = domain(target)
    if not t:
        return False
    for m in _HREF.finditer(html):
        href = (m.group(1) or m.group(2) or m.group(3) or "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        d = domain(urljoin(page_url, href))
        if d == t or d.endswith("." + t):
            return True
    return False


def page_has_evidence(page_url: str, html: str, must: list[str]) -> bool:
    text = None
    for m in must:
        if not m:
            continue
        if m.startswith("link:"):
            if links_to(page_url, html, m[5:]):
                return True
        else:
            text = html.lower() if text is None else text
            if m.lower() in text:
                return True
    return False


@dataclass
class Validator:
    keypair: object
    chain: object
    jobs: object                         # JobFactory
    transport: HttpTransport
    spot_worker: Worker | None = None    # validator's own engine access for spot checks
    verifier: object = None              # async (url, must) -> bool | None; EvidenceChecker by default
    humanizer: HumanizerScorer | None = None   # detector panel + embedder + judge; None = no humanizer jobs
    state_dir: str = "state"
    cfg: Config = field(default_factory=lambda: CFG)
    rng: random.Random = field(default_factory=random.Random)

    def __post_init__(self):
        os.makedirs(self.state_dir, exist_ok=True)
        self.state = ScoreState.load(os.path.join(self.state_dir, "scores.json"))
        self._start_lock = asyncio.Lock()   # round starts run one at a time (1.1.12)
        self._batch_lock = asyncio.Lock()   # one humanizer batch at a time
        self._fails: dict[tuple[int, str], list[float]] = {}   # (uid, task key) -> [error streak, cooled until]
        lifted = self.state.lift_strikes(WRONG_STRIKES, self.cfg)
        if lifted:
            log.info("lifted wrong serp spot-check strikes: %s", lifted)
        if getattr(self.state, "legacy_capped", 0):
            log.info("humanizer: capped %d pre-1.1.6 scores at the floor", self.state.legacy_capped)
        self.pool = PoolHistory(os.path.join(self.state_dir, "pool.json"))
        self._last_block = 0
        self._last_weights_try = 0
        self.burn_uid: int | None = self.cfg.OWNER_UID
        self.caps: dict[int, tuple[float, MinerInfo]] = {}
        self.treasury_uid: int | None = None
        self.treasury_status = "unset"
        self.prices: list[tuple[float, float]] = []        # (time, pool price TAO/alpha), last PRICE_WINDOW_S
        self._tao_usd: tuple[float, float] = (0.0, self.cfg.TAO_USD)   # (fetched at, USD)
        self.snap = None
        self.last_alloc: Allocation | None = None
        self.spot = SpotPlanner(self.cfg, self.rng)
        self.costs = CostMeter(os.path.join(self.state_dir, "costs.json"), self.cfg,
                               others=[os.path.join(self.state_dir, "bench", "costs.json")])   # the daily bench shares the cap
        self._canary_spots = ("", 0)
        if self.humanizer is not None:
            self.humanizer.attach(self.costs, os.path.join(self.state_dir, "humanizer_pending.json"))
        self.bar = ImprovementBar.load(os.path.join(self.state_dir, "humanizer_bar.json"))
        if self.verifier is None:
            self.verifier = EvidenceChecker(max_bytes=min(3_000_000, self.cfg.MAX_RESPONSE_BYTES),
                                            allow_private=self.cfg.ALLOW_PRIVATE_IPS)

    # ---------------- capabilities ----------------
    async def refresh_caps(self, miners: list[Neuron]) -> None:
        now = time.time()
        stale = [n for n in miners if n.uid not in self.caps or now - self.caps[n.uid][0] > self.cfg.CAPS_TTL_S]

        async def one(n: Neuron):
            try:
                info = await self.transport.info(n)
            except Exception:
                # unreachable /info: keep what we knew, else assume an answer-only miner (V1 behaviour)
                info = self.caps[n.uid][1] if n.uid in self.caps else MinerInfo(tasks=["answer"], engines=list(eng.ENGINES))
            self.caps[n.uid] = (now, info)

        await asyncio.gather(*(one(n) for n in stale))

    def serves(self, n: Neuron, job: Job) -> bool:
        info = self.caps.get(n.uid, (0, MinerInfo(tasks=["answer"], engines=list(eng.ENGINES))))[1]
        if info.protocol < MIN_PROTOCOL or job.task not in info.tasks:
            return False
        if job.task == "humanizer":
            return info.protocol >= 2
        if job.task == "answer":
            return not info.engines or job.engine in info.engines
        if job.task == "serp":
            return job.engine in (info.serp_engines or ["google"])
        return True

    # ---------------- failing miners (1.1.16) ----------------
    @staticmethod
    def _fail_key(job: Job) -> str:
        return f"answer:{job.engine}" if job.task == "answer" else job.task

    @staticmethod
    def _is_error(reason: str) -> bool:
        """The miner could not be reached or did not answer (not a scored miss): connection and HTTP errors, a
        malformed reply, an engine it doesn't serve."""
        return (reason.startswith(("commit failed", "reveal failed", "engine ")) or
                bool(re.fullmatch(r"[A-Z]\w*(Error|Exception|Timeout)", reason)))

    def _track_fails(self, job: Job, scores) -> None:
        """A miner whose last FAIL_STREAK jobs on a task (an answer engine counts as its own task) all errored gets
        no jobs on it for FAIL_COOLDOWN_S, then one retry: another error cools it again, a valid job clears it.
        Before 1.1.16 offline miners kept getting jobs, and were the only ones offered engines nobody else served."""
        now, key = time.time(), self._fail_key(job)
        for uid, s in scores.items():
            f = self._fails.setdefault((uid, key), [0.0, 0.0])
            if s.valid:
                f[0], f[1] = 0.0, 0.0
            elif self._is_error(s.reason or ""):
                f[0] += 1
                if f[0] >= self.cfg.FAIL_STREAK:
                    f[0], f[1] = self.cfg.FAIL_STREAK - 1, now + self.cfg.FAIL_COOLDOWN_S

    def cooled(self, uid: int, key: str, now: float | None = None) -> bool:
        f = self._fails.get((uid, key))
        return bool(f and f[1] > (now or time.time()))

    # ---------------- miner selection ----------------
    def pick(self, miners: list[Neuron], k: int, task: str = "answer") -> list[Neuron]:
        """EXPLORE_SLOTS at random, the rest weighted by 0.1 + the miner's quality on this job's task.
        1.1.14: the task's own quality, not the answer score for every task (a miner report, Dec 16 2026)."""
        if len(miners) <= k:
            return list(miners)
        explore = min(self.cfg.EXPLORE_SLOTS, k)
        chosen = self.rng.sample(miners, explore)
        rest = [m for m in miners if m not in chosen]
        now = time.time()
        weights = [0.1 + self.state.miners[m.uid].q(task, now, self.cfg.HUMANIZER_EMA_DAYS)
                   if m.uid in self.state.miners else 0.1 for m in rest]
        while len(chosen) < k and rest:
            i = self.rng.choices(range(len(rest)), weights=weights)[0]
            chosen.append(rest.pop(i))
            weights.pop(i)
        return chosen

    # ---------------- one job ----------------
    async def _commit(self, n: Neuron, job: Job) -> tuple[Neuron, CommitResponse | None, float, str | None]:
        t0 = time.time()
        try:
            r = await self.transport.post(n, "/job", job.public().model_dump_json().encode(), job.deadline_s + 10)
            r.raise_for_status()
            c = CommitResponse.model_validate_json(r.content)
            if c.error or not c.commit:
                return n, None, time.time() - t0, c.error or "empty commit"
            return n, c, time.time() - t0, None
        except Exception as e:
            return n, None, time.time() - t0, f"commit failed: {type(e).__name__}"

    async def _reveal(self, n: Neuron, job: Job, c: CommitResponse) -> tuple[Payload | None, str | None]:
        try:
            r = await self.transport.post(n, "/reveal", RevealRequest(job_id=job.job_id).model_dump_json().encode(),
                                          self.cfg.REVEAL_TIMEOUT_S)
            r.raise_for_status()
            rv = RevealResponse.model_validate_json(r.content)
            if commit_hash(rv.payload, rv.salt) != c.commit:
                return None, "reveal does not match commit"
            return rv.payload, None
        except Exception as e:
            return None, f"reveal failed: {type(e).__name__}"

    async def _spot(self, job: Job) -> Reference | None:
        if self.spot_worker is None:
            return None
        try:
            p = await asyncio.wait_for(self.spot_worker.run(job.public()), timeout=job.deadline_s)
            return Reference(payload=p, serp=p.serp)
        except Exception as e:
            log.warning("spot check failed for %s: %r", job.job_id, e)
            return None

    async def _collect(self, job: Job, miners: list[Neuron]) -> list[MinerResult]:
        commits = await asyncio.gather(*(self._commit(n, job) for n in miners))
        # phase 2: reveal only after every miner has committed or failed
        results: list[MinerResult] = []
        reveals = await asyncio.gather(*(self._reveal(n, job, c) for n, c, _, _ in commits if c is not None))
        it = iter(reveals)
        for n, c, lat, err in commits:
            if c is None:
                results.append(MinerResult(n.uid, None, lat, err))
            else:
                p, rerr = next(it)
                results.append(MinerResult(n.uid, p, lat, rerr))
        return results

    def _pay(self, job: Job, scores) -> None:
        """Fair-pay ledger: a passed job (valid, not a copy, score at least QUALITY_FLOOR) earns FAIR_PAY_MULT x its
        unit cost x its score. 1.1.7: weak jobs no longer raise the budget B as much as good ones (a private report)."""
        units = job.samples if job.task == "answer" else 1
        for s in scores.values():
            if s.valid and s.score >= self.cfg.QUALITY_FLOOR and s.reason != "copy":
                self.state.add_pay(job.task, units, self.cfg, mult=self.cfg.FAIR_PAY_MULT * min(1.0, s.score))

    def _humanizer_pay_slot(self, uid: int, t: float | None) -> bool:
        """1.1.7: at most HUMANIZER_PAY_PER_MINER_DAY rewrites per miner per UTC day count toward the humanizer pay
        factor, so miners sending many floor rewrites can't decide how far the pool shrinks (a private report)."""
        day = time.strftime("%Y-%m-%d", time.gmtime(t or time.time()))
        counts = getattr(self, "_hpay", None)
        if counts is None or counts.get("day") != day:
            counts = self._hpay = {"day": day}
        n = counts.get(uid, 0)
        if n >= self.cfg.HUMANIZER_PAY_PER_MINER_DAY:
            return False
        counts[uid] = n + 1
        return True

    def _same_cluster(self, a: int, b: int) -> bool:
        ma, mb = self.state.miners.get(a), self.state.miners.get(b)
        if not ma or not mb:
            return False
        if ma.coldkey and ma.coldkey == mb.coldkey:
            return True
        net = lambda ip: ".".join(ip.split(".")[:3]) if ip and ip not in ("0.0.0.0", "127.0.0.1") else None  # noqa: E731
        return net(ma.ip) is not None and net(ma.ip) == net(mb.ip)

    async def run_humanizer_job(self, job: Job, miners: list[Neuron]) -> dict:
        """Stage 1: gates 1-6 now. Failures are recorded now; rewrites that pass wait for finish_humanizer()."""
        results = await self._collect(job, miners)
        scores, copies, rows = await self.humanizer.score(job, results, self._same_cluster)
        self.state.record(scores, copies, self.cfg, task="humanizer")
        self._log_humanizer(job.job_id, job.kind, scores, rows, {})
        return {"job": job.job_id, "task": "humanizer", "kind": job.kind, "engine": job.engine, "sched_key": job.sched_key,
                "scores": {u: round(sc.score, 3) for u, sc in scores.items()}, "copies": sorted(copies),
                "pending": len(results) - len(scores)}

    async def finish_humanizer(self, force: bool = False) -> int:
        """Stage 2, every HUMANIZER_BATCH_S: judge and paid detectors on the day's best rewrites, then record."""
        if self.humanizer is None:
            return 0
        done = await self.humanizer.finalize(force=force)
        self.bar.update(self.state, self.cfg, self.humanizer.versions)   # daily; at once on a detector change
        for c, js, row in done:
            self.state.record({js.uid: js}, set(), self.cfg, task="humanizer")
            if js.valid and js.score > 0 and self._humanizer_pay_slot(js.uid, c.get("t")):
                # below the improvement bar: 0.25x cost instead of 1.5x
                self.state.add_pay("humanizer", 1, self.cfg, mult=self.bar.mult(js.score, self.cfg))
            self._log_humanizer(c["job"], c["kind"], {js.uid: js}, [row], {js.uid: c["text"]})
        if done:
            log.info("humanizer batch: %d rewrites finished; cost today $%.2f", len(done), self.costs.total)
        return len(done)

    def _log_humanizer(self, job_id: str, kind: str, scores: dict, rows: list, texts: dict[int, str]) -> None:
        now = time.time()
        with open(os.path.join(self.state_dir, "scores.jsonl"), "a") as f:
            for uid, sc in scores.items():
                f.write(json.dumps({"t": now, "job": job_id, "task": "humanizer", "kind": kind, "uid": uid,
                                    "score": round(sc.score, 4), "valid": sc.valid, "reason": sc.reason,
                                    "parts": {k: v for k, v in sc.parts.items() if k != "detectors"}}) + "\n")
        with open(os.path.join(self.state_dir, "humanizer.jsonl"), "a") as f:
            for row in rows:
                f.write(json.dumps({"t": now, "job": job_id, "uid": row.uid, "score": round(row.score, 4), "k": row.k,
                                    "detectors": row.detectors, "passed": {d: p >= 0.5 for d, p in row.detectors.items()},
                                    "readability": row.readability, "meaning": row.meaning, "gate": row.gate,
                                    "text": texts.get(row.uid) if row.gate == "" else None}, ensure_ascii=False) + "\n")

    async def humanize_via(self, uids: list[int], text: str, deadline_s: float | None = None) -> list[str]:
        """Send one humanizer job to the given miners and return their rewrites, unscored and unlogged.
        Used by the daily benchmark (sn47im/bench): the job looks like any other humanizer job."""
        by_uid = {n.uid: n for n in (self.snap.neurons if self.snap else [])}
        miners = [by_uid[u] for u in uids if u in by_uid]
        job = self.jobs.humanizer_job({"text": text})
        if deadline_s:
            job.deadline_s = deadline_s
        results = await self._collect(job, miners)
        return [r.payload.humanizer.text for r in results if r.payload and r.payload.humanizer and r.payload.humanizer.text]

    async def run_data_job(self, job: Job, miners: list[Neuron]) -> dict:
        spot_task = asyncio.create_task(self._spot_payload(job)) if self._spot_due(job, miners) else None
        results = await self._collect(job, miners)
        # fetch a sample of each miner's evidence URLs before scoring (backlinks, signals)
        must = evidence_must_contain(job)
        urls = sorted({u for r in results if r.payload and r.payload.task == job.task
                       for u in evidence_urls(job, r.payload, self.rng)})
        checks = await asyncio.gather(*(self.verifier(u, must) for u in urls)) if urls and must else []
        verified = dict(zip(urls, checks))   # None = couldn't check (blocked, timeout): see tasks._evidence
        ref = await spot_task if spot_task else None
        scores, copies = score_task(job, results, ref, verified, self.cfg)
        self.state.record(scores, copies, self.cfg, task=job.task)
        self._pay(job, scores)
        self._track_fails(job, scores)
        self._log_data(job, results, scores, verified)
        return {"job": job.job_id, "task": job.task, "kind": job.kind, "engine": job.engine, "sched_key": job.sched_key,
                "scores": {u: round(s.score, 3) for u, s in scores.items()}, "copies": sorted(copies)}

    def _spot_cost(self, job: Job) -> float:
        return {"serp": self.cfg.COST_SERP_CHECK, "answer": self.cfg.COST_ANSWER_CHECK}.get(job.task, self.cfg.COST_OTHER_CHECK)

    def _spot_due(self, job: Job, miners: list[Neuron]) -> bool:
        """Per-miner daily floor (validator/spot.py), within the daily cost cap. Charges the check when due."""
        if self.spot_worker is None or job.task not in getattr(self.spot_worker, "tasks", ["answer"]):
            return False
        uids = [n.uid for n in miners]
        if not self.spot.want(job.task, uids):
            return False
        cost = self._spot_cost(job)
        if not self.costs.allow(f"spot_{job.task}", cost):
            return False
        self.spot.mark(job.task, uids)
        self.costs.charge(f"spot_{job.task}", cost)
        return True

    def _canary_spot_due(self, scores) -> bool:
        if self.cfg.CANARY_SPOT != "all_miss" or self.spot_worker is None:
            return False
        reasons = [s.reason for s in scores.values() if s.valid]
        if not reasons or any(r != "canary unanswerable" for r in reasons):   # someone hit it: no check needed
            return False
        day, n = self._canary_spots
        today = time.strftime("%Y-%m-%d", time.gmtime())
        n = n if day == today else 0
        if n >= self.cfg.CANARY_SPOT_MAX_DAY or not self.costs.allow("spot_canary", self.cfg.COST_ANSWER_CHECK):
            return False
        self._canary_spots = (today, n + 1)
        self.costs.charge("spot_canary", self.cfg.COST_ANSWER_CHECK)
        return True

    async def _spot_payload(self, job: Job) -> Payload | None:
        try:
            return await asyncio.wait_for(self.spot_worker.run(job.public()), timeout=job.deadline_s)
        except Exception as e:
            log.warning("spot check failed for %s: %r", job.job_id, e)
            return None

    def _log_data(self, job: Job, results: list[MinerResult], scores, verified: dict[str, bool]) -> None:
        now = time.time()
        with open(os.path.join(self.state_dir, "scores.jsonl"), "a") as f:
            for uid, s in scores.items():
                f.write(json.dumps({"t": now, "job": job.job_id, "task": job.task, "kind": job.kind, "engine": job.engine, "sched_key": job.sched_key,
                                    "uid": uid, "score": round(s.score, 4), "valid": s.valid, "reason": s.reason, "parts": s.parts}) + "\n")
        # product data for Optia: the full result of every valid miner, plus which evidence URLs checked out
        with open(os.path.join(self.state_dir, "data.jsonl"), "a") as f:
            for r in results:
                s = scores.get(r.uid)
                if not (s and s.valid and r.payload) or s.reason == "copy":
                    continue
                res = getattr(r.payload, {"serp": "serp_result"}.get(job.task, job.task))
                f.write(json.dumps({"t": now, "job": job.job_id, "task": job.task, "kind": job.kind, "sched_key": job.sched_key, "query": job.prompt,
                                    "engine": job.engine, "params": job.params, "location": job.location, "language": job.language,
                                    "uid": r.uid, "score": round(s.score, 4), "result": res.model_dump(mode="json") if res else None,
                                    "verified": {u: v for u, v in verified.items() if v is not None}}, ensure_ascii=False) + "\n")

    async def run_job(self, job: Job, miners: list[Neuron]) -> dict:
        if job.task == "humanizer":
            return await self.run_humanizer_job(job, miners)
        if job.task != "answer":
            return await self.run_data_job(job, miners)
        spot = self._spot_due(job, miners) if job.kind != "canary" else (
            self.cfg.CANARY_SPOT == "always_half" and self.spot_worker is not None and self.rng.random() < 0.5)
        spot_task = asyncio.create_task(self._spot(job)) if spot else None
        results = await self._collect(job, miners)
        ref = await spot_task if spot_task else None
        scores, copies = score_job(job, results, ref, self.cfg)
        if job.kind == "canary" and ref is None and self._canary_spot_due(scores):
            # every miner missed the canary: run it once ourselves, so a miss counts only if the answer is live
            ref = await self._spot(job)
            if ref is not None:
                scores, copies = score_job(job, results, ref, self.cfg)
        self.state.record(scores, copies, self.cfg, engine=job.engine if job.kind != "canary" else None)
        self._pay(job, scores)
        self._track_fails(job, scores)
        self._log(job, results, scores, ref)
        return {"job": job.job_id, "kind": job.kind, "engine": job.engine, "sched_key": job.sched_key,
                "scores": {u: round(s.score, 3) for u, s in scores.items()}, "copies": sorted(copies)}

    def _log(self, job: Job, results: list[MinerResult], scores, ref) -> None:
        now = time.time()
        with open(os.path.join(self.state_dir, "scores.jsonl"), "a") as f:
            for uid, s in scores.items():
                f.write(json.dumps({"t": now, "job": job.job_id, "kind": job.kind, "engine": job.engine, "sched_key": job.sched_key, "uid": uid,
                                    "score": round(s.score, 4), "valid": s.valid, "reason": s.reason, "parts": s.parts}) + "\n")
        if job.kind == "canary":
            return
        # product data for Optic: per valid answer, the brand ranks the validator extracted
        with open(os.path.join(self.state_dir, "answers.jsonl"), "a") as f:
            for r in results:
                s = scores.get(r.uid)
                if not (s and s.valid and r.payload) or s.reason == "copy":
                    continue
                for smp in r.payload.samples:
                    f.write(json.dumps({
                        "t": now, "job": job.job_id, "kind": job.kind, "sched_key": job.sched_key, "prompt": job.prompt, "engine": job.engine,
                        "model": smp.model, "location": job.location, "language": job.language, "uid": r.uid,
                        "ranks": mentions(smp.text, job.candidates, smp.citations) if job.candidates else {},
                        "citations": smp.citations, "text": smp.text,
                        "serp": [i.url for i in r.payload.serp], "score": round(s.score, 4),
                    }, ensure_ascii=False) + "\n")

    # ---------------- rounds and weights ----------------
    def _owner_uid(self, snap) -> int | None:
        """UID that receives the burn: the subnet owner's hotkey. None if the chain names an owner hotkey
        that is not registered, because then OWNER_UID could belong to someone else."""
        if not snap.owner_hotkey:
            return self.cfg.OWNER_UID
        for n in snap.neurons:
            if n.hotkey == snap.owner_hotkey:
                if n.uid != self.cfg.OWNER_UID:
                    log.warning("owner hotkey is UID %s, not SN47_OWNER_UID %s; burning to UID %s", n.uid, self.cfg.OWNER_UID, n.uid)
                return n.uid
        log.error("owner hotkey %s is not registered on netuid %s: weights are not set", snap.owner_hotkey, self.cfg.NETUID)
        return None

    def _treasury(self, snap) -> tuple[int | None, str]:
        """The Optia Treasury UID, checked against the chain. "unset" = no treasury configured (B = 1).
        Any mismatch returns None with the reason, and 1 - B then falls back to the owner UID."""
        hk, cold = self.cfg.TREASURY_HOTKEY, self.cfg.TREASURY_COLDKEY
        if not hk:
            return None, "unset"
        n = next((x for x in snap.neurons if x.hotkey == hk), None)
        if n is None:
            return None, "treasury hotkey not registered"
        owner_cold = snap.owner_cold()
        if hk == snap.owner_hotkey or (owner_cold and (n.coldkey == owner_cold or cold == owner_cold)):
            return None, "treasury is on the owner coldkey"
        if not cold or n.coldkey != cold:
            return None, "treasury hotkey's on-chain coldkey is not TREASURY_COLDKEY"
        if n.uid == self.burn_uid:
            return None, "treasury UID is the burn UID"
        return n.uid, "ok"

    def _is_miner(self, n: Neuron, me: str) -> bool:
        if not n.serving or n.hotkey == me or n.uid in (self.cfg.OWNER_UID, self.burn_uid, self.treasury_uid):
            return False
        return self.cfg.ALLOW_PRIVATE_IPS or is_public_ip(n.ip)   # never send jobs to private or loopback addresses

    async def round(self) -> list[dict]:
        """One round: read the chain, send JOBS_PER_ROUND jobs, wait for them, maybe set weights.
        1.1.12: rounds overlap (run_forever starts one every ROUND_INTERVAL_S, up to ROUNDS_IN_FLIGHT at once), so a
        slow miner or a slow proxy delays only its own round. The start of a round (chain read, bookkeeping, job
        choice) runs one at a time; the chain read runs in a thread so it never stalls jobs in flight."""
        out: list[dict] = []
        snap = None
        try:
            async with self._start_lock:
                snap, runs = await self._round_start()
            # one bad job (a malformed reply, a scoring bug) must never stop the round or the weights
            for r in await asyncio.gather(*runs, return_exceptions=True):
                if isinstance(r, BaseException):
                    log.error("job failed: %r", r)
                else:
                    out.append(r)
            if self.humanizer is not None and self.humanizer.due():
                async with self._batch_lock:
                    if self.humanizer.due():
                        await self.finish_humanizer()
        finally:
            if snap is not None:
                self.maybe_set_weights(max(snap.block, self._last_block))
            self.state.save(os.path.join(self.state_dir, "scores.json"))
        return out

    async def _round_start(self):
        snap = await asyncio.to_thread(self.chain.snapshot)
        if self._last_block:
            self.pool.add(snap.tao_in, snap.tao_in_emission, max(0, snap.block - self._last_block))
        else:
            self.pool.add(snap.tao_in)
        self._last_block = max(snap.block, self._last_block)
        self.snap = snap
        self.burn_uid = self._owner_uid(snap)
        self.treasury_uid, self.treasury_status = self._treasury(snap)
        if self.treasury_status not in ("ok", "unset"):
            log.error("Optia Treasury check failed (%s): 1 - B goes to the owner UID", self.treasury_status)
        elif self.treasury_status == "unset" and self.cfg.BURN_FORCE == 0.0:
            log.warning("Paid with no Optia Treasury pinned: outside miners get the whole miner slot (B = 1)")
        now = time.time()
        if snap.price > 0:
            self.prices.append((now, snap.price))
        self.prices = [x for x in self.prices if now - x[0] < self.cfg.PRICE_WINDOW_S]
        if 0 < snap.tao_in < self.cfg.KILL_POOL_TAO:
            log.error("KILL SWITCH ALERT: pool %.1f TAO < %.0f. Set SN47_BURN_FORCE=1.0 and tell Gordon.", snap.tao_in, self.cfg.KILL_POOL_TAO)
        self.state.sync(snap.neurons)
        me = self.keypair.ss58_address
        miners = [n for n in snap.neurons if self._is_miner(n, me)]
        runs = []
        if miners:
            await self.refresh_caps(miners)
            served = {t for n in miners if n.uid in self.caps for t in self.caps[n.uid][1].tasks}
            if self.humanizer is None or not self.humanizer.can_score(self.cfg.MINERS_PER_JOB):
                served.discard("humanizer")
            now = time.time()
            probes = {e: Job(kind="index", prompt="", engine=e) for e in self.jobs.engine_ids}
            self.jobs.live_engines = {e for e, pj in probes.items()
                                      if any(self.serves(n, pj) and not self.cooled(n.uid, f"answer:{e}", now) for n in miners)}
            jobs = self.jobs.make(self.cfg.JOBS_PER_ROUND, served)
            for j in jobs:
                able = [n for n in miners if self.serves(n, j) and not self.cooled(n.uid, self._fail_key(j), now)]
                if able:
                    runs.append(self.run_job(j, self.pick(able, self.cfg.MINERS_PER_JOB, j.task)))
        else:
            log.info("no serving miners at block %s", snap.block)
        return snap, runs

    def alpha_price(self) -> float:
        """The pool's average price over the last PRICE_WINDOW_S (1 h), else the config fallback."""
        return sum(p for _, p in self.prices) / len(self.prices) if self.prices else self.cfg.ALPHA_PRICE_TAO

    def tao_usd(self) -> float:
        t, usd = self._tao_usd
        if self.cfg.TAO_USD_URL and time.time() - t > 3600:
            try:
                r = httpx.get(self.cfg.TAO_USD_URL, timeout=5)
                r.raise_for_status()
                usd = float(r.json()["bittensor"]["usd"])
            except Exception as e:
                log.warning("TAO price fetch failed (%r), using %.2f", e, usd)
            self._tao_usd = (time.time(), usd)
        return usd

    def budget(self) -> dict:
        """B before the clamp = fair pay over 24 h / value of the miner slot per day (USD)."""
        fair = self.state.fair_pay_usd()
        price, usd = self.alpha_price(), self.tao_usd()
        slot_usd = self.cfg.MINER_SLOT_ALPHA_DAY * price * usd
        return {"fair_pay_usd_24h": round(fair, 4), "slot_alpha_day": self.cfg.MINER_SLOT_ALPHA_DAY, "alpha_price": price,
                "tao_usd": usd, "slot_usd_day": round(slot_usd, 2), "ratio": fair / slot_usd if slot_usd > 0 else 1.0}

    def allocation(self) -> tuple[Allocation, float, str, dict]:
        b, why = burn_fraction(self.pool, self.cfg)
        bud = self.budget()
        ratio = None if self.treasury_status == "unset" else bud["ratio"]
        alloc = self.state.allocate(b, self.cfg, burn_uid=self.burn_uid, treasury_uid=self.treasury_uid, budget=ratio)
        self.last_alloc = alloc
        return alloc, b, why, bud

    def current_weights(self) -> tuple[dict[int, float], float, str]:
        alloc, b, why, _ = self.allocation()
        return alloc.weights, b, why

    def maybe_set_weights(self, block: int, force: bool = False) -> bool:
        if not force and block - self.state.last_weights_block < self.cfg.WEIGHTS_INTERVAL_BLOCKS:
            return False
        if not force and block - self._last_weights_try < self.cfg.WEIGHTS_RETRY_BLOCKS:
            return False
        if self.burn_uid is None:
            return False
        self._last_weights_try = block
        alloc, b, why, bud = self.allocation()
        uids, vals = to_u16(alloc.weights)
        try:
            ok, msg = self.chain.set_weights(uids, vals)
        except Exception as e:   # btcli timeout or crash: log, retry after WEIGHTS_RETRY_BLOCKS
            ok, msg = False, f"set_weights raised {type(e).__name__}: {e}"
        rec = {"t": time.time(), "block": block, "burn": b, "burn_reason": why, "uids": uids, "weights": vals, "ok": ok, "msg": msg[-300:],
               "B": round(alloc.B, 4), "treasury_uid": alloc.treasury_uid, "treasury_status": self.treasury_status,
               "treasury_share": round(alloc.treasury_share, 4), "owner_share": round(alloc.owner_share, 4),
               "pools": {t: round(v, 4) for t, v in alloc.pools.items()}, "note": alloc.note,
               "fair_pay_usd_24h": bud["fair_pay_usd_24h"], "slot_alpha_day": bud["slot_alpha_day"],
               "alpha_price": bud["alpha_price"], "tao_usd": bud["tao_usd"],
               "humanizer_pool": round(alloc.hum_pool, 4), "humanizer_carry_in_day": round(alloc.hum_carry_in, 4),
               "humanizer_carry_out": round(alloc.hum_carry_out, 4), "humanizer_carry": round(self.state.hum_carry, 5)}
        with open(os.path.join(self.state_dir, "weights.jsonl"), "a") as f:
            f.write(json.dumps(rec) + "\n")
        log.info("weights at block %s burn=%.2f B=%.2f treasury=%.2f (%s) ok=%s", block, b, alloc.B, alloc.treasury_share, why, ok)
        if ok:
            self.state.last_weights_block = block
            self.state.settle_carry(alloc, self.cfg)
        try:   # the dashboard feed; never let it stop the weights loop
            publish.write(self.state_dir, publish.build_row(self.state_dir, self.state, alloc, bud, self.snap, self.cfg))
        except Exception as e:
            log.warning("publish failed: %r", e)
        return ok

    def leaderboard(self) -> list[dict]:
        w, _, _ = self.current_weights()
        now = time.time()
        rows = [{"uid": u, "hotkey": m.hotkey, "quality": round(m.quality, 3), "reliability": round(m.reliability, 3),
                 "treasury": u == self.treasury_uid,
                 "jobs_24h": len([t for t in m.jobs if now - t < 86_400]), "weight": round(w.get(u, 0.0), 4),
                 "tasks": {t: {"quality": round(m.q(t), 3), "jobs_24h": m.recent(t, now)} for t in TASKS if m.q(t) > 0 or m.recent(t, now)},
                 "last_reason": m.last_reason} for u, m in self.state.miners.items()]
        return sorted(rows, key=lambda r: -r["weight"])

    async def _round_logged(self) -> None:
        try:
            res = await self.round()
            log.info("round done: %d jobs", len(res))
        except Exception:
            log.exception("round failed")

    async def run_forever(self, rounds: int | None = None) -> None:
        """Start a round every ROUND_INTERVAL_S, with at most ROUNDS_IN_FLIGHT running at once (1 = the old
        one-after-another loop). rounds: stop after starting that many and let them finish (tests)."""
        inflight: set[asyncio.Task] = set()
        started = 0
        while rounds is None or started < rounds:
            while len(inflight) >= max(1, self.cfg.ROUNDS_IN_FLIGHT):
                await asyncio.wait(inflight, return_when=asyncio.FIRST_COMPLETED)
            t0 = time.time()
            task = asyncio.create_task(self._round_logged())
            inflight.add(task)
            task.add_done_callback(inflight.discard)
            started += 1
            if rounds is not None and started >= rounds:
                break
            await asyncio.sleep(max(min(1.0, self.cfg.ROUND_INTERVAL_S), self.cfg.ROUND_INTERVAL_S - (time.time() - t0)))
        if inflight:
            await asyncio.wait(inflight)
