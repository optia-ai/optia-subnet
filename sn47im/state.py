"""Per-miner running scores and the weight vector. Persisted as JSON so a validator restart keeps history.
See DESIGN.md sections 5 and 5.1 (rev 5: fair-pay budget B, Optia Treasury, empty pools redistribute)."""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import asdict, dataclass, field

from .config import CFG, Config
from .scoring import JobScore

DAY = 86_400.0
SPOT_FAIL = "failed spot check"   # JobScore.reason of a failed spot check: a strike
# 1.1.11: humanizer scores recorded before the Optia validator ran 1.1.6 rules (Dec 14 2026 20:26:21 UTC) were
# scored with the open detector counting. They are capped at the humanizer floor on load (idempotent).
HUMANIZER_LEGACY_BEFORE = 1_797_279_981.0
HUMANIZER_LEGACY_CAP = 0.02   # = humanizer.FLOOR
# 1.1.13: serp spot-check strikes from the two jobs where every miner failed (the validator's fetch was the outlier).
WRONG_STRIKES = {230: 1_797_335_214.0, 231: 1_797_335_214.0, 232: 1_797_335_214.0,
                 215: 1_797_382_432.4, 173: 1_797_382_432.4, 203: 1_797_382_432.4}


@dataclass
class MinerStats:
    hotkey: str
    quality: float = 0.0                                   # answer task quality (EMA)
    reliability: float = 1.0                               # canary pass rate (answer task), multiplies every pool
    jobs: list[float] = field(default_factory=list)       # timestamps of valid scored answer jobs
    seen: int = 0
    last_reason: str = ""
    ip: str = ""
    coldkey: str = ""
    tq: dict[str, float] = field(default_factory=dict)            # data task -> quality (EMA)
    tjobs: dict[str, list[float]] = field(default_factory=dict)   # data task -> timestamps of valid jobs
    hs: list[list[float]] = field(default_factory=list)          # humanizer: [time, score] of every scored rewrite, 14 days
    strike_at: float = 0.0                                       # last failed spot check: weight 0 for STRIKE_ZERO_S
    ph: list[list[float]] = field(default_factory=list)          # 1.1.17: [time, p_human] from the pay detector, 14 days

    def pay_reading(self, now: float, days: float = 7.0) -> tuple[float, int]:
        """Mean pay-detector p_human over the last `days`, and how many readings."""
        xs = [p for t, p in self.ph if now - t < days * DAY]
        return (sum(xs) / len(xs), len(xs)) if xs else (0.0, 0)

    def q(self, task: str, now: float | None = None, ema_days: float = 7.0) -> float:
        if task == "humanizer":
            return humanizer_ema(self.hs, now or time.time(), ema_days)
        return self.quality if task == "answer" else self.tq.get(task, 0.0)

    def recent(self, task: str, now: float) -> int:
        ts = self.jobs if task == "answer" else self.tjobs.get(task, [])
        return len([t for t in ts if now - t < DAY])


def humanizer_ema(hs: list[list[float]], now: float, days: float = 7.0) -> float:
    """7-day EMA: a time-weighted mean where a score's weight halves every `days` x ln 2 (time constant 7 days)."""
    num = den = 0.0
    for t, s in hs:
        w = math.exp(-max(0.0, now - t) / (days * DAY))
        num += w * s
        den += w
    return num / den if den else 0.0


HOUR = 3600.0


@dataclass
class Allocation:
    """How the weight vector was built: for weights.jsonl and the dashboard."""
    weights: dict[int, float]
    burn: float
    B: float                      # outside-miner budget, share of the miner slot (after the floor/clamp)
    treasury_uid: int | None
    treasury_share: float         # share of the full weight vector on the treasury UID
    owner_share: float            # share on UID 0 (burn, invalid treasury fallback, or nobody to pay)
    pools: dict[str, float]       # active task pools -> share of the full weight vector after redistribution
    note: str = ""
    hum_pool: float = 0.0         # 1.1.17: the humanizer pool's weight share before any rollover
    hum_carry_in: float = 0.0     # weight share/day added to the rollover (no passing miner)
    hum_carry_out: float = 0.0    # weight share paid out of the rollover this time (passing miners)


