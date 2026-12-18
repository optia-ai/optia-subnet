"""Write the public miner leaderboard: <out>/leaderboard.json (plus copies of daily.json and latest.json).

Run on the validator every few minutes (systemd timer). Read-only on the validator's state. Contains only what is
public on chain or useful to miners: UID, hotkey, chain weight, estimated pay, per-task quality and jobs, and the
reasons jobs failed in the last 24 h, and for a failed spot check the job id and the validator's top domains.
Never prompts, answers, client names or keys.

    python scripts/publish_leaderboard.py --state-dir state --out /var/www/sn47-public
"""
import argparse
import contextlib
import io
import json
import os
import re
import shutil
import sys
import time
from collections import Counter, defaultdict

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sn47im.cli import main as cli_main  # noqa: E402

DAY = 86_400
TAIL_BYTES = 40_000_000           # scores.jsonl grows; 24 h fits well inside the last 40 MB
REASON_MAX = 80
_SAFE = re.compile(r"[^A-Za-z0-9 %:_\-.,()\[\]/']")


def _leaderboard(state_dir: str) -> dict:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cli_main(["leaderboard", "--json", "--state-dir", state_dir])
    return json.loads(buf.getvalue())


def _tail_lines(path: str, nbytes: int = TAIL_BYTES):
    if not os.path.exists(path):
        return []
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - nbytes))
        data = f.read().decode("utf-8", "replace")
    lines = data.splitlines()
    return lines[1:] if size > nbytes else lines   # first line may be cut


def reason_key(r: str) -> str:
    """Group reasons: numbers become N, odd characters dropped, length capped."""
    r = re.sub(r"\d+(\.\d+)?", "N", r or "")
    return _SAFE.sub("", r)[:REASON_MAX].strip()


def job_stats(scores_path: str, now: float) -> dict[int, dict]:
    out: dict[int, dict] = defaultdict(lambda: {"jobs": 0, "passed": 0, "reasons": Counter(), "last": 0.0,
                                                "by_task": defaultdict(lambda: [0, 0]), "spot_fails": []})
    for line in _tail_lines(scores_path):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        t = float(r.get("t") or 0)
        if now - t > DAY or "uid" not in r:
            continue
        s = out[int(r["uid"])]
        task = str(r.get("task") or "answer")
        s["jobs"] += 1
        s["by_task"][task][0] += 1
        s["last"] = max(s["last"], t)
        if r.get("valid"):
            s["passed"] += 1
            s["by_task"][task][1] += 1
        else:
            s["reasons"][f"{task}: {reason_key(str(r.get('reason') or 'failed'))}"] += 1
            ref = (r.get("parts") or {}).get("ref_top")
            if r.get("reason") == "failed spot check" and isinstance(ref, list):
                # 1.1.13: the job id and the validator's own top domains, so a miner can compare with its logs.
                # Never the query: some come from client prompts.
                s["spot_fails"] = (s["spot_fails"] + [{"t": round(t), "job": str(r.get("job") or ""), "task": task,
                                                       "ref_top": [str(d) for d in ref[:10]]}])[-5:]
    return out


def build(state_dir: str, now: float | None = None) -> dict:
    now = now or time.time()
    lb = _leaderboard(state_dir)
    latest = {}
    lp = os.path.join(state_dir, "public", "latest.json")
    if os.path.exists(lp):
        with open(lp) as f:
            latest = json.load(f)
    chain_w = {int(k): float(v) for k, v in (latest.get("weights") or {}).items()}
    slot_alpha = float(latest.get("slot_alpha_day") or 0)
    price = float(latest.get("alpha_price_tao") or 0)
    tao_usd = float(latest.get("tao_usd") or 0)
    treasury = latest.get("treasury_uid") or (lb.get("last_weights") or {}).get("treasury_uid")
    stats = job_stats(os.path.join(state_dir, "scores.jsonl"), now)

    rows = []
    for m in lb.get("miners") or []:
        uid = int(m["uid"])
        if uid == treasury:
            continue
        s = stats.get(uid)
        w = chain_w.get(uid, 0.0)
        if not s and w <= 0 and not m.get("tasks"):
            continue
        alpha = w * slot_alpha
        tasks = {}
        for t, q in (m.get("tasks") or {}).items():
            n, ok = (s["by_task"].get(t, [0, 0]) if s else [0, 0])
            tasks[t] = {"quality": q.get("quality"), "jobs_24h": n, "passed_24h": ok}
        if s:
            for t, (n, ok) in s["by_task"].items():
                tasks.setdefault(t, {"quality": None, "jobs_24h": n, "passed_24h": ok})
        rows.append({
            "uid": uid, "hotkey": m.get("hotkey"), "weight": round(w, 6),
            "alpha_day": round(alpha, 2), "tao_day": round(alpha * price, 4), "usd_day": round(alpha * price * tao_usd, 2),
            "reliability": m.get("reliability"),
            "jobs_24h": s["jobs"] if s else 0, "passed_24h": s["passed"] if s else 0,
            "last_job": round(s["last"]) if s and s["last"] else None,
            "tasks": tasks,
            "fail_reasons": [{"reason": k, "n": n} for k, n in (s["reasons"].most_common(6) if s else [])],
            "spot_fails": s["spot_fails"] if s else [],
        })
    rows.sort(key=lambda r: (-r["weight"], -r["passed_24h"]))
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    lw = lb.get("last_weights") or {}
    return {
        "t": round(now), "version": lb.get("version"), "block": latest.get("block") or lw.get("block"),
        "B": lw.get("B", latest.get("B")), "miners_share": latest.get("miners_share"), "treasury_uid": treasury, "treasury_share": lw.get("treasury_share", latest.get("treasury_share")),
        "fair_pay_usd_24h": lw.get("fair_pay_usd_24h", latest.get("fair_pay_usd")),
        "slot_alpha_day": slot_alpha, "slot_usd_day": latest.get("slot_usd_day"), "alpha_price_tao": price, "tao_usd": tao_usd,
        "sn47_tao_per_day": latest.get("sn47_tao_per_day"), "burn": lb.get("burn"),
        "pools": lb.get("pools"), "miners": rows,
    }


def _write(path: str, data) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    os.replace(tmp, path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state-dir", default="state")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    _write(os.path.join(a.out, "leaderboard.json"), build(a.state_dir))
    for name in ("daily.json", "latest.json"):
        src = os.path.join(a.state_dir, "public", name)
        if os.path.exists(src):
            shutil.copyfile(src, os.path.join(a.out, name + ".tmp"))
            os.replace(os.path.join(a.out, name + ".tmp"), os.path.join(a.out, name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
