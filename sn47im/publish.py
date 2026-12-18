"""The validator's public feed for the staff dashboard (optic /staff/sn47): state/public/daily.json + latest.json.

One row per UTC day, rewritten on every weights call (so the current day stays fresh), up to 120 days.
Format: side-session-notes rev5-contract.md. Any field may be null when not measured yet.
Serve state/public/ read-only (for example behind the owner validator's HTTPS proxy) and point the dashboard's
SN47_PUBLIC_URL at it. Nothing private goes in here: no keys, no texts, no hotkey-level stake data.
"""
from __future__ import annotations

import glob
import json
import os
import time

from . import __version__
from .config import CFG, Config
from .humanizer import DETECTORS

KEEP_DAYS = 120
BLOCKS_PER_DAY = 7200


def _day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t))


def _detector_rates(state_dir: str, day: str, cfg: Config = CFG) -> dict[str, float | None]:
    """Pass rate per detector over the rewrites that detector checked that day (the open detector sees every
    candidate, the paid ones only the day's top few). "all5" keeps its name for the dashboard: the share of fully
    checked rewrites (open + every paid detector) that passed all of them."""
    path = os.path.join(state_dir, "humanizer.jsonl")
    full = [cfg.HUMANIZER_OPEN_DETECTOR, *cfg.paid_top()]
    seen, passed, n_full, all_full, n = {d: 0 for d in DETECTORS}, {d: 0 for d in DETECTORS}, 0, 0, 0
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if _day(r.get("t", 0)) != day or not r.get("detectors"):
                    continue
                n += 1
                p = r.get("passed", {})
                for d in DETECTORS:
                    if d in p:
                        seen[d] += 1
                        passed[d] += bool(p[d])
                if all(d in p for d in full):
                    n_full += 1
                    all_full += all(p[d] for d in full)
    if not n:
        return {**{d: None for d in DETECTORS}, "all5": None, "n": 0}
    return {**{d: (round(passed[d] / seen[d], 4) if seen[d] else None) for d in DETECTORS},
            "all5": round(all_full / n_full, 4) if n_full else None, "n": n}


def _bench(state_dir: str, day: str) -> dict | None:
    """The day's self-run benchmark (sn47im/bench), else the most recent one within 2 days."""
    files = sorted(glob.glob(os.path.join(state_dir, "bench", "humanizer-*.json")))
    files = [f for f in files if os.path.basename(f)[10:20] <= day][-1:]
    if not files:
        return None
    try:
        d = json.load(open(files[0]))
    except (OSError, json.JSONDecodeError):
        return None
    sysd = d.get("systems", {})
    pick = lambda k: (sysd.get(k) or {}).get("composite")  # noqa: E731
    bypass = lambda k: (sysd.get(k) or {}).get("bypass")  # noqa: E731
    return {"label": d.get("label") or "self-run, HumanizerBench method", "comparable": d.get("comparable", True),
            "detectors": d.get("detectors"), "date": d.get("date"), "best_miner": pick("best_miner"),
            "ensemble": pick("ensemble"), "raw_draft": pick("raw_draft"),
            # 1.1.14: the Pangram run also benches the 2nd and 3rd ranked miners
            "miners": {k: pick(k) for k in ("miner_2", "miner_3") if pick(k) is not None},
            "bypass": {k: bypass(k) for k in ("best_miner", "miner_2", "miner_3", "ensemble", "raw_draft")
                       if bypass(k) is not None}}


def _humanizer_bar(state_dir: str) -> dict | None:
    from .humanizer_bar import ImprovementBar
    p = os.path.join(state_dir, "humanizer_bar.json")
    return ImprovementBar.load(p).public() if os.path.exists(p) else None


def _stake_rewards(state_dir: str) -> dict | None:
    files = sorted(glob.glob(os.path.join(state_dir, "stake_rewards", "payouts-*.json")))
    if not files:
        return None
    try:
        d = json.load(open(files[-1]))
    except (OSError, json.JSONDecodeError):
        return None
    return {"week": d.get("week"), "total_bonus_alpha": d.get("total_bonus_alpha"), "n_coldkeys": d.get("n_coldkeys")}


def build_row(state_dir: str, state, alloc, bud: dict, snap=None, cfg: Config = CFG, now: float | None = None) -> dict:
    now = now or time.time()
    day = _day(now)
    vol = state.window(now)
    tasks = ("answer", "serp", "keywords", "backlinks", "signals", "local", "humanizer")
    miner_burned = snap.miner_burned() if snap is not None else None
    return {
        "date": day, "version": __version__, "block": getattr(snap, "block", None), "t": round(now),
        "paid": alloc.burn < 1.0, "burn": alloc.burn,
        "B": round(alloc.B, 4), "treasury_share": round(alloc.treasury_share, 4), "owner_share": round(alloc.owner_share, 4),
        "treasury_uid": alloc.treasury_uid,
        # 1.1.17: what outside miners actually get (B minus any held-back humanizer pool, plus rollover paid out)
        "miners_share": round(max(0.0, 1.0 - alloc.treasury_share - alloc.owner_share), 4),
        "humanizer_carry": round(state.hum_carry, 5),
        "fair_pay_usd": bud.get("fair_pay_usd_24h"), "slot_alpha_day": bud.get("slot_alpha_day"),
        "slot_usd_day": bud.get("slot_usd_day"), "alpha_price_tao": bud.get("alpha_price"), "tao_usd": bud.get("tao_usd"),
        # passed work in the last 24 h; answer counts engine answers (3 per job), the rest count jobs
        "task_volumes": {t: int(vol.get(t, [0, 0])[0]) for t in tasks},
        "detector_pass_rates": _detector_rates(state_dir, day),
        "humanizer_bench": _bench(state_dir, day),
        # improvement ratchet: full pay only at or above the bar; pay factor = share of full humanizer pay earned
        "humanizer_bar": _humanizer_bar(state_dir),
        "humanizer_pay_factor": round(state.humanizer_pay_factor(cfg, now), 4),
        "stake_rewards": _stake_rewards(state_dir),
        "miner_burned": None if miner_burned is None else round(miner_burned, 4),
        "sn47_tao_per_day": round(snap.tao_in_emission * BLOCKS_PER_DAY, 4) if snap is not None and snap.tao_in_emission else None,
        "pool_tao": round(snap.tao_in, 3) if snap is not None and snap.tao_in else None,
        "_weights": {str(u): round(w, 6) for u, w in alloc.weights.items() if w > 0},
    }


def write(state_dir: str, row: dict) -> None:
    out = os.path.join(state_dir, "public")
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, "daily.json")
    rows = []
    if os.path.exists(path):
        try:
            rows = json.load(open(path))
        except (OSError, json.JSONDecodeError):
            rows = []
    weights = row.pop("_weights", {})
    rows = [r for r in rows if r.get("date") != row["date"]] + [row]
    rows = sorted(rows, key=lambda r: r["date"])[-KEEP_DAYS:]
    for name, data in (("daily.json", rows), ("latest.json", {**row, "weights": weights})):
        tmp = os.path.join(out, name + ".tmp")
        with open(tmp, "w") as f:
            json.dump(data, f, separators=(",", ":"))
        os.replace(tmp, os.path.join(out, name))
