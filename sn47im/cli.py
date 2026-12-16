"""The `sn47` command.

  sn47 doctor                         check keys, btcli and versions before you start
  sn47 miner test [--task serp]       run one job of each task you serve locally and score it like a validator
  sn47 miner start --wallet W         run the miner server (then publish your axon, see docs/miner.md)
  sn47 validator start --wallet W     run the validator (--no-weights / --dry-run for a safe first run)
  sn47 leaderboard [--json]           the validator's current scores, task pools and weights
  sn47 sim --rounds 30                local simulation with honest and cheating miners
  sn47 sim --budget                   fair-pay budget B and weights at several job volumes (no network)
  sn47 stake-rewards --week 2026-W51  weekly stake-reward payouts + btcli commands (read-only; Gordon signs)
  sn47 bench humanizer --wallet W     daily humanizer benchmark (self-run, HumanizerBench method)

Keys are read from the environment (or a .env file in the working directory). Never pass them as flags.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import sys
import time

from . import PROTOCOL_VERSION, __version__

STAKE_REWARDS_LINE = ("Stake rewards: keep the SN47 alpha you earn staked and get a weekly bonus of up to 30%, starting at 15% and "
                      "rising 5 points each week you keep holding, paid as SN47 stake. First week Dec 14 to 20 2026. Details: docs/incentive.md")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")


def _load_dotenv(path: str = ".env") -> None:
    """The real environment wins, then the first non-empty value in the file. An empty line like `SERPER_API_KEY=`
    (as in the .env examples) never hides a value appended further down, e.g. with `read -s ... >> .env`."""
    if not os.path.exists(path):
        return
    for line in open(path):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if not os.environ.get(k) and (v or k not in os.environ):
                os.environ[k] = v


def default_btcli() -> str:
    """BTCLI from the env (default "btcli"). A bare name that isn't on PATH falls back to the btcli installed next
    to this Python (the venv's bin/), so a miner started by systemd or PM2 without an activated venv can still
    read the metagraph. Without that read the validator allowlist stays empty and every job is refused (403)."""
    name = os.environ.get("BTCLI", "btcli") or "btcli"
    if os.sep in name or shutil.which(name):
        return name
    sib = os.path.join(os.path.dirname(sys.executable), name)
    return sib if os.path.exists(sib) else name


def _wallet(a):
    from bittensor_wallet import Wallet
    w = Wallet(name=a.wallet, hotkey=a.hotkey, path=a.wallet_path) if a.wallet_path else Wallet(name=a.wallet, hotkey=a.hotkey)
    return w.hotkey  # hotkey only; the coldkey is never loaded


# ---------------- doctor ----------------
def doctor(a) -> int:
    ok = True

    def line(good: bool, what: str, hint: str = ""):
        nonlocal ok
        ok &= good
        print(f"  {'ok ' if good else 'NO '} {what}" + (f"  ({hint})" if hint and not good else ""))

    print(f"sn47 {__version__}, protocol {PROTOCOL_VERSION}, python {sys.version.split()[0]}")
    line(sys.version_info >= (3, 10), "python 3.10+")
    line(bool(os.environ.get("OPENROUTER_API_KEY")), "OPENROUTER_API_KEY (answer task)", "needed for the answer task")
    line(bool(os.environ.get("SERPER_API_KEY") or os.environ.get("DATAFORSEO_LOGIN")), "a SERP source (serp + local tasks)",
         "SERPER_API_KEY in the reference miner, or your own scraper")
    btcli = default_btcli()
    line(bool(shutil.which(btcli)), f"btcli found ({btcli})", 'pip install "bittensor==11.3.2" (btcli 11 ships in it), or set BTCLI')
    from .runner import ApiWorker
    w = ApiWorker()
    print(f"  tasks this machine can serve: {', '.join(w.tasks) or 'none'}; search engines: {', '.join(w.serp_engines) or 'none'}")
    return 0 if ok else 1


# ---------------- miner ----------------
def miner_test(a) -> int:
    """One job per task through your own worker, scored as if two other miners returned the same data
    (so it checks validity and format, not consensus)."""
    from .jobs import JobFactory, load_index
    from .runner import ApiWorker
    from .scoring import validate
    from .tasks import validate_task

    w = ApiWorker(tasks=[t for t in (a.task or "").split(",") if t] or None)
    f = JobFactory(load_index(os.path.join(DATA, "index_prompts.jsonl")), local_rows=load_index(os.path.join(DATA, "local_prompts.jsonl")))
    row = f.index[0]
    failed = 0
    for task in w.tasks:
        if task == "answer":
            job = f._job(row, "index")
            job.engine = w.engines[0]
            job.samples = 1
        elif task == "local":
            job = f._data_job("local", f.local[0], "index")
        elif task == "humanizer":
            job = f.humanizer_job(load_index(os.path.join(DATA, "humanizer_seed.jsonl"))[0])
        else:
            job = f._data_job(task, row, "index")
        if task == "serp" and job.engine not in w.serp_engines:
            job.engine = w.serp_engines[0]
        t0 = time.time()
        try:
            p = asyncio.run(asyncio.wait_for(w.run(job.public()), job.deadline_s))
        except Exception as e:
            print(f"  NO  {task:<9} {type(e).__name__}: {e}")
            failed += 1
            continue
        lat = time.time() - t0
        if task == "humanizer":
            from .humanizer import MIN_EDIT, HumanizerScorer, edit_ratio, hygiene, integrity
            why = HumanizerScorer().validate(job, p, lat, time.time())
            if not why:
                clean, why = hygiene(p.humanizer.text)
                why = why or integrity(job.params["text"], clean)
                e = edit_ratio(job.params["text"], clean)
                why = why or (f"only {e:.0%} edited" if e < MIN_EDIT else f"free gates pass ({e:.0%} edited); "
                                                                         "meaning, detectors and judge run on the validator")
            ok = not why or why.startswith("free gates pass")
        else:
            ok, why = validate(job, p, lat) if task == "answer" else validate_task(job, p, lat)
        failed += not ok
        size = len(p.model_dump_json())
        print(f"  {'ok ' if ok else 'NO '} {task:<9} {lat:5.1f}s  {size:>7} bytes  {why}")
        if a.show:
            print(json.dumps(json.loads(p.model_dump_json()), indent=1)[:4000])
    if not w.tasks:
        print("  no tasks: set OPENROUTER_API_KEY and/or SERPER_API_KEY (see .env.miner.example)")
        return 1
    return 1 if failed else 0


def miner_start(a) -> int:
    import uvicorn

    from .chain import BtcliChain
    from .config import CFG
    from .miner.server import ValidatorAllowlist, create_app
    from .runner import ApiWorker

    kp = _wallet(a)
    worker = ApiWorker(engines=[e for e in a.engines.split(",") if e] or None, tasks=[t for t in a.tasks.split(",") if t] or None)
    logging.info("miner %s serving tasks %s, search engines %s", kp.ss58_address, worker.tasks, worker.serp_engines)
    logging.info(STAKE_REWARDS_LINE)
    allow = ValidatorAllowlist(chain=BtcliChain(CFG.NETUID, a.btcli, a.network),
                               static={h for h in a.validators.split(",") if h}, min_stake=CFG.MIN_VALIDATOR_STAKE)
    uvicorn.run(create_app(kp, worker, allow), host=a.host, port=a.port, log_level="info")
    return 0


# ---------------- validator ----------------
def validator_start(a) -> int:
    from .chain import BtcliChain
    from .config import CFG
    from .humanizer import production_scorer
    from .jobs import ClientQueue, HumanizeSource, JobFactory, load_index
    from .runner import ApiWorker
    from .validator.core import HttpTransport, Validator

    kp = _wallet(a)
    chain = BtcliChain(CFG.NETUID, a.btcli, a.network, wallet=a.wallet, hotkey=a.hotkey, wallet_path=a.wallet_path, dry_run=a.dry_run)
    if a.no_weights:
        chain.set_weights = lambda uids, weights: (False, "--no-weights: skipped")
    local = os.path.join(DATA, "local_prompts.jsonl")
    seed = os.path.join(DATA, "humanizer_seed.jsonl")
    v = Validator(keypair=kp, chain=chain,
                  jobs=JobFactory(load_index(a.index), ClientQueue(), local_rows=load_index(local) if os.path.exists(local) else [],
                                  humanize=HumanizeSource(load_index(seed) if os.path.exists(seed) else []),
                                  sched_path=os.path.join(a.state_dir, "schedule.json")),
                  transport=HttpTransport(kp), spot_worker=None if a.no_spot else ApiWorker(), state_dir=a.state_dir,
                  humanizer=production_scorer(CFG, kp))
    logging.info("validator %s, version %s, %s", kp.ss58_address, __version__,
                 "SHADOW MODE (--no-weights): scored and published, no weights set" if a.no_weights else "setting weights")
    asyncio.run(v.run_forever())
    return 0


def leaderboard(a) -> int:
    from .burn import PoolHistory, burn_fraction
    from .protocol import TASKS
    from .state import ScoreState

    st = ScoreState.load(os.path.join(a.state_dir, "scores.json"))
    b, why = burn_fraction(PoolHistory(os.path.join(a.state_dir, "pool.json")))
    last = {}
    wpath = os.path.join(a.state_dir, "weights.jsonl")
    if os.path.exists(wpath):
        lines = open(wpath).read().splitlines()
        last = json.loads(lines[-1]) if lines else {}
    w = st.weights(b)   # scores only; the validator's last call (B, treasury) is in last_weights
    now = time.time()
    rows = [{"uid": u, "hotkey": m.hotkey, "weight": round(w.get(u, 0.0), 5), "reliability": round(m.reliability, 3),
             "tasks": {t: {"quality": round(m.q(t), 3), "jobs_24h": m.recent(t, now)} for t in TASKS if m.q(t) > 0 or m.recent(t, now)}}
            for u, m in st.miners.items()]
    rows.sort(key=lambda r: -r["weight"])
    if a.json:
        print(json.dumps({"t": now, "version": __version__, "burn": b, "burn_reason": why, "pools": st.pools(b),
                          "last_weights": {k: last.get(k) for k in ("block", "B", "treasury_uid", "treasury_share", "fair_pay_usd_24h", "ok")},
                          "owner_weight": round(w.get(0, 0.0), 5), "miners": rows}, indent=1))
        return 0
    print(f"burn {b:.2f} ({why})")
    if last:
        print(f"last weights call: block {last.get('block')}, B {last.get('B')}, treasury UID {last.get('treasury_uid')} "
              f"share {last.get('treasury_share')}, fair pay ${last.get('fair_pay_usd_24h')}/24h")
    for t, p in st.pools(b).items():
        print(f"  pool {t:<9} share {p['share']:.3f}  miners {p['miners']:>3}  "
              f"{'paid' if p['paid'] else 'scored, not paid' if p['miners'] else 'empty: share goes to the active pools'}")
    print(f"{'uid':>4} {'weight':>8}  tasks (quality / jobs 24h)")
    for r in rows:
        tasks = "  ".join(f"{t} {v['quality']:.2f}/{v['jobs_24h']}" for t, v in r["tasks"].items())
        print(f"{r['uid']:>4} {r['weight']:8.4f}  {tasks}  {r['hotkey'][:12]}")
    return 0


def stake_rewards(a) -> int:
    from .stake_rewards import main as sr_main
    return sr_main(a.args)


def bench(a) -> int:
    """Daily humanizer benchmark. Sends the day's fresh texts to the best humanizer miner and the top 3 (ensemble)
    through this validator's hotkey, then scores them with the HumanizerBench method (sn47im/bench)."""
    from .bench.humanizerbench import main as bench_main
    from .bench.humanizerbench import raw_draft
    mode = ["--mode", "pangram" if a.pangram else "weekly" if a.weekly else "daily"]
    if a.fakes:
        return bench_main(["--dry-run-fakes", "--out-dir", os.path.join(a.state_dir, "bench"), *mode, *a.args])
    from .chain import BtcliChain
    from .config import CFG
    from .jobs import JobFactory
    from .state import ScoreState
    from .validator.core import HttpTransport, Validator

    kp = _wallet(a)
    st = ScoreState.load(os.path.join(a.state_dir, "scores.json"))
    now = time.time()
    ranked = sorted(((m.q("humanizer", now), u) for u, m in st.miners.items() if m.hs), reverse=True)
    top = [u for q, u in ranked if q > 0][:3]
    if a.pangram:   # 1.1.14: rank by the daily Pangram checks, then quality
        from .bench.humanizerbench import pangram_readings, rank_for_pangram
        top = rank_for_pangram({u: q for q, u in ranked},
                               pangram_readings(os.path.join(a.state_dir, "humanizer.jsonl"), now))
    if not top:
        print("no scored humanizer miners yet; nothing to benchmark")
        return 1
    v = Validator(keypair=kp, chain=BtcliChain(CFG.NETUID, a.btcli, a.network), jobs=JobFactory([]), transport=HttpTransport(kp),
                  state_dir=os.path.join(a.state_dir, "bench-validator"))
    v.snap = v.chain.snapshot()

    async def best(text: str) -> list[str]:
        return (await v.humanize_via(top[:1], text))[:1]

    from .humanizer import ProxyClient
    proxy = ProxyClient(keypair=kp)

    async def ensemble(text: str) -> list[str]:
        """Top 3 miners; the ensemble keeps the rewrite the free open detector likes best, so the paid
        detectors see one text per prompt instead of three."""
        cands = await v.humanize_via(top, text)
        if len(cands) < 2 or not proxy.ready:
            return cands[:1]
        ps = []
        for c in cands:
            try:
                ps.append((await proxy.detect(c, [CFG.HUMANIZER_OPEN_DETECTOR])).scores.get(CFG.HUMANIZER_OPEN_DETECTOR, 0.0))
            except Exception:
                ps.append(0.0)
        return [max(zip(ps, cands))[1]]

    # the raw-draft baseline barely moves: run it in the weekly run every BENCH_BASELINE_EVERY_WEEKS weeks
    baseline = a.weekly and time.gmtime().tm_yday // 7 % max(1, CFG.BENCH_BASELINE_EVERY_WEEKS) == 0
    systems = {"best_miner": best, "ensemble": ensemble, **({"raw_draft": raw_draft} if baseline else {})}
    meta = {"best_miner": {"uid": top[0]}, "ensemble": {"uids": top}}
    if a.pangram:
        # 1.1.14: one paid detector, the top 3 miners each on their own (7 texts each, about $3.70 a run).
        # best_miner is the top-ranked one; miner_2 and miner_3 are published beside it.
        def one(uid: int):
            async def run(text: str) -> list[str]:
                return (await v.humanize_via([uid], text))[:1]
            return run
        systems = {"best_miner": best}
        meta = {"best_miner": {"uid": top[0]}}
        for i, uid in enumerate(top[1:], 2):
            systems[f"miner_{i}"] = one(uid)
            meta[f"miner_{i}"] = {"uid": uid}
        if "--baseline" in a.args:
            systems["raw_draft"] = raw_draft
    return bench_main(["--out-dir", os.path.join(a.state_dir, "bench"), *mode, *a.args], systems=systems,
                      system_meta=meta, keypair=kp)


def sim(a) -> int:
    if a.budget:
        from .sim import print_budget_scenarios
        print_budget_scenarios()
        return 0
    sys.argv = ["sim", "--rounds", str(a.rounds), "--burn", str(a.burn)]
    from .sim import main as sim_main
    sim_main()
    return 0


def main(argv: list[str] | None = None) -> int:
    _load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    ap = argparse.ArgumentParser(prog="sn47", description="SN47 (Optia) miner and validator")
    ap.add_argument("--version", action="version", version=f"sn47 {__version__} (protocol {PROTOCOL_VERSION})")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def wallet_args(p):
        p.add_argument("--wallet", required=True)
        p.add_argument("--hotkey", default="default")
        p.add_argument("--wallet-path", default=None)
        p.add_argument("--btcli", default=default_btcli())
        p.add_argument("--network", default=os.environ.get("SN47_NETWORK", "finney"))

    sub.add_parser("doctor").set_defaults(fn=doctor)
    m = sub.add_parser("miner").add_subparsers(dest="sub", required=True)
    t = m.add_parser("test")
    t.add_argument("--task", default="", help="comma list; default every task you can serve")
    t.add_argument("--show", action="store_true", help="print the payloads")
    t.set_defaults(fn=miner_test)
    s = m.add_parser("start")
    wallet_args(s)
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=int(os.environ.get("SN47_PORT", 8091)))
    s.add_argument("--engines", default=os.environ.get("SN47_MINER_ENGINES", ""))
    s.add_argument("--tasks", default=os.environ.get("SN47_MINER_TASKS", ""))
    s.add_argument("--validators", default=os.environ.get("SN47_VALIDATORS", ""))
    s.set_defaults(fn=miner_start)
    v = sub.add_parser("validator").add_subparsers(dest="sub", required=True)
    vs = v.add_parser("start")
    wallet_args(vs)
    vs.add_argument("--index", default=os.path.join(DATA, "index_prompts.jsonl"))
    vs.add_argument("--state-dir", default=os.environ.get("SN47_STATE_DIR", "state"))
    vs.add_argument("--no-weights", action="store_true", help="score only; never call weights set")
    vs.add_argument("--dry-run", action="store_true", help="log the btcli weights command instead of running it")
    vs.add_argument("--no-spot", action="store_true", help="no validator spot checks (no API spend)")
    vs.set_defaults(fn=validator_start)
    lb = sub.add_parser("leaderboard")
    lb.add_argument("--state-dir", default=os.environ.get("SN47_STATE_DIR", "state"))
    lb.add_argument("--json", action="store_true")
    lb.set_defaults(fn=leaderboard)
    si = sub.add_parser("sim")
    si.add_argument("--rounds", type=int, default=30)
    si.add_argument("--burn", type=float, default=0.0, help="forced burn fraction; -1 = the release default")
    si.add_argument("--budget", action="store_true", help="show B and the weights at several job volumes")
    si.set_defaults(fn=sim)
    sr = sub.add_parser("stake-rewards", help="weekly stake-reward payouts (read-only); --help for options", add_help=False,
                        allow_abbrev=False)
    sr.set_defaults(fn=stake_rewards, args=[])   # every option goes through to sn47im.stake_rewards
    bp = sub.add_parser("bench").add_subparsers(dest="sub", required=True)
    bh = bp.add_parser("humanizer", help="daily humanizer benchmark", allow_abbrev=False)
    bh.add_argument("--wallet", default=None)
    bh.add_argument("--hotkey", default="default")
    bh.add_argument("--wallet-path", default=None)
    bh.add_argument("--btcli", default=default_btcli())
    bh.add_argument("--network", default=os.environ.get("SN47_NETWORK", "finney"))
    bh.add_argument("--state-dir", default=os.environ.get("SN47_STATE_DIR", "state"))
    bh.add_argument("--fakes", action="store_true", help="offline smoke test with fake models and miners")
    bh.add_argument("--weekly", action="store_true", help="full HumanizerBench method: 20 texts, 6 detectors + Binoculars")
    bh.add_argument("--pangram", action="store_true",
                    help="Pangram only: 20 texts, best miner, a trend line (not HumanizerBench-comparable); add --baseline "
                         "to also score the raw drafts")
    bh.set_defaults(args=[])                      # other options (--date, --n, ...) go through to the runner
    bh.set_defaults(fn=bench)
    # stake-rewards and bench pass the options they don't know through, in order, to their own parsers
    a, extra = ap.parse_known_args(argv)
    if extra:
        if a.cmd not in ("stake-rewards", "bench"):
            ap.error(f"unrecognized arguments: {' '.join(extra)}")
        a.args = extra
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
