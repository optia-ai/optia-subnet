#!/usr/bin/env python3
"""Pin the Optia Treasury addresses into sn47im/config.py for release 1.1.1.

    python scripts/pin_treasury.py <TREASURY_HOTKEY_SS58> <TREASURY_COLDKEY_SS58> [--owner-coldkey SS58]

Public SS58 addresses only: never pass a key, mnemonic or password. Checks each address's SS58 checksum and
network prefix (42), that hotkey != coldkey, and (with --owner-coldkey) that the treasury coldkey is not the owner
coldkey. Then writes the two pinned constants. Run the tests afterwards."""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / "sn47im" / "config.py"


_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def check_ss58(addr: str, what: str) -> str:
    """Generic Substrate address (prefix 42): base58, 1 prefix byte + 32-byte public key + 2-byte blake2b checksum."""
    addr = addr.strip()
    if not re.fullmatch(r"5[1-9A-HJ-NP-Za-km-z]{47}", addr):
        raise SystemExit(f"{what}: not an SS58 address (48 chars starting with 5): {addr!r}")
    n = 0
    for ch in addr:
        n = n * 58 + _B58.index(ch)
    raw = n.to_bytes(35, "big")
    if raw[0] != 42:
        raise SystemExit(f"{what}: SS58 prefix is {raw[0]}, expected 42")
    want = hashlib.blake2b(b"SS58PRE" + raw[:33], digest_size=64).digest()[:2]
    if raw[33:] != want:
        raise SystemExit(f"{what}: bad SS58 checksum (typo?): {addr}")
    return addr


def pin(text: str, hotkey: str, coldkey: str) -> str:
    for name, val in (("TREASURY_HOTKEY", hotkey), ("TREASURY_COLDKEY", coldkey)):
        pat = re.compile(rf'^(    {name}: str = )"[^"]*"', re.M)
        if len(pat.findall(text)) != 1:
            raise SystemExit(f"could not find exactly one {name} line in {CONFIG}")
        text = pat.sub(rf'\g<1>"{val}"', text)
    return text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("hotkey")
    ap.add_argument("coldkey")
    ap.add_argument("--owner-coldkey", default="", help="SN47 owner coldkey ss58, to refuse it as the treasury")
    ap.add_argument("--config", default=str(CONFIG))
    a = ap.parse_args(argv)
    hk = check_ss58(a.hotkey, "treasury hotkey")
    ck = check_ss58(a.coldkey, "treasury coldkey")
    if hk == ck:
        raise SystemExit("hotkey and coldkey are the same address")
    if a.owner_coldkey and check_ss58(a.owner_coldkey, "owner coldkey") == ck:
        raise SystemExit("the treasury coldkey is the owner coldkey: that counts as MinerBurned. Use a new coldkey.")
    p = Path(a.config)
    p.write_text(pin(p.read_text(), hk, ck))
    print(f"pinned TREASURY_HOTKEY={hk}\n       TREASURY_COLDKEY={ck}\nin {p}. Now run: pytest -q")
    return 0


if __name__ == "__main__":
    sys.exit(main())
