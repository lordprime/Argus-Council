"""Correlations between recorded measures, computed from stored trials and stored as results.

Two kinds, and which one a number belongs to is settled before it is computed. The pairs a frozen
protocol names, on a confirmatory or replication stage, are registered. Everything else is exploratory
for good, is corrected over its whole family, and says how many pairs were looked at (evidence rule 8).
Rounds stand side by side and are never added up.

Every function works in the caller's transaction and does not commit.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import uuid
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import cached_property
from typing import Any, Literal, Protocol

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from argus.core.errors import ArgusError
from argus.db.base import utcnow
from argus.research import corr, measures, results, stats
from argus.research import correlation_text as texts
from argus.research.correlation_models import (
    BasisOut,
    CorrelationRow,
    CorrelationsOut,
    FamilyOut,
    MeasureOut,
    MeasuresOut,
    PointOut,
    PointsOut,
    RoundValue,
    SplitOut,
)
from argus.research.correlation_text import NOT_CAUSE, family_text
from argus.research.manifest import Pair
from argus.research.measures import DISAGREEMENT, FACTORS, Floats, Ints, Measures
from argus.research.record import utc
from argus.research.results import NoSuchStage, StageBlinded, short_id
from argus.research.tables import LabAttempt, LabResult, LabSeries, LabStage, LabStudy, LabTrial

__all__ = [
    "CorrelationRefused",
    "NoSuchStage",
    "Request",
    "StageBlinded",
    "compute",
    "compute_planned",
    "compute_series",
    "export_files",
    "measures_view",
    "points",
    "read",
    "read_series",
]

KIND = "correlation"
REGISTERED_RESAMPLES, EXPLORATORY_RESAMPLES = 10_000, 2_000
MAX_TESTS = 5_000  # in one family
NAMED = ("registered", "planned")  # the families whose pairs stand in the protocol
MAX_POINTS = 2_000  # shown in one plot
REGISTERED_STAGES = ("confirm", "replicate")
SPLITS = ("dataset", "model", "condition")
ADJUSTMENTS = {"holm": "Holm", "benjamini_hochberg": "Benjamini-Hochberg", "none": "none"}
_PLURAL = {
    "item": "items",
    "dataset": "datasets",
    "round": "rounds",
    "model": "models",
    "condition": "conditions",
}


class CorrelationRefused(ArgusError):
    """A request that cannot be computed as it stands."""

    status_code = 422
    code = "correlation_refused"


class TooMany(CorrelationRefused):
    """More pairs, methods and splits than one family may have."""


@dataclass(frozen=True)
class Request:
    """What to correlate. ``planned`` takes everything from the protocol, so it goes alone."""

    pairs: Literal["planned", "all"] | Sequence[tuple[str, str]] = "planned"
    by: tuple[str, ...] = ()
    points: str = "item"
    within: bool = False
    conditions: tuple[str, ...] | None = None
    method: tuple[str, ...] | None = None
    correction: str | None = None


class Run(Protocol):
    """Does the arithmetic away from the event loop (``asyncio.to_thread``, or the server's queue)."""

    def __call__[T](self, fn: Callable[[], T], /) -> Awaitable[T]: ...


# ---------------------------------------------------------------- one stage, read once
@dataclass(frozen=True)
class Selection:
    """Which trials, and what one point of them is. Its pairs share one set of random draws."""

    conditions: tuple[str, ...]
    points: str = "item"
    within: bool = False
    split: tuple[str, str] | None = None

    def key(self) -> str:
        # Sorted: a database may hand the protocol's conditions back in an order of its own.
        return json.dumps([sorted(self.conditions), self.points, self.within, self.split])


@dataclass
class _Book:
    """A stage's trials with everything that was measured, and what was worked out from them so far."""

    d: results._Data
    m: Measures
    hashes: dict[str, str] = field(default_factory=dict)

    @property
    def stage(self) -> LabStage:
        return self.d.stage

    def usual_conditions(self) -> tuple[str, ...]:
        """The conditions of every item. One that the design gives to some items only would make the
        averages of those items averages of something else, so it is used where it is named."""
        planned = Counter[str]()
        for arm in {(t.unit, t.arm) for t in self.d.trials}:
            planned[arm[1]] += 1
        most = max(planned.values(), default=0)
        found = [a for a in self.d.manifest.conditions if planned[a] == most]
        return tuple(found or sorted(planned))

    def query(self, s: Selection) -> dict[str, Any]:
        """The filter that finds the trials again (results._select, bundle_verify.selected)."""
        stage = self.stage
        out: dict[str, Any] = {
            "study_id": str(stage.study_id),
            "protocol_id": str(stage.protocol_id),
            "stage": stage.stage,
            "repeat": stage.repeat,
            "metrics": self.metrics,
            "world": None,
            "arms": list(s.conditions),
            "model_key": results.ALL_MODELS,
        }
        if s.split is None:
            return out
        by, level = s.split
        if by == "condition":
            out["arms"] = [level]
        elif by == "model":
            out["model_key"] = level
        elif any(t.dataset == level for t in self.d.trials):
            out["dataset"] = level
        else:  # generated data: the world stands in for a benchmark (measures.dataset_of)
            out["world"] = level
        return out

    @cached_property
    def metrics(self) -> list[str]:
        """Every score a number here may rest on."""
        stored = {score.metric for given in self.d.scores.values() for score in given}
        return sorted(stored | set(self.m.outcomes))

    def trial_hash(self, query: dict[str, Any]) -> str:
        key = json.dumps(query, sort_keys=True)
        if key not in self.hashes:
            self.hashes[key] = results._set_hash(self.d, query)
        return self.hashes[key]

    def rows(self, s: Selection) -> Ints:
        """Which rows of the table the selection has."""
        keep = np.isin(np.array(self.m.levels["condition"]), s.conditions)
        if s.split is not None:
            keep &= np.array(self.m.levels[s.split[0]]) == s.split[1]
        return np.flatnonzero(keep)

    def levels(self, factor: str, s: Selection) -> list[str]:
        own = self.m.levels[factor]
        there = {own[i] for i in self.rows(s)}
        about = self.m.about.get(factor)
        return [level for level in (about.levels if about else ()) if level in there]


async def _book(db: AsyncSession, d: results._Data) -> _Book:
    query = (
        select(LabAttempt)
        .join(LabTrial, LabTrial.id == LabAttempt.trial_id)
        .where(LabTrial.stage_id == d.stage.id)
        .order_by(LabAttempt.number)
        .execution_options(populate_existing=True)
    )
    attempts = list((await db.execute(query)).scalars())
    computed = getattr(d.pack, "computed_from", None)  # packs.base.PackHooks

    def build() -> _Book:
        return _Book(d, measures.table(d.trials, attempts, d.scores, d.manifest, computed))

    return await asyncio.to_thread(build)


async def _open(db: AsyncSession, study: LabStudy, stage: str, repeat: int) -> _Book:
    return await _book(db, await results._open(db, await results._stage_row(db, study, stage, repeat)))


# ---------------------------------------------------------------- one value per point
@dataclass
class Points:
    labels: list[str]
    groups: list[str]
    values: Floats  # (point, column)


def _codes(values: Iterable[Any]) -> tuple[list[str], Ints]:
    names, codes = np.unique(
        np.array([str(v) for v in values], dtype=object).astype(str), return_inverse=True
    )
    return [str(n) for n in names], codes.astype(np.int64)


def _means(key: Ints, values: Floats) -> tuple[Ints, Floats]:
    """The mean of each column by ``key``, over what there is."""
    keys, place = np.unique(key, return_inverse=True)
    there = ~np.isnan(values)
    out = np.full((len(keys), values.shape[1]), np.nan)
    for c in range(values.shape[1]):
        here = there[:, c]
        counts = np.bincount(place[here], minlength=len(keys))
        sums = np.bincount(place[here], values[here, c], minlength=len(keys))
        np.divide(sums, counts, out=out[:, c], where=counts > 0)
    return keys, out


def _raw(m: Measures, rows: Ints, columns: Sequence[str]) -> Floats:
    out = np.full((len(rows), len(columns)), np.nan)
    for c, name in enumerate(columns):
        if name != DISAGREEMENT:  # an item has it, a trial has not
            out[:, c] = m.column(name)[rows]
    return out


def points_of(m: Measures, rows: Ints, columns: Sequence[str], points: str) -> Points:
    """The table of a correlation. An item's value is the mean of its trials: replicates first, then
    models, then conditions, so nothing counts more for having been run more often. A dataset, model or
    condition is the mean of its items."""
    trials = [m.trials[i] for i in rows]
    values = _raw(m, rows, columns)
    units, unit = _codes(t.unit for t in trials)
    _, arm = _codes(t.arm for t in trials)
    _, model = _codes(t.model_key for t in trials)
    names, level = [""], np.zeros(len(trials), dtype=np.int64)
    if points not in ("item", "round"):
        names, level = _codes(m.levels[points][i] for i in rows)
    arms, models = int(arm.max(initial=0)) + 1, int(model.max(initial=0)) + 1

    item = level * max(1, len(units)) + unit
    key, means = _means((item * arms + arm) * models + model, values)
    key, means = _means(key // models, means)
    key, means = _means(key // arms, means)
    if DISAGREEMENT in columns and m.disagreement_of is not None:
        base = m.column(m.disagreement_of)[rows][:, None]
        there = ~np.isnan(base[:, 0])
        spread = 1.0 - np.abs(2.0 * _means(item, base)[1][:, 0] - 1.0)
        runs = np.bincount(np.searchsorted(key, item[there]), minlength=len(key))
        spread[runs < 2] = np.nan
        means[:, list(columns).index(DISAGREEMENT)] = spread
    if points == "item":
        dataset = {t.unit: measures.dataset_of(t) for t in trials}
        labels = [units[k % max(1, len(units))] for k in key]
        return Points(labels, [dataset[u] for u in labels], corr.tidy(means))
    key, means = _means(key // max(1, len(units)), means)
    return Points([names[k] for k in key], ["" for _ in key], corr.tidy(means))


# ---------------------------------------------------------------- which correlations
@dataclass(frozen=True)
class Test:
    x: str
    y: str
    method: str  # pearson | spearman
    selection: Selection
    refused: str | None = None  # known without the data


@dataclass
class Found:
    test: Test
    method: str  # as a statistician names it
    estimate: corr.Estimate | None
    refused: str | None
    n: int


def _refusal(m: Measures, x: str, y: str, s: Selection) -> str | None:
    for name in (x, y):
        if not m.known(name):
            return f"There is no measure called {name} here."
    return measures.refusal(
        x,
        y,
        points=s.points,
        within=s.within,
        outcomes=m.outcomes,
        disagreement_of=m.disagreement_of,
        computed=m.computed,
    )


def _selections(book: _Book, base: Selection, by: Iterable[str]) -> list[Selection]:
    """The selection itself, then each level of what it is split by. A split with one level would be
    the same numbers once more."""
    out = [base]
    for factor in by:
        if factor not in SPLITS or factor == base.points:
            continue
        levels = book.levels(factor, base)
        if len(levels) > 1:
            out += [replace(base, split=(factor, level)) for level in levels]
    return out


def _varies(name: str, s: Selection) -> bool:
    """Can an indicator still vary inside a split?"""
    factor = measures.factor_of(name)
    if factor is None or s.split is None:
        return True
    return factor != s.split[0] and not (factor == "world" and s.split[0] == "dataset")


def _named(
    book: _Book, pairs: Sequence[Pair], default: str, methods: Sequence[str], by: Sequence[str]
) -> list[Test]:
    """The tests of pairs that somebody named, refused ones included: a pair that turned out to be
    impossible was still asked for, and a mistake in a frozen protocol must not close the rest of it."""
    out: list[Test] = []
    seen: set[Any] = set()
    for pair in pairs:
        conditions = tuple(pair.conditions) if pair.conditions is not None else book.usual_conditions()
        unknown = [c for c in conditions if c not in book.d.manifest.conditions]
        nothing = f"There is no condition called {unknown[0]} with trials of its own." if unknown else None
        base = Selection(conditions, "item" if pair.within else pair.points or default, pair.within)
        for s in _selections(book, base, by):
            for x, y in itertools.product(book.m.expand(pair.x), book.m.expand(pair.y)):
                if not (_varies(x, s) and _varies(y, s)):
                    continue
                for method in ("pearson",) if pair.within else methods:
                    # The same two measures the other way round are the same correlation.
                    if (key := (frozenset((x, y)), method, s)) not in seen:
                        seen.add(key)
                        out.append(Test(x, y, method, s, nothing or _refusal(book.m, x, y, s)))
    return out


def _everything(
    book: _Book,
    base: Selection,
    methods: Sequence[str],
    by: Sequence[str],
    rounds: Sequence[_Book] | None = None,
) -> list[Test]:
    """Every pair that can say something, in every split. A pair that cannot is no test."""
    m = book.m
    out: list[Test] = []
    wanted = book.d.manifest.record
    names = [n for n in m.columns if wanted is None or n in wanted]
    if DISAGREEMENT in m.about and not base.within and (wanted is None or DISAGREEMENT in wanted):
        names.append(DISAGREEMENT)
    for s in _selections(book, base, by):
        rows = book.rows(s)
        columns = names + [n for f in FACTORS if f in m.about for n in m.expand(f) if _varies(n, s)]
        if s.within:
            values, units = _raw(m, rows, columns), _units(m, rows)
            what = "items"
        else:
            got = _round_points(rounds or [book], s, columns) if s.points == "round" else None
            got = got or points_of(m, rows, columns, s.points)
            values, units, what = got.values, None, _PLURAL[s.points]
        useful, mirrors = [], set()
        for c, name in enumerate(columns):
            v = values[:, c]
            if corr.why_not(v, v, (name, name), what, units) is not None:
                continue
            if measures.factor_of(name) is not None:
                # Two factors that divide the items alike are one: "dataset" and "world" may be.
                if v.tobytes() in mirrors:
                    continue
                mirrors |= {v.tobytes(), (1.0 - v).tobytes()}
            useful.append((name, v))
        for (x, a), (y, b) in itertools.combinations(useful, 2):
            if _refusal(m, x, y, s) is None and corr.why_not(a, b, (x, y), what, units) is None:
                binary = not s.within and corr.name_of(a, b, "pearson") == "phi"
                some = ("pearson",) if s.within or binary else methods
                out += [Test(x, y, method, s) for method in some]
            if len(out) > MAX_TESTS:
                raise TooMany(
                    f"That is more than {MAX_TESTS:,} correlations at once. Leave out a split, or name the "
                    "pairs you want"
                )
    return out


def _units(m: Measures, rows: Ints) -> list[str]:
    return [m.trials[i].unit for i in rows]


# ---------------------------------------------------------------- the numbers
def _solve(
    tests: Sequence[Test], table: Callable[[Selection, list[str]], Points | tuple[Floats, list[str]]],
    label: Callable[[str], str], seed: Callable[[Selection], int], resamples: int,
) -> list[Found]:  # fmt: skip
    """Work out the tests, those of one selection together."""
    out: list[Found | None] = [None] * len(tests)
    groups: dict[Selection, list[int]] = defaultdict(list)
    for at, test in enumerate(tests):
        groups[test.selection].append(at)
    for s, members in groups.items():
        columns = sorted(
            {n for at in members if tests[at].refused is None for n in (tests[at].x, tests[at].y)}
        )
        place = {name: c for c, name in enumerate(columns)}
        got = table(s, columns)
        values, units = (got.values, None) if isinstance(got, Points) else got
        jobs: dict[str, list[int]] = defaultdict(list)
        for at in members:
            test = tests[at]
            if test.refused is not None:
                name = "repeated_measures" if s.within else test.method
                out[at] = Found(test, name, None, test.refused, 0)
                continue
            x, y = values[:, place[test.x]], values[:, place[test.y]]
            both = ~np.isnan(x) & ~np.isnan(y)
            why = corr.why_not(x, y, (label(test.x), label(test.y)), _PLURAL[s.points], units)
            name = "repeated_measures" if s.within else corr.name_of(x[both], y[both], test.method)  # type: ignore[arg-type]
            if why is not None:
                name = "repeated_measures" if s.within else test.method
                n = int(both.sum()) if units is None else _repeated(units, both)
                out[at] = Found(test, name, None, why, n)
            else:
                out[at] = Found(test, name, None, None, 0)
                jobs[test.method].append(at)
        for method, ats in jobs.items():
            pairs = [(place[tests[at].x], place[tests[at].y]) for at in ats]
            how: dict[str, Any] = {"resamples": resamples, "seed": seed(s)}
            if units is not None:
                found = corr.within(values, units, pairs, **how)
            else:
                found = corr.between(values, pairs, method, **how)  # type: ignore[arg-type]
            for at, estimate in zip(ats, found, strict=True):
                row = out[at]
                assert row is not None and estimate is not None
                row.estimate, row.n = estimate, estimate.n
    return _one_phi([f for f in out if f is not None])


def _repeated(units: Sequence[str], both: Any) -> int:
    return sum(n > 1 for n in Counter(u for u, b in zip(units, both, strict=True) if b).values())


def _one_phi(found: list[Found]) -> list[Found]:
    """On two yes-or-no measures Spearman's number is Pearson's: one row, not two."""
    phi = {(f.test.x, f.test.y, f.test.selection) for f in found if f.method == "phi"}
    return [f for f in found if f.method == "phi" or (f.test.x, f.test.y, f.test.selection) not in phi]


@dataclass(frozen=True)
class Plan:
    """A family: tests that are corrected together, and how they came to be made."""

    kind: str  # registered | planned | explore | asked
    correction: str
    request: str  # equal for the same request made again
    why: str = ""  # a planned pair that is not registered: why not
    everything: bool = False
    note: str = ""  # what was left out of it

    @property
    def resamples(self) -> int:
        return REGISTERED_RESAMPLES if self.kind in ("registered", "planned") else EXPLORATORY_RESAMPLES


def _contrast_id(f: Found) -> str:
    s, method = f.test.selection, "phi" if f.method == "phi" else f.test.method
    text = f"{f.test.x}~{f.test.y}|{'within' if s.within else method}|{s.points}"
    if s.split is not None:
        text += f"|{s.split[0]}={s.split[1]}"
    used = hashlib.sha256(json.dumps(sorted(s.conditions)).encode()).hexdigest()[:6]
    return short_id(f"{text}|{used}")


_METHODS = {
    "pearson": "Pearson's correlation",
    "spearman": "Spearman's rank correlation",
    "phi": "phi coefficient (Pearson's correlation of two yes-or-no measures)",
    "point_biserial": "point-biserial correlation (Pearson's, one side yes or no)",
    "repeated_measures": "repeated-measures correlation among the trials of an item",
}


def _method_text(f: Found, resamples: int) -> str:
    s = f.test.selection
    if f.refused is not None:
        return f"{_METHODS[f.method]}: not computed. {f.refused}"
    many = _PLURAL[s.points]
    over = f"over {many}, each the mean of its " + ("trials" if s.points == "item" else "items")
    if s.within:
        over = "with the differences between items taken out"
    drawn = f"percentile bootstrap over whole {many} ({resamples:,})"
    if s.points != "item":
        drawn += f", which are few and are what is resampled: how much the {many} vary, not the items in them"
    test = f"permutation of one side {'within each item' if s.within else f'over the {many}'} ({resamples:,})"
    return f"{_METHODS[f.method]} {over}; {drawn}; {test}. {NOT_CAUSE}"


def _store(
    found: Sequence[Found], plan: Plan, stage: LabStage, at: datetime, label: Callable[[str], str],
    base: str | None, query: Callable[[Selection], dict[str, Any]], hashed: Callable[[dict[str, Any]], str],
    seed: Callable[[Selection], int], extra: dict[str, Any], series_id: uuid.UUID | None = None,
) -> list[LabResult]:  # fmt: skip
    raw = [1.0 if f.estimate is None else f.estimate.p for f in found]  # refused: still one of the tests
    adjusted = raw
    if plan.correction != "none":
        adjusted = (stats.holm if plan.correction == "holm" else stats.benjamini_hochberg)(raw)
    family, version = uuid.uuid4().hex, results.code_version()
    out: list[LabResult] = []
    for f, p in zip(found, adjusted, strict=True):
        s, e = f.test.selection, f.estimate
        q = query(s)
        split = None if s.split is None else {"by": s.split[0], "level": s.split[1]}
        detail: dict[str, Any] = {
            "family": plan.kind,
            "family_id": family,
            "request": plan.request,
            "everything": plan.everything,
            "why_not_registered": plan.why or None,
            "note": plan.note or None,
            "x": f.test.x,
            "y": f.test.y,
            "x_label": label(f.test.x),
            "y_label": label(f.test.y),
            "method": f.method,
            "text": _method_text(f, plan.resamples),
            "points": s.points,
            "within": s.within,
            "split": split,
            "conditions": list(s.conditions),
            "disagreement_of": base if DISAGREEMENT in (f.test.x, f.test.y) else None,
            "level": 0.95,
            "resamples": plan.resamples,
            "seed": seed(s),
            "dropped_resamples": 0 if e is None else e.dropped,
            "refused": f.refused,
            "registered": plan.kind == "registered",
            "adjustment": ADJUSTMENTS[plan.correction],
            "family_size": len(found),
            "place": len(out),  # in its family
            **extra,
        }
        if e is not None and e.df is not None:
            detail |= {"df": e.df, "trials": e.rows}
        if e is not None and e.low is None:
            detail["interval_note"] = "every resample gives the same number, so the bootstrap has no interval"
        where = "" if s.split is None else f", {s.split[1]} only"
        out.append(
            LabResult(
                study_id=stage.study_id,
                protocol_id=stage.protocol_id,
                stage=stage.stage,
                repeat=stage.repeat,
                data_class=stage.data_class,
                kind=KIND,
                contrast=_contrast_id(f),
                label=f"{label(f.test.x)} and {label(f.test.y)}{where}"[:300],
                model_key=s.split[1] if s.split and s.split[0] == "model" else results.ALL_MODELS,
                estimate=None if e is None else e.r,
                ci_low=None if e is None else e.low,
                ci_high=None if e is None else e.high,
                p_value=None if e is None else e.p,
                p_adjusted=None if e is None else p,
                n=f.n,
                detail=detail,
                query=q,
                trial_set_hash=hashed(q),
                series_id=series_id,
                code_version=version,
                created_at=at,
            )
        )
    return out


def _of_stage(book: _Book, tests: Sequence[Test], plan: Plan, at: datetime) -> list[LabResult]:
    m = book.m

    def table(s: Selection, columns: list[str]) -> Points | tuple[Floats, list[str]]:
        rows = book.rows(s)
        if s.within:
            return _raw(m, rows, columns), _units(m, rows)
        return points_of(m, rows, columns, s.points)

    def seed(s: Selection) -> int:
        return results._seed(book.d, KIND, s.key())

    tests = [
        replace(t, refused=t.refused or ONE_ROUND) if t.selection.points == "round" else t for t in tests
    ]
    found = _solve(tests, table, m.label, seed, plan.resamples)
    extra = {"trials_pending": book.d.pending, "unblinded_early": book.stage.unblinded_at is not None}
    return _store(
        found, plan, book.stage, at, m.label, m.disagreement_of, book.query, book.trial_hash, seed, extra
    )


ONE_ROUND = (
    "One round is one point. Start several rounds together and correlate them as a series; "
    f"at least {corr.FEWEST} are needed."
)


# ---------------------------------------------------------------- what a request comes to
def _why_not_registered(book: _Book) -> str:
    if book.d.protocol.frozen_at is None:
        return "the protocol was not frozen when this was computed"
    if book.stage.stage not in REGISTERED_STAGES:
        return f"the {book.stage.stage} stage is not a registered run"
    return ""


def _same(t: Test) -> tuple[Any, ...]:
    """What two tests share when they are one: a pair has no direction."""
    return frozenset((t.x, t.y)), t.method, t.selection


def _families(
    book: _Book, request: Request, rounds: Sequence[_Book] | None = None
) -> list[tuple[Plan, list[Test]]]:
    """The families of a request. ``rounds``: those of the series the stage is computed with."""
    m = book.d.manifest
    if request.pairs == "planned":
        plan = m.correlate
        if plan is None or not (plan.registered or plan.explore):
            raise CorrelationRefused("The protocol names no correlations. Ask for pairs, or for all of them")
        if request != Request():
            raise CorrelationRefused(
                "What the protocol names is computed as it says: nothing else can be set"
            )
        out = []
        if plan.registered:
            why = _why_not_registered(book)
            tests = _named(book, plan.registered, plan.points, plan.method, plan.by)
            kind = "planned" if why else "registered"
            out.append((Plan(kind, plan.correction, "registered", why), tests))
        if plan.explore == "all":
            base = Selection(book.usual_conditions(), plan.points)
            note = ""
            try:
                tests = _everything(book, base, plan.method, plan.by, rounds)
            except TooMany:  # the registered pairs must not wait for it
                note = f"The splits are left out: with them there are more than {MAX_TESTS:,}."
                tests = _everything(book, base, plan.method, (), rounds)
            named = {_same(t) for _, family in out for t in family}
            rest = [t for t in tests if _same(t) not in named]
            if len(rest) < len(tests):  # a number reported as registered is not reported again
                left = len(tests) - len(rest)
                more = "1 more is" if left == 1 else f"{left} more are"
                note = f"{note} {more} named in the protocol and reported there.".strip()
            tests = rest
            looked = Plan("explore", plan.explore_correction, "explore", everything=True, note=note)
            out.append((looked, tests))
        elif plan.explore:
            tests = _named(book, plan.explore, plan.points, plan.method, plan.by)
            out.append((Plan("explore", plan.explore_correction, "explore"), tests))
        return [(plan, tests) for plan, tests in out if tests]

    correction = request.correction or "benjamini_hochberg"
    if correction == "none":
        raise CorrelationRefused(
            "Correlations that were not named in a frozen protocol are always corrected for how many were "
            "looked at. Choose holm or benjamini_hochberg"
        )
    methods = request.method or ("pearson", "spearman")
    _check_conditions(book, request.conditions or ())
    if request.points == "round" and rounds is None:
        raise CorrelationRefused(ONE_ROUND)
    if request.pairs == "all":
        conditions = request.conditions or book.usual_conditions()
        base = Selection(tuple(conditions), "item" if request.within else request.points, request.within)
        tests, everything = _everything(book, base, methods, request.by, rounds), True
    else:
        pairs = []
        for x, y in request.pairs:
            if x == y:
                raise CorrelationRefused(f"{x} is paired with itself")
            for name in (x, y):
                if name not in book.m.about and not book.m.known(name):
                    raise CorrelationRefused(f"There is no measure called {name} here")
            some = None if request.conditions is None else list(request.conditions)
            pairs.append(Pair(x=x, y=y, within=request.within, conditions=some))  # type: ignore[arg-type]
        tests, everything = _named(book, pairs, request.points, methods, request.by), False
    if not tests:
        raise CorrelationRefused("No two measures here vary enough to be correlated")
    if len(tests) > MAX_TESTS:
        raise TooMany(f"That is more than {MAX_TESTS:,} correlations at once. Leave out a split")
    asked = json.dumps([str(request.pairs), request.by, request.points, request.within, request.conditions,
                        request.method, correction])  # fmt: skip
    name = hashlib.sha256(asked.encode()).hexdigest()[:16]
    kind = "explore" if everything else "asked"
    return [(Plan(kind, correction, f"{kind}:{name}", everything=everything), tests)]


def _check_conditions(book: _Book, names: Iterable[str]) -> None:
    for name in names:
        if name not in book.d.manifest.conditions:
            raise CorrelationRefused(f"There is no condition called {name} with trials of its own")


async def compute(
    db: AsyncSession,
    study: LabStudy,
    stage: str,
    repeat: int = 0,
    request: Request | None = None,
    *,
    run: Run = asyncio.to_thread,
) -> list[LabResult]:
    """Compute and store one request for one stage. Earlier rows stay as they were. Raises
    :class:`StageBlinded` for a confirmatory stage with trials still to run."""
    return await _compute(db, await _open(db, study, stage, repeat), request or Request(), run)


async def _compute(db: AsyncSession, book: _Book, asked: Request, run: Run) -> list[LabResult]:
    at = utcnow()

    def work() -> list[LabResult]:
        return [r for plan, tests in _families(book, asked) for r in _of_stage(book, tests, plan, at)]

    out = await run(work)
    db.add_all(out)
    await db.flush()
    return out


async def compute_planned(
    db: AsyncSession, study: LabStudy, stage: str, repeat: int = 0, *, run: Run = asyncio.to_thread
) -> list[LabResult]:
    """What the protocol's ``correlate`` part names, for one stage. Nothing to do without one."""
    book = await _open(db, study, stage, repeat)
    plan = book.d.manifest.correlate
    if plan is None or not (plan.registered or plan.explore):
        return []
    return await _compute(db, book, Request(), run)


# ---------------------------------------------------------------- several rounds
async def members(db: AsyncSession, series: LabSeries) -> list[LabStage]:
    query = select(LabStage).where(LabStage.series_id == series.id).order_by(LabStage.round_no)
    return list((await db.execute(query.execution_options(populate_existing=True))).scalars())


async def _finished(db: AsyncSession, series: LabSeries) -> list[_Book]:
    """Every round whose trials have all ended."""
    books = []
    for stage in await members(db, series):
        d = await results._load(db, stage)
        if results.is_blinded(stage, d.pending):
            raise StageBlinded(d.pending)
        if d.trials and not d.pending:
            books.append(await _book(db, d))
    if not books:
        raise CorrelationRefused("No round of this series has ended yet")
    return books


async def compute_series(
    db: AsyncSession,
    study: LabStudy,
    series: LabSeries,
    request: Request | None = None,
    *,
    run: Run = asyncio.to_thread,
) -> list[LabResult]:
    """Compute a request for every finished round, each by itself, and what takes the rounds as its
    points over all of them."""
    asked = request or Request()
    books = await _finished(db, series)
    at = utcnow()

    def work() -> list[LabResult]:
        out: list[LabResult] = []
        used = _one_class(books)
        for k, book in enumerate(books):
            for plan, tests in _families(book, asked, used):
                over = [t for t in tests if t.selection.points == "round"]
                if len(over) < len(tests):
                    out += _of_stage(book, tests, plan, at)
                if over and k == 0:
                    out += _over_rounds(used, over, plan, at, series.id)
        return out

    rows = await run(work)
    db.add_all(rows)
    await db.flush()
    return rows


def _one_class(books: Sequence[_Book]) -> list[_Book]:
    """The rounds of the data class most of them have: classes are never mixed in one number."""
    most = Counter(b.stage.data_class for b in books).most_common(1)[0][0]
    return [b for b in books if b.stage.data_class == most]


def _round_points(books: Sequence[_Book], s: Selection, columns: list[str]) -> Points:
    parts = [points_of(b.m, b.rows(s), columns, "round").values for b in books]
    values = np.vstack([p if len(p) else np.full((1, len(columns)), np.nan) for p in parts])
    return Points([_round_name(b.stage) for b in books], [b.stage.data_class for b in books], values)


def _round_name(stage: LabStage) -> str:
    return f"round {stage.round_no}" if stage.round_no is not None else f"{stage.stage} {stage.repeat}"


def _over_rounds(
    used: Sequence[_Book], tests: Sequence[Test], plan: Plan, at: datetime, series_id: uuid.UUID
) -> list[LabResult]:
    first = used[0]

    def table(s: Selection, columns: list[str]) -> Points:
        return _round_points(used, s, columns)

    def seed(s: Selection) -> int:
        return results._seed(first.d, KIND, "rounds", s.key())

    def query(s: Selection) -> dict[str, Any]:
        return {**first.query(s), "rounds": [b.query(s) for b in used]}

    def hashed(q: dict[str, Any]) -> str:
        return _join(b.trial_hash(part) for b, part in zip(used, q["rounds"], strict=True))

    found = _solve(tests, table, first.m.label, seed, plan.resamples)
    return _store(
        found,
        plan,
        first.stage,
        at,
        first.m.label,
        first.m.disagreement_of,
        query,
        hashed,
        seed,
        {},
        series_id,
    )


def _join(hashes: Iterable[str]) -> str:
    return hashlib.sha256("\n".join(hashes).encode()).hexdigest()


# ---------------------------------------------------------------- reading
async def _stored(db: AsyncSession, *where: Any) -> list[LabResult]:
    rows = (await db.execute(select(LabResult).where(LabResult.kind == KIND, *where))).scalars()

    # The rows of a request have one time; oldest first, what the protocol names before what was looked at,
    # and each family in its own order.
    def place(r: LabResult) -> tuple[Any, ...]:
        named = r.detail["family"] in NAMED
        return _at(r), not named, r.detail["family_id"], r.detail["place"]

    return sorted(rows, key=place)


def _at(r: LabResult) -> datetime:
    return r.created_at.replace(tzinfo=None)  # SQLite gives times back without their zone


def newest(rows: Iterable[LabResult]) -> list[LabResult]:
    """The last answer to each request, the newest request first."""
    by: dict[str, dict[str, list[LabResult]]] = {}
    for r in rows:  # oldest first
        request = by.setdefault(r.detail["request"], {})
        request.setdefault(r.detail["family_id"], []).append(r)
    last = [list(families.values())[-1] for families in by.values()]
    last.sort(key=lambda f: _at(f[0]), reverse=True)
    return [r for f in last for r in f]


async def of_stage(db: AsyncSession, stage: LabStage, *, everything: bool = False) -> list[LabResult]:
    """The stored correlations of one stage: the newest answer to each request, or all there ever were."""
    rows = await _stored(
        db,
        LabResult.study_id == stage.study_id,
        LabResult.protocol_id == stage.protocol_id,
        LabResult.stage == stage.stage,
        LabResult.repeat == stage.repeat,
        LabResult.series_id.is_(None),
    )
    if not everything:
        return newest(rows)
    return sorted(rows, key=_at, reverse=True)


async def _any_stale(stages: Sequence[results._Data], rows: Sequence[LabResult]) -> bool:
    """Have the trials behind these rows changed? Each selection is hashed once."""
    if not rows:
        return False
    data = {(d.stage.stage, d.stage.repeat): d for d in stages}

    def changed() -> bool:
        known: dict[str, str] = {}

        def now(q: dict[str, Any]) -> str:
            key = json.dumps(q, sort_keys=True)
            if key not in known:
                d = data.get((q["stage"], q["repeat"]))
                known[key] = "" if d is None else results._set_hash(d, q)
            return known[key]

        for r in rows:
            q = r.query
            again = _join(now(part) for part in q["rounds"]) if "rounds" in q else now(q)
            if again != r.trial_set_hash:
                return True
        return False

    return await asyncio.to_thread(changed)


def _family_out(r: LabResult) -> FamilyOut:
    names = {v: k for k, v in ADJUSTMENTS.items()}
    return FamilyOut(
        id=r.detail["family_id"],
        registered=r.detail["registered"],
        named=r.detail["family"] in NAMED,
        correction=names[r.detail["adjustment"]],  # type: ignore[arg-type]
        size=r.detail["family_size"],
        computed_at=utc(r.created_at),  # type: ignore[arg-type]
        text=family_text(r.detail, r.data_class),
    )


def _row_out(r: LabResult, family_id: str, rounds: list[RoundValue]) -> CorrelationRow:
    d = r.detail
    return CorrelationRow(
        id=r.id,
        family_id=family_id,
        **{k: d[k] for k in ("x", "y", "x_label", "y_label", "method", "points", "within", "refused")},
        split=None if d["split"] is None else SplitOut(**d["split"]),
        estimate=r.estimate,
        ci_low=r.ci_low,
        ci_high=r.ci_high,
        p_value=r.p_value,
        p_adjusted=r.p_adjusted,
        n=r.n,
        registered=d["registered"],
        data_class=r.data_class,  # type: ignore[arg-type]
        rounds=rounds,
        trial_set_hash=r.trial_set_hash,
    )


async def read(
    db: AsyncSession, study: LabStudy, stage: str, repeat: int = 0, *, everything: bool = False
) -> CorrelationsOut:
    """The stored correlations of a stage. A closed stage has none to show."""
    row = await results._stage_row(db, study, stage, repeat)
    d = await results._load(db, row)
    blinded = results.is_blinded(row, d.pending)
    rows = [] if blinded else await of_stage(db, row, everything=everything)
    families = {r.detail["family_id"]: _family_out(r) for r in reversed(rows)}
    return CorrelationsOut(
        stage=row.stage,  # type: ignore[arg-type]
        repeat=row.repeat,
        series_id=None,
        data_class=row.data_class,  # type: ignore[arg-type]
        blinded=blinded,
        stale=await _any_stale([d], rows),
        families=list(reversed(families.values())),
        rows=[_row_out(r, r.detail["family_id"], []) for r in rows],
    )


SIDE_BY_SIDE = (
    " The numbers are those of round {first}; the other rounds stand beside them and are not added to them."
)


async def read_series(db: AsyncSession, series: LabSeries) -> CorrelationsOut:
    """The rounds of a series side by side. A row has the numbers of the first round that has it, and
    every round's estimate in ``rounds``."""
    stages = await members(db, series)
    data = [await results._load(db, s) for s in stages]
    blinded = any(results.is_blinded(d.stage, d.pending) for d in data)
    if not stages or blinded:
        return CorrelationsOut(
            stage=series.stage,  # type: ignore[arg-type]
            repeat=None,
            series_id=series.id,
            data_class=stages[0].data_class if stages else "scripted",  # type: ignore[arg-type]
            blinded=blinded,
            stale=False,
            families=[],
            rows=[],
        )
    whole = newest(await _stored(db, LabResult.series_id == series.id))
    each = {s.round_no or 0: await of_stage(db, s) for s in stages}
    heads: dict[tuple[str, str], tuple[int, LabResult]] = {}
    values: dict[tuple[str, str], list[RoundValue]] = defaultdict(list)
    for number, rows in each.items():
        for r in rows:
            if r.detail["points"] == "round":
                continue  # one round is one point: ``whole`` has the number
            key = (r.detail["request"], r.contrast)
            heads.setdefault(key, (number, r))
            values[key].append(RoundValue(round=number, estimate=r.estimate, n=r.n))
    families = {r.detail["family_id"]: _family_out(r) for r in whole}
    first: dict[str, str] = {}  # request -> the family that stands for it
    out = [_row_out(r, r.detail["family_id"], []) for r in whole]
    for key, (number, r) in heads.items():
        family = first.setdefault(key[0], r.detail["family_id"])
        if family not in families:
            about = _family_out(r)
            families[family] = about.model_copy(
                update={"text": about.text + SIDE_BY_SIDE.format(first=number)}
            )
        out.append(_row_out(r, family, values[key]))
    return CorrelationsOut(
        stage=series.stage,  # type: ignore[arg-type]
        repeat=None,
        series_id=series.id,
        data_class=stages[0].data_class,  # type: ignore[arg-type]
        blinded=False,
        stale=await _any_stale(data, [*whole, *(r for rows in each.values() for r in rows)]),
        families=sorted(families.values(), key=lambda f: f.computed_at, reverse=True),
        rows=out,
    )


# ---------------------------------------------------------------- what there is to correlate
async def measures_view(db: AsyncSession, study: LabStudy, stage: str, repeat: int = 0) -> MeasuresOut:
    """The measures of a stage, how many items have each, and what a point can be."""
    book = await _open(db, study, stage, repeat)
    rounds = 0
    if book.stage.series_id is not None:
        series = await db.get_one(LabSeries, book.stage.series_id)
        done = [s for s in await members(db, series) if s.state == "complete"]
        rounds = max(Counter(s.data_class for s in done).values(), default=0)
    return await asyncio.to_thread(_measures_out, book, rounds)


def _measures_out(book: _Book, rounds: int) -> MeasuresOut:
    m, base = book.m, Selection(book.usual_conditions())
    rows = np.arange(len(m.trials), dtype=np.int64)
    numbers = [n for n, about in m.about.items() if about.kind != "category"]
    values = points_of(m, rows, numbers, "item").values
    raw = _raw(m, rows, numbers)
    out = []
    for c, name in enumerate(numbers):
        about, there = m.about[name], values[:, c][~np.isnan(values[:, c])]
        single = raw[:, c][~np.isnan(raw[:, c])] if name != DISAGREEMENT else there
        out.append(
            MeasureOut(
                name=name,
                label=about.label,
                kind=about.kind,
                levels=[],
                units=len(there),
                constant=not len(there) or bool(np.ptp(single) == 0),
            )
        )
    units = [t.unit for t in m.trials]
    for factor in FACTORS:
        if (category := m.about.get(factor)) is None or category.kind != "category":
            continue
        has = {u for u, level in zip(units, m.levels[factor], strict=True) if level}
        out.append(
            MeasureOut(
                name=factor, label=category.label, kind="category", levels=list(category.levels),
                units=len(has), constant=len(category.levels) < 2,
            )
        )  # fmt: skip
    counts = {
        "item": len(set(units)),
        "dataset": len(book.levels("dataset", base)),
        "round": rounds,
        "model": len(book.levels("model", base)),
        "condition": len(book.levels("condition", base)),
    }
    points = []
    for basis, n in counts.items():
        why = None
        if n < corr.FEWEST:
            many = _PLURAL[basis] if n != 1 else basis
            why = f"There {'is' if n == 1 else 'are'} {n} {many}; at least {corr.FEWEST} are needed."
        points.append(
            BasisOut(id=basis, label=f"One point per {basis}", n=n, available=why is None, why=why)  # type: ignore[arg-type]
        )
    levels = {f: list(m.about[f].levels) if f in m.about else [] for f in SPLITS}
    return MeasuresOut(
        measures=out,
        points=points,
        datasets=levels["dataset"],
        models=levels["model"],
        conditions=levels["condition"],
    )


async def points(
    db: AsyncSession,
    study: LabStudy,
    stage: str,
    repeat: int = 0,
    *,
    x: str,
    y: str,
    points: str = "item",
    by: str | None = None,
    level: str | None = None,
    within: bool = False,
    conditions: Sequence[str] | None = None,
    series: LabSeries | None = None,
) -> PointsOut:
    """The points behind one correlation, at most :data:`MAX_POINTS`, spread over all of them. Among the
    trials of an item (``within``) a point is a trial, moved so that every item has the same mean: the
    differences between items are not part of that correlation."""
    books = await _finished(db, series) if series is not None else [await _open(db, study, stage, repeat)]
    book = books[0]
    names = tuple(conditions or book.usual_conditions())
    _check_conditions(book, names)
    if (by is None) != (level is None) or (by is not None and by not in SPLITS):
        raise CorrelationRefused("A split needs what it is by (dataset, model or condition) and a level")
    split = None if by is None or level is None else (by, level)
    s = Selection(names, "item" if within else points, within, split)
    if why := _refusal(book.m, x, y, s) or (ONE_ROUND if points == "round" and series is None else None):
        raise CorrelationRefused(why)

    def work() -> Points:
        if s.points == "round":
            return _round_points(_one_class(books), s, [x, y])
        rows = book.rows(s)
        if not within:
            return points_of(book.m, rows, [x, y], s.points)
        values, units = _raw(book.m, rows, [x, y]), np.array(_units(book.m, rows))
        keep = ~np.isnan(values).any(axis=1)
        values, units = values[keep], units[keep]
        _, own, counts = np.unique(units, return_inverse=True, return_counts=True)
        several = counts[own] > 1 if len(own) else keep[:0]
        values, units = values[several], units[several]
        _, means = _means(np.unique(units, return_inverse=True)[1].astype(np.int64), values)
        if len(units):
            values = values - means[np.unique(units, return_inverse=True)[1]] + values.mean(axis=0)
        groups = [book.m.trials[i].arm for i in rows[keep][several]]
        return Points([str(u) for u in units], groups, corr.tidy(values))

    got = await asyncio.to_thread(work)
    both = np.flatnonzero(~np.isnan(got.values).any(axis=1))
    shown = both
    if len(both) > MAX_POINTS:
        shown = both[np.linspace(0, len(both) - 1, MAX_POINTS).round().astype(np.int64)]
    return PointsOut(
        x=x,
        y=y,
        x_label=book.m.label(x),
        y_label=book.m.label(y),
        points=[
            PointOut(
                label=got.labels[i], x=float(got.values[i, 0]), y=float(got.values[i, 1]), group=got.groups[i]
            )
            for i in shown
        ],
        shown=len(shown),
        total=len(both),
    )


# ---------------------------------------------------------------- export
def as_dict(r: LabResult) -> dict[str, Any]:
    """A stored row as the evidence bundle writes it."""
    names = "contrast label model_key estimate ci_low ci_high p_value p_adjusted n data_class".split()
    return {**{n: getattr(r, n) for n in names}, "detail": r.detail, "trial_set_hash": r.trial_set_hash}


async def export_files(
    db: AsyncSession, study: LabStudy, stage: str, repeat: int = 0, *, series: LabSeries | None = None
) -> dict[str, str]:
    """File name -> text: the measures of every finished trial, the stored correlations, and an R script
    that works them out again. With ``series``, every finished round."""
    if series is not None:
        books = await _finished(db, series)
        over = newest(await _stored(db, LabResult.series_id == series.id))
        what = f"{len(books)} round{'s' if len(books) != 1 else ''} side by side"
    else:
        books, over = [await _open(db, study, stage, repeat)], []
        what = f"{stage}, repeat {repeat}"
    rows = [texts.flat(as_dict(r), "") for r in over]
    shown = {r.detail["family_id"]: family_text(r.detail, r.data_class) for r in over}
    names = list(dict.fromkeys(n for b in books for n in b.m.columns))
    data = []
    for book in books:
        here = texts.round_name(book.stage.stage, book.stage.repeat)
        for r in await of_stage(db, book.stage):
            if series is None or r.detail["points"] != "round":
                rows.append(texts.flat(as_dict(r), here))
                shown.setdefault(r.detail["family_id"], family_text(r.detail, r.data_class))
        for t, values in zip(book.m.trials, book.m.values.tolist(), strict=True):
            numbers = {n: None if v != v else v for n, v in zip(book.m.columns, values, strict=True)}
            data.append({**{c: getattr(t, c) for c in texts.DATA if c != "round"}, "round": here, **numbers})
    data_class = books[0].stage.data_class
    return {
        "data.csv": texts.table([*texts.DATA, *names], data),
        "correlations.csv": texts.table(texts.LIST, rows),
        "correlations.R": texts.r_script(data_class, "data.csv", "correlations.csv"),
        "README.txt": texts.readme(study.key, what, data_class, list(shown.values())),
    }
