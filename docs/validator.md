# Validating on SN47 (Optia)

A validator does five things:
- hands jobs to miners and collects them with commit-reveal
- checks evidence and scores every job
- keeps per-task quality
- sets weights once per tempo
- writes the data Optia uses

The design is in [`../DESIGN.md`](../DESIGN.md).

## 1. What you need

| | Minimum | Notes |
|---|---|---|
| Machine | 4 vCPU, 8 GB RAM, 50 GB disk, no GPU | the data files grow; see [`../min_compute.yml`](../min_compute.yml) |
| Bittensor | a hotkey with a validator permit on SN47 | or run as a child hotkey of the owner validator (section 6) |
| btcli | 11.x (`pip install "bittensor==11.3.2"`, btcli ships inside it) | tested with 11.3.2; newer 11.x releases exist but are untested here |
| Keys for spot checks | `OPENROUTER_API_KEY` (answer), `SERPER_API_KEY` (serp, local) | optional: `--no-spot` runs with no API spend |

The validator signs requests and weights with its **hotkey** only. It never loads the coldkey.

## 2. Quick start

```bash
git clone <this repo> sn47 && cd sn47
python3 -m venv .venv && . .venv/bin/activate
pip install -e . "bittensor==11.3.2"
cp .env.validator.example .env
sn47 doctor
```

First run, scoring only. It never touches chain weights:

```bash
sn47 validator start --wallet YOURWALLET --hotkey default --btcli $(which btcli) --no-weights
```

Then log each weights call without sending it (`--dry-run` prints the exact btcli command), then go live:

```bash
sn47 validator start --wallet YOURWALLET --hotkey default --dry-run
sn47 validator start --wallet YOURWALLET --hotkey default
```

Keep it running with PM2 plus auto-update (recommended):

```bash
pm2 start validator.config.js
pm2 start scripts/auto_update.sh --name sn47-autoupdate --cron "*/30 * * * *" --no-autorestart
```

Or use Docker: `docker compose up -d validator`.

## 3. What happens each round

