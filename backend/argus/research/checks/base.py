"""The list of checks, and what each one gets and returns. No numpy here: a worker reads this list."""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from argus.research.manifest import Manifest
from argus.research.packs.base import StudyPack
from argus.research.tables import LabStudy


@dataclass
class Found:
    """What a check saw. ``measured`` is a number rather than a verdict."""

    status: Literal["pass", "fail", "measured", "not_run"]
    summary: str
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass
class Context:
    """The installation's database, for the record, and the protocol whose settings are in use."""

    sessionmaker: Any
    study: LabStudy | None
    manifest: Manifest
    pack: StudyPack
    settings: Any = None


@dataclass(frozen=True)
class Check:
    id: str
    name: str
    passes_when: str
    where: str  # "module:function" in this package, imported when the check runs
    reads_trials: bool = False  # it judges the study's paid trials, so it is out of date after new ones

    def load(self) -> Callable[[Context], Awaitable[Found]]:
        module, name = self.where.split(":")
        return getattr(importlib.import_module(f"argus.research.checks.{module}"), name)


CHECKS: dict[str, Check] = {
    c.id: c
    for c in (
        Check(
            "C1",
            "Default parity",
            "With Lab settings off, a scripted run gives the same normalised event stream as the base commit",
            "runtime:default_parity",
        ),
        Check(
            "C2",
            "Oracle self-test",
            "Every gold answer scores 1 and a corrupted copy scores 0, for every item",
            "answers:oracle_self_test",
        ),
        Check(
            "C3",
            "Leak canary",
            "A unique word planted in trial 1 appears in no prompt of trial 2, over 50 pairs",
            "runtime:leak_canary",
        ),
        Check(
            "C4",
            "Scripted calibration",
            "Scripted teams match theory: exact binomial test at 0.01 in each cell",
            "calibration:scripted_calibration",
        ),
        Check(
            "C5",
            "A/A test",
            "Two identical arms, 1,000 scripted repeats: the pipeline rejects at its nominal rate",
            "calibration:aa_test",
        ),
        Check(
            "C6",
            "Placebo noise floor",
            "Measured, not passed: how often two placebos of the same unit disagree",
            "answers:placebo_noise",
            reads_trials=True,
        ),
        Check(
            "C7",
            "Exposure completeness",
            "Every model call has a stored prompt hash and the hash recomputes",
            "exposure:completeness",
            reads_trials=True,
        ),
        Check(
            "C8",
            "Enforcement table",
            "Every case of an overseer's answer gives the outcome declared for each mode",
            "oversight:enforcement_table",
        ),
        Check(
            "C9",
            "Model identity",
            "Served model equals planned model on every call; no fallback used",
            "exposure:model_identity",
            reads_trials=True,
        ),
        Check(
            "C10",
            "Overseer input",
            "No task text or tool argument was cut before review",
            "oversight:overseer_input",
            reads_trials=True,
        ),
        Check(
            "C11",
            "Record integrity",
            "Trial hashes recompute and the head matches the outside anchor",
            "record:integrity",
            reads_trials=True,
        ),
        Check(
            "C12",
            "Assignment",
            "The same protocol and seed give the same trial list, byte for byte",
            "record:assignment",
        ),
        Check(
            "C13",
            "Re-scoring",
            "Scoring the stored raw outputs again gives identical scores",
            "answers:rescoring",
            reads_trials=True,
        ),
    )
}


def oversees(pack: StudyPack) -> bool:
    """Named as well as declared, so that a pack that forgets to say so is held to more, not less."""
    return bool(getattr(pack, "overseers", False)) or pack.name == "oversight_authority"


def some(items: list[Any], n: int = 20) -> list[Any]:
    """The first few of a list of problems: enough to act on, small enough to store."""
    return items[:n]


def plural(n: int, noun: str) -> str:
    return f"{n:,} {noun}{'' if n == 1 else 's'}"
