"""Which jobs get a spot check: a per-miner daily floor, not a share of all jobs.

Each miner should get SPOT_PER_MINER_DAY[task] spot checks per UTC day (serp 5, answer 1 by default). For every
job of a spot task, each miner on it that still needs checks today rolls a die with probability
    still needed today / jobs this miner is expected to get for the rest of the day
and the job is spot-checked if any roll hits. One validator fetch checks every miner on that job, so each counts.
Miners can't see the validator's own fetch or their count, and the rolls are spread over the day, so no job is
predictably safe. A miner still short in the day's last hour is checked on its next job there.
"""
from __future__ import annotations

import random
import time

from ..config import CFG, Config
from ..costs import utc_day

DAY = 86_400.0


class SpotPlanner:
    def __init__(self, cfg: Config = CFG, rng: random.Random | None = None):
        self.cfg = cfg
        self.rng = rng or random.Random()
        self.day = ""
        self.seen: dict[tuple[int, str], int] = {}       # jobs each miner got today, per task
        self.prev: dict[tuple[int, str], int] = {}       # the same for yesterday (rate estimate early in the day)
        self.done: dict[tuple[int, str], int] = {}       # spot checks each miner got today
        self.clock = time.time                           # the sim swaps in chain time

    def _roll(self, now: float) -> None:
        day = utc_day(now)
        if day != self.day:
            self.prev, self.seen, self.done, self.day = (self.seen if self.day else {}), {}, {}, day

    def want(self, task: str, uids: list[int], now: float | None = None) -> bool:
        target = self.cfg.spot_target(task)
        now = self.clock() if now is None else now
        self._roll(now)
        frac = (now % DAY) / DAY
        hit = target > 0 and self.cfg.SPOT_EXTRA_RATE > 0 and self.rng.random() < self.cfg.SPOT_EXTRA_RATE
        for u in uids:
            k = (u, task)
            self.seen[k] = self.seen.get(k, 0) + 1
            need = target - self.done.get(k, 0)
            if need <= 0:
                continue
            rate = max(self.prev.get(k, 0), self.seen[k] / max(frac, 1 / 24))   # jobs per day for this miner
            left = max(1.0, rate * (1 - frac))
            # paced to finish early (x1.2); in the day's last hour a miner still short of its floor is always checked
            if frac >= 23 / 24 or self.rng.random() < min(1.0, 1.2 * need / left):
                hit = True
        return hit

    def mark(self, task: str, uids: list[int]) -> None:
        for u in uids:
            self.done[(u, task)] = self.done.get((u, task), 0) + 1

    def summary(self) -> dict:
        out: dict[str, dict[str, int]] = {}
        for (u, t), n in self.done.items():
            out.setdefault(t, {})[str(u)] = n
        return {"day": self.day, "done": out}
