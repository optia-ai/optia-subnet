"""Proxy settings, all from the environment. API keys are NOT part of this object: each provider reads its own key
from the environment when it is built, keeps it private and never logs it."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

# Detector names. Daily scoring uses the first four; the weekly HumanizerBench run may use all of them.
DAILY_DETECTORS = ("raid", "pangram", "gptzero", "originality")
WEEKLY_DETECTORS = DAILY_DETECTORS + ("copyleaks", "winston", "zerogpt", "binoculars")
PAID_DETECTORS = ("pangram", "gptzero", "originality", "copyleaks", "winston", "zerogpt")
PURPOSES = ("daily", "weekly")

# USD per 100 words (word count = whitespace split, rounded up to whole 100s so the cap is never under-counted)
DEFAULT_PRICE_PER_100W = {
    "pangram": 0.05,       # pangram.com/pricing: $0.05 per 100 words (Pangram 4.1 text), checked Dec 13 2026
    "gptzero": 0.015,      # $45 per 300k words API plan; overage reportedly $150 per 1M words. VERIFY
    "originality": 0.01,   # 1 credit per 100 words (originality.ai/pricing); $0.01 per credit. VERIFY the USD per credit
    "copyleaks": 0.02,     # VERIFY
    "winston": 0.02,       # 1 credit per word (Winston docs); USD per credit not published. VERIFY
    "zerogpt": 0.02,       # VERIFY
}
DEFAULT_PRICE_JUDGE = 0.0005   # per call: Haiku 5.5 at $0.10/$0.50 per MTok, about 1.3k tokens in and 400 out

DEFAULT_OPEN_DETECTOR = "tabularisai/ai-text-detection"   # ModernBERT-base trained on RAID train+extra, MIT, ~600 MB
DEFAULT_EMBED_MODEL = "BAAI/bge-m3"
# Binoculars threshold from the reference code (ahans30/Binoculars, "accuracy" mode, Falcon-7B pair in bf16)
BINOCULARS_THRESHOLD = 0.9015310749276843


def _f(name: str, default: float) -> float:
    v = os.environ.get(name, "").strip()
    return float(v) if v else default


def _i(name: str, default: int) -> int:
    v = os.environ.get(name, "").strip()
    return int(v) if v else default


def _s(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


@dataclass
class ProxyConfig:
    hotkey: str = ""                    # PROXY_HOTKEY: the proxy's public SS58 address (receiver in btauth/1)
    max_age_s: float = 10.0             # PROXY_MAX_AGE_S
    min_stake: float = 0.0              # PROXY_MIN_STAKE (alpha)
    allow_hotkeys: frozenset[str] = frozenset()   # PROXY_ALLOW_HOTKEYS, comma list
    allowlist_ttl_s: float = 600.0      # PROXY_ALLOWLIST_TTL_S
    use_chain: bool = True              # PROXY_USE_CHAIN=0 to trust PROXY_ALLOW_HOTKEYS only
    netuid: int = 47
    network: str = "finney"             # SN47_NETWORK
    btcli: str = "btcli"                # BTCLI
    cache_path: str = "proxy-cache.sqlite"   # PROXY_CACHE_PATH
    cap_usd: float = 10.0               # PROXY_CAP_USD, daily purpose, per UTC day
    weekly_cap_usd: float = 30.0        # PROXY_WEEKLY_CAP_USD, weekly purpose, per ISO week (UTC)
    price_per_100w: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_PRICE_PER_100W))
    price_judge: float = DEFAULT_PRICE_JUDGE
    max_chars: int = 20_000             # PROXY_MAX_CHARS, per text
    max_embed_texts: int = 32           # PROXY_MAX_EMBED_TEXTS
    torch_threads: int = 4              # PROXY_TORCH_THREADS (also llama.cpp threads)
    open_detector_model: str = DEFAULT_OPEN_DETECTOR   # SN47_OPEN_DETECTOR_MODEL
    embed_model: str = DEFAULT_EMBED_MODEL             # PROXY_EMBED_MODEL
    embed_max_tokens: int = 2048        # PROXY_EMBED_MAX_TOKENS
    binoculars_observer: str = ""       # BINOCULARS_OBSERVER_GGUF (path), e.g. Falcon-7B Q4_0
    binoculars_performer: str = ""      # BINOCULARS_PERFORMER_GGUF (path), e.g. Falcon-7B-Instruct Q4_0
    binoculars_max_day: int = 300       # BINOCULARS_MAX_DAY, uncached Binoculars calls per UTC day
    binoculars_idle_s: float = 600.0    # BINOCULARS_IDLE_S, unload both models after this long unused
    binoculars_max_tokens: int = 512    # BINOCULARS_MAX_TOKENS (the reference code observes 512)
    binoculars_threshold: float = BINOCULARS_THRESHOLD   # BINOCULARS_THRESHOLD
    binoculars_scale: float = 0.05      # BINOCULARS_SCALE: p_human = sigmoid((score - threshold) / scale)

    @classmethod
    def from_env(cls) -> ProxyConfig:
        prices = {n: _f(f"PROXY_PRICE_{n.upper()}_PER_100W", p) for n, p in DEFAULT_PRICE_PER_100W.items()}
        allow = frozenset(h.strip() for h in os.environ.get("PROXY_ALLOW_HOTKEYS", "").split(",") if h.strip())
        return cls(
            hotkey=_s("PROXY_HOTKEY"), max_age_s=_f("PROXY_MAX_AGE_S", 10.0), min_stake=_f("PROXY_MIN_STAKE", 0.0),
            allow_hotkeys=allow, allowlist_ttl_s=_f("PROXY_ALLOWLIST_TTL_S", 600.0),
            use_chain=_s("PROXY_USE_CHAIN", "1") not in ("0", "false", "no"),
            netuid=_i("SN47_NETUID", 47), network=_s("SN47_NETWORK", "finney"), btcli=_s("BTCLI", "btcli"),
            cache_path=_s("PROXY_CACHE_PATH", "proxy-cache.sqlite"),
            cap_usd=_f("PROXY_CAP_USD", 10.0), weekly_cap_usd=_f("PROXY_WEEKLY_CAP_USD", 30.0),
            price_per_100w=prices, price_judge=_f("PROXY_PRICE_JUDGE", DEFAULT_PRICE_JUDGE),
            max_chars=_i("PROXY_MAX_CHARS", 20_000), max_embed_texts=_i("PROXY_MAX_EMBED_TEXTS", 32),
            torch_threads=_i("PROXY_TORCH_THREADS", 4),
            open_detector_model=_s("SN47_OPEN_DETECTOR_MODEL", DEFAULT_OPEN_DETECTOR),
            embed_model=_s("PROXY_EMBED_MODEL", DEFAULT_EMBED_MODEL), embed_max_tokens=_i("PROXY_EMBED_MAX_TOKENS", 2048),
            binoculars_observer=_s("BINOCULARS_OBSERVER_GGUF"), binoculars_performer=_s("BINOCULARS_PERFORMER_GGUF"),
            binoculars_max_day=_i("BINOCULARS_MAX_DAY", 300), binoculars_idle_s=_f("BINOCULARS_IDLE_S", 600.0),
            binoculars_max_tokens=_i("BINOCULARS_MAX_TOKENS", 512),
            binoculars_threshold=_f("BINOCULARS_THRESHOLD", BINOCULARS_THRESHOLD),
            binoculars_scale=_f("BINOCULARS_SCALE", 0.05),
        )

    def allowed_detectors(self, purpose: str) -> tuple[str, ...]:
        return WEEKLY_DETECTORS if purpose == "weekly" else DAILY_DETECTORS
