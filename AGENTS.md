# AGENTS.md: notes for AI coding agents working on SN47

You are helping someone mine or validate on Bittensor subnet 47 (Optia). Read this first.

## What this repo is
- `sn47im/`: the whole incentive mechanism. Python 3.10+, pydantic, fastapi, httpx.
- Wire format: `sn47im/protocol.py`. One `Job` in, one `Payload` out, with one result model per task (`answer`, `serp`, `keywords`, `backlinks`, `local`, `signals`, `humanizer`). Humanizer scoring: `sn47im/humanizer.py`.
- Miner server: `sn47im/miner/server.py`. You normally only replace the worker: any object with `tasks`, `engines`, `serp_engines`, `locations` and `async run(job) -> Payload`. Start from `sn47im/runner.py` (`ApiWorker`).
- Scoring: `sn47im/scoring.py` (answer) and `sn47im/tasks.py` (data tasks). Weights: `sn47im/state.py`.
- Design and formulas: `DESIGN.md`. Miner guide: `docs/miner.md`. Policy: `docs/miner-policy.md`.

## Commands
- `pip install -e ".[dev]"` then `pytest -q` (all tests must pass)
- `sn47 doctor`, `sn47 miner test --show`, `sn47 sim --rounds 30`

## Rules for agents
- Never print, log, commit or paste API keys, mnemonics or coldkey files. Keys live in `.env` (git-ignored).
- The miner and validator load the HOTKEY only. Don't add code that loads a coldkey.
- Don't add code that fakes, caches or replays results, or routes answer jobs to a different model: it breaks `docs/miner-policy.md` and scores 0 anyway.
- Respect each source's terms of service and rate limits; prefer official APIs.
- Keep `fetched_at` honest (time of the real fetch for this job).
- A wire-format change must bump `PROTOCOL_VERSION` and be listed in CHANGELOG.md.
