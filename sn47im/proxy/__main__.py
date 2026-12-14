"""python -m sn47im.proxy --host 0.0.0.0 --port 8093

Settings and API keys come from the environment (systemd EnvironmentFile, see .env.proxy.example). Nothing here
reads, prints or logs a key."""
from __future__ import annotations

import argparse
import logging
import os
import sys


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m sn47im.proxy", description="SN47 Optia detector proxy")
    ap.add_argument("--host", default=os.environ.get("PROXY_HOST", "").strip() or "127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PROXY_PORT", "").strip() or "8093"))
    ap.add_argument("--log-level", default=os.environ.get("PROXY_LOG_LEVEL", "").strip() or "info")
    a = ap.parse_args(argv)

    # thread limits before torch or tokenizers are imported anywhere
    threads = os.environ.get("PROXY_TORCH_THREADS", "").strip() or "4"
    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        os.environ.setdefault(var, threads)
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

    logging.basicConfig(level=a.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)   # no per-request lines

    from .app import create_app
    from .config import ProxyConfig
    cfg = ProxyConfig.from_env()
    if not cfg.hotkey:
        print("PROXY_HOTKEY is not set (the proxy's public SS58 address, the btauth/1 receiver)", file=sys.stderr)
        return 2
    try:
        from bittensor_wallet import Keypair
        Keypair(ss58_address=cfg.hotkey)
    except Exception:
        print("PROXY_HOTKEY is not a valid SS58 address", file=sys.stderr)
        return 2
    if not cfg.use_chain and not cfg.allow_hotkeys:
        print("PROXY_USE_CHAIN=0 and PROXY_ALLOW_HOTKEYS is empty: nobody could call the proxy", file=sys.stderr)
        return 2

    import uvicorn
    uvicorn.run(create_app(cfg), host=a.host, port=a.port, workers=1, log_level=a.log_level.lower(), access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
