"""Up to 3 hotkeys per coldkey (and per /24) earn as separate miners; a 4th shares the lowest earning one."""
from __future__ import annotations

import time

import pytest

from sn47im.chain import Neuron
from sn47im.config import Config
from sn47im.state import ScoreState


def _state(rows, now):
    """rows: (uid, coldkey, ip, quality)"""
    st = ScoreState()
    st.sync([Neuron(0, "owner")] + [Neuron(u, f"h{u}", coldkey=ck, ip=ip) for u, ck, ip, _ in rows])
    for u, _, _, q in rows:
        st.miners[u].quality, st.miners[u].jobs = q, [now] * 30
    return st


def test_three_hotkeys_on_one_coldkey_earn_separately():
    now, cfg = time.time(), Config()
    st = _state([(1, "c1", "1.1.1.1", 0.9), (2, "c1", "2.2.2.2", 0.8), (3, "c1", "3.3.3.3", 0.7),
                 (4, "c4", "4.4.4.4", 0.9)], now)
    raw = st.raw_scores(cfg, now)
    assert raw[1] == pytest.approx(raw[4])                                  # same as an unrelated miner
    assert raw[2] == pytest.approx(0.8 ** 2) and raw[3] == pytest.approx(0.7 ** 2)


def test_fourth_hotkey_shares_with_the_lowest_earning_one():
    now, cfg = time.time(), Config()
    st = _state([(1, "c1", "1.1.1.1", 0.9), (2, "c1", "2.2.2.2", 0.8), (3, "c1", "3.3.3.3", 0.7),
                 (5, "c1", "5.5.5.5", 0.6), (6, "c1", "6.6.6.6", 0.5)], now)
    raw = st.raw_scores(cfg, now)
    assert raw[1] == pytest.approx(0.81) and raw[2] == pytest.approx(0.64)   # the top 3 keep their own
    slot = 0.7 ** 2                                                         # 3rd, 4th and 5th split the 3rd's slot
    assert raw[3] + raw[5] + raw[6] == pytest.approx(slot)
    tot = 0.49 + 0.36 + 0.25
    assert raw[5] == pytest.approx(slot * 0.36 / tot) and raw[6] == pytest.approx(slot * 0.25 / tot)
    assert sum(raw[u] for u in (1, 2, 3, 5, 6)) == pytest.approx(0.81 + 0.64 + 0.49)   # extra hotkeys add nothing


def test_idle_hotkeys_do_not_count_toward_the_cap():
    now, cfg = time.time(), Config()
    st = _state([(1, "c1", "1.1.1.1", 0.9), (2, "c1", "2.2.2.2", 0.8), (3, "c1", "3.3.3.3", 0.7),
                 (5, "c1", "5.5.5.5", 0.0)], now)
    raw = st.raw_scores(cfg, now)
    assert raw[3] == pytest.approx(0.49) and raw[5] == 0.0


def test_slash24_cap_of_three():
    now, cfg = time.time(), Config()
    st = _state([(1, "a", "9.9.9.1", 0.9), (2, "b", "9.9.9.2", 0.8), (3, "c", "9.9.9.3", 0.7),
                 (4, "d", "9.9.9.4", 0.6), (7, "e", "8.8.8.8", 0.9)], now)
    raw = st.raw_scores(cfg, now)
    assert raw[1] == pytest.approx(raw[7]) and raw[2] == pytest.approx(0.64)
    assert raw[3] + raw[4] == pytest.approx(0.49)                           # 4th on the /24 shares the 3rd's slot
    cfg.MAX_HOTKEYS_PER_NET24 = 1                                           # knob: back to "one reward per /24"
    raw = st.raw_scores(cfg, now)
    assert sum(raw[u] for u in (1, 2, 3, 4)) == pytest.approx(0.81)


def test_coldkey_slots_count_once_on_the_slash24_and_copies_still_share():
    now, cfg = time.time(), Config()
    # 5 hotkeys of one coldkey on one /24: the coldkey cap leaves 3 slots, which fit the /24 cap
    st = _state([(u, "c1", f"7.7.7.{u}", q) for u, q in ((1, .9), (2, .8), (3, .7), (4, .6), (5, .5))], now)
    raw = st.raw_scores(cfg, now)
    assert sum(raw.values()) == pytest.approx(0.81 + 0.64 + 0.49)
    st = _state([(1, "a", "1.1.1.1", 0.9), (2, "b", "2.2.2.2", 0.9)], now)
    st.copy_pairs.append(("h1", "h2", now))                                 # copying: one reward, as before
    raw = st.raw_scores(cfg, now)
    assert raw[1] + raw[2] == pytest.approx(0.81)


def test_treasury_hotkey_is_exempt():
    now, cfg = time.time(), Config()
    st = _state([(1, "c1", "1.1.1.1", 0.9), (2, "c1", "2.2.2.2", 0.8), (3, "c1", "3.3.3.3", 0.7),
                 (4, "c1", "4.4.4.4", 0.6)], now)
    cfg.TREASURY_HOTKEY = "h4"
    raw = st.raw_scores(cfg, now)
    assert raw[3] == pytest.approx(0.49) and raw[4] == pytest.approx(0.36)
