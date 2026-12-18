"""1.1.16: the answer pool is split by engine; miners that keep erroring on a task or engine are cooled down; answer
jobs go only to engines some working miner serves."""
from __future__ import annotations

import random
import time

from bittensor_wallet import Keypair

from sn47im.chain import MockChain
from sn47im.config import Config
from sn47im.jobs import JobFactory
from sn47im.protocol import Job
from sn47im.scoring import JobScore
from sn47im.state import MinerStats, ScoreState
from sn47im.validator.core import Validator

NOW = time.time()


def _state(cfg):
    st = ScoreState()
    for uid in range(1, 6):
        st.miners[uid] = MinerStats(hotkey=f"hk{uid}", coldkey=f"ck{uid}", ip=f"10.0.{uid}.1")
    for _ in range(30):   # miners 1-4 answer Perplexity, miner 5 alone answers ChatGPT; all equally good
        for uid in range(1, 5):
            st.record({uid: JobScore(uid, 0.9, True)}, set(), cfg, NOW, engine="perplexity")
        st.record({5: JobScore(5, 0.9, True)}, set(), cfg, NOW, engine="chatgpt")
    return st


def test_answer_pool_is_split_by_engine():
    cfg = Config()
    cfg.TASK_SHARES = "answer:1"
    st = _state(cfg)
    w = st.allocate(0.0, cfg, NOW + 3600, budget=1.0).weights   # warm-up: still the single pool
    assert all(abs(w[u] - 0.2) < 1e-6 for u in range(1, 6))
    cfg.ENGINE_POOLS_WARMUP_S = 0
    w = st.allocate(0.0, cfg, NOW, budget=1.0).weights
    assert abs(w[5] - 0.5) < 1e-6                      # the only ChatGPT miner gets the ChatGPT half
    assert all(abs(w[u] - 0.125) < 1e-6 for u in range(1, 5))
    cfg.ANSWER_ENGINE_POOLS = False                    # old rule: one pool, the same for everyone
    w = _state(cfg).allocate(0.0, cfg, NOW, budget=1.0).weights
    assert all(abs(w[u] - 0.2) < 1e-6 for u in range(1, 6))


def test_engine_quality_is_seeded_from_answer_quality():
    cfg = Config()
    st = ScoreState()
    st.miners[1] = MinerStats(hotkey="a", quality=0.8)
    st.record({1: JobScore(1, 0.8, True)}, set(), cfg, NOW, engine="gemini")
    assert abs(st.miners[1].tq["answer:gemini"] - 0.8) < 1e-9 and st.miners[1].recent("answer:gemini", NOW) == 1


def _v(tmp_path):
    return Validator(keypair=Keypair.create_from_uri("//Alice"), chain=MockChain(neurons=[]), jobs=JobFactory([]),
                     transport=None, state_dir=str(tmp_path), rng=random.Random(1))


def test_erroring_miner_is_cooled_then_retried(tmp_path):
    v = _v(tmp_path)
    job = Job(prompt="q", engine="chatgpt")
    for i in range(v.cfg.FAIL_STREAK):
        assert not v.cooled(7, "answer:chatgpt")
        v._track_fails(job, {7: JobScore(7, 0.0, False, "HTTPStatusError"), 8: JobScore(8, 0.0, False, "commit failed: ConnectError")})
    assert v.cooled(7, "answer:chatgpt") and v.cooled(8, "answer:chatgpt") and not v.cooled(7, "answer:claude")
    later = time.time() + v.cfg.FAIL_COOLDOWN_S + 1
    assert not v.cooled(7, "answer:chatgpt", later)
    v._fails[(7, "answer:chatgpt")][1] = 0.0           # cooldown over: one more error cools it again at once
    v._track_fails(job, {7: JobScore(7, 0.0, False, "HTTPStatusError")})
    assert v.cooled(7, "answer:chatgpt")
    v._track_fails(job, {8: JobScore(8, 0.9, True)})   # a valid job clears it
    assert not v.cooled(8, "answer:chatgpt")


def test_scored_misses_are_not_errors(tmp_path):
    v = _v(tmp_path)
    job = Job(prompt="q", engine="claude")
    for _ in range(10):
        v._track_fails(job, {7: JobScore(7, 0.0, False, "failed spot check")})
    assert not v.cooled(7, "answer:claude")


def test_jobs_only_for_live_engines():
    jf = JobFactory([{"prompt": "best crm"}], rng=random.Random(2))
    jf.live_engines = {"perplexity", "claude"}
    ans = lambda: [j.engine for _ in range(300) for j in jf.make(1, {"answer"}) if j.task == "answer"]  # noqa: E731
    assert set(ans()) == {"perplexity", "claude"}
    jf.live_engines = set()                            # nothing known: every engine
    assert len(set(ans())) > 2
