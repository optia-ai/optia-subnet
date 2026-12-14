"""Release review (Dec 6 2026): attacks on the validator and on the weight split."""
import asyncio
import json
import time

import pytest
from bittensor_wallet import Keypair
from pydantic import ValidationError

from sn47im.chain import BtcliChain, MockChain, Neuron, Snapshot
from sn47im.config import Config
from sn47im.jobs import JobFactory
from sn47im.protocol import Job, KeywordRow, KeywordsResult, Payload, SerpItem, SerpResult
from sn47im.scoring import MinerResult
from sn47im.state import ScoreState
from sn47im.tasks import score_task
from sn47im.validator.core import EvidenceChecker, Validator

V = Keypair.create_from_uri("//V")


def _kw_payload(job, vol):
    return Payload(job_id=job.job_id, engine="keywords", task="keywords",
                   keywords=KeywordsResult(fetched_at=time.time(), rows=[KeywordRow(keyword="crm", volume=vol, cpc=1.0)]))


# ---------------- schema limits ----------------
def test_malformed_results_fail_validation():
    job = Job(task="keywords", prompt="crm", engine="keywords", params={"keywords": ["crm"]}, samples=1)
    good = _kw_payload(job, 100).model_dump_json()
    fetched = str(json.loads(good)["keywords"]["fetched_at"])
    for bad in (good.replace('"volume":100', '"volume":-10'),            # negative: used to crash log10 and the whole round
                good.replace(fetched, "NaN"),                            # NaN timestamp: used to pass every freshness check
                good.replace('"keyword":"crm"', '"keyword":"' + "x" * 300_000 + '"')):   # oversized string
        with pytest.raises(ValidationError):
            Payload.model_validate_json(bad)


def test_scoring_survives_negative_numbers_built_without_validation():
    job = Job(task="keywords", prompt="crm", engine="keywords", params={"keywords": ["crm"]}, samples=1)
    row = KeywordRow.model_construct(keyword="crm", volume=-10, monthly=[], cpc=None, competition=None, intent=None, ai_volume=None,
                                     difficulty=None, autocomplete=[], questions=[], related=[])
    bad = Payload(job_id=job.job_id, engine="keywords", task="keywords",
                  keywords=KeywordsResult.model_construct(fetched_at=time.time(), rows=[row], ideas=[]))
    scores, _ = score_task(job, [MinerResult(1, bad, 1.0), MinerResult(2, _kw_payload(job, 100), 1.0)])
    assert all(0.0 <= s.score <= 1.0 for s in scores.values())


def test_keyword_spot_without_reference_volume_is_not_a_zero():
    job = Job(task="keywords", prompt="crm", engine="keywords", params={"keywords": ["crm"]}, samples=1)
    ref = _kw_payload(job, None)        # the reference miner has no volume source
    scores, _ = score_task(job, [MinerResult(1, _kw_payload(job, 1000), 1.0), MinerResult(2, _kw_payload(job, 1100), 1.0)], ref)
    assert scores[1].parts["spot"] == scores[1].parts["agreement"]


# ---------------- spot checks feed reliability ----------------
def _serp(job, doms):
    return Payload(job_id=job.job_id, engine=job.engine, task="serp",
                   serp_result=SerpResult(engine=job.engine, query=job.prompt, fetched_at=time.time(),
                                          organic=[SerpItem(rank=i + 1, url=f"https://{d}/") for i, d in enumerate(doms)]))


def test_colluding_fakers_fail_the_serp_spot_check():
    job = Job(task="serp", prompt="best crm", engine="google", samples=1, deadline_s=90)
    real = [f"site{i}.com" for i in range(10)]
    fake = [f"ring{i}.com" for i in range(10)]
    a, b = _serp(job, fake), _serp(job, fake)
    b.serp_result.fetched_at += 0.01                     # not byte-identical, so not caught as a copy
    honest = _serp(job, real)
    scores, copies = score_task(job, [MinerResult(1, a, 1), MinerResult(2, b, 1), MinerResult(3, honest, 1)], _serp(job, real))
    assert not copies
    assert scores[1].score == 0 and scores[1].canary is False and not scores[1].valid
    assert scores[3].score > 0.75 and scores[3].canary is True
    assert scores[3].parts["agreement"] > 0           # the ring is out of the consensus, so it cannot outvote the honest miner
    st = ScoreState()
    st.sync([Neuron(1, "a"), Neuron(3, "h")])
    for _ in range(5):
        st.record(scores, copies, Config(), task="serp")
    assert st.miners[1].reliability < 0.35 and st.miners[3].reliability == 1.0


# ---------------- clusters ----------------
def test_idle_hotkey_in_a_miners_24_gets_nothing():
    cfg = Config()
    st = ScoreState()
    st.sync([Neuron(0, "owner"), Neuron(1, "honest", ip="1.2.3.4"), Neuron(2, "spoofer", ip="1.2.3.99")])
    now = time.time()
    st.miners[1].quality, st.miners[1].jobs = 0.9, [now] * 30
    w = st.weights(0.0, cfg, now)
    assert 2 not in w                                    # an even split used to pay it half of miner 1's share
    assert abs(w[1] - 1.0) < 1e-9                        # the only active pool takes the whole slot


