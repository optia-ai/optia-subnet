"""Scoring for the data tasks (serp, keywords, backlinks, local, signals). Pure functions, no I/O.

The answer task is scored in scoring.py. Every data task follows the same shape:

  job_score = valid * (weighted parts) , each part in 0..1

- valid: the result matches the job, is fresh (fetched after the job was issued) and is not empty.
- agreement: how close the miner is to the other miners on the same job (copiers can't exist inside one
  job because of commit-reveal, so consensus is the main check).
- spot: on spot-checked jobs, closeness to the validator's own fetch. Falls back to agreement.
- verified: for tasks that return evidence URLs (backlinks, signals), the validator fetches a sample of
  them first and passes the results in `verified` (url -> True/False). Invented evidence fails here.
- speed (rev 5): score = accuracy x (1 - w) + speed x w, speed only if accuracy >= 0.5. w = 25% serp, 15% others.

See DESIGN.md section 4.2.
"""
from __future__ import annotations

import math
import statistics
import time
from collections import Counter

from .config import CFG, Config
from .extract import domain, domains, jaccard, norm
from .protocol import Job, Payload, Place, SerpResult
from .scoring import JobScore, MinerResult, _overlap_score, clip01, speed_score, with_speed

DATA_TASKS = ("serp", "keywords", "backlinks", "local", "signals")
MIN_PRECISION = 0.6        # share of sampled evidence URLs that must check out, else the job scores 0
VERIFY_PER_MINER = 5       # evidence URLs the validator fetches per miner per job
MAX_UNKNOWN = 0.5          # over this share of sampled evidence URLs the validator couldn't check, the job scores 0
UNKNOWN_CREDIT = 0.5       # an unchecked URL (blocked, timeout) counts as half a pass


def _result(task: str, p: Payload):
    return {"serp": p.serp_result, "keywords": p.keywords, "backlinks": p.backlinks,
            "local": p.local, "signals": p.signals}.get(task)


def validate_task(job: Job, p: Payload | None, latency: float, cfg: Config = CFG, now: float | None = None) -> tuple[bool, str]:
    if p is None:
        return False, "no payload"
    now = now or time.time()
    if p.job_id != job.job_id:
        return False, "job_id mismatch"
    if p.task != job.task:
        return False, "task mismatch"
    if latency > job.deadline_s + cfg.TIMESTAMP_SLACK_S:
        return False, "late"
    r = _result(job.task, p)
    if r is None:
        return False, f"no {job.task} result"
    if r.fetched_at < job.issued_at - cfg.TIMESTAMP_SLACK_S or r.fetched_at > now + cfg.TIMESTAMP_SLACK_S:
        return False, "fetched outside the job window (cached data)"
    if job.task == "serp":
        if r.engine != job.engine:
            return False, "search engine mismatch"
        if job.engine == "google_ai_mode":
            if not (r.ai_overview and r.ai_overview.present and len(r.ai_overview.text) >= 40):
                return False, "no AI Mode answer"
        elif not r.organic:
            return False, "no organic results"
        ranks = [i.rank for i in r.organic]
        if len(set(ranks)) != len(ranks):
            return False, "duplicate ranks"
    elif job.task == "keywords":
        want = {norm(k) for k in job.params.get("keywords", [])}
        got = {norm(row.keyword) for row in r.rows}
        if want and len(want & got) < 0.8 * len(want):
            return False, "missing requested keywords"
    elif job.task == "backlinks":
        if domain(r.target) != domain(job.params.get("target", "")):
            return False, "target mismatch"
    elif job.task == "signals":
        if domain(r.domain) != domain(job.params.get("domain", "")):
            return False, "domain mismatch"
    return True, ""


# ---------------- helpers ----------------
def _log_close(a: float | None, b: float | None, width: float = 1.0) -> float:
    """1 when equal, 0 when a decade (width) apart on a log scale. None vs value scores 0; None vs None 0.5."""
    if a is None and b is None:
        return 0.5
    if a is None or b is None:
        return 0.0
    return clip01(1.0 - abs(math.log10(max(0.0, a) + 10) - math.log10(max(0.0, b) + 10)) / width)


def _best(scores: list[float], default: float = 0.6) -> float:
    """Agreement with the closest peer. One faker on a job can't drag an honest miner down, and a faker
    only scores if it matches a real miner's data."""
    return max(scores) if scores else default


