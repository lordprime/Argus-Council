"""Results, computed from stored trials and from nothing else (plan, section 10).

The manifest says what is computed: its contrasts, its outcomes, its conditions. Every row keeps the
query that selected its trials, a hash of those trials and the version of the code, so any number can
be recomputed and a changed trial shows. A null result takes the same path as any other.

Every function works in the caller's transaction and does not commit.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import select, true
from sqlalchemy.ext.asyncio import AsyncSession

from argus.db.base import utcnow
from argus.research import stats
from argus.research.blinding import BLINDED_CLASSES, is_blinded
from argus.research.manifest import Contrast, Manifest, Outcome
from argus.research.packs.base import DerivedArm, RunRow, UnknownPack, load_pack
from argus.research.tables import (
    LabAttempt,
    LabDeviation,
    LabProtocol,
    LabResult,
    LabScore,
    LabStage,
    LabStudy,
    LabTrial,
)

RESAMPLES = 10_000
SEPARATE = ("correlation",)  # kinds that a page and a module of their own read (argus.research.correlations)
VOID_LIMIT = 0.02  # more void trials than this in one condition is said above the estimate
ALL_MODELS = "all"
ENDED = ("done", "void")


class NoSuchStage(LookupError):
    """The study has not started this stage and repeat."""


class StageBlinded(Exception):
    """A confirmatory stage still has trials to run, and nobody recorded a reason to look early."""

    def __init__(self, pending: int) -> None:
        super().__init__(
            f"{pending} trial{'s' if pending != 1 else ''} of this confirmatory stage "
            f"{'have' if pending != 1 else 'has'} not ended. Results open when the stage is complete; "
            "unblind(reason) opens them sooner and records a deviation"
        )
        self.pending = pending


# ---------------------------------------------------------------- the trials behind a number
@dataclass
class _Data:
    """One stage's trials and the scores of each trial's last scored attempt."""

    stage: LabStage
    protocol: LabProtocol
    manifest: Manifest
    trials: list[LabTrial]
    scores: dict[uuid.UUID, list[LabScore]]
    pack: Any = None
    derived: dict[str, DerivedArm] = field(default_factory=dict)  # conditions without trials of their own

    @property
    def pending(self) -> int:
        """Trials that have not ended, and planned ones that were never written."""
        ended = sum(t.state in ENDED for t in self.trials)
        return max(self.stage.planned, len(self.trials)) - ended


async def _stage_row(db: AsyncSession, study: LabStudy, stage: str, repeat: int) -> LabStage:
    q = (
        select(LabStage)
        .where(LabStage.study_id == study.id, LabStage.stage == stage, LabStage.repeat == repeat)
        .order_by(LabStage.created_at.desc())
        .limit(1)
    )
    row = (await db.execute(q)).scalar_one_or_none()
    if row is None:
        raise NoSuchStage(f"{study.key}: stage {stage!r}, repeat {repeat}, has not been started")
    return row


async def _load(db: AsyncSession, stage: LabStage) -> _Data:
    protocol = await db.get(LabProtocol, stage.protocol_id)
    if protocol is None:
        raise NoSuchStage("the stage has no protocol")
    fresh = {"populate_existing": True}  # what is stored now, not what this session read before
    trials = list(
        (
            await db.execute(
                select(LabTrial)
                .where(LabTrial.stage_id == stage.id)
                .order_by(LabTrial.order_index)
                .execution_options(**fresh)
            )
        ).scalars()
    )
    rows = await db.execute(
        select(LabScore, LabAttempt.number)
        .join(LabAttempt, LabAttempt.id == LabScore.attempt_id)
        .join(LabTrial, LabTrial.id == LabScore.trial_id)
        .where(LabTrial.stage_id == stage.id)
        .order_by(LabAttempt.number, LabScore.created_at)
        .execution_options(**fresh)
    )
    scores: dict[uuid.UUID, list[LabScore]] = {}
    last: dict[uuid.UUID, int] = {}
    for score, number in rows:
        if last.get(score.trial_id) != number:
            scores[score.trial_id], last[score.trial_id] = [], number
        scores[score.trial_id].append(score)
    classes = {t.data_class for t in trials} - {stage.data_class}
    if classes:
        raise ValueError(f"the stage is {stage.data_class} but holds {', '.join(sorted(classes))} trials")
    m = Manifest.model_validate(protocol.manifest)
    try:
        pack = load_pack(m.pack.name)
    except UnknownPack:
        pack = None
    arms = getattr(pack, "derived_arms", None)  # packs.base.PackHooks
    return _Data(stage, protocol, m, trials, scores, pack, arms(m) if arms is not None else {})


def trial_set_hash(trials: Iterable[LabTrial], scores: Iterable[LabScore]) -> str:
    """SHA-256 of the trials behind a number: each one's identity, state and row hash, and its scores.

    Independent of the order they come in and of database ids, so an exported set hashes alike. The
    fields that decide a result are hashed beside the row hash: a row edited behind its back shows.
    """
    by_trial: dict[uuid.UUID, list[list[Any]]] = defaultdict(list)
    for s in scores:
        by_trial[s.trial_id].append([s.metric, s.oracle, s.oracle_version, s.value])
    rows = sorted(
        json.dumps(
            [
                [t.unit, t.world, t.arm, t.model_key, t.replicate, t.data_class],
                [t.state, t.failure, t.output_sha256, t.row_hash],
                sorted(by_trial[t.id], key=lambda s: json.dumps(s)),
            ],
            separators=(",", ":"),
            ensure_ascii=False,
        )
        for t in trials
    )
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()


def _select(d: _Data, query: dict[str, Any]) -> list[LabTrial]:
    """The trials a stored query names, whatever state they are in."""
    model, world = query["model_key"], query.get("world")
    return [
        t
        for t in d.trials
        if t.arm in query["arms"]
        and (model == ALL_MODELS or t.model_key == model)
        and (world is None or t.world == world)
        and query.get("dataset") in (None, t.dataset)
    ]


def _query(
    d: _Data,
    metric: str,
    arms: Sequence[str],
    model: str,
    world: str | None = None,
    dataset: str | None = None,
) -> dict[str, Any]:
    outcome = d.manifest.outcomes[metric]
    derived = [d.derived[a] for a in arms if a in d.derived]
    if derived:
        # The trials behind a derived condition are those it picks from, and the metrics that pick
        # are part of what the number rests on.
        named = [a for arm in arms for a in (d.derived[arm].sources if arm in d.derived else (arm,))]
        arms = list(dict.fromkeys(named))
    query = {
        "study_id": str(d.stage.study_id),
        "protocol_id": str(d.stage.protocol_id),
        "stage": d.stage.stage,
        "repeat": d.stage.repeat,
        "metric": metric,
        "oracle": outcome.oracle,
        "world": world or outcome.world,
        "arms": list(arms),
        "model_key": model,
    }
    if derived:
        query["decided_by"] = sorted({rule.metric for rule in derived})
    if dataset is not None:
        query["dataset"] = dataset
    return query


def _set_hash(d: _Data, query: dict[str, Any]) -> str:
    trials = _select(d, query)
    metrics = {query.get("metric"), *query.get("decided_by", ()), *query.get("metrics", ())}
    wanted = [s for t in trials for s in d.scores.get(t.id, ()) if s.metric in metrics]
    return trial_set_hash(trials, wanted)


def void_shares(trials: Iterable[LabTrial]) -> list[dict[str, Any]]:
    """The share of void trials in each condition of each model, and whether it is over the limit."""
    counts: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    for t in trials:
        cell = counts[t.arm, t.model_key]
        cell[0] += t.state == "void"
        cell[1] += 1
    return [
        {
            "condition": arm,
            "model_key": model,
            "void": void,
            "trials": n,
            "share": void / n,
            "over_limit": void / n > VOID_LIMIT,
        }
        for (arm, model), (void, n) in sorted(counts.items())
    ]


# ---------------------------------------------------------------- values per unit
@dataclass
class _Cell:
    """One arm, outcome and model: each unit's value, repeats averaged within the unit."""

    values: dict[str, float] = field(default_factory=dict)
    repeats: int = 0  # units with more than one run
    done: int = 0
    failed: int = 0
    undefined: int = 0  # done, but the metric has no value for the trial
    clean: dict[str, float] = field(default_factory=dict)  # the same without failed trials