def test_burn_goes_to_the_owner_hotkeys_uid():
    st = ScoreState()
    st.sync([Neuron(0, "someone"), Neuron(3, "owner")])
    w = st.weights(1.0, Config(), burn_uid=3)
    assert w == {3: 1.0}


# ---------------- validator loop ----------------
def _validator(tmp_path, neurons, owner_hotkey=""):
    class Chain(MockChain):
        def snapshot(self):
            return Snapshot(block=self.block, neurons=list(self.neurons), tao_in=self.tao_in, owner_hotkey=owner_hotkey)
    chain = Chain(neurons=neurons)
    cfg = Config()
    cfg.WEIGHTS_INTERVAL_BLOCKS = 1
    v = Validator(keypair=V, chain=chain, jobs=JobFactory([{"prompt": "q", "candidates": []}], cfg=cfg), transport=None,
                  state_dir=str(tmp_path), cfg=cfg)
    return v, chain


def test_a_crashing_job_does_not_stop_weights(tmp_path):
    v, chain = _validator(tmp_path, [Neuron(0, "owner"), Neuron(1, "m", ip="8.8.8.8", port=8091)])

    async def refresh(miners):
        return None

    async def boom(job, miners):
        raise RuntimeError("scoring bug")
    v.refresh_caps = refresh
    v.run_job = boom
    asyncio.run(v.round())
    assert chain.set_calls == [([0], [65535])]           # everything burned to UID 0, but weights still set


def test_private_axons_get_no_jobs(tmp_path):
    v, _ = _validator(tmp_path, [])
    assert not v._is_miner(Neuron(5, "m", ip="127.0.0.1", port=9944), V.ss58_address)
    assert not v._is_miner(Neuron(5, "m", ip="169.254.169.254", port=80), V.ss58_address)
    assert not v._is_miner(Neuron(5, "m", ip="10.0.0.7", port=8091), V.ss58_address)
    assert v._is_miner(Neuron(5, "m", ip="8.8.8.8", port=8091), V.ss58_address)


def test_unregistered_owner_hotkey_sets_no_weights(tmp_path):
    v, chain = _validator(tmp_path, [Neuron(0, "not-the-owner")], owner_hotkey="owner")
    asyncio.run(v.round())
    assert chain.set_calls == []
    v, chain = _validator(tmp_path / "b", [Neuron(0, "x"), Neuron(4, "owner")], owner_hotkey="owner")
    asyncio.run(v.round())
    assert chain.set_calls == [([4], [65535])]


def test_evidence_checker_refuses_private_and_odd_urls():
    check = EvidenceChecker()

    async def go():
        return [await check(u, ["brand"]) for u in ("http://127.0.0.1:9944/", "http://localhost/x", "file:///etc/passwd",
                                                   "http://169.254.169.254/latest/meta-data/", "ftp://example.com/")]
    assert asyncio.run(go()) == [None] * 5


# ---------------- btcli call ----------------
def test_weights_command_matches_the_proven_timer_call():
    c = BtcliChain(wallet="w", hotkey="default")
    args = c.weights_args([0], [65535])
    assert args[:7] == ["weights", "set", "--netuid", "47", "--uids", "0", "--weights"] and args[7] == "1"
    assert "--raw-u16" not in args and "--dry-run" not in args
    args = c.weights_args([0, 5, 9], [65535, 30000, 0])
    assert args[5] == "0,5" and abs(sum(map(float, args[7].split(","))) - 1) < 1e-6
    c.dry_run = True
    c._run = lambda *a, **k: (_ for _ in ()).throw(AssertionError("btcli must not run in a dry run"))
    ok, msg = c.set_weights([0], [65535])
    assert ok and "weights set" in msg


def test_transport_caps_reply_size():
    import httpx

    from sn47im.miner.server import ValidatorAllowlist, create_app
    from sn47im.netsafe import TooLarge
    from sn47im.protocol import RevealRequest, Sample
    from sn47im.validator.core import HttpTransport

    M = Keypair.create_from_uri("//M")

    class W:
        engines, locations = ["chatgpt"], ["US"]

        async def run(self, job):
            t = time.time()
            return Payload(job_id=job.job_id, engine=job.engine, samples=[Sample(text="x" * 5000, model="openai/gpt-5.6-luna",
                                                                                 started_at=t, finished_at=t)])
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(M, W(), ValidatorAllowlist(static={V.ss58_address}))))
    n = Neuron(1, M.ss58_address, ip="8.8.8.8", port=8091)

    async def go():
        job = Job(prompt="q", engine="chatgpt", samples=1)
        r = await HttpTransport(V, client).post(n, "/job", job.public().model_dump_json().encode(), 30)
        assert r.status_code == 200 and r.json()["commit"]
        with pytest.raises(TooLarge):
            await HttpTransport(V, client, max_bytes=1000).post(n, "/reveal", RevealRequest(job_id=job.job_id).model_dump_json().encode(), 30)
    asyncio.run(go())
