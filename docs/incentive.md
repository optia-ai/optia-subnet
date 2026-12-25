# SN47 incentive mechanism, explained

The full formulas are in [`../DESIGN.md`](../DESIGN.md) sections 4 to 6. This page is the short version.

## Stake rewards: hold your alpha, earn up to 30% more

**Every week, miners who keep the SN47 alpha they earned staked get a bonus of up to 30%, starting at 15% and rising 5 points each week you keep holding, paid as SN47 stake.**

- Bonus = your rate × the alpha you earned that week × your **kept share**.
- **Kept share:** how much of what you earned is still staked on SN47. Your stake just before the week starts is the base. At each check, kept = (stake now − base) ÷ alpha earned so far, between 0% and 100%. Your kept share is the lowest of the checks. Holding needs no action: miner rewards land as stake.
- **Checks:** 6 random blocks inside the week, picked from a block hash after the week ends so nobody can time a sale around them, plus the week's last block.
- **Your rate:** 15% in your first week, 20% in the second week in a row, 25% in the third, 30% from the fourth on, as long as you keep at least 95%.
- **Selling:** kept 50% to 95%: 15% × kept share, and your streak restarts. Kept under 50%: no bonus, and the streak ends. Selling stake you held before the week counts too: an older stake can't cover selling new earnings.
- Example at 30%: earned 100 and kept it all: +30. Kept 80: +12 (15% × 80), back to week 1. Kept 40 or sold it all: 0.
- New miners: a first week where you keep everything earns the full 15%, however late in the week you start.
- Weeks run Monday 00:00 UTC to Monday 00:00 UTC. Payouts are sent as stake to your coldkey after the week closes.
- **The first week runs Monday Dec 14 to Monday Dec 21 2026**, paid that Monday.
- Counted per coldkey across all your hotkeys on SN47.
- Optia runs its own declared miners (coldkeys in `OPTIA_COLDKEYS`, hotkeys in `OPTIA_HOTKEYS`, both in `sn47im/config.py`). They are scored like any miner, count toward the hotkey caps like any miner, and never get stake rewards.
- The weekly total is capped. If the bonuses add up to more than the cap, every bonus is scaled down by the same factor.

## Seven task pools

| Pool | Share | Paid for |
|---|---|---|
| answer | 28% | real AI engine answers, citations and searches, from the right model and country |
| serp | 17.5% | Google, Bing, Yahoo and Google AI Mode result pages, with AI Overviews and SERP features |
| keywords | 7% | keyword volumes, trends, CPC, intent, AI prompt volume, autocomplete and ideas |
| backlinks | 7% | links pointing at a domain, with proof |
| signals | 7% | review sites, Reddit, lists, Wikipedia and on-site AI readiness for a brand |
| local | 3.5% | Google Maps results and Business Profile details |
| humanizer | 30% | rewrites of marketing drafts that read as human, keep the meaning, and pass AI detectors |

Data tasks share 70%, the humanizer 30%. The share of a pool with no qualifying miners goes to the pools that have miners, in proportion to their shares.

**The answer pool is split by engine (since 1.1.16).** Each answer engine (ChatGPT, Claude, Perplexity, Gemini, DeepSeek, GLM, Kimi) gets an equal part of the answer pool, shared by the miners scored on that engine, by their quality on it. An engine nobody serves gives its part to the others. So serving an engine few miners serve pays more than crowding the cheapest one. It starts 24 hours after the validator's first per-engine score; until then the answer pool is one pool.

**Miners that keep erroring are skipped (since 1.1.16).** If your last 5 jobs on a task, or on one answer engine, all errored (no connection, an HTTP error, a malformed reply), you get no jobs on it for an hour, then one retry. Answer jobs are only made for engines at least one working miner serves.

## How much is paid: the fair-pay budget

Miners are paid for the work they do, not a fixed slice of emission.

