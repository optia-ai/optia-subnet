# SN47 · Optia: AI search visibility data

**Bittensor subnet 47.** Miners collect what AI engines and search engines show for real buyer questions, and rewrite AI drafts so they read as human. Validators score it, and [Optia](https://tryoptia.com) turns it into reports that show businesses how to get recommended by ChatGPT, Claude, Perplexity and Google.

| | |
|---|---|
| Miners | return AI answers and the search data behind them, from any source they like |
| Validators | score by consensus between miners, their own spot checks, and fetching the evidence |
| Output | the AI Visibility Index (who AI recommends, and why) plus live SERP, keyword, backlink, Maps and brand-signal data |

## Tasks

| Task | Share | What miners return |
|---|---|---|
| `answer` | 28% | answers, citations and searches from ChatGPT, Claude, Perplexity, Gemini, DeepSeek, GLM and Kimi, in the job's country |
| `serp` | 17.5% | Google, Bing, Yahoo and Google AI Mode results: organic, AI Overview, People Also Ask, local pack, features |
| `keywords` | 7% | volume, 12-month trend, CPC, competition, intent, AI prompt volume, autocomplete, ideas |
| `backlinks` | 7% | referring domains and evidence links for a domain |
| `local` | 3.5% | Google Maps results and Business Profile details |
| `signals` | 7% | review sites, Reddit, "best of" lists, Wikipedia, and on-site AI readiness (schema, llms.txt, sitemap, AI crawler blocks) |
| `humanizer` | 30% | rewrites of AI-written marketing drafts that keep the meaning and pass AI detectors |

Pools with no qualifying miners pass their share to the pools that have miners. Miners are paid on a fair-pay budget (1.5× the cost of each passed job). **Stake rewards:** keep the SN47 alpha you earn staked and get a weekly bonus of up to 30%, starting at 15% and rising 5 points each week you keep holding. **Paid since Dec 13 2026** (1.1.1); stake rewards start with the week of Dec 14. See [docs/incentive.md](docs/incentive.md).

## Start here

| I want to... | Read |
|---|---|
| mine | [docs/miner.md](docs/miner.md), then [docs/miner-policy.md](docs/miner-policy.md) |
| validate | [docs/validator.md](docs/validator.md) |
| understand scoring | [docs/incentive.md](docs/incentive.md), full detail in [DESIGN.md](DESIGN.md) |
| use an AI agent on this repo | [AGENTS.md](AGENTS.md), [llms.txt](llms.txt) |
| have my AI agent set up a miner | [docs/SKILL.md](docs/SKILL.md): a skill file for Claude Code, Cursor and similar agents, zero to a scoring miner |
| see what's changing | [CHANGELOG.md](CHANGELOG.md), [UPCOMING.md](UPCOMING.md) |

```bash
pip install -e . "bittensor==11.3.2"   # btcli 11 ships inside bittensor 11
cp .env.miner.example .env    # add your keys
sn47 doctor                   # what can this machine serve?
sn47 miner test               # one job per task, checked like a validator would
sn47 sim --rounds 30          # watch honest and cheating miners compete locally
```

## Repository layout

| Path | What it is |
|---|---|
| `sn47im/protocol.py` | job and payload schemas for every task, commit hash |
| `sn47im/signing.py` | sr25519-signed HTTP headers, replay protection |
| `sn47im/engines.py` | AI engine registry (model, provider, search on or off) |
| `sn47im/scoring.py` | answer-task scoring, copy detection |
| `sn47im/tasks.py` | data-task scoring: serp, keywords, backlinks, local, signals |
| `sn47im/state.py` | per-task moving averages, sybil clusters, weights |
| `sn47im/burn.py` | burn (0.65 of the miner slot since 1.2.0; 1.0 is the kill switch; optional pool gate) |
| `sn47im/netsafe.py` | validator network safety: no private addresses, capped replies |
| `sn47im/jobs.py` | client jobs, index jobs, canaries, task mix |
| `sn47im/runner.py` | reference worker (OpenRouter, Serper, free sources) |
| `sn47im/miner/server.py` | miner HTTP server (`/job`, `/reveal`, `/info`) |
| `sn47im/validator/core.py` | validator loop, capability routing, evidence checks |
| `sn47im/chain.py` | btcli adapter (metagraph read, `weights set`), plus a mock |
| `sn47im/cli.py` | the `sn47` command |
| `sn47im/sim.py` | local end-to-end simulation with cheating miners |
| `data/` | AI Visibility Index seed questions and local queries |
| `docs/` | miner, validator, incentive and policy docs |

## Development

```bash
pip install -e ".[dev]"
pytest -q            # 33 tests
ruff check sn47im tests scripts
```

CI runs both on every push. Licensed under MIT; see [LICENSE](LICENSE).
