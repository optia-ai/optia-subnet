"""1.1.7: fixes from a private miner report (keyword numbers, unrequested business, fair pay, humanizer pay factor)."""
import time

import pytest

from sn47im.chain import Neuron
from sn47im.protocol import Job, KeywordRow, KeywordsResult, LocalResult, Payload, Place
from sn47im.scoring import JobScore, MinerResult
from sn47im.tasks import score_task
from tests.test_rev5 import _validator


def _kw(j, v):
    rows = [KeywordRow(keyword=k, volume=v, intent="commercial", competition=0.4, autocomplete=[k + " price"])
            for k in j.params["keywords"]]
    return Payload(job_id=j.job_id, engine="keywords", task="keywords",
                   keywords=KeywordsResult(fetched_at=time.time(), rows=rows, ideas=[KeywordRow(keyword=f"idea {i}") for i in range(5)]))


def test_one_unconfirmed_number_does_not_zero_the_others():
    j = Job(task="keywords", prompt="crm", engine="keywords", params={"keywords": ["crm", "best crm"], "ideas": 5})
    none, _ = score_task(j, [MinerResult(u, _kw(j, None), 5) for u in (1, 2, 3)])
    for v in (5400, 1):                                   # a real number and an invented one
        s, _ = score_task(j, [MinerResult(1, _kw(j, v), 5), MinerResult(2, _kw(j, None), 5), MinerResult(3, _kw(j, None), 5)])
        assert s[2].score == pytest.approx(none[2].score) and s[3].score == pytest.approx(none[3].score)
        assert s[1].score == pytest.approx(none[1].score)                   # unconfirmed: no gain either
    s, _ = score_task(j, [MinerResult(1, _kw(j, 5400), 5), MinerResult(2, _kw(j, 5000), 5), MinerResult(3, _kw(j, 90), 5)])
    assert s[1].score > s[3].score and s[3].parts["agreement"] < 0.5      # a contradicted number still loses


def test_unrequested_business_is_ignored():
    j = Job(task="local", prompt="dentist austin", engine="local", params={})
    names = ["Smile Co", "Bright Dental", "Austin Teeth", "Lake Dental"]

    def loc(biz):
        pack = [Place(rank=i + 1, name=n, rating=4.8, reviews=200) for i, n in enumerate(names)]
        return Payload(job_id=j.job_id, engine="local", task="local", local=LocalResult(
            query=j.prompt, fetched_at=time.time(), pack=pack,
            business=Place(name="Smile Co", rating=4.8, reviews=200, claimed=True, website="smile.co") if biz else None))
    s, _ = score_task(j, [MinerResult(1, loc(True), 4), MinerResult(2, loc(False), 4), MinerResult(3, loc(False), 4)])
    assert s[1].score == pytest.approx(s[2].score) == pytest.approx(s[3].score)
    asked = Job(task="local", prompt="dentist austin", engine="local", params={"business": "Smile Co"})
    s, _ = score_task(asked, [MinerResult(u, loc(True).model_copy(update={"job_id": asked.job_id}), 4) for u in (1, 2)]
                      + [MinerResult(3, loc(False).model_copy(update={"job_id": asked.job_id}), 4)])
    assert s[1].score > s[3].score                                          # still scored when the job asks


def test_fair_pay_scales_with_score_and_skips_weak_jobs(tmp_path):
    v = _validator(tmp_path, [Neuron(0, "owner", coldkey="oc"), Neuron(1, "a", coldkey="c1"), Neuron(2, "b", coldkey="c2")])
    job = Job(task="serp", prompt="q", engine="google")
    full = v.cfg.FAIR_PAY_MULT * v.cfg.unit_costs()["serp"]
    v._pay(job, {1: JobScore(1, 0.02, True, ""), 2: JobScore(2, 0.98, True, "")})
    units, usd = v.state.window()["serp"]
    assert units == 1 and usd == pytest.approx(full * 0.98)                 # the 0.02 job adds nothing
    v._pay(job, {1: JobScore(1, 0.5, True, "")})
    assert v.state.window()["serp"][1] == pytest.approx(full * 1.48)


def test_humanizer_pay_factor_counts_at_most_n_rewrites_per_miner(tmp_path):
    v = _validator(tmp_path, [Neuron(0, "owner", coldkey="oc")])
    v.cfg.HUMANIZER_PAY_PER_MINER_DAY = 3
    t = time.time()
    assert [v._humanizer_pay_slot(7, t) for _ in range(5)] == [True, True, True, False, False]
    assert v._humanizer_pay_slot(8, t) is True                             # per miner
    assert v._humanizer_pay_slot(7, t + 86_400) is True                    # resets each UTC day


def test_pangram_only_bench_is_labelled_and_published(tmp_path):
    import json

    from sn47im import publish
    from sn47im.bench import humanizerbench as hb
    out = tmp_path / "bench"
    assert hb.main(["--dry-run-fakes", "--mode", "pangram", "--baseline", "--out-dir", str(out), "--n", "4",
                    "--date", "2026-12-14"]) == 0
    d = json.loads((out / "humanizer-2026-12-14.json").read_text())
    assert d["label"] == hb.PANGRAM_LABEL and d["comparable"] is False and d["detectors"] == ["pangram"]
    assert "raw_draft" in d["systems"] and d["n_texts"] == 4
    pub = publish._bench(str(tmp_path), "2026-12-14")
    assert pub["label"] == hb.PANGRAM_LABEL and pub["comparable"] is False and "best_miner" in pub["bypass"]
