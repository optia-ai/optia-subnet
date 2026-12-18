"""1.1.15: the paid detectors get a random draw of the judged rewrites, one per miner first, not the best readability."""
from __future__ import annotations

import random
from collections import Counter
from types import SimpleNamespace

from sn47im.humanizer import paid_draw


def _passed():
    # miner 1 sends 6 rewrites at readability 9; miners 2 and 3 send one each at 8
    rows = [({"uid": 1, "n": i}, SimpleNamespace(readability=9.0)) for i in range(6)]
    rows += [({"uid": 2, "n": 0}, SimpleNamespace(readability=8.0)), ({"uid": 3, "n": 0}, SimpleNamespace(readability=8.0))]
    return rows


def test_one_per_miner_first_and_nothing_lost():
    p = _passed()
    out = paid_draw(p, random.Random(3))
    assert sorted(id(x) for x in out) == sorted(id(x) for x in p)
    assert {c["uid"] for c, _ in out[:3]} == {1, 2, 3}       # each miner once before miner 1's second
    assert all(c["uid"] == 1 for c, _ in out[3:])


def test_first_slot_is_fair_across_miners_not_readability():
    first = Counter(paid_draw(_passed(), random.Random(s))[0][0]["uid"] for s in range(3000))
    assert all(800 < first[u] < 1200 for u in (1, 2, 3))     # about 1/3 each, though miner 1 has 6x the rewrites
