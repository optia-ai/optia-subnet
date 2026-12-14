"""Score one job across the k miners that ran it. Pure functions, no I/O.

accuracy  = (0.40 agreement + 0.25 spot + 0.15 citations + 0.10 serp) / 0.90
job_score = valid * (accuracy * (1 - w) + speed * w * [accuracy >= 0.5]) * copy_penalty,  w = 0.15 (rev 5)
Canary jobs: valid and the answer contains the known fact -> 1, else 0.
See DESIGN.md section 4.
"""
from __future__ import annotations

import statistics
import time
from dataclasses import dataclass, field
from itertools import combinations

from . import engines as eng
from .config import CFG, Config
from .extract import domains, mention_rates, norm, similarity
from .protocol import Job, Payload, SerpItem

W_AGREE, W_SPOT, W_CITE, W_SERP = 0.40, 0.25, 0.15, 0.10
W_ACC = W_AGREE + W_SPOT + W_CITE + W_SERP


@dataclass
class MinerResult:
    uid: int
    payload: Payload | None          # None = no commit / no reveal / hash mismatch
    latency_s: float = 0.0
    error: str | None = None


@dataclass
class Reference:
    """What the validator measured itself on a spot-checked job."""
    payload: Payload | None = None   # validator's own engine samples
    serp: list[SerpItem] = field(default_factory=list)


@dataclass
class JobScore:
    uid: int
    score: float
    valid: bool
    reason: str = ""
    parts: dict = field(default_factory=dict)
    canary: bool | None = None       # passed/failed a trust check (answer canary, or a data-task spot check), else None


def validate(job: Job, p: Payload | None, latency: float, cfg: Config = CFG, now: float | None = None) -> tuple[bool, str]:
    if p is None:
        return False, "no payload"
    now = now or time.time()
    if p.job_id != job.job_id:
        return False, "job_id mismatch"
    if p.engine != job.engine:
        return False, "engine mismatch"
    if len(p.samples) != job.samples:
        return False, f"expected {job.samples} samples, got {len(p.samples)}"
    if latency > job.deadline_s + cfg.TIMESTAMP_SLACK_S:
        return False, "late"
    engine = eng.get(job.engine)
    min_len = 1 if job.kind == "canary" else 20
    for i, s in enumerate(p.samples):
        if len(s.text.strip()) < min_len:
            return False, f"sample {i} empty"
        if s.started_at < job.issued_at - cfg.TIMESTAMP_SLACK_S or s.finished_at > now + cfg.TIMESTAMP_SLACK_S:
            return False, f"sample {i} timestamp outside job window"
        if s.finished_at < s.started_at:
            return False, f"sample {i} finished before it started"
        if not engine.accepts(s.model):
            return False, f"sample {i} model {s.model!r} is not engine {job.engine}"
    if job.kind != "canary":
        long_texts = [s.text for s in p.samples if len(s.text) >= 200]
        for a, b in combinations(long_texts, 2):
            if similarity(a, b, cfg.COPY_SHINGLE) >= cfg.SELF_DUP_THRESHOLD:
                return False, "samples are replays of one answer"
    return True, ""


def _rates(p: Payload, job: Job) -> dict[str, float]:
    return mention_rates([(s.text, s.citations) for s in p.samples], job.candidates)


def _agree(dist: float, cfg: Config = CFG) -> float:
    """Map a mention-rate distance to 0..1. Gaps up to AGREE_TOLERANCE are sampling noise (3 runs
    of a random engine); AGREE_TOLERANCE + AGREE_SCALE or more scores 0. Calibrate on live data."""
    return max(0.0, min(1.0, 1.0 - max(0.0, dist - cfg.AGREE_TOLERANCE) / cfg.AGREE_SCALE))


def _rate_distance(a: dict[str, float], b: dict[str, float]) -> float:
    """Mean absolute gap over brands either side mentions at all. 0 = same, 1 = opposite."""
    keys = [k for k in a if a[k] > 0 or b.get(k, 0) > 0]
    if not keys:
        return 0.0
    return sum(abs(a[k] - b.get(k, 0.0)) for k in keys) / len(keys)


def _median_rates(vs: list[dict[str, float]]) -> dict[str, float]:
    keys = vs[0].keys()
    return {k: statistics.median(v[k] for v in vs) for k in keys}


def _cite_domains(p: Payload) -> set[str]:
    return domains([u for s in p.samples for u in s.citations])


def _serp_domains(items: list[SerpItem]) -> set[str]:
    return domains([i.url for i in sorted(items, key=lambda x: x.rank)[:10]])


def clip01(x: float) -> float:
    """Clamp to 0..1. NaN becomes 0 (plain min/max would turn NaN into 1)."""
    if x != x:
        return 0.0
    return max(0.0, min(1.0, x))


def _speed(latency: float, deadline: float) -> float:
    f = latency / deadline if deadline > 0 else 1.0
    if f <= 0.25:
        return 1.0
    return max(0.3, 1.0 - 0.7 * (f - 0.25) / 0.75)


def speed_score(latency: float, target: float, deadline: float) -> float:
    """Rev 5: 1.0 at or under the task's target time, falling linearly to 0 at the deadline."""
    if latency != latency:
        return 0.0
    if latency <= target:
        return 1.0
    if deadline <= target:
        return 0.0
    return clip01(1.0 - (latency - target) / (deadline - target))


