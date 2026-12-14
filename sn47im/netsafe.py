"""Validator-side network safety: never call private addresses, never read unbounded replies.

Miners choose their own axon IP and their own evidence URLs, so both are untrusted. Without these checks a
miner could point the validator at 127.0.0.1 (the validator's own services, a local subtensor node, cloud
metadata at 169.254.169.254) or make it download a multi-gigabyte page.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import httpx


class TooLarge(Exception):
    pass


def is_public_ip(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


async def is_public_host(host: str) -> bool:
    """True if every address the host resolves to is a public (global) address."""
    if not host or host.lower() in ("localhost", "localhost.localdomain") or host.lower().endswith(".localhost"):
        return False
    try:
        ipaddress.ip_address(host)
        return is_public_ip(host)
    except ValueError:
        pass
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    addrs = {i[4][0] for i in infos}
    return bool(addrs) and all(is_public_ip(a.split("%", 1)[0]) for a in addrs)


async def read_capped(resp: httpx.Response, max_bytes: int) -> bytes:
    """Read a streamed response body, raising TooLarge past max_bytes."""
    if int(resp.headers.get("content-length") or 0) > max_bytes:
        raise TooLarge(f"content-length over {max_bytes}")
    buf = bytearray()
    async for chunk in resp.aiter_bytes():
        buf += chunk
        if len(buf) > max_bytes:
            raise TooLarge(f"body over {max_bytes}")
    return bytes(buf)


async def safe_get(client: httpx.AsyncClient, url: str, max_bytes: int, timeout: float, allow_private: bool = False,
                   max_redirects: int = 5, headers: dict | None = None) -> tuple[int, bytes] | None:
    """GET a miner-supplied URL. Follows redirects by hand so every hop is checked. Returns (status, body),
    or None when the URL is refused (bad scheme, private address, too many redirects)."""
    for _ in range(max_redirects + 1):
        u = urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            return None
        if not allow_private and not await is_public_host(u.hostname):
            return None
        async with client.stream("GET", url, timeout=timeout, headers=headers, follow_redirects=False) as r:
            if r.is_redirect and r.headers.get("location"):
                url = urljoin(url, r.headers["location"])
                continue
            body = await read_capped(r, max_bytes) if r.status_code == 200 else b""
            return r.status_code, body
    return None
