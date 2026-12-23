"""Weekly stake rewards (sn47im/stake_rewards.py). Offline: chain data comes from FileReader fixtures."""
import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from sn47im import stake_rewards as sr
from sn47im.config import CFG

B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def addr(tag: str) -> str:
    h = hashlib.sha256(tag.encode()).digest()
    return "5" + "".join(B58[b % 58] for b in h + h)[:47]


WEEK = "2026-W40"
WEEK_START = datetime.fromisocalendar(2026, 40, 1).replace(tzinfo=timezone.utc).timestamp()
START = 1000                      # genesis is 1000 blocks before the week
END = START + 7 * 24 * 3600 // 12
NOW = datetime(2026, 12, 13, tzinfo=timezone.utc)

OWNER, TREAS_CK, TREAS_HK = addr("owner"), addr("treasury-ck"), addr("treasury-hk")
HOLD, SELL, DUMP, BIG = addr("holder"), addr("seller"), addr("dumper"), addr("big")


def fixture(earned, stakes, owner=OWNER, grow=True):
    """stakes are the levels a coldkey holds apart from its earnings. grow=True: every alpha earned stays staked on
    top (the chain pays miner incentive as stake), so a holder does nothing; lower a level to model a sale."""
    stakes = sorted(stakes, key=lambda x: int(x["block"]))
    if grow:
        blocks = sorted({int(x["block"]) for x in stakes} | {int(x["block"]) for x in earned})
        out = []
        for b in blocks:
            levels = next((dict(x["stakes"]) for x in reversed(stakes) if int(x["block"]) <= b), {})
            for x in earned:
                if int(x["block"]) <= b:
                    levels[x["coldkey"]] = levels.get(x["coldkey"], 0.0) + float(x["alpha"])
            out.append({"block": b, "stakes": levels})
        stakes = out
    return {"owner_coldkey": owner, "genesis_ts": WEEK_START - START * 12, "genesis_block": 0, "block_time": 12,
            "earned": earned, "stakes": stakes}


def e(hk, ck, alpha, block=START + 500):
    return {"block": block, "hotkey": hk, "coldkey": ck, "alpha": alpha}


def run(data, **kw):
    kw.setdefault("now", NOW)
    kw.setdefault("rate", 0.5)          # scaling/exclusion tests use a flat 50%; the loyalty ramp has its own tests
    return sr.compute(sr.FileReader(data), WEEK, **kw)


def by_ck(res):
    return {r["coldkey"]: r for r in res["rows"]}


def test_block_range_and_deterministic_snapshots():
    data = fixture([e(addr("h1"), HOLD, 10)], [{"block": 0, "stakes": {HOLD: 10}}])
    a, b = run(data), run(data)
    assert (a["start_block"], a["end_block"], a["seed_block"]) == (START, END, END + 10)
    assert a["snapshot_blocks"] == b["snapshot_blocks"] and a["seed_hash"] == b["seed_hash"]
    snaps = sr.pick_snapshots("0x" + "ab" * 32, START, END)
    assert snaps == sr.pick_snapshots("0xABAB" + "ab" * 30, START, END)    # case-insensitive hex
    assert len(set(snaps)) == 6 and all(START <= s < END for s in snaps) and snaps == sorted(snaps)
    assert snaps != sr.pick_snapshots("0x" + "cd" * 32, START, END)
    # the published rule, recomputed by hand
    seed = hashlib.sha256(bytes.fromhex("ab" * 32)).digest()
    first = START + int.from_bytes(hashlib.sha256(seed + (0).to_bytes(8, "big")).digest(), "big") % (END - START)
    assert first in snaps