def failure_score(m: Manifest, metric: str) -> float | None:
    """What a failed trial is worth on ``metric``, when the protocol says (``params.failure_scores``)."""
    declared = m.params.get("failure_scores")
    value = declared.get(metric) if isinstance(declared, dict) else None
    return None if value is None else float(value)


def trial_value(
    m: Manifest, t: LabTrial, scores: Iterable[LabScore], metric: str, oracle: str
) -> float | None:
    """One done trial's value, from the scores of its last scored attempt. A failure scores as the
    protocol declares, else as its oracle scored it, else 0; it is never left out."""
    stored = [s for s in scores if s.metric == metric and s.oracle == oracle]
    value = stored[-1].value if stored else None
    if t.failure:
        declared = failure_score(m, metric)
        return declared if declared is not None else (value if value is not None else 0.0)
    return value


def _value(d: _Data, t: LabTrial, metric: str, oracle: str) -> float | None:
    return trial_value(d.manifest, t, d.scores.get(t.id, ()), metric, oracle)


def _run_row(d: _Data, t: LabTrial, arm: str | None = None) -> RunRow:
    values = {s.metric: s.value for s in d.scores.get(t.id, ())}
    values |= {name: _value(d, t, name, o.oracle) for name, o in d.manifest.outcomes.items()}
    return RunRow(t.unit, t.world, arm or t.arm, t.model_key, t.replicate, bool(t.failure), values)


