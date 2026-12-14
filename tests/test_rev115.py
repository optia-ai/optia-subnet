"""1.1.5: fixes from a private miner report (backlink evidence, AI overview vote, keyword volumes, humanizer pacing)."""
import time

from sn47im.config import Config
from sn47im.humanizer import HumanizerScorer
from sn47im.protocol import AiBlock, Backlink, BacklinksResult, Job, KeywordRow, KeywordsResult, Payload, SerpItem, SerpResult
from sn47im.scoring import MinerResult
from sn47im.tasks import evidence_must_contain, score_task
from sn47im.validator.core import links_to, page_has_evidence

REAL = [f"site{i}.com" for i in range(10)]


# ---------- 1. backlinks: a real link, and unchecked pages aren't free ----------
def test_backlink_needs_a_real_anchor():
    page = "https://blog.example.org/post"
    assert links_to(page, '<p>see <a href="https://acme.com/pricing">Acme</a></p>', "acme.com")
    assert links_to(page, "<a class=x href='https://www.acme.com'>", "acme.com")
    assert links_to(page, '<a href="https://app.acme.com/x">', "acme.com")            # subdomain
    assert not links_to(page, "<p>We love acme.com, visit acme.com today</p>", "acme.com")   # a mention isn't a link
    assert not links_to(page, '<a href="https://notacme.com/">', "acme.com")
    assert not links_to(page, '<a href="https://acme.com.evil.net/">', "acme.com")
    j = Job(task="backlinks", prompt="acme.com", engine="backlinks", params={"target": "acme.com"})
    must = evidence_must_contain(j)
    assert must == ["link:acme.com"]
    assert not page_has_evidence(page, "acme.com is great", must)
    assert page_has_evidence(page, '<a href="//acme.com/">', must)
    sig = Job(task="signals", prompt="Acme", engine="signals", params={"brand": "Acme", "domain": "acme.com"})
    assert page_has_evidence(page, "We tried Acme last week", evidence_must_contain(sig))      # signals: mentions count


def _bl(job, urls):
    return Payload(job_id=job.job_id, engine="backlinks", task="backlinks",
                   backlinks=BacklinksResult(target=job.params["target"], fetched_at=time.time(), referring_domains=len(urls),
                                             links=[Backlink(source_url=u, target_url="https://acme.com/") for u in urls]))


def test_unverifiable_evidence_scores_zero():
    j = Job(task="backlinks", prompt="acme.com", engine="backlinks", params={"target": "acme.com"})
    good = [f"https://ref{i}.org/p" for i in range(5)]
    blocked = [f"https://blocked{i}.net/p" for i in range(5)]
    mixed = good[:3] + blocked[:2]
    verified = {u: True for u in good} | {u: None for u in blocked}
    s, _ = score_task(j, [MinerResult(1, _bl(j, good), 10), MinerResult(2, _bl(j, blocked), 10),
                          MinerResult(3, _bl(j, mixed), 10)], verified=verified)
    assert s[1].score > 0.8
    assert s[2].score == 0 and "unverifiable" in s[2].reason          # all blocked: no longer free
    assert s[3].valid and s[3].parts["precision"] == (3 + 0.5 * 2) / 5  # some blocked: half credit each


# ---------- 2. AI overview: "not checked" doesn't vote ----------
def _serp(job, ai):
    r = SerpResult(engine=job.engine, query=job.prompt, fetched_at=time.time(),
                   organic=[SerpItem(rank=i + 1, url=f"https://{d}/") for i, d in enumerate(REAL)], ai_overview=ai)
    return Payload(job_id=job.job_id, engine=job.engine, task="serp", serp_result=r)


def test_real_ai_overview_not_punished_by_non_checkers():
    j = Job(task="serp", prompt="best crm", engine="google")
    seen = AiBlock(present=True, text="overview " * 10)
    s, _ = score_task(j, [MinerResult(1, _serp(j, seen), 1), MinerResult(2, _serp(j, None), 1), MinerResult(3, _serp(j, None), 1)])
    assert s[1].parts["ai"] == 0.6 and s[2].parts["ai"] == 0.6        # was 0 for the honest miner
    s, _ = score_task(j, [MinerResult(1, _serp(j, seen), 1), MinerResult(2, _serp(j, seen), 1), MinerResult(3, _serp(j, None), 1)])
    assert s[1].parts["ai"] > 0.6 and s[3].parts["ai"] == 0.6
    absent = AiBlock(present=False)
    s, _ = score_task(j, [MinerResult(1, _serp(j, seen), 1), MinerResult(2, _serp(j, absent), 1), MinerResult(3, _serp(j, absent), 1)])
    assert s[1].parts["ai"] == 0.0                                       # checked peers still outvote a made-up overview
    assert s[2].parts["ai"] == 0.6                                       # 1 vs 1 among its peers: a tie, neutral


# ---------- 3. keyword volumes: empty peers don't vote, numbers need confirming ----------
def _kw(job, vols):
    rows = [KeywordRow(keyword=k, volume=v, monthly=[v] * 12 if v else [], cpc=2.0 if v else None, ai_volume=v // 10 if v else None,
                       autocomplete=[k + " price"]) for k, v in zip(job.params["keywords"], vols)]
    return Payload(job_id=job.job_id, engine="keywords", task="keywords",
                   keywords=KeywordsResult(fetched_at=time.time(), rows=rows, ideas=[KeywordRow(keyword=f"idea {i}") for i in range(5)]))


def test_real_volumes_not_punished_by_empty_peers():
    j = Job(task="keywords", prompt="crm", engine="keywords", params={"keywords": ["crm", "best crm"], "ideas": 5})
    s, _ = score_task(j, [MinerResult(1, _kw(j, [2400, 880]), 5), MinerResult(2, _kw(j, [None, None]), 5),
                          MinerResult(3, _kw(j, [None, None]), 5)])
    assert s[1].parts["agreement"] == 0.6                               # was 0 against peers with no numbers
    assert s[1].score >= s[2].score - 1e-9                              # real numbers never lose to empty ones
    assert s[1].parts["complete"] == s[2].parts["complete"]             # unconfirmed numbers earn no completeness
    s, _ = score_task(j, [MinerResult(1, _kw(j, [2400, 880]), 5), MinerResult(2, _kw(j, [2900, 720]), 5),
                          MinerResult(3, _kw(j, [None, None]), 5)])
    assert s[1].score > s[3].score and s[1].parts["complete"] > s[3].parts["complete"]


# ---------- 4. humanizer budget paced across the UTC day, kept over a restart ----------
def test_humanizer_budget_is_paced_and_persisted(tmp_path):
    cfg = Config()
    h = HumanizerScorer(cfg=cfg)
    day0 = 1_797_206_400.0                                  # a UTC midnight
    assert day0 % 86_400 == 0
    early = h.budget_left(day0 + 3_600)                     # 01:00 UTC
    assert early == -(-cfg.HUMANIZER_MAX_SCORED_DAY // 24) + cfg.HUMANIZER_PACE_BURST
    h._used = early
    assert h.budget_left(day0 + 3_600) == 0                 # used up for now...
    assert h.budget_left(day0 + 12 * 3_600) > 0             # ...more later in the day
    assert h.budget_left(day0 + 86_399) == cfg.HUMANIZER_MAX_SCORED_DAY - early
    p = str(tmp_path / "pending.json")
    h.pending_path = p
    h._save()
    h2 = HumanizerScorer(cfg=cfg)
    h2.attach(None, p)
    assert h2._used == early and h2.budget_left(day0 + 3_600) == 0
    assert h2.budget_left(day0 + 86_400 + 60) > 0          # new day resets
