"""Data tasks: serp, keywords, backlinks, local, signals (DESIGN.md sections 1 and 4.2)."""
import time

from sn47im.chain import Neuron
from sn47im.config import Config
from sn47im.protocol import (AiBlock, Backlink, BacklinksResult, Job, KeywordRow, KeywordsResult, LocalResult, Payload, Place,
                             SerpItem, SerpResult, SignalsResult)
from sn47im.runner import robots_blocked
from sn47im.scoring import MinerResult
from sn47im.state import ScoreState
from sn47im.tasks import score_task, validate_task

NOW = time.time()


def _serp(job, doms, at=None, ai=True):
    r = SerpResult(engine=job.engine, query=job.prompt, fetched_at=at or time.time(),
                   organic=[SerpItem(rank=i + 1, url=f"https://{d}/") for i, d in enumerate(doms)],
                   ai_overview=AiBlock(present=True, text="overview " * 10) if ai else None)
    return Payload(job_id=job.job_id, engine=job.engine, task="serp", serp_result=r)


REAL = [f"site{i}.com" for i in range(10)]


def test_serp_consensus_and_freshness():
    j = Job(task="serp", prompt="best crm", engine="google")
    a, b = _serp(j, REAL), _serp(j, REAL[::-1])
    fake = _serp(j, [f"made{i}.com" for i in range(10)])
    s, _ = score_task(j, [MinerResult(1, a, 3), MinerResult(2, b, 3), MinerResult(3, fake, 3)])
    assert s[1].score > 0.8 and s[2].score > 0.8 and s[3].score < 0.2
    stale = _serp(j, REAL, at=j.issued_at - 3600)
    assert "cached" in validate_task(j, stale, 3)[1]
    wrong = Job(task="serp", prompt="best crm", engine="bing")
    assert "engine" in validate_task(wrong, a.model_copy(update={"job_id": wrong.job_id}), 3)[1]
    mode = Job(task="serp", prompt="best crm", engine="google_ai_mode")
    assert "AI Mode" in validate_task(mode, _serp(mode, REAL, ai=False), 3)[1]


def test_identical_results_are_copies():
    j = Job(task="serp", prompt="best crm", engine="google")
    a = _serp(j, REAL)
    s, copies = score_task(j, [MinerResult(1, a, 3), MinerResult(2, a.model_copy(), 3), MinerResult(3, _serp(j, REAL), 3)])
    assert (1, 2) in copies and s[2].reason == "copy" and s[3].score > s[2].score


