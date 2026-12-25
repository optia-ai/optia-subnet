# Changelog

Versions follow `MAJOR.MINOR.PATCH`. A change to the wire protocol bumps `PROTOCOL_VERSION` in `sn47im/__init__.py`; validators stop sending jobs to miners below it.

## 1.2.0 (Dec 25 2026, 65/25/10 split, Humanizer gate, top 10)

Validators: update and restart. Miners: pay now needs a Humanizer pass (see below).

The on-chain split is unchanged: miner 33%, validator 41%, owner 26%. Inside the 33% miner slot (2,376 alpha a day):

- **65% burned.** 65% of the miner slot goes to UID 0, which the chain burns (about 1,544 alpha a day, 21.5% of all SN47 emission). `SN47_BURN_FORCE` (default `0.65`).
- **25% to miners.** A quarter of the miner slot is the miner pot (about 594 alpha a day), no longer the fair-pay budget B. It is a share, not an alpha amount, so it follows the chain's emission and halves at each halving. `SN47_MINER_PAY_SLOT_SHARE` (default `0.25`; `0` brings back the 1.1.x pools).
- **10% to the holding bonus.** The remaining 10% (about 238 alpha a day) goes to the Optia Treasury, which pays the weekly holding bonus.
- **Humanizer gate on all pay.** Only miners whose 7-day mean Pangram p_human is at least 0.5 are paid at all, for any task. The Pangram lottery and the daily checks for recent passers are as in 1.1.17.
- **Top 10, fixed curve.** Miners through the gate are ranked by their share of the task pools (data and Humanizer, answer split by engine as before). Ranks 1 to 10 get 25, 18, 14, 11, 9, 7, 6, 4, 3 and 3% of the pot. One rank per coldkey.
- **Unfilled ranks.** Their share is withheld: half rolls over to later pots (paid to the ranked miners by the same curve, at up to one extra pot a day, kept at most 7 days of the pot), half goes to the Optia Treasury.
- **Detector outage.** From Dec 18 07:04 UTC to the 1.2.0 release our Pangram account was out of credit (HTTP 402), so no rewrite got a reading and nobody could pass. That was our fault, not the miners'. Now, if no miner gets any pay-detector reading for 48 h, the gate opens and the top 10 are paid on the task pools alone until readings return (`SN47_PAY_GATE_OUTAGE_H`, `0` = never open). A draw whose detector gave no reading no longer uses up the miner's daily lottery slot, and the validator logs it.
- **Holding bonus.** Unchanged: 15% rising to 30% of what you earned and kept, capped at 30% of the treasury's weekly inflow. The treasury's inflow is the 10% share plus its part of unfilled ranks.

## 1.1.17 (Dec 18 2026, pass-only humanizer pay)

Validators: update, set `SN47_HUMANIZER_PAID_TOP_DAY=pangram:10`, restart. Miners: the humanizer pool now pays only rewrites that beat Pangram.

- **Daily Pangram lottery.** Each day 10 judge-passed rewrites are drawn, at most one per miner, and Pangram reads the whole rewrite (no more 150-word passages). A miner that passed Pangram in the last 7 days gets a check every day on top of the 10. About $1.75 a day plus follow-ups.
- **Pass-only pay.** A miner's humanizer weight is its 7-day mean Pangram p_human squared, and only when that mean is at least 0.5. Before, every miner past the gates shared the pool at the 0.02 floor though no rewrite passed Pangram.
- **Rollover.** With no passing miner the humanizer pool is held back instead of spread over the other pools: half goes to the Optia Treasury, half is owed as a rollover (held by the treasury, capped at 7 days of the pool) and paid out to the first passers on top of the pool, at up to one extra pool a day.
- The public feed adds `miners_share` (what outside miners actually get) and `humanizer_carry`.

## 1.1.16 (Dec 18 2026, answer engines)

Validators: update and restart. Miners: serving more answer engines now pays (see below).

Since Dec 17 nearly all miners answered only Perplexity and Claude. The validator still spread answer jobs over all 7 engines, so jobs for Gemini, DeepSeek, GLM and Kimi went only to two offline miners and ChatGPT jobs to three miners that errored on every one. About half of all answer jobs paid nobody.

