"""Validator-side text analysis: brand mentions, citation domains, near-duplicate detection.
Miners never report brands; the validator derives everything from raw text."""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlparse

from .protocol import Brand

_WS = re.compile(r"\s+")
_WORD = re.compile(r"[a-z0-9]+")


def norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", text or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return _WS.sub(" ", t).strip()


def _pattern(term: str) -> re.Pattern:
    t = re.escape(norm(term))
    return re.compile(rf"(?<![a-z0-9]){t}(?![a-z0-9])")


def brand_terms(b: Brand) -> list[str]:
    terms = [b.name, *b.aliases]
    if b.domain:
        d = b.domain.lower().removeprefix("www.")
        terms += [d, d.split(".")[0]] if len(d.split(".")[0]) >= 4 else [d]
    out, seen = [], set()
    for t in terms:
        n = norm(t)
        if len(n) >= 2 and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def mentions(text: str, brands: list[Brand], citations: list[str] | None = None) -> dict[str, int | None]:
    """For each brand: the order of first mention (1 = named first), or None if absent.
    A brand also counts as mentioned when one of its domains is cited."""
    t = norm(text)
    cited = {domain(u) for u in (citations or [])}
    firsts: dict[str, int] = {}
    for b in brands:
        pos = [m.start() for term in brand_terms(b) for m in _pattern(term).finditer(t)]
        if pos:
            firsts[b.name] = min(pos)
        elif b.domain and b.domain.lower().removeprefix("www.") in cited:
            firsts[b.name] = len(t) + 1  # cited only: counts, ranked last
    order = sorted(firsts, key=firsts.get)
    return {b.name: (order.index(b.name) + 1 if b.name in firsts else None) for b in brands}


def mention_rates(texts_and_cites: list[tuple[str, list[str]]], brands: list[Brand]) -> dict[str, float]:
    """Share of samples that mention each brand."""
    if not texts_and_cites:
        return {b.name: 0.0 for b in brands}
    hits = {b.name: 0 for b in brands}
    for text, cites in texts_and_cites:
        for name, rank in mentions(text, brands, cites).items():
            if rank is not None:
                hits[name] += 1
    return {k: v / len(texts_and_cites) for k, v in hits.items()}


def domain(url: str) -> str:
    try:
        host = urlparse(url if "://" in url else "http://" + url).hostname or ""
    except ValueError:
        return ""
    return host.lower().removeprefix("www.")


def domains(urls: list[str]) -> set[str]:
    return {d for d in (domain(u) for u in urls) if d}


def shingles(text: str, k: int) -> set[tuple[str, ...]]:
    words = _WORD.findall(norm(text))
    if len(words) < k:
        return {tuple(words)} if words else set()
    return {tuple(words[i : i + k]) for i in range(len(words) - k + 1)}


def jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)


def similarity(t1: str, t2: str, k: int = 5) -> float:
    return jaccard(shingles(t1, k), shingles(t2, k))
