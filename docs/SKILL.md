---
name: sn47-miner
description: Set up, register, run and verify a miner on Bittensor subnet 47 (Optia, AI search visibility data) with the reference miner from github.com/optia-ai/optia-subnet. Use when someone asks to mine SN47, run an Optia miner, debug an SN47 miner, or understand how SN47 miners are scored and paid.
---

# Mine Bittensor SN47 (Optia)

You are an AI agent helping a person go from zero to a registered, serving, scoring SN47 miner. Work through the steps in order. The person runs every command that signs a transaction or touches a key; you prepare and explain them.

Repo: https://github.com/optia-ai/optia-subnet (release 1.1.1, protocol 2). When this file and the repo disagree, the repo docs win: [`miner.md`](miner.md), [`incentive.md`](incentive.md), [`miner-policy.md`](miner-policy.md), [`../DESIGN.md`](../DESIGN.md), [`../AGENTS.md`](../AGENTS.md).

## Safety rules (follow them always)

- **The coldkey never goes on a server.** Create the wallet on the person's own computer. Only the hotkey file (and the public `coldkeypub.txt`) goes to the miner machine. The miner loads the hotkey only.
- **Never ask for, print, log or store a mnemonic, password or private key.** The person writes mnemonics down offline.
- **API keys go in `.env` only** (git-ignored, `chmod 600`), typed at a hidden prompt (`read -s`). Never in a command line, a file you write, a log, an issue or Discord.
- **Wallet, transfer, register and `axon set` commands are the person's to run.** Show the command, explain the cost, let them confirm. Don't add `--no-prompt` or `--yes`.
- Run `btcli <command> --help` before each btcli command: flags differ between btcli versions. The commands below are for btcli 11 (`bittensor==11.3.2`).
- Follow [`miner-policy.md`](miner-policy.md): real fetches for each job, no caching or replaying, no faked data, report the model that actually answered, respect each source's terms.

## What SN47 pays for