- **Answer pool split by engine.** Each of the 7 engines gets an equal part of the answer pool, shared by the miners scored on it, by their quality on that engine (a per-engine EMA, seeded with the miner's answer quality). An engine nobody is scored on gives its part to the others. Before, pay inside the answer pool did not depend on which engines a miner served, so serving only the cheapest engine paid best. Starts 24 h after the first per-engine score (`SN47_ENGINE_POOLS_WARMUP_S`); until then, one answer pool as before.
- **Erroring miners skipped.** A miner whose last 5 jobs on a task or answer engine all errored (connection, HTTP error, malformed reply, engine not served) gets no jobs there for an hour, then one retry. Scored misses (failed spot checks, low scores) don't count.
- **Answer jobs only for served engines.** Index and canary answer jobs go only to engines at least one working miner serves; client jobs keep their engine.

## 1.1.15 (Dec 18 2026, paid detector draw)

Validators: update and restart. Miners need nothing. From a miner report (thank you to the reporter).

- Paid detectors: the judged rewrites that get a paid check are now a random draw, one per miner before any miner gets a second, with miners in random order. From 1.1.6 to 1.1.14 they went to the highest readability first, so rewrites the judge rated 8.0 never got a Pangram check while 8.5 and 9.0 rewrites took every slot. Readability still counts in the score (`(k / n)^2 x readability / 10`); it no longer decides who gets checked. Same number of checks a day, same cost.

## 1.1.14 (Dec 16 2026, job selection and Pangram bench)

Validators: update and restart. Miners need nothing. Job selection fix from a miner report (thank you to the reporter).

- Job selection: the non-explore slots of a job are weighted by 0.1 + the miner's quality on that job's task. Before, the answer score was used for every task, so miners without the answer task got far fewer serp, keywords, backlinks, local, signals and humanizer jobs, and an answer score that had stopped updating still lifted a miner on every task. Specialising now works as the docs say.
- `sn47 bench humanizer --pangram` ranks humanizer miners by their mean Pangram reading over 7 days (the validator's daily paid checks, no extra cost), then by 7-day quality, and benches the top 3 on their own, 7 texts each: 21 Pangram checks, about $3.70 a run, about the same as before. `best_miner` is the top-ranked miner; `miner_2` and `miner_3` are published beside it.

## 1.1.13 (Dec 16 2026, serp spot checks)

Validators: update and restart. Miners need nothing. Fixes from a private miner report (thank you to the reporter).

- A `serp` spot fail now needs another miner on the same job (not a copier) to match the validator's fetch, as on `answer` jobs. If no miner matches, the validator's own fetch is the outlier (a search provider glitch) and is ignored for that job: no strike, no reliability hit, and it does not count in scoring.
- The two serp spot checks that every miner failed (Dec 15 11:46 UTC and Dec 16 00:53 UTC, six independent miners) were the validator's fetch. Their 24 h strikes are lifted and the reliability step they took is given back when the validator starts.
- A failed spot check records the validator's top domains. The leaderboard feed lists, per miner, the job id and those domains for its failed checks in the last 24 h, never the query.

## 1.1.12 (Dec 15 2026, validator throughput)

Validators: update and restart. Miners need nothing.

- Rounds overlap: a new round starts every `ROUND_INTERVAL_S` (60 s), with up to `ROUNDS_IN_FLIGHT` (3) running at once. Before, each round waited for its slowest miner (up to the 180 s job deadline) and the next round waited for it, so a few slow miners, or a slow detector proxy, cut the number of jobs per hour by more than half.
- The chain read (`btcli subnets metagraph`, about 15 s) runs in a thread, so it no longer stalls jobs in flight. The humanizer 6-hour batch runs without stopping other rounds.
- `SN47_ROUNDS_IN_FLIGHT=1` restores the old one-after-another loop.
- The Optia validator also caps B at 40% (`SN47_BUDGET_MAX=0.40`), about 85% of its Dec 15 level.

## 1.1.11 (Dec 15 2026, humanizer pay)

Validators: update and restart. Miners need nothing. Fixes from a private miner report (thank you to the reporter).

- Humanizer scores recorded before the Optia validator ran the 1.1.6 rules (before Dec 14 2026 20:26:21 UTC) are capped at the floor (0.02) when the state loads. They were scored with the open detector counting and still lifted one miner's 7-day quality and its share of the humanizer pool.
- Improvement bar: a scoring-rules change now restarts the bar, like a detector version change. After any restart the bar counts only rewrites scored since then (`since`, published), so old scores cannot lift it again. It is 0 (full pay) until the next daily update.
- Effect on the live validator: the bar had ratcheted to 0.0253, above the floor, so every passing rewrite was paid 0.25x and the humanizer pool had shrunk to 1/6. The first humanizer batch after the restart resets it; the pool recovers over 24 hours as the 0.25x batches leave the ledger.

## 1.1.10 (Dec 14 2026, benchmark only)

Nobody needs to restart: only `sn47 bench humanizer` changed.

- The benchmark computes embeddings before any paid detector call, so a slow or failed embedding step costs nothing. Proxy embeddings go 4 texts per call with a 300 s timeout (20 long texts in one call timed out on CPU).

## 1.1.9 (Dec 14 2026, validator cost)

Validators: update and restart. Miners need nothing.

- Paid detectors see one random passage of about 150 words, starting at a sentence, instead of the whole rewrite (`HUMANIZER_PAID_WINDOW_WORDS`, 0 = whole). Pangram bills by the word: about $0.08 a check instead of $0.20. The passage is picked when the check runs, so every part of a rewrite still has to read as human. The benchmark keeps scoring whole texts.

## 1.1.8 (Dec 14 2026, benchmark and public feed)

Validators: update and restart (includes 1.1.6 and 1.1.7). Miners need nothing.

- `sn47 bench humanizer --pangram`: 20 fresh texts, the best humanizer miner, Pangram as the only detector (about $3.50 a run; `--baseline` also scores the raw drafts, about $7). Labelled "self-run, Pangram-only bypass (not HumanizerBench-comparable)" and `comparable: false`. Billed to the proxy's weekly bench cap. Embeddings come from the proxy's bge-m3 when OPENAI_API_KEY is not set.
- The public feed's `humanizer_bench` carries the run's own label, `comparable`, its detectors and the bypass per system.

## 1.1.7 (Dec 14 2026, validator and stake rewards)

Validators: update and restart (includes 1.1.6). Miners need nothing. Fixes from a private miner report (thank you to the reporter).

- Keywords: volume, AI volume and CPC are compared only where both miners report them. A missing number costs completeness only, so one unconfirmed number (real or invented) no longer zeroes the other miners on the job. Fixes a side effect of 1.1.5.
- Local: the business field is scored only when the job names a business (`params.business`). Sending one nobody asked for no longer helps its sender or lowers the others.
- Fair pay: a passed job adds 1.5x its unit cost x its score to the budget, and jobs scoring under QUALITY_FLOOR (0.35) add nothing. Weak jobs no longer raise B as much as good ones.
- Humanizer: at most `HUMANIZER_PAY_PER_MINER_DAY` (20) rewrites per miner per UTC day count toward the pool's pay factor, so volume alone doesn't decide how far the pool shrinks.
- Stake rewards: bonus = rate x earned x kept share, where kept share = (stake now - stake before the week) / alpha earned so far, lowest over 6 random blocks plus the week's last block. A new miner who keeps everything gets the full rate. Strict tiers: at least 95% kept keeps the streak; 50% to 95% pays 15% x kept and restarts it; under 50% pays nothing. Selling older stake counts too, and a sale in the last hour of the week is caught by the last-block check.

## 1.1.6 (Dec 14 2026, validator and detector proxy)

Validators: update and restart. The detector proxy updates too (new judge prompt). Miners need nothing, but should keep the draft's markdown shape. Fixes from a private miner report (thank you to the reporter).

- Detectors see plain words: markdown markers (`#`, `**`, `- `, links, quotes, code) are removed before every detector call. The open detector (`raid`) scored the markers, not the writing: AI drafts went from 0.01 to 0.99 human with the markers removed, and the Gettysburg Address from 0.94 to 0.08 with two `##` lines added.
- On plain text that detector calls nearly every AI draft human, so it no longer ranks or counts (`HUMANIZER_OPEN_SCORED=0`; it is still recorded). The 100 judge slots a day are drawn at random from rewrites that pass gates 1 to 5. `score = (k / 2)^2 x readability / 10` over GPTZero and Pangram.
- Paid detectors go to the judged rewrites with the best readability first.
- Integrity keeps the markdown shape: heading levels in order, list items and bold labels, each within 1. Changing `##` to `#` or stripping the markup no longer passes.
- Judge: it lists each difference and flags the ones that change a checkable fact (numbers, prices, dates, names, places, products, features, specs, guarantees, offers); the flags are the count. Dropped stock phrases, filler and intensifiers no longer count. On 16 reference rewrites, 1 failed (was 11); 8 of 8 planted fact swaps were still caught.
- Reference miner prompt: keep the markdown format (headings, list items, bold labels).

## 1.1.5 (Dec 14 2026, validator only)

Validators: update and restart. Miners need nothing (protocol unchanged). Fixes from a private miner report (thank you, UID 229).

- Backlinks evidence needs a real `<a href>` to the target domain or a subdomain; a page that only mentions the domain no longer passes. Signals keep the text match (mentions are what that task measures).
- Evidence pages the validator can't check (403, 429, 5xx, timeouts) are retried once with a browser user agent, then count as half a pass. Over 50% unchecked in a miner's sample scores the job 0 ("evidence unverifiable").
- SERP AI overview: only miners that checked for one vote. `ai_overview: null` means "not checked" and scores neutral (0.6); `{"present": false}` means "checked, none shown". A tie is neutral.
- Keywords: volume, AI volume and CPC are compared only with peers that report them, so real numbers no longer lose to empty ones. Numbers count toward completeness only once another miner or the reference confirms them.
- Humanizer: the daily scoring budget is paced across the UTC day (share of the day gone x 500, plus 40), so it no longer runs out in the first hours. The day's count survives a restart.

## 1.1.4+proxy (detector proxy only)

Proxy operators: pull and restart `sn47-proxy`. Validators and miners need nothing.

- The proxy's quality judge can run through OpenRouter (`OpenRouterJudge`, same Claude Haiku 5.5 model, prompt and JSON schema) when `OPENROUTER_API_KEY` is set and `ANTHROPIC_API_KEY` is not. Without any judge, rewrites that passed the edit gates were dropped before the paid detectors ran.

## 1.1.4 (Dec 14 2026, validator only)

Validators: update and restart. Miners need nothing (protocol unchanged).

- Index and local jobs now rotate least-recently-asked first (`Scheduler` in `sn47im/jobs.py`, state in `state/schedule.json`). Every prompt and engine pair is re-checked at an even cadence, so answers form a clean time series. Client jobs still go first.
- Each record in `answers.jsonl`, `data.jsonl` and `scores.jsonl` carries a `sched_key` (task|country|language|prompt|engine) for week-over-week tracking. Never sent to miners.

## 1.1.3 (Dec 14 2026, data only)

No code change. Validators pick up the new prompts on restart; miners need nothing.

- data/index_prompts.jsonl: 36 to 515 buyer questions across 30+ industries in US, MX, CO, BR, GB, CA and ES, each with 3 to 7 competing brands (generated with scripts/expand_index.py, deduped, domains checked).
- data/local_prompts.jsonl: 12 to 138 Maps queries across 12 US and 8 MX cities.

## 1.1.2 (Dec 13 2026, docs only)

No code change; nothing for miners or validators to update.

- New `docs/SKILL.md`: a skill file an AI agent (Claude Code, Cursor and similar) can follow to set up, register, run and verify a miner. Linked from README, docs/miner.md and llms.txt.
- docs/miner.md: btcli examples use `--wallet-name` and `--hotkey`.
- docs/incentive.md: Optia's own declared miners are scored like any miner, count toward the hotkey caps, and get no stake rewards.
- docs/miner-policy.md: hotkey farm rule matches 1.1.1 (up to 3 per coldkey and per /24 earn separately).

## 1.1.1 (Dec 13 2026, paid)

`PROTOCOL_VERSION` stays 2. No change for miners to make.

- **Miners are paid.** `SN47_BURN_FORCE` defaults to 0 (was 1.0): the miner slot is no longer burned, and miners share the fair-pay budget B (1.5× the cost of each passed job, 20% to 100% of the slot). Unused budget: see docs/incentive.md. Scores and moving averages from 1.1.0 carry over.
- **Stake rewards start with the week of Dec 14 2026:** keep the alpha you earn staked for a weekly bonus of up to 30%, starting at 15% and rising 5 points each week you keep holding (replaces the flat up-to-50% planned in 1.1.0). A week whose lowest stake is under half of the previous week's restarts at 15%. Streaks persist in `state/stake_rewards/streaks.json`. Paid as SN47 stake each Monday.
- This step shipped the same day it was announced, without the usual 7 days' notice.
- `SN47_BURN_FORCE=1.0` stays the kill switch.
- **Hotkey cap:** up to 3 hotkeys per coldkey earn as separate miners (`SN47_MAX_HOTKEYS_PER_COLDKEY`); a 4th or later shares the reward of that coldkey's lowest-scoring earning hotkey. The same cap of 3 applies per /24 (`SN47_MAX_HOTKEYS_PER_NET24`), replacing "one reward per coldkey or /24". Copying hotkeys still share one reward.
- **Humanizer improvement bar:** full fair pay (1.5× cost) only for rewrites scoring at least 90% of the best 7-day top-3 humanizer quality seen so far; below it, 0.25× cost, and the humanizer pool shrinks by the same proportion. The bar only rises, except that a detector version change resets it. Published daily (`humanizer_bar`, `humanizer_pay_factor` in the public feed). Knobs: `SN47_HUMANIZER_BAR_FRACTION`, `SN47_HUMANIZER_BELOW_BAR_MULT`.
- Humanizer pool weights are now quality² (was quality), like the data pools, so beating peers pays more.
- Stake rewards have a weekly cap (`SN47_STAKE_REWARD_INFLOW_CAP`, default 0.30); when it binds, every bonus scales down by the same factor.
- The detector proxy's `/detect` reply now includes each detector's version.
- Fixed: `sn47 stake-rewards` and `sn47 bench humanizer` now pass their own options (`--week`, `--date`, `--n`) through unchanged.
- The validator warns when it runs paid with no unused-budget address pinned.
- Fixed: `sn47 miner start` under systemd or PM2 without an activated venv now finds the venv's btcli, so the validator allowlist loads instead of refusing every job (403).
- Fixed: in `.env`, an empty line such as `SERPER_API_KEY=` (as in the examples) no longer hides a value appended further down.
- `OPTIA_COLDKEYS`: Optia's declared miner coldkeys, scored like any miner and excluded from stake rewards (with `OPTIA_HOTKEYS`).

## 1.1.0 (Dec 13 2026, scored only)

`PROTOCOL_VERSION` 2. The change is additive: protocol-1 miners keep getting every task except `humanizer`. Burn stays 100% (`SN47_BURN_FORCE=1.0`) until the paid step announced in UPCOMING.md.

**New task: `humanizer` (30%)**
- Miners rewrite an AI-written marketing draft (about 300 to 400 words) so it reads as human.
- Gates in order: hygiene, integrity, at least 20% edited, dedup, meaning (bge-m3 similarity at least 0.85), an open AI detector on CPU. Every 6 hours the passing rewrites are ranked by the open detector: the day's top 100 get a quality judge (readability at least 7, no factual changes), the top 25 GPTZero and the top 5 Pangram.
- Score = (detectors passed / 3)² × readability / 10, with a 0.02 floor (also for rewrites outside the day's top 100). Quality is a 7-day moving average; 4 scored jobs a day for full activity.
- Validators need the Optia detector proxy (`OPTIA_DETECTOR_URL`, `OPTIA_DETECTOR_HOTKEY`; requests signed by the validator hotkey); without it they send no humanizer jobs.
- New `sn47im/proxy`: the detector proxy (`/detect`, `/embed`, `/judge`, btauth/1, validators only, cached by text hash so every validator gets identical scores).
- Reference worker rewrites through OpenRouter (`SN47_HUMANIZER_MODEL`).

**Pools and pay**
- Shares: answer 28%, serp 17.5%, keywords 7%, backlinks 7%, signals 7%, local 3.5%, humanizer 30% (data 70 / humanizer 30).
- Fair-pay budget B: each passed job earns 1.5× its unit cost, converted to alpha at the pool's 1 h average price. B = fair pay ÷ miner slot, kept between 20% and 100%. Outside miners share B by score. Unused budget: see docs/incentive.md.
- A pool with no qualifying miners passes its share to the pools that have miners (it used to burn).

**Spot checks and cost**
- Spot checks are a per-miner daily floor instead of 15% of jobs: at least 5 random `serp` and 1 random `answer` check per miner a day (`SN47_SPOT_PER_MINER_DAY`). Other tasks rely on agreement, canaries and freshness on every job. Canaries are re-run by the validator only when every miner missed.
- A failed spot check (serp, or an answer far from the validator's run while another miner matches it) zeroes that miner's weight in every pool for 24 h.
- Hard cost cap of $10 a day on the validator's paid calls (`SN47_COST_CAP_USD_DAY`, `state/costs.json`); past it they are skipped and logged.
- `sn47 bench humanizer` runs daily (15 texts, open detector + GPTZero) or `--weekly` (20 texts, HumanizerBench's 6 detectors + Binoculars).

**Speed**
- Job score = accuracy × (1 − w) + speed × w. w is 25% serp, 15% other data and answer, 0% humanizer. Speed counts only once accuracy is at least 0.5. Per-task target times.

**Stake rewards**
- Weekly bonus of up to 50% of the alpha a miner earned, scaled by the lowest SN47 stake its coldkey held at 6 random blocks in the week. `sn47 stake-rewards` computes it (read-only) and writes the payout list.

**Tools**
- `sn47 bench humanizer`: self-run benchmark on the HumanizerBench method (best miner and top-3 ensemble).
- Validator writes `state/humanizer.jsonl` and a public summary `state/public/daily.json` (also in `--no-weights` shadow mode).
- `sn47 sim --budget` prints B and the weights at several volumes.
- Miner start logs the stake-rewards line.

## 1.0.1 (first public release, Dec 2026)

Release review before go-live. `PROTOCOL_VERSION` stays 1: the wire format is unchanged, only validation is stricter.

**Launch policy**
- Burn defaults to 100% (`SN47_BURN_FORCE=1.0`): miners are scored and ranked, not paid. The pool gate is opt-in with `SN47_BURN_FORCE=-1`. Paid steps will come in tagged releases, announced in UPCOMING.md first.
- The validator burns to the UID of the owner hotkey named in the metagraph, and sets no weights if that hotkey is not registered.

**Validator safety**
- Schema limits on every miner result: finite numbers only, no negative counts or prices, strings up to 200,000 characters, lists up to 1,000 items. A negative keyword volume used to crash the whole round (so no weights were set), and a NaN timestamp passed every freshness check.
- One failing job no longer stops a round; weights are set at the end of every round, and a failed btcli call is retried after 25 blocks.
- Miner replies are read with a size cap (8 MB) and a total time limit.
- No jobs to, and no evidence fetches from, private, loopback or link-local addresses; evidence redirects are checked hop by hop.
- `btcli weights set` is called without `--raw-u16` and `--dry-run` (both unverified on btcli 11). Weights go as fractions; the burn-only call is exactly `--uids 0 --weights 1`. The validator's `--dry-run` now logs the command instead of running btcli.

**Scoring**
- Sybil clusters split their cap in proportion to each member's score. Before, an idle hotkey declaring an axon IP in a working miner's /24 took half of its reward.
- `serp` spot checks: a result that barely overlaps the validator's own fetch scores 0, leaves the consensus and counts against reliability. This stops rings that invent the same data with different timestamps.
- `keywords` spot checks no longer score honest volumes 0 when the validator's reference has no volume.
- NaN-safe clamping everywhere a score is bounded.

**Miners**
- New answer engine `gemini` (google/gemini-3.8-flash), matching Optia's engines.
- Reference worker sends the same OpenRouter request as Optia's live scans: one search per answer, native search for ChatGPT and Claude, the web plugin for Gemini, low reasoning effort for ChatGPT and Gemini. It also reads answers returned as content parts.
- The validator allowlist refresh (a btcli call) no longer blocks the miner's event loop.

**Repo**
- `bittensor==11.3.2` pinned in Docker and docs, `bittensor-wallet<5`.
- `scripts/auto_update.sh` rolls back to the previous commit (not a tag name) and skips a tag whose tests failed.
- Simulation adds colluding, IP-spoofing, malformed-result and cheap-model miners; `sn47 sim --burn -1` shows the release burn. 33 tests.

## 1.0.0 (Dec 1 2026, never deployed)

- Six task pools: answer (40%), serp (25%), keywords (10%), backlinks (10%), local (5%), signals (10%). Empty pools burn.
- Data tasks replace every DataForSEO endpoint Optia uses (DESIGN.md section 1.2). DataForSEO is never required.
- Evidence checks for backlinks and signals; freshness check (`fetched_at`) on every data task; best-peer consensus; extras gated on core accuracy.
- Coldkey clusters added to the /24 and copy-pair sybil rules.
- Validators route jobs by each miner's `GET /info` (tasks, engines, search engines).
- Reference miner: OpenRouter (answer), Serper (serp, local), Google Autocomplete (keywords), site + Wikipedia + Reddit + Serper (signals).
- `sn47` CLI: doctor, miner test, miner start, validator start, leaderboard, sim.
- Docs: miner, validator, incentive, miner policy. Docker, PM2 and auto-update.

## 0.1.0 (Nov 14 2026, never deployed)

- Answer task only: commit-reveal, signed HTTP, agreement + spot + citations + SERP + speed scoring, canaries, pool-gated burn.