@dataclass
class ScoreState:
    miners: dict[int, MinerStats] = field(default_factory=dict)
    copy_pairs: list[tuple[str, str, float]] = field(default_factory=list)  # (hotkey, hotkey, when)
    last_weights_block: int = 0
    # fair-pay ledger (rev 5): hour bucket (unix hour start, as str) -> task -> [passed units, fair pay USD]
    ledger: dict[str, dict[str, list[float]]] = field(default_factory=dict)
    hum_carry: float = 0.0        # 1.1.17: humanizer rollover owed, in weight-share x days (held by the treasury)
    hum_carry_t: float = 0.0
    engine_since: float = 0.0     # 1.1.16: first per-engine answer score; engine pools start ENGINE_POOLS_WARMUP_S later

    # ---------- fair pay ----------
    def add_pay(self, task: str, units: float, cfg: Config = CFG, now: float | None = None,
                mult: float | None = None) -> float:
        """Record passed work. Returns the fair pay in USD: mult (default FAIR_PAY_MULT) x unit cost x units.
        A humanizer rewrite below the improvement bar earns HUMANIZER_BELOW_BAR_MULT instead."""
        now = now or time.time()
        usd = (cfg.FAIR_PAY_MULT if mult is None else mult) * cfg.unit_costs().get(task, 0.0) * units
        b = self.ledger.setdefault(str(int(now // HOUR * HOUR)), {}).setdefault(task, [0.0, 0.0])
        b[0] += units
        b[1] += usd
        cut = now - 8 * DAY
        for k in [k for k in self.ledger if float(k) < cut]:
            del self.ledger[k]
        return usd

    def window(self, now: float | None = None, span: float = DAY) -> dict[str, list[float]]:
        """task -> [units, fair pay USD] over the last `span` seconds (whole hour buckets)."""
        now = now or time.time()
        out: dict[str, list[float]] = {}
        for k, tasks in self.ledger.items():
            if now - float(k) < span:
                for t, (u, usd) in tasks.items():
                    o = out.setdefault(t, [0.0, 0.0])
                    o[0] += u
                    o[1] += usd
        return out

    def fair_pay_usd(self, now: float | None = None) -> float:
        return sum(v[1] for v in self.window(now).values())

    def humanizer_pay_factor(self, cfg: Config = CFG, now: float | None = None) -> float:
        """Share of full fair pay the humanizer pool earned over 24 h: 1 when every rewrite met the improvement
        bar, HUMANIZER_BELOW_BAR_MULT / FAIR_PAY_MULT when none did. The humanizer pool is scaled by it."""
        units, usd = self.window(now).get("humanizer", [0.0, 0.0])
        full = cfg.FAIR_PAY_MULT * cfg.unit_costs().get("humanizer", 0.0) * units
        return 1.0 if full <= 0 else max(0.0, min(1.0, usd / full))

    # ---------- updates ----------
    def sync(self, neurons) -> None:
        """Reset a UID's history when its hotkey changes (deregistered and replaced)."""
        for n in neurons:
            m = self.miners.get(n.uid)
            if m is None or m.hotkey != n.hotkey:
                self.miners[n.uid] = MinerStats(hotkey=n.hotkey, ip=n.ip, coldkey=getattr(n, "coldkey", ""))
            else:
                m.ip = n.ip
                m.coldkey = getattr(n, "coldkey", "") or m.coldkey
        live = {n.uid for n in neurons}
        for uid in list(self.miners):
            if uid not in live:
                del self.miners[uid]

    def record(self, scores: dict[int, JobScore], copies: set[tuple[int, int]], cfg: Config = CFG, now: float | None = None,
               task: str = "answer", engine: str | None = None) -> None:
        now = now or time.time()
        for uid, js in scores.items():
            m = self.miners.get(uid)
            if m is None:
                continue
            if js.score != js.score:   # NaN never enters the moving averages
                js.score = 0.0
            m.seen += 1
            if js.reason == SPOT_FAIL:
                m.strike_at = now
            m.last_reason = js.reason if task == "answer" else f"{task}: {js.reason}" if js.reason else m.last_reason
            if task == "answer":
                if js.canary is not None:
                    m.reliability = (1 - cfg.RELIABILITY_ALPHA) * m.reliability + cfg.RELIABILITY_ALPHA * (1.0 if js.canary else 0.0)
                if engine:   # 1.1.16: per-engine answer quality, seeded with the miner's overall answer quality
                    self.engine_since = self.engine_since or now
                    k = f"answer:{engine}"
                    m.tq[k] = (1 - cfg.EMA_ALPHA) * m.tq.get(k, m.quality) + cfg.EMA_ALPHA * js.score
                    ts = m.tjobs.setdefault(k, [])
                    if js.valid:
                        ts.append(now)
                    m.tjobs[k] = [t for t in ts if now - t < DAY]
                m.quality = (1 - cfg.EMA_ALPHA) * m.quality + cfg.EMA_ALPHA * js.score
                if js.valid:
                    m.jobs.append(now)
                m.jobs = [t for t in m.jobs if now - t < DAY]
            elif task == "humanizer":
                p = (js.parts.get("detectors") or {}).get(cfg.HUMANIZER_PAY_DETECTOR)
                if p is not None and p == p:   # 1.1.17: the pay detector's reading, for pass-only pay
                    m.ph.append([now, float(p)])
                    m.ph = [x for x in m.ph if now - x[0] < 14 * DAY]
                m.hs.append([now, js.score])   # every job counts, zeros included (a dead miner decays)
                m.hs = [x for x in m.hs if now - x[0] < 14 * DAY][-500:]
                ts = m.tjobs.setdefault(task, [])
                if js.valid:
                    ts.append(now)
                m.tjobs[task] = [t for t in ts if now - t < DAY]
            else:
                if js.canary is not None:   # data-task spot check: same trust score as answer canaries
                    m.reliability = (1 - cfg.RELIABILITY_ALPHA) * m.reliability + cfg.RELIABILITY_ALPHA * (1.0 if js.canary else 0.0)
                m.tq[task] = (1 - cfg.EMA_ALPHA) * m.tq.get(task, 0.0) + cfg.EMA_ALPHA * js.score
                ts = m.tjobs.setdefault(task, [])
                if js.valid:
                    ts.append(now)
                m.tjobs[task] = [t for t in ts if now - t < DAY]
        for a, b in copies:
            if a in self.miners and b in self.miners:
                self.copy_pairs.append((self.miners[a].hotkey, self.miners[b].hotkey, now))
        self.copy_pairs = [c for c in self.copy_pairs if now - c[2] < 7 * DAY]

    # ---------- weights ----------
    def clusters(self) -> list[set[int]]:
        """Miners linked by copying (a copy pair in the last 7 days). Union-find. Each such cluster earns as one."""
        uids = list(self.miners)
        parent = {u: u for u in uids}

        def find(u):
            while parent[u] != u:
                parent[u] = parent[parent[u]]
                u = parent[u]
            return u

        by_hotkey = {m.hotkey: u for u, m in self.miners.items()}
        for h1, h2, _ in self.copy_pairs:
            if h1 in by_hotkey and h2 in by_hotkey:
                parent[find(by_hotkey[h1])] = find(by_hotkey[h2])
        groups: dict[int, set[int]] = {}
        for u in uids:
            groups.setdefault(find(u), set()).add(u)
        return list(groups.values())

    def hotkey_groups(self, cfg: Config = CFG) -> list[tuple[list[int], int]]:
        """(members, cap): hotkeys on one coldkey (cap MAX_HOTKEYS_PER_COLDKEY), then hotkeys on one /24 network
        (cap MAX_HOTKEYS_PER_NET24). The treasury hotkey is exempt."""
        by_cold: dict[str, list[int]] = {}
        by_net: dict[str, list[int]] = {}
        for u, m in sorted(self.miners.items()):
            if cfg.TREASURY_HOTKEY and m.hotkey == cfg.TREASURY_HOTKEY:
                continue
            if m.coldkey:
                by_cold.setdefault(m.coldkey, []).append(u)
            if m.ip and m.ip not in ("0.0.0.0", "127.0.0.1"):
                by_net.setdefault(".".join(m.ip.split(".")[:3]), []).append(u)
        return ([(g, cfg.MAX_HOTKEYS_PER_COLDKEY) for g in by_cold.values() if len(g) > 1]
                + [(g, cfg.MAX_HOTKEYS_PER_NET24) for g in by_net.values() if len(g) > 1])

    def _share(self, raw: dict[int, float], cfg: Config = CFG) -> dict[int, float]:
        """Turn raw scores into earning slots. A slot earns its best member's raw score, split among its members in
        proportion to each one's own score (a member that did no work gets nothing; axon IPs are self-declared, so
        an even split would let an idle hotkey take part of a working miner's reward).
        - Copy clusters are one slot.
        - Up to `cap` slots per coldkey, and per /24, earn separately: the best ones by score. Any further hotkey
          shares the group's lowest-scoring earning slot."""
        slot = {u: u for u in raw}

        def root(u):
            while slot[u] != u:
                slot[u] = slot[slot[u]]
                u = slot[u]
            return u

        def value(r):
            return max(raw[u] for u in raw if root(u) == r)

        for group in self.clusters():
            g = [u for u in group if u in raw]
            for u in g[1:]:
                slot[root(u)] = root(g[0])
        for members, cap in self.hotkey_groups(cfg):
            roots = sorted({root(u) for u in members if raw.get(u, 0.0) > 0}, key=lambda r: (-value(r), r))
            if len(roots) <= max(1, cap):
                continue
            keep = roots[:max(1, cap)]
            for r in roots[len(keep):]:
                slot[root(r)] = root(keep[-1])          # shares with the lowest-scoring earning hotkey
        out = dict(raw)
        for r in {root(u) for u in raw}:
            mem = [u for u in raw if root(u) == r]
            total = sum(raw[u] for u in mem)
            if len(mem) > 1 and total > 0:
                best = max(raw[u] for u in mem)
                for u in mem:
                    out[u] = best * raw[u] / total
        return out

    def raw_scores(self, cfg: Config = CFG, now: float | None = None, task: str = "answer") -> dict[int, float]:
        now = now or time.time()
        need = ({"answer": cfg.MIN_ACTIVE_JOBS, "humanizer": cfg.MIN_ACTIVE_JOBS_HUMANIZER}.get(task, cfg.MIN_ACTIVE_JOBS_DATA)
                if not task.startswith("answer:") else cfg.MIN_ACTIVE_JOBS_ENGINE)
        # the humanizer score has its own 0.02 floor, so no quality floor; weight by score^2 so beating peers pays more
        floor, power = (0.0, cfg.QUALITY_POWER_HUMANIZER) if task == "humanizer" else (cfg.QUALITY_FLOOR, cfg.QUALITY_POWER)
        raw = {}
        for uid, m in self.miners.items():
            q = m.q(task, now, cfg.HUMANIZER_EMA_DAYS)
            struck = cfg.STRIKE_ZERO_S > 0 and m.strike_at and now - m.strike_at < cfg.STRIKE_ZERO_S
            if uid == cfg.OWNER_UID or q <= 0 or q < floor or struck:
                raw[uid] = 0.0
                continue
            active = min(1.0, m.recent(task, now) / max(1, need))
            if task == "humanizer" and cfg.HUMANIZER_PASS_ONLY:
                # 1.1.17: only miners whose 7-day mean pay-detector reading is a pass, weighted by that reading
                p, n = m.pay_reading(now)
                raw[uid] = (p ** power) * m.reliability if n and p >= cfg.HUMANIZER_PASS_MEAN else 0.0
                continue
            raw[uid] = (q ** power) * m.reliability * active
        return self._share(raw, cfg)   # copy clusters, and the 3-hotkey cap per coldkey and per /24

    def engine_pools(self, cfg: Config = CFG, now: float | None = None) -> dict[str, dict[int, float]]:
        """engine -> raw scores of the miners scored on it (1.1.16). Engines nobody is scored on drop out, so their
        share goes pro rata to the others. Empty when ANSWER_ENGINE_POOLS is off or no per-engine history exists."""
        now = now or time.time()
        if not cfg.ANSWER_ENGINE_POOLS or not self.engine_since or now - self.engine_since < cfg.ENGINE_POOLS_WARMUP_S:
            return {}   # until every active miner has a day of per-engine history, the single answer pool
        out = {}
        for e in cfg.engine_shares():
            raw = {u: r for u, r in self.raw_scores(cfg, now, f"answer:{e}").items()
                   if u != cfg.OWNER_UID and r == r and r > 0}
            if raw:
                out[e] = raw
        return out

    def allocate(self, burn: float, cfg: Config = CFG, now: float | None = None, burn_uid: int | None = None,
                 treasury_uid: int | None = None, budget: float | None = None) -> Allocation:
        """Rev 5 weights. Of the miner slot (1 - burn):
          - B goes to outside miners, split into task pools by TASK_SHARES (data 70 / humanizer 30). A pool with no
            scored miner gives its share pro rata to the pools that have one. Inside a pool, by raw score.
          - 1 - B goes to the Optia Treasury UID (surplus only).
        budget: the fair-pay ratio (fair pay / miner-slot value). None = no treasury configured, so B = 1.
        treasury_uid: the validated treasury UID, or None. If a budget is given but the treasury is None (configured
        but not matching the chain), 1 - B falls back to the owner UID (UID 0).
        The owner UID gets weight only for the burn, that fallback, or when nobody can be paid and there is no treasury."""
        owner = cfg.OWNER_UID if burn_uid is None else burn_uid
        burn = 1.0 if burn != burn else min(1.0, max(0.0, burn))   # NaN or out of range: burn everything
        if cfg.pay_curve() and budget is not None:   # 1.2.0: fixed pot, Humanizer gate, top N
            return self._allocate_top(burn, cfg, now, owner, treasury_uid)
        if budget is None:
            B = 1.0
        else:
            B = cfg.BUDGET_FLOOR if budget != budget else min(cfg.BUDGET_MAX, max(cfg.BUDGET_FLOOR, budget))
        skip = {owner} | ({treasury_uid} if treasury_uid is not None else set())
        active: dict[str, tuple[float, dict[int, float]]] = {}
        for task, share in cfg.shares().items():
            raw = self.raw_scores(cfg, now, task)
            raw = {u: r for u, r in raw.items() if u not in skip and r == r and r > 0}   # drop NaN, owner, treasury
            if raw and share > 0:
                active[task] = (share, raw)
            elif task == "humanizer" and share > 0 and cfg.HUMANIZER_PASS_ONLY and cfg.HUMANIZER_CARRY_SHARE >= 0:
                active[task] = (share, {})   # 1.1.17: nobody passes: the pool is held back, not spread to the others
        w: dict[int, float] = {owner: 0.0}
        hum_pool = carry_in = carry_out = 0.0
        hum_raw: dict[int, float] = {}
        miner_mass = 1.0 - burn
        pools: dict[str, float] = {}
        withheld = 0.0
        if active:
            act_total = sum(sh for sh, _ in active.values())
            for task, (share, raw) in active.items():
                mass = miner_mass * B * share / act_total
                if task == "humanizer" and not raw:   # 1.1.17: to the treasury; HUMANIZER_CARRY_SHARE of it is owed back
                    hum_pool, carry_in = mass, mass * cfg.HUMANIZER_CARRY_SHARE
                    withheld += mass
                    pools[task] = 0.0
                    continue
                if task == "humanizer":   # improvement ratchet: the part below the bar goes with the surplus
                    hum_pool = mass
                    keep = mass * self.humanizer_pay_factor(cfg, now)
                    withheld += mass - keep
                    mass = keep
                    hum_raw = raw
                pools[task] = mass
                subs = self.engine_pools(cfg, now) if task == "answer" else {}
                if subs:   # 1.1.16: the answer pool is split by engine, each engine by its own quality
                    es = sum(cfg.engine_shares().get(e, 1.0) for e in subs)
                    for e, eraw in subs.items():
                        emass = mass * cfg.engine_shares().get(e, 1.0) / es
                        etotal = sum(eraw.values())
                        for uid, r in eraw.items():
                            w[uid] = w.get(uid, 0.0) + emass * r / etotal
                    continue
                total = sum(raw.values())
                for uid, r in raw.items():
                    w[uid] = w.get(uid, 0.0) + mass * r / total
            rest = miner_mass * (1.0 - B) + withheld
            if hum_raw and self.hum_carry > 0 and cfg.HUMANIZER_PASS_ONLY:   # 1.1.17: pay the rollover back out
                carry_out = max(0.0, min(hum_pool * cfg.HUMANIZER_CARRY_PAYOUT, rest))
                total = sum(hum_raw.values())
                for uid, r in hum_raw.items():
                    w[uid] = w.get(uid, 0.0) + carry_out * r / total
                pools["humanizer"] = pools.get("humanizer", 0.0) + carry_out
                rest -= carry_out
        else:
            rest = miner_mass
        note = ""
        if rest > 0:
            if treasury_uid is not None:
                w[treasury_uid] = w.get(treasury_uid, 0.0) + rest
            else:
                w[owner] += rest
                note = "nobody to pay" if not active else "treasury not valid: 1 - B to the owner UID"
        w[owner] += burn
        tre = w.get(treasury_uid, 0.0) if treasury_uid is not None else 0.0
        return Allocation(w, burn, B, treasury_uid, tre, w[owner], pools, note, hum_pool, carry_in, carry_out)

    def pay_gate(self, cfg: Config = CFG, now: float | None = None) -> set[int] | None:
        """1.2.0: UIDs whose 7-day mean pay-detector (Pangram) reading passes, HUMANIZER_PASS_MEAN or more.
        None (gate open) when no miner got any reading for PAY_GATE_OUTAGE_H: our detector is down, not the miners."""
        now = now or time.time()
        last = max((t for m in self.miners.values() for t, _ in m.ph), default=0.0)
        if cfg.PAY_GATE_OUTAGE_H > 0 and now - last > cfg.PAY_GATE_OUTAGE_H * HOUR:
            return None
        out = set()
        for uid, m in self.miners.items():
            p, n = m.pay_reading(now)
            if uid != cfg.OWNER_UID and n and p >= cfg.HUMANIZER_PASS_MEAN:
                out.add(uid)
        return out

    def merit(self, cfg: Config = CFG, now: float | None = None, skip: set[int] = frozenset()) -> dict[int, float]:
        """1.2.0: each miner's share of the task pools (TASK_SHARES, answer split by engine), for ranking only.
        Only miners through the Humanizer gate (when PAY_GATE_HUMANIZER) count."""
        now = now or time.time()
        gate = self.pay_gate(cfg, now) if cfg.PAY_GATE_HUMANIZER else None
        ok = lambda u, r: u not in skip and r == r and r > 0 and (gate is None or u in gate)   # noqa: E731
        out: dict[int, float] = {}
        for task, share in cfg.shares().items():
            subs = self.engine_pools(cfg, now) if task == "answer" else {}
            parts = ([(share * cfg.engine_shares().get(e, 1.0) / sum(cfg.engine_shares().get(x, 1.0) for x in subs), raw)
                      for e, raw in subs.items()] if subs else [(share, self.raw_scores(cfg, now, task))])
            for mass, raw in parts:
                raw = {u: r for u, r in raw.items() if ok(u, r)}
                total = sum(raw.values())
                for u, r in raw.items():
                    out[u] = out.get(u, 0.0) + mass * r / total
        return out

    def _allocate_top(self, burn: float, cfg: Config, now: float | None, owner: int, treasury_uid: int | None) -> Allocation:
        """1.2.0 weights. Of the miner slot: `burn` to UID 0; a fixed pot (MINER_PAY_ALPHA_DAY) to the top miners
        through the Humanizer gate, rank i getting PAY_TOP_CURVE[i] of the pot (one rank per coldkey); the rest to
        the treasury. Unfilled ranks are withheld: HUMANIZER_CARRY_SHARE of them is owed back as rollover."""
        now = now or time.time()
        curve = cfg.pay_curve()
        unburned = 1.0 - burn
        B = 0.0 if unburned <= 0 else min(1.0, cfg.MINER_PAY_ALPHA_DAY / (cfg.MINER_SLOT_ALPHA_DAY * unburned))
        pot = unburned * B
        skip = {owner} | ({treasury_uid} if treasury_uid is not None else set())
        merit = self.merit(cfg, now, skip)
        ranked: list[int] = []
        per_ck: dict[str, int] = {}
        for u in sorted(merit, key=lambda x: (-merit[x], x)):
            ck = self.miners[u].coldkey if u in self.miners else ""
            if ck and cfg.PAY_TOP_PER_COLDKEY > 0 and per_ck.get(ck, 0) >= cfg.PAY_TOP_PER_COLDKEY:
                continue
            per_ck[ck] = per_ck.get(ck, 0) + 1
            ranked.append(u)
            if len(ranked) == len(curve):
                break
        w: dict[int, float] = {owner: burn}
        for i, u in enumerate(ranked):
            w[u] = w.get(u, 0.0) + pot * curve[i]
        paid = pot * sum(curve[:len(ranked)])
        withheld = max(0.0, pot - paid)
        carry_in = withheld * cfg.HUMANIZER_CARRY_SHARE if cfg.HUMANIZER_CARRY_SHARE > 0 else 0.0
        rest = unburned - paid
        carry_out = 0.0
        if ranked and self.hum_carry > 0:   # pay the rollover out to the ranked miners, by the same curve
            carry_out = max(0.0, min(pot * cfg.HUMANIZER_CARRY_PAYOUT, rest))
            cs = sum(curve[:len(ranked)])
            for i, u in enumerate(ranked):
                w[u] += carry_out * curve[i] / cs
            rest -= carry_out
        note = "" if ranked else "no miner through the Humanizer gate: pot withheld"
        if rest > 0:
            if treasury_uid is not None:
                w[treasury_uid] = w.get(treasury_uid, 0.0) + rest
            else:
                w[owner] += rest
                note = (note + "; " if note else "") + "treasury not valid: rest to the owner UID"
        tre = w.get(treasury_uid, 0.0) if treasury_uid is not None else 0.0
        gate = self.pay_gate(cfg, now) if cfg.PAY_GATE_HUMANIZER else None
        if cfg.PAY_GATE_HUMANIZER and gate is None:
            note = (note + "; " if note else "") + "pay detector down: Humanizer gate open"
        pools = {"top": round(paid + carry_out, 6), "ranked": len(ranked), "gate": -1 if gate is None else len(gate)}
        return Allocation(w, burn, B, treasury_uid, tre, w[owner], pools, note, pot, carry_in, carry_out)

    def settle_carry(self, alloc: Allocation, cfg: Config = CFG, now: float | None = None) -> None:
        """1.1.17: after weights are set, move the humanizer rollover by the time since the last set (at most 2 h):
        + carry_in while nobody passes, - carry_out while it is paid out. Kept within [0, HUMANIZER_CARRY_MAX_DAYS
        days of the pool]. Units: weight share x days, so 0.06 for 1 day = 6% of emissions for a day."""
        now = now or time.time()
        dt = min(7200.0, max(0.0, now - self.hum_carry_t)) / DAY if self.hum_carry_t else 0.0
        self.hum_carry_t = now
        self.hum_carry += (alloc.hum_carry_in - alloc.hum_carry_out) * dt
        cap = cfg.HUMANIZER_CARRY_MAX_DAYS * alloc.hum_pool if alloc.hum_pool > 0 else self.hum_carry
        self.hum_carry = max(0.0, min(self.hum_carry, cap))

    def weights(self, burn: float, cfg: Config = CFG, now: float | None = None, burn_uid: int | None = None,
                treasury_uid: int | None = None, budget: float | None = None) -> dict[int, float]:
        """Weight per UID summing to 1 (see allocate)."""
        return self.allocate(burn, cfg, now, burn_uid, treasury_uid, budget).weights

    def pools(self, burn: float, cfg: Config = CFG, now: float | None = None) -> dict[str, dict]:
        """Per task: base share, qualifying miners, and whether it is paid (for the leaderboard).
        An empty pool is not burned: its share goes to the active pools (see allocate)."""
        out = {}
        for task, share in cfg.shares().items():
            raw = self.raw_scores(cfg, now, task)
            n = sum(1 for u, r in raw.items() if r > 0 and u != cfg.OWNER_UID)
            out[task] = {"share": round(share, 4), "miners": n, "paid": n > 0 and burn < 1.0}
        return out

    # ---------- persistence ----------
    def save(self, path: str) -> None:
        tmp = path + ".tmp"
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(tmp, "w") as f:
            json.dump({"miners": {str(k): asdict(v) for k, v in self.miners.items()}, "ledger": self.ledger,
                       "copy_pairs": self.copy_pairs, "last_weights_block": self.last_weights_block,
                       "engine_since": self.engine_since,
                       "hum_carry": self.hum_carry, "hum_carry_t": self.hum_carry_t}, f)
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: str) -> "ScoreState":
        if not os.path.exists(path):
            return cls()
        d = json.load(open(path))
        st = cls(miners={int(k): MinerStats(**v) for k, v in d.get("miners", {}).items()},
                 copy_pairs=[tuple(x) for x in d.get("copy_pairs", [])],
                 last_weights_block=d.get("last_weights_block", 0), ledger=d.get("ledger", {}),
                 engine_since=float(d.get("engine_since", 0.0)),
                 hum_carry=float(d.get("hum_carry", 0.0)), hum_carry_t=float(d.get("hum_carry_t", 0.0)))
        st.legacy_capped = st.cap_legacy_humanizer()   # not persisted: for the startup log
        return st

    def lift_strikes(self, struck_at: dict[int, float], cfg: Config = CFG, slack: float = 300.0) -> list[int]:
        """Undo wrong spot-check strikes: for each uid whose strike was set within `slack` s of the given time, clear
        the strike and give back the reliability step the failed check took. Runs once (the strike time is cleared)."""
        out = []
        for uid, t in struck_at.items():
            m = self.miners.get(uid)
            if m and m.strike_at and abs(m.strike_at - t) <= slack:
                m.strike_at = 0.0
                m.reliability = min(1.0, m.reliability / (1 - cfg.RELIABILITY_ALPHA))
                out.append(uid)
        return out

    def cap_legacy_humanizer(self, before: float = HUMANIZER_LEGACY_BEFORE,
                             cap: float = HUMANIZER_LEGACY_CAP) -> int:
        """Cap humanizer scores recorded before `before` at `cap`. Returns how many changed. Safe to repeat."""
        n = 0
        for m in self.miners.values():
            for x in m.hs:
                if x[0] < before and x[1] > cap:
                    x[1] = cap
                    n += 1
        return n


def to_u16(weights: dict[int, float]) -> tuple[list[int], list[int]]:
    """Normalise to integer weights for btcli (max 65535), dropping zeros."""
    items = sorted((u, w) for u, w in weights.items() if w > 0)
    if not items:
        return [], []
    top = max(w for _, w in items)
    uids, vals = [], []
    for u, w in items:
        v = round(65535 * w / top)
        if v > 0:
            uids.append(u)
            vals.append(v)
    return uids, vals
