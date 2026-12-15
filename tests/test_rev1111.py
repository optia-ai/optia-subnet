"""1.1.11: pre-1.1.6 humanizer scores capped at the floor; the improvement bar resets on a scoring-rules change and
measures only rewrites scored since its last reset (private miner report, Dec 15 2026)."""
from __future__ import annotations

import pytest

from sn47im.config import Config
from sn47im.humanizer import FLOOR
from sn47im.humanizer_bar import RULES, ImprovementBar, top_quality
from sn47im.state import DAY, HUMANIZER_LEGACY_BEFORE, HUMANIZER_LEGACY_CAP, MinerStats, ScoreState

CUT = HUMANIZER_LEGACY_BEFORE
V = {"raid": "r1", "pangram": "p1"}


def _miner(uid: int, hs: list[list[float]]) -> MinerStats:
    m = MinerStats(hotkey=f"hk{uid}")
    m.hs = [list(x) for x in hs]
    return m


def test_legacy_cap_is_the_floor():
    assert HUMANIZER_LEGACY_CAP == FLOOR


def test_pre_116_scores_capped_on_load(tmp_path):
    st = ScoreState()
    st.miners[217] = _miner(217, [[CUT - 7200, 0.089], [CUT - 7200, 0.0], [CUT + 3600, 0.02], [CUT + 7200, 0.3]])
    st.miners[113] = _miner(113, [[CUT - 7200, 0.094], [CUT - 60, 0.02]])
    path = str(tmp_path / "scores.json")
    st.save(path)
    again = ScoreState.load(path)
    assert again.legacy_capped == 2
    assert again.miners[217].hs == [[CUT - 7200, FLOOR], [CUT - 7200, 0.0], [CUT + 3600, 0.02], [CUT + 7200, 0.3]]
    assert again.miners[113].hs == [[CUT - 7200, FLOOR], [CUT - 60, 0.02]]
    assert again.cap_legacy_humanizer() == 0                                  # idempotent


def _floor_state(now: float, extra: dict[int, float] | None = None, at: float | None = None) -> ScoreState:
    """Four miners at the floor over the last 10 hours; `extra` adds one higher score per uid at time `at`."""
    st = ScoreState()
    for uid in (1, 2, 3, 4):
        hs = [[now - i * 3600, FLOOR] for i in range(1, 11)]
        if extra and uid in extra:
            hs.append([at, extra[uid]])
        st.miners[uid] = _miner(uid, hs)
    return st


def test_rules_change_resets_and_old_scores_stop_counting(tmp_path):
    cfg = Config()
    t0 = CUT - CUT % DAY + 2 * DAY + 60                                       # a UTC day start, after the cutoff
    old = t0 - DAY + 18 * 3600                                                # yesterday's above-floor batch
    # the live 1.1.10 state: bar measured under the old signature (no rules) with the old batch counting
    bar = ImprovementBar(path=str(tmp_path / "bar.json"), best=0.0281, bar=0.0253, e7=0.0281, day="x",
                         sig="pangram=p1,raid=r1")
    st = _floor_state(t0, {1: 0.09, 2: 0.03}, old)
    assert top_quality(st, cfg, t0) > FLOOR / cfg.HUMANIZER_BAR_FRACTION        # the old batch lifts the top 3
    assert bar.update(st, cfg, V, t0)                                         # new signature: rules=RULES
    assert bar.sig.endswith(f";rules={RULES}") and bar.history[-1]["reset"] is True
    assert bar.since == t0 and bar.bar == 0 and bar.mult(FLOOR, cfg) == cfg.FAIR_PAY_MULT
    # next day: only rewrites since the reset count, all at the floor, so floor rewrites keep full pay
    t1 = t0 + DAY
    st1 = _floor_state(t1, {1: 0.09, 2: 0.03}, old)
    assert bar.update(st1, cfg, V, t1)
    assert bar.e7 == pytest.approx(FLOOR) and bar.bar == pytest.approx(0.9 * FLOOR)
    assert bar.mult(FLOOR, cfg) == cfg.FAIR_PAY_MULT
    assert ImprovementBar.load(bar.path).since == t0                          # survives a restart
    assert bar.public()["since"] == round(t0)


def test_no_detector_versions_yet_is_not_a_reset(tmp_path):
    cfg = Config()
    t0 = CUT + 3 * DAY
    bar = ImprovementBar(path=str(tmp_path / "bar.json"), best=0.5, bar=0.45, day="x", sig="raid=r1;rules=" + RULES)
    bar.update(_floor_state(t0), cfg, {}, t0)
    assert bar.since == 0 and bar.best == pytest.approx(0.5) and not bar.history[-1]["reset"]