def _majority(vals: list) -> object:
    v = [x for x in vals if x is not None]
    return Counter(v).most_common(1)[0][0] if v else None


def _top_domains(r: SerpResult, n: int = 10) -> set[str]:
    return domains([i.url for i in sorted(r.organic, key=lambda x: x.rank)[:n]])


def _names(places: list[Place]) -> set[str]:
    return {norm(p.name) for p in places if p.name}


def _gate(core: float) -> float:
    """Extras (completeness, features, speed) only pay when the core data is right: full at core >= 0.5."""
    return min(1.0, max(0.0, core) / 0.5)


def _fill(values: list) -> float:
    return sum(1 for v in values if v not in (None, [], "")) / max(1, len(values))


def _clear_majority(vals: list) -> object:
    """Most common non-None value; None when there are no votes or the top two tie (no order-based winner)."""
    top = Counter(x for x in vals if x is not None).most_common(2)
    if not top or (len(top) == 2 and top[0][1] == top[1][1]):
        return None
    return top[0][0]


def _ai_seen(r) -> bool | None:
    """True/False if the miner checked for an AI overview, None if it didn't."""
    return None if r is None or r.ai_overview is None else bool(r.ai_overview.present)


# ---------------- per task ----------------
def _score_serp(uid, r, others, ref) -> tuple[float, dict]:
    agree = _best([_overlap_score(_top_domains(r), _top_domains(o), 0.7) for o in others])
    spot = _overlap_score(_top_domains(r), _top_domains(ref), 0.7) if ref else agree
    # AI overview presence must match the majority of miners that checked for one. ai_overview None = not checked
    # (unknown, left out of the vote); AiOverview(present=False) = checked, none shown. No vote or no check = 0.6.
    mine_ai = _ai_seen(r)
    maj = _clear_majority([_ai_seen(o) for o in others] + ([_ai_seen(ref)] if ref else []))
    feat = 0.6 if maj is None or mine_ai is None else (1.0 if mine_ai == maj else 0.0)
    if mine_ai and maj:
        src = domains([s.url for s in r.ai_overview.sources])
        feat = 0.5 * feat + 0.5 * _best([_overlap_score(src, domains([s.url for s in o.ai_overview.sources]), 0.5)
                                         for o in others if o.ai_overview and o.ai_overview.present])
    paa = [jaccard({norm(q) for q in r.people_also_ask}, {norm(q) for q in o.people_also_ask}) for o in others if o.people_also_ask or r.people_also_ask]
    extras = statistics.mean(paa) if paa else 0.6
    if r.engine == "google_ai_mode":   # the answer is the AI block: weight sources over organic
        core = max(agree, spot, feat)
        return 0.25 * agree + 0.15 * spot + 0.45 * feat + 0.15 * extras * _gate(core), dict(agreement=agree, spot=spot, ai=feat, paa=extras)
    g = _gate(max(agree, spot))
    return 0.45 * agree + 0.20 * spot + (0.20 * feat + 0.15 * extras) * g, dict(agreement=agree, spot=spot, ai=feat, paa=extras)


def _cpc_close(a: float | None, b: float | None) -> float:
    return 1.0 - min(1.0, abs((a or 0) - (b or 0)) / max(0.5, b or 0))


def _numbers_close(m, p) -> float | None:
    """How close my volume, AI volume and CPC are to one peer's, over the numbers we BOTH report (weights
    0.6 / 0.2 / 0.2, renormalised). None when we share none: one side's number can't confirm or contradict the
    other's. 1.1.7: a missing number costs completeness only, so one unconfirmed number never zeroes a peer."""
    parts = []
    if p.volume is not None and m.volume is not None:
        parts.append((0.6, _log_close(m.volume, p.volume)))
    if p.ai_volume is not None and m.ai_volume is not None:
        parts.append((0.2, _log_close(m.ai_volume, p.ai_volume)))
    if p.cpc is not None and m.cpc is not None:
        parts.append((0.2, _cpc_close(m.cpc, p.cpc)))
    if not parts:
        return None
    return sum(w * v for w, v in parts) / sum(w for w, _ in parts)