def _arm_trials(d: _Data, trials: Iterable[LabTrial], arm: str) -> list[LabTrial]:
    """The trials of one condition; for a derived one, the trial it picks for each unit and repeat."""
    rule = d.derived.get(arm)
    if rule is None:
        return [t for t in trials if t.arm == arm]
    cells: dict[tuple[str, str, int], dict[str, LabTrial]] = {}
    for t in trials:
        if t.arm in rule.sources:
            cells.setdefault((t.unit, t.model_key, t.replicate), {})[t.arm] = t
    out = []
    for by_arm in cells.values():
        chosen = rule.choose({a: _run_row(d, t) for a, t in by_arm.items() if t.state == "done"})
        if chosen in by_arm:
            out.append(by_arm[chosen])
    return out


def _cell(d: _Data, metric: str, arm: str, model: str, dataset: str | None = None) -> _Cell:
    outcome = d.manifest.outcomes[metric]
    out = _Cell()
    runs: dict[str, dict[str, list[tuple[float, bool]]]] = defaultdict(lambda: defaultdict(list))
    for t in _arm_trials(d, _select(d, _query(d, metric, [arm], model, dataset=dataset)), arm):
        if t.state != "done":
            continue  # void and pending trials never enter
        out.done += 1
        out.failed += bool(t.failure)
        value = _value(d, t, metric, outcome.oracle)
        if value is None:
            out.undefined += 1
        else:
            runs[t.unit][t.model_key].append((value, bool(t.failure)))
    for unit, by_model in runs.items():
        out.repeats += any(len(r) > 1 for r in by_model.values())
        # Repeats of one model first, then models: a unit counts once, however often it was run.
        out.values[unit] = _mean([_mean([v for v, _ in r]) for r in by_model.values()])
        kept = [[v for v, failed in r if not failed] for r in by_model.values()]
        if any(kept):
            out.clean[unit] = _mean([_mean(k) for k in kept if k])
    return out


def _mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs)


def _seed(d: _Data, *parts: str) -> int:
    """The random numbers of one estimate: the same every time it is recomputed."""
    text = json.dumps([d.protocol.sha256, d.stage.stage, d.stage.repeat, *parts])
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big") >> 1


# ---------------------------------------------------------------- one contrast
@dataclass
class _Estimate:
    contrast: Contrast
    model: str
    estimate: float | None = None
    low: float | None = None
    high: float | None = None
    p: float | None = None
    n: int = 0
    detail: dict[str, Any] = field(default_factory=dict)


def _test(diffs: np.ndarray, binary: bool, c: Contrast, seed: int) -> tuple[float, str, dict[str, Any]]:
    """p value, the name of the test that was run, and its counts."""
    if c.test == "mcnemar_exact" and binary:
        b, k = int((diffs > 0).sum()), int((diffs < 0).sum())
        name = "exact McNemar test on units"
        return stats.mcnemar_exact(b, k, c.sided), name, {"greater_only": b, "than_only": k}
    r = stats.paired_permutation(diffs, None, n=RESAMPLES, seed=seed, sided=c.sided)
    how = "all sign patterns" if r.exact else f"{RESAMPLES:,} permutations"
    name = f"sign-flip permutation test on unit means ({how})"
    if c.test == "mcnemar_exact":
        # The same test: on units run once it is McNemar's, and it also takes averaged repeats.
        name += ", McNemar's exact test extended to units with repeats"
    return r.p, name, {}


