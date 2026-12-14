"""The reference miner end to end: the real ApiWorker (OpenRouter and Serper mocked with httpx.MockTransport)
behind the real miner server, driven by signed validator requests, with each revealed payload checked by the
validator's own validation. Plus the ops fixes for running it as a service and the Optia-coldkey exclusion."""
import asyncio
import json
import os
import re
import sys
import time
import types

import httpx
from bittensor_wallet import Keypair

from sn47im import cli
from sn47im import runner as runner_mod
from sn47im import stake_rewards as sr
from sn47im.humanizer import MIN_EDIT, HumanizerScorer, edit_ratio, hygiene, integrity
from sn47im.jobs import JobFactory, load_index
from sn47im.miner.server import ValidatorAllowlist, create_app
from sn47im.protocol import Payload, commit_hash
from sn47im.scoring import validate
from sn47im.tasks import validate_task

V = Keypair.create_from_uri("//V")
M = Keypair.create_from_uri("//M")
DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def _rewrite(text: str) -> str:
    """A stand-in rewriter: swaps every third plain word, keeps headings, numbers and [[PLACEHOLDERS]]."""
    out = []
    for line in text.split("\n"):
        if line.lstrip().startswith("#"):
            out.append(line)
            continue
        words = line.split(" ")
        for i, w in enumerate(words):
            if i % 3 == 0 and re.fullmatch(r"[A-Za-z]+", w or "-"):
                words[i] = "plainly" if w.lower() != "plainly" else "simply"
        out.append(" ".join(words))
    return "\n".join(out)


def _api(request: httpx.Request) -> httpx.Response:
    host = request.url.host
    body = json.loads(request.content or b"{}")
    if host == "google.serper.dev":
        organic = [{"position": i, "link": f"https://site{i}.example.com/page", "title": f"Result {i}", "snippet": "s"}
                   for i in range(1, 11)]
        places = [{"position": i, "title": f"Place {i}", "cid": str(1000 + i), "rating": 4.5, "ratingCount": 10}
                  for i in range(1, 6)]
        return httpx.Response(200, json={"organic": organic, "places": places,
                                         "peopleAlsoAsk": [{"question": "what is it?"}], "relatedSearches": [{"query": "x"}]})
    if host == "openrouter.ai":
        sys_msg = body["messages"][0]["content"]
        if sys_msg.startswith("Rewrite"):
            content = _rewrite(body["messages"][-1]["content"])
        else:
            content = "Here are good options: HubSpot and Pipedrive. Sources: [hubspot](https://www.hubspot.com/crm)"
        return httpx.Response(200, json={"model": body["model"], "choices": [{"message": {"content": content}}]})
    return httpx.Response(404)


def _patch_http(monkeypatch):
    real = httpx.AsyncClient
    fake = types.SimpleNamespace(**{k: getattr(httpx, k) for k in dir(httpx) if not k.startswith("_")})
    fake.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(_api), **kw)
    monkeypatch.setattr(runner_mod, "httpx", fake)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-openrouter")
    monkeypatch.setenv("SERPER_API_KEY", "test-serper")
    monkeypatch.delenv("DATAFORSEO_LOGIN", raising=False)
    monkeypatch.delenv("DATAFORSEO_PASSWORD", raising=False)


def test_reference_miner_serves_each_task_end_to_end(monkeypatch):
    _patch_http(monkeypatch)
    worker = runner_mod.ApiWorker()
    assert {"answer", "serp", "local", "humanizer"} <= set(worker.tasks) and "backlinks" not in worker.tasks
    app = create_app(M, worker, ValidatorAllowlist(static={V.ss58_address}))
    f = JobFactory(load_index(os.path.join(DATA, "index_prompts.jsonl")),
                   local_rows=load_index(os.path.join(DATA, "local_prompts.jsonl")))
    row = f.index[0]
    answer = f._job(row, "index")
    answer.engine, answer.samples = worker.engines[0], 1
    serp = f._data_job("serp", row, "index")
    serp.engine = "google"
    local = f._data_job("local", f.local[0], "index")
    human = f.humanizer_job(load_index(os.path.join(DATA, "humanizer_seed.jsonl"))[0])

    async def go(job):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://m") as c:
            info = (await c.get("/info")).json()
            assert job.task in info["tasks"] and info["protocol"] == 2
            body = job.public().model_dump_json().encode()
            t0 = time.time()
            r = await c.post("/job", content=body, headers=sign_headers(body))
            assert r.status_code == 200 and r.json()["commit"], r.text
            rb = json.dumps({"job_id": job.job_id}).encode()
            rv = (await c.post("/reveal", content=rb, headers=sign_headers(rb))).json()
            p = Payload(**rv["payload"])
            assert commit_hash(p, rv["salt"]) == r.json()["commit"]
            return p, time.time() - t0

    for job in (answer, serp, local):
        p, lat = asyncio.run(go(job))
        ok, why = validate(job, p, lat) if job.task == "answer" else validate_task(job, p, lat)
        assert ok, f"{job.task}: {why}"

    p, lat = asyncio.run(go(human))
    assert not HumanizerScorer().validate(human, p, lat, time.time())
    clean, why = hygiene(p.humanizer.text)
    assert not why and not integrity(human.params["text"], clean)
    assert edit_ratio(human.params["text"], clean) >= MIN_EDIT


