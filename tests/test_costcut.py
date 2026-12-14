"""Validator cost cut (Dec 13 2026): per-miner spot-check floors, strikes, canary checks on all-miss, cost cap."""
import json
import random
import time
from types import SimpleNamespace

from sn47im.config import Config
from sn47im.costs import CostMeter
from sn47im.protocol import Brand, Job, Payload, Sample
from sn47im.scoring import JobScore, MinerResult, score_job
from sn47im.state import DAY, SPOT_FAIL, ScoreState
from sn47im.validator.core import Validator
from sn47im.validator.spot import SpotPlanner

T0 = 1_797_000_000 - 1_797_000_000 % 86_400        # a UTC midnight
BR = [Brand(name=n) for n in ["Alpha", "Beta", "Gamma", "Delta"]]


def _day_of_checks(planner, task, jobs_per_day, uids=(1,), day=0):
    for i in range(jobs_per_day):
        now = T0 + day * DAY + (i + 0.5) * DAY / jobs_per_day
        if planner.want(task, list(uids), now):
            planner.mark(task, list(uids))
    return {u: planner.done.get((u, task), 0) for u in uids}


def test_spot_floor_per_miner_per_day():
    cfg = Config()
    totals, firsts = [], []
    for seed in range(40):
        p = SpotPlanner(cfg, random.Random(seed))
        _day_of_checks(p, "serp", 300, day=0)                  # day 1 learns the miner's job rate
        p.done.clear()
        hits = []
        for i in range(300):
            now = T0 + DAY + (i + 0.5) * DAY / 300
            if p.want("serp", [1], now):
                p.mark("serp", [1])
                hits.append(i)
        totals.append(len(hits))
        firsts.append(hits[0] if hits else 300)
    assert 4 <= sum(totals) / len(totals) <= 7                 # about 5 a day
    assert min(totals) >= 3
    assert len(set(firsts)) > 10                               # spread over the day, not the first jobs
    p = SpotPlanner(cfg, random.Random(1))
    assert _day_of_checks(p, "answer", 100)[1] >= 1            # answer: at least one a day
    assert _day_of_checks(SpotPlanner(cfg), "keywords", 100)[1] == 0   # other tasks: no spot checks


def test_failed_spot_check_zeroes_the_miners_day():
    cfg = Config()
    st = ScoreState()
    st.sync([SimpleNamespace(uid=1, hotkey="h1", ip="1.1.1.1", coldkey="c1"),
             SimpleNamespace(uid=2, hotkey="h2", ip="2.2.2.2", coldkey="c2")])
    now = time.time()
    for _ in range(30):
        st.record({1: JobScore(1, 0.9, True, ""), 2: JobScore(2, 0.9, True, "")}, set(), cfg, now=now, task="serp")
    assert st.raw_scores(cfg, now, "serp")[1] > 0
    st.record({1: JobScore(1, 0.0, False, SPOT_FAIL, canary=False)}, set(), cfg, now=now, task="serp")
    for task in ("serp", "answer", "humanizer"):
        assert st.raw_scores(cfg, now + 3600, task).get(1, 0) == 0     # every pool, for the day
    assert st.raw_scores(cfg, now + 3600, "serp")[2] > 0
    assert st.miners[1].strike_at == now
    st.miners[1].tjobs["serp"] = [now + DAY + 10] * 30
    assert st.raw_scores(cfg, now + DAY + 60, "serp")[1] > 0            # back after 24 h


def _payload(job, texts, cites=None):
    now = time.time()
    return Payload(job_id=job.job_id, engine=job.engine, samples=[
        Sample(text=t, citations=cites or ["https://a.com/x"], model="openai/gpt-5.6-luna", started_at=now,
               finished_at=now + 1) for t in texts])


def test_answer_spot_fail_needs_a_second_opinion():
    j = Job(prompt="best thing", engine="chatgpt", samples=3, candidates=BR)
    def texts(lead, seed):
        r = random.Random(seed)
        w = "great choice option known reliable pricing features support teams users reviews value".split()
        return [f"{lead}. " + " ".join(r.choices(w, k=40)) for _ in range(3)]
    honest = texts("Alpha and Beta lead here", 1)
    fake = texts("Gamma and Delta lead here", 3)
    ref = SimpleNamespace(payload=_payload(j, texts("Alpha and Beta lead here", 9)), serp=None)
    res = [MinerResult(1, _payload(j, honest), 5), MinerResult(2, _payload(j, texts("Alpha and Beta lead here", 2)), 5),
           MinerResult(3, _payload(j, fake), 5)]
    scores, _ = score_job(j, res, ref)
    assert scores[3].reason == SPOT_FAIL and scores[3].canary is False and scores[3].score == 0
    assert scores[1].reason == "" and scores[1].score > 0
    # the validator's run alone disagrees with every miner: no strike (its own run may be the odd one)
    scores, _ = score_job(j, [MinerResult(3, _payload(j, fake), 5)], ref)
    assert scores[3].reason != SPOT_FAIL


def test_canary_spot_only_when_every_miner_missed(tmp_path):
    cfg = Config()
    me = SimpleNamespace(cfg=cfg, spot_worker=object(), _canary_spots=("", 0),
                         costs=CostMeter(str(tmp_path / "c.json"), cfg))
    miss = {1: JobScore(1, 0.6, True, "canary unanswerable"), 2: JobScore(2, 0.6, True, "canary unanswerable")}
    some_hit = {1: JobScore(1, 1.0, True, "", canary=True), 2: JobScore(2, 0.0, True, "canary miss", canary=False)}
    assert Validator._canary_spot_due(me, miss)
    assert not Validator._canary_spot_due(me, some_hit)
    cfg.CANARY_SPOT_MAX_DAY = 1
    assert not Validator._canary_spot_due(me, miss)                     # daily cap
    assert me.costs.calls["spot_canary"] == 1


def test_cost_meter_cap_persists_and_resets(tmp_path):
    cfg = Config()
    cfg.COST_CAP_USD_DAY = 1.0
    path = str(tmp_path / "costs.json")
    m = CostMeter(path, cfg)
    assert m.allow("x", 0.6, now=T0)
    m.charge("x", 0.6, now=T0)
    assert not m.allow("y", 0.6, now=T0) and m.skipped["y"] == 1
    m2 = CostMeter(path, cfg)                                           # a restart keeps today's spend
    if m2.day == m.day:
        assert m2.total == 0.6
    assert m.allow("y", 0.6, now=T0 + DAY)                              # next UTC day
    assert json.load(open(path))["cap_usd"] == 1.0