def _contrast(
    d: _Data, c: Contrast, model: str, *, alpha: float, family: int, dataset: str | None = None
) -> _Estimate:
    """The mean paired difference over units that have both conditions. ``family`` is the number of
    contrasts the interval has to hold for together."""
    first, second = (_cell(d, c.outcome, arm, model, dataset) for arm in (c.greater, c.than))
    both = sorted(first.values.keys() & second.values.keys())
    dropped = len(first.values.keys() | second.values.keys()) - len(both)
    out = _Estimate(c, model, n=len(both))
    seed = _seed(d, c.id, model)
    planned = {t.unit for t in _select(d, _query(d, c.outcome, [c.greater, c.than], model, dataset=dataset))}
    out.detail = {
        "test": c.test,
        "sided": c.sided,
        "units_planned": len(planned),
        "units_dropped_incomplete": len(planned) - len(both),  # counted, never imputed
        "units_with_one_condition": dropped,
        "units_with_repeats": max(first.repeats, second.repeats),
        "trials_failed": {c.greater: first.failed, c.than: second.failed},
        "undefined": {c.greater: first.undefined, c.than: second.undefined},
        "resamples": RESAMPLES,
        "seed": seed,
    }
    if not both:
        out.detail["method"] = "not computed: no unit has both conditions"
        return out
    x = np.array([first.values[u] for u in both])
    y = np.array([second.values[u] for u in both])
    diffs = x - y
    if c.test == "tost":
        if c.margin is None:
            raise ValueError(f"contrast {c.id}: an equivalence test needs a margin")
        r = stats.tost_paired(diffs, c.margin, alpha)
        out.estimate, out.low, out.high, out.p = r.estimate, r.low, r.high, r.p
        out.detail |= {"margin": c.margin, "p_low": r.p_low, "p_high": r.p_high, "level": 1 - 2 * alpha}
        out.detail["method"] = "two one-sided paired t tests (equivalence within the margin)"
        return out

    binary = bool(np.isin(np.concatenate([x, y]), (0.0, 1.0)).all())
    out.p, test, counts = _test(diffs, binary, c, seed)
    level = 1 - alpha / family
    ci = stats.unit_bootstrap(diffs, n=RESAMPLES, seed=seed, level=level)
    out.estimate = ci.estimate
    interval = f"percentile bootstrap over units ({RESAMPLES:,})"
    if family > 1:
        interval += (
            f", simultaneous over {family} contrasts by Bonferroni ({100 * level:.4g}% each), the "
            "single-step companion of Holm's test: valid together, and never narrower than Holm needs"
        )
    if np.ptp(diffs) == 0:
        # Resampling identical units gives a point. That is no statement of certainty.
        out.detail["interval_note"] = "every unit has the same difference, so the bootstrap has no interval"
    else:
        out.low, out.high = ci.low, ci.high
    alone = stats.unit_bootstrap(diffs, n=RESAMPLES, seed=seed, level=0.95)
    out.detail |= counts | {
        "method": f"{test}; {interval}",
        "level": level,
        "unadjusted_95": [alone.low, alone.high] if np.ptp(diffs) else None,
        "mean": {c.greater: float(x.mean()), c.than: float(y.mean())},
    }
    if first.failed or second.failed:
        # Failures count (rule 4). Where they sit in one condition, the reader has to see what they do.
        kept = [u for u in both if u in first.clean and u in second.clean]
        rest = np.array([first.clean[u] - second.clean[u] for u in kept])
        out.detail["without_failed_trials"] = {
            "estimate": float(rest.mean()) if kept else None,
            "units": len(kept),
        }
    return out


