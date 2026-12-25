import os

# tests never call the TAO price API; the validator uses the TAO_USD fallback
os.environ.setdefault("SN47_TAO_USD_URL", "")

# the older pool tests check the pre-1.1.17 humanizer pool (every scored miner paid); tests/test_rev1117.py turns
# pass-only pay back on (the shipped default) and tests it directly
os.environ.setdefault("SN47_HUMANIZER_PASS_ONLY", "0")

# the older allocation tests check the 1.1.x fair-pay pools with no burn; tests/test_rev120.py turns the 1.2.0
# slot-share pot, Humanizer gate, top-10 curve and 65% burn back on (the shipped defaults) and tests them directly
os.environ.setdefault("SN47_MINER_PAY_SLOT_SHARE", "0")
os.environ.setdefault("SN47_BURN_FORCE", "0")
