import asyncio
import json
import time

import httpx
import pytest
from bittensor_wallet import Keypair

from sn47im.burn import PoolHistory, burn_fraction
from sn47im.chain import BtcliChain, Neuron
from sn47im.config import Config
from sn47im.extract import mentions, similarity
from sn47im.miner.server import ValidatorAllowlist, create_app
from sn47im.protocol import Brand, Job, Payload, Sample, commit_hash
from sn47im.scoring import MinerResult, score_job, validate
from sn47im.signing import NonceCache, sign_headers, verify_headers
from sn47im.state import ScoreState, to_u16

V = Keypair.create_from_uri("//V")
M = Keypair.create_from_uri("//M")
DAY = 86_400


# ---------------- signing ----------------
def test_signature_roundtrip_and_attacks():
    body = b'{"x":1}'
    h = sign_headers(V, body, M.ss58_address)
    nc = NonceCache(120)
    assert verify_headers(h, body, M.ss58_address, nc, 60) == V.ss58_address
    with pytest.raises(ValueError, match="replayed"):
        verify_headers(h, body, M.ss58_address, nc, 60)
    h2 = sign_headers(V, body, M.ss58_address)
    with pytest.raises(ValueError, match="bad signature"):
        verify_headers(h2, b'{"x":2}', M.ss58_address, NonceCache(120), 60)        # tampered body
    with pytest.raises(ValueError, match="bad signature"):
        verify_headers(h2, body, V.ss58_address, NonceCache(120), 60)              # sent to another receiver
    old = dict(h2, **{"X-Sn47-Timestamp": f"{time.time() - 600:.3f}"})
    with pytest.raises(ValueError, match="stale"):
        verify_headers(old, body, M.ss58_address, NonceCache(120), 60)


# ---------------- extraction ----------------
def test_mentions_order_aliases_and_citations():
    brands = [Brand(name="HubSpot", domain="hubspot.com"), Brand(name="Zoho CRM", aliases=["Zoho"], domain="zoho.com"),
              Brand(name="Close", domain="close.com"), Brand(name="Pipedrive", domain="pipedrive.com")]
    text = "For most teams ZOHO is cheap, while HubSpot has the best free plan. Sources: https://pipedrive.com/blog"
    m = mentions(text, brands, ["https://www.pipedrive.com/blog"])
    assert m["Zoho CRM"] == 1 and m["HubSpot"] == 2 and m["Pipedrive"] == 3
    assert m["Close"] is None  # "close" as a word only matches when present; not present here


def test_accents_normalised():
    assert mentions("La mejor opción es Nú México", [Brand(name="Nu México", aliases=["Nu"])])["Nu México"] == 1


def test_similarity():
    a = "one two three four five six seven eight nine ten eleven twelve"
    assert similarity(a, a) == 1.0
    assert similarity(a, "completely different words in this sentence here now") == 0.0


# ---------------- scoring ----------------
BR = [Brand(name=n) for n in ["Alpha", "Beta", "Gamma", "Delta"]]


def _payload(job, texts, model="openai/gpt-5.6-luna", cites=None):
    now = time.time()
    return Payload(job_id=job.job_id, engine=job.engine,
                   samples=[Sample(text=t, citations=cites or ["https://a.com/x"], model=model, started_at=now, finished_at=now + 1) for t in texts])


def _job(**kw):
    return Job(prompt="best thing", engine="chatgpt", samples=3, candidates=BR, **kw)


def test_validate_rejects_bad_payloads():
    j = _job()
    good = _payload(j, ["Alpha and Beta are good options for most people " * 3] * 1 + ["Gamma " * 30, "Delta " * 30])
    assert validate(j, good, 5)[0]
    assert not validate(j, _payload(j, ["x" * 50] * 2), 5)[0]                                     # wrong sample count
    assert "model" in validate(j, _payload(j, ["Alpha " * 10] * 3, model="cheap/tiny"), 5)[1]      # wrong model
    long = "Alpha is great and Beta is fine for most use cases and budgets " * 6
    assert "replays" in validate(j, _payload(j, [long] * 3), 5)[1]                                 # one answer replayed
    assert "late" in validate(j, good, j.deadline_s + 100)[1]
    wrong_job = _payload(j, ["Alpha " * 10] * 3)
    wrong_job.job_id = "other"
    assert not validate(j, wrong_job, 5)[0]


