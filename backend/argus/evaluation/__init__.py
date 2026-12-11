"""Performance records: how every seat of a council did in every run, and over time.

* :mod:`argus.evaluation.extract` turns a finished run's durable events into one record per seat
  (counts with their denominators, so totals add up exactly) and a ledger of pairwise outcomes.
* :mod:`argus.evaluation.recorder` loads the events, extracts and stores the records at run finalize
  (idempotent: recording a run again replaces its rows for the same ``METRICS_VERSION``).
* :mod:`argus.evaluation.stats` holds the formulas (intervals, calibration, ratings, tests), each
  with the paper it comes from.
* :mod:`argus.evaluation.aggregate` sums records over a window and builds the leaderboard and the
  regression check that the API serves.

No metric here calls a model. See docs/concepts/performance.md.
"""

# Bump whenever a formula or what is counted changes: rows are keyed by it, so old and new numbers
# are never mixed, and a recompute writes rows for the current version beside the old ones.
METRICS_VERSION = 1