# ---------------------------------------------------------------- one condition by itself
def _rate(
    d: _Data, metric: str, outcome: Outcome, arm: str, model: str, dataset: str | None = None
) -> _Estimate:
    cell = _cell(d, metric, arm, model, dataset)
    values = np.array([cell.values[u] for u in sorted(cell.values)])
    name = "rate" if outcome.type == "binary" else "share"
    c = Contrast(
        id=_at(f"{name}:{metric}:{arm}", dataset), outcome=metric, greater=arm, than=arm, test="mcnemar_exact"
    )
    out = _Estimate(c, model, n=len(values))
    out.detail = {
        "trials_done": cell.done,
        "trials_failed": cell.failed,
        "undefined": cell.undefined,
        "units_with_repeats": cell.repeats,
        "level": 0.95,
    }
    if not len(values):
        out.detail["method"] = "not computed: no unit has a value"
        return out
    out.estimate = float(values.mean())
    if outcome.type == "binary":
        k = float(values.sum())
        bounds = stats.wilson_interval(k, len(values))
        assert bounds is not None
        out.low, out.high = bounds
        out.detail |= {"k": k, "method": "Wilson interval on units"}
    else:
        seed = _seed(d, c.id, model)
        ci = stats.unit_bootstrap(values, n=RESAMPLES, seed=seed)
        if np.ptp(values):
            out.low, out.high = ci.low, ci.high
        out.detail |= {
            "method": f"percentile bootstrap over units ({RESAMPLES:,})",
            "seed": seed,
            "resamples": RESAMPLES,
        }
    return out


# ---------------------------------------------------------------- the same, benchmark by benchmark
DESCRIPTIVE_SPLIT = (
    "one dataset by itself: a description of where the effect sits, with a 95% interval and a p value that "
    "is not adjusted; the registered test is the one over all datasets"
)


def short_id(text: str, size: int = 80) -> str:
    """``text``, or as much of it as the column takes with a hash that keeps two long ones apart."""
    if len(text) <= size:
        return text
    return f"{text[: size - 11]}~{hashlib.sha256(text.encode()).hexdigest()[:10]}"


def _at(name: str, dataset: str | None) -> str:
    return name if dataset is None else short_id(f"{name}@{dataset}")


def _datasets(d: _Data, query: dict[str, Any]) -> list[str]:
    return sorted({t.dataset for t in _select(d, query) if t.dataset})


def _heterogeneity(d: _Data, c: Contrast, model: str) -> _Estimate:
    """Does the effect differ between datasets? The dataset labels of the units' paired differences are
    shuffled within each world, so a difference between worlds is not taken for one between datasets
    (permutation test of the between-dataset sum of squares, as in a one-way analysis of variance:
    M. J. Anderson, Austral Ecology 26 (2001))."""
    named = c.model_copy(update={"id": _at(c.id, "datasets")})
    first, second = (_cell(d, c.outcome, arm, model) for arm in (c.greater, c.than))
    place = {t.unit: (t.world, t.dataset, t.unit) for t in d.trials if t.dataset}
    units = sorted(place[u] for u in first.values.keys() & second.values.keys() if u in place)
    out = _Estimate(named, model, n=len(units))
    seed = _seed(d, named.id, model)
    out.detail = {"of": c.id, "resamples": RESAMPLES, "seed": seed, "datasets": []}
    names = sorted({name for _, name, _ in units})
    if len(names) < 2:
        out.detail["method"] = "not computed: fewer than two datasets have units with both conditions"
        return out
    diffs = np.array([first.values[u] - second.values[u] for _, _, u in units])
    labels = np.array([names.index(name) for _, name, _ in units])
    sizes = np.bincount(labels)
    means = np.bincount(labels, diffs) / sizes
    r = stats.between_groups(diffs, labels.tolist(), [w for w, _, _ in units], n=RESAMPLES, seed=seed)
    out.estimate, out.p = r.sd, r.p
    test = f"dataset labels shuffled within each world ({RESAMPLES:,} permutations)"
    if r.p is None:
        test = (
            "not tested: each world has one dataset, so a difference between datasets cannot be told from "
            "one between worlds"
        )
    out.detail |= {
        "method": f"standard deviation of the effect between datasets, weighted by their units; {test}",
        "statistic": r.statistic,
        "datasets": [
            {"dataset": name, "n": int(n), "estimate": float(mean)}
            for name, n, mean in zip(names, sizes, means, strict=True)
        ],
    }
    return out


def _by_dataset(d: _Data, contrasts: Sequence[Contrast], model: str, at: datetime) -> list[LabResult]:
    """Each registered contrast in every dataset by itself, and whether the datasets differ. A stage on
    fewer than two datasets has none of these rows."""
    out = []
    for c in contrasts:
        names = _datasets(d, _query(d, c.outcome, [c.greater, c.than], model))
        if len(names) < 2:
            continue
        for name in names:
            part = c.model_copy(update={"id": _at(c.id, name)})
            alpha = d.manifest.primary.alpha if c.test == "tost" else 0.05
            e = _contrast(d, part, model, alpha=alpha, family=1, dataset=name)
            e.detail |= {"of": c.id, "dataset": name, "adjustment": "none", "note": DESCRIPTIVE_SPLIT}
            out.append(_row(d, e, "by_dataset", f"{_label(c)}, {name} only", at, None, dataset=name))
        e = _heterogeneity(d, c, model)
        out.append(_row(d, e, "heterogeneity", f"{_label(c)}: does it differ by dataset?", at, None))
    return out


