"""Print the validator leaderboard (same as `sn47 leaderboard`)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sn47im.cli import main

sys.exit(main(["leaderboard", *sys.argv[1:]]))
