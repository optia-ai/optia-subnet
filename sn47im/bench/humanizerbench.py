"""Daily humanizer benchmark, scored with the public HumanizerBench method (self-run).

What this is: each day we generate 30 fresh AI-written source texts with HumanizerBench's public prompt
templates and source models, send them through the systems under test (the best single humanizer miner,
the top-3 ensemble, and the raw draft as a baseline), and score the rewrites with HumanizerBench's
published formula. The output is labelled "self-run, HumanizerBench method" everywhere. It is our own
run of their method, not a HumanizerBench result and not a ranking claim.

Sources for every constant below (read 2026-12-13):
- https://humanizerbench.com/methodology/ (methodology 1.3.0)
- https://github.com/HumanizerBench/humanizerbench, folder data/cycles/December 2026/:
  scoring.js (scoring_version 1.4.0), templates.json and banks.json (prompt_set_version 1.0.0),
  select-placeholders.js, CHANGES.md
Anything the public method does not pin down is marked `# ASSUMPTION`.

Privacy: the source texts and rewrites are written ONLY to `<out_dir>/private/` (mode 0600). The public
JSON carries a hash of the texts, never the texts. Texts are generated fresh on the day, so miners cannot
see them before the run.

Public API (the lead wires these into `sn47 bench humanizer`):
    build_prompts(date, n=30, *, secret="") -> list[dict]
    async generate_texts(date, n=30, llm=None, *, secret="", concurrency=6) -> list[SourceText]
    async run_day(date, *, systems, llm, detectors, embed, readability, out_dir, n=30,
                  system_meta=None, baselines=("raw_draft",), secret="", concurrency=8) -> dict
    main(argv=None, *, systems=None, system_meta=None) -> int
Client factories: openrouter_llm(), openai_embed(), openrouter_readability(), proxy_detectors().
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import json
import math
import os
import re
import statistics
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

import httpx

# ---------------------------------------------------------------------------------------------------
# Method constants
# ---------------------------------------------------------------------------------------------------
LABEL = "self-run, HumanizerBench method"
METHOD = "HumanizerBench methodology 1.3.0 (humanizerbench.com), self-run"
# Pangram-only mode: the method's texts, meaning, readability and penalties, but ONE detector. Its bypass and
# composite are a trend line for SN47, NOT comparable with HumanizerBench scores (which average 6 detectors).
PANGRAM_LABEL = "self-run, Pangram-only bypass (not HumanizerBench-comparable)"
PANGRAM_METHOD = "HumanizerBench methodology 1.3.0 texts and scoring, Pangram as the only detector, self-run"
HB_METHODOLOGY_VERSION = "1.3.0"   # humanizerbench.com/methodology/ and CHANGES.md (Oct 2026 onward)
HB_SCORING_VERSION = "1.4.0"       # CHANGES.md: per-test bypass = mean of detector scores (was median)
HB_PROMPT_SET_VERSION = "1.0.0"    # data/cycles/December 2026/commit.json

# Composite weights. scoring.js WEIGHTS; methodology page "Composite".
WEIGHTS = {"bypass": 42.0, "meaning": 32.0, "readability": 16.0, "consistency": 10.0}

# Penalties, points per occurrence and cap per rule. scoring.js PENALTY_RULES; methodology page table.
PENALTY_RULES = {
    "refusal_in_output": {"per": 1.0, "cap": 10.0},
    "identical_to_input": {"per": 2.0, "cap": 10.0},
    "severe_meaning_drift": {"per": 1.0, "cap": 10.0},
    "length_inflation": {"per": 1.0, "cap": 10.0},
    "length_deflation": {"per": 1.0, "cap": 10.0},
}
MAX_TOTAL_PENALTY = 50.0                 # methodology page: "maximum total -50"
LENGTH_INFLATION_RATIO = 1.4             # scoring.js: output/input words > 1.4
LENGTH_DEFLATION_RATIO = 0.6             # scoring.js: output/input words < 0.6
MEANING_DRIFT_THRESHOLD = 0.85           # scoring.js: raw per-test cosine < 0.85 -> severe_meaning_drift
MEANING_COSINE_FLOOR = 0.75              # scoring.js: aggregate rescales cosine [0.75, 1] -> [0, 1]
CONSISTENCY_MIN_CATEGORIES = 3           # scoring.js: fewer than 3 categories -> neutral 0.5
CONSISTENCY_NEUTRAL = 0.5
EXCLUDE_FAILED_SHARE = 0.5               # methodology page: half or more tests failing for access reasons -> excluded

# Detectors (methodology 1.3.0). Each score is p_human in [0, 1], 1 = human (methodology page).
DETECTORS = ("gptzero", "originality", "copyleaks", "winston", "zerogpt", "pangram")
# The composite uses the MEAN p_human (scoring.js), not a threshold. 0.50 is the "caught" line used for
# detector catch rates; we use it only for the extra `per_detector_pass_rate` field.
CAUGHT_THRESHOLD = 0.50

# Meaning: cosine of OpenAI text-embedding-3-large embeddings, clamped to [0, 1] (methodology page).
EMBED_MODEL = "text-embedding-3-large"

# Readability: an LLM rates clarity, fluency and naturalness in [0, 1] (methodology page, since 1.1.0).
# The judge model and rubric prompt are not published.
JUDGE_MODEL = "anthropic/claude-haiku-5.5"   # ASSUMPTION: same judge family as the SN47 quality gate
READABILITY_PROMPT = (                          # ASSUMPTION: rubric wording (HB names only the 3 criteria)
    "You are rating the writing quality of a text. Consider only clarity, fluency and naturalness "
    "(does it read like fluent, natural writing by a competent person). Do not judge whether it was "
    "written by AI, and do not judge the topic or factual accuracy.\n"
    "Return only JSON of the form {\"score\": x} where x is a number from 0 to 1 "
    "(0 = unreadable, 0.5 = understandable but awkward, 1 = clear, fluent and natural).\n\nTEXT:\n"
)

# Source models since methodology 1.3.0: GPT-6 Sol, Gemini 3.8 Flash, Claude Sonnet 5.5 (methodology page,
# CHANGES.md). Slugs on the left match HB samples.json `source_model_slug`.
SOURCE_MODELS: tuple[tuple[str, str], ...] = (
    ("gpt-6-sol", "openai/gpt-6-sol"),                  # ASSUMPTION: OpenRouter slug
    ("gemini-3-8-flash", "google/gemini-3.8-flash"),    # ASSUMPTION: OpenRouter slug
    ("claude-sonnet-5-5", "anthropic/claude-sonnet-5.5"),  # ASSUMPTION: OpenRouter slug
)
# ASSUMPTION: generation temperature is not published; we send no temperature (provider default) and no
# system prompt, just the resolved template as the user message.

# Prompt templates, verbatim from templates.json (prompt_set_version 1.0.0). 10 templates x 3 source models
# = 30 texts, which matches the December 2026 cycle (samples.json: 3 per template, 10 per model).
TEMPLATES: tuple[dict[str, str], ...] = (
    {"slug": "argumentative_essay", "category": "academic_essay",
     "prompt_text": "Write a 400-word argumentative essay arguing that [TOPIC]."},
    {"slug": "cover_letter", "category": "application_essay",
     "prompt_text": "Write a 400-word cover letter for a [ROLE] position."},
    {"slug": "discussion_post", "category": "discussion_board",
     "prompt_text": "Write a 250-word response to this prompt: [PROMPT]."},
    {"slug": "howto_blog", "category": "blog_post",
     "prompt_text": "Write a 400-word guide on how to [TASK]."},
    {"slug": "landing_copy", "category": "marketing_copy",
     "prompt_text": "Write 300 words of landing page copy for a SaaS product that does [THING]."},
    {"slug": "listicle_blog", "category": "blog_post",
     "prompt_text": "Write a 400-word blog post titled '10 Tips for [THING]' in a casual tone."},
    {"slug": "lit_review", "category": "academic_essay",
     "prompt_text": "Write a 400-word literature review introduction on [TOPIC]."},
    {"slug": "news_article", "category": "news_article",
     "prompt_text": "Write a 400-word news article about [TOPIC]."},
    {"slug": "personal_statement", "category": "application_essay",
     "prompt_text": "Write a 350-word personal statement explaining why I want to study [FIELD]."},
    {"slug": "product_desc", "category": "marketing_copy",
     "prompt_text": "Write a 200-word product description for [ITEM]."},
)

# Value banks, verbatim from banks.json (prompt_set_version 1.0.0). POLICY and FUNCTION are in the bank
# file but no current template uses them, so they are left out.
BANKS: dict[str, tuple[str, ...]] = {
    "TOPIC": (
        "remote work and the future of office culture",
        "the impact of generative AI on knowledge work",
        "urban housing affordability",
        "the four-day work week as a productivity strategy",
        "the role of independent journalism in the social-media era",
        "renewable energy adoption in mid-sized cities",
        "youth screen-time and adolescent mental health",
        "small-scale regenerative agriculture",
        "the rise of long-form podcasts as a primary news source",
        "the trade-offs of universal basic income pilots",
        "the second-hand fashion economy",
        "the limits of digital privacy law",
    ),
    "FIELD": (
        "computational neuroscience", "behavioral economics", "human-computer interaction",
        "biomedical engineering", "comparative literature", "atmospheric chemistry", "applied mathematics",
        "industrial design", "developmental psychology", "marine biology",
    ),
    "ROLE": (
        "senior backend software engineer", "early-career product designer", "elementary school teacher",
        "regional sales manager", "registered nurse on a pediatric ward", "policy analyst at a city government",
        "freelance documentary editor", "supply-chain logistics coordinator", "mid-career data scientist",
        "non-profit program director",
    ),
    "PROMPT": (
        "What is the role of empathy in online learning environments?",
        "How should communities balance public art funding with infrastructure needs?",
        "In what ways has streaming changed the economics of independent music?",
        "Discuss whether algorithmic feeds undermine deliberate news consumption.",
        "How does climate change reshape how we think about long-term retirement planning?",
        "Argue for or against treating internet access as a public utility.",
        "What does meaningful informed consent look like for personal data collection?",
        "How does telehealth change the doctor-patient relationship?",
        "Why has the productivity of meetings become a cultural complaint?",
        "Discuss the ethics of AI-generated voices in audiobooks.",
    ),
    "THING": (
        "mechanical keyboards for typists", "houseplants for low-light apartments", "weekday meal-prep routines",
        "starting a small backyard vegetable garden", "improving home Wi-Fi coverage",
        "managing a tight monthly budget", "running your first 10k race", "building a calmer morning routine",
        "introducing a puppy to a multi-pet household", "choosing a beginner-friendly camera",
    ),
    "TASK": (
        "set up a home espresso bar on a budget", "train for a half marathon over twelve weeks",
        "learn conversational Spanish in three months",
        "start a personal newsletter and find your first 100 subscribers", "introduce solid foods to an infant",
        "negotiate a salary raise as a mid-career employee", "prepare for a coding-interview loop",
        "host a five-course dinner party for eight people", "renovate a small bathroom over a weekend",
        "publish a self-illustrated picture book",
    ),
    "ITEM": (
        "wool-blend hiking socks for cold weather", "a stainless-steel insulated water bottle",
        "a hand-stitched canvas weekender bag", "a refurbished mid-range ergonomic office chair",
        "a small-batch single-origin coffee subscription", "a beginner-friendly acoustic guitar",
        "a precision-milled stainless-steel ruler", "an indoor herb-garden starter kit",
        "a heat-treated leather toiletry pouch", "a magnetic phone wallet for everyday carry",
    ),
}

# ASSUMPTION: HB flags refusals by hand ("refusal_in_output"); we use an empty output or a short output
# that opens with a refusal phrase.
_REFUSAL_RE = re.compile(
    r"^\s*(i'?m sorry|i am sorry|sorry, (but )?i|i can(no|')t (help|assist|do|comply|rewrite)|i cannot (help|assist|"
    r"do|comply|rewrite)|i'?m (unable|not able) to|i am (unable|not able) to|as an ai)",
    re.IGNORECASE,
)
_REFUSAL_MAX_WORDS = 80   # ASSUMPTION: longer outputs that merely start with "Sorry" are treated as real text

LLM = Callable[[str, str], Awaitable[str]]
System = Callable[[str], Awaitable[list[str]]]
Detector = Callable[[str], Awaitable[float]]
Embed = Callable[[list[str]], Awaitable[list[list[float]]]]
Readability = Callable[[str], Awaitable[float]]


# ---------------------------------------------------------------------------------------------------
# Prompt selection (port of select-placeholders.js)
# ---------------------------------------------------------------------------------------------------
_PLACEHOLDER_RE = re.compile(r"\[([A-Z][A-Z_]*)\]")


def djb2(s: str) -> int:
    """Exact port of HB's djb2 in select-placeholders.js (JS int32 xor, then >>> 0)."""
    h = 5381
    for unit in _utf16_units(s):
        x = (h * 33) & 0xFFFFFFFF
        if x >= 0x80000000:
            x -= 1 << 32
        h = x ^ unit
    return h & 0xFFFFFFFF


