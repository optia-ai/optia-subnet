"""Offline tests for the daily humanizer benchmark (sn47im/bench/humanizerbench.py)."""
from __future__ import annotations

import asyncio
import json
import math
import os
import stat

import pytest

from sn47im.bench import humanizerbench as hb


def run(coro):
    return asyncio.run(coro)


def words(n: int) -> str:
    return " ".join(["word"] * n)


# --- method port ------------------------------------------------------------------------------------
def test_placeholder_selection_matches_published_december_2026_cycle():
    # nonce.txt and prompts.json from github.com/HumanizerBench/humanizerbench, data/cycles/December 2026
    nonce = "a3c378638c2b1023911a2e856a6414bb6130cbecbeeb1316f08992b7f94236f4"
    expected = {
        "argumentative_essay": {"TOPIC": "urban housing affordability"},
        "cover_letter": {"ROLE": "supply-chain logistics coordinator"},
        "discussion_post": {"PROMPT": "In what ways has streaming changed the economics of independent music?"},
        "howto_blog": {"TASK": "prepare for a coding-interview loop"},
        "landing_copy": {"THING": "introducing a puppy to a multi-pet household"},
        "listicle_blog": {"THING": "starting a small backyard vegetable garden"},
        "lit_review": {"TOPIC": "the rise of long-form podcasts as a primary news source"},
        "news_article": {"TOPIC": "remote work and the future of office culture"},
        "personal_statement": {"FIELD": "atmospheric chemistry"},
        "product_desc": {"ITEM": "a magnetic phone wallet for everyday carry"},
    }
    assert hb.select_placeholders(nonce) == expected


def test_composite_matches_hand_computed_example():
    tests = [
        # bypass 0.8, cosine 0.95 -> 0.8, readability 0.9
        hb.TextResult("a", "cat_a", words(100), words(100), detector_scores={"d1": 1.0, "d2": 0.6},
                      meaning=0.95, readability=0.9),
        # bypass 0.3, cosine 0.80 -> 0.2 (+ drift), 150/100 words (+ inflation)
        hb.TextResult("b", "cat_b", words(100), words(150), detector_scores={"d1": 0.4, "d2": 0.2},
                      meaning=0.80, readability=0.7),
        # bypass 0.5, cosine 1.0 -> 1.0
        hb.TextResult("c", "cat_c", words(100), words(100), detector_scores={"d1": 0.5, "d2": 0.5},
                      meaning=1.0, readability=0.8),
        # refusal: excluded from averages, -1
        hb.TextResult("d", "cat_a", words(100), "", status="flagged", flag="refusal_in_output"),
    ]
    a = hb.aggregate(tests)
    bypass = (0.8 + 0.3 + 0.5) / 3
    meaning = (0.8 + 0.2 + 1.0) / 3
    read = (0.9 + 0.7 + 0.8) / 3
    m = bypass
    sd = math.sqrt(((0.8 - m) ** 2 + (0.3 - m) ** 2 + (0.5 - m) ** 2) / 2)   # sample stddev
    consistency = 1 - sd
    raw = 42 * bypass + 32 * meaning + 16 * read + 10 * consistency
    assert a["bypass"] == pytest.approx(bypass)
    assert a["meaning"] == pytest.approx(meaning)
    assert a["readability"] == pytest.approx(read)
    assert a["consistency"] == pytest.approx(consistency)
    assert a["composite_raw"] == pytest.approx(raw)
    assert a["penalties"] == pytest.approx(3.0)
    assert a["composite"] == pytest.approx(raw - 3.0)
    assert a["composite"] == pytest.approx(61.0167, abs=1e-3)   # by hand: 64.0167 - 3
    assert a["penalty_counts"] == {"refusal_in_output": 1, "severe_meaning_drift": 1, "length_inflation": 1}


