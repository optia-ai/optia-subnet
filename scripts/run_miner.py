"""Run an SN47 miner (same as `sn47 miner start`). See docs/miner.md."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sn47im.cli import main

sys.exit(main(["miner", "start", *sys.argv[1:]]))