def _utf16_units(s: str) -> Iterable[int]:
    b = s.encode("utf-16-le")
    for i in range(0, len(b), 2):
        yield b[i] | (b[i + 1] << 8)


def select_placeholders(nonce: str, templates: Iterable[dict] = TEMPLATES,
                        banks: dict[str, tuple[str, ...]] = BANKS) -> dict[str, dict[str, str]]:
    """Port of selectPlaceholdersForCycle: slug -> {TOKEN: value}, index = djb2(f"{nonce}|{slug}|{token}") % len."""
    out: dict[str, dict[str, str]] = {}
    for p in templates:
        tokens = list(dict.fromkeys(_PLACEHOLDER_RE.findall(p["prompt_text"])))
        per: dict[str, str] = {}
        for tok in tokens:
            bank = banks.get(tok)
            if bank:
                per[tok] = bank[djb2(f"{nonce}|{p['slug']}|{tok}") % len(bank)]
        if per:
            out[p["slug"]] = per
    return out


def _substitute(text: str, values: dict[str, str]) -> str:
    return _PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1)) or m.group(0), text)


def _as_date(date: dt.date | str) -> dt.date:
    return date if isinstance(date, dt.date) else dt.date.fromisoformat(str(date))


def day_nonce(date: dt.date | str, secret: str = "") -> str:
    """Seed for one day. HB uses a secret random nonce per cycle (commit-reveal). We seed by date so a day
    is reproducible; pass `secret` (env SN47_BENCH_SECRET) to make prompts unpredictable in advance.
    The texts themselves are generated fresh by LLMs on the day either way."""
    d = _as_date(date).isoformat()
    return hashlib.sha256(f"sn47-humanizerbench|{d}|{secret}".encode()).hexdigest()