Miners collect the data behind AI search visibility and rewrite AI drafts so they read as human. Validators score it; [Optia](https://tryoptia.com) uses it.

| Task | Share | What you return |
|---|---|---|
| `answer` | 28% | answers, citations and searches from ChatGPT, Claude, Perplexity, Gemini, DeepSeek, GLM and Kimi, in the job's country |
| `serp` | 17.5% | Google, Bing, Yahoo and Google AI Mode results: organic, AI Overview, People Also Ask, local pack, features |
| `keywords` | 7% | volume, 12-month trend, CPC, competition, intent, AI prompt volume, autocomplete, ideas |
| `backlinks` | 7% | referring domains and evidence links for a domain |
| `local` | 3.5% | Google Maps results and Business Profile details |
| `signals` | 7% | review sites, Reddit, "best of" lists, Wikipedia, and on-site AI readiness (schema, llms.txt, sitemap, AI crawler blocks) |
| `humanizer` | 30% | rewrites of AI-written marketing drafts that keep the meaning and pass AI detectors |

- You don't have to serve every task. Your `GET /info` lists what you serve and validators only send you those. A pool with no qualifying miners passes its share to the pools that have miners.
- **Fair-pay budget:** each passed job earns 1.5× its unit cost (answer $0.020, serp $0.002, keywords $0.001, backlinks $0.003, signals $0.003, local $0.002, humanizer $0.008). Fair pay over the last 24 h, converted to alpha at the pool's 1-hour average price, sets the budget B that miners share: between 20% and 100% of the miner slot. Paid since Dec 13 2026 (release 1.1.1).
- **Holding bonus (stake rewards):** keep the SN47 alpha you earn staked and get a weekly bonus paid as SN47 stake. Rate 15% in your first week, then +5 points each consecutive week (20%, 25%), 30% from week 4 on. Bonus = rate × the smaller of (alpha you earned that week, the lowest SN47 stake your coldkey held that week, checked at 6 random blocks). If your lowest stake falls under half of last week's, you sold and the rate restarts at 15%; a week with no earnings or no stake also ends the streak. Counted per coldkey across all your hotkeys. Weeks run Monday 00:00 UTC to Monday 00:00 UTC; the first week is Dec 14 to Dec 21 2026. The weekly total is capped and scales down pro rata when it binds. Optia's own declared miners are excluded.

No income or price promises: what a miner earns depends on the job volume, the other miners, the alpha price and your costs.

## Hardware

From [`../min_compute.yml`](../min_compute.yml): 2 vCPU (4 recommended), 4 GB RAM (8 recommended), 20 GB SSD, no GPU, Ubuntu 22.04+, Python 3.10+, a public IP with one open TCP port (default 8091), 50 Mbps. A backlinks miner with its own crawler needs far more disk and bandwidth. Keep the clock synced (NTP): timestamps more than 30 s off fail.

Data sources cost money. Reference stack, per job: answer $0.01 to $0.05 (3 runs), serp about $0.001, keywords about $0.001, signals about $0.002, local about $0.001, humanizer $0.003 to $0.008. Cheaper sources are your edge. Give each API key a spend limit.

## Step 1. Wallet (on the person's own computer)

```bash
python3 -m venv ~/bt11 && ~/bt11/bin/pip install "bittensor==11.3.2"
~/bt11/bin/btcli wallet create --wallet-name mywallet --hotkey m1 --n-words 12
~/bt11/bin/btcli wallet list
```

The person writes both mnemonics down offline. Fund the coldkey with enough TAO for registration (the register prompt shows the price; it rises after each registration on the subnet and decays back over time).

## Step 2. Install the miner (on the server)

```bash
sudo apt-get install -y python3-venv git chrony
git clone https://github.com/optia-ai/optia-subnet sn47 && cd sn47
git checkout v1.1.1                       # or the latest tag in CHANGELOG.md
python3 -m venv .venv && . .venv/bin/activate
pip install -e . "bittensor==11.3.2"      # btcli 11 ships inside bittensor 11
sn47 --version
```

Run the miner as an unprivileged user, not root.

## Step 3. Hotkey to the server

Copy only these two files from the person's computer to the same paths on the server (`~/.bittensor/wallets/mywallet/` of the user that runs the miner):

```
~/.bittensor/wallets/mywallet/coldkeypub.txt
~/.bittensor/wallets/mywallet/hotkeys/m1
```

`chmod 600` the hotkey file. There must be no `coldkey` file on the server.

## Step 4. Configure

```bash
cp .env.miner.example .env && chmod 600 .env
read -s -p "OPENROUTER_API_KEY: " K && printf 'OPENROUTER_API_KEY=%s\n' "$K" >> .env && unset K && echo
read -s -p "SERPER_API_KEY: " K && printf 'SERPER_API_KEY=%s\n' "$K" >> .env && unset K && echo
```

- `OPENROUTER_API_KEY`: the `answer` task and the reference `humanizer` rewrite (model `SN47_HUMANIZER_MODEL`).
- `SERPER_API_KEY`: `serp` (Google) and `local`, plus People Also Ask for `keywords`.
- `DATAFORSEO_LOGIN` / `DATAFORSEO_PASSWORD`: optional fallback that adds Bing, Yahoo and Google AI Mode. Never required.
- `SN47_MINER_TASKS=answer,serp,signals` and `SN47_MINER_ENGINES=chatgpt,claude` limit what you serve. Empty = everything you have a source for. Since 1.1.16 the answer pool is split by engine, equal parts each, so an engine few miners serve pays more per miner than Perplexity, which nearly everyone serves.
- `SN47_PORT=8091`. The reference miner has no `backlinks` source: that needs your own crawler or link index.

## Step 5. Check before you register

```bash
sn47 doctor        # keys, btcli, and which tasks this machine can serve
sn47 miner test    # one job per task, checked like a validator would (costs a few cents)
sn47 miner test --task serp --show   # print the payload
```

Every line should read `ok`. Humanizer shows `free gates pass`: meaning, detectors and the judge run on the validator.

## Step 6. Register (the person runs it, on their own computer)

```bash
~/bt11/bin/btcli subnets register --netuid 47 --wallet-name mywallet --hotkey m1 --network finney
~/bt11/bin/btcli wallet overview --wallet-name mywallet --netuid 47 --network finney
```

Check the cost in the prompt before confirming. Note the UID.

## Step 7. Run

Open the port (`sudo ufw allow 8091/tcp` if ufw is active, or the provider's firewall), then start the miner as a service. PM2 (`pm2 start miner.config.js`, after setting WALLET and HOTKEY in it), Docker (`docker compose up -d miner`) or systemd:

```ini
# /etc/systemd/system/sn47-miner.service
[Unit]
Description=SN47 miner
After=network-online.target

[Service]
User=sn47
WorkingDirectory=/home/sn47/sn47
ExecStart=/home/sn47/sn47/.venv/bin/sn47 miner start --wallet mywallet --hotkey m1 --port 8091
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

The miner reads `.env` from its working directory and finds the venv's btcli by itself (it reads the metagraph to know which validators may send jobs).

Then publish the endpoint (the person runs it; it signs with the hotkey, so it runs where the hotkey is):

```bash
btcli axon set --netuid 47 --ip YOUR_PUBLIC_IP --port 8091 --wallet-name mywallet --hotkey m1 --network finney
```

## Step 8. Verify

1. `curl -s http://YOUR_PUBLIC_IP:8091/info` from another machine: JSON with `"protocol":2` and your tasks.
2. `btcli subnets metagraph --netuid 47 --network finney`: your UID shows your IP and port.
3. Miner log: `POST /job` and `POST /reveal` returning 200 from validators.
4. Your UID's incentive goes above 0 after validators set weights that include you (commit-reveal adds a delay; allow a few tempos of 360 blocks). You need enough valid jobs in 24 h to be fully active (below).

## How you are scored

**Every job:** commit-reveal. You answer `POST /job` with a sha256 commit before the deadline (serp and local 90 s, keywords 120 s, signals 240 s, backlinks 300 s, answer 180 s, humanizer 90 s), then return the payload and salt on `POST /reveal`. Payload models per task are in `sn47im/protocol.py`.

**Data tasks and answer:** each job goes to 3 miners. You score high when your result is valid (matches the job, fetched after the job was issued, not empty), agrees with real data (the closest other miner on the job, canaries, freshness), has real evidence (backlink and signals URLs are fetched; a backlink page needs a real link to the target; under 60% holding up, or over half that can't be loaded, scores the job 0) and is complete (extras pay only once the core is right). Identical results from two miners, fetch time included, count as a copy: both get 10%.

**Speed:** `job score = accuracy × (1 - w) + speed × w`, with `w` 25% for serp, 15% for the other data tasks and answer, 0% for humanizer. Speed counts only once accuracy is at least 0.5. Full speed credit at the target time (serp 2 s, keywords and local 3 s, answer 15 s, backlinks and signals 20 s), falling to 0 at the deadline.

**Pay (since 1.2.0):** 25% of the miner slot (about 594 alpha a day; 65% is burned, 10% funds the holding bonus) goes to the top 10 miners, and only to miners whose 7-day mean Pangram p_human is at least 0.5 (25/18/14/11/9/7/6/4/3/3%, one rank per coldkey). Without a Humanizer pass nothing else pays.

**Humanizer:** you get a 300 to 400 word AI draft in `params.text` and return only the rewrite. Gates in order, failing one scores 0: hygiene (no look-alike characters, hidden HTML or text aimed at the grader), integrity (every number and `[[PLACEHOLDER]]` kept, markdown shape kept: heading levels in order, list items and bold labels within 1; length 0.8× to 1.25×), at least 20% of words changed, not a near copy of another miner's rewrite, meaning similarity at least 0.85. 100 rewrites a day are drawn at random for a quality judge (readability at least 7/10, at most 1 point below the draft, no changed checkable facts; dropping stock phrases is fine); Since 1.1.17 Pangram reads 10 whole judged rewrites a day, drawn by lottery (one per miner a day), plus a daily check for every miner that passed in the last 7 days; the humanizer pool pays only miners whose 7-day mean Pangram p_human is at least 0.5 (weight = that mean squared). With no passer, half the pool rolls over to the first passers and half goes to the treasury. Detectors see the text with markdown markers removed, and a paid detector sees one random passage of about 150 words (since 1.1.9). `score = (k / 2)^2 × readability / 10`, where k = paid detectors that rate it human. A rewrite past gates 1 to 5 but not drawn scores 0.02. Scores arrive a few hours after the job (batches every 6 hours). **Improvement bar:** full pay (1.5× cost) only at or above 90% of the best 7-day quality of the top 3 humanizer miners seen so far; below it 0.25× cost.

**Weight:**

```
quality[task]  = moving average of job scores (about the last 20 jobs; 7 days for humanizer)
active[task]   = valid jobs in the last 24 h / need (20 answer, 8 per data task, 4 humanizer), capped at 1
reliability    = pass rate on trust checks (answer canaries, serp spot checks)
raw[task]      = quality^2 × reliability × active      (0 if quality < 0.35; no floor for humanizer)
weight         = sum over pools of pool budget × raw[task] / sum of raw[task] in that pool
```

## Spot checks

Each miner gets at least 5 random `serp` and 1 random `answer` spot check a day, where the validator fetches the same thing itself. You can't tell which jobs are checked. A serp result that shares almost nothing with the validator's page (about 2 of the top 10 domains or fewer), or an answer whose brand mentions are far from the validator's run, fails, but only while another miner on the same job matches the validator. If nobody matches, the validator's fetch is ignored. A fail: that job scores 0, it counts against your reliability, and **your weight in every pool is 0 for the next 24 hours.**

Results outside the schema limits (NaN or negative numbers, strings over 200,000 characters, lists over 1,000 items) score 0.

## Hotkey cap

Up to **3 hotkeys per coldkey** earn as separate miners. A 4th or later hotkey on the same coldkey shares the reward of that coldkey's lowest-scoring earning hotkey, so it adds nothing. The same cap of **3 applies per /24 IP range**. Hotkeys caught copying each other share one reward. Hotkey farms break the policy.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `doctor` shows `NO` for a key | `.env` not in the working directory, or the key line is empty | run from the repo folder; `grep -c "_API_KEY=." .env` should count your keys (prints no key) |
| `doctor` shows `NO btcli found` | bittensor not installed in this venv | `pip install "bittensor==11.3.2"`, or set `BTCLI=/path/to/btcli` |
| every `POST /job` gets 403 | the miner can't read the metagraph, so it allows no validators | check the log for `allowlist refresh failed`; run `.venv/bin/btcli subnets metagraph --netuid 47` as the miner's user |
| 401 `stale` or `bad signature` | clock drift | `chronyc tracking`; keep NTP on |
| no requests at all | axon not set, wrong IP or port, port closed | step 7 and step 8.1 from another machine |
| `/info` works but a task never arrives | you don't serve it (`SN47_MINER_TASKS`, missing key) or a validator has no jobs for it | `sn47 doctor` lists the tasks you serve |
| serp jobs score low | wrong country, or cached results | fetch in the job's `location`/`language`; never cache (`fetched_at` must be after the job was issued) |
| humanizer scores 0 | a gate failed: numbers or placeholders changed, under 20% edited, length out of range, extra notes | return only the rewrite; run `sn47 miner test --task humanizer` |
| weight 0 everywhere for a day | a failed spot check | fix the data source; it clears after 24 h |
| incentive still 0 after hours | not fully active yet, quality under 0.35, or weights not revealed yet | keep serving; check the job counts in the log |

Logs: validators log a reason for every score. After any change run `sn47 miner test --task <task> --show`.

## Updating

Releases are tagged on GitHub ([`../CHANGELOG.md`](../CHANGELOG.md)). Scoring changes are announced in [`../UPCOMING.md`](../UPCOMING.md) at least 7 days ahead. `scripts/auto_update.sh` pulls new tags and restarts PM2.

```bash
git fetch --tags && git checkout <new tag> && .venv/bin/pip install -e . && sudo systemctl restart sn47-miner
```

## Support

- Discord: the SN47 channel in the Bittensor server.
- Security issues: email security@tryoptia.com. Don't open a public issue, and don't exploit scoring bugs: valid reports are rewarded at the owner's discretion.