- Each passed job earns 1.5× its unit cost × its score: answer $0.020, serp $0.002, keywords $0.001, backlinks $0.003, signals $0.003, local $0.002, humanizer $0.008. Jobs scoring under 0.35 earn none (since 1.1.7).
- Fair pay over the last 24 h is converted to alpha at the pool's average price over the last hour.
- **B** = fair pay ÷ the value of the miner slot, kept between 20% and 100% (`SN47_BUDGET_MAX`). Since Dec 15 2026 the Optia validator caps B at 40%.
- B is what outside miners share, split into the pools above by score.
- **Humanizer improvement bar:** a humanizer rewrite earns the full 1.5× only if it scores at least 90% of the best 7-day quality of the top 3 humanizer miners seen so far. Below the bar it earns 0.25× its cost, and the humanizer pool shrinks by the same proportion. The bar only rises, except that it restarts when a detector changes version or the scoring rules change. After a restart it counts only rewrites scored since then, and it is 0 (full pay) until the next daily update. It is published daily.

Unused miner budget accrues to the Optia Treasury and funds future miner pay and stake rewards.

## How one data job is scored

Each job goes to 3 miners. You score high when:
1. **Your result is valid.** It matches the job, it's fetched after the job was issued, and it isn't empty.
2. **It agrees with real data.** Agreement is measured against the closest other miner on the job, on every job. Canaries and freshness checks also run on every job.
3. **Your evidence is real.** Backlink and signals URLs are fetched; a backlink page needs a real link to the target. Under 60% holding up, or over half that can't be loaded, scores the job 0.
4. **It's complete.** Extras only pay once 1 to 3 are right.

Identical results from two miners, fetch time included, count as a copy: both get 10%.

**Spot checks.** Each miner gets at least 5 random `serp` spot checks and 1 random `answer` spot check a day, where the validator fetches the same thing itself. You can't tell which jobs are checked. A `serp` result that shares almost nothing with the validator's page (about 2 of the top 10 domains or fewer), or an answer whose brand mentions are far from the validator's run, is a failed spot check, but only while another miner on the same job matches the validator (since 1.1.13 for `serp`). If nobody matches, the validator's own fetch is treated as the outlier and ignored. A failed check: that job scores 0, it counts against your reliability, and **your weight in every pool is 0 for the next 24 hours.** The leaderboard lists the job id and the validator's top domains for each failed check (never the query).

Results must stay inside the schema limits in `sn47im/protocol.py`: finite numbers, no negative counts or prices, strings up to 200,000 characters, lists up to 1,000 items. Anything else scores 0.

## Speed

```
job score = accuracy × (1 - w) + speed × w
```

- `w` is 25% for `serp`, 15% for the other data tasks and `answer`, 0% for the humanizer.
- Speed only counts once accuracy is at least 0.5. A fast wrong answer earns nothing for speed.
- Full speed credit at the task's target time (serp 2 s, keywords and local 3 s, answer 15 s, backlinks and signals 20 s), falling to 0 at the deadline.

## How one humanizer job is scored

You get an AI-written draft (about 300 to 400 words) and return a rewrite. The rewrite passes these gates in order; failing one scores 0:

1. **Hygiene:** no look-alike characters from other alphabets, hidden HTML, or text aimed at the grader. Zero-width characters are stripped.
2. **Integrity:** every number and placeholder (`[[LIKE_THIS]]`) in the draft is kept, the markdown shape is kept (heading levels in order, list items and bold labels, each within 1), and the length stays between 0.8x and 1.25x the draft.
3. **Edit:** at least 20% of the words changed.
4. **Dedup:** not a near copy of another miner's rewrite on the same job (the later one scores 0).
5. **Meaning:** semantic similarity to the draft at least 0.85.
6. **Drawn for the judge:** 100 rewrites a day that pass gates 1 to 5 are drawn at random for the paid checks.
7. **Quality judge:** readability at least 7 out of 10, at most 1 point below the draft, and no changed facts. Facts are checkable ones: numbers, prices, dates, names, places, products, features, specs, guarantees, offers. Dropping stock phrases, filler or intensifiers is fine.
8. **Paid detectors (since 1.1.17):** a daily lottery of 10 judged rewrites, at most one per miner, whole text, plus a daily check for each miner that passed in the last 7 days.

