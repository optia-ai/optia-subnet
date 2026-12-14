"""Optia detector proxy: auth, cache, spend caps, purposes, provider parsing, Binoculars math. Offline: paid APIs go
through httpx.MockTransport and the CPU models are fakes."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time

import httpx
import pytest
from bittensor_wallet import Keypair
from fastapi.testclient import TestClient

from sn47im.chain import MockChain, Neuron
from sn47im.humanizer import Verdict
from sn47im.proxy import app as app_mod
from sn47im.proxy.config import ProxyConfig
from sn47im.proxy.providers import (BinocularsDetector, CopyleaksDetector, CpuRunner, GptZeroDetector, OriginalityDetector,
                                    PangramDetector, Providers, WinstonDetector, ZeroGptDetector, binoculars_p_human,
                                    binoculars_score)
from sn47im.signing import H_HOTKEY, H_NONCE, H_SIG, H_TS, _message, sign_headers

PAID_ENV = ("PANGRAM_API_KEY", "GPTZERO_API_KEY", "ORIGINALITY_API_KEY", "COPYLEAKS_API_KEY", "COPYLEAKS_EMAIL",
            "WINSTON_API_KEY", "ZEROGPT_API_KEY", "ANTHROPIC_API_KEY")
TEXT = " ".join(["The quick brown fox jumps over the lazy dog."] * 6)   # 54 words -> 1 unit of 100 words


def _kp() -> Keypair:
    return Keypair.create_from_mnemonic(Keypair.generate_mnemonic())


VAL1, VAL2, OUTSIDER, PROXY = _kp(), _kp(), _kp(), _kp()


# ---------------- fakes ----------------
class Api:
    """Mock paid APIs: Pangram (task + poll), GPTZero, Originality. Counts calls and checks the auth headers."""

    def __init__(self):
        self.calls: dict[str, int] = {}
        self.fail = False

    def _hit(self, name: str):
        self.calls[name] = self.calls.get(name, 0) + 1

    @staticmethod
    def _p(text: str, salt: str) -> float:
        return int(hashlib.sha256((salt + text).encode()).hexdigest()[:6], 16) / 0xFFFFFF

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if self.fail:
            return httpx.Response(500, json={"error": "boom"})
        host, path = req.url.host, req.url.path
        if host == "text.external-api.pangram.com":
            assert req.headers["x-api-key"] == "k-pangram"
            if req.method == "POST" and path == "/task":
                self._hit("pangram")
                body = json.loads(req.content)
                assert body["model"] == "pangram-4"
                self.pending = body["text"]
                return httpx.Response(200, json={"task_id": "t1"})
            if req.method == "GET" and path == "/task/t1":
                f = self._p(self.pending, "pg")
                return httpx.Response(200, json={"stage": "STAGE_SUCCESS", "fraction_human": f, "fraction_ai": 1 - f,
                                                 "fraction_ai_assisted": 0.0, "prediction_short": "Mixed"})
        if host == "api.gptzero.me" and path == "/v2/predict/text":
            assert req.headers["x-api-key"] == "k-gptzero"
            self._hit("gptzero")
            h = self._p(json.loads(req.content)["document"], "gz")
            return httpx.Response(200, json={"documents": [{"class_probabilities": {"human": h, "ai": 1 - h, "mixed": 0.0},
                                                            "predicted_class": "human"}]})
        if host == "api.originality.ai" and path == "/api/v3/scan":
            assert req.headers["x-oai-api-key"] == "k-originality"
            self._hit("originality")
            body = json.loads(req.content)
            assert body["check_ai"] is True and body["check_plagiarism"] is False
            return httpx.Response(200, json={"results": {"ai": {"model": "model-5.0", "prediction_label": "human",
                                                                "ai_assisted_percent": 30}, "credits": {"used": 1}}})
        return httpx.Response(404)


class FakeCpuDetector:
    name, paid, version = "raid", False, "raid:fake"

    def __init__(self):
        self.calls = 0

    def available(self):
        return True

    async def detect(self, text):
        self.calls += 1
        return int(hashlib.sha256(text.encode()).hexdigest()[:6], 16) / 0xFFFFFF


class FakeEmbedder:
    version = "embed:fake"

    def __init__(self):
        self.calls = 0

    def available(self):
        return True

    async def embed(self, texts):
        self.calls += 1
        out = []
        for t in texts:
            v = [b / 255 + 0.01 for b in hashlib.sha256(t.encode()).digest()[:8]]
            n = math.sqrt(sum(x * x for x in v))
            out.append([x / n for x in v])
        return out


class FakeJudge:
    version = "judge:fake"

    def __init__(self):
        self.calls = 0

    def available(self):
        return True

    async def judge(self, src, out):
        self.calls += 1
        return Verdict(8.0, 7.0, 0, False)


class FakeLlama:
    """Stand-in for a GGUF model: char-level tokens over a 5-token vocab, logits from a fixed rule."""

    def __init__(self, bias: float):
        self.bias = bias

    def tokenize(self, text):
        return [ord(c) % 5 for c in text]

    def logits(self, ids):
        return [[self.bias * ((t + v) % 3) for v in range(5)] for t in ids]


@pytest.fixture
def env(monkeypatch, tmp_path):
    for k in PAID_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PANGRAM_API_KEY", "k-pangram")
    monkeypatch.setenv("GPTZERO_API_KEY", "k-gptzero")
    monkeypatch.setenv("ORIGINALITY_API_KEY", "k-originality")
    api = Api()
    transport = httpx.MockTransport(api)
    cfg = ProxyConfig(hotkey=PROXY.ss58_address, cache_path=str(tmp_path / "proxy.sqlite"), cap_usd=10.0, weekly_cap_usd=30.0,
                      binoculars_observer=str(tmp_path / "obs.gguf"), binoculars_performer=str(tmp_path / "perf.gguf"))
    (tmp_path / "obs.gguf").write_bytes(b"x")
    (tmp_path / "perf.gguf").write_bytes(b"x")
    runner = CpuRunner(1)
    pangram = PangramDetector(transport)
    pangram.poll_s = 0.0
    dets = {d.name: d for d in (pangram, GptZeroDetector(transport), OriginalityDetector(transport), CopyleaksDetector(transport),
                                WinstonDetector(transport), ZeroGptDetector(transport))}
    dets["raid"] = FakeCpuDetector()
    dets["binoculars"] = BinocularsDetector(cfg, runner, loader=lambda path: FakeLlama(1.0 if "obs" in path else 1.5))
    providers = Providers(dets, FakeEmbedder(), FakeJudge(), runner)
    chain = MockChain(neurons=[Neuron(0, VAL1.ss58_address, validator_permit=True, stake=1000.0),
                               Neuron(1, VAL2.ss58_address, validator_permit=True, stake=500.0),
                               Neuron(2, OUTSIDER.ss58_address, validator_permit=False, stake=10.0)])
    clock = {"t": 1_765_584_000.0}   # 2025-12-13 00:00 UTC; only the ledger reads it
    monkeypatch.setattr(app_mod, "_now", lambda: clock["t"])
    app = app_mod.create_app(cfg, providers, chain)
    return {"client": TestClient(app), "api": api, "cfg": cfg, "providers": providers, "clock": clock, "app": app}


def post(client, path, obj, kp=VAL1, receiver=None):
    body = json.dumps(obj).encode()
    h = sign_headers(kp, body, receiver or PROXY.ss58_address)
    return client.post(path, content=body, headers={**h, "Content-Type": "application/json"})


def health(e):
    return e["client"].get("/health").json()


# ---------------- auth ----------------
def test_auth_valid_stale_wrong_receiver_replay_and_non_validator(env):
    c = env["client"]
    assert post(c, "/detect", {"text": TEXT, "detectors": ["raid"]}).status_code == 200

    body = json.dumps({"text": TEXT, "detectors": ["raid"]}).encode()
    ts, nonce = f"{time.time() - 60:.3f}", "ab" * 12
    sig = "0x" + VAL1.sign(_message(body, ts, nonce, PROXY.ss58_address)).hex()
    r = c.post("/detect", content=body, headers={H_HOTKEY: VAL1.ss58_address, H_TS: ts, H_NONCE: nonce, H_SIG: sig})
    assert r.status_code == 401 and "stale" in r.json()["error"]

    r = post(c, "/detect", {"text": TEXT, "detectors": ["raid"]}, receiver=OUTSIDER.ss58_address)
    assert r.status_code == 401 and "signature" in r.json()["error"]

    h = sign_headers(VAL1, body, PROXY.ss58_address)
    assert c.post("/detect", content=body, headers=h).status_code == 200
    r = c.post("/detect", content=body, headers=h)
    assert r.status_code == 401 and "replayed" in r.json()["error"]

    r = post(c, "/detect", {"text": TEXT, "detectors": ["raid"]}, kp=OUTSIDER)
    assert r.status_code == 403
    assert c.post("/detect", json={"text": TEXT}).status_code == 401           # no headers
    tampered = json.dumps({"text": TEXT + "!", "detectors": ["raid"]}).encode()
    assert c.post("/detect", content=tampered, headers=sign_headers(VAL1, body, PROXY.ss58_address)).status_code == 401


def test_static_allowlist_and_min_stake(env, tmp_path):
    cfg = ProxyConfig(hotkey=PROXY.ss58_address, cache_path=str(tmp_path / "b.sqlite"), min_stake=600.0,
                      allow_hotkeys=frozenset({OUTSIDER.ss58_address}))
    c = TestClient(app_mod.create_app(cfg, env["providers"], MockChain(neurons=[
        Neuron(0, VAL1.ss58_address, validator_permit=True, stake=1000.0), Neuron(1, VAL2.ss58_address, validator_permit=True, stake=500.0)])))
    assert post(c, "/detect", {"text": TEXT, "detectors": ["raid"]}, kp=VAL1).status_code == 200
    assert post(c, "/detect", {"text": TEXT, "detectors": ["raid"]}, kp=VAL2).status_code == 403   # stake below PROXY_MIN_STAKE
    assert post(c, "/detect", {"text": TEXT, "detectors": ["raid"]}, kp=OUTSIDER).status_code == 200


# ---------------- cache ----------------
def test_cache_identical_for_two_validators_and_paid_once(env):
    c, api = env["client"], env["api"]
    names = ["raid", "pangram", "gptzero", "originality"]
    a = post(c, "/detect", {"text": TEXT, "detectors": names}, kp=VAL1).json()
    b = post(c, "/detect", {"text": TEXT, "detectors": names}, kp=VAL2).json()
    assert a["scores"] == b["scores"] and set(a["scores"]) == set(names) and a["skipped"] == {}
    assert all(not v for v in a["cached"].values()) and all(b["cached"].values())
    assert api.calls == {"pangram": 1, "gptzero": 1, "originality": 1}
    assert env["providers"].detectors["raid"].calls == 1
    assert a["charged_usd"] == pytest.approx(0.05 + 0.015 + 0.01) and b["charged_usd"] == 0.0
    assert health(env)["spent_usd_today"] == pytest.approx(0.075)
    assert a["scores"]["originality"] == pytest.approx(0.7)


def test_concurrent_same_text_pays_once(env):
    api = env["api"]
    app = env["app"]

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://proxy") as cl:
            async def one(kp):
                body = json.dumps({"text": TEXT, "detectors": ["gptzero"]}).encode()
                return (await cl.post("/detect", content=body, headers=sign_headers(kp, body, PROXY.ss58_address))).json()
            return await asyncio.gather(one(VAL1), one(VAL2), one(VAL1))

    rs = asyncio.run(go())
    assert len({r["scores"]["gptzero"] for r in rs}) == 1
    assert api.calls == {"gptzero": 1}


def test_embed_and_judge_cached(env):
    c, p = env["client"], env["providers"]
    a = post(c, "/embed", {"texts": ["one", "two"], "model": "bge-m3"}).json()
    b = post(c, "/embed", {"texts": ["two", "one"], "model": "bge-m3"}, kp=VAL2).json()
    assert a["vectors"] == [b["vectors"][1], b["vectors"][0]] and b["cached"] == [True, True]
    assert p.embedder.calls == 1
    assert abs(sum(x * x for x in a["vectors"][0]) - 1) < 1e-9
    assert post(c, "/embed", {"texts": ["x"], "model": "e5"}).status_code == 400

    j1 = post(c, "/judge", {"src": "a b c", "out": "a c b"}).json()
    j2 = post(c, "/judge", {"src": "a b c", "out": "a c b"}, kp=VAL2).json()
    assert j1["readability"] == j2["readability"] == 8.0 and j1["cached"] is False and j2["cached"] is True
    assert j1["charged_usd"] == pytest.approx(0.0005) and j2["charged_usd"] == 0.0
    assert p.judge.calls == 1


# ---------------- caps ----------------
def test_daily_cap_skips_paid_but_serves_cache_and_free(env):
    c, cfg, api = env["client"], env["cfg"], env["api"]
    cfg.cap_usd = 0.0505
    assert post(c, "/judge", {"src": "s one", "out": "s two"}).status_code == 200           # 0.0005
    first = post(c, "/detect", {"text": TEXT, "detectors": ["pangram"]}).json()           # 0.05 -> exactly at the cap
    assert "pangram" in first["scores"]

    other = "A different text entirely, written for the cap test. " * 3
    r = post(c, "/detect", {"text": other, "detectors": ["pangram", "gptzero", "raid"]}).json()
    assert r["skipped"] == {"pangram": "cap", "gptzero": "cap"} and "raid" in r["scores"] and r["charged_usd"] == 0.0
    again = post(c, "/detect", {"text": TEXT, "detectors": ["pangram"]}).json()
    assert again["scores"] == first["scores"] and again["cached"] == {"pangram": True}
    j = post(c, "/judge", {"src": "new", "out": "pair"})
    assert j.status_code == 429 and j.json() == {"error": "cap"}
    assert post(c, "/judge", {"src": "s one", "out": "s two"}).json()["cached"] is True    # cache hit past the cap
    assert post(c, "/embed", {"texts": ["free"], "model": "bge-m3"}).status_code == 200
    assert api.calls == {"pangram": 1}
    assert health(env)["spent_usd_today"] == pytest.approx(0.0505)

    # the weekly purpose has its own budget
    w = post(c, "/detect", {"text": other, "detectors": ["pangram"], "purpose": "weekly"}).json()
    assert "pangram" in w["scores"] and health(env)["spent_usd_week"] == pytest.approx(0.05)

    # next UTC day: the daily cap resets
    env["clock"]["t"] += 86_400
    assert health(env)["spent_usd_today"] == 0.0
    r = post(c, "/detect", {"text": other, "detectors": ["gptzero"]}).json()
    assert "gptzero" in r["scores"] and r["charged_usd"] == pytest.approx(0.015)


def test_weekly_cap_and_iso_week_reset(env):
    c, cfg = env["client"], env["cfg"]
    cfg.weekly_cap_usd = 0.06
    t1 = "Weekly bench text number one, with enough words to be a text. " * 2
    t2 = "Weekly bench text number two, with enough words to be a text. " * 2
    assert "pangram" in post(c, "/detect", {"text": t1, "detectors": ["pangram"], "purpose": "weekly"}).json()["scores"]
    assert post(c, "/detect", {"text": t2, "detectors": ["pangram"], "purpose": "weekly"}).json()["skipped"] == {"pangram": "cap"}
    assert "pangram" in post(c, "/detect", {"text": t2, "detectors": ["pangram"]}).json()["scores"]   # daily budget untouched
    env["clock"]["t"] += 7 * 86_400
    assert post(c, "/detect", {"text": "Yet another weekly text for a new ISO week. " * 2, "detectors": ["pangram"],
                               "purpose": "weekly"}).json()["skipped"] == {}


def test_price_per_100_words_rounds_up(env):
    c = env["client"]
    long = " ".join(f"w{i}" for i in range(250))   # 250 words -> 3 units
    r = post(c, "/detect", {"text": long, "detectors": ["pangram", "originality"]}).json()
    assert r["charged_usd"] == pytest.approx(3 * 0.05 + 3 * 0.01)


def test_failed_paid_call_is_refunded(env):
    env["api"].fail = True
    r = post(env["client"], "/detect", {"text": TEXT, "detectors": ["gptzero", "pangram"]}).json()
    assert r["skipped"] == {"gptzero": "error", "pangram": "error"} and r["charged_usd"] == 0.0
    assert health(env)["spent_usd_today"] == 0.0


# ---------------- purposes and availability ----------------
def test_purpose_rules_and_disabled(env):
    c = env["client"]
    r = post(c, "/detect", {"text": TEXT, "detectors": ["copyleaks", "winston", "zerogpt", "binoculars", "raid", "nope"]}).json()
    assert r["skipped"] == {"copyleaks": "purpose", "winston": "purpose", "zerogpt": "purpose", "binoculars": "purpose", "nope": "unknown"}
    w = post(c, "/detect", {"text": TEXT, "detectors": ["copyleaks", "winston", "zerogpt"], "purpose": "weekly"}).json()
    assert w["skipped"] == {"copyleaks": "disabled", "winston": "disabled", "zerogpt": "disabled"}
    d = post(c, "/detect", {"text": TEXT}).json()   # no list: the purpose's detectors
    assert set(d["scores"]) == {"raid", "pangram", "gptzero", "originality"}
    assert post(c, "/detect", {"text": TEXT, "purpose": "monthly"}).status_code == 400
    assert post(c, "/detect", {"text": "   "}).status_code == 400


def test_health(env):
    with env["client"] as c:
        h = c.get("/health").json()
    assert h["ok"] is True and h["cap_usd"] == 10.0 and h["weekly_cap_usd"] == 30.0 and h["spent_usd_today"] == 0.0
    assert set(h["detectors"]) == {"raid", "pangram", "gptzero", "originality", "binoculars"}
    assert h["embed"] is True and h["judge"] is True


# ---------------- Binoculars ----------------
def test_binoculars_math_on_fake_logits():
    # uniform performer: log-ppl = x-ppl = log V -> score 1
    assert binoculars_score([[1.0, 2.0, 3.0]] * 4, [[0.0, 0.0, 0.0]] * 4, [0, 1, 2, 1]) == pytest.approx(1.0)
    # 2 tokens, vocab 2, by hand
    obs = [[0.0, 0.0], [math.log(3), 0.0]]
    perf = [[0.0, math.log(3)], [0.0, 0.0]]
    ppl = -math.log(3 / 4)                                              # performer: P(token 1 | pos 0) = 3/4
    x0 = 0.5 * -math.log(1 / 4) + 0.5 * -math.log(3 / 4)               # observer probs x performer log-probs
    x1 = 0.75 * math.log(2) + 0.25 * math.log(2)
    assert binoculars_score(obs, perf, [0, 1]) == pytest.approx(ppl / ((x0 + x1) / 2))
    assert binoculars_score(obs, perf, [0, 1]) == pytest.approx(0.376022, abs=1e-6)
    with pytest.raises(ValueError):
        binoculars_score(obs[:1], perf[:1], [0])
    thr = 0.9015310749276843
    assert binoculars_p_human(thr, thr, 0.05) == pytest.approx(0.5)
    assert binoculars_p_human(0.7, thr, 0.05) < 0.02 < 0.98 < binoculars_p_human(1.1, thr, 0.05)


def test_binoculars_numpy_matches_python():
    np = pytest.importorskip("numpy")
    from sn47im.proxy.providers import _binoculars_py
    rng = np.random.default_rng(0)
    obs, perf = rng.normal(size=(7, 11)), rng.normal(size=(7, 11))
    ids = list(rng.integers(0, 11, size=7))
    assert binoculars_score(obs, perf, ids) == pytest.approx(_binoculars_py(obs.tolist(), perf.tolist(), ids))


def test_binoculars_lazy_load_unload_and_daily_limit(env):
    c, bino, cfg = env["client"], env["providers"].detectors["binoculars"], env["cfg"]
    assert not bino.loaded
    r = post(c, "/detect", {"text": TEXT, "detectors": ["binoculars"], "purpose": "weekly"}).json()
    assert 0.0 <= r["scores"]["binoculars"] <= 1.0 and bino.loaded and r["charged_usd"] == 0.0
    assert not asyncio.run(bino.maybe_unload(now=bino.last_used + 1))
    assert asyncio.run(bino.maybe_unload(now=bino.last_used + cfg.binoculars_idle_s + 1)) and not bino.loaded
    cfg.binoculars_max_day = 2
    assert "binoculars" in post(c, "/detect", {"text": "second text", "detectors": ["binoculars"], "purpose": "weekly"}).json()["scores"]
    r = post(c, "/detect", {"text": "third text", "detectors": ["binoculars"], "purpose": "weekly"}).json()
    assert r["skipped"] == {"binoculars": "limit"}
    assert "binoculars" in post(c, "/detect", {"text": TEXT, "detectors": ["binoculars"], "purpose": "weekly"}).json()["scores"]  # cached
    assert health(env)["binoculars_today"] == 2


# ---------------- provider request shapes ----------------
def test_weekly_providers_parse_and_hide_keys(monkeypatch):
    monkeypatch.setenv("COPYLEAKS_API_KEY", "k-copyleaks")
    monkeypatch.setenv("COPYLEAKS_EMAIL", "ops@example.com")
    monkeypatch.setenv("WINSTON_API_KEY", "k-winston")
    monkeypatch.setenv("ZEROGPT_API_KEY", "k-zerogpt")
    seen = []

    def handler(req: httpx.Request):
        seen.append(req.url.host)
        if req.url.host == "id.copyleaks.com":
            assert json.loads(req.content) == {"email": "ops@example.com", "key": "k-copyleaks"}
            return httpx.Response(200, json={"access_token": "tok"})
        if req.url.host == "api.copyleaks.com":
            assert req.headers["authorization"] == "Bearer tok" and req.url.path.endswith("/check")
            return httpx.Response(200, json={"summary": {"human": 0.8, "ai": 0.2}})
        if req.url.host == "api.gowinston.ai":
            assert req.headers["authorization"] == "Bearer k-winston"
            return httpx.Response(200, json={"score": 64, "credits_used": 50})
        if req.url.host == "api.zerogpt.com":
            assert req.headers["apikey"] == "k-zerogpt" and "input_text" in json.loads(req.content)
            return httpx.Response(200, json={"success": True, "data": {"fakePercentage": 25.0}})
        return httpx.Response(404)

    t = httpx.MockTransport(handler)
    long = "word " * 80
    cl, wi, zg = CopyleaksDetector(t), WinstonDetector(t), ZeroGptDetector(t)
    assert asyncio.run(cl.detect(long)) == pytest.approx(0.8)
    assert asyncio.run(wi.detect(long)) == pytest.approx(0.64)
    assert asyncio.run(zg.detect(long)) == pytest.approx(0.75)
    for d in (cl, wi, zg):
        assert "k-" not in repr(d)
    monkeypatch.delenv("WINSTON_API_KEY")
    assert not WinstonDetector(t).available()


# ---------------- end to end with the validator's client ----------------
def test_validator_scorer_through_the_proxy(env, tmp_path):
    """sn47im.humanizer.ProxyClient (btauth/1) against this app: stage 1 + the batch, with costs metered."""
    from sn47im.config import Config
    from sn47im.costs import CostMeter
    from sn47im.humanizer import HumanizerScorer, ProxyClient
    from sn47im.protocol import HumanizeResult, Job, Payload
    from sn47im.scoring import MinerResult

    src = ("Our [[BRAND]] team cleans 40 homes a week in Austin for $149 per visit. " * 5).strip()
    out = ("Each week the [[BRAND]] crew looks after 40 Austin homes, and a visit costs $149. " * 5).strip()
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=env["app"]), base_url="http://proxy")
    client = ProxyClient(url="http://proxy", keypair=VAL1, hotkey=PROXY.ss58_address, client=http)
    cfg = Config()
    cfg.HUMANIZER_PAID_TOP_DAY = "gptzero:1,pangram:1"
    sc = HumanizerScorer(client, client, client, cfg)
    meter = CostMeter(str(tmp_path / "costs.json"), cfg)
    sc.attach(meter, str(tmp_path / "pending.json"))

    class Emb:   # the fake proxy embedder is not bge-m3: pin meaning so the rewrite reaches the detectors
        async def similarity(self, a, b):
            return 0.9
    sc.embedder = Emb()
    job = Job(task="humanizer", prompt="x", engine="humanizer", params={"text": src}, samples=1, deadline_s=90)
    res = MinerResult(1, Payload(job_id=job.job_id, engine="humanizer", task="humanizer",
                                 humanizer=HumanizeResult(text=out, finished_at=time.time())), 3.0)

    async def run():
        s, _, _ = await sc.score(job, [res])
        assert s == {} and len(sc.pending) == 1 and "raid" not in str(env["api"].calls)
        return await sc.finalize(force=True)
    done = asyncio.run(run())
    (_, js, row) = done[0]
    assert set(row.detectors) == {"raid", "gptzero", "pangram"}
    assert env["api"].calls.get("gptzero") == 1 and env["api"].calls.get("pangram") == 1
    assert meter.spent["detector_pangram"] > 0 and "judge" in meter.calls
    assert sc.versions.get("raid") == "raid:fake" and "gptzero" in sc.versions   # feeds the improvement bar


def test_detect_reports_detector_versions(env):
    r = post(env["client"], "/detect", {"text": TEXT, "detectors": ["raid"], "purpose": "daily"})
    assert r.status_code == 200 and r.json()["versions"] == {"raid": "raid:fake"}
