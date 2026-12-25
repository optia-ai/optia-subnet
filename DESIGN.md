# SN47 incentive mechanism V1: AI answers and the search data behind them

Status: v1.1.1 (updated Dec 13 2026). Paid: no burn of the miner slot; miners share the fair-pay budget B. The subnet owner runs every chain command.

**What SN47 produces:** everything Optia (tryoptia.com) needs to show a business how AI engines and Google see it. That covers:
- what ChatGPT, Claude, Perplexity and others answer, cite and search
- Google, Bing and Yahoo results, AI Overviews and AI Mode
- keyword demand
- backlinks
- Google Maps listings
- the off-site signals AI engines appear to use
- human-sounding rewrites of AI-written marketing drafts (the humanizer task)

Today Optia buys most of the search data from DataForSEO. V1 has miners produce all of it, using any sources they like. DataForSEO is never required.

Miner, validator and incentive guides are in `docs/`. This file is the full design.

## 1. Tasks

Validators hand miners **jobs**. Miners never choose what to fetch. Every job has a `task`:

| Task | What the miner returns | Share of miner emission |
|---|---|---|
| `answer` | 3 runs of a buyer question through one AI engine (ChatGPT, Claude, Perplexity, Gemini, DeepSeek, GLM, Kimi): answer text, citations, searches run, model id, plus Google's top 10 for the question | 28% |
| `serp` | One search results page: organic results with snippets, AI Overview (text and sources), People Also Ask, related searches, local pack, SERP features. Engines: `google`, `bing`, `yahoo`, `google_ai_mode` | 17.5% |
| `keywords` | For each requested keyword: monthly volume, 12-month trend, CPC, competition, intent, difficulty, estimated AI prompt volume, autocomplete, questions, related terms. Plus N new keyword ideas | 7% |
| `backlinks` | For a domain: referring domain and backlink totals, plus evidence links (source page, target page, anchor, nofollow, first seen) | 7% |
| `local` | Google Maps results for a local query, and the named business's listing: rating, reviews, categories, phone, website, Business Profile claimed or not | 3.5% |
| `signals` | For a brand: review profiles (G2, Trustpilot, Capterra, Yelp, Clutch), Reddit threads and 90-day mention count, third-party "best X" lists naming it, YouTube, Wikipedia and Wikidata, plus its own site's schema types, llms.txt, sitemap and AI crawlers blocked in robots.txt | 7% |
| `humanizer` | A rewrite of an AI-written marketing draft (300 to 400 words) that keeps the meaning, numbers and placeholders and reads as human. Protocol 2 only | 30% |

Shares are set in config (`SN47_TASK_SHARES`): data tasks 70%, humanizer 30%. **The share of a pool nobody qualifies for goes to the pools that have miners, in proportion to their shares** (it used to burn). A new miner can specialise in one task.

### 1.1 Job inputs

All jobs carry `location` (country code, optional city) and `language`. Task inputs:

- `answer`: `prompt`, `engine` (one id from the engine registry), `samples` (default 3), optional `serp_query`
- `serp`: `prompt` = the query, `engine` = search engine, `params.depth` (10 to 100), `params.device`
- `keywords`: `params.keywords` (up to 20), `params.ideas` (how many new ideas)
- `backlinks`: `params.target` (domain), `params.limit` (evidence links wanted)
- `local`: `prompt` = the Maps query, optional `params.business`
- `signals`: `params.brand`, `params.domain`

The wire format for every result is in `sn47im/protocol.py`, one pydantic model per task.

### 1.2 DataForSEO replacement map

Every DataForSEO endpoint Optia calls today (checked in `optic/lib`, Dec 1 2026), and what replaces it:

