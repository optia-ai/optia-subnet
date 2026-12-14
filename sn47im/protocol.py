"""Wire format between validators and miners, plus the commit hash.

Flow: validator POST /job -> miner works, returns a commit (sha256 of payload + salt)
      validator POST /reveal -> miner returns payload + salt; validator checks the hash.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeFloat, NonNegativeInt

from . import PROTOCOL_VERSION


# Task types (DESIGN.md section 1). "answer" is the original V1 job; the rest replace the
# DataForSEO calls Optia makes today (DESIGN.md section 1.2 maps each endpoint to a task).
TASKS = ("answer", "serp", "keywords", "backlinks", "local", "signals", "humanizer")
Task = Literal["answer", "serp", "keywords", "backlinks", "local", "signals", "humanizer"]
# humanizer job params: {"text": markdown excerpt (300-450 words, names replaced by [[BRAND]]-style placeholders),
#                        "tone": str, "industry": str, "voice_samples": [str, ...] (0-2)}
SERP_ENGINES = ("google", "bing", "yahoo", "google_ai_mode")

# Hard limits on what a miner may send. Anything outside them fails validation, so the reveal scores 0.
# They stop NaN/inf timestamps (which would pass every freshness check), negative counts (which would
# break the log-scale scoring) and oversized payloads. Honest results are far inside them.
MAX_STR = 200_000          # characters in any one string (an AI answer is a few thousand)
MAX_LIST = 1_000           # items in any one list
StrList = Annotated[list[str], Field(max_length=MAX_LIST)]


class Wire(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, str_max_length=MAX_STR)


class Brand(Wire):
    name: str
    aliases: list[str] = []
    domain: str | None = None


class Job(Wire):
    job_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    protocol: int = PROTOCOL_VERSION
    kind: Literal["index", "client", "canary"] = "index"   # never sent to miners; stripped by public()
    task: Task = "answer"
    prompt: str                    # answer: the buyer question; serp/local: the search query; else a label
    engine: str                    # answer: engine id; serp: google|bing|yahoo|google_ai_mode; else the task name
    params: dict = {}              # task inputs, see DESIGN.md section 1
    location: str = "US"           # ISO country code
    city: str | None = None
    language: str = "en"
    samples: int = 3
    deadline_s: float = 180.0
    serp_query: str | None = None  # Google query for the SERP part; defaults to the prompt
    sched_key: str | None = None   # validator-side: the panel key (task|prompt|engine) this job re-checks
    issued_at: float = Field(default_factory=time.time)
    # validator-side only (not sent): candidate brands to match, canary answer
    candidates: list[Brand] = []
    canary_expect: list[str] = []

    def public(self) -> "JobRequest":
        return JobRequest(**self.model_dump(include=set(JobRequest.model_fields)))


class JobRequest(Wire):
    """What the miner sees. Kind, candidates and canary answers are hidden."""
    job_id: str
    protocol: int
    task: Task = "answer"
    prompt: str
    engine: str
    params: dict = {}
    location: str
    city: str | None = None
    language: str
    samples: int
    deadline_s: float
    serp_query: str | None = None
    issued_at: float


class Sample(Wire):
    text: str
    citations: StrList = []           # URLs shown by the engine
    searches: StrList = []            # queries the engine ran, when visible
    model: str = ""                # model id that actually answered
    started_at: float
    finished_at: float


class SerpItem(Wire):
    rank: NonNegativeInt
    url: str
    title: str = ""
    snippet: str = ""


# ---------- task results (one of these is filled, matching Payload.task) ----------
class Source(Wire):
    url: str
    title: str = ""


class AiBlock(Wire):
    """Google AI Overview, or the Google AI Mode answer."""
    present: bool
    text: str = ""
    sources: Annotated[list[Source], Field(max_length=MAX_LIST)] = []


class Place(Wire):
    rank: NonNegativeInt = 0
    name: str
    website: str | None = None
    phone: str | None = None
    address: str | None = None
    rating: NonNegativeFloat | None = None
    reviews: NonNegativeInt | None = None
    categories: StrList = []
    claimed: bool | None = None    # Google Business Profile claimed by the owner
    maps_url: str | None = None


class SerpResult(Wire):
    engine: str                    # google | bing | yahoo | google_ai_mode
    query: str
    device: str = "desktop"
    fetched_at: float
    organic: Annotated[list[SerpItem], Field(max_length=MAX_LIST)] = []
    ai_overview: AiBlock | None = None     # google: AI Overview; google_ai_mode: the AI Mode answer
    people_also_ask: StrList = []
    related_searches: StrList = []
    local_pack: Annotated[list[Place], Field(max_length=MAX_LIST)] = []
    features: StrList = []       # e.g. featured_snippet, video, images, shopping, top_stories, ads
    total_results: NonNegativeInt | None = None


class KeywordRow(Wire):
    keyword: str
    volume: NonNegativeInt | None = None   # Google monthly searches, last month
    monthly: Annotated[list[NonNegativeInt], Field(max_length=120)] = []                # last 12 months, oldest first
    cpc: NonNegativeFloat | None = None    # USD
    competition: NonNegativeFloat | None = None       # 0..1 (Google Ads)
    intent: str | None = None              # informational | commercial | transactional | navigational
    ai_volume: NonNegativeInt | None = None  # estimated monthly prompts in AI assistants
    difficulty: NonNegativeInt | None = None          # 0..100
    autocomplete: StrList = []
    questions: StrList = []                   # People Also Ask / question forms
    related: StrList = []


class KeywordsResult(Wire):
    fetched_at: float
    rows: Annotated[list[KeywordRow], Field(max_length=MAX_LIST)] = []   # one per requested keyword
    ideas: Annotated[list[KeywordRow], Field(max_length=MAX_LIST)] = []           # new keyword ideas around the seeds


class Backlink(Wire):
    source_url: str                        # page that links
    target_url: str                        # page on the target domain it links to
    anchor: str = ""
    nofollow: bool = False
    first_seen: str | None = None          # ISO date


class BacklinksResult(Wire):
    target: str
    fetched_at: float
    referring_domains: NonNegativeInt | None = None   # total, the miner's estimate
    backlinks: NonNegativeInt | None = None           # total, the miner's estimate
    links: Annotated[list[Backlink], Field(max_length=MAX_LIST)] = []             # evidence, up to params.limit, one per referring domain preferred


class LocalResult(Wire):
    query: str
    fetched_at: float
    pack: Annotated[list[Place], Field(max_length=MAX_LIST)] = []   # Google Maps results for the query, in order
    business: Place | None = None          # the named business (params.business), if found


class ReviewProfile(Wire):
    site: str                              # g2.com, trustpilot.com, capterra.com, yelp.com, ...
    url: str
    rating: NonNegativeFloat | None = None
    count: NonNegativeInt | None = None


class SignalsResult(Wire):
    """Off-site and on-site signals AI engines may use. Feeds the V2 ranking-model job."""
    brand: str
    domain: str
    fetched_at: float
    review_profiles: Annotated[list[ReviewProfile], Field(max_length=MAX_LIST)] = []
    reddit_urls: StrList = []            # threads naming the brand, newest first
    reddit_mentions_90d: NonNegativeInt | None = None
    listicle_urls: StrList = []          # third-party "best X" pages that name the brand
    youtube_urls: StrList = []
    wikipedia_url: str | None = None
    wikidata_id: str | None = None
    schema_types: StrList = []           # JSON-LD @type values on the home page
    llms_txt: bool | None = None
    sitemap: bool | None = None
    ai_bots_blocked: StrList = []        # robots.txt user agents blocked (GPTBot, ClaudeBot, PerplexityBot, ...)


class HumanizeResult(Wire):
    """The rewrite. Keep every [[PLACEHOLDER]], number, price and percent; headings within 1; length 0.80-1.25x."""
    text: str
    finished_at: float
    model: str = ""                        # optional, for the cost chart: the model(s) the miner used


class Payload(Wire):
    job_id: str
    engine: str
    task: Task = "answer"
    samples: Annotated[list[Sample], Field(max_length=10)] = []   # answer task
    serp: Annotated[list[SerpItem], Field(max_length=100)] = []              # answer task: Google top 10 for the question
    serp_location: str | None = None
    serp_result: SerpResult | None = None  # serp task
    keywords: KeywordsResult | None = None
    backlinks: BacklinksResult | None = None
    local: LocalResult | None = None
    signals: SignalsResult | None = None
    humanizer: HumanizeResult | None = None
    miner_version: str = ""


class CommitResponse(Wire):
    job_id: str
    commit: str                    # hex sha256(canonical(payload) + salt)
    error: str | None = None


class RevealRequest(Wire):
    job_id: str


class RevealResponse(Wire):
    payload: Payload
    salt: str


class MinerInfo(Wire):
    protocol: int = PROTOCOL_VERSION
    version: str = ""
    tasks: list[str] = ["answer"]
    engines: list[str] = []                # answer engines served
    serp_engines: list[str] = []           # search engines served by the serp task
    locations: list[str] = []


def canonical(payload: Payload) -> bytes:
    return json.dumps(payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()


def commit_hash(payload: Payload, salt: str) -> str:
    return hashlib.sha256(canonical(payload) + salt.encode()).hexdigest()


def new_salt() -> str:
    return secrets.token_hex(16)
