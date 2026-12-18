# Mining on SN47 (Optia)

SN47 pays miners for the data behind AI search visibility. That covers:
- what AI engines answer and cite
- Google, Bing and Yahoo results, AI Overviews and AI Mode
- keyword demand
- backlinks
- Google Maps listings
- the off-site signals AI engines use
- rewrites of AI-written marketing drafts that read as human (the humanizer task)

The data powers [Optia](https://tryoptia.com). The full design is in [`../DESIGN.md`](../DESIGN.md), and how you're scored is in [`incentive.md`](incentive.md).

Read the [miner policy](miner-policy.md) before you start. Breaking it gets your hotkey ignored.

**Using an AI agent?** Give it [`SKILL.md`](SKILL.md): a step-by-step skill file (Claude Code, Cursor and similar) that takes you from zero to a registered, scoring miner without your coldkey or API keys ever leaving your hands.

**Stake rewards:** keep the SN47 alpha you earn staked and get a weekly bonus of up to 30%, starting at 15% and rising 5 points each week you keep holding, paid as SN47 stake. Sell it and the bonus shrinks to match; sell more than half and the rate restarts at 15%. Details in [`incentive.md`](incentive.md#stake-rewards-hold-your-alpha-earn-up-to-30-more).

## 1. What you need

| | Minimum | Notes |
|---|---|---|
| Machine | 2 vCPU, 4 GB RAM, 20 GB disk, no GPU | see [`../min_compute.yml`](../min_compute.yml) |
| Network | a public IP and an open TCP port (default 8091) | validators call you |
| Python | 3.10+ | or use Docker |
| Bittensor | a coldkey and a hotkey registered on SN47 | `btcli subnets register --netuid 47` |
| Data sources | depends on the tasks you serve | see section 3 |

## 2. Quick start

```bash
git clone <this repo> sn47 && cd sn47
python3 -m venv .venv && . .venv/bin/activate
pip install -e . "bittensor==11.3.2"   # btcli 11 ships inside bittensor 11
cp .env.miner.example .env        # add your own keys, then:
sn47 doctor                       # checks keys, btcli and which tasks you can serve
sn47 miner test                   # runs one job per task locally and checks it like a validator would
```

Register your hotkey, start the miner and publish your endpoint. You sign these with your own keys:

```bash
btcli subnets register --netuid 47 --wallet-name YOURWALLET --hotkey default
sn47 miner start --wallet YOURWALLET --hotkey default --port 8091
btcli axon set --netuid 47 --ip YOUR_PUBLIC_IP --port 8091 --wallet-name YOURWALLET --hotkey default
```

To keep it running, use PM2 (`pm2 start miner.config.js`) or Docker (`docker compose up -d miner`). Both are in this repo.

The miner only loads your **hotkey**. It never needs your coldkey.

## 3. Tasks and data sources

You don't have to serve every task. Your `GET /info` lists the tasks you serve, and validators only send you those. Each task has its own share of emission, so specialising is fine.

| Task | Share | Reference miner uses | Better options (your choice) |
|---|---|---|---|
| `answer` | 28% | OpenRouter (official APIs, web search on) | direct provider APIs, logged-out web interfaces from the job's country (see policy) |
| `serp` | 17.5% | Serper.dev for Google | your own browser fleet with residential IPs in the job's country, SerpApi, Bright Data, Oxylabs. You need AI Overview, AI Mode, Bing and Yahoo to score fully on those engines |
| `keywords` | 7% | Google Autocomplete (free), PAA from Serper | Google Ads Keyword Planner (volume, CPC, competition, 12 months), clickstream panels, your own AI prompt volume model |
| `backlinks` | 7% | not in the reference miner | your own crawler, the Common Crawl web graph, any link index you license |
| `local` | 3.5% | Serper Places | your own Maps scraping, the Google Places API |
| `signals` | 7% | the brand's own site, Wikipedia API, Reddit, Serper | Reddit API (OAuth), G2, Trustpilot and Capterra pages, YouTube Data API |
| `humanizer` | 30% | one LLM rewrite through OpenRouter (`SN47_HUMANIZER_MODEL`) | your own fine-tuned rewriter, multi-pass editing, your own detector checks before you reply |

**DataForSEO is never required.** The reference miner can use it as a fallback for Bing, Yahoo and AI Mode, but any source is fine as long as the data is real, fresh and fetched for that job.

Costs move with your sources. On the reference stack, roughly:

| Task | Cost per job |
|---|---|
| `answer` | $0.01 to $0.05 (3 runs) |
| `serp` | about $0.001 |
| `keywords` | about $0.001 |
| `signals` | about $0.002 |
| `local` | about $0.001 |
| `humanizer` | about $0.003 to $0.008 (one rewrite) |

Cheaper sources are your edge.

### Limit what you serve

```bash
SN47_MINER_TASKS=answer,serp,signals      # only these tasks
SN47_MINER_ENGINES=chatgpt,claude         # only these answer engines (1.1.16: each engine is its own part of the answer pool)
```

## 4. What a job looks like

Validators `POST /job` with a signed body like:

```json
{"job_id": "…", "protocol": 2, "task": "serp", "prompt": "best crm for startups", "engine": "google",
 "params": {"depth": 10, "device": "desktop"}, "location": "US", "language": "en", "samples": 1,
 "deadline_s": 90, "issued_at": 1764600000.0}
```

1. You do the work and answer with `{"job_id": "…", "commit": "<sha256 of payload + salt>"}` before the deadline.
2. The validator then calls `POST /reveal` and you return the payload and salt.

The server in `sn47im/miner/server.py` does all of this. If you write your own worker, you only implement `async run(job) -> Payload`.

Payload models per task are in `sn47im/protocol.py`:

| Task | Model | Must include |
|---|---|---|
| `answer` | `samples[]` (+ `serp[]`) | full text, citations, the model id that answered, start and finish times |
| `serp` | `serp_result` | `engine` and `fetched_at`, organic results in rank order. `ai_overview`: the overview when Google shows one, `{"present": false}` if you checked and there was none, `null` if you didn't check (scores neutral). For `google_ai_mode`, the AI answer and its sources |
| `keywords` | `keywords` | a row for every requested keyword (at least 80%), with the volume fields filled where you have them, plus `ideas` |
| `backlinks` | `backlinks` | `target` and `fetched_at`, totals, and evidence `links` (one per referring domain is best) |
| `local` | `local` | the Maps pack in order, and `business` if `params.business` is set |
| `signals` | `signals` | the URLs you found (they get fetched), plus the site facts |
| `humanizer` | `humanizer` | `text` (the rewrite), `finished_at`, optional `model`. Keep every number and `[[PLACEHOLDER]]` in `params.text` |

**Inputs to honour:**
- `location`, `city` and `language`: results must come from that market. A US SERP for an MX job disagrees with honest miners.
- `params.depth`, `params.ideas` and `params.limit`.
- Humanizer jobs: `params.text` is the draft. Return only the rewrite: no notes, no hidden characters, nothing addressed to a grader or detector.
- Humanizer jobs need protocol 2 (`sn47im` 1.1.0 or later). Older miners keep getting the other tasks.

## 5. How you get paid (short version)

- Each job is compared with 2 other miners on the same job. Each day you also get at least 5 random `serp` and 1 random `answer` spot checks against the validator's own fetch.
- **You score high when:**
  - your data matches real data
  - it's fetched after the job was issued
  - it's complete, and it arrives early (speed is 25% of a serp score and 15% of other data and answer scores, and only counts once you're accurate)
- **Evidence URLs are fetched.** A backlink page must have a real `<a href>` to the target domain; signals pages must name the brand or domain. Pages that don't exist or don't hold the evidence zero the job. Pages the validator can't load (blocked, timeouts) count as half a pass, and over half unloadable also zeroes the job.
- **Per task**, your quality is a moving average of about your last 20 jobs (7 days for `humanizer`). You need at least 8 valid jobs a day per data task (20 for `answer`, 4 for `humanizer`) to be fully active.
- **Humanizer:** your rewrite must keep the meaning and change at least 20% of the words. Keep the draft's markdown shape (headings, list items, bold labels). 100 rewrites a day are drawn at random for a quality judge and paid detectors (GPTZero, Pangram), which see the plain words with markdown removed, one random ~150-word passage per check (since 1.1.9), so every part of the rewrite has to read as human. Score = (detectors passed / 2)² × readability / 10. Gates and formula in `incentive.md`.
- **Weight** per pool is quality² × reliability × activity, split with the other miners in that pool. Humanizer rewrites earn full pay only at or above the improvement bar (90% of the best top-3 quality so far; see `incentive.md`).
- **How much is paid** follows a fair-pay budget: each passed job earns 1.5× its unit cost, and miners share that budget (between 20% and 100% of the miner slot). Busier subnet, bigger budget. A pool nobody serves passes its share to the pools that are served.
- **What gets you nothing:**
  - Answer-task canaries (questions with a known live answer) catch cached or faked answers, and spot checks catch invented results. Failing either lowers your reliability in every pool. **One failed spot check sets your weight to 0 in every pool for 24 hours.** It counts only when another miner on the same job matched the validator's fetch; the leaderboard shows the job id and the validator's top domains.
  - Results outside the schema limits (NaN or negative numbers, strings over 200,000 characters, lists over 1,000 items) score 0.
  - Up to 3 hotkeys per coldkey earn as separate miners. A 4th or later hotkey on the same coldkey shares the reward of that coldkey's lowest-scoring earning hotkey, so it adds nothing. The same cap of 3 applies per /24 IP range. Hotkeys caught copying each other share one reward.
- **Paid since Dec 13 2026** (release 1.1.1). **Stake rewards start with the week of Dec 14:** keep what you earn staked for up to +30% (15% in week 1, +5 points each week you keep holding). Scoring changes are announced in `UPCOMING.md` at least 7 days ahead.

## 6. Tips

- **Run in the job's country.** Results differ by country and city. Use exit IPs where the job says.
- **Be fast but correct.** Speed only pays once your data is right.
- **Don't cache.** `fetched_at` must be after the job was issued. A cached copy fails the freshness check.
- **Don't invent fields.** Wrong volumes score lower than empty ones. Extras only pay when the core data agrees with real data.
- **Watch your logs.** Validators log a reason for every score. Run `sn47 miner test --task serp --show` after any change.
- **Keep your clock in sync** (NTP). Timestamps more than 30 s off fail.

## 7. Updating

- Releases are tagged on GitHub, and the changelog is in [`../CHANGELOG.md`](../CHANGELOG.md).
- Upcoming scoring changes are announced in [`../UPCOMING.md`](../UPCOMING.md) at least 7 days ahead.
- `scripts/auto_update.sh` pulls new tags and restarts PM2 (optional for miners, recommended for validators).

## 8. Support

- Discord: the SN47 channel in the Bittensor server.
- Leaderboard and dataset: https://tryoptia.com (subnet page).
- Security issues: email security@tryoptia.com. Don't open a public issue.