def _score_keywords(uid, r, others, ref, job) -> tuple[float, dict]:
    want = [norm(k) for k in job.params.get("keywords", [])] or [norm(x.keyword) for x in r.rows]
    mine = {norm(x.keyword): x for x in r.rows}
    rows_of = [{norm(x.keyword): x for x in o.rows} for o in others]
    ref_rows = {norm(x.keyword): x for x in ref.rows} if ref else None
    closes, spots, fills, ac = [], [], [], []
    for k in want:
        m = mine.get(k)
        if m is None:
            closes.append(0.0)
            fills.append(0.0)
            continue
        peers = [ro[k] for ro in rows_of if k in ro]
        checks = peers + ([ref_rows[k]] if ref_rows and k in ref_rows else [])
        if peers:
            c = [x for x in (_numbers_close(m, p) for p in peers) if x is not None]
            if c:   # only peers that report numbers vote; a peer with none says nothing about mine
                closes.append(max(c))
            ac.append(_best([jaccard({norm(a) for a in m.autocomplete}, {norm(a) for a in p.autocomplete}) for p in peers]))
        if ref_rows and k in ref_rows and ref_rows[k].volume is not None:   # a reference without volumes can't check them
            spots.append(_log_close(m.volume, ref_rows[k].volume))
        # numbers only count as complete once another miner (or the reference) confirms them
        vol = m.volume if any(o.volume is not None and _log_close(m.volume, o.volume) >= 0.5 for o in checks) else None
        aiv = m.ai_volume if any(o.ai_volume is not None and _log_close(m.ai_volume, o.ai_volume) >= 0.5 for o in checks) else None
        cpc = m.cpc if m.cpc is not None and any(o.cpc is not None and _cpc_close(m.cpc, o.cpc) >= 0.5 for o in checks) else None
        fills.append(_fill([vol, m.monthly if len(m.monthly) == 12 and vol is not None else None, cpc, m.competition, m.intent, aiv, m.autocomplete]))
    agree = statistics.mean(closes) if closes and others else 0.6
    spot = statistics.mean(spots) if spots else agree
    complete = statistics.mean(fills) if fills else 0.0
    n_ideas = int(job.params.get("ideas", 0))
    ideas = min(1.0, len({norm(x.keyword) for x in r.ideas}) / n_ideas) if n_ideas else 1.0
    auto = statistics.mean(ac) if ac else 0.6
    s = 0.35 * agree + 0.15 * spot + (0.20 * complete + 0.10 * ideas + 0.05 * auto) * _gate(max(agree, spot))
    return s / 0.85, dict(agreement=agree, spot=spot, complete=complete, ideas=ideas, autocomplete=auto)


def _evidence(urls: list[str], verified: dict[str, bool | None]) -> tuple[float | None, float]:
    """(precision, unknown share) over this miner's sampled URLs. verified: True/False, or None when the validator
    couldn't check the page (blocked, timeout, 5xx). An unknown counts as UNKNOWN_CREDIT of a pass, so blocked or
    unreachable evidence is never free."""
    checked = [verified[u] for u in urls if u in verified]
    if not checked:
        return None, 0.0
    unknown = sum(1 for c in checked if c is None)
    return (sum(1 for c in checked if c) + UNKNOWN_CREDIT * unknown) / len(checked), unknown / len(checked)


def _precision(urls: list[str], verified: dict[str, bool | None]) -> float | None:
    return _evidence(urls, verified)[0]


def _score_backlinks(uid, r, others, verified, verified_domains) -> tuple[float, dict]:
    prec = _precision([lk.source_url for lk in r.links], verified)
    mine = domains([lk.source_url for lk in r.links])
    union = verified_domains or mine
    coverage = min(1.0, len(mine & union) / max(1, len(union)) / 0.6) if union else 0.0
    counts = _best([_log_close(r.referring_domains, o.referring_domains, 1.5) for o in others])
    p = 0.6 if prec is None else prec
    return (0.45 * p + 0.30 * coverage + 0.10 * counts) / 0.85, dict(precision=prec, coverage=coverage, counts=counts)


