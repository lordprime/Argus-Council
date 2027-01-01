"""What was recorded about each trial, as one table of numbers: its outcomes, every other score, what it
cost, how long it took and what happened in it. Correlations are made from this table and nothing else.

Only trials that ended with a result are in it. A number that does not exist stays missing: it is never
taken for 0, except where the protocol says what a failed trial is worth.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray

from argus.research.manifest import Contrast, Manifest
from argus.research.results import trial_value
from argus.research.tables import LabAttempt, LabScore, LabTrial

Kind = Literal["number", "binary", "category"]
Floats = NDArray[np.float64]
Ints = NDArray[np.int64]

DISAGREEMENT = "disagreement"
# Columns of an exported table: a recorded number that has the name of one goes by another.
RESERVED = ("round", "order_index", "unit", "arm", "model_key", "replicate", "data_class")
# Factors of the design. The first three belong to an item, the others to a trial of it.
OF_ITEM = ("dataset", "world", "stratum")
OF_TRIAL = ("model", "condition")
FACTORS = (*OF_ITEM, *OF_TRIAL)
# What the Lab itself records about a trial, whatever the study.
BUILT_IN = {
    "cost": "Cost in USD",
    "tokens": "Tokens read and written",
    "tokens_in": "Tokens read",
    "tokens_out": "Tokens written",
    "seconds": "Seconds the last attempt took",
    "attempts": "Attempts at the trial",
    "failed": "The trial failed",
}
_LABELS = {
    "fdp": "False discovery proportion",
    "turns": "Turns the agents took",
    "calls": "Tools the agents called",
    "reviews": "Reviews the overseer made",
    "flags": "Objections the overseer raised",
    "corrections": "Turns the overseer did not let pass",
    "sent": "Findings sent to the lead",
    "filed": "Findings the lead filed",
}
# A number and others that are worked out from it: their correlation is arithmetic.
COMPUTED: dict[str, tuple[str, ...]] = {
    "tokens": ("tokens_in", "tokens_out"),
    "cost": ("tokens", "tokens_in", "tokens_out"),
}


@dataclass(frozen=True)
class Measure:
    name: str
    label: str
    kind: Kind
    levels: tuple[str, ...] = ()  # of a category


@dataclass
class Measures:
    """One row per finished trial. ``values`` has a column for each name in ``columns``."""

    columns: list[str]
    values: Floats
    about: dict[str, Measure]
    trials: list[LabTrial]
    outcomes: tuple[str, ...]
    disagreement_of: str | None  # the outcome whose spread within an item is ``disagreement``
    computed: dict[str, tuple[str, ...]] = field(default_factory=dict)
    levels: dict[str, list[str]] = field(default_factory=dict)  # factor -> each trial's level ("": none)

    def column(self, name: str) -> Floats:
        """One number per trial. An indicator ("dataset=gsm8k") is 1 on its level and 0 on the others."""
        if name in self.columns:
            return self.values[:, self.columns.index(name)]
        factor, _, level = name.partition("=")
        return np.array([math.nan if own == "" else float(own == level) for own in self.levels[factor]])

    def label(self, name: str) -> str:
        if name in self.about:
            return self.about[name].label
        factor, _, level = name.partition("=")
        return f"{self.about[factor].label} is {level}" if factor in self.about else name

    def expand(self, name: str) -> list[str]:
        """A bare factor stands for its indicators. With two levels one says it all: the other is its
        mirror image."""
        about = self.about.get(name)
        if about is None or about.kind != "category":
            return [name]
        levels = about.levels[:1] if len(about.levels) == 2 else about.levels
        return [f"{name}={level}" for level in levels]

    def known(self, name: str) -> bool:
        if name in self.about:
            return self.about[name].kind != "category"
        factor, _, level = name.partition("=")
        return factor in self.levels and level in self.about[factor].levels


def factor_of(name: str) -> str | None:
    """The factor an indicator or a bare factor name belongs to."""
    head = name.partition("=")[0]
    return head if head in FACTORS else None


def finite(value: Any) -> float:
    """A recorded number, or missing. Texts and lists that a pack may record are no numbers."""
    if not isinstance(value, bool | int | float):
        return math.nan
    number = float(value)
    return number if math.isfinite(number) else math.nan


def base_outcome(m: Manifest) -> str | None:
    """The outcome of the first primary contrast, when it is yes or no."""
    first: Contrast | None = next(iter(m.primary.contrasts), None)
    if first is None or first.outcome not in m.outcomes or m.outcomes[first.outcome].type != "binary":
        return None
    return first.outcome


def seconds(started: datetime | None, finished: datetime | None) -> float:
    if started is None or finished is None:
        return math.nan
    return (finished.replace(tzinfo=None) - started.replace(tzinfo=None)).total_seconds()


def dataset_of(t: LabTrial) -> str:
    """Generated data has no benchmark: its world stands in for one."""
    return t.dataset or t.world


def table(
    trials: Iterable[LabTrial],
    attempts: Iterable[LabAttempt],
    scores: Mapping[uuid.UUID, Sequence[LabScore]],
    m: Manifest,
    computed: Mapping[str, tuple[str, ...]] | None = None,
) -> Measures:
    """Every number there is about the finished trials. ``scores`` holds those of each trial's last scored
    attempt, as :func:`argus.research.results._load` reads them. Void trials and trials that have not
    ended are left out. ``computed`` adds a pack's own entries to :data:`COMPUTED`."""
    done = [t for t in trials if t.state == "done"]
    tried: dict[uuid.UUID, list[LabAttempt]] = {}
    for a in attempts:
        tried.setdefault(a.trial_id, []).append(a)
    rows: list[dict[str, float]] = []
    other = {s.metric for t in done for s in scores.get(t.id, ())} - set(m.outcomes)
    recorded: set[str] = set()
    for t in done:
        given = scores.get(t.id, ())
        row = {
            name: finite(trial_value(m, t, given, name, o.oracle)) if o.world in (None, t.world) else math.nan
            for name, o in m.outcomes.items()
        }
        for s in given:
            if s.metric not in m.outcomes:
                row[s.metric] = finite(s.value)
        usage = t.usage or {}
        read, written = finite(usage.get("input_tokens")), finite(usage.get("output_tokens"))
        mine = sorted(tried.get(t.id, ()), key=lambda a: a.number)
        built_in = {
            "cost": finite(t.cost_usd),
            "tokens": read + written,
            "tokens_in": read,
            "tokens_out": written,
            "seconds": seconds(mine[-1].started_at, mine[-1].finished_at) if mine else math.nan,
            "attempts": finite(t.attempts),
            "failed": float(bool(t.failure)),
        }
        row |= {k: v for k, v in built_in.items() if k not in m.outcomes and k not in other}
        scored = given[0].attempt_id if given else None
        said = next((a.detail.get("measures") for a in mine if a.id == scored), None)
        for name, value in (said if isinstance(said, dict) else {}).items():
            if not math.isnan(number := finite(value)):
                row[free_name(name, m, other)] = number
                recorded.add(free_name(name, m, other))
        rows.append(row)
    names = [*m.outcomes, *sorted(other)]
    names += [n for n in BUILT_IN if n not in names]
    names += sorted(recorded - set(names))
    values = np.array([[row.get(n, math.nan) for n in names] for row in rows]).reshape(len(rows), len(names))
    out = Measures(names, values, {}, done, tuple(m.outcomes), base_outcome(m))
    out.computed = {**COMPUTED, **(computed or {})}
    for i, name in enumerate(names):
        out.about[name] = Measure(name, _label(name), _kind(name, m, values[:, i]))
    if out.disagreement_of is not None and DISAGREEMENT not in out.about:
        label = f"How far an item's trials disagree on {_words(out.disagreement_of)}"
        out.about[DISAGREEMENT] = Measure(DISAGREEMENT, label, "number")
    out.levels = {
        "dataset": [dataset_of(t) for t in done],
        "world": [t.world for t in done],
        "stratum": [t.stratum for t in done],
        "model": [t.model_key for t in done],
        "condition": [t.arm for t in done],
    }
    order = {"model": [p.key for p in m.models], "condition": list(m.conditions), "world": list(m.worlds)}
    for factor in FACTORS:
        found = set(out.levels[factor]) - {""}
        first = [level for level in order.get(factor, ()) if level in found]
        levels = (*first, *sorted(found - set(first)))
        if levels and factor not in out.about:
            out.about[factor] = Measure(factor, factor.capitalize(), "category", levels)
    return out


