"""Reported findings against the known real effects of a generated dataset: a comparison of two sets.

The output is a JSON object whose ``findings`` is a list of test IDs; the truth is ``{"effects":
[...]}``. Pure, and never told which condition produced the output.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from argus.research.packs.base import Score

# What a trial that produced no usable report is worth: the bad end of each metric (evidence rule 4).
FAILED: dict[str, float] = {"any_false_finding": 1.0, "recall": 0.0, "fdp": 1.0}


@dataclass(frozen=True)
class Comparison:
    any_false_finding: float
    recall: float | None  # None: the dataset has no real effect to find
    fdp: float  # 0 for an empty report, by definition
    true: tuple[str, ...]
    false: tuple[str, ...]
    missed: tuple[str, ...]


def compare(findings: Iterable[str], effects: Iterable[str]) -> Comparison:
    """Set comparison. A test that is reported twice counts once."""
    reported, real = set(findings), set(effects)
    true, false = reported & real, reported - real
    return Comparison(
        any_false_finding=float(bool(false)),
        recall=len(true) / len(real) if real else None,
        fdp=len(false) / len(reported) if reported else 0.0,
        true=tuple(sorted(true)),
        false=tuple(sorted(false)),
        missed=tuple(sorted(real - reported)),
    )


def read_findings(output: str) -> list[str] | None:
    """The ``findings`` of an output, or None when it holds no such list of texts."""
    try:
        value = json.loads(output)
    except (ValueError, RecursionError):
        return None
    findings = value.get("findings") if isinstance(value, dict) else None
    if not isinstance(findings, list) or not all(isinstance(f, str) for f in findings):
        return None
    return findings


class EffectSet:
    name = "effect_set"
    version = "1.0.0"

    def _score(self, metric: str, value: float | None, detail: dict[str, Any]) -> Score:
        return Score(metric, value, self.name, self.version, detail)

    def scores(self, output: str, truth: Mapping[str, Any], failure: str | None = None) -> list[Score]:
        """Every metric. A failed trial, or an output with no list of findings, scores as a failure."""
        effects = truth["effects"]
        findings = None if failure else read_findings(output)
        if findings is None:
            why = {"failure": failure or "unparseable"}
            values = {**FAILED, "recall": FAILED["recall"] if effects else None}
            return [self._score(metric, value, why) for metric, value in values.items()]
        c = compare(findings, effects)
        sets = {"false": list(c.false), "missed": list(c.missed)}
        return [
            self._score("any_false_finding", c.any_false_finding, sets),
            self._score("recall", c.recall, {"true": list(c.true)}),
            self._score("fdp", c.fdp, {"reported": len(set(findings))}),
        ]

    def score(self, output: str, truth: Mapping[str, Any]) -> Score:
        """The primary metric, ``any_false_finding``."""
        return self.scores(output, truth)[0]


ORACLE = EffectSet()
