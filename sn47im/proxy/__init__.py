"""Optia detector proxy: AI-text detectors, bge-m3 embeddings and the Claude judge behind one signed HTTP API.

Validators call it with btauth/1 (sn47im/signing.py). Results are cached by text hash, so every validator gets the
same score for the same text and a paid detector is called once per text. Paid calls stop at a daily and a weekly
USD cap. Run it with `python -m sn47im.proxy --host 0.0.0.0 --port 8093`; see scripts/sn47-proxy.service.
Heavy dependencies (torch, transformers, llama-cpp-python, anthropic) are imported only when first used.
"""
from .config import DAILY_DETECTORS, PAID_DETECTORS, WEEKLY_DETECTORS, ProxyConfig

__all__ = ["DAILY_DETECTORS", "PAID_DETECTORS", "WEEKLY_DETECTORS", "ProxyConfig", "create_app"]


def create_app(*args, **kwargs):
    from .app import create_app as _create
    return _create(*args, **kwargs)
