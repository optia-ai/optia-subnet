"""SN47 miner HTTP server.

POST /job     signed by a validator -> runs the job, returns only a commit hash
POST /reveal  signed by the same validator -> returns the payload + salt
GET  /info    public: tasks, engines, search engines, locations, protocol version

Only hotkeys with a validator permit and enough stake may send jobs (refreshed from chain).
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import __version__
from ..config import CFG, Config
from ..protocol import CommitResponse, JobRequest, MinerInfo, Payload, RevealRequest, RevealResponse, commit_hash, new_salt
from ..runner import Worker
from ..signing import NonceCache, verify_headers

log = logging.getLogger("sn47.miner")


@dataclass
class _Stored:
    payload: Payload
    salt: str
    at: float


class ValidatorAllowlist:
    """Which hotkeys may send jobs. Refreshes from the chain snapshot every `ttl` seconds."""

    def __init__(self, chain=None, static: set[str] | None = None, min_stake: float = 0.0, ttl: float = 300.0):
        self.chain, self.static, self.min_stake, self.ttl = chain, set(static or ()), min_stake, ttl
        self._allowed: set[str] = set(self.static)
        self._at = 0.0
        self._lock = threading.Lock()

    def allowed(self, hotkey: str) -> bool:
        """Blocking (the chain read shells out to btcli): call it from a worker thread, as create_app does."""
        if self.chain is not None and time.time() - self._at > self.ttl:
            with self._lock:   # one refresh at a time; the others wait for it, then reuse it
                if time.time() - self._at > self.ttl:
                    try:
                        snap = self.chain.snapshot()
                        self._allowed = self.static | {n.hotkey for n in snap.neurons if n.validator_permit and n.stake >= self.min_stake}
                    except Exception as e:  # keep the last good list, try again in a minute
                        log.warning("allowlist refresh failed: %s", e)
                        self._at = time.time() - self.ttl + 60
                    else:
                        self._at = time.time()
        return hotkey in self._allowed


def create_app(keypair, worker: Worker, allowlist: ValidatorAllowlist, cfg: Config = CFG,
               max_concurrent: int = 8) -> FastAPI:
    app = FastAPI(title="SN47 miner", version=__version__)
    nonces = NonceCache(cfg.SIGNATURE_MAX_AGE_S * 2)
    store: dict[tuple[str, str], _Stored] = {}
    sem = asyncio.Semaphore(max_concurrent)
    me = keypair.ss58_address

    async def _auth(request: Request) -> tuple[str, bytes]:
        body = await request.body()
        try:
            sender = verify_headers(request.headers, body, me, nonces, cfg.SIGNATURE_MAX_AGE_S)
        except ValueError as e:
            raise HTTPException(401, str(e))
        if not await asyncio.to_thread(allowlist.allowed, sender):   # the chain read must not block running jobs
            raise HTTPException(403, "not a permitted validator")
        return sender, body

    def _gc():
        now = time.time()
        for k in [k for k, v in store.items() if now - v.at > 3600]:
            del store[k]

    @app.get("/info")
    async def info() -> MinerInfo:
        return MinerInfo(version=__version__, tasks=list(getattr(worker, "tasks", ["answer"])), engines=list(worker.engines),
                         serp_engines=list(getattr(worker, "serp_engines", [])), locations=list(worker.locations))

    @app.post("/job")
    async def job(request: Request) -> CommitResponse:
        sender, body = await _auth(request)
        req = JobRequest.model_validate_json(body)
        if req.task not in getattr(worker, "tasks", ["answer"]):
            return CommitResponse(job_id=req.job_id, commit="", error=f"task {req.task} not served")
        if req.task == "answer" and req.engine not in worker.engines:
            return CommitResponse(job_id=req.job_id, commit="", error=f"engine {req.engine} not served")
        async with sem:
            try:
                payload = await asyncio.wait_for(worker.run(req), timeout=req.deadline_s)
            except Exception as e:
                log.warning("job %s failed: %r", req.job_id, e)
                return CommitResponse(job_id=req.job_id, commit="", error=type(e).__name__)
        salt = new_salt()
        _gc()
        store[(sender, req.job_id)] = _Stored(payload, salt, time.time())
        return CommitResponse(job_id=req.job_id, commit=commit_hash(payload, salt))

    @app.post("/reveal")
    async def reveal(request: Request):
        sender, body = await _auth(request)
        req = RevealRequest.model_validate_json(body)
        s = store.pop((sender, req.job_id), None)
        if s is None:
            return JSONResponse({"error": "unknown job"}, status_code=404)
        return RevealResponse(payload=s.payload, salt=s.salt)

    return app
