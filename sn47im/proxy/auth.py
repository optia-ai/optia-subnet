"""btauth/1 for the proxy: the same signed headers as miner <-> validator traffic (sn47im/signing.py).

The receiver is the proxy's public hotkey address (PROXY_HOTKEY); the proxy holds no key at all.
Callers must hold a validator permit on netuid 47 with stake >= PROXY_MIN_STAKE (metagraph via btcli, refreshed every
PROXY_ALLOWLIST_TTL_S), or be listed in PROXY_ALLOW_HOTKEYS. 401 = bad or stale signature, 403 = not a validator.
"""
from __future__ import annotations

import asyncio

from ..miner.server import ValidatorAllowlist
from ..signing import NonceCache, verify_headers
from .config import ProxyConfig


class AuthError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status, self.msg = status, msg


class ProxyAuth:
    def __init__(self, cfg: ProxyConfig, chain=None):
        self.cfg = cfg
        self.nonces = NonceCache(cfg.max_age_s * 2)   # a timestamp may be up to max_age in the future or the past
        self.allowlist = ValidatorAllowlist(chain, static=set(cfg.allow_hotkeys), min_stake=cfg.min_stake, ttl=cfg.allowlist_ttl_s)

    async def check(self, headers, body: bytes) -> str:
        """Return the caller's hotkey, or raise AuthError."""
        if not self.cfg.hotkey:
            raise AuthError(401, "proxy has no PROXY_HOTKEY")
        try:
            sender = verify_headers(headers, body, self.cfg.hotkey, self.nonces, self.cfg.max_age_s)
        except Exception as e:   # ValueError from verify_headers, or a malformed header/address
            raise AuthError(401, str(e) if isinstance(e, ValueError) else "bad signature") from None
        if not await asyncio.to_thread(self.allowlist.allowed, sender):   # btcli shells out: keep it off the event loop
            raise AuthError(403, "not a permitted validator")
        return sender
