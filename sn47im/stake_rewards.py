"""Weekly stake rewards for SN47 miners who hold their alpha. Paid from the Optia Treasury, not the owner cut.

Rule (one ISO week, Monday 00:00 UTC to the next Monday 00:00 UTC, mapped to blocks [start_block, end_block)):
- earned_alpha[coldkey]: miner incentive alpha its hotkeys earned on SN47 in the week.
- kept share (1.1.7): did the coldkey keep what it earned? Its total SN47 stake at the block before the week starts
  is the base. At each check block t (6 random snapshot blocks plus the week's last block, which closes the "sell in the
  last hour" gap), kept(t) = (stake(t) - base) / alpha earned up to t, clamped to 0..1; before it has earned
  anything, any drop below the base counts as 0 (selling old stake). kept = the LOWEST kept(t). Stake that grows
  only counts what was earned, so an old stake can't hide selling each week's earnings.
- bonus_alpha = rate * earned * kept. Strict tiers, to deter selling:
    kept >= 95% (KEEP_FULL): the loyalty rate, 15% in the first week, +5 points per consecutive week, at most 30%
    50% to 95%: back to the first-week rate (15%) x kept, and the streak restarts
    under 50% (KEEP_MIN): no bonus, and the streak ends
  Streaks persist in streaks.json next to the payouts; week W reads only the record of week W-1, so re-running a
  week gives the same result. retained_alpha in the outputs = kept x earned.
- Snapshot blocks: seed = sha256(hash of block end_block + 10). Block i is
  start + int(sha256(seed || i as 8 byte big endian)) % (end - start), duplicates skipped, until there are 6.
  Nobody knows the hash until after the week, so nobody can time a sale around the snapshots.
- Excluded: earnings of the treasury hotkey and the declared Optia hotkeys; the owner coldkey, the
  treasury coldkey and the declared Optia miner coldkeys (config OPTIA_COLDKEYS) entirely.
- Weekly cap: the total is at most INFLOW_CAP (config STAKE_REWARD_INFLOW_CAP, 0.30) x the alpha the treasury
  hotkey earned that same week. When the bonuses exceed it, every bonus scales down pro rata. As B rises
  toward 100% the treasury's inflow shrinks while miner earnings grow, so the cap binds; at B = 100% it is 0.
- Optional --max-total budget also scales all bonuses pro rata (the smaller budget wins). Bonuses below
  --min-alpha are dropped.

This script is READ-ONLY on chain. It never signs anything and never loads a key. It writes a CSV, a JSON and a
shell script of btcli commands that Gordon reviews and runs himself from the treasury wallet.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import shlex
import sys
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Protocol

RATE_START, RATE_STEP, RATE_MAX = 0.15, 0.05, 0.30   # loyalty ramp: 15%, 20%, 25%, then 30%
KEEP_FULL = 0.95         # kept at least 95% of what you earned: the loyalty rate and the streak goes on
KEEP_MIN = 0.50          # kept under 50%: no bonus, the streak ends (between the two: 15% x kept, streak restarts)
SELL_TOL = 0.001         # alpha: rounding tolerance when stake is compared with its base
N_SNAPSHOTS = 6
SEED_OFFSET = 10            # seed block = end_block + SEED_OFFSET
DEFAULT_TEMPO = 360
SS58_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{46,48}$")


# ---------------------------------------------------------------- chain reads

class ChainReader(Protocol):
    def block_at(self, ts: float) -> int: ...
    def block_hash(self, block: int) -> str: ...
    def owner_coldkey(self) -> str: ...
    def earned(self, start_block: int, end_block: int) -> dict[str, tuple[str, float]]: ...
    def earned_epochs(self, start_block: int, end_block: int) -> list[tuple[int, str, str, float]]: ...
    def stakes(self, block: int, coldkeys: Iterable[str] | None = None) -> dict[str, float]: ...


class FileReader:
    """Chain data from a JSON fixture (tests, dry runs). Format:
    {"owner_coldkey": "5..", "genesis_ts": 1.7e9, "genesis_block": 0, "block_time": 12.0,
     "block_hashes": {"123": "0x.."},                         # optional; default is a hash of the block number
     "earned": [{"block": 10, "hotkey": "5..", "coldkey": "5..", "alpha": 1.5}],
     "stakes": [{"block": 0, "stakes": {"5..": 100.0}}]}      # step function: latest entry at or before a block
    """

    def __init__(self, data: dict):
        self.d = data
        self._stakes = sorted(data.get("stakes", []), key=lambda e: int(e["block"]))
        self._stake_blocks = [int(e["block"]) for e in self._stakes]

    @classmethod
    def load(cls, path: str | Path) -> "FileReader":
        return cls(json.loads(Path(path).read_text()))

    def block_at(self, ts: float) -> int:
        bt = float(self.d.get("block_time", 12.0))
        return int(self.d.get("genesis_block", 0)) + math.ceil((ts - float(self.d["genesis_ts"])) / bt)

    def block_hash(self, block: int) -> str:
        h = self.d.get("block_hashes", {}).get(str(block))
        return h or "0x" + hashlib.sha256(f"block-{block}".encode()).hexdigest()

    def owner_coldkey(self) -> str:
        return self.d.get("owner_coldkey", "")

    def earned_epochs(self, start_block: int, end_block: int) -> list[tuple[int, str, str, float]]:
        return [(int(e["block"]), e["hotkey"], e["coldkey"], float(e["alpha"])) for e in self.d.get("earned", [])
                if start_block <= int(e["block"]) < end_block]

    def earned(self, start_block: int, end_block: int) -> dict[str, tuple[str, float]]:
        return _sum_epochs(self.earned_epochs(start_block, end_block))

    def stakes(self, block: int, coldkeys: Iterable[str] | None = None) -> dict[str, float]:
        i = bisect_right(self._stake_blocks, block) - 1
        snap = {k: float(v) for k, v in self._stakes[i]["stakes"].items()} if i >= 0 else {}
        if coldkeys is not None:
            want = set(coldkeys)
            snap = {k: v for k, v in snap.items() if k in want}
        return snap


def search_block(ts: float, ts_of, head: int, block_time: float = 12.0) -> int:
    """First block whose timestamp is >= ts. ts_of(block) -> unix seconds. Binary search after a guess."""
    head_ts = ts_of(head)
    if ts > head_ts:
        raise ValueError("that time is after the chain head")
    guess = max(0, min(head, head - int((head_ts - ts) / block_time)))
    step = 600
    lo, hi = guess, guess
    while lo > 0 and ts_of(lo) >= ts:              # widen down until lo is before ts
        lo = max(0, lo - step)
        step *= 2
    step = 600
    while hi < head and ts_of(hi) < ts:            # widen up until hi is at or after ts
        hi = min(head, hi + step)
        step *= 2
    if ts_of(lo) >= ts:
        return lo
    while hi - lo > 1:                             # ts_of(lo) < ts <= ts_of(hi)
        mid = (lo + hi) // 2
        if ts_of(mid) >= ts:
            hi = mid
        else:
            lo = mid
    return hi


class SubtensorReader:
    """Reads through the bittensor 11 SDK (`bittensor.SyncClient`), imported lazily, never a dependency.
    Use an archive node: the week is in the past. Read-only: no wallet is ever opened.

    Assumptions (checked against bittensor 11.3.8 and a live read of SN47 on Dec 13 2026, block 9,715,143):
    - `client.at(block).read("metagraph", netuid=..)` returns the runtime metagraph dict with `hotkeys`,
      `coldkeys`, `emission` (rao), `incentives` and `dividends` (u16), `last_step`, `tempo`, `owner_coldkey`.
    - `emission[uid]` is the alpha that UID received at the last epoch (`last_step`), miner and validator parts
      together. One read per epoch, so the week is about 140 reads. Each epoch whose `last_step` falls in
      [start, end) is counted once, mapped UID -> hotkey -> coldkey at that read, so dereg/re-reg is handled.
    - Miner part: a UID with dividends == 0 is a pure miner, its emission counts in full. A UID that also earns
      dividends (a validator that mines) gets incentive x (pure-miner alpha per unit of incentive) for that
      epoch; if there are no paid pure miners that epoch it gets 0 (it cannot be split from the chain data).
    - Only mechanism 0 is read (SN47 runs one mechanism).
    - `read("stake_for_coldkeys", coldkey_ss58s=[..])` returns {coldkey: [StakePosition]}, `stake` is a Balance
      in the subnet's alpha; `.rao / 1e9` is alpha.
    """

    def __init__(self, netuid: int = 47, network: str = "archive"):
        self.netuid, self.network = netuid, network
        self._c = None

    def _client(self):
        if self._c is None:
            import bittensor as bt   # lazy: optional, only on the VPS
            self._c = bt.SyncClient(self.network)
        return self._c

    def _meta(self, block: int) -> dict:
        return self._client().at(block).read("metagraph", netuid=self.netuid)

    def _ts(self, block: int) -> float:
        return self._client().timestamp(block).timestamp()

    def block_at(self, ts: float) -> int:
        c = self._client()
        return search_block(ts, self._ts, c.block, c.block_time())

    def head(self) -> int:
        return self._client().block

    def block_hash(self, block: int) -> str:
        if block > self.head():
            raise ValueError(f"block {block} is not produced yet")
        info = self._client().block_info(block)
        if info is None or not info.hash:
            raise ValueError(f"no hash for block {block}")
        return str(info.hash)

    def owner_coldkey(self) -> str:
        return str(self._meta(self.head()).get("owner_coldkey") or "")

    def earned(self, start_block: int, end_block: int) -> dict[str, tuple[str, float]]:
        return _sum_epochs(self.earned_epochs(start_block, end_block))

    def earned_epochs(self, start_block: int, end_block: int) -> list[tuple[int, str, str, float]]:
        """(epoch block, hotkey, coldkey, miner alpha) for each epoch in [start, end)."""
        out: list[tuple[int, str, str, float]] = []
        seen: set[int] = set()
        b = start_block
        while b < end_block:
            g = self._meta(b)
            last, tempo = int(g.get("last_step") or 0), int(g.get("tempo") or DEFAULT_TEMPO)
            if start_block <= last <= b and last not in seen:
                seen.add(last)
                for hk, (ck, a) in epoch_miner_alpha(g).items():
                    out.append((last, hk, ck, a))
            nb = last + tempo + 1 if last + tempo + 1 > b else b + 12   # next epoch, or nudge if it is late
            if nb >= end_block:
                if b < end_block - 1 and last + tempo < end_block:
                    nb = end_block - 1                                   # catch the last epoch of the week
                else:
                    break
            b = nb
        return out

    def stakes(self, block: int, coldkeys: Iterable[str] | None = None) -> dict[str, float]:
        if coldkeys is None:
            raise ValueError("SubtensorReader.stakes needs the coldkey list")
        cks = sorted(set(coldkeys))
        snap = self._client().at(block)
        out: dict[str, float] = {ck: 0.0 for ck in cks}
        for i in range(0, len(cks), 50):
            res = snap.read("stake_for_coldkeys", coldkey_ss58s=cks[i:i + 50])
            for ck, positions in (res or {}).items():
                out[str(ck)] = sum(p.stake.rao / 1e9 for p in positions or [] if int(p.netuid) == self.netuid)
        return out


def _sum_epochs(rows: Iterable[tuple[int, str, str, float]]) -> dict[str, tuple[str, float]]:
    out: dict[str, tuple[str, float]] = {}
    for _, hk, ck, a in rows:
        out[hk] = (ck, out.get(hk, ("", 0.0))[1] + a)
    return out


def epoch_miner_alpha(g: dict) -> dict[str, tuple[str, float]]:
    """Miner incentive alpha per hotkey for the epoch in one metagraph dict (see SubtensorReader)."""
    hks, cks = g.get("hotkeys") or [], g.get("coldkeys") or []
    em = [int(x) / 1e9 for x in g.get("emission") or []]
    inc = [int(x) for x in g.get("incentives") or []]
    div = [int(x) for x in g.get("dividends") or []]
    n = len(hks)
    em, inc, div = em + [0.0] * (n - len(em)), inc + [0] * (n - len(inc)), div + [0] * (n - len(div))
    pure = [u for u in range(n) if div[u] == 0 and inc[u] > 0]
    pure_inc = sum(inc[u] for u in pure)
    rate = sum(em[u] for u in pure) / pure_inc if pure_inc else 0.0
    out: dict[str, tuple[str, float]] = {}
    for u in range(n):
        if inc[u] <= 0:
            continue
        a = em[u] if div[u] == 0 else inc[u] * rate
        if a > 0:
            out[hks[u]] = (cks[u] if u < len(cks) else "", a)
    return out


# ---------------------------------------------------------------- the rule

def parse_week(label: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{4})-W(\d{2})", label.strip())
    if not m:
        raise ValueError(f"week must look like 2026-W51, got {label!r}")
    y, w = int(m.group(1)), int(m.group(2))
    datetime.fromisocalendar(y, w, 1)   # raises on a week that does not exist
    return y, w


def week_bounds(label: str) -> tuple[datetime, datetime]:
    y, w = parse_week(label)
    start = datetime.fromisocalendar(y, w, 1).replace(tzinfo=timezone.utc)
    return start, start + timedelta(days=7)


def prev_week(label: str) -> str:
    y, w, _ = (week_bounds(label)[0] - timedelta(days=7)).isocalendar()
    return f"{y}-W{w:02d}"


def loyalty(earned: float, kept: float, prev: dict | None, *, start: float = RATE_START, step: float = RATE_STEP,
            top: float = RATE_MAX) -> tuple[int, float]:
    """(streak, rate) for one coldkey this week from its kept share. prev = its record for the previous week."""
    if earned <= 0 or kept < KEEP_MIN:
        return 0, 0.0
    if kept < KEEP_FULL:
        return 1, start
    streak = int(prev["streak"]) + 1 if prev and int(prev.get("streak", 0)) > 0 else 1
    return streak, min(top, start + step * (streak - 1))


def kept_share(base: float, stake: float, earned_so_far: float) -> float:
    """Share of the alpha earned so far that is still staked at one check block."""
    growth = stake - base
    if earned_so_far <= SELL_TOL:
        return 1.0 if growth >= -SELL_TOL else 0.0
    if growth >= earned_so_far - SELL_TOL:
        return 1.0
    return max(0.0, min(1.0, growth / earned_so_far))


def last_full_week(now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    this_monday = (now - timedelta(days=now.weekday())).date()
    y, w, _ = (this_monday - timedelta(days=7)).isocalendar()
    return f"{y}-W{w:02d}"


def pick_snapshots(seed_hash: str, start: int, end: int, n: int = N_SNAPSHOTS) -> list[int]:
    """n distinct blocks in [start, end), fixed by the seed block hash. Anyone can recompute them."""
    if end - start < n:
        raise ValueError("block range too small")
    seed = hashlib.sha256(bytes.fromhex(seed_hash.removeprefix("0x"))).digest()
    out: list[int] = []
    i = 0
    while len(out) < n:
        h = hashlib.sha256(seed + i.to_bytes(8, "big")).digest()
        i += 1
        b = start + int.from_bytes(h, "big") % (end - start)
        if b not in out:
            out.append(b)
    return sorted(out)


def _floor6(x: float) -> float:
    return math.floor(x * 1e6 + 1e-9) / 1e6


@dataclass
class Row:
    coldkey: str
    earned_alpha: float
    retained_alpha: float
    bonus_alpha: float
    streak: int = 0
    rate: float = 0.0
    kept: float = 0.0


def compute(reader: ChainReader, week: str, *, netuid: int = 47, treasury_hotkey: str = "",
            treasury_coldkey: str = "", optia_hotkeys: Iterable[str] = (), optia_coldkeys: Iterable[str] = (),
            max_total: float | None = None,
            min_alpha: float = 0.01, seed_offset: int = SEED_OFFSET, inflow_cap: float | None = None,
            history: dict | None = None, rate: float | None = None, ramp: tuple[float, float, float] | None = None,
            now: datetime | None = None) -> dict:
    """inflow_cap: total bonuses <= inflow_cap x the treasury hotkey's alpha earned in the same week (None = off).
    history: {week: {coldkey: {"streak", "retained"}}} from earlier runs (streaks.json); only week - 1 is read.
    rate: a flat rate for everyone instead of the loyalty ramp (tests, emergencies). ramp: (start, step, max)."""
    start_dt, end_dt = week_bounds(week)
    if end_dt > (now or datetime.now(timezone.utc)):
        raise ValueError(f"week {week} has not ended yet")
    start_block, end_block = reader.block_at(start_dt.timestamp()), reader.block_at(end_dt.timestamp())
    seed_block = end_block + seed_offset
    seed_hash = reader.block_hash(seed_block)
    snaps = pick_snapshots(seed_hash, start_block, end_block)

    owner = reader.owner_coldkey()
    skip_hk = {h for h in [treasury_hotkey, *optia_hotkeys] if h}
    skip_ck = {c for c in [owner, treasury_coldkey, *optia_coldkeys] if c}

    earned: dict[str, float] = {}
    treasury_inflow = 0.0
    epochs = reader.earned_epochs(start_block, end_block)
    for _, hk, ck, a in epochs:
        if treasury_hotkey and hk == treasury_hotkey:
            treasury_inflow += max(0.0, a)
        if hk in skip_hk or ck in skip_ck or not ck or a <= 0:
            continue
        earned[ck] = earned.get(ck, 0.0) + a
    mine = [(b, ck, a) for b, hk, ck, a in epochs if ck in earned and hk not in skip_hk and a > 0]

    cks = list(earned)
    base = reader.stakes(start_block - 1, cks) if cks else {}   # last block of the previous week: no gap
    checks = sorted(set(snaps) | {end_block - 1})       # the last block closes the "sell in the last hour" gap
    kept = {ck: 1.0 for ck in earned}
    for b in checks:
        st = reader.stakes(b, cks) if cks else {}
        so_far: dict[str, float] = {}
        for eb, ck, a in mine:
            if eb <= b:
                so_far[ck] = so_far.get(ck, 0.0) + a
        for ck in cks:
            k = kept_share(base.get(ck, 0.0), st.get(ck, 0.0), so_far.get(ck, 0.0))
            kept[ck] = min(kept[ck], k)
    retained = {ck: kept[ck] * earned[ck] for ck in earned}

    start, step, top = ramp or (RATE_START, RATE_STEP, RATE_MAX)
    last = (history or {}).get(prev_week(week), {})
    loyal = {ck: loyalty(earned[ck], kept[ck], last.get(ck), start=start, step=step, top=top) for ck in earned}
    if rate is not None:
        loyal = {ck: (s, rate if s else 0.0) for ck, (s, _) in loyal.items()}
    streaks = {ck: {"streak": s, "kept": round(kept[ck], 6)} for ck, (s, _) in loyal.items() if s > 0}
    raw = {ck: loyal[ck][1] * earned[ck] * kept[ck] for ck in earned}
    raw = {ck: v for ck, v in raw.items() if v >= min_alpha and v > 0}   # dust never takes budget
    total_raw = sum(raw.values())
    budgets = []
    if max_total is not None and max_total >= 0:
        budgets.append(max_total)
    cap = None
    if inflow_cap is not None and inflow_cap >= 0 and treasury_hotkey:
        cap = inflow_cap * treasury_inflow
        budgets.append(cap)
    budget = min(budgets) if budgets else None
    scale = 1.0
    if budget is not None and total_raw > budget:
        scale = budget / total_raw if total_raw else 0.0
    rows = [Row(ck, round(earned[ck], 6), round(retained[ck], 6), _floor6(raw[ck] * scale), loyal[ck][0],
                round(loyal[ck][1], 4), round(kept[ck], 6)) for ck in raw]
    rows = [r for r in rows if r.bonus_alpha >= min_alpha and r.bonus_alpha > 0]
    rows.sort(key=lambda r: (-r.bonus_alpha, r.coldkey))
    return {
        "week": week, "netuid": netuid, "start_block": start_block, "end_block": end_block,
        "snapshot_blocks": snaps, "check_blocks": checks, "seed_block": seed_block, "seed_hash": seed_hash,
        "total_bonus_alpha": round(sum(r.bonus_alpha for r in rows), 6), "n_coldkeys": len(rows),
        "treasury_hotkey": treasury_hotkey, "max_ratio": top if rate is None else rate, "scale": round(scale, 9),
        "ramp": {"start": start, "step": step, "max": top, "keep_full": KEEP_FULL, "keep_min": KEEP_MIN},
        "streaks": streaks, "prev_week_found": bool(last),
        "max_total": max_total, "min_alpha": min_alpha, "treasury_inflow_alpha": round(treasury_inflow, 6),
        "inflow_cap": inflow_cap, "cap_alpha": None if cap is None else round(cap, 6), "uncapped_alpha": round(total_raw, 6),
        "excluded_coldkeys": sorted(skip_ck), "excluded_hotkeys": sorted(skip_hk),
        "rows": [r.__dict__ for r in rows],
    }


# ---------------------------------------------------------------- outputs

def transfer_cmd(row: dict, *, treasury_hotkey: str, netuid: int, wallet_name: str, network: str,
                 proxy: str | None = None, flavor: str = "11") -> str:
    """One `btcli stake transfer` call. Flags checked with `btcli stake transfer --help`:
    btcli 11.3.8 (bittensor 11.3.8, the VPS): --wallet, --hotkey, --origin-netuid, --dest-netuid,
      --dest-coldkey, --amount-alpha, --network, --proxy-for (dispatch as that account via Proxy.proxy).
    btcli 9.20.1: --wallet-name, --hotkey, --origin-netuid, --dest-netuid, --dest, --amount, --network,
      --proxy (the real account; your wallet signs as its proxy).
    Never --yes / --no-prompt: every transfer asks for confirmation."""
    ck = row["coldkey"]
    if not SS58_RE.match(ck):
        raise ValueError(f"not an ss58 address: {ck!r}")
    q = shlex.quote
    v11 = flavor == "11"
    parts = ["btcli", "stake", "transfer", "--network", q(network),
             "--wallet" if v11 else "--wallet-name", q(wallet_name),
             "--hotkey", q(treasury_hotkey or "TREASURY_HOTKEY_NOT_SET"),
             "--origin-netuid", str(netuid), "--dest-netuid", str(netuid),
             "--dest-coldkey" if v11 else "--dest", ck,
             "--amount-alpha" if v11 else "--amount", f"{row['bonus_alpha']:.6f}"]
    if proxy:
        parts += ["--proxy-for" if v11 else "--proxy", q(proxy)]
    return " ".join(parts)


def transfers_script(res: dict, *, wallet_name: str, network: str, proxy: str | None = None,
                     flavor: str = "11") -> str:
    th = res["treasury_hotkey"]
    lines = [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        f"# SN47 (Optia) stake rewards for {res['week']}, blocks {res['start_block']} to {res['end_block']}.",
        "# Paid from the Optia Treasury, not the owner cut. Written by sn47im/stake_rewards.py (read-only).",
        f"# {res['n_coldkeys']} transfers, {res['total_bonus_alpha']:.6f} alpha in total.",
        f"# Seed block {res['seed_block']}, hash {res['seed_hash']}.",
        f"# Snapshot blocks: {', '.join(str(b) for b in res['snapshot_blocks'])}.",
        f"# Each line moves alpha stake on netuid {res['netuid']} from the treasury hotkey to the recipient",
        "# coldkey. The stake stays staked on the same hotkey; nothing is sold to the pool.",
        "# btcli asks you to confirm each transfer. Check the address and amount every time.",
        f"# Flags below are for btcli {'11 (bittensor 11.3.8, as on the VPS)' if flavor == '11' else '9.20.1'}.",
        "# Run `btcli stake transfer --help` on the machine you sign from first; flag names changed between",
        "# btcli 9 and 11 (--wallet-name/--dest/--amount/--proxy became --wallet/--dest-coldkey/--amount-alpha/",
        "# --proxy-for). Regenerate with --btcli 9 or 11 to match.",
        "# Signer: the treasury coldkey wallet named below signs each transfer (one signer for now).",
        "# After the treasury moves to a multisig by coldkey swap, a multisig has no key of its own: regenerate",
        "# with --proxy MULTISIG_SS58 so a proxy delegated by the multisig signs, or submit through a multisig UI.",
        "# This file holds public addresses only. No keys, mnemonics or passwords.",
    ]
    if not th:
        lines += ['echo "TREASURY_HOTKEY is not set in sn47im config; fix it and regenerate." >&2', "exit 1"]
    lines.append("")
    for i, r in enumerate(res["rows"], 1):
        lines.append(f"# {i}/{res['n_coldkeys']} earned {r['earned_alpha']:.6f} retained "
                     f"{r['retained_alpha']:.6f} week {r.get('streak', 0)} rate {r.get('rate', 0):.0%} "
                     f"bonus {r['bonus_alpha']:.6f}")
        lines.append(transfer_cmd(r, treasury_hotkey=th, netuid=res["netuid"], wallet_name=wallet_name,
                                  network=network, proxy=proxy, flavor=flavor))
    return "\n".join(lines) + "\n"


# Transfers per batch_all extrinsic. One transfer_stake weighs about 93.2e9 ref_time and a normal extrinsic may use
# 2.60e12, so 27 fit and 28 fail with ExhaustsResources (measured on finney, Dec 23 2026). `btcli --dry-run` does not
# check this. 18 uses about 64% of the limit, which leaves room if the call gets heavier.
BATCH_MAX = 18


def batch_intents(res: dict) -> list[list[dict]]:
    """The payouts as `btcli tx batch` intents (Utility.batch_all: all or nothing), BATCH_MAX per batch."""
    th = res["treasury_hotkey"]
    items = []
    for r in res["rows"]:
        if not SS58_RE.match(r["coldkey"]):
            raise ValueError(f"not an ss58 address: {r['coldkey']!r}")
        items.append({"op": "transfer_stake", "dest_coldkey_ss58": r["coldkey"], "hotkey_ss58": th,
                      "origin_netuid": res["netuid"], "dest_netuid": res["netuid"],
                      "amount_alpha": f"{r['bonus_alpha']:.6f}"})
    return [items[i:i + BATCH_MAX] for i in range(0, len(items), BATCH_MAX)]


def batch_script(res: dict, *, wallet_name: str, network: str, **_ignored) -> str:
    """Pays in batches of BATCH_MAX. Each batch is one Utility.batch_all extrinsic: every transfer in it lands or
    none does. btcli shows the plan and asks before each one (no --yes). The first argument restarts at a later
    batch, so batches that already went through are never paid twice."""
    th = res["treasury_hotkey"]
    q = shlex.quote
    chunks = batch_intents(res)
    n = len(chunks)
    lines = [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        f"# SN47 (Optia) stake rewards for {res['week']}: {res['n_coldkeys']} transfers, "
        f"{res['total_bonus_alpha']:.6f} alpha, in {n} batch(es) of up to {BATCH_MAX}.",
        "# Each batch is one Utility.batch_all transaction: one confirmation, one signature, all or nothing.",
        "# Usage: bash FILE [first_batch]. If batch 3 fails, fix the cause and run it again with 3.",
        "# Never re-run a batch that already went through: it would pay those miners twice.",
        "# Needs btcli 11 (`btcli tx batch`). Public addresses only. No keys, mnemonics or passwords.",
        f'W="${{W:-{wallet_name}}}"   # treasury wallet name; set W=name to use another',
        'START="${1:-1}"',
        f'case "$START" in *[!0-9]*|"") echo "first_batch must be a number from 1 to {n}" >&2; exit 1;; esac',
        'echo "btcli can take up to a minute to answer. Wait for it; do not start this twice."',
    ]
    if not th:
        lines += ['echo "TREASURY_HOTKEY is not set in sn47im config; fix it and regenerate." >&2', "exit 1"]
    for i, chunk in enumerate(chunks, 1):
        total = sum(float(c["amount_alpha"]) for c in chunk)
        js = json.dumps(chunk, separators=(",", ":"))
        lines += ["", f"B{i}={q(js)}",
                  f'if [ "$START" -le {i} ]; then',
                  f'  echo; echo "=== batch {i}/{n}: {len(chunk)} transfers, {total:.6f} alpha ==="',
                  f'  btcli tx batch --network {q(network)} --wallet "$W" --intents "$B{i}"',
                  "fi"]
    return "\n".join(lines) + "\n"


def write_outputs(res: dict, out_dir: str | Path, **script_kw) -> dict[str, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    y, w = parse_week(res["week"])
    tag = f"{y}-{w:02d}"
    paths = {"csv": out / f"payouts-{tag}.csv", "json": out / f"payouts-{tag}.json",
             "sh": out / f"transfers-{tag}.sh", "batch": out / f"batch-{tag}.sh"}
    with paths["csv"].open("w", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["coldkey", "earned_alpha", "retained_alpha", "bonus_alpha"])
        for r in res["rows"]:
            wr.writerow([r["coldkey"], f"{r['earned_alpha']:.6f}", f"{r['retained_alpha']:.6f}",
                         f"{r['bonus_alpha']:.6f}"])
    paths["json"].write_text(json.dumps(res, indent=1) + "\n")
    paths["sh"].write_text(transfers_script(res, **script_kw))
    paths["batch"].write_text(batch_script(res, **script_kw))
    return paths


def _summary(res: dict) -> str:
    lines = [f"week {res['week']}  blocks {res['start_block']}..{res['end_block']}  "
             f"seed block {res['seed_block']}  snapshots {res['snapshot_blocks']}",
             f"{'coldkey':<14}{'earned':>14}{'retained':>14}{'bonus':>14}"]
    for r in res["rows"]:
        ck = r["coldkey"]
        lines.append(f"{ck[:6] + '..' + ck[-4:]:<14}{r['earned_alpha']:>14.4f}{r['retained_alpha']:>14.4f}"
                     f"{r['bonus_alpha']:>14.4f}")
    lines.append(f"total {res['total_bonus_alpha']:.4f} alpha to {res['n_coldkeys']} coldkeys"
                 + (f" (scaled x{res['scale']:.4f})" if res["scale"] < 1 else ""))
    if res.get("cap_alpha") is not None:
        lines.append(f"weekly cap {res['cap_alpha']:.4f} alpha = {res['inflow_cap']:.0%} of treasury inflow "
                     f"{res['treasury_inflow_alpha']:.4f}; uncapped total {res['uncapped_alpha']:.4f}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sn47 stake-rewards",
                                 description="Weekly SN47 stake rewards (read-only; writes CSV, JSON, btcli script)")
    ap.add_argument("--week", default=None, help="ISO week like 2026-W51 (default: last full week)")
    ap.add_argument("--netuid", type=int, default=47)
    ap.add_argument("--network", default="archive", help="network for chain reads (default archive)")
    ap.add_argument("--tx-network", default="finney", help="network written into the btcli commands")
    ap.add_argument("--out-dir", default="state/stake_rewards")
    ap.add_argument("--streaks", default=None, help="loyalty streak file (default: OUT_DIR/streaks.json)")
    ap.add_argument("--max-total", type=float, default=None, help="alpha budget; bonuses scale down to fit")
    ap.add_argument("--inflow-cap", type=float, default=None,
                    help="weekly total <= this x treasury inflow that week (default: config STAKE_REWARD_INFLOW_CAP)")
    ap.add_argument("--min-alpha", type=float, default=0.01, help="drop bonuses below this")
    ap.add_argument("--proxy", default=None, help="NAME_OR_SS58 of the treasury account the wallet signs for")
    ap.add_argument("--wallet-name", default="optia_treasury")
    ap.add_argument("--btcli", choices=["11", "9"], default="11", help="btcli flag set for the script")
    ap.add_argument("--fixture", default=None, help="read chain data from a JSON fixture (FileReader)")
    a = ap.parse_args(argv)

    from .config import CFG
    th = getattr(CFG, "TREASURY_HOTKEY", "") or ""
    tc = getattr(CFG, "TREASURY_COLDKEY", "") or ""
    optia = [h.strip() for h in (getattr(CFG, "OPTIA_HOTKEYS", "") or "").split(",") if h.strip()]
    optia_ck = [c.strip() for c in (getattr(CFG, "OPTIA_COLDKEYS", "") or "").split(",") if c.strip()]
    week = a.week or last_full_week()
    reader: ChainReader = FileReader.load(a.fixture) if a.fixture else SubtensorReader(a.netuid, a.network)
    try:
        streak_path = Path(a.streaks or Path(a.out_dir) / "streaks.json")
        history = json.loads(streak_path.read_text()) if streak_path.exists() else {}
        ramp = (CFG.STAKE_REWARD_RATE_START, CFG.STAKE_REWARD_RATE_STEP, CFG.STAKE_REWARD_RATE_MAX)
        res = compute(reader, week, netuid=a.netuid, treasury_hotkey=th, treasury_coldkey=tc, history=history, ramp=ramp,
                      optia_hotkeys=optia, optia_coldkeys=optia_ck, max_total=a.max_total, min_alpha=a.min_alpha,
                      inflow_cap=CFG.STAKE_REWARD_INFLOW_CAP if a.inflow_cap is None else a.inflow_cap)
        history[week] = res["streaks"]                       # week W+1 reads this; re-running W rewrites the same
        history = dict(sorted(history.items())[-60:])
        streak_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = streak_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(history, indent=1, sort_keys=True))
        tmp.replace(streak_path)
        if history and len(history) > 1 and not res["prev_week_found"]:
            print(f"warning: no streak record for {prev_week(week)}; every streak restarts at 15%", file=sys.stderr)
        paths = write_outputs(res, a.out_dir, wallet_name=a.wallet_name, network=a.tx_network,
                              proxy=a.proxy, flavor=a.btcli)
    except (ValueError, OSError) as e:
        print(f"stake-rewards: {e}", file=sys.stderr)
        return 2
    print(_summary(res))
    if not th:
        print("warning: TREASURY_HOTKEY is not set; the transfer script will refuse to run", file=sys.stderr)
    for p in paths.values():
        print(f"wrote {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
