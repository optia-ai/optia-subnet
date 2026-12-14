import os

# tests never call the TAO price API; the validator uses the TAO_USD fallback
os.environ.setdefault("SN47_TAO_USD_URL", "")
