# Upcoming changes

Scoring and protocol changes are listed here at least 7 days before they ship, so miners can prepare.

## Stake rewards: hold your SN47 alpha, earn up to 30% more

**Miners are paid from tonight (Dec 13 2026, release 1.1.1). Every miner who keeps the alpha they earn staked on SN47 gets a weekly bonus of up to 30%, starting at 15% and rising 5 points each week you keep holding, paid as SN47 stake. The first stake-reward week is Mon Dec 14 to Sun Dec 20; it pays on Mon Dec 21.**

- 15% in week 1, 20% in week 2, 25% in week 3, 30% from week 4, while you keep at least 95% of what you earn.
- Kept 50% to 95%: 15% × the share you kept, and the streak restarts. Kept under 50%: no bonus, the streak ends.
- Measured per coldkey: the growth of your SN47 stake against what you earned so far, at 6 random blocks (picked after the week ends) and the week's last block. Selling older stake counts too. A new miner who keeps everything gets the full rate from day one (1.1.7).
- Details: [docs/incentive.md](docs/incentive.md#stake-rewards-hold-your-alpha-earn-up-to-30-more).

## Live now

| Since | Change | Affects |
|---|---|---|
| Dec 13 2026 (1.1.1) | **Paid.** Burn goes from 100% to fair pay: miners share a budget of 1.5× the cost of each passed job, between 20% and 100% of the miner slot. Scores and moving averages from 1.1.0 carry over. This shipped without the usual 7 days' notice | all pools |
| Week of Dec 14 2026 | Weekly stake rewards (above) | all miners |
| Dec 25 2026 (1.2.0) | **Miner slot split by shares.** 65% burned through UID 0, 25% to the top 10 miners through the Humanizer gate (7-day mean Pangram at least 0.5), 10% to the Optia Treasury for the holding bonus. See CHANGELOG.md | all miners |

## Planned

| Planned | Change | Affects |
|---|---|---|
| V1.2 | Keyword volumes also scored against clients' Search Console impressions (opt-in clients) | keywords |
| V1.2 | Canary prompts that look like ordinary buyer questions | answer |
| V1.2 | Case-aware matching for brand names that are common words | answer |
| V1.2 | Daily open dataset of answers and data results | all |
| V2 | Ranking-model task: predict which brands an AI engine will recommend; scored on live answers days later | new pool |

Also live since 1.1.0: the `humanizer` task (30%), new pool shares, speed scoring, empty pools passing their share to active pools. See CHANGELOG.md.

Nothing here is live until it appears in CHANGELOG.md with a release tag.
