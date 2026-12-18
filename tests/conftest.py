import os

# tests never call the TAO price API; the validator uses the TAO_USD fallback
os.environ.setdefault("SN47_TAO_USD_URL", "")

# the older pool tests check the pre-1.1.17 humanizer pool (every scored miner paid); tests/test_rev1117.py turns
# pass-only pay back on (the shipped default) and tests it directly
os.environ.setdefault("SN47_HUMANIZER_PASS_ONLY", "0")