def test_seller_gets_less_than_holder_and_cap_at_half():
    data = fixture(
        [e(addr("h1"), HOLD, 100), e(addr("h2"), SELL, 100), e(addr("h3"), DUMP, 100), e(addr("h4"), BIG, 100)],
        [{"block": 0, "stakes": {HOLD: 100, SELL: 100, DUMP: 100, BIG: 5000}},
         {"block": START + 1, "stakes": {HOLD: 100, SELL: 50, DUMP: 0, BIG: 5000}}])
    rows = by_ck(run(data))
    assert rows[HOLD]["bonus_alpha"] == pytest.approx(50)
    assert rows[SELL]["bonus_alpha"] == pytest.approx(25) and rows[SELL]["retained_alpha"] == pytest.approx(50)
    assert DUMP not in rows                                   # sold everything: no bonus
    assert rows[BIG]["bonus_alpha"] == pytest.approx(50)      # capped at 50% of earned, not of stake


def test_lowest_snapshot_counts():
    data = fixture([e(addr("h1"), SELL, 100)], [{"block": 0, "stakes": {SELL: 100}}])
    snaps = run(data)["snapshot_blocks"]
    dip = fixture([e(addr("h1"), SELL, 100)], [{"block": 0, "stakes": {SELL: 100}}, {"block": snaps[2], "stakes": {SELL: 60}},
                                                {"block": snaps[2] + 1, "stakes": {SELL: 100}}])
    row = by_ck(run(dip))[SELL]                       # sold 40 of the 100 earned for one block, then bought back
    assert row["kept"] == pytest.approx(0.6) and row["retained_alpha"] == pytest.approx(60)
    deep = fixture([e(addr("h1"), SELL, 100)], [{"block": 0, "stakes": {SELL: 100}}, {"block": snaps[2], "stakes": {SELL: 10}},
                                                 {"block": snaps[2] + 1, "stakes": {SELL: 100}}])
    assert SELL not in by_ck(run(deep))               # kept under 50% at one check: no bonus


def test_exclusions():
    optia_hk, mixed = addr("optia-hk"), addr("mixed")
    data = fixture(
        [e(addr("o1"), OWNER, 100), e(addr("t1"), TREAS_CK, 100), e(TREAS_HK, mixed, 100),
         e(addr("m2"), mixed, 40), e(optia_hk, addr("optia-ck"), 100), e(addr("h1"), HOLD, 100),
         e(addr("late"), HOLD, 999, block=END), e(addr("early"), HOLD, 999, block=START - 1)],
        [{"block": 0, "stakes": {c: 1000 for c in (OWNER, TREAS_CK, mixed, addr("optia-ck"), HOLD)}}])
    res = run(data, treasury_hotkey=TREAS_HK, treasury_coldkey=TREAS_CK, optia_hotkeys=[optia_hk])
    rows = by_ck(res)
    assert set(rows) == {mixed, HOLD}
    assert rows[mixed]["earned_alpha"] == pytest.approx(40)   # only the non-excluded hotkey counts
    assert rows[HOLD]["earned_alpha"] == pytest.approx(100)   # earnings outside the week ignored
    assert OWNER in res["excluded_coldkeys"] and TREAS_CK in res["excluded_coldkeys"]


def test_max_total_scaling_and_dust():
    tiny = addr("tiny")
    data = fixture([e(addr("h1"), HOLD, 100), e(addr("h2"), SELL, 50), e(addr("h3"), tiny, 0.01)],
                   [{"block": 0, "stakes": {HOLD: 100, SELL: 50, tiny: 1}}])
    rows = by_ck(run(data))
    assert tiny not in rows                                   # 0.005 bonus is dust under 0.01
    res = run(data, max_total=30)
    rows = by_ck(res)
    assert rows[HOLD]["bonus_alpha"] == pytest.approx(20, abs=1e-5)
    assert rows[SELL]["bonus_alpha"] == pytest.approx(10, abs=1e-5)
    assert res["total_bonus_alpha"] <= 30 and res["scale"] == pytest.approx(0.4)


def test_week_must_be_over_and_default_week():
    data = fixture([], [])
    with pytest.raises(ValueError):
        sr.compute(sr.FileReader(data), WEEK, now=datetime(2026, 10, 1, tzinfo=timezone.utc))
    assert sr.last_full_week(datetime(2026, 12, 13, 15, tzinfo=timezone.utc)) == "2026-W49"
    assert sr.last_full_week(datetime(2026, 12, 14, 0, 1, tzinfo=timezone.utc)) == "2026-W50"
    with pytest.raises(ValueError):
        sr.parse_week("2026-51")


