"""Humanizer improvement ratchet: Optia pays full fair pay only for rewrites that keep up with the best work seen.

- e7: mean 7-day humanizer quality (EMA of job scores) of the top HUMANIZER_BAR_TOP (3) humanizer miners, the
  live stand-in for the top-3 ensemble.
- best: the highest e7 seen so far. bar = HUMANIZER_BAR_FRACTION (0.90) x best. It only ratchets up.
- A detector version change (any detector's model id, as the proxy reports it) or a scoring-rules change (RULES)
  resets the bar: scores under new detectors or rules are not comparable with the old ones. After a reset, e7 counts
  only rewrites scored since the reset (`since`), so the bar is 0 (full pay) until the next daily update.
- A rewrite scoring >= bar earns FAIR_PAY_MULT (1.5x) its unit cost; below it, HUMANIZER_BELOW_BAR_MULT (0.25x).
  The humanizer pool is scaled by the share of full pay it earned (state.humanizer_pay_factor); the rest goes with
  the surplus (1 - B) to the Optia Treasury.
- Updated once per UTC day (and at once on a version change). Kept in state/humanizer_bar.json, published daily.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field

from .config import CFG, Config
from .state import humanizer_ema

DAY = 86400.0
KEEP = 400
RULES = "2"   # humanizer scoring rules. Bump on any change that makes old scores incomparable (2 = 1.1.6 rules).


def _day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t))


def top_quality(state, cfg: Config = CFG, now: float | None = None, since: float = 0.0) -> float | None:
    """Mean 7-day humanizer quality of the top HUMANIZER_BAR_TOP miners with a scored rewrite in the last 7 days.
    since: only rewrites scored at or after it count (the last reset)."""
    now = now or time.time()
    qs = []
    for uid, m in state.miners.items():
        hs = [x for x in m.hs if x[0] >= since]
        if uid == cfg.OWNER_UID or not any(now - t < 7 * DAY for t, _ in hs):
            continue
        qs.append(humanizer_ema(hs, now, cfg.HUMANIZER_EMA_DAYS))
    if not qs:
        return None
    top = sorted(qs, reverse=True)[:max(1, cfg.HUMANIZER_BAR_TOP)]
    return sum(top) / len(top)


@dataclass
class ImprovementBar:
    path: str | None = None
    best: float = 0.0
    bar: float = 0.0
    e7: float | None = None
    day: str = ""
    sig: str = ""                                   # detector versions + rules the current best was measured under
    since: float = 0.0                              # last reset: e7 counts only rewrites scored from here on
    history: list[dict] = field(default_factory=list)

    @classmethod
    def load(cls, path: str | None) -> "ImprovementBar":
        b = cls(path=path)
        if path and os.path.exists(path):
            try:
                d = json.load(open(path))
                b.best, b.bar, b.e7 = float(d.get("best", 0)), float(d.get("bar", 0)), d.get("e7")
                b.day, b.sig, b.history = d.get("day", ""), d.get("sig", ""), list(d.get("history", []))
                b.since = float(d.get("since", 0.0))
            except (OSError, ValueError, TypeError):
                pass
        return b

    def save(self) -> None:
        if not self.path:
            return
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        d = {k: v for k, v in asdict(self).items() if k != "path"}
        d["history"] = d["history"][-KEEP:]
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(d, f, separators=(",", ":"))
        os.replace(tmp, self.path)

    @staticmethod
    def signature(versions: dict[str, str]) -> str:
        det = ",".join(f"{k}={v}" for k, v in sorted(versions.items()) if v)
        return f"{det};rules={RULES}" if det else ""   # no versions known yet: nothing to compare

    def update(self, state, cfg: Config = CFG, versions: dict[str, str] | None = None,
               now: float | None = None) -> bool:
        """Once per UTC day, or at once when a detector version or the scoring rules change. Returns True if it
        updated. A reset starts the bar from 0 and measures only rewrites scored after it."""
        now = now or time.time()
        day = _day(now)
        sig = self.signature(versions or {})
        changed = bool(sig and self.sig and sig != self.sig)
        if day == self.day and not changed:
            return False
        if changed:
            self.since = now               # new detectors or rules: old scores no longer count
        e7 = top_quality(state, cfg, now, self.since)
        if changed:
            self.best = e7 or 0.0          # nothing scored since the reset yet: 0, full pay until the next update
        elif e7 is not None:
            self.best = max(self.best, e7)
        if sig:
            self.sig = sig
        self.e7, self.day = e7, day
        self.bar = cfg.HUMANIZER_BAR_FRACTION * self.best
        self.history = [h for h in self.history if h.get("date") != day or changed] + [
            {"date": day, "t": round(now), "e7": None if e7 is None else round(e7, 4), "best": round(self.best, 4),
             "bar": round(self.bar, 4), "reset": changed}]
        self.save()
        return True

    def mult(self, score: float, cfg: Config = CFG) -> float:
        """Fair-pay multiple of unit cost for one rewrite."""
        return cfg.FAIR_PAY_MULT if score >= self.bar else cfg.HUMANIZER_BELOW_BAR_MULT

    def public(self) -> dict:
        return {"bar": round(self.bar, 4), "best": round(self.best, 4),
                "e7": None if self.e7 is None else round(self.e7, 4), "day": self.day, "since": round(self.since),
                "reset_today": bool(self.history and self.history[-1].get("date") == self.day
                                    and self.history[-1].get("reset"))}