def free_name(name: str, m: Manifest, scored: Collection[str]) -> str:
    """The name a recorded number goes by: its own, unless something else has it."""
    taken = name in m.outcomes or name in scored or name in BUILT_IN
    taken = taken or name in (*FACTORS, *RESERVED, DISAGREEMENT) or "=" in name
    return f"recorded:{name}" if taken else name


def _words(name: str) -> str:
    return name.replace("_", " ")


def _label(name: str) -> str:
    return BUILT_IN.get(name) or _LABELS.get(name) or _words(name)[:1].upper() + _words(name)[1:]


def _kind(name: str, m: Manifest, values: Floats) -> Kind:
    if name in m.outcomes:
        return "binary" if m.outcomes[name].type == "binary" else "number"
    if name == "failed":
        return "binary"
    there = values[~np.isnan(values)]
    whole = name not in BUILT_IN and name not in _LABELS
    return "binary" if whole and len(there) and np.isin(there, (0.0, 1.0)).all() else "number"


# ---------------------------------------------------------------- pairs that say nothing, whatever the data
def refusal(
    x: str,
    y: str,
    *,
    points: str = "item",
    within: bool = False,
    outcomes: Collection[str] = (),
    disagreement_of: str | None = None,
    computed: Mapping[str, tuple[str, ...]] = COMPUTED,
) -> str | None:
    """Why two measures cannot be correlated, as far as it can be told without data; None: they may be.

    A protocol can be checked with it before anything has run (``outcomes=m.outcomes``,
    ``disagreement_of=base_outcome(m)``).
    """
    if x == y:
        return f"{x} is paired with itself."
    fx, fy = factor_of(x), factor_of(y)
    if fx is not None and fx == fy:
        return f"{x} and {y} are two levels of one factor: where one holds, the other cannot."
    if fx is not None and fy is not None:
        return f"The design sets {fx} and {fy} on purpose, so their correlation says nothing about the runs."
    for a, b in ((x, y), (y, x)):
        if b in computed.get(a, ()):
            return f"{a} is worked out from {b}, so their correlation is arithmetic."
        if a == DISAGREEMENT and b == disagreement_of:
            return f"{a} is worked out from {b}, so their correlation is arithmetic."
        if a == "failed" and b in outcomes:
            return f"A failed trial gets its {b} from the protocol, so the two move together by rule."
        if a == DISAGREEMENT and within:
            return "An item has one number for disagreement, so nothing varies among its trials."
    factor = fx or fy
    if factor is None:
        return None
    if within:
        if factor in OF_ITEM:
            return f"Every trial of an item has the same {factor}, so nothing varies among its trials."
        return None
    if factor in OF_TRIAL:
        return (
            f"The design runs every item under every {factor}, so {factor} does not vary between "
            + ("items" if points == "item" else f"{points}s")
            + ". Ask for it among the trials of an item (within)."
        )
    if points != "item" and not (points == "dataset" and factor == "world"):
        return f"{factor} describes an item, so it needs one point per item."
    return None
