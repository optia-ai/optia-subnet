"""Daily spend meter for the validator's paid calls (spot checks, paid detectors, judge, benchmark).

Hard cap: COST_CAP_USD_DAY per UTC day. `allow()` says whether a call that may cost `usd` fits; past the cap
the caller skips the paid call and the meter logs it once per kind per day. Spend is persisted in
`<state_dir>/costs.json`, so a restart does not reset the cap. Estimates use the prices in config.py.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time

from .config import CFG, Config

log = logging.getLogger("sn47.costs")


def utc_day(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now if now is not None else time.time()))


def words(text: str) -> int:
    return len(text.split())


class CostMeter:
    def __init__(self, path: str | None = None, cfg: Config = CFG, cap: float | None = None, others: list[str] | None = None):
        self.path = path
        self.others = list(others or [])   # other meters' files (another process) that share this cap
        self.cfg = cfg
        self.cap = cfg.COST_CAP_USD_DAY if cap is None else cap
        self._lock = threading.Lock()
        self.day = utc_day()
        self.spent: dict[str, float] = {}
        self.calls: dict[str, int] = {}
        self.skipped: dict[str, int] = {}
        self._load()

    def _load(self) -> None:
        if not self.path or not os.path.exists(self.path):
            return
        try:
            d = json.load(open(self.path))
        except Exception:
            return
        if d.get("day") == self.day:
            self.spent = {k: float(v) for k, v in d.get("spent", {}).items()}
            self.calls = {k: int(v) for k, v in d.get("calls", {}).items()}
            self.skipped = {k: int(v) for k, v in d.get("skipped", {}).items()}

    def _save(self) -> None:
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.summary(), f)
        os.replace(tmp, self.path)

    def _roll(self, now: float | None) -> None:
        day = utc_day(now)
        if day != self.day:
            self.day, self.spent, self.calls, self.skipped = day, {}, {}, {}

    def _others_total(self) -> float:
        t = 0.0
        for p in self.others:
            try:
                d = json.load(open(p))
            except Exception:
                continue
            if d.get("day") == self.day:
                t += float(d.get("spent_usd", 0.0))
        return t

    @property
    def own(self) -> float:
        return sum(self.spent.values())

    @property
    def total(self) -> float:
        return self.own + self._others_total()

    def allow(self, kind: str, usd: float, now: float | None = None) -> bool:
        """True if a call of about `usd` fits under today's cap. A False is logged once per kind per day."""
        with self._lock:
            self._roll(now)
            if self.total + usd <= self.cap + 1e-9:
                return True
            n = self.skipped.get(kind, 0)
            self.skipped[kind] = n + 1
            if n == 0:
                log.warning("COST CAP: $%.2f of $%.2f spent today; skipping paid %s calls until 00:00 UTC",
                            self.total, self.cap, kind)
            self._save()
            return False

    def charge(self, kind: str, usd: float, now: float | None = None) -> None:
        if usd <= 0:
            return
        with self._lock:
            self._roll(now)
            self.spent[kind] = self.spent.get(kind, 0.0) + usd
            self.calls[kind] = self.calls.get(kind, 0) + 1
            self._save()

    def summary(self) -> dict:
        return {"day": self.day, "cap_usd": self.cap, "spent_usd": round(self.own, 4),
                "spent": {k: round(v, 4) for k, v in self.spent.items()}, "calls": dict(self.calls),
                "skipped": dict(self.skipped)}