1. The validator reads the metagraph (btcli JSON), records pool TAO for the burn gate, and syncs UIDs (a new hotkey resets that UID's history).
2. It re-reads each serving miner's `GET /info` every 10 minutes, to learn which tasks and engines it serves.
3. It makes 8 jobs (`SN47_JOBS_PER_ROUND`):
   - client jobs first (from `OPTIC_JOBS_URL`)
   - then index jobs, with task frequencies from the pool shares
   - and about 5% canaries
4. For each job it sends to 3 miners that serve it, it:
   - collects commits
   - asks for reveals and checks the hashes
   - fetches up to 5 evidence URLs per miner (backlinks, signals)
   - runs its own spot check when a miner on the job is due one (about 5 `serp` and 1 `answer` check per miner a day)
   - scores
5. It updates per-task quality and writes:

| File | What it holds |
|---|---|
| `state/scores.jsonl` | every score and its reason |
| `state/answers.jsonl` | valid answer samples with extracted brand ranks |
| `state/data.jsonl` | valid data-task results with evidence checks |
| `state/weights.jsonl` | every weights call, with the budget B and pool shares |
| `state/humanizer.jsonl` | every humanizer rewrite: gate, detectors passed, meaning, readability |
| `state/public/daily.json`, `latest.json` | daily summary for the public dashboard (also written with `--no-weights`) |

6. Once per tempo (360 blocks) it computes weights and sets them through `btcli weights set`.

`sn47 leaderboard` shows pools, miners, per-task quality and the weights it would set now. `--json` prints the same data for the public leaderboard page.

The miner budget B follows fair pay: each passed job earns 1.5× its unit cost over the last 24 h, converted to alpha at the pool's 1 h average price, and B = fair pay ÷ the miner slot, kept between 20% and 100%. All validators compute the same B from the same chain data.

## 4. Configuration

Every number in `sn47im/config.py` can be overridden with an `SN47_` env var. The ones you're most likely to change:

| Variable | Default | What it does |
|---|---|---|
| `SN47_TASK_SHARES` | `answer:0.28,serp:0.175,keywords:0.07,backlinks:0.07,signals:0.07,local:0.035,humanizer:0.30` | split of the miner budget between pools |
| `SN47_TASKS_ENABLED` | all seven | turn a pool off (its jobs stop and its share goes to the other pools) |
| `SN47_JOBS_PER_ROUND` | 8 | jobs per round |
| `SN47_ROUND_INTERVAL_S` | 60 | seconds between round starts |
| `SN47_ANSWER_ENGINE_POOLS`, `SN47_ANSWER_ENGINE_SHARES` | `1`, equal over the 7 engines | split the answer pool by engine, each engine by its own quality (1.1.16); `SN47_ENGINE_POOLS_WARMUP_S` (86400) of per-engine history first |
| `SN47_FAIL_STREAK`, `SN47_FAIL_COOLDOWN_S` | `5`, `3600` | a miner whose last 5 jobs on a task or answer engine all errored gets none there for an hour (1.1.16) |
| `SN47_ROUNDS_IN_FLIGHT` | 3 | rounds that may run at once, so a slow miner holds up only its own round (1 = one after another, the pre-1.1.12 loop) |
| `SN47_BUDGET_MAX` | 1.0 | ceiling on B, the share of the miner slot outside miners get (the Optia validator runs 0.40) |
| `SN47_SPOT_PER_MINER_DAY` | `serp:5,answer:1` | random spot checks each miner gets per UTC day. Other tasks are checked by agreement, canaries and freshness |
| `SN47_STRIKE_ZERO_S` | 86400 | a failed spot check zeroes that miner's weight for this long |
| `SN47_COST_CAP_USD_DAY` | 10 | hard cap on paid calls per UTC day (spot checks, detectors, judge, daily bench). Past it they are skipped and logged |
| `SN47_BURN_MIN` / `SN47_BURN_FORCE` | 0 / 0.65 | burn floor / exact burn of the miner slot to UID 0. 0.65 since 1.2.0 (0 from 1.1.1); 1.0 is the kill switch (everything burns). `-1` hands it to the pool gate |
| `SN47_MIN_VALIDATOR_STAKE` | 0 | what miners require from validators |
| `OPTIC_JOBS_URL`, `OPTIC_JOBS_TOKEN` | unset | Optia client job queue |
| `SN47_ENGINES` | all | answer engines to issue |
| `SN47_MAX_RESPONSE_BYTES` | 8000000 | larger miner replies are cut off and score 0 |
| `OPTIA_DETECTOR_URL`, `OPTIA_DETECTOR_HOTKEY` | unset | Optia detector proxy and its public hotkey. Requests are signed by your validator hotkey (btauth/1); only validators with a permit are served. Without it humanizer jobs are not sent |
| `SN47_HUMANIZER_BAR_FRACTION`, `SN47_HUMANIZER_BELOW_BAR_MULT` | 0.90, 0.25 | improvement bar: full fair pay only at or above 0.90 x the best top-3 humanizer quality so far; below it 0.25x cost. All validators must use the same values |
| `SN47_HUMANIZER_PAID_WINDOW_WORDS` | `0` | paid detectors see the whole rewrite (1.1.17); a number = a random passage this long, starting at a sentence |
| `SN47_MINER_PAY_SLOT_SHARE`, `SN47_PAY_GATE_HUMANIZER`, `SN47_PAY_TOP_CURVE`, `SN47_PAY_TOP_PER_COLDKEY` | `0.25`, `1`, `0.25,0.18,0.14,0.11,0.09,0.07,0.06,0.04,0.03,0.03`, `1` | 1.2.0: the miner pot as a share of the miner slot (the treasury gets what burn and pot leave, 10%), the Humanizer gate on all pay, the top-10 curve and ranks per coldkey; pot `0` = the 1.1.x pools |
| `SN47_HUMANIZER_PASS_ONLY`, `SN47_HUMANIZER_PASS_MEAN`, `SN47_HUMANIZER_PAY_DETECTOR` | `1`, `0.5`, `pangram` | the humanizer pool pays only miners whose 7-day mean reading on the pay detector passes (1.1.17) |
| `SN47_HUMANIZER_CARRY_SHARE`, `SN47_HUMANIZER_CARRY_MAX_DAYS`, `SN47_HUMANIZER_CARRY_PAYOUT` | `0.5`, `7`, `1` | with no passer: share of the pool that rolls over (rest to the treasury), the most days of pool kept, and extra pools a day paid out once someone passes |
| `SN47_HUMANIZER_JUDGE_TOP_DAY`, `SN47_HUMANIZER_PAID_TOP_DAY` | `100`, `gptzero:25,pangram:10` | how many rewrites a day are drawn for the judge, and the daily lottery size per paid detector (one per miner a day, since 1.1.17; follow-ups for recent passers come on top) |
| `SN47_HUMANIZER_PAY_PER_MINER_DAY` | `20` | rewrites per miner per UTC day that count toward the humanizer pool's pay factor |
| `SN47_HUMANIZER_OPEN_SCORED` | `0` | `1` lets the open detector rank and count again (off since 1.1.6: it scored markdown, not writing) |
| `SN47_JUDGE`, `ANTHROPIC_API_KEY` | `proxy` | `anthropic` runs the quality judge directly on Claude Haiku 5.5 instead of through the proxy |
| `OPTIA_HUMANIZE_URL`, `OPTIA_HUMANIZE_TOKEN` | unset | Optia draft excerpts for humanizer jobs. Without it the validator uses `data/humanizer_seed.jsonl` |
| `SN47_HUMANIZER_MAX_SCORED_DAY` | 500 | cap on scored humanizer jobs a day (detector cost), paced across the UTC day |
| `SN47_HUMANIZER_PACE_BURST` | 40 | how far ahead of the even pace the humanizer budget may run |

**All validators must run the same shares and burn policy.** Weights that differ from consensus lose you vtrust. Only change them when a release changes them.

## 5. Costs

| Item | Cost |
|---|---|
Per day at the defaults, with 80 serving miners. Every paid call goes through one meter with a hard cap of $10 a day (`state/costs.json`).

| Item | Volume | Cost a day |
|---|---|---|
| `serp` spot checks (Serper, $0.001) | about 2 per miner (each check covers the 3 miners on its job): 170 | $0.17 |
| `answer` spot checks (OpenRouter, about $0.02) | about 0.55 per miner: 45 | $0.90 |
| Canary checks, only when every miner missed | at most 20 | up to $0.40 |
| Open detector and bge-m3 (CPU on the proxy) | every humanizer rewrite, up to 500 | $0 |
| Quality judge (Claude Haiku 5.5, about $0.0005) | 100 rewrites a day, drawn at random | $0.05 |
| GPTZero ($0.15 per 1,000 words) | the top 25 rewrites, about 350 words | $1.31 |
| Pangram ($0.05 per 100 words) | the top 5 rewrites | $0.88 |
| Daily benchmark (15 texts, open detector + GPTZero) | about 9,000 words | about $1.45 |
| **Daily total** | | **about $5.20** |
| Weekly benchmark (20 texts, 6 detectors + Binoculars at $1.35 per 1,000 words together), own $30 cap | 12,000 words (18,000 with the raw-draft baseline every 4th week) | $16 a week ($24 in a baseline week), about $2.60 a day |
| **All in** | | **about $7.80 a day** |

Spot-check cost grows with the miner count: about $1.0 a day per 80 miners. Evidence fetches are free (plain HTTP), and the chain costs nothing (weights only, signed by the hotkey). `--no-spot` runs with no spot-check spend.

Disk: `answers.jsonl` and `data.jsonl` grow by a few hundred MB a day at the defaults. Rotate or ship them off the machine.

## 6. Child hotkeys (outside validators)

Validators that don't want to run the stack can delegate. The owner validator sets them as a child hotkey:

```bash
btcli stake child set --netuid 47 ...
```

Validators who run their own copy should use the same release, and should keep `scripts/auto_update.sh` on so scoring changes land on all validators at once.

## 7. Safety checklist

- [ ] Keep the hotkey on the validator machine and the coldkey somewhere else.
- [ ] First 24 h on `--no-weights`. Compare `sn47 leaderboard` with expectations.
- [ ] Then `--dry-run`, and read one logged btcli command in `state/weights.jsonl`.
- [ ] Only then go live, and stop any older weights timer first (two setters hit the rate limit).
- [ ] Keep `state/` on a disk that survives restarts. It holds the quality history.
- [ ] Watch `state/weights.jsonl` for `ok: false`. A validator that sets no weights for ActivityCutoff blocks (5,000 on SN47, about 17 h) loses its standing.
- [ ] The validator never sends jobs to, or fetches evidence from, private, loopback or link-local addresses. Keep it that way on a machine that runs other services.

## 8. Product data for Optia

- **`answers.jsonl`** is the AI Visibility Index. It replaces DataForSEO LLM Mentions.
- **`data.jsonl`** replaces DataForSEO SERP, keyword, backlink and Maps calls. Its `serp` archive also yields historical SERPs, ranked keywords, competitors and traffic estimates.

The owner validator serves these to Optia. Other validators may keep or delete them. They hold public web data only.
