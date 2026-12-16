"""1.1.14: job selection weights each task by that task's own quality (a miner report, Dec 16 2026); the Pangram
bench ranks miners by their daily Pangram readings and benches the top 3."""
from __future__ import annotations

import json
import random
import time
from collections import Counter

from bittensor_wallet import Keypair

from sn47im.bench.humanizerbench import MODES, pangram_readings, rank_for_pangram
from sn47im.chain import MockChain, Neuron
from sn47im.config import Config
from sn47im.jobs import JobFactory
from sn47im.state import MinerStats
from sn47im.validator.core import Validator

V = Keypair.create_from_uri("//Alice")


def _v(tmp_path):
    cfg = Config()
    cfg.EXPLORE_SLOTS = 0
    v = Validator(keypair=V, chain=MockChain(neurons=[]), jobs=JobFactory([], cfg=cfg), transport=None,
                  state_dir=str(tmp_path), cfg=cfg, rng=random.Random(1))
    for uid, ans, serp in ((1, 0.95, 0.0), (2, 0.0, 0.95)):   # 1: answer specialist, 2: serp specialist
        m = MinerStats(hotkey=f"hk{uid}", quality=ans)
        m.tq["serp"] = serp
        v.state.miners[uid] = m
    return v


def test_serp_jobs_follow_serp_quality_not_answer_quality(tmp_path):
    v = _v(tmp_path)
    miners = [Neuron(1, "hk1"), Neuron(2, "hk2")]
    serp = Counter(v.pick(miners, 1, "serp")[0].uid for _ in range(2000))
    ans = Counter(v.pick(miners, 1, "answer")[0].uid for _ in range(2000))
    assert serp[2] > 0.8 * 2000 and ans[1] > 0.8 * 2000


def test_pangram_ranking(tmp_path):
    now = time.time()
    p = tmp_path / "humanizer.jsonl"
    rows = [{"t": now - 60, "uid": 5, "detectors": {"pangram": 0.4}}, {"t": now - 60, "uid": 5, "detectors": {"pangram": 0.2}},
            {"t": now - 60, "uid": 6, "detectors": {"pangram": 0.0}},
            {"t": now - 9 * 86400, "uid": 7, "detectors": {"pangram": 0.9}},          # too old
            {"t": now - 60, "uid": 8, "detectors": {"raid": 0.9}}]                    # no Pangram check
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    r = pangram_readings(str(p), now)
    assert set(r) == {5, 6} and abs(r[5] - 0.3) < 1e-9 and r[6] == 0.0
    q = {5: 0.02, 6: 0.02, 7: 0.03, 8: 0.025, 9: 0.0}
    assert rank_for_pangram(q, r) == [5, 6, 7]      # checked first by reading, then unchecked by quality; q 0 never
    assert MODES["pangram"]["n"] == 7