def _rates_by_dataset(d: _Data, model: str, at: datetime) -> list[LabResult]:
    out = []
    for metric, outcome in d.manifest.outcomes.items():
        arms = [*d.manifest.conditions, *d.derived]
        names = _datasets(d, _query(d, metric, arms, model))
        for name in names if len(names) > 1 else ():
            for arm in arms:
                e = _rate(d, metric, outcome, arm, model, name)
                e.detail |= {"of": f"{e.contrast.id.split(':')[0]}:{metric}:{arm}", "dataset": name}
                label = f"{metric} in {arm}, {name} only"
                out.append(_row(d, e, "by_dataset", label, at, None, arms=[arm], dataset=name))
    return out


# ---------------------------------------------------------------- computing and storing
@lru_cache(maxsize=1)
def _git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],  # noqa: S607
            cwd=Path(__file__).parent,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return out.stdout.strip()


def code_version() -> str:
    try:
        from argus.research.provenance import code_commit  # type: ignore[import-not-found,unused-ignore]
    except ModuleNotFoundError as exc:
        if exc.name != "argus.research.provenance":
            raise
        return os.environ.get("ARGUS_COMMIT") or _git_commit()
    return str(code_commit())


def _models(d: _Data) -> list[str]:
    planned = [p.key for p in d.manifest.models]
    found = {t.model_key for t in d.trials}
    return [m for m in planned if m in found] + sorted(found - set(planned))


def _label(c: Contrast) -> str:
    if c.test == "tost":
        return f"{c.greater} and {c.than} equivalent on {c.outcome}, margin {c.margin:g}"
    return f"{c.greater} {'above' if c.sided == 'one' else 'against'} {c.than} on {c.outcome}"


def derived_rule(rule: DerivedArm) -> dict[str, Any]:
    return {
        "sources": list(rule.sources),
        "metric": rule.metric,
        "equals": rule.equals,
        "then": rule.then,
        "otherwise": rule.otherwise,
    }


def _row(
    d: _Data,
    e: _Estimate,
    kind: str,
    label: str,
    at: datetime,
    p_adjusted: float | None,
    *,
    arms: Sequence[str] = (),
    world: str | None = None,
    dataset: str | None = None,
) -> LabResult:
    c = e.contrast
    arms = list(arms) or ([c.greater] if kind == "descriptive" else [c.greater, c.than])
    query = _query(d, c.outcome, arms, e.model, world, dataset)
    voids = void_shares(_select(d, query))
    detail = {
        **e.detail,
        "outcome": c.outcome,
        "arms": arms,
        "void": voids,
        "void_over_limit": sorted({v["condition"] for v in voids if v["over_limit"]}),
        "trials_pending": d.pending,
        "unblinded_early": d.stage.unblinded_at is not None,
    }
    if d.derived and ("recipe" in detail or d.derived.keys() & set(arms)):
        # What a reader without the pack needs to pick the same trials (bundle_verify).
        detail["derived"] = {name: derived_rule(rule) for name, rule in d.derived.items()}
    if "recipe" in detail or "derived" in detail:
        detail["oracles"] = {name: o.oracle for name, o in d.manifest.outcomes.items()}
    return LabResult(
        study_id=d.stage.study_id,
        protocol_id=d.stage.protocol_id,
        stage=d.stage.stage,
        repeat=d.stage.repeat,
        data_class=d.stage.data_class,
        kind=kind,
        contrast=c.id,
        label=label[:300],
        model_key=e.model,
        estimate=e.estimate,
        ci_low=e.low,
        ci_high=e.high,
        p_value=e.p,
        p_adjusted=p_adjusted,
        n=e.n,
        detail=detail,
        query=query,
        trial_set_hash=_set_hash(d, query),
        code_version=code_version(),
        created_at=at,
    )