| DataForSEO endpoint | Used by Optia for | SN47 source |
|---|---|---|
| `serp/google/organic/live/advanced` (+ AI Overview) | Google rankings per question, Content Editor top 10, Google AI screen | `serp` task, engine `google` |
| `serp/google/organic/live/regular` | rankings | `serp` task |
| `serp/google/ai_mode/live/advanced` | Google AI Mode answers | `serp` task, engine `google_ai_mode` |
| `serp/bing/organic/live/regular` | Bing indexing check (Site Readiness) | `serp` task, engine `bing` |
| `serp/yahoo/organic/live/regular` | resolving Google goto links, Content Editor | `serp` task, engine `yahoo` |
| `dataforseo_labs/google/historical_serps` | known URLs for a keyword | validator archive of `serp` results (`data.jsonl`), built from day one |
| `dataforseo_labs/google/ranked_keywords` | a domain's ranking keywords, AI writer keywords | derived: the domain's positions across archived `serp` results |
| `dataforseo_labs/google/competitors_domain` | Google competitors | derived: domains that share those rankings |
| `dataforseo_labs/google/bulk_traffic_estimation` | traffic estimate | derived: sum of volume x click-through rate by position |
| `dataforseo_labs/google/keyword_overview`, `keyword_ideas`, `keyword_suggestions` | Prompt Research, Prompt Volume | `keywords` task |
| `keywords_data/google_ads/search_volume` | volume, CPC, competition | `keywords` task |
| `ai_optimization/ai_keyword_data/keywords_search_volume` | AI search volume | `keywords` task, `ai_volume` (an estimate) |
| `ai_optimization/llm_mentions/search` and `aggregated_metrics` | AI Visibility Lookup | derived from the `answer` archive (`answers.jsonl`): the AI Visibility Index |
| `backlinks/bulk_ranks`, `bulk_referring_domains` | authority and referring domains | `backlinks` task (rank computed from our own link graph) |
| Business Profile claimed (planned scan check) | Google Business Profile check | `local` task, `claimed` |

These stay outside the subnet:
- Google Search Console and GA4: the client's own OAuth, read in the app.
- PageSpeed: Google's free API.
- Brave: optional.

**Honest limits at launch:**
- Ranked keywords, competitors and traffic only cover keywords the network has fetched. That starts with the index set and client prompts, and grows every day. DataForSEO's index is far larger at first.
- Search volumes are estimates, from whatever source a miner uses. So are DataForSEO's. Volumes are scored on agreement and spot checks now, and against clients' Search Console impressions once clients opt in (see section 10).
- Backlink coverage depends on miners' crawlers or link indexes. It starts well below commercial link indexes.
- Optia keeps DataForSEO as a fallback until the network meets its speed and coverage targets (section 9).

## 2. Protocol

Plain HTTPS or HTTP with signed requests. It does not use the bittensor SDK's axon and dendrite, which keeps it independent of SDK version churn.
- Every request carries `X-Sn47-Hotkey`, `X-Sn47-Timestamp`, `X-Sn47-Nonce` and `X-Sn47-Signature`.
- The signature is an sr25519 signature over `sha256(body) . timestamp . nonce . receiver_hotkey`.
- Miners accept jobs only from hotkeys with a validator permit and at least the minimum stake.
- Miners publish their endpoint with `btcli axon set`. Validators read it from the metagraph.
- `GET /info` (public) lists the miner's `tasks`, answer `engines`, `serp_engines`, `locations` and `protocol`. Validators re-read it every 10 minutes and send each miner only jobs it serves. A miner whose protocol is below the validator's gets no jobs.

**Commit, then reveal.** This stops a miner copying another miner's work on the same job.
1. `POST /job`: the miner does the work, then returns only `commit = sha256(payload_json . salt)` before the deadline.
2. `POST /reveal`: once every miner on the job has committed, or the deadline has passed, the validator asks for the payload and salt. A payload that doesn't match its commit scores 0.

Deadlines:

| Task | Deadline |
|---|---|
| `answer` | 180 s |
| `serp` | 90 s |
| `keywords` | 120 s |
| `backlinks` | 300 s |
| `local` | 90 s |
| `signals` | 240 s |
| `humanizer` | 90 s |

`PROTOCOL_VERSION` is 2 since 1.1.0. Validators accept miners from protocol 1 (`MIN_PROTOCOL`) and send `humanizer` jobs only to protocol 2.

## 3. Where jobs come from

Jobs are mixed so miners can't tell them apart:
- **Client jobs**: Optia's tracked questions, client domains and keywords, from the Optia queue (`OPTIC_JOBS_URL`). Client rows may carry any task and its exact params.
- **AI Visibility Index jobs**: a public seed set of buyer questions with candidate brands and domains (`data/index_prompts.jsonl`), plus local queries (`data/local_prompts.jsonl`). Index rows are turned into jobs for every task. For example:
  - the question becomes a `serp` query and a `keywords` seed
  - a candidate's domain becomes a `backlinks` target
  - a candidate becomes a `signals` brand