def _kw(job, vols, fill=True):
    rows = [KeywordRow(keyword=k, volume=v, monthly=[v] * 12 if fill else [], cpc=2.0 if fill else None, competition=0.4 if fill else None,
                       intent="commercial" if fill else None, ai_volume=v // 10 if fill else None, autocomplete=[k + " price"])
            for k, v in zip(job.params["keywords"], vols)]
    return Payload(job_id=job.job_id, engine="keywords", task="keywords",
                   keywords=KeywordsResult(fetched_at=time.time(), rows=rows, ideas=[KeywordRow(keyword=f"idea {i}") for i in range(5)]))


def test_keywords_volume_agreement():
    j = Job(task="keywords", prompt="crm", engine="keywords", params={"keywords": ["crm", "best crm"], "ideas": 5})
    s, _ = score_task(j, [MinerResult(1, _kw(j, [2400, 880]), 5), MinerResult(2, _kw(j, [2900, 720]), 5),
                          MinerResult(3, _kw(j, [90000, 5]), 5)])
    assert s[1].score > 0.8 and s[3].score < s[1].score - 0.3
    half = Payload(job_id=j.job_id, engine="keywords", task="keywords",
                   keywords=KeywordsResult(fetched_at=time.time(), rows=[KeywordRow(keyword="unrelated")]))
    assert "missing" in validate_task(j, half, 5)[1]


def _bl(job, urls):
    return Payload(job_id=job.job_id, engine="backlinks", task="backlinks",
                   backlinks=BacklinksResult(target=job.params["target"], fetched_at=time.time(), referring_domains=len(urls),
                                             links=[Backlink(source_url=u, target_url="https://acme.com/") for u in urls]))


def test_backlinks_evidence_gate():
    j = Job(task="backlinks", prompt="acme.com", engine="backlinks", params={"target": "acme.com"})
    real = [f"https://ref{i}.org/p" for i in range(10)]
    fake = [f"https://invented{i}.net/p" for i in range(10)]
    verified = {u: True for u in real[:5]} | {u: False for u in fake[:5]}
    s, _ = score_task(j, [MinerResult(1, _bl(j, real), 10), MinerResult(2, _bl(j, fake), 10)], verified=verified)
    assert s[1].score > 0.8
    assert s[2].score == 0 and "evidence" in s[2].reason


def test_signals_and_local():
    j = Job(task="signals", prompt="Acme", engine="signals", params={"brand": "Acme", "domain": "acme.com"})

    def sig(urls, llms):
        return Payload(job_id=j.job_id, engine="signals", task="signals",
                       signals=SignalsResult(brand="Acme", domain="acme.com", fetched_at=time.time(), reddit_urls=urls,
                                             schema_types=["Organization"], llms_txt=llms, sitemap=True))
    good = [f"https://reddit.com/r/a/{i}" for i in range(3)]
    s, _ = score_task(j, [MinerResult(1, sig(good, True), 5), MinerResult(2, sig(good, True), 6),
                          MinerResult(3, sig(["https://reddit.com/r/fake"], False), 5)],
                      verified={good[0]: True, good[1]: True, "https://reddit.com/r/fake": False})
    assert s[1].score > 0.7 and s[3].score == 0

    lj = Job(task="local", prompt="dentist austin", engine="local", params={"business": "Smile Co"})

    def loc(names, reviews, rating=4.8, claimed=True):
        pack = [Place(rank=i + 1, name=n, rating=rating, reviews=reviews) for i, n in enumerate(names)]
        return Payload(job_id=lj.job_id, engine="local", task="local",
                       local=LocalResult(query=lj.prompt, fetched_at=time.time(), pack=pack,
                                         business=Place(name="Smile Co", rating=rating, reviews=reviews, claimed=claimed, website="smile.co")))
    names = ["Smile Co", "Bright Dental", "Austin Teeth", "Lake Dental"]
    s, _ = score_task(lj, [MinerResult(1, loc(names, 210), 4), MinerResult(2, loc(names, 212), 4),
                           MinerResult(3, loc(["Made Up", "Nobody"], 5, 3.1, False), 4)])
    assert s[1].score > 0.8 and s[3].score < 0.4


def test_task_pools_split_and_redistribute_empty_pools():
    cfg = Config()
    st = ScoreState()
    st.sync([Neuron(0, "owner"), Neuron(1, "a", ip="1.1.1.1"), Neuron(2, "b", ip="2.2.2.2")])
    now = time.time()
    st.miners[1].quality, st.miners[1].jobs = 0.9, [now] * 30          # answer only
    st.miners[2].tq["serp"], st.miners[2].tjobs["serp"] = 0.9, [now] * 30  # serp only
    w = st.weights(0.0, cfg, now)
    sh = cfg.shares()
    act = sh["answer"] + sh["serp"]
    assert abs(w[1] - sh["answer"] / act) < 1e-9 and abs(w[2] - sh["serp"] / act) < 1e-9
    assert w.get(0, 0.0) == 0.0                                          # empty pools redistribute, never to UID 0
    assert abs(sum(w.values()) - 1) < 1e-9


def test_two_hotkeys_on_one_coldkey_earn_separately():
    cfg = Config()
    st = ScoreState()
    st.sync([Neuron(0, "owner"), Neuron(1, "a", coldkey="c1", ip="1.1.1.1"), Neuron(2, "b", coldkey="c1", ip="2.2.2.2"),
             Neuron(3, "c", coldkey="c3", ip="3.3.3.3")])
    now = time.time()
    for u in (1, 2, 3):
        st.miners[u].quality, st.miners[u].jobs = 0.9, [now] * 30
    w = st.weights(0.0, cfg, now)
    assert abs(w[1] - w[3]) < 1e-9 and abs(w[2] - w[3]) < 1e-9   # under the cap of 3 per coldkey


def test_robots_parser():
    assert robots_blocked("User-agent: GPTBot\nDisallow: /\n\nUser-agent: *\nAllow: /\n") == ["GPTBot"]
    assert "ClaudeBot" not in robots_blocked("User-agent: *\nDisallow: /\n\nUser-agent: ClaudeBot\nAllow: /\n")
    assert robots_blocked("User-agent: CCBot\nUser-agent: Bytespider\nDisallow: /\n") == ["CCBot", "Bytespider"]
