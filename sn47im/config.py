"""All tunable numbers in one place. Every value can be overridden with an env var of the same name."""
from __future__ import annotations

import os
from dataclasses import dataclass, fields


def _env(name: str, default):
    v = os.environ.get(name)
    if v is None:
        return default
    t = type(default)
    if t is bool:
        return v.lower() in ("1", "true", "yes")
    return t(v)


PINNED = {"TREASURY_HOTKEY", "TREASURY_COLDKEY"}   # never read from env: a validator can't redirect the treasury share


@dataclass
class Config:
    NETUID: int = 47
    OWNER_UID: int = 0                 # burn target: weight on the owner UID is recycled (verified on chain Nov 14 2026)

    # jobs
    MINERS_PER_JOB: int = 3            # k
    SAMPLES_PER_JOB: int = 3
    JOB_DEADLINE_S: float = 180.0
    REVEAL_TIMEOUT_S: float = 20.0
    JOBS_PER_ROUND: int = 8
    ROUND_INTERVAL_S: float = 60.0
    ROUNDS_IN_FLIGHT: int = 3          # 1.1.12: rounds overlap; a slow miner holds up only its own round (1 = off)
    CANARY_RATE: float = 0.05
    # spot checks (cost cut, Dec 13 2026): a per-miner daily floor instead of a share of jobs. Every other task is
    # checked by cross-miner agreement, canaries and freshness on 100% of jobs.
    SPOT_PER_MINER_DAY: str = "serp:5,answer:1"   # random spot checks each miner gets per UTC day, per task
    SPOT_EXTRA_RATE: float = 0.0       # extra random spot checks on any job of a spot task (0 = floor only)
    CANARY_SPOT: str = "all_miss"      # the validator runs a canary itself only when every miner missed it
    CANARY_SPOT_MAX_DAY: int = 20
    STRIKE_ZERO_S: float = 86400.0     # one failed spot check zeroes that miner's weight for this long (0 = off)
    EXPLORE_SLOTS: int = 1             # per job, a slot reserved for a random miner (new miners get scored)

    # scoring
    EMA_ALPHA: float = 0.05
    RELIABILITY_ALPHA: float = 0.2
    QUALITY_FLOOR: float = 0.35
    QUALITY_POWER: float = 2.0
    MIN_ACTIVE_JOBS: int = 20          # valid jobs in 24h for full weight (activity check, not a volume race)
    AGREE_TOLERANCE: float = 0.10      # mention-rate gap treated as sampling noise
    AGREE_SCALE: float = 0.40          # gap beyond tolerance at which agreement hits 0
    COPY_SHINGLE: int = 5
    COPY_THRESHOLD: float = 0.8
    COPY_PENALTY: float = 0.1
    SELF_DUP_THRESHOLD: float = 0.97   # a miner's own samples this similar look replayed, not re-run
    TIMESTAMP_SLACK_S: float = 30.0
    SPOT_FAIL_BELOW: float = 0.2       # serp spot-check score under this = fake data: job 0 and a reliability strike
    SPOT_FAIL_BELOW_ANSWER: float = 0.1   # answer: spot agreement under this, while another miner matches the validator

    # tasks (DESIGN.md section 5): share of the outside-miner budget per task pool. Data 70% + humanizer 30%.
    # An empty pool's share is redistributed pro rata to the pools that have scored miners (never to UID 0).
    TASK_SHARES: str = "answer:0.28,serp:0.175,keywords:0.07,backlinks:0.07,signals:0.07,local:0.035,humanizer:0.30"
    TASKS_ENABLED: str = "answer,serp,keywords,backlinks,local,signals,humanizer"

    # speed (rev 5): job score = accuracy * (1 - w) + speed * w, speed only counts when the result is accurate
    SPEED_WEIGHTS: str = "answer:0.15,serp:0.25,keywords:0.15,backlinks:0.15,signals:0.15,local:0.15,humanizer:0.0"
    SPEED_TARGETS_S: str = "answer:15,serp:2,keywords:3,backlinks:20,signals:20,local:3,humanizer:60"
    SPEED_ACCURACY_MIN: float = 0.5    # accuracy needed before speed counts at all

    # fair pay (rev 5): each passed job earns FAIR_PAY_MULT x its unit cost (USD). answer = per engine answer (sample).
    UNIT_COSTS_USD: str = "answer:0.020,serp:0.002,keywords:0.001,backlinks:0.003,signals:0.003,local:0.002,humanizer:0.008"
    FAIR_PAY_MULT: float = 1.5
    BUDGET_FLOOR: float = 0.20         # B never below 20% of the miner slot
    BUDGET_MAX: float = 1.0
    MINER_SLOT_ALPHA_DAY: float = 2376.0   # 7,200 alpha/day x 33% miner slot; used when the chain read has no emission
    ALPHA_PRICE_TAO: float = 0.005177      # fallback when no pool price has been sampled in the last hour
    PRICE_WINDOW_S: float = 3600.0         # B uses the pool's average price over this window
    TAO_USD: float = 148.56                # fallback TAO price in USD
    TAO_USD_URL: str = "https://api.coingecko.com/api/v3/simple/price?ids=bittensor&vs_currencies=usd"  # "" = use TAO_USD only

    # humanizer (rev 3 section 4)
    HUMANIZER_MAX_SCORED_DAY: int = 500    # rewrites per day sent to the commercial detectors and the judge
    HUMANIZER_PACE_BURST: int = 40         # paced budget: share of the UTC day gone x the day's max, plus this
    HUMANIZER_PAY_PER_MINER_DAY: int = 20  # rewrites per miner per UTC day that count toward the pool's pay factor
    MIN_ACTIVE_JOBS_HUMANIZER: int = 4
    HUMANIZER_EMA_DAYS: float = 7.0
    # improvement ratchet: full fair pay only for rewrites at or above the bar; the bar is BAR_FRACTION of the best
    # 7-day top-3 humanizer quality seen so far. It only rises, except a detector version change resets it.
    HUMANIZER_BAR_FRACTION: float = 0.90
    HUMANIZER_BELOW_BAR_MULT: float = 0.25    # fair-pay multiple of unit cost below the bar (FAIR_PAY_MULT at or above)
    HUMANIZER_BAR_TOP: int = 3                # the "ensemble": mean 7-day quality of the top 3 humanizer miners
    QUALITY_POWER_HUMANIZER: float = 2.0      # inside the humanizer pool, weight by score^2
    HUMANIZER_DEADLINE_S: float = 90.0
    MIN_ACTIVE_JOBS_DATA: int = 8      # like MIN_ACTIVE_JOBS, for the data tasks (fewer jobs each)
    # 1.1.16: the answer pool is split by engine (each engine paid by its own quality), so serving an engine few
    # miners serve pays more than crowding the cheapest one. Shares are relative; engines nobody serves drop out.
    ANSWER_ENGINE_POOLS: bool = True
    ANSWER_ENGINE_SHARES: str = "chatgpt:1,claude:1,perplexity:1,gemini:1,deepseek:1,glm:1,kimi:1"
    MIN_ACTIVE_JOBS_ENGINE: int = 6    # valid jobs in 24h on one engine for full weight in that engine's pool
    ENGINE_POOLS_WARMUP_S: float = 86_400.0   # per-engine history needed before the engine pools replace the single one
    # 1.1.16: a miner whose last FAIL_STREAK jobs on a task (or answer engine) all errored gets none for COOLDOWN_S
    FAIL_STREAK: int = 5
    FAIL_COOLDOWN_S: float = 3600.0
    # humanizer cost tiers (Dec 13 2026): free CPU checks on every candidate, the judge and the paid detectors only on
    # the day's best rewrites by open-detector score. Score = (detectors passed / (1 + paid detectors))^2 x readability/10.
    HUMANIZER_OPEN_DETECTOR: str = "raid"          # CPU, free, every candidate
    HUMANIZER_OPEN_SCORED: bool = False            # 1.1.6: the open detector is logged only (no rank, not in k)
    HUMANIZER_PAID_TOP_DAY: str = "gptzero:25,pangram:10"   # paid detector -> daily lottery size (1.1.17: one per miner a day)
    HUMANIZER_PAID_WINDOW_WORDS: int = 0           # paid detectors see the whole rewrite (1.1.17; 1.1.9-1.1.16: 150 words)
    # 1.1.17: the humanizer pool pays only miners whose 7-day mean reading on this detector is >= 0.5 (a pass)
    HUMANIZER_PAY_DETECTOR: str = "pangram"
    HUMANIZER_PASS_ONLY: bool = True
    HUMANIZER_PASS_MEAN: float = 0.5          # the 7-day mean p_human that counts as passing
    HUMANIZER_CARRY_SHARE: float = 0.5        # with no passing miner: this part of the pool rolls over, the rest to the treasury
    HUMANIZER_CARRY_MAX_DAYS: float = 7.0     # rollover kept at most this many days of the pool
    HUMANIZER_CARRY_PAYOUT: float = 1.0       # rollover paid out at up to this many extra pools a day
    HUMANIZER_JUDGE_TOP_DAY: int = 100
    HUMANIZER_BATCH_S: float = 21600.0             # pending rewrites are ranked and finished every 6 h
    HUMANIZER_WORDS: int = 350                     # typical rewrite length, for cost estimates only

    BENCH_BASELINE_EVERY_WEEKS: int = 4            # weekly benchmark adds the raw-draft baseline every 4th week

    # cost (USD). The owner validator's paid calls stop for the rest of the UTC day at the cap, and it logs that.
    COST_CAP_USD_DAY: float = 10.0
    COST_SERP_CHECK: float = 0.001     # Serper, $50 per 50k queries (the smallest pack)
    COST_ANSWER_CHECK: float = 0.02    # one answer spot check (OpenRouter with web search)
    COST_OTHER_CHECK: float = 0.001
    COST_PER_100W: str = "pangram:0.05,gptzero:0.015,originality:0.01,copyleaks:0.02,winston:0.02,zerogpt:0.02"
    COST_JUDGE: float = 0.0005         # Claude Haiku 5.5, ~1.3k tokens in, ~400 out
    CAPS_TTL_S: float = 600.0          # how often the validator re-reads each miner's GET /info

    # weights / burn
    WEIGHTS_INTERVAL_BLOCKS: int = 360
    WEIGHTS_RETRY_BLOCKS: int = 25     # after a failed weights call, wait this long before trying again
    BURN_MIN: float = 0.0              # floor on the burn fraction, whatever the pool says
    # 1.1.1 paid release: no burn of the miner slot (B to outside miners, 1 - B to the Optia Treasury).
    # Kill switch: SN47_BURN_FORCE=1.0 (all miner weight back to UID 0). -1 hands the burn to the old pool gate in
    # burn.py (retired, kept for tests).
    BURN_FORCE: float = 0.65           # >= 0 forces an exact burn fraction (overrides the pool gate). 1.2.0: 65% of the
                                       # miner slot to UID 0 (burned). 1.1.1-1.1.17: 0.
    POOL_STEP1_TAO: float = 120.0
    POOL_STEP2_TAO: float = 200.0
    KILL_POOL_TAO: float = 60.0        # the validator logs a kill-switch alert below this pool size

    # Optia Treasury (rev 5): receives 1 - B of the miner slot by weight (surplus only). Pinned here, NOT env-overridable,
    # so every validator computes the same weights. Own plain coldkey for now (a multisig later, by coldkey swap: then
    # only TREASURY_COLDKEY changes, in a release), never the owner coldkey.
    # Empty = no treasury: outside miners get the whole slot. Set but not matching the chain = 1 - B falls back to UID 0.
    # Fill both with scripts/pin_treasury.py (checks the SS58 checksums), never by hand-typing.
    TREASURY_HOTKEY: str = "5Dz2paohSwfApPTjv85S5Pvuj4jVAf2oyQBQvN5MJG4PXLuL"          # 1.1.1 PIN: treasury hotkey ss58
    TREASURY_COLDKEY: str = "5HavDNmHCNKRYj22HLNyQCf4ZuRiuvvLJ8urWH6f3yckfteL"         # 1.1.1 PIN: treasury coldkey ss58
    MAX_HOTKEYS_PER_COLDKEY: int = 3   # up to 3 hotkeys per coldkey earn as separate miners; more share a slot
    MAX_HOTKEYS_PER_NET24: int = 3     # same cap per /24 network (the treasury hotkey is exempt)
    STAKE_REWARD_RATE_START: float = 0.15  # holding bonus: 15% of earned in the first week you hold,
    STAKE_REWARD_RATE_STEP: float = 0.05   # +5 points each consecutive week,
    STAKE_REWARD_RATE_MAX: float = 0.30    # up to 30%. Selling half or more restarts at 15%.
    STAKE_REWARD_INFLOW_CAP: float = 0.30   # weekly stake rewards <= 30% of the treasury's alpha inflow that week
    OPTIA_HOTKEYS: str = ""            # declared Optia reference miners: scored like anyone, excluded from stake rewards
    OPTIA_COLDKEYS: str = ""           # declared Optia miner coldkeys (comma list): scored like anyone, every hotkey on them
                                       # excluded from stake rewards. Public by design: Optia's own miners are never hidden.

    # 1.2.0 (Dec 21 2026): the miner slot is split by fixed shares: BURN_FORCE to UID 0 (burned), MINER_PAY_SLOT_SHARE
    # as the miner pot, the rest (10% by default) to the Optia Treasury, which pays the weekly holding bonus. The pot
    # goes only to miners who pass the Humanizer bar, top 10 by a fixed curve (so B = pot share / unburned share).
    # Shares, not alpha amounts: the pot follows the chain's emission and halves at each halving. Ranks nobody
    # fills are withheld: HUMANIZER_CARRY_SHARE of them rolls into later pots (paid out to ranked miners at up to
    # HUMANIZER_CARRY_PAYOUT extra pots a day, kept at most HUMANIZER_CARRY_MAX_DAYS of the pot), the rest to the
    # treasury. MINER_PAY_SLOT_SHARE = 0 or PAY_TOP_CURVE = "" keeps the 1.1.x fair-pay budget and pools.
    MINER_PAY_SLOT_SHARE: float = 0.25
    PAY_GATE_HUMANIZER: bool = True    # any pay needs a 7-day mean pay-detector reading >= HUMANIZER_PASS_MEAN
    PAY_TOP_CURVE: str = "0.25,0.18,0.14,0.11,0.09,0.07,0.06,0.04,0.03,0.03"   # rank 1..10 share of the pot
    PAY_TOP_PER_COLDKEY: int = 1       # ranks one coldkey can hold
    PAY_GATE_OUTAGE_H: float = 48.0    # no pay-detector reading from any miner for this long = the detector is down
                                       # (e.g. Pangram credits out, Dec 18-20 2026): the gate opens. 0 = never opens

    # miner access control
    MIN_VALIDATOR_STAKE: float = 0.0   # alpha; raise once outside validators join
    SIGNATURE_MAX_AGE_S: float = 60.0

    # validator safety
    MAX_RESPONSE_BYTES: int = 8_000_000     # a miner reply or evidence page larger than this is cut off and fails
    ALLOW_PRIVATE_IPS: bool = False         # send jobs to / fetch evidence from private, loopback or link-local addresses (sim and tests only)

    # endpoints
    OPENROUTER_URL: str = "https://openrouter.ai/api/v1/chat/completions"
    DATAFORSEO_URL: str = "https://api.dataforseo.com/v3/serp/google/organic/live/advanced"

    @staticmethod
    def _table(spec: str) -> dict[str, float]:
        out = {}
        for part in spec.split(","):
            if ":" in part:
                k, v = part.split(":", 1)
                out[k.strip()] = float(v)
        return out

    def engine_shares(self) -> dict[str, float]:
        return self._table(self.ANSWER_ENGINE_SHARES)

    def unit_costs(self) -> dict[str, float]:
        return self._table(self.UNIT_COSTS_USD)

    def spot_target(self, task: str) -> int:
        return int(self._table(self.SPOT_PER_MINER_DAY).get(task, 0))

    def paid_top(self) -> dict[str, int]:
        return {k: int(v) for k, v in self._table(self.HUMANIZER_PAID_TOP_DAY).items()}

    def cost_per_100w(self, name: str) -> float:
        return self._table(self.COST_PER_100W).get(name, 0.0)

    def speed_weight(self, task: str) -> float:
        return self._table(self.SPEED_WEIGHTS).get(task, 0.15)

    def speed_target(self, task: str) -> float:
        return self._table(self.SPEED_TARGETS_S).get(task, 10.0)

    def optia_hotkeys(self) -> set[str]:
        return {h.strip() for h in self.OPTIA_HOTKEYS.split(",") if h.strip()}

    def optia_coldkeys(self) -> set[str]:
        return {c.strip() for c in self.OPTIA_COLDKEYS.split(",") if c.strip()}

    def pay_curve(self) -> list[float]:
        """1.2.0: the share of the daily pot paid to ranks 1..N, or [] for the 1.1.x pools."""
        if self.MINER_PAY_SLOT_SHARE <= 0:
            return []
        return [float(x) for x in self.PAY_TOP_CURVE.split(",") if x.strip()]

    def shares(self) -> dict[str, float]:
        """Enabled task pools and their share of miner emission (sums to <= 1)."""
        enabled = {t.strip() for t in self.TASKS_ENABLED.split(",") if t.strip()}
        out = {}
        for part in self.TASK_SHARES.split(","):
            if ":" in part:
                t, v = part.split(":", 1)
                if t.strip() in enabled:
                    out[t.strip()] = float(v)
        total = sum(out.values())
        return {t: v / total for t, v in out.items()} if total > 1 else out

    def __post_init__(self):
        for f in fields(self):
            if f.name in PINNED:
                continue
            setattr(self, f.name, _env("SN47_" + f.name, getattr(self, f.name)))


CFG = Config()
