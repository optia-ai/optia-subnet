"""SN47 (Optia) incentive mechanism: AI answers, the search data behind them, and a humanizer task."""
__version__ = "1.1.13"
# Protocol 2 (1.1.0) adds the humanizer task. It is additive: miners on protocol 1 still get the data tasks,
# only humanizer jobs need protocol 2. Validators refuse miners below MIN_PROTOCOL for every task.
PROTOCOL_VERSION = 2
MIN_PROTOCOL = 1