def _score_local(uid, r, others, ref, asked: bool = True) -> tuple[float, dict]:
    """asked: the job names a business (params.business). 1.1.7: when it doesn't, the business field is ignored for
    everyone, so sending one nobody asked for neither helps its sender nor hurts the miners who leave it out."""
    pack = _best([_overlap_score(_names(r.pack[:10]), _names(o.pack[:10]), 0.7) for o in others])
    if ref:
        pack = 0.5 * pack + 0.5 * _overlap_score(_names(r.pack[:10]), _names(ref.pack[:10]), 0.7)
    b = r.business if asked else None
    obs = ([o.business for o in others if o.business] + ([ref.business] if ref and ref.business else [])) if asked else []
    if b and obs:
        def match(o: Place) -> float:
            rating = float(b.rating is not None and o.rating is not None and abs(b.rating - o.rating) <= 0.15)
            reviews = float(b.reviews is not None and o.reviews is not None and abs(b.reviews - o.reviews) <= max(5, 0.1 * o.reviews))
            claimed = 0.6 if o.claimed is None else float(b.claimed == o.claimed)
            return (rating + reviews + claimed) / 3
        biz = _best([match(o) for o in obs])
    elif b is None and not obs:
        biz = 0.6
    else:
        biz = 0.0 if obs else 0.6
    complete = _fill([b.website, b.phone, b.address, b.rating, b.reviews, b.categories, b.claimed]) if b else 0.3
    return (0.35 * pack + 0.35 * biz + 0.15 * complete * _gate(max(pack, biz))) / 0.85, dict(pack=pack, business=biz, complete=complete)


def _signal_urls(r) -> list[str]:
    return [p.url for p in r.review_profiles] + r.reddit_urls + r.listicle_urls + r.youtube_urls + ([r.wikipedia_url] if r.wikipedia_url else [])


def _score_signals(uid, r, others, verified, verified_all) -> tuple[float, dict]:
    urls = _signal_urls(r)
    prec = _precision(urls, verified)
    mine = {u for u in urls if verified.get(u, True) is not False}
    coverage = min(1.0, len(mine & verified_all) / max(1, len(verified_all)) / 0.5) if verified_all else (0.6 if not urls else 0.5)
    flags = []
    for attr in ("llms_txt", "sitemap"):
        maj = _majority([getattr(o, attr) for o in others])
        if maj is not None:
            flags.append(float(getattr(r, attr) == maj))
    if others:
        flags.append(_best([_overlap_score(set(r.schema_types), set(o.schema_types), 0.7) for o in others]))
        flags.append(_best([_overlap_score(set(r.ai_bots_blocked), set(o.ai_bots_blocked), 0.7) for o in others]))
        wiki = _majority([bool(o.wikipedia_url) for o in others])
        flags.append(float(bool(r.wikipedia_url) == wiki))
    agree = statistics.mean(flags) if flags else 0.6
    p = 0.6 if prec is None else prec
    return (0.35 * p + 0.25 * coverage + 0.25 * agree) / 0.85, dict(precision=prec, coverage=coverage, agreement=agree)


def _spot_check(job: Job, r, ref, cfg: Config) -> bool | None:
    """Pass/fail against the validator's own fetch, for the tasks where one fetch is a reliable truth:
    organic results on google, bing and yahoo. None when there is no usable reference."""
    if ref is None or job.task != "serp" or job.engine == "google_ai_mode" or not getattr(ref, "organic", None):
        return None
    return _overlap_score(_top_domains(r), _top_domains(ref), 0.7) >= cfg.SPOT_FAIL_BELOW


# ---------------- evidence sampling (the validator fetches these before scoring) ----------------
def evidence_urls(job: Job, p: Payload, rng, n: int = VERIFY_PER_MINER) -> list[str]:
    if job.task == "backlinks" and p.backlinks:
        urls = [lk.source_url for lk in p.backlinks.links]
    elif job.task == "signals" and p.signals:
        urls = _signal_urls(p.signals)
    else:
        return []
    urls = list(dict.fromkeys(urls))
    return rng.sample(urls, min(n, len(urls)))


def evidence_must_contain(job: Job) -> list[str]:
    """What a fetched evidence page must hold: a real link to the target domain ("link:<domain>", backlinks),
    or the brand name or domain in its text (signals)."""
    if job.task == "backlinks":
        t = domain(job.params.get("target", ""))
        return [f"link:{t}"] if t else []
    if job.task == "signals":
        return [job.params.get("brand", ""), domain(job.params.get("domain", ""))]
    return []


