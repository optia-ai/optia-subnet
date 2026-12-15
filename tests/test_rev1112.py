"""1.1.12: rounds overlap, so one slow job (a slow miner, a slow proxy) no longer holds up the next round."""
from __future__ import annotations

import asyncio
import time

from bittensor_wallet import Keypair

from sn47im.chain import MockChain, Neuron, Snapshot
from sn47im.config import Config
from sn47im.jobs import JobFactory
from sn47im.validator.core import Validator

V = Keypair.create_from_uri("//Alice")


def _validator(tmp_path, in_flight: int):
    class Chain(MockChain):
        def snapshot(self):
            time.sleep(0.05)                       # a blocking chain read (btcli): runs in a thread
            return Snapshot(block=self.block, neurons=list(self.neurons), tao_in=self.tao_in)
    chain = Chain(neurons=[Neuron(0, "owner"), Neuron(1, "m", ip="8.8.8.8", port=8091)])
    cfg = Config()
    cfg.ROUND_INTERVAL_S, cfg.ROUNDS_IN_FLIGHT, cfg.JOBS_PER_ROUND = 0.0, in_flight, 1
    v = Validator(keypair=V, chain=chain, jobs=JobFactory([{"prompt": "q", "candidates": []}], cfg=cfg), transport=None,
                  state_dir=str(tmp_path), cfg=cfg)
    starts, live = [], {"now": 0, "max": 0}

    async def refresh(miners):
        return None

    async def slow_job(job, miners):
        starts.append(time.monotonic())
        live["now"] += 1
        live["max"] = max(live["max"], live["now"])
        await asyncio.sleep(0.6)                  # the slow miner
        live["now"] -= 1
        return {"job": job.job_id}
    v.refresh_caps = refresh
    v.run_job = slow_job
    v.serves = lambda n, j: True
    return v, chain, starts, live


def test_rounds_overlap_up_to_the_limit(tmp_path):
    v, chain, starts, live = _validator(tmp_path, 3)
    t0 = time.monotonic()
    asyncio.run(v.run_forever(rounds=3))
    took = time.monotonic() - t0
    assert len(starts) == 3 and live["max"] == 3                    # all three rounds' jobs ran at the same time
    assert took < 1.2                                               # not 3 x 0.6 s one after another
    assert chain.set_calls                                          # weights still set at the end of a round


def test_one_in_flight_is_the_old_loop(tmp_path):
    v, _, starts, live = _validator(tmp_path, 1)
    asyncio.run(v.run_forever(rounds=2))
    assert len(starts) == 2 and live["max"] == 1 and starts[1] - starts[0] >= 0.55