- **Canaries**, about 5% of answer jobs: questions with a known live answer (today's UTC date). They catch cached or faked answers.

Task frequency follows the pool shares. Data tasks are only issued while at least one miner serves them. Search engine mix for `serp`:

| Engine | Share |
|---|---|
| Google | 70% |
| Google AI Mode | 15% |
| Bing | 10% |
| Yahoo | 5% |

Each job goes to `k = 3` miners that serve it. They are picked at random, weighted by past quality on that job's task (since 1.1.14; before, the answer score was used for every task), with one exploration slot for new miners.

## 4. Scoring one job

Each miner's job score is between 0 and 1.

### 4.1 Answer task

```
accuracy  = (0.40 agreement + 0.25 spot + 0.15 citations + 0.10 serp) / 0.90
job_score = valid * (accuracy * (1 - w) + speed * w * [accuracy >= 0.5]) * copy_penalty
```

Speed weight `w` per task: serp 0.25, answer and the other data tasks 0.15, humanizer 0. `speed` is 1 up to the task's target time (answer 15 s, serp 2 s, keywords and local 3 s, backlinks and signals 20 s) and falls linearly to 0 at the deadline.

- **`valid`** (0 or 1) requires all of these:
  - the commit matches the payload, and the schema is correct
  - the sample count equals the request
  - timestamps fall inside the job window
  - the model id matches the engine
  - texts aren't empty, and aren't near-identical across samples (a real engine varies)
- **`agreement`**: how closely the miner's brand mention rates match the median of the other miners.
  - Let `d` be the mean gap in mention rates. Then `agreement = clip(1 - max(0, d - 0.10) / 0.40)`.
  - Brands are matched by the validator from the job's candidate list plus aliases. Miners never report brands.
- **`spot`**: on spot-checked jobs the validator runs the job itself and compares (section 4.4). With no spot check, `spot` falls back to `agreement`. A spot agreement under `SPOT_FAIL_BELOW_ANSWER` (0.1) while another miner on the job agrees with the validator (0.5 or more) is a failed spot check: score 0 and a strike.
- **`citations`**: overlap of cited domains with the other miners.
- **`serp`**: overlap of the miner's Google top 10 with the others, or with the validator's own fetch.
- **`copy_penalty`**: near-duplicate texts across miners (5-word shingle Jaccard of 0.8 or more) give both 0.1.
- **Canary jobs**: the score is 1 if the answer has the correct fact. A miss counts only when another miner, or the validator, got it right.

### 4.2 Data tasks (`sn47im/tasks.py`)

```
job_score = valid * (accuracy * (1 - w) + speed * w * [accuracy >= 0.5]) * copy_penalty      (accuracy = core_and_extras)
```

**`valid`** requires all of these:
- the result matches the job (task, search engine, target domain)
- the result is fresh: `fetched_at` must be after the job was issued, so cached data fails
- the result isn't empty: organic results for `serp`, an AI Mode answer for `google_ai_mode`, at least 80% of requested keywords for `keywords`, and the right target for `backlinks` and `signals`

**Agreement** is measured against the closest other miner on the job, not the average. One faker can't drag down an honest miner, and a faker only scores if it matches a real miner's data.

**Gate:** extras (completeness, features, ideas) only pay when the core data is right. They pay in full at core agreement of 0.5 or more and scale down below that. Filling every field with invented numbers earns nothing.

Per task:

| Task | Core | Extras |
|---|---|---|
| `serp` | 0.45 top-10 domain overlap, 0.20 spot check | 0.20 AI Overview presence and source overlap, 0.15 People Also Ask overlap |
| `serp` (`google_ai_mode`) | 0.25 organic overlap, 0.15 spot, 0.45 AI answer sources | 0.15 PAA |
| `keywords` | 0.35 closeness of volume, AI volume and CPC to the closest peer (log scale), 0.15 spot | 0.20 fields filled, 0.10 ideas delivered, 0.05 autocomplete overlap |
| `backlinks` | 0.45 evidence precision, 0.30 coverage of verified referring domains | 0.10 totals close to peers |
| `local` | 0.35 Maps pack overlap, 0.35 business match (rating within 0.15, reviews within 10%, claimed) | 0.15 listing fields filled |
| `signals` | 0.35 evidence precision, 0.25 coverage of verified URLs, 0.25 agreement on site facts (llms.txt, sitemap, schema, blocked bots, Wikipedia) | none |

**Evidence checks** (`backlinks`, `signals`):
- Before scoring, the validator fetches up to 5 of each miner's evidence URLs.
  - A backlink source page must contain a link to the target domain.
  - A signals URL must name the brand.
- If under 60% of the checked URLs hold up, the job scores 0, with reason "evidence failed".
- Pages that block the validator, time out or return 5xx count as unknown, never against the miner.

**Copies:** byte-identical results, fetch time included, from two miners on one job mean one fetch reported twice. Both get the 0.1 copy penalty and are linked as a cluster.

**Spot-check failures** (`serp` on google, bing and yahoo): when the validator fetched the page itself and a miner's top-10 domains barely overlap it (spot score under `SPOT_FAIL_BELOW`, 0.2, about 2 shared domains or fewer), the job scores 0, the result stays out of `data.jsonl`, the miner is left out of that job's consensus, and it counts as a failed trust check in `reliability` (section 5). Changing a timestamp makes two copies look different, so best-peer consensus alone can't stop a ring of miners that invent the same data. This check does.

**Schema limits** (`protocol.py`): every number must be finite, counts and prices can't be negative, strings stop at 200,000 characters and lists at 1,000 items. A result outside them fails validation and scores 0. Before v1.0.1 a negative keyword volume crashed the validator's round and a NaN timestamp passed every freshness check.

### 4.3 Humanizer task (`sn47im/humanizer.py`)

The job carries a draft (`params.text`). The miner returns a rewrite. Gates in order; failing one scores 0 with its reason:

1. **hygiene:** NFKC, zero-width and bidi characters stripped; mixed-script words, non-Latin look-alikes, hidden HTML and text aimed at a model fail
2. **integrity:** every number and `[[PLACEHOLDER]]` kept, markdown shape kept (heading levels in order, list items and bold labels, each within 1), length 0.8x to 1.25x
3. **edit:** at least 20% of words changed
4. **dedup:** 5-gram Jaccard of 0.80 or more with another reveal on the job: the later commit scores 0 (and the pair is linked as a cluster)
5. **meaning:** bge-m3 cosine to the draft of 0.85 or more
6. **open detector:** a small open RAID-trained classifier on CPU (the proxy's `raid`) rates every rewrite that passed 1 to 5. Up to `HUMANIZER_MAX_SCORED_DAY` (500) a day, paced over the UTC day. Since 1.1.6 it is recorded only (`HUMANIZER_OPEN_SCORED=0`): it scored markdown markers, not writing, and on plain text it calls nearly every AI draft human.

Every detector gets `plain_text(rewrite)`: markdown markers removed.

Gates 1 to 6 run at job time and cost nothing. Rewrites that pass wait in `state/humanizer_pending.json`. Every `HUMANIZER_BATCH_S` (6 h) the batch is drawn at random (ranked by the open detector only when it is scored), and only that share gets paid calls (daily quotas spread over the day's batches):

7. **judge** (`HUMANIZER_JUDGE_TOP_DAY`, 100 a day): Claude Haiku quality judge: readability at least 7, at most 1 below the draft, 0 factual changes, no injection. It lists each difference and flags the ones that change a checkable fact; the flags are the count (dropped stock phrases and intensifiers are not facts)
8. **paid detectors** (`HUMANIZER_PAID_TOP_DAY`): GPTZero on 25 judged rewrites a day, Pangram on 5, since 1.1.17 a daily lottery of whole rewrites, one per miner, plus follow-ups for recent passers, and pass-only humanizer pay with a 50/50 rollover/treasury split when nobody passes; each sees one random ~150-word passage (`HUMANIZER_PAID_WINDOW_WORDS`, 1.1.9)

```
score = (k / n)^2 * readability / 10        k = detectors with p(human) >= 0.5 among GPTZero, Pangram (n = 2; + open when scored)
```

Rewrites not drawn for the judge score the 0.02 floor, as do rewrites that pass every gate with k = 0. Quality is a time-weighted 7-day EMA of these scores. A validator without the proxy sends no humanizer jobs. The judge is the proxy's, or Claude Haiku 5.5 directly with `SN47_JUDGE=anthropic` (structured output, low effort; Haiku 5.5 does not accept a temperature setting).

**Improvement bar** (`humanizer_bar.py`, since 1.1.1): `e7` = mean 7-day humanizer quality of the top 3 humanizer miners; `bar = 0.90 x` the best `e7` seen so far, updated daily. It only rises, except that a detector version change (the proxy reports each detector's model id) resets it to the new `e7`. A rewrite at or above the bar earns `FAIR_PAY_MULT` (1.5x) its unit cost; below it, `HUMANIZER_BELOW_BAR_MULT` (0.25x). The humanizer pool is scaled by the share of full pay it earned over 24 h; the rest joins the unused budget (1 - B). The bar and that pay factor are in the public feed.

**Detector proxy** (`sn47im/proxy`, run by Optia on a CPU box): `/detect`, `/embed`, `/judge`, requests signed btauth/1 by validator hotkeys (validator permit required). It caches by text hash, so every validator gets identical scores and each paid call is made once. It has its own $10 a day cap.

**Benchmarks** (`sn47 bench humanizer`, self-run, HumanizerBench method 1.3.0, composite 42/32/16/10; miners never see the texts in advance):
- daily: 15 fresh texts, the open detector and GPTZero, best single miner and the top-3 ensemble (which keeps the candidate the open detector rates best). A trend line for the dashboard.
- weekly (`--weekly`): 20 texts, HumanizerBench's 6 detectors plus Binoculars (4-bit, CPU), and the raw-draft baseline every 4th week. Own $30 cap.

### 4.4 Spot checks and strikes

- Each miner gets `SPOT_PER_MINER_DAY` random spot checks per UTC day: 5 `serp` (Serper, about $0.001) and 1 `answer` (about $0.02). Other tasks get none: agreement, canaries and freshness run on 100% of jobs.
- For each job of a spot task, every miner on it still short of its floor rolls `1.2 x still needed / jobs it is expected to get in the rest of the day` (`validator/spot.py`). One validator fetch checks all miners on the job. In the day's last hour a miner still short is checked on its next job. Miners can't see the check or their count.
- Canaries are checked by the validator only when every miner missed (at most 20 a day), so a canary that went stale never strikes anyone.
- **A failed spot check is a strike: that miner's weight is 0 in every pool for `STRIKE_ZERO_S` (24 h)**, on top of the 0 job score and the reliability hit.
- All paid calls go through one `CostMeter` (`costs.py`, `state/costs.json`) with a hard cap of `COST_CAP_USD_DAY` ($10). Past it, paid calls are skipped for the rest of the UTC day and logged.

## 5. From job scores to weights

- **Per miner, per task:**
  - `quality[task]` is an exponential moving average of job scores (alpha 0.05, so about the last 20 jobs dominate). Missed jobs count as 0.
  - `active[task]` is `min(1, valid jobs in the last 24 h / need)`. `need` is 20 for `answer`, 8 for the data tasks and 4 for `humanizer`.
  - `humanizer` quality is the 7-day EMA of section 4.3, squared but with no floor: `raw = quality^2 * reliability * active` (since 1.1.1; beating peers pays more).
- **`reliability`** is a moving pass rate over trust checks: answer canaries and spot checks. It multiplies every pool, because a miner faking one kind of data isn't trusted for the others.
- **Strike:** a miner with a failed spot check in the last 24 h has `raw = 0` in every pool (section 4.4).
- **`raw[task] = quality[task]^2 * reliability * active[task]`**. Squaring makes the curve steep without being winner-take-all. Below the floor (`quality < 0.35`), `raw` is 0.
- **Hotkey cap and copy clusters** (since 1.1.1; was "one reward per coldkey or /24"):
  - up to `MAX_HOTKEYS_PER_COLDKEY` (3) hotkeys per coldkey earn as separate miners, and up to `MAX_HOTKEYS_PER_NET24` (3) per /24 IP range; in each pool the best 3 by score keep their own slot and any further hotkey shares the group's lowest-scoring earning slot (the treasury hotkey is exempt)
  - miners linked by a copy pair in the last 7 days are one slot

  A shared slot earns its best member's raw score, split in proportion to each member's own score. Members that did no work get nothing (axon IPs are self-declared, so an even split would let an idle hotkey take half of a working miner's reward by declaring an IP in its /24).
- **Weights:**
  - outside miners share `(1 - b) * B`, where `B` is the fair-pay budget (section 6)
  - each active pool pays `(1 - b) * B * share[task] / sum of active shares`, split by `raw[task]`
  - the unused budget `(1 - b) * (1 - B)` is handled as in `docs/incentive.md`
  - the burn `b` goes to the owner UID 0, which is recycled (verified on chain Nov 14 2026). UID 0 gets no other weight unless no miner can be paid
  - the validator checks the metagraph's owner hotkey each round and burns to that hotkey's UID. If the owner hotkey is not registered it sets no weights rather than pay whoever holds UID 0

## 6. Fair-pay budget and burn

**Fair-pay budget `B` (1.1.0).** Each passed job earns 1.5x its unit cost in USD: answer $0.020, serp $0.002, keywords $0.001, backlinks $0.003, signals $0.003, local $0.002, humanizer $0.008. The validator keeps hourly buckets for 24 h.

```
slot_usd = MINER_SLOT_ALPHA_DAY (2,376) * alpha price (pool tao_in / alpha_in, 1 h average) * TAO/USD
B        = clamp(fair_pay_usd_24h / slot_usd, 0.20, 1.00)
```

`sn47 sim --budget` prints B for several volumes. At launch prices (slot about $1,827 a day), the sim's launch volume (about 12,000 answers and 30,000 SERPs a day) gives B of about 30%; fair pay above $1,827 a day gives B = 100%.

**Burn `b`.** `SN47_BURN_FORCE` defaults to 0.65 since 1.2.0 (Dec 25 2026): 65% of the miner slot is burned, 25% is the miner pot (`SN47_MINER_PAY_SLOT_SHARE`) and the rest goes to the Optia Treasury. 1.1.1 to 1.1.17 defaulted to 0 (miners paid from fair pay B). 1.1.0 defaulted to 1.0 (scored only). 1.0 is the kill switch. The pool gate below still exists (`SN47_BURN_FORCE=-1`) but is not the plan.


**Pool gate (opt-in, `SN47_BURN_FORCE=-1`).** `b` follows pool health. The validator reads `tao_in` from the metagraph and keeps 7 days of history.

| Pool state | Burn `b` |
|---|---|
| Pool TAO < 120, or not up over 7 days | 1.0 (all burned, miners get 0) |
| Pool ≥ 120 and up over 7 days | 0.5 |
| Pool ≥ 200, up over 7 days, and 7-day net flow > 0 | 0.0 |

- `SN47_BURN_MIN` sets a floor. `SN47_BURN_FORCE` sets an exact fraction.
- A "yellow" condition (pool down 2 weeks in a row) moves `b` up one step.
- With `b = 1.0`, V1 still runs, scores miners and publishes the leaderboard, but pays nothing. SN47 can run live before the pool can afford miners.

## 7. Weights on chain

- The validator sets weights through `btcli weights set` (btcli 11, from `bittensor==11.3.2`). Commit-reveal is on, and btcli handles it.
- The call is `btcli weights set --netuid 47 --uids ... --weights ... --network finney --yes --wallet W --wallet-hotkey H`, with weights as fractions that sum to 1. At 100% burn it is exactly `--uids 0 --weights 1`, the call the owner validator has made since Nov 13 2026.
- `--dry-run` on the validator logs that command instead of running it. It does not pass `--dry-run` or `--raw-u16` to btcli; neither has been checked against btcli 11.
- It sets weights every 360 blocks (one tempo), never inside the 100-block rate limit. A failed call is retried after 25 blocks.
- Weights are set at the end of every round even if some jobs failed, so one bad miner reply can't make the validator miss its weights.
- Signing uses the validator **hotkey** only.
- It replaces the owner's existing weights timer only when the owner decides to switch.

## 8. Product data

The validator writes two files:
- **`state/answers.jsonl`**: one row per valid answer sample, with the brand ranks the validator extracted, citations, text and Google top 10. This becomes the AI Visibility Index and replaces DataForSEO's LLM Mentions.
- **`state/data.jsonl`**: one row per valid data-task result, with the full result, the job params and which evidence URLs checked out. This is Optia's SERP, keyword, backlink, Maps and signals data, and the archive behind ranked keywords, competitors, traffic and historical SERPs.

Optia reads both through the validator (to be built by the site stream, with `OPTIC_JOBS_URL` for the client job queue).

## 9. Launch plan and targets

1. **Shadow:** run the validator with `--no-weights` next to the existing weights timer. Read `sn47 leaderboard` daily.
2. **Dry run:** use `--dry-run` to log each weights call.
3. **Switch:** stop the old timer and let the validator set weights.

Burn was 100% through 1.1.0; 1.1.1 sets it to 0.

Targets before Optia drops DataForSEO for a task:

| Task | Target |
|---|---|
| `serp` | 95% of client jobs answered within 90 s, top-10 overlap with DataForSEO of 0.8 or more on a weekly sample |
| `keywords` | median volume within 30% of Google Ads on a weekly sample |
| `answer` | already live for Optia's checks |
| `backlinks`, `local`, `signals` | judged per client feature |

## 10. Roadmap

- **V1.1:**
  - calibrate keyword volumes against clients' Search Console impressions (opt-in)
  - case-aware matching for brand names that are common words ("Close", "Wave")
  - publish `answers.jsonl` and `data.jsonl` daily as an open dataset
- **V2, ranking-model job:** miners submit a model that predicts which brands an engine will recommend for prompts it hasn't seen.
  - The validator scores the predictions against live `answer` jobs a few days later.
  - The `signals`, `serp` and `backlinks` data are the training features.
  - Planned split: answer and data collection about 60 to 70%, prediction about 30 to 40%.
- **Later:** controlled experiments, where miners change test pages and measure whether recommendations move.

## 11. Known limits and TODOs

- The reference miner calls official APIs (OpenRouter for answers, Serper for Google). Scraping logged-out web interfaces from real locations is left to miners; see `docs/miner-policy.md` for the rules.
- Brand extraction is candidate-list matching. An open-ended extractor comes later.
- Data tasks can't detect two operators who each fetch the same page honestly. They don't need to: that is honest work.
- One operator running many hotkeys is capped by the coldkey and /24 cluster rules.
- Weight copying by other validators is limited by commit-reveal. Scores move slowly (EMA alpha 0.05), so a copier using weights one reveal period old is still close. This matters only once miners are paid.
- `keywords` volumes have no ground truth yet: the reference miner returns none, and two miners that invent typical volumes can agree on a log scale. Treat the keywords pool as weak until V1.1 calibration.
- Model substitution in `answer` (a cheaper model reported as the right one) is only caught statistically, through brand agreement and spot checks. In simulation it earns about a sixth of an honest miner.
- Canary prompts are two fixed date questions; a miner can recognise them. They catch caching, not a targeted cheat.
- Only the owner validator runs this at first. Outside validators (child hotkeys) run the same code.

## 12. Build status (Dec 13 2026, v1.1.0)

- **Added in 1.1.0:** humanizer task and scorer (pluggable detectors, embedder and judge; mocked in tests and sim), fair-pay budget B, empty-pool redistribution, per-task speed weights, weekly stake-reward calculator (`sn47 stake-rewards`, read-only), daily humanizer benchmark (`sn47 bench humanizer`), public summary feed (`state/public/`), protocol 2. 80 tests passing.
- **Not verified live in 1.1.0:** the Optia detector proxy, the Claude judge call, a real humanizer rewrite through OpenRouter, the btcli 11 metagraph field names for incentive and alpha_in.

### v1.0.1 (Dec 6 2026)

- **Built:**
  - protocol and signing
  - six tasks, with result schemas and scoring
  - per-task pools, coldkey and IP clusters
  - evidence checker, capability routing, burn gate
  - the reference miner (answer, serp, keywords, local, signals)
  - `sn47` CLI, simulation, 33 tests (all passing)
  - v1.0.1 hardening: schema limits, per-job error isolation, capped and time-limited miner replies, no jobs or evidence fetches to private addresses, serp spot-check strikes, pro-rata cluster split, owner-UID check, launch burn 100%
- **Simulation** (18 miners, 40 rounds, burn forced to 0 to show the split): honest, slow and copier miners and the 3-sybil group share 90% of the weight (5% of the weight burns: nobody serves `local` in the sim); the sybils together get about one honest miner. Fakers, lazy (cached), bad-model, dead, IP-spoofing and malformed-result miners get 0. A two-miner ring that invents matching data gets 2% (it fails serp spot checks and evidence fetches; its residue is the answer pool). A cheaper model reported as the right one gets 2.6%, about a sixth of an honest miner.
- **Verified live, read-only:**
  - the `signals` task on tryoptia.com (schema, llms.txt, sitemap)
  - `keywords` autocomplete from Google
  - the chain adapter on the real SN47 metagraph (Nov 14)
- **Not verified:**
  - a real Serper call (no key in this session)
  - a real OpenRouter answer through the miner
  - `btcli weights set` with more than one UID (the one-UID burn call is proven)
  - a miner behind a public IP
- **Calibrate on live data:** `AGREE_TOLERANCE` / `AGREE_SCALE`, `QUALITY_FLOOR`, the gate threshold, `MIN_PRECISION`, keyword closeness width.
