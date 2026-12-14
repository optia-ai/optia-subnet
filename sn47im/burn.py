"""Pool-gated burn fraction (DESIGN.md section 6, from the 60-day plan).

  pool < 120 TAO or not up over 7 days            -> 1.0
  pool >= 120 and up over 7 days                  -> 0.5
  pool >= 200, up over 7 days, 7-day net flow > 0 -> 0.0
  pool down two weeks in a row (yellow)           -> one step back up
History is sampled from the metagraph (tao_in) and kept in a JSON file.
Missing history counts as "not up", so a fresh validator burns 100%.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass

from .config import CFG, Config

DAY = 86_400.0
STEPS = [1.0, 0.5, 0.0]


@dataclass
class PoolSample:
    t: float
    tao_in: float          # TAO in the pool
    injected: float = 0.0  # cumulative protocol TAO injected (estimated), to separate flow from emission


class PoolHistory:
    def __init__(self, path: str | None = None):
        self.path = path
        self.samples: list[PoolSample] = []
        if path and os.path.exists(path):
            self.samples = [PoolSample(**s) for s in json.load(open(path))]

    def add(self, tao_in: float, tao_in_emission_per_block: float = 0.0, blocks_since_last: int = 0, now: float | None = None):
        now = now or time.time()
        injected = (self.samples[-1].injected if self.samples else 0.0) + tao_in_emission_per_block * blocks_since_last
        if self.samples and now - self.samples[-1].t < 600:   # keep at most one sample per 10 min
            return
        self.samples.append(PoolSample(now, tao_in, injected))
        self.samples = [s for s in self.samples if now - s.t < 30 * DAY]
        if self.path:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            json.dump([s.__dict__ for s in self.samples], open(self.path, "w"))

    def at(self, t: float) -> PoolSample | None:
        """Latest sample at or before t, if it's within 1 day of t."""
        older = [s for s in self.samples if s.t <= t]
        if not older or t - older[-1].t > DAY:
            return None
        return older[-1]


def burn_fraction(hist: PoolHistory, cfg: Config = CFG, now: float | None = None) -> tuple[float, str]:
    if cfg.BURN_FORCE >= 0:
        return min(1.0, cfg.BURN_FORCE), "forced by SN47_BURN_FORCE"
    now = now or time.time()
    if not hist.samples:
        return 1.0, "no pool history yet"
    cur = hist.samples[-1]
    wk = hist.at(now - 7 * DAY)
    wk2 = hist.at(now - 14 * DAY)
    up_week = wk is not None and cur.tao_in > wk.tao_in
    flow_week = (cur.tao_in - wk.tao_in) - (cur.injected - wk.injected) if wk else 0.0
    yellow = wk is not None and wk2 is not None and cur.tao_in < wk.tao_in < wk2.tao_in

    step = 0
    why = f"pool {cur.tao_in:.1f} TAO"
    if cur.tao_in >= cfg.POOL_STEP1_TAO and up_week:
        step = 1
        if cur.tao_in >= cfg.POOL_STEP2_TAO and flow_week > 0:
            step = 2
    if not up_week:
        why += ", not up over 7 days" if wk else ", under 7 days of history"
    if yellow and step > 0:
        step -= 1
        why += ", yellow: down 2 weeks"
    b = max(STEPS[step], min(1.0, cfg.BURN_MIN))
    return b, why + f", 7d flow {flow_week:+.1f}"
