"""1.2.0: the miner slot split 65% burned to UID 0 / 25% miner pot / 10% treasury (594 alpha/day pot of the 2,376), pay only
for miners through the Humanizer gate (7-day mean Pangram >= 0.5), the top 10 by a fixed curve, one rank per
coldkey; unfilled ranks are withheld (half rolls over, half to the treasury)."""
from __future__ import annotations

import time

import pytest

from sn47im.burn import burn_fraction
from sn47im.config import Config
from sn47im.scoring import JobScore
from sn47im.state import MinerStats, ScoreState

NOW = time.time()
TRE = 99


@pytest.fixture
def cfg(monkeypatch):
    monkeypatch.delenv("SN47_MINER_PAY_SLOT_SHARE", raising=False)
    monkeypatch.delenv("SN47_BURN_FORCE", raising=False)
    monkeypatch.setenv("SN47_HUMANIZER_PASS_ONLY", "1")
    c = Config()
    c.TASK_SHARES = "answer:0.5,humanizer:0.5"
    return c


def _state(cfg, n: int, pangram: dict[int, float], coldkeys: dict[int, str] | None = None, quality=None):
    st = ScoreState()
    for uid in range(1, n + 1):
        ck = (coldkeys or {}).get(uid, f"ck{uid}")
        st.miners[uid] = MinerStats(hotkey=f"hk{uid}", coldkey=ck, ip=f"10.{uid}.0.1")
        q = quality(uid) if quality else 0.5 + uid / 100
        for _ in range(30):
            st.record({uid: JobScore(uid, q, True)}, set(), cfg, NOW)
    for uid, p in pangram.items():
        for _ in range(5):
            st.record({uid: JobScore(uid, 0.02, True, parts={"detectors": {"pangram": p}})}, set(), cfg, NOW,
                      task="humanizer")
    return st


def _alloc(st, cfg):
    burn, _ = burn_fraction(None, cfg)
    return st.allocate(burn, cfg, NOW, treasury_uid=TRE, budget=0.4)


def test_defaults_65_25_10_split(cfg):
    assert cfg.BURN_FORCE == 0.65 and cfg.MINER_PAY_SLOT_SHARE == 0.25
    assert abs(sum(cfg.pay_curve()) - 1.0) < 1e-9 and len(cfg.pay_curve()) == 10
    st = _state(cfg, 12, {u: 0.8 for u in range(1, 13)})
    a = _alloc(st, cfg)
    slot = cfg.MINER_SLOT_ALPHA_DAY
    assert abs(a.weights[0] - 0.65) < 1e-9                             # 65% of the slot burned via UID 0 (1,544.4 alpha)
    paid = sum(v for u, v in a.weights.items() if u not in (0, TRE))
    assert abs(paid - 0.25) < 1e-9 and abs(paid * slot - 594) < 1e-6   # exactly the pot: 25% of the slot
    assert abs(a.weights[TRE] - 0.10) < 1e-9                           # the rest, 10%, to the treasury (237.6 alpha)
    assert abs(sum(a.weights.values()) - 1.0) < 1e-9
    assert sum(1 for u, v in a.weights.items() if u not in (0, TRE) and v > 0) == 10   # top 10 only
    best = max((u for u in a.weights if u not in (0, TRE)), key=lambda u: a.weights[u])
    assert best == 12 and abs(a.weights[12] * slot - 148.5) < 1e-6    # rank 1 = 25% of 594


def test_gate_pays_only_humanizer_passers(cfg):
    st = _state(cfg, 5, {1: 0.9, 2: 0.4, 3: 0.0})                     # only miner 1 passes; 4 and 5 never tried
    a = _alloc(st, cfg)
    paid = {u: v for u, v in a.weights.items() if u not in (0, TRE) and v > 0}
    assert set(paid) == {1}
    pot = a.hum_pool
    assert abs(paid[1] - pot * 0.25) < 1e-9                            # rank 1 only; ranks 2-10 withheld
    assert abs(a.hum_carry_in - pot * 0.75 * 0.5) < 1e-9               # half the withheld part rolls over