def sign_headers(body: bytes) -> dict:
    from sn47im.signing import sign_headers as sh
    return sh(V, body, M.ss58_address)


def test_btcli_falls_back_to_the_venv(monkeypatch, tmp_path):
    """systemd and PM2 start the miner without an activated venv: btcli must still be found next to Python."""
    exe = tmp_path / "bin" / "python"
    exe.parent.mkdir()
    exe.write_text("")
    (exe.parent / "btcli").write_text("#!/bin/sh\n")
    os.chmod(exe.parent / "btcli", 0o755)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.delenv("BTCLI", raising=False)
    assert cli.default_btcli() == str(exe.parent / "btcli")
    monkeypatch.setenv("BTCLI", "/opt/bt11/bin/btcli")            # an explicit path is kept as is
    assert cli.default_btcli() == "/opt/bt11/bin/btcli"
    monkeypatch.setenv("BTCLI", "btcli-missing")                   # nothing found: keep the name, doctor reports it
    assert cli.default_btcli() == "btcli-missing"


def test_declared_optia_coldkey_excluded_from_stake_rewards(monkeypatch, tmp_path):
    from tests.test_stake_rewards import HOLD, TREAS_CK, TREAS_HK, WEEK, addr, by_ck, e, fixture, run
    optia_ck = addr("optia-miner-ck")
    data = fixture([e(addr("m1"), optia_ck, 100), e(addr("m2"), optia_ck, 50), e(addr("h1"), HOLD, 100)],
                   [{"block": 0, "stakes": {optia_ck: 1000, HOLD: 1000}}])
    assert optia_ck in by_ck(run(data))                                    # without the setting it would be paid
    res = run(data, optia_coldkeys=[optia_ck])
    assert set(by_ck(res)) == {HOLD} and optia_ck in res["excluded_coldkeys"]

    from sn47im.config import CFG
    monkeypatch.setattr(CFG, "TREASURY_HOTKEY", TREAS_HK, raising=False)
    monkeypatch.setattr(CFG, "TREASURY_COLDKEY", TREAS_CK, raising=False)
    monkeypatch.setattr(CFG, "OPTIA_HOTKEYS", "", raising=False)
    monkeypatch.setattr(CFG, "OPTIA_COLDKEYS", f" {optia_ck} ,", raising=False)
    assert CFG.optia_coldkeys() == {optia_ck}
    data["earned"].append(e(TREAS_HK, TREAS_CK, 10_000))
    fx = tmp_path / "fx.json"
    fx.write_text(json.dumps(data))
    assert sr.main(["--fixture", str(fx), "--week", WEEK, "--out-dir", str(tmp_path / "out")]) == 0
    j = json.loads((tmp_path / "out" / "payouts-2026-40.json").read_text())
    assert [r["coldkey"] for r in j["rows"]] == [HOLD] and optia_ck in j["excluded_coldkeys"]


def test_dotenv_appended_key_beats_empty_example_line(monkeypatch, tmp_path):
    """cp .env.miner.example .env, then `read -s ... >> .env`: the appended key must load."""
    env = tmp_path / ".env"
    env.write_text("SN47_T_KEY=\nSN47_T_PORT=8091\nSN47_T_KEY=from-read-s\nSN47_T_PORT=9999\nSN47_T_SET=file\n")
    for k in ("SN47_T_KEY", "SN47_T_PORT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SN47_T_SET", "shell")
    cli._load_dotenv(str(env))
    assert os.environ["SN47_T_KEY"] == "from-read-s"
    assert os.environ["SN47_T_PORT"] == "8091"          # first non-empty value wins, as before
    assert os.environ["SN47_T_SET"] == "shell"          # the real environment wins
    for k in ("SN47_T_KEY", "SN47_T_PORT"):
        monkeypatch.delenv(k, raising=False)
