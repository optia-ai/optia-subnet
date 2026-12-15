"""Release 1.1.1: paid by default, treasury pin script, pinned values well-formed."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from bittensor_wallet import Keypair

from sn47im import __version__
from sn47im.config import CFG, Config

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("pin_treasury", ROOT / "scripts" / "pin_treasury.py")
pin_treasury = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pin_treasury)


def _addr() -> str:
    return Keypair.create_from_mnemonic(Keypair.generate_mnemonic()).ss58_address


def test_paid_by_default():
    assert __version__ == "1.1.12"
    assert Config().BURN_FORCE == 0.0


def test_pinned_treasury_is_well_formed():
    hk, ck = CFG.TREASURY_HOTKEY, CFG.TREASURY_COLDKEY
    if not hk and not ck:
        pytest.skip("treasury not pinned yet: run scripts/pin_treasury.py before tagging 1.1.1")
    assert hk and ck and hk != ck
    pin_treasury.check_ss58(hk, "hotkey")
    pin_treasury.check_ss58(ck, "coldkey")


def test_pin_script_checks_and_writes(tmp_path):
    cfg = tmp_path / "config.py"
    src = (ROOT / "sn47im" / "config.py").read_text()
    src = re.sub(r'TREASURY_(HOTKEY|COLDKEY): str = "[^"]*"', r'TREASURY_\1: str = ""', src)  # start unpinned
    cfg.write_text(src)
    hk, ck, owner = _addr(), _addr(), _addr()
    bad = ck[:-1] + ("A" if ck[-1] != "A" else "B")
    with pytest.raises(SystemExit):
        pin_treasury.main([hk, bad, "--config", str(cfg)])           # checksum typo
    with pytest.raises(SystemExit):
        pin_treasury.main([hk, hk, "--config", str(cfg)])            # same address twice
    with pytest.raises(SystemExit):
        pin_treasury.main([hk, owner, "--owner-coldkey", owner, "--config", str(cfg)])
    assert 'TREASURY_HOTKEY: str = ""' in cfg.read_text()            # nothing written on failure
    assert pin_treasury.main([hk, ck, "--owner-coldkey", owner, "--config", str(cfg)]) == 0
    text = cfg.read_text()
    assert f'TREASURY_HOTKEY: str = "{hk}"' in text and f'TREASURY_COLDKEY: str = "{ck}"' in text
    assert pin_treasury.main([hk, ck, "--config", str(cfg)]) == 0   # re-pin is idempotent


def test_cli_passes_options_through_in_order(monkeypatch):
    """`sn47 stake-rewards --week ...` and `sn47 bench humanizer ... --n 3` reach their runners unchanged."""
    import sn47im.bench.humanizerbench as hb
    import sn47im.cli as cli
    import sn47im.stake_rewards as sr
    seen = []
    monkeypatch.setattr(sr, "main", lambda args: seen.append(args) or 0)
    monkeypatch.setattr(hb, "main", lambda args, **kw: seen.append(args) or 0)
    cli.main(["stake-rewards", "--week", "2026-W51", "--wallet-name", "optia_treasury"])
    assert seen[-1] == ["--week", "2026-W51", "--wallet-name", "optia_treasury"]
    cli.main(["bench", "humanizer", "--fakes", "--weekly", "--date", "2026-12-13", "--n", "3"])
    assert seen[-1][-4:] == ["--date", "2026-12-13", "--n", "3"] and "weekly" in seen[-1]