# ---------------- entry point ----------------
def find_data_copies(valid: dict[int, object]) -> set[tuple[int, int]]:
    """Byte-identical results, fetch time included. Two independent fetches never share a timestamp,
    so this catches one fetch reported by two hotkeys (one operator)."""
    seen: dict[str, int] = {}
    pairs = set()
    for uid in sorted(valid):
        key = valid[uid].model_dump_json()
        if key in seen:
            pairs.add((seen[key], uid))
        else:
            seen[key] = uid
    return pairs


def score_task(job: Job, results: list[MinerResult], ref: Payload | None = None, verified: dict[str, bool] | None = None,
               cfg: Config = CFG, now: float | None = None) -> tuple[dict[int, JobScore], set[tuple[int, int]]]:
    verified = verified or {}
    out: dict[int, JobScore] = {}
    valid: dict[int, object] = {}
    for r in results:
        ok, why = validate_task(job, r.payload, r.latency_s, cfg, now)
        if ok:
            valid[r.uid] = _result(job.task, r.payload)
        else:
            out[r.uid] = JobScore(r.uid, 0.0, False, r.error or why)
    ref_r = _result(job.task, ref) if ref else None
    lat = {r.uid: r.latency_s for r in results}

    # evidence gate: invented links or URLs zero the job
    if job.task in ("backlinks", "signals"):
        for uid in list(valid):
            urls = [lk.source_url for lk in valid[uid].links] if job.task == "backlinks" else _signal_urls(valid[uid])
            prec, unknown = _evidence(urls, verified)
            if unknown > MAX_UNKNOWN:
                out[uid] = JobScore(uid, 0.0, False, f"evidence unverifiable ({unknown:.0%} of sampled URLs could not be checked)")
                del valid[uid]
            elif prec is not None and prec < MIN_PRECISION:
                out[uid] = JobScore(uid, 0.0, False, f"evidence failed ({prec:.0%} of sampled URLs checked out)")
                del valid[uid]
    verified_ok = {u for u, ok in verified.items() if ok is True}
    vdomains = domains(list(verified_ok))
    copies = find_data_copies(valid)
    copied = {u for pair in copies for u in pair}
    # miners far from the validator's own fetch are out of the consensus, so a ring can't outvote an honest miner
    checks = {uid: _spot_check(job, r, ref_r, cfg) for uid, r in valid.items()}
    # 1.1.13: a spot fail needs another miner on the job (not a copier) to match the validator's fetch, as on answer
    # jobs. If nobody matches, the validator's own fetch is the outlier (a provider glitch): it is ignored for this job.
    if checks and not any(c is True for u, c in checks.items() if u not in copied):
        checks = {uid: None for uid in checks}
        ref_r = None
    failed = {uid for uid, c in checks.items() if c is False}

    for uid, r in valid.items():
        others = [valid[o] for o in valid if o != uid and o not in copied and o not in failed]
        if job.task == "serp":
            s, parts = _score_serp(uid, r, others, ref_r)
        elif job.task == "keywords":
            s, parts = _score_keywords(uid, r, others, ref_r, job)
        elif job.task == "backlinks":
            s, parts = _score_backlinks(uid, r, others, verified, vdomains)
        elif job.task == "local":
            s, parts = _score_local(uid, r, others, ref_r, asked=bool(job.params.get("business")))
        else:
            s, parts = _score_signals(uid, r, others, verified, verified_ok)
        speed = speed_score(lat.get(uid, job.deadline_s), cfg.speed_target(job.task), job.deadline_s)
        total = with_speed(s, speed, job.task, cfg)   # every task's parts sum to 1 before this; speed only if accurate
        penalty = cfg.COPY_PENALTY if uid in copied else 1.0
        parts = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in parts.items()}
        check = checks[uid]
        if check is False:
            # Far from the validator's own fetch: the data is not real. Score 0, keep it out of the product
            # data, and count it against reliability (like a failed canary), so a ring of colluding fakers
            # that agree with each other still loses every pool.
            out[uid] = JobScore(uid, 0.0, False, "failed spot check", canary=False,
                                parts=dict(parts, spot_checked=True, ref_top=sorted(_top_domains(ref_r))))
            continue
        out[uid] = JobScore(uid, clip01(total * penalty), True, "copy" if uid in copied else "",
                            parts=dict(parts, speed=round(speed, 3), copy=uid in copied, spot_checked=ref is not None), canary=check)
    return out, copies