def test_penalty_caps_and_neutral_consistency():
    tests = [hb.TextResult(str(i), "x", words(100), words(100), status="flagged", flag="identical_to_input")
             for i in range(8)]
    tests.append(hb.TextResult("ok", "x", words(100), words(100), detector_scores={"d": 1.0},
                               meaning=1.0, readability=1.0))
    a = hb.aggregate(tests)
    assert a["penalties"] == 10.0                   # 8 x 2.0 capped at 10
    assert a["consistency"] == 0.5                  # fewer than 3 categories
    assert a["composite"] == pytest.approx(42 + 32 + 16 + 5 - 10)


def test_flags():
    src = "The quick brown fox jumps over the lazy dog."
    assert hb.flag_output(src, "  ") == "refusal_in_output"
    assert hb.flag_output(src, "I'm sorry, but I can't help with that.") == "refusal_in_output"
    assert hb.flag_output(src, "the quick  brown fox jumps over the lazy dog.") == "identical_to_input"
    assert hb.flag_output(src, src, baseline=True) is None
    assert hb.flag_output(src, "A fast brown fox leaps over a sleepy dog.") is None


def test_readability_normalisation():
    assert hb.normalize_readability(0.8) == 0.8
    assert hb.normalize_readability(8) == 0.8
    assert hb.normalize_readability(80) == 0.8
    assert hb.normalize_readability(None) == 0.0


# --- generation -------------------------------------------------------------------------------------
def test_prompts_deterministic_per_date_and_cover_all_pairs():
    a = hb.build_prompts("2026-12-14")
    b = hb.build_prompts("2026-12-14")
    c = hb.build_prompts("2026-12-15")
    assert a == b
    assert [p["prompt"] for p in a] != [p["prompt"] for p in c]
    assert len(a) == 30
    pairs = {(p["slug"], p["source_model"]) for p in a}
    assert len(pairs) == 30                       # every template x every source model once
    assert all("[" not in p["prompt"] for p in a)  # all placeholders filled
    assert hb.build_prompts("2026-12-14", secret="s") != a


def test_generate_texts_sends_the_prompts_in_order():
    seen = []

    async def llm(model, prompt):
        seen.append((model, prompt))
        return f"text for {prompt}"

    texts = run(hb.generate_texts("2026-12-14", 30, llm, concurrency=1))
    prompts = hb.build_prompts("2026-12-14")
    assert [(p["model_route"], p["prompt"]) for p in prompts] == seen
    assert [t.prompt for t in texts] == [p["prompt"] for p in prompts]


# --- run_day ----------------------------------------------------------------------------------------
def _fake_kw(**over):
    kw = dict(systems=hb.fake_systems(), llm=hb.fake_llm, detectors=hb.fake_detectors(),
              embed=hb.fake_embed, readability=hb.fake_readability)
    kw.update(over)
    return kw