def _honest_texts(seed):
    import random
    r = random.Random(seed)
    words = "great choice option known reliable pricing features support teams users reviews value".split()
    return [f"Alpha is {' '.join(r.choices(words, k=12))}. Beta is {' '.join(r.choices(words, k=12))}. " + " ".join(r.choices(words, k=30)) for _ in range(3)]


def test_score_job_agreement_and_copy_penalty():
    j = _job()
    a = _payload(j, _honest_texts(1))
    b = _payload(j, _honest_texts(2))
    fake = _payload(j, ["Gamma and Delta win. " + " ".join(["filler"] * 30) + f" {i}" for i in range(3)], cites=["https://zzz.com"])
    scores, copies = score_job(j, [MinerResult(1, a, 5), MinerResult(2, b, 5), MinerResult(3, fake, 5)])
    assert scores[1].score > scores[3].score and scores[2].score > scores[3].score
    # miner 4 copies miner 1's answer exactly
    scores, copies = score_job(j, [MinerResult(1, a, 5), MinerResult(4, a.model_copy(), 5), MinerResult(2, b, 5)])
    assert (1, 4) in copies and scores[4].reason == "copy" and scores[4].score < 0.15


def test_canary_is_comparative():
    j = Job(kind="canary", prompt="date?", engine="chatgpt", samples=1, canary_expect=["2026-11-14"])
    hit = _payload(j, ["It is 2026-11-14"])
    miss = _payload(j, ["I cannot know the date"])
    s, _ = score_job(j, [MinerResult(1, hit, 1), MinerResult(2, miss, 1)])
    assert s[1].canary is True and s[2].canary is False and s[2].score == 0
    s, _ = score_job(j, [MinerResult(2, miss, 1), MinerResult(3, miss.model_copy(), 1)])
    assert s[2].canary is None  # nobody could answer: no penalty


# ---------------- state, clusters, weights ----------------
def test_weights_burn_floor_and_sybil_cap():
    cfg = Config()
    st = ScoreState()
    st.sync([Neuron(0, "owner"), Neuron(1, "h1", ip="1.1.1.1"), Neuron(2, "h2", ip="2.2.2.2"),
             Neuron(3, "s1", ip="9.9.9.1"), Neuron(4, "s2", ip="9.9.9.2"), Neuron(5, "bad", ip="5.5.5.5")])
    now = time.time()
    for uid, q in {1: 0.8, 2: 0.8, 3: 0.8, 4: 0.8, 5: 0.2}.items():
        st.miners[uid].quality = q
        st.miners[uid].jobs = [now] * 30
    w = st.weights(0.0, cfg, now)
    assert 5 not in w                                     # under the quality floor
    assert abs(w[3] - w[1]) < 1e-9 and abs(w[4] - w[1]) < 1e-9   # 2 hotkeys on one /24: under the cap of 3, separate
    assert abs(sum(w.values()) - 1) < 1e-9
    w = st.weights(0.5, cfg, now)
    assert abs(w[0] - 0.5) < 1e-9                         # only the burn: empty pools redistribute (rev 5), never burn
    assert st.weights(0.3, cfg, now + 2 * DAY)[0] == 1.0  # nobody active and no treasury -> UID 0
    uids, vals = to_u16(w)
    assert max(vals) == 65535 and uids[0] == 0


def test_state_resets_on_new_hotkey(tmp_path):
    st = ScoreState()
    st.sync([Neuron(1, "a")])
    st.miners[1].quality = 0.9
    st.sync([Neuron(1, "b")])
    assert st.miners[1].quality == 0.0
    p = tmp_path / "s.json"
    st.save(str(p))
    assert ScoreState.load(str(p)).miners[1].hotkey == "b"


