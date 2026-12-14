"""Chain access behind one small interface.

BtcliChain shells out to btcli 11 (pip install "bittensor==11.3.2"), which is known to work for
SN47 metagraph reads and `weights set` (commit-reveal handled by btcli). It signs with the HOTKEY only.
MockChain is for local simulation and tests.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import subprocess
from dataclasses import dataclass, field

log = logging.getLogger("sn47.chain")


@dataclass
class Neuron:
    uid: int
    hotkey: str
    coldkey: str = ""
    ip: str = ""
    port: int = 0
    validator_permit: bool = False
    stake: float = 0.0          # alpha
    incentive: float = 0.0      # 0..1, the chain's miner incentive share (for the MinerBurned estimate)

    @property
    def serving(self) -> bool:
        return bool(self.ip) and self.ip != "0.0.0.0" and self.port > 0

    @property
    def url(self) -> str:
        host = f"[{self.ip}]" if ":" in self.ip else self.ip
        return f"http://{host}:{self.port}"


@dataclass
class Snapshot:
    block: int
    neurons: list[Neuron]
    tao_in: float = 0.0               # pool TAO
    tao_in_emission: float = 0.0      # protocol TAO injected per block
    owner_hotkey: str = ""
    owner_coldkey: str = ""
    alpha_in: float = 0.0             # pool alpha; price = tao_in / alpha_in

    @property
    def price(self) -> float:
        return self.tao_in / self.alpha_in if self.alpha_in > 0 and self.tao_in > 0 else 0.0

    def owner_cold(self) -> str:
        """The owner coldkey: from the chain if the read has it, else the coldkey of the owner hotkey's UID."""
        if self.owner_coldkey:
            return self.owner_coldkey
        for n in self.neurons:
            if self.owner_hotkey and n.hotkey == self.owner_hotkey:
                return n.coldkey
        return ""

    def miner_burned(self) -> float | None:
        """Estimate of MinerBurned: share of miner incentive on hotkeys owned by the owner coldkey. None if unknown."""
        cold = self.owner_cold()
        total = sum(n.incentive for n in self.neurons)
        if not cold or total <= 0:
            return None
        return sum(n.incentive for n in self.neurons if n.coldkey == cold or n.hotkey == self.owner_hotkey) / total


def _ip(raw: int, ip_type: int) -> str:
    if not raw:
        return ""
    try:
        return str(ipaddress.IPv6Address(raw) if ip_type == 6 else ipaddress.IPv4Address(raw))
    except ValueError:
        return ""


def _frac(v) -> float:
    """Incentive as 0..1 whether btcli gives a float or a u16."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return f / 65535 if f > 1 else max(0.0, f)


class BtcliChain:
    def __init__(self, netuid: int = 47, btcli: str = "btcli", network: str = "finney",
                 wallet: str | None = None, hotkey: str | None = None, wallet_path: str | None = None,
                 dry_run: bool = False):
        self.netuid, self.btcli, self.network = netuid, btcli, network
        self.wallet, self.hotkey, self.wallet_path, self.dry_run = wallet, hotkey, wallet_path, dry_run

    def _run(self, args: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
        return subprocess.run([self.btcli, *args], capture_output=True, text=True, timeout=timeout)

    def snapshot(self) -> Snapshot:
        r = self._run(["--json", "subnets", "metagraph", str(self.netuid), "--network", self.network])
        if r.returncode != 0:
            raise RuntimeError(f"metagraph read failed: {r.stderr.strip()[:300]}")
        d = json.loads(r.stdout)
        n = len(d["hotkeys"])
        inc = d.get("incentives") or d.get("incentive") or [0] * n   # VERIFY the key name on btcli 11
        neurons = []
        for uid in range(n):
            ax = (d.get("axons") or [{}] * n)[uid] or {}
            neurons.append(Neuron(
                uid=uid, hotkey=d["hotkeys"][uid], coldkey=(d.get("coldkeys") or [""] * n)[uid],
                ip=_ip(ax.get("ip", 0), ax.get("ip_type", 4)), port=int(ax.get("port", 0)),
                validator_permit=bool((d.get("validator_permit") or [False] * n)[uid]),
                stake=(d.get("alpha_stake") or [0] * n)[uid] / 1e9,
                incentive=_frac(inc[uid] if uid < len(inc) else 0),
            ))
        return Snapshot(block=int(d["block"]), neurons=neurons, tao_in=d.get("tao_in", 0) / 1e9,
                        tao_in_emission=d.get("tao_in_emission", 0) / 1e9, owner_hotkey=d.get("owner_hotkey", ""),
                        owner_coldkey=d.get("owner_coldkey", "") or "", alpha_in=(d.get("alpha_in", 0) or 0) / 1e9)

    def weights_args(self, uids: list[int], weights: list[int]) -> list[str]:
        """The btcli call. Same flags as the owner validator's weights call, proven on chain since Nov 13 2026.
        Weights go as fractions that sum to 1, the normal btcli input; the burn-only case is exactly
        `--uids 0 --weights 1`, the proven call. No --raw-u16 or --dry-run: neither flag has been
        checked against btcli 11."""
        total = float(sum(weights)) or 1.0
        pairs = [(u, ("%.8f" % (w / total)).rstrip("0").rstrip(".")) for u, w in zip(uids, weights)]
        pairs = [(u, f) for u, f in pairs if f not in ("", "0")]   # plain decimals, never 1e-05 style
        args = ["weights", "set", "--netuid", str(self.netuid), "--uids", ",".join(str(u) for u, _ in pairs),
                "--weights", ",".join(f for _, f in pairs), "--network", self.network, "--yes"]
        if self.wallet:
            args += ["--wallet", self.wallet]
        if self.hotkey:
            args += ["--wallet-hotkey", self.hotkey]
        if self.wallet_path:
            args += ["--wallet-path", self.wallet_path]
        return args

    def set_weights(self, uids: list[int], weights: list[int]) -> tuple[bool, str]:
        if not uids:
            return False, "no weights to set"
        args = self.weights_args(uids, weights)
        if self.dry_run:   # print what would run; never call btcli
            msg = "dry run, would run: " + " ".join([self.btcli, *args])
            log.info(msg)
            return True, msg
        r = self._run(args, timeout=300)
        out = (r.stdout + r.stderr).strip()
        return r.returncode == 0, out[-800:]


@dataclass
class MockChain:
    neurons: list[Neuron] = field(default_factory=list)
    block: int = 1_000
    tao_in: float = 165.0
    alpha_in: float = 165.0 / 0.005177
    owner_hotkey: str = ""
    owner_coldkey: str = ""
    set_calls: list[tuple[list[int], list[int]]] = field(default_factory=list)

    def snapshot(self) -> Snapshot:
        return Snapshot(block=self.block, neurons=list(self.neurons), tao_in=self.tao_in, alpha_in=self.alpha_in,
                        owner_hotkey=self.owner_hotkey, owner_coldkey=self.owner_coldkey)

    def set_weights(self, uids, weights):
        self.set_calls.append((list(uids), list(weights)))
        return True, "mock"