def test_run_day_output_shape_and_privacy(tmp_path):
    meta = {"best_miner": {"uid": 12}, "ensemble": {"uids": [12, 7, 30]}}
    res = run(hb.run_day("2026-12-14", out_dir=tmp_path, system_meta=meta, **_fake_kw()))
    pub_path = tmp_path / "humanizer-2026-12-14.json"
    priv_path = tmp_path / "private" / "humanizer-2026-12-14.json"
    assert pub_path.exists() and priv_path.exists()
    pub = json.loads(pub_path.read_text())
    assert pub == res

    # contract fields
    for k in ("date", "label", "method", "n_texts", "detectors", "detectors_missing", "systems",
              "per_detector_bypass", "texts_sha256"):
        assert k in pub
    assert pub["label"] == "self-run, HumanizerBench method"
    assert pub["method"] == "HumanizerBench methodology 1.3.0 (humanizerbench.com), self-run"
    assert pub["date"] == "2026-12-14" and pub["n_texts"] == 30
    assert pub["detectors"] == list(hb.DETECTORS) and pub["detectors_missing"] == []
    assert set(pub["systems"]) == {"best_miner", "ensemble", "raw_draft"}
    assert pub["systems"]["best_miner"]["uid"] == 12
    assert pub["systems"]["ensemble"]["uids"] == [12, 7, 30]
    for row in pub["systems"].values():
        for k in ("composite", "bypass", "meaning", "readability", "consistency", "penalties"):
            assert isinstance(row[k], (int, float)) and 0 <= row[k] <= 100
    assert set(pub["per_detector_bypass"]["best_miner"]) == set(hb.DETECTORS)
    # fakes: humanizers beat the raw draft, the ensemble is at least as good as its first candidate
    s = pub["systems"]
    assert s["ensemble"]["bypass"] >= s["best_miner"]["bypass"] > s["raw_draft"]["bypass"]

    # no source text or rewrite in the public file; texts only in private with 0600
    priv = json.loads(priv_path.read_text())
    raw_pub = pub_path.read_text()
    for t in priv["texts"]:
        assert t["text"] not in raw_pub
        assert t["text"][:60] not in raw_pub
    assert pub["texts_sha256"] == hb.texts_sha256([t["text"] for t in priv["texts"]])
    assert stat.S_IMODE(os.stat(priv_path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(priv_path.parent).st_mode) == 0o700
    assert priv["nonce"] not in raw_pub


def test_ensemble_picks_best_candidate_per_text(tmp_path):
    async def det(text):
        return 0.9 if text.startswith("GOOD") else 0.1

    async def ensemble(text):
        return ["BAD " + text, "GOOD " + text, "I'm sorry, I can't do that."]

    async def single(text):
        return ["BAD " + text]

    res = run(hb.run_day("2026-12-14", out_dir=tmp_path, n=6, **_fake_kw(
        systems={"ensemble": ensemble, "best_miner": single}, detectors={"gptzero": det})))
    priv = json.loads((tmp_path / "private" / "humanizer-2026-12-14.json").read_text())
    assert all(r["candidate_index"] == 1 and r["status"] == "complete" for r in priv["results"]["ensemble"])
    assert res["systems"]["ensemble"]["bypass"] == pytest.approx(90.0)
    assert res["systems"]["best_miner"]["bypass"] == pytest.approx(10.0)
    assert res["systems"]["ensemble"]["penalties"] == 0.0   # refusal candidate not chosen, not penalised


def test_missing_detectors_handled(tmp_path):
    async def gptzero(text):
        return 0.6

    async def pangram(text):
        return 0.2

    async def broken(text):
        raise RuntimeError("down")

    dets = {"gptzero": gptzero, "pangram": pangram, "winston": broken}
    res = run(hb.run_day("2026-12-14", out_dir=tmp_path, n=6, **_fake_kw(
        systems={"best_miner": hb.fake_systems()["best_miner"]}, detectors=dets)))
    assert res["detectors"] == ["gptzero", "pangram"]
    assert res["detectors_missing"] == ["originality", "copyleaks", "winston", "zerogpt"]
    assert res["systems"]["best_miner"]["bypass"] == pytest.approx(40.0)   # mean of the two available
    assert res["per_detector_bypass"]["best_miner"] == {"gptzero": 0.6, "pangram": 0.2}


def test_failing_system_is_excluded_not_penalised(tmp_path):
    async def down(text):
        raise ConnectionError("miner offline")

    res = run(hb.run_day("2026-12-14", out_dir=tmp_path, n=6, **_fake_kw(
        systems={"best_miner": down, "raw_draft": hb.raw_draft})))
    row = res["systems"]["best_miner"]
    assert row["excluded"] is True and row["composite"] is None and row["n_failed"] == 6
    assert res["systems"]["raw_draft"]["composite"] is not None
    assert "best_miner" not in res["per_detector_bypass"]


def test_main_dry_run_fakes(tmp_path, capsys):
    rc = hb.main(["--date", "2026-12-14", "--out-dir", str(tmp_path), "--dry-run-fakes"])
    assert rc == 0
    assert (tmp_path / "humanizer-2026-12-14.json").exists()
    out = capsys.readouterr().out
    assert "self-run, HumanizerBench method" in out


def test_main_real_mode_needs_env(tmp_path, monkeypatch, capsys):
    for e in hb._REAL_ENV:
        monkeypatch.delenv(e, raising=False)
    assert hb.main(["--date", "2026-12-14", "--out-dir", str(tmp_path)]) == 2
    assert "OPENROUTER_API_KEY" in capsys.readouterr().err
