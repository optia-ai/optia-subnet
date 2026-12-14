"""1.1.9: paid detectors see a random ~150-word passage of the rewrite (cost by the word)."""
import random

from sn47im.humanizer import detector_window

SENT = "The harbor town wakes early and the boats go out before the light comes up over the water."   # 19 words


def _text(n):
    return " ".join(f"{SENT[:-1]} number {i}." for i in range(n))   # 21 words a sentence


def test_short_text_goes_whole():
    t = _text(9)                      # 189 words < 1.3 x 150
    assert detector_window(t, 150) == t
    assert detector_window(_text(30), 0) == _text(30)


def test_window_is_a_sentence_aligned_slice_of_about_n_words():
    t = _text(30)                     # 630 words
    for seed in range(20):
        w = detector_window(t, 150, random.Random(seed))
        n = len(w.split())
        assert 150 <= n < 150 + 21 and w in t and w.startswith("The harbor")


def test_window_start_varies():
    t = _text(30)
    starts = {detector_window(t, 150, random.Random(s)).split(" number ")[1].split(".")[0] for s in range(40)}
    assert len(starts) >= 8           # miners can't predict which passage is checked


def test_scorer_sends_the_window_to_paid_detectors():
    from sn47im.config import Config
    from sn47im.humanizer import HumanizerScorer, plain_text
    from tests.test_rev5 import NOW, Emb, _final
    from tests.test_rev116 import ByLen, Counting
    long_src = _text(30)
    for words, whole in ((150, False), (0, True)):
        cfg = Config()
        cfg.HUMANIZER_PAID_TOP_DAY, cfg.HUMANIZER_BATCH_S, cfg.HUMANIZER_PAID_WINDOW_WORDS = "pangram:1", 86_400, words
        panel = Counting()
        sc = HumanizerScorer(panel, Emb(), ByLen(), cfg)
        sc.pending.append({"t": NOW, "job": "j", "kind": "index", "uid": 1, "src": long_src,
                           "text": long_src, "meaning": 0.9, "open": 0.0})
        _final(sc)
        assert len(panel.paid) == 1
        sent = panel.paid[0]
        assert (sent == plain_text(long_src)) is whole and (whole or 150 <= len(sent.split()) < 171)