def test_outputs_written(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(CFG, "TREASURY_HOTKEY", TREAS_HK, raising=False)
    monkeypatch.setattr(CFG, "TREASURY_COLDKEY", TREAS_CK, raising=False)
    monkeypatch.setattr(CFG, "OPTIA_HOTKEYS", "", raising=False)
    fx = tmp_path / "fx.json"
    fx.write_text(json.dumps(fixture([e(addr("h1"), HOLD, 100), e(addr("h2"), SELL, 100),
                                      e(TREAS_HK, TREAS_CK, 1000)],          # treasury inflow: cap 300, not binding
                                     [{"block": 0, "stakes": {HOLD: 100, SELL: 100}},
                                      {"block": START + 600, "stakes": {HOLD: 100, SELL: 50}}])))   # SELL sells 50
    out = tmp_path / "out"
    rc = sr.main(["--fixture", str(fx), "--week", WEEK, "--out-dir", str(out)])
    assert rc == 0
    assert "wrote" in capsys.readouterr().out

    rows = list(csv.DictReader((out / "payouts-2026-40.csv").open()))
    assert [r["coldkey"] for r in rows] == [HOLD, SELL]
    assert float(rows[0]["bonus_alpha"]) == pytest.approx(15) and set(rows[0]) == {   # week 1 of the ramp: 15%
        "coldkey", "earned_alpha", "retained_alpha", "bonus_alpha"}

    j = json.loads((out / "payouts-2026-40.json").read_text())
    for k in ("week", "start_block", "end_block", "snapshot_blocks", "seed_block", "seed_hash",
              "total_bonus_alpha", "n_coldkeys", "treasury_hotkey", "max_ratio", "rows"):
        assert k in j
    assert j["week"] == WEEK and j["n_coldkeys"] == 2 and j["treasury_hotkey"] == TREAS_HK
    assert j["total_bonus_alpha"] == pytest.approx(22.5) and len(j["snapshot_blocks"]) == 6
    streaks = json.loads((out / "streaks.json").read_text())
    assert streaks[WEEK][HOLD] == {"streak": 1, "kept": 1.0} and j["rows"][0]["rate"] == 0.15
    assert j["rows"][1]["kept"] == pytest.approx(0.5) and len(j["check_blocks"]) == 7

    sh = (out / "transfers-2026-40.sh").read_text()
    assert sh.startswith("#!/usr/bin/env bash\nset -euo pipefail\n")
    cmds = [ln for ln in sh.splitlines() if ln.startswith("btcli")]
    assert len(cmds) == 2
    assert cmds[0] == (f"btcli stake transfer --network finney --wallet optia_treasury --hotkey {TREAS_HK} "
                       f"--origin-netuid 47 --dest-netuid 47 --dest-coldkey {HOLD} --amount-alpha 15.000000")
    for bad in ("--yes", "--no-prompt", " -y", "--no_prompt", "mnemonic ", "password-file"):
        assert bad not in sh
    assert "btcli stake transfer --help" in sh and "one signer" in sh and "multisig" in sh.lower()


def test_script_flavors_and_proxy():
    res = run(fixture([e(addr("h1"), HOLD, 10)], [{"block": 0, "stakes": {HOLD: 10}}]), treasury_hotkey=TREAS_HK)
    v9 = sr.transfers_script(res, wallet_name="optia_treasury", network="finney", proxy=TREAS_CK, flavor="9")
    cmd = [ln for ln in v9.splitlines() if ln.startswith("btcli")][0]
    assert "--wallet-name optia_treasury" in cmd and f"--dest {HOLD}" in cmd and "--amount 5.000000" in cmd
    assert cmd.endswith(f"--proxy {TREAS_CK}")
    v11 = sr.transfers_script(res, wallet_name="optia_treasury", network="finney", proxy=TREAS_CK)
    assert f"--proxy-for {TREAS_CK}" in v11
    # no treasury hotkey configured: the script refuses to run
    res["treasury_hotkey"] = ""
    assert "exit 1" in sr.transfers_script(res, wallet_name="w", network="finney")
    # a recipient that is not an ss58 address never reaches the shell
    res["rows"][0]["coldkey"] = "5abc; rm -rf /"
    with pytest.raises(ValueError):
        sr.transfers_script(res, wallet_name="w", network="finney")


def test_search_block():
    ts_of = lambda b: 1_000_000 + b * 12.0 + (3 if b > 5000 else 0)   # noqa: E731
    head = 20_000
    for target in (1_000_000 + 1234 * 12, 1_000_000 + 1234 * 12 + 1, 1_000_000 + 5001 * 12 + 2, 1_000_000):
        b = sr.search_block(target, ts_of, head)
        assert ts_of(b) >= target and (b == 0 or ts_of(b - 1) < target)


def test_epoch_alpha_and_subtensor_epoch_walk():
    g = {"hotkeys": ["v", "m1", "m2", "vm"], "coldkeys": ["cv", "c1", "c2", "cvm"],
         "emission": [100e9, 30e9, 10e9, 50e9], "incentives": [0, 3000, 1000, 2000],
         "dividends": [60000, 0, 0, 5000]}
    out = sr.epoch_miner_alpha(g)
    assert "v" not in out and out["m1"] == ("c1", pytest.approx(30)) and out["m2"][1] == pytest.approx(10)
    assert out["vm"][1] == pytest.approx(20)                  # incentive x pure-miner rate (40 alpha / 4000)

    class Fake(sr.SubtensorReader):
        reads = 0

        def _meta(self, block):
            self.reads += 1
            last = (block - 7) // 360 * 360 + 7                # epochs run at 7 + k*360
            return {**g, "last_step": last, "tempo": 360}

    f = Fake()
    start, end = 1000, 1000 + 360 * 10 + 100
    epochs = [b for b in range(start, end) if (b - 7) % 360 == 0]
    got = f.earned(start, end)
    assert got["m1"][1] == pytest.approx(30 * len(epochs))
    assert f.reads <= len(epochs) + 3


# ---------------- weekly cap: total <= 30% of the treasury's inflow that week ----------------
def _cap_data(treasury_alpha):
    # holders earn 100 + 60 and keep it: uncapped bonuses 50 + 30 = 80
    return fixture([e(addr("h1"), HOLD, 100), e(addr("h2"), BIG, 60), e(TREAS_HK, TREAS_CK, treasury_alpha)],
                   [{"block": 0, "stakes": {HOLD: 500, BIG: 500}}])


def test_inflow_cap_binds_and_scales_pro_rata():
    res = run(_cap_data(200), treasury_hotkey=TREAS_HK, treasury_coldkey=TREAS_CK, inflow_cap=0.30)
    rows = by_ck(res)
    assert res["treasury_inflow_alpha"] == pytest.approx(200) and res["cap_alpha"] == pytest.approx(60)
    assert res["uncapped_alpha"] == pytest.approx(80) and res["scale"] == pytest.approx(0.75)
    assert rows[HOLD]["bonus_alpha"] == pytest.approx(37.5, abs=1e-5)       # 50 x 0.75
    assert rows[BIG]["bonus_alpha"] == pytest.approx(22.5, abs=1e-5)        # 30 x 0.75, same factor
    assert res["total_bonus_alpha"] <= 60 + 1e-6
    assert TREAS_CK not in rows                                            # the treasury never pays itself


def test_inflow_cap_not_binding():
    res = run(_cap_data(1000), treasury_hotkey=TREAS_HK, treasury_coldkey=TREAS_CK, inflow_cap=0.30)
    rows = by_ck(res)
    assert res["cap_alpha"] == pytest.approx(300) and res["scale"] == 1.0
    assert rows[HOLD]["bonus_alpha"] == pytest.approx(50) and rows[BIG]["bonus_alpha"] == pytest.approx(30)


def test_inflow_cap_at_b_100_pays_nothing():
    """B = 100%: outside miners get the whole slot, the treasury earns nothing, so the cap is 0."""
    res = run(_cap_data(0), treasury_hotkey=TREAS_HK, treasury_coldkey=TREAS_CK, inflow_cap=0.30)
    assert res["cap_alpha"] == 0 and res["rows"] == [] and res["total_bonus_alpha"] == 0


def test_inflow_cap_and_max_total_smaller_wins():
    res = run(_cap_data(200), treasury_hotkey=TREAS_HK, treasury_coldkey=TREAS_CK, inflow_cap=0.30, max_total=40)
    assert res["scale"] == pytest.approx(0.5) and res["total_bonus_alpha"] <= 40 + 1e-6
    assert CFG.STAKE_REWARD_INFLOW_CAP == 0.30


# ---------------- loyalty ramp: 15%, +5 points a week, up to 30%; selling half or more restarts it ----------------
WEEK_BLOCKS = 7 * 24 * 3600 // 12


def _weeks(n):
    return [f"2026-W{40 + i:02d}" for i in range(n)]


def _multi(stake_by_week, earned=100.0, treasury=1000.0):
    """One holder over several weeks; stake_by_week[i] is its stake during week i (one snapshot value)."""
    earned_rows, stakes = [], []
    for i, st in enumerate(stake_by_week):
        b = START + i * WEEK_BLOCKS
        earned_rows += [e(addr("h1"), HOLD, earned, block=b + 500), e(TREAS_HK, TREAS_CK, treasury, block=b + 500)]
        stakes.append({"block": b, "stakes": {HOLD: st}})
    return fixture(earned_rows, stakes)


def _run_weeks(data, n, history=None, **kw):
    history = {} if history is None else history
    out = []
    for wk in _weeks(n):
        res = sr.compute(sr.FileReader(data), wk, now=NOW, treasury_hotkey=TREAS_HK, treasury_coldkey=TREAS_CK,
                         history=history, inflow_cap=kw.get("inflow_cap"))
        history[wk] = res["streaks"]
        out.append(res)
    return out, history


def test_loyalty_ramp_rises_to_30_percent():
    res, _ = _run_weeks(_multi([1000] * 6), 6)
    rates = [r["rows"][0]["rate"] for r in res]
    assert rates == [0.15, 0.20, 0.25, 0.30, 0.30, 0.30]
    assert [r["rows"][0]["bonus_alpha"] for r in res] == pytest.approx([15, 20, 25, 30, 30, 30])
    assert [r["rows"][0]["streak"] for r in res] == [1, 2, 3, 4, 5, 6]


def test_loyalty_resets_when_they_sell():
    # week 3 they sell 600 of their old stake (more than the week's earnings): no bonus, the streak ends
    res, _ = _run_weeks(_multi([1000, 1000, 400, 400, 400]), 5)
    assert [r["rows"][0]["rate"] if r["rows"] else None for r in res] == [0.15, 0.20, None, 0.15, 0.20]
    # a sale on the very first block of a week is still seen (the base is the previous week's last block)
    assert res[2]["rows"] == []
    # selling everything: no bonus that week and the streak ends
    res, _ = _run_weeks(_multi([1000, 0, 1000]), 3)
    assert res[1]["rows"] == [] and res[2]["rows"][0]["rate"] == 0.15


def test_loyalty_is_deterministic_and_skipped_weeks_restart():
    data = _multi([1000] * 3)
    res, hist = _run_weeks(data, 3)
    again = sr.compute(sr.FileReader(data), _weeks(3)[2], now=NOW, treasury_hotkey=TREAS_HK, treasury_coldkey=TREAS_CK,
                       history=hist)
    assert again["rows"] == res[2]["rows"]                                  # re-running a week changes nothing
    gap = {_weeks(3)[0]: hist[_weeks(3)[0]]}                                # week 2 never ran
    r3 = sr.compute(sr.FileReader(data), _weeks(3)[2], now=NOW, treasury_hotkey=TREAS_HK, treasury_coldkey=TREAS_CK,
                    history=gap)
    assert r3["rows"][0]["rate"] == 0.15 and r3["prev_week_found"] is False


def test_loyalty_still_under_the_inflow_cap():
    # week 4 at 30%: bonus 30, but the treasury earned only 50 -> cap 15, scaled x0.5
    res, _ = _run_weeks(_multi([1000] * 4, treasury=50.0), 4, inflow_cap=0.30)
    assert res[3]["rows"][0]["rate"] == 0.30 and res[3]["cap_alpha"] == pytest.approx(15)
    assert res[3]["rows"][0]["bonus_alpha"] == pytest.approx(15) and res[3]["scale"] == pytest.approx(0.5)
    assert res[0]["rows"][0]["bonus_alpha"] == pytest.approx(15) and res[0]["scale"] == 1.0   # 15% fits the cap


def test_ramp_defaults_match_config():
    assert (CFG.STAKE_REWARD_RATE_START, CFG.STAKE_REWARD_RATE_STEP, CFG.STAKE_REWARD_RATE_MAX) == (0.15, 0.05, 0.30)
    assert (sr.RATE_START, sr.RATE_STEP, sr.RATE_MAX) == (0.15, 0.05, 0.30)


# ---------------- 1.1.7: kept share of what was earned, strict tiers ----------------
def test_new_miner_who_keeps_everything_gets_the_full_rate():
    # no stake before the week; earns 100 in 7 steps; keeps it all (stake grows as it earns)
    data = fixture([e(addr("n1"), HOLD, 100 / 7, block=START + 100 + i * (WEEK_BLOCKS // 7)) for i in range(7)], [])
    row = sr.compute(sr.FileReader(data), WEEK, now=NOW)["rows"][0]
    assert row["kept"] == 1.0 and row["rate"] == 0.15 and row["bonus_alpha"] == pytest.approx(15, abs=1e-4)


def test_old_stake_cannot_hide_selling_the_weeks_earnings():
    data = fixture([e(addr("b1"), BIG, 100)], [{"block": 0, "stakes": {BIG: 5000}},
                                               {"block": START + 900, "stakes": {BIG: 4900}}])   # sells the 100 earned
    assert run(data)["rows"] == []


def test_selling_in_the_last_hour_is_caught():
    data = fixture([e(addr("h1"), SELL, 100)], [{"block": 0, "stakes": {SELL: 100}},
                                                {"block": END - 300, "stakes": {SELL: 0}}])     # sells all, 1 h left
    res = run(data)
    assert END - 1 in res["check_blocks"] and res["rows"] == []


def test_strict_tiers():
    assert sr.loyalty(100, 0.96, {"streak": 3}) == (4, pytest.approx(0.30))
    assert sr.loyalty(100, 0.80, {"streak": 3}) == (1, 0.15)          # kept 80%: back to 15% (x kept)
    assert sr.loyalty(100, 0.40, {"streak": 3}) == (0, 0.0)           # kept under half: nothing
    assert sr.kept_share(100, 50, 0) == 0.0                            # sold old stake before earning anything
    assert sr.kept_share(100, 100, 0) == 1.0
    assert sr.kept_share(100, 175, 100) == 0.75


def _fake_btcli(tmp_path, fail_on=0, has_batch=True):
    """A btcli that logs the amounts it is asked to send, and fails on the given send."""
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    log = tmp_path / "sent.log"
    log.write_text("")
    (b / "btcli").write_text(
        "#!/usr/bin/env bash\n"
        + ("" if has_batch else "echo 'No such command: tx' >&2; exit 2\n") +
        f'n=$(wc -l < "{log}"); if [ {fail_on} -gt 0 ] && [ "$n" -ge {max(fail_on - 1, 0)} ]; then exit 1; fi\n'
        f'printf "%s\\t%s\\n" "$6" "$8" >> "{log}"\n')
    (b / "btcli").chmod(0o755)
    return log, {"PATH": f"{b}:/usr/bin:/bin"}


def _bash(sh, env, *args, **extra):
    import subprocess
    return subprocess.run(["bash", str(sh), *args], capture_output=True, text=True, env={**env, **extra})


def _sent(log):
    return [[c["dest_coldkey_ss58"] for c in json.loads(ln.split("\t")[1])] for ln in log.read_text().splitlines()]


def _res72():
    rows = [{"coldkey": addr(f"m{i}"), "bonus_alpha": 1 + i / 10} for i in range(72)]
    return {"week": WEEK, "treasury_hotkey": TREAS_HK, "netuid": 47, "rows": rows, "n_coldkeys": 72,
            "total_bonus_alpha": sum(r["bonus_alpha"] for r in rows)}


def test_batches_fit_the_chain_weight_limit():
    # finney, Dec 23 2026: 27 transfer_stake calls fit one normal extrinsic, 28 raise ExhaustsResources
    assert sr.BATCH_MAX == 18
    chunks = sr.batch_intents(_res72())
    assert [len(c) for c in chunks] == [18, 18, 18, 18]
    assert all(c["op"] == "transfer_stake" and c["hotkey_ss58"] == TREAS_HK and c["origin_netuid"] == 47
               and c["dest_netuid"] == 47 for ch in chunks for c in ch)


def test_batch_script_pays_everyone_once_and_can_restart(tmp_path):
    res = _res72()
    want = [r["coldkey"] for r in res["rows"]]
    text = sr.batch_script(res, wallet_name="optia_treasury", network="finney")
    for bad in ("--yes", "--no-prompt", " -y", "mnemonic ", "password-file"):
        assert bad not in text
    sh = tmp_path / "b.sh"
    sh.write_text(text)
    log, env = _fake_btcli(tmp_path)
    assert _bash(sh, env).returncode == 0
    assert sum(_sent(log), []) == want and "--wallet" not in log.read_text().split("\t")[0]
    assert log.read_text().startswith("optia_treasury\t")
    # batch 3 fails: the script stops there, and restarting at 3 pays the rest without repeating anyone
    log, env = _fake_btcli(tmp_path, fail_on=3)
    assert _bash(sh, env).returncode != 0
    first = sum(_sent(log), [])
    assert first == want[:36]
    log, env = _fake_btcli(tmp_path)
    assert _bash(sh, env, "3").returncode == 0
    assert first + sum(_sent(log), []) == want
    # another wallet, a bad argument, and a btcli without tx batch
    log, env = _fake_btcli(tmp_path)
    assert _bash(sh, env, "4", W="other").returncode == 0 and log.read_text().startswith("other\t")
    log, env = _fake_btcli(tmp_path)
    assert _bash(sh, env, "optia_treasury").returncode == 1 and not _sent(log)
    log, env = _fake_btcli(tmp_path, has_batch=False)
    assert _bash(sh, env).returncode == 2 and not _sent(log)


def test_batch_script_refuses_bad_input(tmp_path):
    res = _res72()
    res["treasury_hotkey"] = ""
    sh = tmp_path / "b.sh"
    sh.write_text(sr.batch_script(res, wallet_name="w", network="finney"))
    log, env = _fake_btcli(tmp_path)
    assert _bash(sh, env).returncode == 1 and not _sent(log)
    res["rows"][0]["coldkey"] = "5abc'; rm -rf /"
    with pytest.raises(ValueError):
        sr.batch_script(res, wallet_name="w", network="finney")


def test_weekly_message_builds():
    import importlib.util
    spec = importlib.util.spec_from_file_location("srw", Path(__file__).parent.parent / "scripts" / "stake_rewards_weekly.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    row = {"coldkey": HOLD, "earned_alpha": 10, "retained_alpha": 10, "streak": 1, "rate": .15, "bonus_alpha": 5.0}
    res = {"week": WEEK, "n_coldkeys": 72, "total_bonus_alpha": 5.0, "cap_alpha": 30.0, "treasury_inflow_alpha": 100.0,
           "rows": [row]}
    txt = m.message(res, Path("/x/batch-2026-40.sh"), "user@host", "/opt/v/bin")
    assert "ssh user@host\n" in txt and "PATH=/opt/v/bin:$PATH bash /x/batch-2026-40.sh\n" in txt
    assert "4 batch(es)" in txt and "scp" not in txt
    assert "Nothing to pay." in m.message({**res, "n_coldkeys": 0, "rows": []}, Path("/x/b.sh"), "")