def test_nobody_passes_pot_withheld_then_rollover_pays_out(cfg):
    st = _state(cfg, 4, {1: 0.2, 2: 0.1})
    a = _alloc(st, cfg)
    assert all(a.weights.get(u, 0) == 0 for u in (1, 2, 3, 4))
    assert "Humanizer gate" in a.note and abs(a.hum_carry_in - a.hum_pool * 0.5) < 1e-9
    st.hum_carry_t = NOW - 7200
    st.settle_carry(a, cfg, NOW)
    assert st.hum_carry > 0
    for _ in range(20):                                                # miner 2 starts passing
        st.record({2: JobScore(2, 0.85, True, parts={"detectors": {"pangram": 0.95}})}, set(), cfg, NOW, task="humanizer")
    b = _alloc(st, cfg)
    assert b.hum_carry_out > 0 and abs(b.weights[2] - (b.hum_pool * 0.25 + b.hum_carry_out)) < 1e-9
    assert abs(sum(b.weights.values()) - 1.0) < 1e-9


def test_one_rank_per_coldkey(cfg):
    st = _state(cfg, 4, {u: 0.9 for u in range(1, 5)}, coldkeys={3: "same", 4: "same"})
    a = _alloc(st, cfg)
    assert a.weights.get(4, 0) > 0 and a.weights.get(3, 0) == 0        # the coldkey's best hotkey only


def test_owner_and_treasury_never_ranked(cfg):
    st = _state(cfg, 3, {1: 0.9, 2: 0.9, 3: 0.9})
    st.miners[TRE] = MinerStats(hotkey="tre", coldkey="treck")
    for _ in range(30):
        st.record({TRE: JobScore(TRE, 0.99, True)}, set(), cfg, NOW)
    for _ in range(5):
        st.record({TRE: JobScore(TRE, 0.02, True, parts={"detectors": {"pangram": 0.99}})}, set(), cfg, NOW, task="humanizer")
    a = _alloc(st, cfg)
    assert a.pools["ranked"] == 3


def test_legacy_path_when_pot_off(cfg):
    cfg.MINER_PAY_SLOT_SHARE = 0
    assert cfg.pay_curve() == []
    st = _state(cfg, 3, {1: 0.9})
    a = st.allocate(0.0, cfg, NOW, treasury_uid=TRE, budget=0.4)
    assert "answer" in a.pools                                         # the 1.1.x task pools


def test_gate_opens_when_the_pay_detector_is_down(cfg):
    st = _state(cfg, 12, {})                                           # nobody has any Pangram reading (outage)
    a = _alloc(st, cfg)
    assert a.pools["gate"] == -1 and "gate open" in a.note
    assert sum(1 for u, v in a.weights.items() if u not in (0, TRE) and v > 0) == 10
    cfg.PAY_GATE_OUTAGE_H = 0                                          # 0 = the gate never opens
    b = _alloc(st, cfg)
    assert all(b.weights.get(u, 0) == 0 for u in range(1, 13))


def test_old_readings_count_as_outage(cfg):
    st = _state(cfg, 3, {1: 0.2})
    for m in st.miners.values():
        m.ph = [[t - 3 * 86_400, p] for t, p in m.ph]                  # last reading 3 days ago
    assert st.pay_gate(cfg, NOW) is None


def test_detector_down_does_not_use_up_the_draw(cfg):
    import asyncio

    from sn47im.humanizer import Detection, FakeJudge, HumanizerScorer

    class DownPanel:   # Pangram answering HTTP 402: the proxy returns no reading
        async def detect(self, text, detectors=()):
            return Detection({}, 0.0)

    cfg.HUMANIZER_OPEN_SCORED = False
    sc = HumanizerScorer(DownPanel(), None, FakeJudge(), cfg)
    text = " ".join(["plain words here"] * 40)
    sc.pending = [{"uid": u, "src": text, "text": text, "open": 0.5, "meaning": 0.9} for u in (1, 2, 3)]
    out = asyncio.run(sc.finalize(NOW, force=True))
    assert len(out) == 3 and sc._paid == {} and sc._checked == {}
    assert all("pangram" not in js.parts.get("detectors", {}) for _, js, _ in out)


def test_pot_is_a_slot_share_not_an_alpha_amount(cfg):
    """The pot follows the chain's emission: a halving (smaller slot) halves it in alpha, the shares stay put."""
    st = _state(cfg, 12, {u: 0.8 for u in range(1, 13)})
    a = _alloc(st, cfg)
    cfg.MINER_SLOT_ALPHA_DAY = 1188.0                                  # after a halving
    b = _alloc(st, cfg)
    assert a.weights == b.weights
    paid = sum(v for u, v in b.weights.items() if u not in (0, TRE))
    assert abs(paid * cfg.MINER_SLOT_ALPHA_DAY - 297) < 1e-6
