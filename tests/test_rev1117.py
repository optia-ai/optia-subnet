"""1.1.17: a daily Pangram lottery (one whole rewrite per miner a day, plus daily follow-ups for miners that passed);
the humanizer pool pays only miners whose 7-day mean Pangram reading passes; with no passer, half the pool rolls
over (held by the treasury, paid back out later) and half goes to the treasury."""
from __future__ import annotations

import time

from sn47im.config import Config
from sn47im.humanizer import HumanizerScorer
from sn47im.scoring import JobScore
from sn47im.state import DAY, MinerStats, ScoreState

NOW = time.time()


def _cfg():
    cfg = Config()
    cfg.HUMANIZER_PASS_ONLY = True
    cfg.TASK_SHARES = "answer:0.5,humanizer:0.5"
    return cfg


def _state(cfg, pangram: dict[int, float]):
    st = ScoreState()
    for uid in (1, 2, 3):
        st.miners[uid] = MinerStats(hotkey=f"hk{uid}", coldkey=f"ck{uid}", ip=f"10.0.{uid}.1")
        for _ in range(30):
            st.record({uid: JobScore(uid, 0.9, True)}, set(), cfg, NOW)
    for uid, p in pangram.items():
        for _ in range(5):
            st.record({uid: JobScore(uid, 0.02, True, parts={"detectors": {"pangram": p}})}, set(), cfg, NOW,
                      task="humanizer")
    return st


def test_only_pangram_passers_are_paid():
    cfg = _cfg()
    a = _state(cfg, {1: 0.8, 2: 0.3, 3: 0.0}).allocate(0.0, cfg, NOW, treasury_uid=9, budget=1.0)
    w = a.weights
    assert abs(w[1] - (0.5 / 3 + 0.5)) < 1e-6           # the whole humanizer pool, plus its answer third
    assert abs(w[2] - 0.5 / 3) < 1e-6 and abs(w[3] - 0.5 / 3) < 1e-6
    assert a.hum_carry_in == 0


def test_no_passer_half_rolls_over_half_to_treasury_then_pays_out():
    cfg = _cfg()
    st = _state(cfg, {1: 0.1, 2: 0.0})
    a = st.allocate(0.0, cfg, NOW, treasury_uid=9, budget=1.0)
    assert abs(a.weights[9] - 0.5) < 1e-6                  # the pool sits with the treasury, not the answer pool
    assert abs(a.hum_pool - 0.5) < 1e-6 and abs(a.hum_carry_in - 0.25) < 1e-6
    st.hum_carry_t = NOW - 3600
    st.settle_carry(a, cfg, NOW)
    assert abs(st.hum_carry - 0.25 / 24) < 1e-9            # an hour of half the pool owed
    for _ in range(10):                                    # miner 2 starts passing (mean 0.6 over 15 readings)
        st.record({2: JobScore(2, 0.85, True, parts={"detectors": {"pangram": 0.9}})}, set(), cfg, NOW, task="humanizer")
    cfg.BUDGET_MAX = 0.6
    b = st.allocate(0.0, cfg, NOW, treasury_uid=9, budget=0.6)
    assert b.hum_carry_out > 0 and b.weights[2] > 0.6 * 0.5   # its pool plus the rollover, taken from the treasury
    st.hum_carry_t = NOW - 3600
    st.settle_carry(b, cfg, NOW + 1)
    assert st.hum_carry == 0.0


def test_lottery_one_per_miner_a_day_and_follow_ups():
    cfg = Config()
    cfg.HUMANIZER_OPEN_SCORED = False
    sc = HumanizerScorer(None, None, None, cfg)
    passed = [({"uid": u}, None) for u in (1, 1, 2, 3, 4, 5)]
    sc._passed_at["5"] = NOW - DAY                         # passed yesterday: a follow-up today
    picks = sc._lottery("pangram", passed, 2, NOW)
    assert picks[0] == (5, True) and len(picks) == 3 and len({passed[i][0]["uid"] for i, _ in picks}) == 3
    sc._checked["pangram"] = [1, 2, 3, 4, 5]               # everyone checked today: nothing more
    assert sc._lottery("pangram", passed, 10, NOW) == []
    assert cfg.HUMANIZER_PAID_WINDOW_WORDS == 0            # whole rewrites