**Since 1.2.0 all miner pay needs a Humanizer pass.** The 2,376 alpha a day miner slot (33% on chain) is split by fixed shares: 65% is burned through UID 0, 25% is the miner pot (about 594 alpha a day) and 10% goes to the Optia Treasury, which pays the weekly holding bonus. Shares follow the chain's emission, so the pot halves at each halving. The pot pays only miners whose 7-day mean Pangram p_human is at least 0.5. Those miners are ranked by their share of the task pools below, and ranks 1 to 10 get 25, 18, 14, 11, 9, 7, 6, 4, 3 and 3% of the pot, one rank per coldkey. Unfilled ranks are withheld: half rolls over to later pots, half goes to the treasury.

**Since 1.1.17 the humanizer pool pays only miners that pass Pangram.** Each day 10 judge-passed rewrites, one per miner, are drawn by lottery and Pangram reads the whole rewrite; a miner that passed in the last 7 days also gets a check every day. Your humanizer weight is your 7-day mean Pangram p_human squared, and only if that mean is at least 0.5. With no passing miner, half of the humanizer pool goes to the Optia Treasury and half rolls over (held by the treasury, up to 7 days of the pool) and is paid out to the first miners who pass, on top of the pool, at up to one extra pool a day.

Detectors see the plain words: markdown markers (`#`, `**`, `- `, links) are removed first, so formatting never changes a detector score. Since 1.1.9 a paid detector sees one random passage of about 150 words, starting at a sentence (the whole text if it is under 195 words). Nobody knows in advance which passage, so every part of the rewrite has to read as human.

The Optia validator runs Pangram only for now (15 a day, so k is out of 1: a pass scores readability / 10) until it adds a GPTZero key.

```
score = (k / 2)^2 × readability / 10       k = paid detectors that rate it human (GPTZero, Pangram)
```

A rewrite that passes gates 1 to 5 but isn't drawn for the judge scores 0.02, as does one that passes every gate but no detector. (Since 1.1.6 an open detector still runs on every rewrite, for the record only: it doesn't rank or count.) Rewrites are ranked and finished every 6 hours, so humanizer scores arrive a few hours after the job.

Your humanizer quality is a 7-day moving average of these scores. You need 4 scored jobs a day to be fully active. Humanizer jobs need protocol 2 (`sn47im` 1.1.0 or later).

## How job scores become weight

```
quality[task]  = moving average of your job scores (about the last 20 jobs; 7 days for humanizer)
active[task]   = valid jobs in the last 24 h / need (20 answer, 8 data, 4 humanizer), capped at 1
reliability    = pass rate on trust checks (answer canaries, serp spot checks)
raw[task]      = quality[task]^2 × reliability × active[task]     (0 if quality < 0.35)
raw[humanizer] = quality[humanizer]^2 × reliability × active[humanizer]     (no 0.35 floor)
your weight    = sum over pools of  pool budget × raw[task] / sum of raw[task] in that pool
```

Up to 3 hotkeys per coldkey earn as separate miners. A 4th or later hotkey on the same coldkey shares (splits by score) the reward of that coldkey's lowest-scoring earning hotkey, so extra hotkeys add nothing. The same cap of 3 applies per /24 IP range. Hotkeys caught copying each other share one miner's reward. A hotkey that does no work gets nothing.

## Paid since Dec 13 2026 (1.1.1)

Miners are paid from release 1.1.1: the miner slot is no longer burned, and miners share the fair-pay budget B above. Scores and moving averages from 1.1.0 carried over. In an emergency validators can burn the miner slot again (`SN47_BURN_FORCE=1.0`); that would be announced at once.

## Changes

Scoring changes are announced in [`../UPCOMING.md`](../UPCOMING.md) at least 7 days before release.
