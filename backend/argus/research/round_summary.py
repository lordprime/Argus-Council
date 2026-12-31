"""What several rounds show together: how far one result moves between them, and whether they agree on the
same items (plan, section 9).

Nothing here adds rounds up. A number is worked out in each round by itself (argus.research.results); the
rows of this module hold the mean, the lowest, the highest and the standard deviation of those numbers.
They have no interval and no p value, because N rounds are not one sample N times as large, and ``n`` is
the number of units of one round.

Works in the caller's transaction and does not commit, as the results of one stage do.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from argus.core.errors import Conflict
from argus.db.base import utcnow
from argus.research import results, rounds, stats
from argus.research.manifest import Manifest
from argus.research.packs.base import load_pack, same_items
from argus.research.record import utc
from argus.research.tables import LabProtocol, LabResult, LabSeries, LabStage, LabStudy

KINDS = ("rounds", "agreement")
REGISTERED = ("primary", "secondary")
COMPARED = (*REGISTERED, "descriptive")  # the results of a round that are set side by side
MIN_UNITS = 10
SPREAD = (
    "mean, lowest and highest of the estimates of {n} separate rounds, and their standard deviation. "
    "A spread between runs: the rounds are not added up, so there is no interval and no p value"
)
AGREEMENT = (
    "ICC(2,1): two-way random effects, absolute agreement, one measurement (Shrout and Fleiss 1979); "
    "percentile bootstrap over units ({resamples:,})"
)
NEW_UNITS = "Every round makes new units, so there are no two results of one unit to compare"
NEW_SCRIPTED = "A scripted team is drawn anew in every round, so there is no item to agree on"
ONE_ROUND = (
    "Only one round used these items: a confirmatory round and its replications have different ones. "
    "Two replications are needed"
)


@dataclass
class _Round:
    row: LabStage
    results: list[LabResult]
    data: Any  # results._Data

    @property
    def names(self) -> dict[str, Any]:
        r = self.row
        return {"round": r.round_no, "stage": r.stage, "repeat": r.repeat, "data_class": r.data_class}


# ------------------------------------------------------------------ computing
async def _finished(db: AsyncSession, series: LabSeries) -> list[LabStage]:
    return [r for r in await rounds.members(db, series) if r.state == "complete"]


async def is_blinded(db: AsyncSession, series: LabSeries) -> bool:
    """Whether a confirmatory round has trials to run, and nobody opened it with a reason."""
    from argus.research import views  # it reads this module's rows

    return any(i.blinded for i in await views.stage_infos(db, await rounds.members(db, series)))


async def compute(db: AsyncSession, study: LabStudy, series: LabSeries) -> list[LabResult]:
    """The spread of every contrast and rate over the rounds that are complete, and the agreement between
    rounds on the same items, as new rows. Results of a round that are missing or out of date are worked
    out first. Raises :class:`argus.research.results.StageBlinded` while a confirmatory round is closed.
    """
    found = []
    for row in await rounds.members(db, series):
        if row.state != "complete":
            if await is_blinded(db, series):
                raise results.StageBlinded((await results._load(db, row)).pending)
            continue
        own = await results.latest_results(db, study, row.stage, row.repeat, protocol_id=row.protocol_id)
        if not own or await results.any_stale(db, row, own):
            own = await results.compute_stage(db, row)
        found.append(_Round(row, [r for r in own if r.kind in COMPARED], await results._load(db, row)))
    if not found:
        raise Conflict("None of these rounds is complete yet")
    if ("scripted" in {f.row.data_class for f in found}) != (series.stage == "scripted"):
        raise ValueError("scripted rounds and rounds with models are never set side by side")
    out = await asyncio.to_thread(_rows, series, found, utcnow())
    db.add_all(out)
    await db.flush()
    return out


def _rows(series: LabSeries, found: list[_Round], at: datetime) -> list[LabResult]:
    return [*_spreads(series, found, at), *_agreements(series, found, at)]


def _common(series: LabSeries, found: Sequence[_Round], at: datetime) -> dict[str, Any]:
    classes = list(dict.fromkeys(f.row.data_class for f in found))
    return {
        "study_id": series.study_id,
        "protocol_id": series.protocol_id,
        "stage": series.stage,
        "repeat": 0,
        "series_id": series.id,
        # A confirmatory round and its replications together are no confirmatory result.
        "data_class": classes[-1],
        "code_version": results.code_version(),
        "created_at": at,
    }


def _spreads(series: LabSeries, found: list[_Round], at: datetime) -> list[LabResult]:
    groups: dict[tuple[str, str, str], list[tuple[_Round, LabResult]]] = {}
    for f in found:
        for r in f.results:
            groups.setdefault((r.kind, r.contrast, r.model_key), []).append((f, r))
    common, out = _common(series, found, at), []
    for (kind, contrast, model), rows in groups.items():
        values = [r.estimate for _, r in rows if r.estimate is not None]
        spread = spread_of(values)
        first = rows[0][1]
        out.append(
            LabResult(
                **common,
                kind="rounds",
                contrast=contrast,
                label=first.label,
                model_key=model,
                estimate=spread["mean"],
                n=min(r.n for _, r in rows),
                detail={
                    "rounds": [
                        {
                            **f.names,
                            "estimate": r.estimate,
                            "ci_low": r.ci_low,
                            "ci_high": r.ci_high,
                            "n": r.n,
                            "result_id": str(r.id),
                        }
                        for f, r in rows
                    ],
                    "low": spread["low"],
                    "high": spread["high"],
                    "sd": spread["sd"],
                    "of": contrast,
                    "of_kind": kind,
                    "metric": first.query["metric"],
                    "measure": _measure(first),
                    "arms": first.detail["arms"],
                    "data_classes": list(dict.fromkeys(f.row.data_class for f, _ in rows)),
                    "method": SPREAD.format(n=len(values)),
                },
                query={"series_id": str(series.id), "rounds": [r.query for _, r in rows]},
                trial_set_hash=results.rounds_hash([r.trial_set_hash for _, r in rows]),
            )
        )
    return out


def spread_of(values: Sequence[float]) -> dict[str, float | None]:
    """Mean, lowest, highest and standard deviation (n - 1) of one number per round. What cannot be known
    from them, such as the spread of a single round, is None."""
    if not values:
        return {"mean": None, "low": None, "high": None, "sd": None}
    mean = math.fsum(values) / len(values)
    sd = None
    if len(values) > 1:
        sd = math.sqrt(math.fsum((v - mean) ** 2 for v in values) / (len(values) - 1))
    return {"mean": mean, "low": min(values), "high": max(values), "sd": sd}


def _measure(r: LabResult) -> str:
    if r.kind in REGISTERED:
        return "difference"
    named = r.contrast.split(":")[0]
    return named if named in ("rate", "share") else "rate" if "k" in r.detail else "difference"


def _agreements(series: LabSeries, found: list[_Round], at: datetime) -> list[LabResult]:
    """For every outcome, condition and model: do two rounds say the same of the same item?"""
    d = found[-1].data
    # Units of one name are one item within a stage. A confirmatory round has items of its own.
    last = found[-1].row.stage
    alike = [f for f in found if f.row.stage == last]
    why = None
    if not same_items(d.pack, last):  # type: ignore[arg-type]
        why = NEW_SCRIPTED if last == "scripted" and same_items(d.pack, "pilot") else NEW_UNITS
    elif len(alike) < 2:
        why = ONE_ROUND if len(found) > 1 else "Two rounds are needed for agreement between them"
    common, out = _common(series, alike, at), []
    for metric in d.manifest.outcomes:
        for arm in [*d.manifest.conditions, *d.derived]:
            for model in results._models(d):
                out.append(_agreement(common, series, alike, metric, arm, model, why))
    return out


def _agreement(
    common: dict[str, Any],
    series: LabSeries,
    alike: list[_Round],
    metric: str,
    arm: str,
    model: str,
    why: str | None,
) -> LabResult:
    name = f"icc:{metric}:{arm}"
    detail: dict[str, Any] = {
        "metric": metric,
        "condition": arm,
        "rounds": [f.names for f in alike],
        "note": why,
    }
    queries = [results._query(f.data, metric, [arm], model) for f in alike]
    row = LabResult(
        **common,
        kind="agreement",
        contrast=name[:80],
        label=f"Agreement between rounds on {metric} in {arm}"[:300],
        model_key=model,
        n=0,
        detail=detail,
        query={"series_id": str(series.id), "rounds": queries},
        trial_set_hash=results.rounds_hash(
            [results._set_hash(f.data, q) for f, q in zip(alike, queries, strict=True)]
        ),
    )
    if why is not None:
        return row
    by_round = [
        {local(unit): v for unit, v in results._cell(f.data, metric, arm, model).values.items()}
        for f in alike
    ]
    everywhere = sorted(set.intersection(*(set(v) for v in by_round)))
    anywhere = set().union(*by_round)
    row.n = len(everywhere)
    detail["units_dropped_incomplete"] = len(anywhere) - len(everywhere)
    derived = alike[0].data.derived.get(arm)
    detail["derived"] = {arm: results.derived_rule(derived)} if derived is not None else {}
    detail["oracles"] = {name: o.oracle for name, o in alike[0].data.manifest.outcomes.items()}
    table = [[v[u] for v in by_round] for u in everywhere]
    if len(everywhere) < MIN_UNITS:
        detail["note"] = (
            f"{len(everywhere)} units have a value in every round. At least {MIN_UNITS} are needed"
        )
    elif len({v for line in table for v in line}) == 1:
        detail["note"] = "Every unit has the same value in every round, so there is nothing to correlate"
    else:
        seed = results._seed(alike[-1].data, name, model)
        found = stats.icc_absolute(table, results.RESAMPLES, seed)
        row.estimate = found.icc
        if math.isfinite(found.low):
            row.ci_low, row.ci_high = found.low, found.high
        detail |= {
            "method": AGREEMENT.format(resamples=results.RESAMPLES),
            "level": 0.95,
            "seed": seed,
            "resamples": results.RESAMPLES,
            "resamples_undefined": found.undefined,
        }
    return row


def local(unit: str) -> str:
    """The name of a unit within its stage and repeat: "confirm/r0/noise/0007" is "noise/0007"."""
    return unit.split("/", 2)[2]


# ------------------------------------------------------------------ reading
async def stored(db: AsyncSession, series: LabSeries) -> list[LabResult]:
    """The rows of the newest :func:`compute`."""
    query = (
        select(LabResult)
        .where(LabResult.series_id == series.id, LabResult.kind.in_(KINDS))
        .order_by(LabResult.created_at)
    )
    rows = list((await db.execute(query)).scalars())
    newest = max((r.created_at for r in rows), default=None)
    return [r for r in rows if r.created_at == newest]


async def is_stale(db: AsyncSession, series: LabSeries, rows: Sequence[LabResult]) -> bool:
    """Have the trials behind the summary changed, or has another round ended since? Reads each round's
    trials once."""
    if not rows:
        return False
    done = {(r.stage, r.repeat): r for r in await _finished(db, series)}
    used = {(q["stage"], q["repeat"]) for r in rows if r.kind == "rounds" for q in r.query["rounds"]}
    if used != set(done):
        return True
    hashes: dict[int, dict[tuple[str, int], str]] = {i: {} for i in range(len(rows))}
    for key, row in done.items():
        d = await results._load(db, row)

        def one(d: Any = d, key: tuple[str, int] = key) -> None:
            for i, r in enumerate(rows):
                for q in r.query["rounds"]:
                    if (q["stage"], q["repeat"]) == key:
                        hashes[i][key] = results._set_hash(d, q)

        await asyncio.to_thread(one)
        for t in (*d.trials, *(s for kept in d.scores.values() for s in kept)):
            db.expunge(t)  # a hundred rounds do not fit in one session
    return any(
        results.rounds_hash([hashes[i][q["stage"], q["repeat"]] for q in r.query["rounds"]])
        != r.trial_set_hash
        for i, r in enumerate(rows)
    )


def _order(m: Manifest, rows: Iterable[LabResult]) -> list[LabResult]:
    """Registered comparisons first, then the rest as they were computed."""
    place = {c.id: i for i, c in enumerate([*m.primary.contrasts, *m.secondary])}
    kinds = {k: i for i, k in enumerate(COMPARED)}
    metrics = {name: i for i, name in enumerate(m.outcomes)}
    arms = {name: i for i, name in enumerate(m.conditions)}

    def key(r: LabResult) -> tuple[Any, ...]:
        where = (metrics.get(r.detail["metric"], -1), arms.get((r.detail.get("arms") or [""])[0], len(arms)))
        return (
            kinds[r.detail["of_kind"]],
            r.model_key,
            place.get(r.contrast, 0),
            _measure_order(r),
            where,
            r.contrast,
        )

    return sorted(rows, key=key)


def _measure_order(r: LabResult) -> int:
    return 0 if r.contrast.split(":")[0] in ("rate", "share") else 1  # then the study's own estimates


async def read(db: AsyncSession, series: LabSeries) -> dict[str, Any]:
    """The summary as it was computed last, and whether it still holds. Nothing while a confirmatory round
    is closed."""
    m = Manifest.model_validate((await db.get_one(LabProtocol, series.protocol_id)).manifest)
    blinded = await is_blinded(db, series)
    rows = [] if blinded else await stored(db, series)
    pack = load_pack(m.pack.name)
    return {
        "series_id": series.id,
        "computed_at": utc(rows[0].created_at) if rows else None,
        "stale": await is_stale(db, series, rows),
        "blinded": blinded,
        "same_items": rounds.shares_items(series, pack),
        "contrasts": [_contrast_view(r) for r in _order(m, (r for r in rows if r.kind == "rounds"))],
        "agreement": [_agreement_view(r) for r in _by_name(m, (r for r in rows if r.kind == "agreement"))],
    }


def _by_name(m: Manifest, rows: Iterable[LabResult]) -> list[LabResult]:
    metrics = {name: i for i, name in enumerate(m.outcomes)}
    arms = {name: i for i, name in enumerate(m.conditions)}
    return sorted(
        rows,
        key=lambda r: (
            r.model_key,
            metrics[r.detail["metric"]],
            arms.get(r.detail["condition"], len(arms)),
            r.contrast,
        ),
    )


def _contrast_view(r: LabResult) -> dict[str, Any]:
    kept = ("round", "stage", "repeat", "data_class", "estimate", "ci_low", "ci_high", "n")
    return {
        "contrast": r.contrast,
        "label": r.label,
        "kind": r.detail["of_kind"],
        "outcome": r.detail["metric"],
        "model_key": r.model_key,
        "measure": r.detail["measure"],
        "rounds": [{k: one[k] for k in kept} for one in r.detail["rounds"]],
        "mean": r.estimate,
        "low": r.detail["low"],
        "high": r.detail["high"],
        "sd": r.detail["sd"],
    }


def _agreement_view(r: LabResult) -> dict[str, Any]:
    return {
        "outcome": r.detail["metric"],
        "condition": r.detail["condition"],
        "model_key": r.model_key,
        "icc": r.estimate,
        "ci_low": r.ci_low,
        "ci_high": r.ci_high,
        "units": r.n,
        "rounds": len(r.detail["rounds"]),
        "note": r.detail["note"],
    }
