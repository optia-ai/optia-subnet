"""Humanizer improvement ratchet (sn47im/humanizer_bar.py) and score^2 weights inside the humanizer pool."""
from __future__ import annotations

import json

import pytest

from sn47im import publish
from sn47im.config import Config
from sn47im.humanizer_bar import ImprovementBar, top_quality
from sn47im.state import DAY, MinerStats, ScoreState

T0 = 1_797_000_000.0 - 1_797_000_000.0 % DAY + 3600     # 01:00 UTC


def _cfg() -> Config:
    c = Config()
    c.TASK_SHARES = "answer:0.7,humanizer:0.3"
    c.TASKS_ENABLED = "answer,humanizer"
    return c


def _state(qs: dict[int, float], now: float) -> ScoreState:
    """Humanizer miners with a flat history at the given score (so their 7-day quality is that score)."""
    st = ScoreState()
    for uid, q in qs.items():
        m = MinerStats(hotkey=f"hk{uid}")
        m.hs = [[now - i * 3600, q] for i in range(10)]
        m.tjobs["humanizer"] = [now - i * 600 for i in range(10)]
        st.miners[uid] = m
    return st


def test_bar_ratchets_up_only(tmp_path):
    cfg = _cfg()
    bar = ImprovementBar.load(str(tmp_path / "bar.json"))
    assert bar.bar == 0 and bar.mult(0.01, cfg) == cfg.FAIR_PAY_MULT       # no history yet: everyone at full pay
    st = _state({1: 0.6, 2: 0.5, 3: 0.4, 4: 0.1}, T0)
    assert top_quality(st, cfg, T0) == pytest.approx(0.5)                   # mean of the top 3
    assert bar.update(st, cfg, {"raid": "v1"}, T0)
    assert bar.best == pytest.approx(0.5) and bar.bar == pytest.approx(0.45)
    assert not bar.update(st, cfg, {"raid": "v1"}, T0 + 3600)              # once per UTC day
    worse = _state({1: 0.3, 2: 0.3, 3: 0.3}, T0 + DAY)
    bar.update(worse, cfg, {"raid": "v1"}, T0 + DAY)
    assert bar.bar == pytest.approx(0.45) and bar.e7 == pytest.approx(0.3)  # a worse week never lowers it
    better = _state({1: 0.8, 2: 0.7, 3: 0.6}, T0 + 2 * DAY)
    bar.update(better, cfg, {"raid": "v1"}, T0 + 2 * DAY)
    assert bar.bar == pytest.approx(0.63)                                   # 0.9 x 0.7
    again = ImprovementBar.load(str(tmp_path / "bar.json"))                 # survives a restart
    assert again.bar == pytest.approx(0.63) and [h["bar"] for h in again.history] == [0.45, 0.45, 0.63]


def test_detector_version_change_resets_the_bar(tmp_path):
    cfg = _cfg()
    bar = ImprovementBar.load(str(tmp_path / "bar.json"))
    bar.update(_state({1: 0.8, 2: 0.8, 3: 0.8}, T0), cfg, {"raid": "v1", "gptzero": "g1"}, T0)
    assert bar.bar == pytest.approx(0.72)
    lower = _state({1: 0.4, 2: 0.4, 3: 0.4}, T0 + 3600)
    assert bar.update(lower, cfg, {"raid": "v2", "gptzero": "g1"}, T0 + 3600)  # same day, but a new detector
    assert bar.best == pytest.approx(0.4) and bar.bar == pytest.approx(0.36)
    assert bar.history[-1]["reset"] is True and bar.public()["reset_today"]
    assert not bar.update(lower, cfg, {"raid": "v2", "gptzero": "g1"}, T0 + 7200)


def test_pay_multiple_and_pool_cut_to_treasury():
    cfg = _cfg()
    bar = ImprovementBar(best=0.5, bar=0.45)
    assert bar.mult(0.45, cfg) == cfg.FAIR_PAY_MULT and bar.mult(0.44, cfg) == cfg.HUMANIZER_BELOW_BAR_MULT

    def alloc(scores):
        st = _state({1: 0.6, 2: 0.3}, T0)
        a = MinerStats(hotkey="ans")
        a.quality, a.jobs = 0.9, [T0 - i for i in range(30)]
        st.miners[5] = a
        for s in scores:
            st.add_pay("humanizer", 1, cfg, now=T0, mult=bar.mult(s, cfg))
        return st, st.allocate(0.0, cfg, now=T0, burn_uid=0, treasury_uid=9, budget=0.5)

    st, full = alloc([0.5, 0.6])                    # every rewrite at or above the bar
    assert st.humanizer_pay_factor(cfg, T0) == pytest.approx(1.0)
    assert full.pools["humanizer"] == pytest.approx(0.5 * 0.3)
    st, low = alloc([0.1, 0.2])                     # none at the bar: 0.25 / 1.5 of full pay
    f = cfg.HUMANIZER_BELOW_BAR_MULT / cfg.FAIR_PAY_MULT
    assert st.humanizer_pay_factor(cfg, T0) == pytest.approx(f)
    assert low.pools["humanizer"] == pytest.approx(0.5 * 0.3 * f)
    assert low.pools["answer"] == pytest.approx(full.pools["answer"])               # data pools untouched
    assert low.treasury_share == pytest.approx(full.treasury_share + 0.5 * 0.3 * (1 - f))
    assert sum(low.weights.values()) == pytest.approx(1.0)
    st, mixed = alloc([0.5, 0.1])                   # half the rewrites at the bar
    assert st.humanizer_pay_factor(cfg, T0) == pytest.approx((1 + f) / 2)


def test_score_squared_inside_the_humanizer_pool():
    cfg = _cfg()
    st = _state({1: 0.6, 2: 0.3}, T0)
    raw = st.raw_scores(cfg, T0, "humanizer")
    assert raw[1] / raw[2] == pytest.approx(4.0)                           # 0.6^2 / 0.3^2


def test_bar_in_public_feed(tmp_path):
    cfg = _cfg()
    st = _state({1: 0.6, 2: 0.5, 3: 0.4}, T0)
    ImprovementBar.load(str(tmp_path / "humanizer_bar.json")).update(st, cfg, {"raid": "v1"}, T0)
    alloc = st.allocate(0.0, cfg, now=T0, burn_uid=0, treasury_uid=9, budget=0.5)
    row = publish.build_row(str(tmp_path), st, alloc, {}, None, cfg, now=T0)
    assert row["humanizer_bar"]["bar"] == pytest.approx(0.45) and row["humanizer_pay_factor"] == 1.0
    publish.write(str(tmp_path), row)
    daily = json.load(open(tmp_path / "public" / "daily.json"))
    assert daily[-1]["humanizer_bar"]["best"] == pytest.approx(0.5)