def with_speed(accuracy: float, speed: float, task: str, cfg: Config = CFG) -> float:
    """score = accuracy * (1 - w) + speed * w, where speed only counts if the result is accurate."""
    w = cfg.speed_weight(task)
    gate = 1.0 if accuracy >= cfg.SPEED_ACCURACY_MIN else 0.0
    return clip01(accuracy * (1 - w) + speed * w * gate)


def _overlap_score(mine: set, other: set, full_at: float) -> float:
    if not mine and not other:
        return 0.5
    if not other:
        return 0.5
    if not mine:
        return 0.0
    return min(1.0, (len(mine & other) / len(mine | other)) / full_at)


def find_copies(valid: dict[int, Payload], cfg: Config = CFG) -> set[tuple[int, int]]:
    """Pairs of miners whose answer texts are near-identical. Real engine runs never are."""
    pairs = set()
    for (u1, p1), (u2, p2) in combinations(sorted(valid.items()), 2):
        if any(
            len(a.text) >= 80 and len(b.text) >= 80 and similarity(a.text, b.text, cfg.COPY_SHINGLE) >= cfg.COPY_THRESHOLD
            for a in p1.samples
            for b in p2.samples
        ):
            pairs.add((u1, u2))
    return pairs


def score_job(job: Job, results: list[MinerResult], ref: Reference | None = None, cfg: Config = CFG,
              now: float | None = None) -> tuple[dict[int, JobScore], set[tuple[int, int]]]:
    out: dict[int, JobScore] = {}
    valid: dict[int, Payload] = {}
    for r in results:
        ok, why = validate(job, r.payload, r.latency_s, cfg, now)
        if ok:
            valid[r.uid] = r.payload
        else:
            out[r.uid] = JobScore(r.uid, 0.0, False, r.error or why, canary=(False if job.kind == "canary" else None))

    if job.kind == "canary":
        # Comparative: a miss only counts against a miner when someone else on the job (or the
        # validator's own run) got it right, so an engine that genuinely can't answer punishes nobody.
        expect = [norm(e) for e in job.canary_expect]
        hit_of = lambda p: all(any(e in norm(s.text) for e in expect) for s in p.samples)  # noqa: E731
        hits = {uid: hit_of(p) for uid, p in valid.items()}
        answerable = any(hits.values()) or bool(ref and ref.payload and hit_of(ref.payload))
        for uid, hit in hits.items():
            if hit:
                out[uid] = JobScore(uid, 1.0, True, "", canary=True)
            elif answerable:
                out[uid] = JobScore(uid, 0.0, True, "canary miss", canary=False)
            else:
                out[uid] = JobScore(uid, 0.6, True, "canary unanswerable", canary=None)
        return out, set()

    copies = find_copies(valid, cfg)
    copied = {u for pair in copies for u in pair}
    lat = {r.uid: r.latency_s for r in results}
    rates = {u: _rates(p, job) for u, p in valid.items()} if job.candidates else {}
    ref_rates = _rates(ref.payload, job) if (ref and ref.payload and job.candidates) else None
    ref_serp = _serp_domains(ref.serp) if (ref and ref.serp) else None

    # a spot fail on an answer job needs the validator's own run to be corroborated by another miner on the job,
    # so one odd validator run (an engine update, a flaky search) never strikes honest miners
    spot_by = {u: _agree(_rate_distance(rates[u], ref_rates), cfg) for u in valid} if ref_rates is not None else {}
    for uid, p in valid.items():
        if spot_by and spot_by[uid] < cfg.SPOT_FAIL_BELOW_ANSWER and any(
                v >= 0.5 for o, v in spot_by.items() if o != uid and o not in copied):
            out[uid] = JobScore(uid, 0.0, False, "failed spot check", parts=dict(spot=round(spot_by[uid], 3), spot_checked=True),
                                canary=False)
            continue
        others = [o for o in valid if o != uid and o not in copied]
        # agreement with the other miners (copiers excluded from the consensus)
        if job.candidates and others:
            agreement = _agree(_rate_distance(rates[uid], _median_rates([rates[o] for o in others])), cfg)
        elif others:
            agreement = _overlap_score(_cite_domains(p), set().union(*(_cite_domains(valid[o]) for o in others)), 0.5)
        else:
            agreement = 0.6  # alone on the job: neutral, spot checks decide
        spot = _agree(_rate_distance(rates[uid], ref_rates), cfg) if ref_rates is not None else agreement
        cites = _overlap_score(_cite_domains(p), set().union(*(_cite_domains(valid[o]) for o in others)) if others else set(), 0.5)
        mine_serp = _serp_domains(p.serp)
        if ref_serp is not None:
            serp = _overlap_score(mine_serp, ref_serp, 0.7)
        elif others:
            serp = _overlap_score(mine_serp, set().union(*(_serp_domains(valid[o].serp) for o in others)), 0.7)
        else:
            serp = 0.5 if mine_serp else 0.0
        speed = speed_score(lat.get(uid, job.deadline_s), cfg.speed_target("answer"), job.deadline_s)
        accuracy = (W_AGREE * agreement + W_SPOT * spot + W_CITE * cites + W_SERP * serp) / W_ACC
        s = with_speed(accuracy, speed, "answer", cfg)
        penalty = cfg.COPY_PENALTY if uid in copied else 1.0
        out[uid] = JobScore(
            uid, clip01(s * penalty), True, "copy" if uid in copied else "",
            parts=dict(agreement=round(agreement, 3), spot=round(spot, 3), citations=round(cites, 3),
                       serp=round(serp, 3), speed=round(speed, 3), copy=uid in copied, spot_checked=ref is not None),
        )
    return out, copies
