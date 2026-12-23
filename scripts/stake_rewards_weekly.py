#!/usr/bin/env python3
"""Weekly SN47 holding-bonus run (Dec 21 2026). A timer runs it every Monday after 00:00 UTC for the week that just
ended: it computes the payouts (sn47im/stake_rewards.py, read-only on chain), keeps the files and the loyalty
streaks in OUT_DIR, and sends a short Telegram summary. It never signs anything: the transfers file is run by the
treasury signer, who confirms each transfer.

  stake_rewards_weekly.py [--week 2026-W51] [--out-dir state/stake_rewards] [--telegram-env /etc/x/telegram.env]
  needs: a python with the bittensor SDK (SyncClient), run from the repo root
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sn47im import stake_rewards as sr  # noqa: E402


def telegram(env_path: str, text: str) -> None:
    env = {}
    for line in Path(env_path).read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    urllib.request.urlopen(f"https://api.telegram.org/bot{env['TELEGRAM_BOT_TOKEN']}/sendMessage",
                           data=urllib.parse.urlencode({"chat_id": env["TELEGRAM_CHAT_ID"], "text": text}).encode(),
                           timeout=20)


def pay_text(res: dict, sh: Path, host: str, btcli_bin: str) -> str:
    """The wallet and btcli 11 are on the validator host, so the command runs there."""
    if not res["n_coldkeys"]:
        return "Nothing to pay."
    n = -(-res["n_coldkeys"] // sr.BATCH_MAX)
    cmd = (f"PATH={btcli_bin}:$PATH " if btcli_bin else "") + f"bash {sh}"
    where = f"1. Log in:\nssh {host}\n2. Run once there:\n" if host else "Run once:\n"
    return (f"Pay from the treasury wallet: {n} batch(es), each asks before it sends.\n{where}{cmd}\n"
            "If a batch fails, add its number at the end to restart there. Never repeat a batch that went through.")


def message(res: dict, sh: Path, host: str, btcli_bin: str = "") -> str:
    rows = sorted(res["rows"], key=lambda r: -r["bonus_alpha"])
    top = "\n".join(f"  {r['coldkey'][:8]}… earned {r['earned_alpha']:.1f} kept {r['retained_alpha']:.1f} "
                    f"wk{r.get('streak', 0)} {r.get('rate', 0):.0%} -> {r['bonus_alpha']:.2f} α" for r in rows[:5])
    return (f"SN47 holding bonus {res['week']}\n"
            f"{res['n_coldkeys']} miners, {res['total_bonus_alpha']:.2f} α total "
            f"(cap {res.get('cap_alpha', 0):.1f} α = 30% of treasury inflow {res.get('treasury_inflow_alpha', 0):.1f} α)\n"
            f"{top or '  nobody qualified'}\n"
            + pay_text(res, sh, host, btcli_bin))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--week", default=None)
    ap.add_argument("--out-dir", default="state/stake_rewards")
    ap.add_argument("--telegram-env", default="")
    ap.add_argument("--host", default="", help="ssh target shown in the message, e.g. user@validator")
    ap.add_argument("--btcli-bin", default="", help="folder of the btcli 11 to use on that host")
    a = ap.parse_args(argv)
    week = a.week or sr.last_full_week()
    out = Path(a.out_dir).resolve()
    y, w = sr.parse_week(week)
    js = out / f"payouts-{y}-{w:02d}.json"
    if js.exists():
        print(f"{week} already computed: {js}")
        return 0
    rc = sr.main(["--week", week, "--out-dir", str(out)])
    if rc or not js.exists():
        if a.telegram_env:
            telegram(a.telegram_env, f"SN47 holding bonus {week}: the run FAILED (exit {rc}). Check stake-rewards.log.")
        return rc or 1
    res = json.loads(js.read_text())
    text = message(res, out / f"batch-{y}-{w:02d}.sh", a.host, a.btcli_bin)
    print(text)
    if a.telegram_env:
        telegram(a.telegram_env, text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
