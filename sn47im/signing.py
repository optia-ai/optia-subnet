"""Signed HTTP requests between hotkeys (sr25519).

Headers: X-Sn47-Hotkey, X-Sn47-Timestamp, X-Sn47-Nonce, X-Sn47-Signature
Message signed: sha256(body).hex() + "." + timestamp + "." + nonce + "." + receiver_hotkey
The receiver hotkey binds a request to one miner, so it can't be replayed to another.
"""
from __future__ import annotations

import hashlib
import secrets
import threading
import time

from bittensor_wallet import Keypair

H_HOTKEY, H_TS, H_NONCE, H_SIG = "X-Sn47-Hotkey", "X-Sn47-Timestamp", "X-Sn47-Nonce", "X-Sn47-Signature"


def _message(body: bytes, ts: str, nonce: str, receiver: str) -> bytes:
    return f"{hashlib.sha256(body).hexdigest()}.{ts}.{nonce}.{receiver}".encode()


def sign_headers(keypair: Keypair, body: bytes, receiver_hotkey: str) -> dict[str, str]:
    ts = f"{time.time():.3f}"
    nonce = secrets.token_hex(12)
    sig = keypair.sign(_message(body, ts, nonce, receiver_hotkey))
    return {H_HOTKEY: keypair.ss58_address, H_TS: ts, H_NONCE: nonce, H_SIG: "0x" + sig.hex()}


class NonceCache:
    """Remembers nonces for max_age seconds so a captured request can't be replayed."""

    def __init__(self, max_age: float):
        self.max_age = max_age
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def add(self, nonce: str) -> bool:
        now = time.time()
        with self._lock:
            if len(self._seen) > 50_000:
                self._seen = {n: t for n, t in self._seen.items() if now - t < self.max_age}
            if nonce in self._seen:
                return False
            self._seen[nonce] = now
            return True


def verify_headers(headers, body: bytes, my_hotkey: str, nonces: NonceCache, max_age: float) -> str:
    """Return the sender hotkey if valid, else raise ValueError."""
    try:
        hk, ts, nonce, sig = (headers[H_HOTKEY], headers[H_TS], headers[H_NONCE], headers[H_SIG])
    except KeyError as e:
        raise ValueError(f"missing header {e}") from None
    if abs(time.time() - float(ts)) > max_age:
        raise ValueError("stale timestamp")
    sig_bytes = bytes.fromhex(sig[2:] if sig.startswith("0x") else sig)
    if not Keypair(ss58_address=hk).verify(_message(body, ts, nonce, my_hotkey), sig_bytes):
        raise ValueError("bad signature")
    if not nonces.add(nonce):
        raise ValueError("replayed nonce")
    return hk
