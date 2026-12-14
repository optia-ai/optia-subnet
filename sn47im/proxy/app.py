"""The proxy's HTTP API. Contract: proxy-contract.md (SN47 1.1.0), summarised here.

POST /detect {"text", "detectors": [names], "purpose": "daily"|"weekly"}
     -> {"scores": {name: p_human}, "cached": {name: bool}, "skipped": {name: reason}, "charged_usd": float}
     reasons: cap (USD cap reached), disabled (no key or model), limit (BINOCULARS_MAX_DAY), error (the call failed),
              purpose (detector not allowed for this purpose), unknown (not a detector name)
POST /embed  {"texts": [str], "model": "bge-m3"} -> {"vectors": [[float]], "cached": [bool]}
POST /judge  {"src", "out", "purpose"} -> {"readability", "readability_input", "factual_changes", "injection", "cached",
     "charged_usd"}; HTTP 429 {"error": "cap"} past the cap, 503 {"error": "disabled"} without a key
GET  /health (no auth) -> {"ok", "detectors", "spent_usd_today", "cap_usd", "spent_usd_week", "weekly_cap_usd", ...}

Every POST needs btauth/1 headers (auth.py). Errors are JSON {"error": reason}.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from .. import __version__
from .auth import AuthError, ProxyAuth
from .cache import Store, cache_key
from .config import PAID_DETECTORS, WEEKLY_DETECTORS, ProxyConfig
from .providers import Providers, default_providers, words_of

log = logging.getLogger("sn47.proxy")


def _now() -> float:
    """Clock for the spend ledger (tests move it across UTC days)."""
    return time.time()


class DetectRequest(BaseModel):
    text: str
    detectors: list[str] | None = None
    purpose: Literal["daily", "weekly"] = "daily"


class EmbedRequest(BaseModel):
    texts: list[str] = Field(min_length=1)
    model: str = "bge-m3"


class JudgeRequest(BaseModel):
    src: str
    out: str
    purpose: Literal["daily", "weekly"] = "daily"


def _err(status: int, reason: str) -> JSONResponse:
    return JSONResponse({"error": reason}, status_code=status)


def _cost_units(text: str) -> int:
    return max(1, math.ceil(words_of(text) / 100))


def create_app(cfg: ProxyConfig | None = None, providers: Providers | None = None, chain=None) -> FastAPI:
    cfg = cfg or ProxyConfig.from_env()
    if providers is None:
        providers = default_providers(cfg)
    if chain is None and cfg.use_chain:
        from ..chain import BtcliChain
        chain = BtcliChain(netuid=cfg.netuid, btcli=cfg.btcli, network=cfg.network)
    store = Store(cfg.cache_path)
    auth = ProxyAuth(cfg, chain)
    inflight: dict[str, asyncio.Lock] = {}

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        bino = providers.binoculars()
        task = None
        if bino is not None and hasattr(bino, "maybe_unload"):
            async def reaper():
                while True:
                    await asyncio.sleep(max(5.0, min(60.0, cfg.binoculars_idle_s / 4)))
                    try:
                        await bino.maybe_unload()
                    except Exception as e:
                        log.warning("binoculars unload failed: %r", e)
            task = asyncio.create_task(reaper())
        try:
            yield
        finally:
            if task:
                task.cancel()

    app = FastAPI(title="SN47 Optia detector proxy", version=__version__, lifespan=lifespan)
    app.state.store, app.state.providers, app.state.auth = store, providers, auth

    async def _guard(request: Request, model):
        body = await request.body()
        try:
            await auth.check(request.headers, body)
        except AuthError as e:
            return None, _err(e.status, e.msg)
        try:
            return model.model_validate_json(body), None
        except ValidationError:
            return None, _err(400, "bad request")

    @contextlib.asynccontextmanager
    async def _single(key: str):
        """Same key in flight twice: the second waits and then reads the cache (a paid call is made once)."""
        lock = inflight.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                yield
        finally:
            if not lock.locked() and inflight.get(key) is lock:
                inflight.pop(key, None)

    def _cap(purpose: str) -> float:
        return cfg.weekly_cap_usd if purpose == "weekly" else cfg.cap_usd

    async def _one(name: str, text: str, purpose: str) -> tuple[str, object, bool, float]:
        """-> (name, p_human or skip reason, cached, charged USD)"""
        det = providers.detectors.get(name)
        if det is None or not det.available():
            return name, "disabled", False, 0.0
        key = cache_key("detect", name, det.version, text)
        hit = store.get(key)
        if hit is not None:
            return name, float(hit), True, 0.0
        async with _single(key):
            hit = store.get(key)
            if hit is not None:
                return name, float(hit), True, 0.0
            cost = 0.0
            if name in PAID_DETECTORS:
                cost = round(cfg.price_per_100w.get(name, 0.0) * _cost_units(text), 6)
                if not store.try_charge(purpose, cost, _cap(purpose), _now()):
                    log.warning("cap reached (%s): skipped %s, %.4f USD", purpose, name, cost)
                    return name, "cap", False, 0.0
            if name == "binoculars" and not store.try_count("binoculars", cfg.binoculars_max_day, _now()):
                return name, "limit", False, 0.0
            try:
                p = float(await det.detect(text))
            except Exception as e:   # type and message only: providers never put keys in errors
                if cost:
                    store.refund(purpose, cost, _now())
                if name == "binoculars":
                    store.uncount("binoculars", _now())
                log.warning("%s failed: %s: %s", name, type(e).__name__, str(e)[:200])
                return name, "error", False, 0.0
            store.put(key, p)
            return name, p, False, cost

    @app.post("/detect")
    async def detect(request: Request):
        req, err = await _guard(request, DetectRequest)
        if err:
            return err
        text = req.text
        if not text.strip():
            return _err(400, "empty text")
        if len(text) > cfg.max_chars:
            return _err(413, "text too long")
        names = list(dict.fromkeys(req.detectors if req.detectors is not None else cfg.allowed_detectors(req.purpose)))
        allowed = cfg.allowed_detectors(req.purpose)
        scores: dict[str, float] = {}
        cached: dict[str, bool] = {}
        skipped: dict[str, str] = {}
        run = []
        for n in names:
            if n not in WEEKLY_DETECTORS:
                skipped[n] = "unknown"
            elif n not in allowed:
                skipped[n] = "purpose"
            else:
                run.append(n)
        charged = 0.0
        for name, res, was_cached, cost in await asyncio.gather(*(_one(n, text, req.purpose) for n in run)):
            if isinstance(res, str):
                skipped[name] = res
            else:
                scores[name], cached[name] = res, was_cached
                charged += cost
        versions = {n: str(providers.detectors[n].version) for n in scores if n in providers.detectors}
        return {"scores": scores, "cached": cached, "skipped": skipped, "charged_usd": round(charged, 6),
                "versions": versions}

    @app.post("/embed")
    async def embed(request: Request):
        req, err = await _guard(request, EmbedRequest)
        if err:
            return err
        if req.model != "bge-m3":
            return _err(400, "unknown model")
        if len(req.texts) > cfg.max_embed_texts:
            return _err(413, "too many texts")
        if any(len(t) > cfg.max_chars for t in req.texts):
            return _err(413, "text too long")
        emb = providers.embedder
        if emb is None or not emb.available():
            return _err(503, "disabled")
        keys = [cache_key("embed", "bge-m3", emb.version, t) for t in req.texts]
        vecs = [store.get(k) for k in keys]
        hits = [v is not None for v in vecs]
        miss = list(dict.fromkeys(t for t, v in zip(req.texts, vecs) if v is None))
        if miss:
            try:
                fresh = dict(zip(miss, await emb.embed(miss)))
            except Exception as e:
                log.warning("embed failed: %s: %s", type(e).__name__, str(e)[:200])
                return _err(502, "error")
            for i, t in enumerate(req.texts):
                if vecs[i] is None:
                    vecs[i] = [float(x) for x in fresh[t]]
                    store.put(keys[i], vecs[i])
            vecs = [store.get(k) for k in keys]   # first write wins: return exactly what is cached
        return {"vectors": vecs, "cached": hits}

    @app.post("/judge")
    async def judge(request: Request):
        req, err = await _guard(request, JudgeRequest)
        if err:
            return err
        if not req.src.strip() or not req.out.strip():
            return _err(400, "empty text")
        if len(req.src) > cfg.max_chars or len(req.out) > cfg.max_chars:
            return _err(413, "text too long")
        j = providers.judge
        if j is None or not j.available():
            return _err(503, "disabled")
        key = cache_key("judge", "judge", j.version, req.src, req.out)
        hit = store.get(key)
        if hit is None:
            async with _single(key):
                hit = store.get(key)
                if hit is None:
                    cost = round(cfg.price_judge, 6)
                    if not store.try_charge(req.purpose, cost, _cap(req.purpose), _now()):
                        log.warning("cap reached (%s): judge skipped", req.purpose)
                        return _err(429, "cap")
                    try:
                        v = await j.judge(req.src, req.out)
                    except Exception as e:
                        store.refund(req.purpose, cost, _now())
                        log.warning("judge failed: %s: %s", type(e).__name__, str(e)[:200])
                        return _err(502, "error")
                    d = {"readability": float(v.readability), "readability_input": float(v.readability_input),
                         "factual_changes": int(v.factual_changes), "injection": bool(v.injection)}
                    store.put(key, d)
                    return {**store.get(key), "cached": False, "charged_usd": cost}
        return {**hit, "cached": True, "charged_usd": 0.0}

    @app.get("/health")
    async def health():
        now = _now()
        dets = [n for n in WEEKLY_DETECTORS if n in providers.detectors and providers.detectors[n].available()]
        bino = providers.binoculars()
        return {"ok": True, "version": __version__, "detectors": dets,
                "embed": bool(providers.embedder and providers.embedder.available()),
                "judge": bool(providers.judge and providers.judge.available()),
                "spent_usd_today": round(store.spent("daily", now), 6), "cap_usd": cfg.cap_usd,
                "spent_usd_week": round(store.spent("weekly", now), 6), "weekly_cap_usd": cfg.weekly_cap_usd,
                "binoculars_today": store.calls("binoculars", now), "binoculars_max_day": cfg.binoculars_max_day,
                "binoculars_loaded": bool(getattr(bino, "loaded", False))}

    return app
