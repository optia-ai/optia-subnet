"""End-to-end: real miner servers + signing + validator against fake engines.
Honest miners must out-earn every cheating behaviour, and attacks on the validator must not stop it."""
import asyncio
import os

from sn47im.jobs import load_index
from sn47im.sim import simulate

INDEX = os.path.join(os.path.dirname(__file__), "..", "data", "index_prompts.jsonl")


def test_honest_miners_win(tmp_path):
    v, chain, beh = asyncio.run(simulate(24, load_index(INDEX), str(tmp_path)))
    w, _, _ = v.current_weights()
    by = {}
    for uid, b in beh.items():
        by.setdefault(b, []).append(w.get(uid, 0.0))
    honest = min(by["honest"])
    mean_honest = sum(by["honest"]) / len(by["honest"])
    for bad in ("faker", "lazy", "badmodel", "dead", "spoofer", "poison"):
        assert max(by[bad]) == 0.0, bad
    # 1.1.1: up to 3 hotkeys per coldkey or /24 earn separately, so the 3-hotkey group earns like 3 miners;
    # a 4th would add nothing (tests/test_hotkey_cap.py)
    assert sum(by["sybil"]) < 3.5 * mean_honest
    assert max(by["copier"]) < honest
    assert sum(by["colluder"]) < 0.5 * mean_honest  # a two-miner ring of fakers
    assert max(by["cheapmodel"]) < honest            # a cheaper model reported as the right one
    assert len(chain.set_calls) == 24, "weights set every round, despite the poison miner"
    q = lambda task, b: [v.state.miners[u].q(task) for u, x in beh.items() if x == b]  # noqa: E731
    for task in ("serp", "keywords", "backlinks", "signals"):
        assert max(q(task, "honest")) > 0.2, task
        for bad in ("lazy", "dead", "poison", "spoofer"):
            assert max(q(task, bad)) == 0.0, (task, bad)
    for task in ("serp", "backlinks", "signals"):    # spot checks and evidence fetches catch invented data
        for bad in ("faker", "colluder"):
            assert max(q(task, bad)) < 0.2, (task, bad)
    # rev 5: sim volume is tiny, so B sits at the 20% floor and the treasury takes the rest of the slot
    tre = next(u for u, b in beh.items() if b == "treasury")
    assert abs(w[tre] - 0.8) < 1e-6 and w.get(0, 0.0) == 0.0
    for bad in ("parrot", "scrubber"):                  # humanizer cheats: unedited copy, dropped facts
        assert max(by[bad]) == 0.0, bad
    assert max(v.state.miners[u].q("humanizer") for u, b in beh.items() if b == "honest") > 0
    assert os.path.getsize(tmp_path / "humanizer.jsonl") > 0
    assert os.path.exists(tmp_path / "public" / "daily.json")
    assert os.path.getsize(tmp_path / "data.jsonl") > 0
    assert os.path.getsize(tmp_path / "answers.jsonl") > 0