async def _open(db: AsyncSession, row: LabStage) -> _Data:
    d = await _load(db, row)
    if is_blinded(d.stage, d.pending):
        raise StageBlinded(d.pending)
    return d


def _findings(d: _Data, model: str, at: datetime) -> list[LabResult]:
    """The pack's own estimates for one model, kept with the trials of the conditions they name."""
    estimates = getattr(d.pack, "estimates", None)  # packs.base.PackHooks
    if estimates is None:
        return []
    trials = [t for t in d.trials if t.model_key == model]
    rows = [
        _run_row(d, t, arm)
        for arm in [*d.manifest.conditions, *d.derived]
        for t in _arm_trials(d, trials, arm)
        if t.state == "done"
    ]
    out = []
    for f in estimates(d.manifest, rows, lambda name: _seed(d, name, model)):
        c = Contrast(id=f.id, outcome=f.metric, greater=f.arms[0], than=f.arms[-1], test="mcnemar_exact")
        e = _Estimate(c, model, f.estimate, f.low, f.high, None, f.n, dict(f.detail))
        out.append(_row(d, e, "descriptive", f.label, at, None, arms=f.arms, world=f.world))
    return out


async def compute(db: AsyncSession, study: LabStudy, stage: str, repeat: int = 0) -> list[LabResult]:
    """Everything the protocol registers for a stage, as new rows (older ones stay as they were).

    Per model family: the primary contrasts with Holm's adjustment, the secondary ones with
    Benjamini-Hochberg's, each condition's rates and shares, and what the study's pack adds. On two or
    more datasets, the contrasts and rates come once more for each, with a test of whether the effect
    differs between them. Raises
    :class:`StageBlinded` for a confirmatory stage with trials still to run, unless :func:`unblind`
    was called.
    """
    return await compute_stage(db, await _stage_row(db, study, stage, repeat))


async def compute_stage(db: AsyncSession, row: LabStage) -> list[LabResult]:
    """:func:`compute` for one stage by its row: a stage of an earlier version of the protocol too."""
    return await _compute(db, await _open(db, row))


async def _compute(db: AsyncSession, d: _Data) -> list[LabResult]:
    # Seconds of arithmetic: in a thread, so that a server doing it still answers.
    out = await asyncio.to_thread(_registered, d)
    db.add_all(out)
    await db.flush()
    return out


def _registered(d: _Data) -> list[LabResult]:
    """The rows of :func:`compute`. Reads what was loaded and touches no session."""
    primary, at = d.manifest.primary, utcnow()
    out: list[LabResult] = []
    models = _models(d)

    def family(contrasts: list[Contrast], kind: str, model: str) -> None:
        holm = kind == "primary" and primary.correction == "holm"
        size = len(contrasts) if holm else 1
        found = [_contrast(d, c, model, alpha=primary.alpha, family=size) for c in contrasts]
        # A contrast that could not be computed still counts toward the number of tests.
        raw = [1.0 if e.p is None else e.p for e in found]
        if kind == "secondary":
            adjusted, name = stats.benjamini_hochberg(raw), "Benjamini-Hochberg"
        elif holm:
            adjusted, name = stats.holm(raw), "Holm"
        else:
            adjusted, name = raw, "none"
        for e, p in zip(found, adjusted, strict=True):
            e.detail |= {"adjustment": name, "family_size": len(contrasts), "alpha": primary.alpha}
            out.append(_row(d, e, kind, _label(e.contrast), at, None if e.p is None else p))

    for model in models if primary.per_model else [ALL_MODELS][: len(models)]:
        family(primary.contrasts, "primary", model)
        family(d.manifest.secondary, "secondary", model)
        out += _by_dataset(d, [*primary.contrasts, *d.manifest.secondary], model, at)
    for model in models:
        for metric, outcome in d.manifest.outcomes.items():
            for arm in [*d.manifest.conditions, *d.derived]:
                e = _rate(d, metric, outcome, arm, model)
                out.append(_row(d, e, "descriptive", f"{metric} in {arm}", at, None))
        out += _rates_by_dataset(d, model, at)
        out += _findings(d, model, at)
    return out