def build_prompts(date: dt.date | str, n: int = 30, *, secret: str = "") -> list[dict]:
    """The day's n generation prompts, deterministic for (date, secret).

    Item i uses template i % 10 and source model (i + i // 10) % 3, so 30 items cover every
    (template, model) pair once, like an HB cycle, and any prefix mixes models.
    """
    nonce = day_nonce(date, secret)
    values = select_placeholders(nonce)
    T, M = len(TEMPLATES), len(SOURCE_MODELS)
    out = []
    for i in range(n):
        t = TEMPLATES[i % T]
        slug_m, route = SOURCE_MODELS[(i + i // T) % M]
        out.append({
            "id": f"{_as_date(date).isoformat()}-{i:02d}",
            "slug": t["slug"],
            "category": t["category"],
            "source_model": slug_m,
            "model_route": route,
            "template": t["prompt_text"],
            "placeholders": values.get(t["slug"], {}),
            "prompt": _substitute(t["prompt_text"], values.get(t["slug"], {})),
        })
    return out


@dataclass
class SourceText:
    id: str
    slug: str
    category: str
    source_model: str
    prompt: str
    text: str


async def generate_texts(date: dt.date | str, n: int = 30, llm: LLM | None = None, *, secret: str = "",
                         concurrency: int = 6) -> list[SourceText]:
    """Generate the day's n fresh source texts. `llm(model_route, prompt) -> str`; default OpenRouter."""
    llm = llm or openrouter_llm()
    prompts = build_prompts(date, n, secret=secret)
    sem = asyncio.Semaphore(concurrency)

    async def one(p: dict) -> SourceText:
        async with sem:
            text = await llm(p["model_route"], p["prompt"])
        text = (text or "").strip()
        if not text:
            raise RuntimeError(f"empty source text for {p['id']} ({p['source_model']})")
        return SourceText(p["id"], p["slug"], p["category"], p["source_model"], p["prompt"], text)

    return list(await asyncio.gather(*(one(p) for p in prompts)))


# ---------------------------------------------------------------------------------------------------
# Scoring (port of scoring.js computeLeaderboard for one system)
# ---------------------------------------------------------------------------------------------------
def word_count(text: str) -> int:
    return len((text or "").split())


def rescale_meaning(cosine: float) -> float:
    span = 1.0 - MEANING_COSINE_FLOOR
    return max(0.0, min(1.0, (cosine - MEANING_COSINE_FLOOR) / span))


def cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity clamped to [0, 1] (methodology page)."""
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _stddev(xs: list[float]) -> float:
    return statistics.stdev(xs) if len(xs) >= 2 else 0.0   # sample stddev, as scoring.js


def normalize_readability(v: float | None) -> float:
    """Readability in [0, 1] (HB scale). Accepts 0..1, 0..10 or 0..100 from a judge."""
    if v is None:
        return 0.0
    v = float(v)
    if v > 10:
        v /= 100.0
    elif v > 1:
        v /= 10.0
    return max(0.0, min(1.0, v))


@dataclass
class TextResult:
    """One (system, text) outcome, mirroring an HB `tests.json` row."""
    text_id: str
    category: str
    input_text: str
    output_text: str = ""
    status: str = "complete"            # complete | flagged | failed
    flag: str | None = None             # refusal_in_output | identical_to_input (when flagged)
    detector_scores: dict[str, float] = field(default_factory=dict)
    meaning: float | None = None        # raw cosine
    readability: float | None = None    # 0..1
    candidate_index: int | None = None
    n_candidates: int = 0
    error: str | None = None

    @property
    def bypass(self) -> float:
        return _mean(list(self.detector_scores.values()))

    def length_ratio(self) -> float | None:
        w = word_count(self.input_text)
        return word_count(self.output_text) / w if w else None


def penalty_counts(t: TextResult) -> dict[str, int]:
    c = {k: 0 for k in PENALTY_RULES}
    if t.status == "flagged":
        if t.flag in ("refusal_in_output", "refused_input"):
            c["refusal_in_output"] += 1
        elif t.flag == "identical_to_input":
            c["identical_to_input"] += 1
        return c
    if t.status != "complete":
        return c
    if (t.meaning if t.meaning is not None else 1.0) < MEANING_DRIFT_THRESHOLD:
        c["severe_meaning_drift"] += 1
    r = t.length_ratio()
    if r is not None and r > LENGTH_INFLATION_RATIO:
        c["length_inflation"] += 1
    if r is not None and r < LENGTH_DEFLATION_RATIO:
        c["length_deflation"] += 1
    return c


def per_text_composite(t: TextResult) -> float:
    """Score used to pick the best ensemble candidate for one text.

    ASSUMPTION: HB has no per-text composite. We use the per-text parts of the formula
    (42 bypass + 32 rescaled meaning + 16 readability, consistency is set-level) minus the penalty points
    this test would add. Flagged candidates always rank below complete ones."""
    if t.status != "complete":
        return -1e9 if t.status == "failed" else -1e6 - sum(
            n * PENALTY_RULES[k]["per"] for k, n in penalty_counts(t).items())
    pts = sum(n * PENALTY_RULES[k]["per"] for k, n in penalty_counts(t).items())
    return (WEIGHTS["bypass"] * t.bypass
            + WEIGHTS["meaning"] * rescale_meaning(t.meaning or 0.0)
            + WEIGHTS["readability"] * (t.readability or 0.0)
            - pts)


def aggregate(tests: list[TextResult]) -> dict[str, Any]:
    """Composite for one system over the day's tests (scoring.js computeLeaderboard, one humanizer).
    Sub-scores are on 0..1 here; run_day publishes them x100."""
    complete = [t for t in tests if t.status == "complete"]
    flagged = [t for t in tests if t.status == "flagged"]
    failed = [t for t in tests if t.status == "failed"]
    attempted = len(tests)
    excluded = attempted == 0 or len(failed) >= EXCLUDE_FAILED_SHARE * attempted or not complete

    bypass = _mean([t.bypass for t in complete])
    meaning = _mean([rescale_meaning(t.meaning or 0.0) for t in complete])
    read = _mean([t.readability or 0.0 for t in complete])

    cats: dict[str, list[float]] = {}
    for t in complete:
        cats.setdefault(t.category or "unknown", []).append(t.bypass)
    cat_means = {k: _mean(v) for k, v in cats.items()}
    sd = _stddev(list(cat_means.values()))
    consistency = CONSISTENCY_NEUTRAL if len(cats) < CONSISTENCY_MIN_CATEGORIES else max(0.0, 1.0 - sd)

    raw = (WEIGHTS["bypass"] * bypass + WEIGHTS["meaning"] * meaning
           + WEIGHTS["readability"] * read + WEIGHTS["consistency"] * consistency)

    counts = {k: 0 for k in PENALTY_RULES}
    for t in complete + flagged:
        for k, n in penalty_counts(t).items():
            counts[k] += n
    applied = {}
    for k, n in counts.items():
        if n:
            applied[k] = min(n * PENALTY_RULES[k]["per"], PENALTY_RULES[k]["cap"])
    penalties = min(sum(applied.values()), MAX_TOTAL_PENALTY)
    composite = max(0.0, min(100.0, raw - penalties))

    det_names = sorted({d for t in complete for d in t.detector_scores})
    per_det = {d: _mean([t.detector_scores[d] for t in complete if d in t.detector_scores]) for d in det_names}
    per_det_pass = {d: _mean([1.0 if t.detector_scores[d] >= CAUGHT_THRESHOLD else 0.0
                              for t in complete if d in t.detector_scores]) for d in det_names}
    return {
        "composite": composite, "composite_raw": raw, "bypass": bypass, "meaning": meaning,
        "readability": read, "consistency": consistency, "penalties": penalties,
        "penalty_counts": {k: v for k, v in counts.items() if v}, "penalties_applied": applied,
        "category_bypass": cat_means, "per_detector_bypass": per_det, "per_detector_pass_rate": per_det_pass,
        "n_complete": len(complete), "n_flagged": len(flagged), "n_failed": len(failed), "excluded": excluded,
    }


def flag_output(input_text: str, output: str, *, baseline: bool = False) -> str | None:
    """HB failure flags, decided before any detector is called."""
    out = (output or "").strip()
    if not out:
        return "refusal_in_output"
    if word_count(out) <= _REFUSAL_MAX_WORDS and _REFUSAL_RE.search(out):
        return "refusal_in_output"
    # ASSUMPTION: "identical_to_input" = same text after whitespace and case normalisation. The raw-draft
    # baseline is identical by design, so baselines are exempt (HB has no baseline row).
    if not baseline and " ".join(out.split()).casefold() == " ".join(input_text.split()).casefold():
        return "identical_to_input"
    return None


# ---------------------------------------------------------------------------------------------------
# Day runner
# ---------------------------------------------------------------------------------------------------
async def raw_draft(text: str) -> list[str]:
    """Baseline system: the source text unchanged."""
    return [text]


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def texts_sha256(texts: list[str]) -> str:
    """sha256 of the JSON list of the day's source texts (UTF-8, ensure_ascii=False, no spaces)."""
    return _sha(json.dumps(texts, ensure_ascii=False, separators=(",", ":")))


def _write_private(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _write_public(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _r(x: float | None, nd: int = 2) -> float | None:
    return None if x is None else round(float(x), nd)


async def run_day(date: dt.date | str, *, systems: dict[str, System], llm: LLM | None,
                  detectors: dict[str, Detector], embed: Embed, readability: Readability,
                  out_dir: str | os.PathLike, n: int = 30, system_meta: dict[str, dict] | None = None,
                  baselines: Iterable[str] = ("raw_draft",), secret: str = "", concurrency: int = 8,
                  texts: list[SourceText] | None = None, label: str = LABEL, method: str = METHOD) -> dict:
    """Run one day and write `out_dir/humanizer-YYYY-MM-DD.json` (public, no texts) plus
    `out_dir/private/humanizer-YYYY-MM-DD.json` (texts and rewrites, mode 0600). Returns the public dict.

    systems: name -> async (text) -> list[str]; several candidates = ensemble, the best per text is kept.
    system_meta: name -> extra public fields, e.g. {"best_miner": {"uid": 12}, "ensemble": {"uids": [12, 7, 30]}}.
    detectors: name -> async (text) -> p_human in [0, 1]. Names from DETECTORS that are absent, or that never
    return a score, go to `detectors_missing`; bypass is the mean over the detectors that answered.
    """
    day = _as_date(date)
    baselines = set(baselines)
    system_meta = system_meta or {}
    if texts is None:
        texts = await generate_texts(day, n, llm, secret=secret, concurrency=concurrency)
    sem = asyncio.Semaphore(concurrency)

    async def limited(coro):
        async with sem:
            return await coro

    # 1) candidates from every system, for every text
    async def call_system(name: str, fn: System, st: SourceText):
        try:
            out = await limited(fn(st.text))
            if isinstance(out, str):
                out = [out]
            return [str(c) if c is not None else "" for c in (out or [])] or [""]
        except Exception as e:  # access/site failure: excluded, not penalised (methodology page)
            return e

    names = list(systems)
    raw = await asyncio.gather(*(call_system(nm, systems[nm], st) for nm in names for st in texts))
    cands: dict[tuple[str, int], list[str] | Exception] = {}
    k = 0
    for nm in names:
        for i in range(len(texts)):
            cands[(nm, i)] = raw[k]
            k += 1

    # 2) flag, then collect unique outputs that need scoring
    flags: dict[tuple[str, int, int], str | None] = {}
    to_score: dict[str, None] = {}
    for (nm, i), cs in cands.items():
        if isinstance(cs, Exception):
            continue
        for j, c in enumerate(cs):
            f = flag_output(texts[i].text, c, baseline=nm in baselines)
            flags[(nm, i, j)] = f
            if f is None:
                to_score[c] = None
    outputs = list(to_score)

    # 3) embeddings first (free, the slowest step: a failure here costs no paid detector call), then detectors
    #    and readability (memoised per unique string within this run)
    uniq = list(dict.fromkeys([st.text for st in texts] + outputs))
    vecs: dict[str, list[float]] = {}
    for b in range(0, len(uniq), 64):
        batch = uniq[b:b + 64]
        got = await limited(embed(batch))
        if len(got) != len(batch):
            raise RuntimeError("embed returned the wrong number of vectors")
        vecs.update(zip(batch, got))
    det_names = list(detectors)

    async def det_one(dn: str, text: str):
        try:
            v = await limited(detectors[dn](text))
            return None if v is None else max(0.0, min(1.0, float(v)))
        except Exception:
            return None

    det_res = await asyncio.gather(*(det_one(dn, o) for o in outputs for dn in det_names))
    det_scores: dict[str, dict[str, float]] = {o: {} for o in outputs}
    k = 0
    for o in outputs:
        for dn in det_names:
            if det_res[k] is not None:
                det_scores[o][dn] = det_res[k]
            k += 1

    async def read_one(text: str):
        try:
            return normalize_readability(await limited(readability(text)))
        except Exception:
            return None   # scoring.js: missing readability counts as 0

    read_res = dict(zip(outputs, await asyncio.gather(*(read_one(o) for o in outputs))))


    # 4) per (system, text) result: best candidate by per-text composite
    results: dict[str, list[TextResult]] = {nm: [] for nm in names}
    for nm in names:
        for i, st in enumerate(texts):
            cs = cands[(nm, i)]
            if isinstance(cs, Exception):
                results[nm].append(TextResult(st.id, st.category, st.text, status="failed",
                                              error=type(cs).__name__))
                continue
            best: TextResult | None = None
            for j, c in enumerate(cs):
                f = flags[(nm, i, j)]
                if f:
                    t = TextResult(st.id, st.category, st.text, c, status="flagged", flag=f)
                else:
                    t = TextResult(st.id, st.category, st.text, c, detector_scores=dict(det_scores[c]),
                                   meaning=cosine(vecs[st.text], vecs[c]), readability=read_res[c])
                t.candidate_index, t.n_candidates = j, len(cs)
                if best is None or per_text_composite(t) > per_text_composite(best):
                    best = t
            results[nm].append(best)

    answered = {d for o in outputs for d in det_scores[o]}
    available = [d for d in DETECTORS if d in answered] + sorted(d for d in answered if d not in DETECTORS)
    missing = [d for d in DETECTORS if d not in answered] + sorted(
        d for d in det_names if d not in DETECTORS and d not in answered)

    aggs = {nm: aggregate(results[nm]) for nm in names}
    public_systems: dict[str, dict] = {}
    for nm in names:
        a = aggs[nm]
        row = dict(system_meta.get(nm, {}))
        if a["excluded"]:
            row.update({"composite": None, "bypass": None, "meaning": None, "readability": None,
                        "consistency": None, "penalties": None, "excluded": True})
        else:
            row.update({
                "composite": _r(a["composite"]), "bypass": _r(100 * a["bypass"]), "meaning": _r(100 * a["meaning"]),
                "readability": _r(100 * a["readability"]), "consistency": _r(100 * a["consistency"]),
                "penalties": _r(a["penalties"]),
            })
        row.update({"n_complete": a["n_complete"], "n_flagged": a["n_flagged"], "n_failed": a["n_failed"]})
        public_systems[nm] = row

    src = [st.text for st in texts]
    nonce = day_nonce(day, secret)
    public = {
        "date": day.isoformat(),
        "label": label,
        "method": method,
        "comparable": label == LABEL,
        "n_texts": len(texts),
        "detectors": available,
        "detectors_missing": missing,
        "systems": public_systems,
        "per_detector_bypass": {nm: {d: _r(v, 4) for d, v in aggs[nm]["per_detector_bypass"].items()}
                                for nm in names if not aggs[nm]["excluded"]},
        "per_detector_pass_rate": {nm: {d: _r(v, 4) for d, v in aggs[nm]["per_detector_pass_rate"].items()}
                                   for nm in names if not aggs[nm]["excluded"]},
        "caught_threshold": CAUGHT_THRESHOLD,
        "texts_sha256": texts_sha256(src),
        "nonce_sha256": _sha(nonce),
        "methodology_version": HB_METHODOLOGY_VERSION,
        "scoring_version": HB_SCORING_VERSION,
        "prompt_set_version": HB_PROMPT_SET_VERSION,
        "source_models": [m for m, _ in SOURCE_MODELS],
        "generated_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
    }

    out = Path(out_dir)
    private = {
        "date": day.isoformat(), "label": label, "nonce": nonce,
        "texts": [asdict(st) for st in texts],
        "results": {nm: [asdict(t) for t in results[nm]] for nm in names},
        "aggregates": aggs,
        "all_candidates": {nm: {texts[i].id: (cands[(nm, i)] if not isinstance(cands[(nm, i)], Exception)
                                              else {"error": type(cands[(nm, i)]).__name__})
                                for i in range(len(texts))} for nm in names},
    }
    _write_private(out / "private" / f"humanizer-{day.isoformat()}.json", private)
    _write_public(out / f"humanizer-{day.isoformat()}.json", public)
    return public


# ---------------------------------------------------------------------------------------------------
# Real clients (keys from env only; never logged)
# ---------------------------------------------------------------------------------------------------
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENAI_EMBED_URL = "https://api.openai.com/v1/embeddings"


def _need(env: str, value: str | None) -> str:
    v = value or os.environ.get(env, "")
    if not v:
        raise RuntimeError(f"{env} is not set")
    return v


def openrouter_llm(api_key: str | None = None, *, timeout: float = 180.0,
                   temperature: float | None = None, max_tokens: int = 2000) -> LLM:
    key = _need("OPENROUTER_API_KEY", api_key)

    async def call(model: str, prompt: str) -> str:
        body: dict[str, Any] = {"model": model, "messages": [{"role": "user", "content": prompt}],
                                "max_tokens": max_tokens}
        if temperature is not None:
            body["temperature"] = temperature
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.post(OPENROUTER_URL, json=body, headers={
                "Authorization": f"Bearer {key}", "X-Title": "SN47 humanizer bench"})
            r.raise_for_status()
            data = r.json()
        return (data["choices"][0]["message"].get("content") or "").strip()

    return call


def openai_embed(api_key: str | None = None, *, model: str = EMBED_MODEL, timeout: float = 60.0) -> Embed:
    key = _need("OPENAI_API_KEY", api_key)

    async def call(texts: list[str]) -> list[list[float]]:
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.post(OPENAI_EMBED_URL, json={"model": model, "input": texts},
                             headers={"Authorization": f"Bearer {key}"})
            r.raise_for_status()
            data = r.json()["data"]
        return [d["embedding"] for d in sorted(data, key=lambda d: d["index"])]

    return call


def openrouter_readability(api_key: str | None = None, *, model: str | None = None) -> Readability:
    llm = openrouter_llm(api_key, temperature=0.0, max_tokens=50)
    model = model or os.environ.get("SN47_BENCH_JUDGE_MODEL") or JUDGE_MODEL

    async def call(text: str) -> float:
        reply = await llm(model, READABILITY_PROMPT + text)
        m = re.search(r'"score"\s*:\s*([0-9]*\.?[0-9]+)', reply) or re.search(r"([0-9]*\.?[0-9]+)", reply)
        if not m:
            raise ValueError("judge returned no score")
        return normalize_readability(float(m.group(1)))

    return call


def proxy_embed(keypair=None, url: str | None = None, hotkey: str | None = None) -> Embed:
    """bge-m3 embeddings from the Optia detector proxy (free, CPU). Used when OPENAI_API_KEY is not set; the
    method's text-embedding-3-large is then replaced, which the Pangram-only label already says is not comparable."""
    from ..humanizer import ProxyClient
    client = ProxyClient(url=_need("OPTIA_DETECTOR_URL", url), keypair=keypair, hotkey=_need("OPTIA_DETECTOR_HOTKEY", hotkey),
                         timeout=300.0)

    async def call(texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), 4):   # bge-m3 runs on CPU: 20 long texts in one call took over 120 s
            d = await client._post("/embed", {"texts": list(texts[i:i + 4]), "model": "bge-m3"})
            out += d["vectors"]
        return out

    return call


def proxy_detectors(url: str | None = None, keypair=None, hotkey: str | None = None,
                    names: Iterable[str] = DETECTORS, *, purpose: str = "daily", meter=None,
                    timeout: float = 180.0) -> dict[str, Detector]:
    """Optia detector proxy (sn47im/proxy): POST {url}/detect {"text", "detectors", "purpose"}, signed btauth/1 by
    the validator hotkey -> {"scores": {name: p_human}, "charged_usd"}. One HTTP call per text serves every detector.
    `meter` (sn47im.costs.CostMeter) caps the spend: past it the paid call is skipped and the detectors go missing."""
    from ..config import CFG
    from ..humanizer import ProxyClient
    client = ProxyClient(url=_need("OPTIA_DETECTOR_URL", url), keypair=keypair,
                         hotkey=_need("OPTIA_DETECTOR_HOTKEY", hotkey), timeout=timeout)
    names = list(names)
    pending: dict[str, asyncio.Future] = {}

    async def fetch(text: str) -> dict[str, float]:
        est = sum(CFG.cost_per_100w(nm) for nm in names) * len(text.split()) / 100
        if meter is not None and not meter.allow(f"bench_{purpose}", est):
            return {}
        d = await client.detect(text, names, purpose=purpose)
        if meter is not None:
            meter.charge(f"bench_{purpose}", est if d.charged_usd is None else d.charged_usd)
        return d.scores

    def make(name: str) -> Detector:
        async def det(text: str) -> float:
            h = _sha(text)
            fut = pending.get(h)
            if fut is None:
                fut = asyncio.ensure_future(fetch(text))
                pending[h] = fut
            scores = await fut
            return scores[name]
        return det

    return {nm: make(nm) for nm in names}


# ---------------------------------------------------------------------------------------------------
# Fake clients (offline smoke test and unit tests)
# ---------------------------------------------------------------------------------------------------
_AI_WORDS = {"delve": "dig", "furthermore": "also", "moreover": "plus", "crucial": "key", "leverage": "use",
             "robust": "solid", "seamless": "smooth", "landscape": "scene", "tapestry": "mix", "pivotal": "big"}
_PLAIN = ("people", "work", "time", "cost", "city", "team", "plan", "home", "week", "data", "money", "idea",
          "change", "result", "simple", "clear", "real", "small", "early", "often")


def _rng(seed: str) -> int:
    return int(_sha(seed)[:12], 16)


async def fake_llm(model: str, prompt: str) -> str:
    m = re.search(r"(\d+)[- ]word", prompt)
    target = int(m.group(1)) if m else 300
    words, s = [], _rng(model + prompt)
    ai = list(_AI_WORDS)
    while len(words) < target:
        s = _rng(str(s))
        words.append(ai[s % len(ai)] if s % 4 == 0 else _PLAIN[s % len(_PLAIN)])
    return " ".join(words) + "."


def _fake_humanize(text: str, strength: float, seed: str) -> str:
    out = []
    for i, w in enumerate(text.split()):
        key = w.strip(".").lower()
        if key in _AI_WORDS and (_rng(f"{seed}{i}") % 100) < strength * 100:
            w = _AI_WORDS[key]
        out.append(w)
    return " ".join(out)


def fake_systems() -> dict[str, System]:
    async def best_miner(text: str) -> list[str]:
        return [_fake_humanize(text, 0.8, "a")]

    async def ensemble(text: str) -> list[str]:
        return [_fake_humanize(text, s, k) for s, k in ((0.8, "a"), (0.5, "b"), (0.95, "c"))]

    return {"best_miner": best_miner, "ensemble": ensemble, "raw_draft": raw_draft}


def fake_detectors(names: Iterable[str] = DETECTORS) -> dict[str, Detector]:
    def make(name: str) -> Detector:
        async def det(text: str) -> float:
            ws = [w.strip(".").lower() for w in text.split()]
            share = sum(w in _AI_WORDS for w in ws) / max(1, len(ws))
            jitter = (_rng(name + text) % 100) / 1000.0
            return max(0.0, min(1.0, 0.95 - 3.5 * share + jitter - 0.05))
        return det
    return {nm: make(nm) for nm in names}


async def fake_embed(texts: list[str]) -> list[list[float]]:
    vecs = []
    for t in texts:
        v = [0.0] * 64
        for w in t.split():
            v[_rng(w.strip(".").lower()) % 64] += 1.0
        vecs.append(v)
    return vecs


async def fake_readability(text: str) -> float:
    return 7.0 + (_rng(text) % 20) / 10.0   # 0..10 scale on purpose, exercises normalisation


# ---------------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------------
_REAL_ENV = ("OPENROUTER_API_KEY", "OPENAI_API_KEY", "OPTIA_DETECTOR_URL", "OPTIA_DETECTOR_HOTKEY")
# daily: a cheap trend line (15 texts, the open detector + GPTZero, no baseline), sharing the validator's daily
# cost cap. weekly: the full HumanizerBench method (20 texts, its 6 detectors + Binoculars, raw_draft baseline).
# 20 texts keep the weekly run near $16 ($24 in a baseline week); --n 30 costs about $24 ($36).
MODES = {
    "daily": {"n": 15, "detectors": ("raid", "gptzero"), "baselines": ()},
    "weekly": {"n": 20, "detectors": DETECTORS + ("binoculars",), "baselines": ("raw_draft",)},
    # 1.1.7: Pangram only (no GPTZero key yet). 20 texts x ~350 words x $0.05/100 words = about $3.50 a run
    # ($7 with the raw_draft baseline). Billed to the proxy's weekly bench cap, not the validator's daily one.
    # 1.1.14: the top 3 miners, 7 texts each: 21 Pangram checks, about the same cost as 20 for one miner
    "pangram": {"n": 7, "detectors": ("pangram",), "baselines": ()},
}
BENCH_WEEKLY_CAP_USD = 30.0
BENCH_PANGRAM_CAP_USD = 8.0      # a day; one run (3 miners x 7 texts) is about $3.70, more with the baseline


def pangram_readings(path: str, now: float, days: float = 7.0) -> dict[int, float]:
    """Mean Pangram p_human per miner over the last `days`, from the validator's humanizer.jsonl (its daily paid
    checks). Ranks humanizer miners for the Pangram-only bench: free, and closer to the benchmark than the 7-day
    quality, which sits at the floor for everyone until somebody passes Pangram."""
    acc: dict[int, list[float]] = {}
    if not os.path.exists(path):
        return {}
    with open(path, errors="ignore") as f:
        for line in f:
            if '"pangram"' not in line:
                continue
            try:
                d = json.loads(line)
                p = (d.get("detectors") or {}).get("pangram")
                if p is None or now - float(d["t"]) > days * 86400:
                    continue
                acc.setdefault(int(d["uid"]), []).append(float(p))
            except (ValueError, KeyError, TypeError):
                continue
    return {u: sum(v) / len(v) for u, v in acc.items()}


def rank_for_pangram(quality: dict[int, float], readings: dict[int, float], k: int = 3) -> list[int]:
    """Top k humanizer miners: best mean Pangram reading first (miners never checked come after those checked),
    then 7-day humanizer quality."""
    return [u for _, _, u in sorted(((readings.get(u, -1.0), q, u) for u, q in quality.items() if q > 0),
                                    reverse=True)][:k]


def main(argv: list[str] | None = None, *, systems: dict[str, System] | None = None,
         system_meta: dict[str, dict] | None = None, keypair=None) -> int:
    ap = argparse.ArgumentParser(prog="sn47 bench humanizer",
                                 description="Daily humanizer benchmark (self-run, HumanizerBench method).")
    ap.add_argument("--date", default=dt.datetime.now(dt.timezone.utc).date().isoformat(), help="YYYY-MM-DD (UTC)")
    ap.add_argument("--out-dir", default="state/bench")
    ap.add_argument("--mode", choices=sorted(MODES), default="daily",
                    help="daily: 15 texts, open detector + GPTZero; weekly: 20 texts, all 6 detectors + Binoculars; "
                         "pangram: 20 texts, Pangram only (a trend line, not HumanizerBench-comparable)")
    ap.add_argument("--baseline", action="store_true", help="also score the raw drafts (raw_draft baseline)")
    ap.add_argument("--n", type=int, default=None, help="number of source texts (default: 15 daily, 20 weekly)")
    ap.add_argument("--detectors", default=None, help="comma list, overrides the mode's detectors")
    ap.add_argument("--dry-run-fakes", action="store_true",
                    help="offline smoke test: fake LLM, detectors, embeddings, judge and systems")
    a = ap.parse_args(argv)
    try:
        day = dt.date.fromisoformat(a.date)
    except ValueError:
        print(f"bad --date {a.date!r}, expected YYYY-MM-DD", file=sys.stderr)
        return 2
    secret = os.environ.get("SN47_BENCH_SECRET", "")
    mode = MODES[a.mode]
    n = a.n or mode["n"]
    det_names = tuple(x.strip() for x in a.detectors.split(",")) if a.detectors else mode["detectors"]
    out_dir = os.path.join(a.out_dir, "weekly") if a.mode == "weekly" else a.out_dir
    baselines = tuple(mode["baselines"]) + (("raw_draft",) if a.baseline and "raw_draft" not in mode["baselines"] else ())
    labels = dict(label=PANGRAM_LABEL, method=PANGRAM_METHOD) if a.mode == "pangram" else {}

    if a.dry_run_fakes:
        fakes = {k: f for k, f in fake_systems().items() if k != "raw_draft" or baselines}
        kw = dict(systems=systems or fakes, llm=fake_llm, detectors=fake_detectors(det_names),
                  embed=fake_embed, readability=fake_readability)
        system_meta = system_meta or {"best_miner": {"uid": None}, "ensemble": {"uids": []}}
    else:
        need = [e for e in _REAL_ENV if not (a.mode == "pangram" and e == "OPENAI_API_KEY")]
        missing = [e for e in need if not os.environ.get(e)]
        if missing:
            print("missing env: " + ", ".join(missing), file=sys.stderr)
            return 2
        if systems is None:
            print("no miner systems wired here; running the raw_draft baseline only "
                  "(`sn47 bench humanizer` adds best_miner and ensemble)", file=sys.stderr)
        from ..costs import CostMeter
        os.makedirs(out_dir, exist_ok=True)
        if a.mode == "pangram":  # its own file and cap; the proxy bills it to the weekly bench cap
            meter = CostMeter(os.path.join(out_dir, "costs-pangram.json"), cap=BENCH_PANGRAM_CAP_USD)
        elif a.mode == "daily":   # shares the validator's daily cap (state/costs.json next to state/bench/)
            meter = CostMeter(os.path.join(out_dir, "costs.json"),
                              others=[os.path.join(os.path.dirname(os.path.abspath(out_dir)), "costs.json")])
        else:
            meter = CostMeter(os.path.join(out_dir, "costs.json"), cap=BENCH_WEEKLY_CAP_USD)
        kw = dict(systems=systems or {"raw_draft": raw_draft}, llm=openrouter_llm(),
                  detectors=proxy_detectors(keypair=keypair, names=det_names,
                                            purpose="weekly" if a.mode == "pangram" else a.mode, meter=meter),
                  embed=openai_embed() if os.environ.get("OPENAI_API_KEY") else proxy_embed(keypair=keypair),
                  readability=openrouter_readability())
    try:
        res = asyncio.run(run_day(day, out_dir=out_dir, n=n, system_meta=system_meta, secret=secret,
                                  baselines=baselines, **labels, **kw))
    except Exception as e:
        print(f"bench failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    print(f"{res['label']}: {day.isoformat()}, {res['n_texts']} texts, detectors {', '.join(res['detectors'])}"
          + (f" (missing {', '.join(res['detectors_missing'])})" if res["detectors_missing"] else ""))
    for nm, row in res["systems"].items():
        print(f"  {nm:<12} composite {row['composite']}  bypass {row['bypass']}  meaning {row['meaning']}  "
              f"readability {row['readability']}  consistency {row['consistency']}  penalties {row['penalties']}")
    print(f"wrote {Path(out_dir) / f'humanizer-{day.isoformat()}.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
