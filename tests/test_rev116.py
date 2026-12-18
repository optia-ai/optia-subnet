"""1.1.6: humanizer fixes from a private miner report (the open detector scored markdown, not writing)."""
import asyncio
import json
import os
import random
import re

from sn47im.config import Config
from sn47im.humanizer import FLOOR, JUDGE_SYSTEM, Detection, FakeJudge, HumanizerScorer, Verdict, integrity, plain_text
from tests.test_rev5 import NOW, SRC, Emb, _final, _job, _res, _rewrite

SEED = os.path.join(os.path.dirname(__file__), "..", "data", "humanizer_seed.jsonl")
DRAFTS = [json.loads(line)["text"] for line in open(SEED) if line.strip()]


def test_plain_text_drops_markers_keeps_words():
    md = ("## Why it matters\n\n**Fast setup:** done in *2 days*.\n\n- a [demo](https://x.co) call\n1. one\n> quote\n\n---\n"
          "Use `code` and a_b and 2*3*4.")
    t = plain_text(md)
    assert "#" not in t and "**" not in t and "](" not in t and "`" not in t and "---" not in t
    assert "Why it matters" in t and "Fast setup: done in 2 days." in t and "a demo call" in t and "2*3*4" in t and "a_b" in t
    for d in DRAFTS:
        p = plain_text(d)
        assert not re.search(r"^#|\*\*|^- ", p, re.M)
        assert len(p.split()) >= 0.9 * len(d.split())                    # only markers go


def test_markdown_shape_is_part_of_integrity():
    d = DRAFTS[0]
    assert integrity(d, d) == ""
    assert "headings" in integrity(d, re.sub(r"^## ", "# ", d, flags=re.M))              # the reported lever
    assert "bold" in integrity(d, d.replace("**", ""))
    assert "list" in integrity(d, re.sub(r"^- ", "", d, flags=re.M))
    one = d.replace("**", "", 2)                                                         # one bold label dropped: fine
    assert integrity(d, one) == ""


class Seen:
    """Records what text each detector was sent; every detector passes."""
    def __init__(self):
        self.texts = []

    async def detect(self, text, detectors):
        self.texts.append(text)
        return Detection({d: 0.99 for d in detectors}, None)


def test_detectors_see_plain_text_and_open_detector_does_not_count():
    cfg = Config()
    assert cfg.HUMANIZER_OPEN_SCORED is False
    panel = Seen()
    sc = HumanizerScorer(panel, Emb(), FakeJudge(), cfg)
    assert sc.n_detectors == 2
    job = _job()
    asyncio.run(sc.score(job, [_res(1, job, _rewrite(SRC))]))
    fin = _final(sc)
    assert len(panel.texts) == 3 and not any(re.search(r"^#", t, re.M) for t in panel.texts)
    assert fin[1].parts["k"] == 2 and fin[1].parts["n"] == 2                    # gptzero + pangram; raid not counted
    assert abs(fin[1].score - 0.8) < 1e-9                                         # FakeJudge readability 8


class OpenOnly:
    async def detect(self, text, detectors):
        return Detection({d: (0.99 if d == "raid" else 0.1) for d in detectors}, None)


def test_open_detector_alone_earns_the_floor_and_draw_is_random():
    cfg = Config()
    cfg.HUMANIZER_JUDGE_TOP_DAY, cfg.HUMANIZER_BATCH_S = 1, 86_400
    first = set()
    for seed in range(12):
        sc = HumanizerScorer(OpenOnly(), Emb(), FakeJudge(), cfg)
        sc.rng.seed(seed)
        for i, p in enumerate((0.99, 0.5, 0.01)):
            sc.pending.append({"t": NOW, "job": f"j{i}", "kind": "index", "uid": i + 1, "src": SRC, "text": _rewrite(SRC),
                               "meaning": 0.9, "open": p})
        fin = _final(sc)
        judged = [u for u, f in fin.items() if "drawn" not in f.reason]
        assert len(judged) == 1 and fin[judged[0]].score == FLOOR                # raid passing alone is worth nothing
        first.add(judged[0])
    assert first == {1, 2, 3}                                                     # not decided by the open detector


class ByLen:
    async def judge(self, src, out):
        return Verdict(9.0 if "BEST" in out else 7.5, 7.0, 0)


class Counting:
    def __init__(self):
        self.paid = []

    async def detect(self, text, detectors):
        self.paid += [text for d in detectors if d != "raid"]
        return Detection({d: 0.9 for d in detectors}, None)


def test_paid_detectors_ignore_readability():
    """1.1.15: a random draw, not best readability first (1.1.6 to 1.1.14): the better-read rewrite gets the one
    paid check only about 1 time in 5."""
    hits = 0
    for seed in range(200):
        cfg = Config()
        cfg.HUMANIZER_PAID_TOP_DAY, cfg.HUMANIZER_BATCH_S = "gptzero:1", 86_400
        panel = Counting()
        sc = HumanizerScorer(panel, Emb(), ByLen(), cfg, rng=random.Random(seed))
        for i in range(5):
            sc.pending.append({"t": NOW, "job": f"j{i}", "kind": "index", "uid": i + 1, "src": SRC,
                               "text": _rewrite(SRC) + (" BEST" if i == 3 else ""), "meaning": 0.9, "open": 0.0})
        _final(sc)
        assert len(panel.paid) == 1
        hits += "BEST" in panel.paid[0]
    assert 15 < hits < 65



def test_judge_prompt_counts_only_checkable_facts():
    assert "stock phrases" in JUDGE_SYSTEM and "intensifiers" in JUDGE_SYSTEM and "checkable facts" in JUDGE_SYSTEM.lower()


def test_judge_flags_are_the_count():
    from sn47im.humanizer import JUDGE_SCHEMA, _verdict
    assert JUDGE_SCHEMA["required"][0] == "changes"
    d = {"changes": [{"original": "In today's fast-paced world", "rewrite": "", "fact": False},
                     {"original": "free parking", "rewrite": "valet parking", "fact": True}],
         "readability": 8.0, "readability_input": 7.0, "factual_changes": 2, "injection": False}
    assert _verdict(d).factual_changes == 1
    assert _verdict({k: v for k, v in d.items() if k != "changes"}).factual_changes == 2      # old shape still parses