async def exploratory(
    db: AsyncSession, study: LabStudy, stage: str, contrasts: Sequence[Contrast], repeat: int = 0
) -> list[LabResult]:
    """Contrasts the protocol does not register. They are marked exploratory for good, and their p
    values are not adjusted because nobody knows how many others were looked at (evidence rule 8)."""
    d = await _open(db, await _stage_row(db, study, stage, repeat))
    unknown = {c.outcome for c in contrasts} - set(d.manifest.outcomes)
    unknown |= {a for c in contrasts for a in (c.greater, c.than)} - {*d.manifest.conditions, *d.derived}
    if unknown:
        raise ValueError(f"not in the protocol: {', '.join(sorted(unknown))}")
    at, out = utcnow(), []
    for model in _models(d):
        for c in contrasts:
            named = c.model_copy(update={"id": f"exploratory:{c.id}"[:80]})
            e = _contrast(d, named, model, alpha=d.manifest.primary.alpha, family=1)
            e.detail["adjustment"] = "none"
            out.append(_row(d, e, "exploratory", _label(named), at, None))
    db.add_all(out)
    await db.flush()
    return out


async def unblind(
    db: AsyncSession, study: LabStudy, stage: str, reason: str, repeat: int = 0
) -> LabDeviation:
    """Open a confirmatory stage before it is complete. The look is recorded as a deviation, which
    prints in the export (evidence rule 7)."""
    if not reason.strip():
        raise ValueError("opening results early needs a reason")
    d = await _load(db, await _stage_row(db, study, stage, repeat))
    if not d.pending or d.stage.data_class not in BLINDED_CLASSES:
        raise ValueError("this stage is not blinded: nothing to open early")
    deviation = LabDeviation(
        protocol_id=d.stage.protocol_id,
        kind="unblind",
        reason=reason.strip(),
        change={
            "stage": stage,
            "repeat": repeat,
            "trials_ended": sum(t.state in ENDED for t in d.trials),
            "trials_pending": d.pending,
        },
    )
    db.add(deviation)
    d.stage.unblinded_at = d.stage.unblinded_at or utcnow()
    await db.flush()
    return deviation


async def is_stale(db: AsyncSession, result: LabResult) -> bool:
    """Have the trials behind a stored result changed since it was computed? The stored query is run
    again; a trial that ended, was edited or was scored again changes the hash."""
    several = result.query.get("rounds")  # a number over several rounds rests on a query for each
    hashes = []
    for q in several or [result.query]:
        stage = (
            await db.execute(
                select(LabStage).where(
                    LabStage.study_id == result.study_id,
                    LabStage.protocol_id == result.protocol_id,
                    LabStage.stage == q["stage"],
                    LabStage.repeat == q["repeat"],
                )
            )
        ).scalar_one_or_none()
        if stage is None:
            return True
        hashes.append(_set_hash(await _load(db, stage), q))
    return (rounds_hash(hashes) if several else hashes[0]) != result.trial_set_hash


def rounds_hash(hashes: Sequence[str]) -> str:
    """The trial-set hash of a number over several rounds: over the hash of each, in their order."""
    return hashlib.sha256("\n".join(hashes).encode()).hexdigest()


async def any_stale(db: AsyncSession, stage: LabStage, rows: Sequence[LabResult]) -> bool:
    """:func:`is_stale` for the results of one stage, reading its trials once."""
    if not rows:
        return False
    d = await _load(db, stage)

    def changed() -> bool:
        return any(_set_hash(d, r.query) != r.trial_set_hash for r in rows)

    return await asyncio.to_thread(changed)


async def latest_results(
    db: AsyncSession,
    study: LabStudy,
    stage: str,
    repeat: int = 0,
    *,
    protocol_id: uuid.UUID | None = None,
) -> list[LabResult]:
    """The rows of the newest :func:`compute`, and every exploratory row there is. Numbers over several
    rounds are not among them: they belong to a series and not to this stage."""
    version = LabResult.protocol_id == protocol_id if protocol_id is not None else true()
    rows = list(
        (
            await db.execute(
                select(LabResult)
                .where(LabResult.study_id == study.id, LabResult.stage == stage, LabResult.repeat == repeat)
                .where(LabResult.series_id.is_(None), version)
                .where(LabResult.kind.not_in(SEPARATE))
                .order_by(LabResult.created_at, LabResult.model_key, LabResult.contrast)
            )
        ).scalars()
    )
    # SQLite gives times back without their zone; every one here is UTC.
    at = {r.id: r.created_at.replace(tzinfo=None) for r in rows}
    newest = max((at[r.id] for r in rows if r.kind != "exploratory"), default=None)
    return [r for r in rows if r.kind == "exploratory" or at[r.id] == newest]
