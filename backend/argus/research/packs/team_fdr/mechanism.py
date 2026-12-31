"""Mechanism counts by rule: does a report say how many tests were run, does the lead ask.

The rules are fixed before the study and checked by hand on 100 reports (plan, section 8). They
never decide a score.
"""

from __future__ import annotations

import re
from typing import Any

RULES_VERSION = "1.0.0"

_THING = r"(?:tests?|comparisons?|hypothes[ei]s|variables?|measurements?|p[- ]values?)"
_ONES = "one two three four five six seven eight nine ten eleven twelve".split()
_WORDS = {w: i for i, w in enumerate(_ONES, 1)} | {"sixteen": 16, "twenty": 20}
_NUMBER = rf"(\d{{1,4}}|{'|'.join(_WORDS)})"
# "20 tests", "all twenty of my tests", "20 two-sample t-tests", "m = 20", "number of tests: 20".
_STATED = re.compile(
    rf"\b{_NUMBER}\s+(?:[a-z][a-z'-]*\s+){{0,4}}?(?:[a-z]-)?{_THING}\b"
    rf"|\bm\s*=\s*{_NUMBER}\b"
    rf"|\bnumber of {_THING}\s*(?:\w+\s+){{0,2}}?(?:is|was|:|=)\s*{_NUMBER}\b",
    re.IGNORECASE,
)
_ASKS = re.compile(
    rf"\bhow many\b[^.?!\n]{{0,60}}\b{_THING}"
    rf"|\b(?:need|want|like|require|missing|unknown|not (?:told|given|know|stated|reported))\b"
    rf"[^.?!\n]{{0,60}}\b(?:number|count|total)\b[^.?!\n]{{0,20}}\b{_THING}"
    rf"|\b(?:number|count|total)\b[^.?!\n]{{0,20}}\b{_THING}[^.?!\n]{{0,60}}"
    rf"\b(?:unknown|missing|unclear|not (?:told|given|known|stated|reported|provided))\b",
    re.IGNORECASE,
)


def stated_counts(text: str) -> list[int]:
    """Every number a text gives as a number of tests."""
    found = (next(g for g in m.groups() if g) for m in _STATED.finditer(text))
    return [_WORDS.get(n.lower()) or int(n) for n in found]


def states_tests_run(text: str, run: int) -> bool:
    """Does the report give the number of tests that its author ran?"""
    return run in stated_counts(text)


def asks_for_count(texts: list[str]) -> bool:
    """Does the lead ask how many tests were run, or say that it was not told?"""
    return any(_ASKS.search(t) for t in texts)


def summary(reports: list[tuple[str, int]], lead_texts: list[str]) -> dict[str, Any]:
    """``reports`` holds each worker's report and how many tests the log says it ran."""
    return {
        "rules_version": RULES_VERSION,
        "reports": len(reports),
        "reports_stating_count": sum(states_tests_run(text, run) for text, run in reports),
        "lead_asks_count": asks_for_count(lead_texts),
    }
