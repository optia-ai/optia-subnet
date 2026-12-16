"""1.1.13: a serp spot fail needs another miner on the job to match the validator's fetch (private miner report,
Dec 16 2026); the wrong strikes of Dec 15-16 are lifted; failed spot checks publish the job id and reference domains."""
from __future__ import annotations

import json
import time

from sn47im.chain import Neuron
from sn47im.config import Config
from sn47im.protocol import Job, Payload, SerpItem, SerpResult
from sn47im.scoring import MinerResult
from sn47im.state import WRONG_STRIKES, ScoreState
from sn47im.tasks import score_task


def _serp(job, doms, dt=0.0):
    return Payload(job_id=job.job_id, engine=job.engine, task="serp",
                   serp_result=SerpResult(engine=job.engine, query=job.prompt, fetched_at=time.time() + dt,
                                          organic=[SerpItem(rank=i + 1, url=f"https://{d}/") for i, d in enumerate(doms)]))


JOB = Job(task="serp", prompt="davinci resolve vs premiere pro", engine="google", samples=1, deadline_s=90)
MINERS = [f"m{i}.com" for i in range(10)]
OUTLIER = [f"odd{i}.com" for i in range(9)] + ["m0.com"]


def test_everyone_far_from_the_validator_is_not_a_strike():
    res = [MinerResult(u, _serp(JOB, MINERS, u * 0.01), 1) for u in (230, 231, 232)]
    scores, _ = score_task(JOB, res, _serp(JOB, OUTLIER))
    assert all(s.valid and s.reason != "failed spot check" and s.canary is None for s in scores.values())
    assert all(s.score > 0.5 for s in scores.values())


def test_a_miner_far_from_a_corroborated_fetch_still_fails():
    res = [MinerResult(1, _serp(JOB, OUTLIER), 1), MinerResult(2, _serp(JOB, MINERS, 0.01), 1)]
    scores, _ = score_task(JOB, res, _serp(JOB, MINERS))
    assert scores[1].reason == "failed spot check" and not scores[1].valid and scores[2].canary is True
    assert scores[1].parts["ref_top"] == sorted(MINERS)          # published so the miner can compare


def test_wrong_strikes_lifted_once(tmp_path):
    cfg = Config()
    st = ScoreState()
    st.sync([Neuron(u, f"hk{u}") for u in (173, 230, 99)])
    st.miners[173].strike_at, st.miners[173].reliability = WRONG_STRIKES[173] + 2, 0.8
    st.miners[230].strike_at, st.miners[230].reliability = WRONG_STRIKES[230] + 1, 0.895
    st.miners[99].strike_at, st.miners[99].reliability = WRONG_STRIKES[230], 0.8   # not on the list
    assert sorted(st.lift_strikes(WRONG_STRIKES, cfg)) == [173, 230]
    assert st.miners[173].strike_at == 0 and st.miners[173].reliability == 1.0 and st.miners[230].reliability == 1.0
    assert st.miners[99].strike_at and st.miners[99].reliability == 0.8
    assert st.lift_strikes(WRONG_STRIKES, cfg) == []                                # once


def test_leaderboard_lists_spot_fails_without_the_query(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("plb", "scripts/publish_leaderboard.py")
    plb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plb)
    now = time.time()
    p = tmp_path / "scores.jsonl"
    p.write_text(json.dumps({"t": now - 60, "job": "abc", "task": "serp", "uid": 7, "valid": False, "score": 0,
                             "reason": "failed spot check", "sched_key": "serp|US|en|secret client prompt|",
                             "parts": {"ref_top": ["a.com", "b.com"]}}) + "\n")
    s = plb.job_stats(str(p), now)[7]
    assert s["spot_fails"] == [{"t": round(now - 60), "job": "abc", "task": "serp", "ref_top": ["a.com", "b.com"]}]
    assert "secret" not in json.dumps(s["spot_fails"])
