"""Run the SN47 validator (same as `sn47 validator start`). See docs/validator.md."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sn47im.cli import main

sys.exit(main(["validator", "start", *sys.argv[1:]]))