# ---------------- burn policy ----------------
def test_burn_steps():
    cfg = Config()
    now = time.time()
    h = PoolHistory()
    h.add(110, now=now - 8 * DAY)
    h.add(250, now=now)
    assert burn_fraction(h, cfg, now)[0] == 0.0            # 1.1.1 default: paid, no burn, whatever the pool
    cfg.BURN_FORCE = 1.0                                   # kill switch: forced 100% burn
    assert burn_fraction(h, cfg, now)[0] == 1.0
    cfg.BURN_FORCE = -1.0                                  # hand the burn to the pool gate
    h = PoolHistory()
    assert burn_fraction(h, cfg, now)[0] == 1.0
    h.samples = []
    h.add(110, now=now - 8 * DAY)
    h.add(165, now=now)
    assert burn_fraction(h, cfg, now)[0] == 0.5            # >=120 and up over the week
    h = PoolHistory()
    h.add(150, now=now - 8 * DAY)
    h.add(250, now=now)
    assert burn_fraction(h, cfg, now)[0] == 0.0            # >=200, up, positive flow
    h = PoolHistory()
    h.add(260, now=now - 8 * DAY)
    h.add(250, now=now)
    assert burn_fraction(h, cfg, now)[0] == 1.0            # not up over the week
    cfg.BURN_MIN = 0.3
    h = PoolHistory()
    h.add(150, now=now - 8 * DAY)
    h.add(250, now=now)
    assert burn_fraction(h, cfg, now)[0] == 0.3


# ---------------- chain parsing ----------------
def test_btcli_metagraph_parse(monkeypatch):
    d = {"block": 10, "tao_in": 165_000_000_000, "tao_in_emission": 0, "owner_hotkey": "o",
         "hotkeys": ["o", "m"], "coldkeys": ["c0", "c1"], "validator_permit": [True, False], "alpha_stake": [5e12, 0],
         "axons": [{"ip": 0, "port": 0, "ip_type": 4}, {"ip": 167772161, "port": 8091, "ip_type": 4}]}

    class R:
        returncode, stdout, stderr = 0, json.dumps(d), ""

    c = BtcliChain()
    monkeypatch.setattr(c, "_run", lambda *a, **k: R())
    s = c.snapshot()
    assert s.tao_in == 165.0 and s.neurons[1].ip == "10.0.0.1" and s.neurons[1].url == "http://10.0.0.1:8091"
    assert s.neurons[0].validator_permit and s.neurons[0].stake == 5000 and not s.neurons[0].serving


# ---------------- miner server ----------------
class EchoWorker:
    engines = ["chatgpt"]
    locations = ["US"]

    async def run(self, job):
        now = time.time()
        return Payload(job_id=job.job_id, engine=job.engine,
                       samples=[Sample(text="Alpha " * 10, model="openai/gpt-5.6-luna", started_at=now, finished_at=now)])


def test_miner_commit_reveal_and_access_control():
    app = create_app(M, EchoWorker(), ValidatorAllowlist(static={V.ss58_address}))
    outsider = Keypair.create_from_uri("//Outsider")

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://m") as c:
            job = Job(prompt="q", engine="chatgpt", samples=1).public()
            body = job.model_dump_json().encode()
            r = await c.post("/job", content=body, headers=sign_headers(outsider, body, M.ss58_address))
            assert r.status_code == 403
            r = await c.post("/job", content=body, headers=sign_headers(V, body, M.ss58_address))
            commit = r.json()["commit"]
            rb = json.dumps({"job_id": job.job_id}).encode()
            r = await c.post("/reveal", content=rb, headers=sign_headers(V, rb, M.ss58_address))
            rv = r.json()
            assert commit_hash(Payload(**rv["payload"]), rv["salt"]) == commit
            r = await c.post("/reveal", content=rb, headers=sign_headers(V, rb, M.ss58_address))
            assert r.status_code == 404  # one reveal per job
            assert (await c.get("/info")).json()["engines"] == ["chatgpt"]

    asyncio.run(go())
