"""Performance records of council seats: per run, aggregated, rated and checked for regressions.

Records are written when a run finishes (see argus.evaluation.recorder; a run still going is read live).
Every read here is scoped to the caller's own runs, and runs in the trash are left out of aggregates.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Query, Request
from sqlalchemy import select

from argus.api.deps import CurrentPrincipal, DbDep, write_scope
from argus.core.errors import Conflict, NotFound
from argus.db.models import AgentPerformance, PerformanceOutcome, Run
from argus.evaluation import METRICS_VERSION, aggregate
from argus.evaluation.recorder import extract_run, record_run
from argus.evaluation.schemas import (
    AggregatesOut,
    LeaderboardOut,
    RecomputeOut,
    RegressionsOut,
    RunPerformanceOut,
    SeatStatsOut,
)
from argus.runtime.events import TERMINAL_STATUSES

router = APIRouter(prefix="/performance", tags=["performance"], dependencies=[write_scope("runs:write")])

GroupBy = Literal["role", "model", "provider", "council", "mode", "member"]
Entity = Literal["model", "role", "member"]


async def _own_run(db, owner_id: uuid.UUID, run_id: uuid.UUID) -> Run:
    run = await db.get(Run, run_id)
    if run is None or run.owner_id != owner_id:
        raise NotFound("Run not found")
    return run


@router.get("/runs/{run_id}", response_model=RunPerformanceOut)
async def run_performance(run_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> RunPerformanceOut:
    """The seat records and pairwise outcomes of one run. A finished run returns the stored ones (empty
    if none were written); a run still going returns provisional ones computed now from its events so
    far, and nothing is stored."""
    run = await _own_run(db, principal.id, run_id)
    provisional = run.status not in TERMINAL_STATUSES
    records: Sequence[AgentPerformance]
    outcomes: Sequence[PerformanceOutcome]
    if provisional:
        live, outcomes = await extract_run(db, run)
        records = sorted(live, key=lambda r: (r.role, r.member_name, r.member_id))
    else:
        records = (
            await db.scalars(
                select(AgentPerformance)
                .where(AgentPerformance.run_id == run_id, AgentPerformance.metrics_version == METRICS_VERSION)
                .order_by(AgentPerformance.role, AgentPerformance.member_name, AgentPerformance.member_id)
            )
        ).all()
        outcomes = (
            await db.scalars(
                select(PerformanceOutcome)
                .where(
                    PerformanceOutcome.run_id == run_id, PerformanceOutcome.metrics_version == METRICS_VERSION
                )
                .order_by(PerformanceOutcome.id)
            )
        ).all()
    out = RunPerformanceOut.model_validate(
        {
            "run_id": run_id,
            "metrics_version": METRICS_VERSION,
            "records": records,
            "outcomes": outcomes,
            "provisional": provisional,
        },
        from_attributes=True,
    )
    for rec in out.records:
        rec.stats = SeatStatsOut.model_validate(
            aggregate.seat_stats(rec.counts, (rec.context or {}).get("calibration_pairs"))
        )
    return out


@router.post("/runs/{run_id}/recompute", response_model=RecomputeOut)
async def recompute(
    run_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep, request: Request
) -> RecomputeOut:
    """Extract the run's records again from its events, replacing the stored ones (idempotent)."""
    run = await _own_run(db, principal.id, run_id)
    if run.status not in TERMINAL_STATUSES:
        raise Conflict("The run has not finished yet")
    if run.kind != "user":
        raise Conflict("Lab runs keep no performance records; their results are in the Lab")
    written = await record_run(request.app.state.db.sessionmaker, run_id)
    return RecomputeOut(run_id=run_id, metrics_version=METRICS_VERSION, records=written)


@router.get("/aggregates", response_model=AggregatesOut)
async def aggregates(
    principal: CurrentPrincipal,
    db: DbDep,
    group_by: GroupBy = "role",
    days: int = Query(default=30, ge=1, le=365),
    council_id: uuid.UUID | None = None,
    mode: str | None = Query(default=None, max_length=32),
    role: str | None = Query(default=None, max_length=64),
    model: str | None = Query(default=None, max_length=270),
    sort: str = Query(default="task_success_rate", max_length=64),
) -> AggregatesOut:
    """Per group sums, rates with Wilson intervals and shrunk values, clustered means and calibration."""
    since, until = aggregate.window(days)
    records, truncated = await aggregate.load_records(
        db,
        principal.id,
        group_by=group_by,
        since=since,
        council_id=council_id,
        mode=mode,
        role=role,
        model=model,
    )
    return AggregatesOut.model_validate(
        {
            "group_by": group_by,
            "since": since,
            "until": until,
            "metrics_version": METRICS_VERSION,
            "records": len(records),
            "truncated": truncated,
            "groups": aggregate.summarise(records, sort=sort),
            "metrics": aggregate.metric_catalogue(),
        }
    )


@router.get("/leaderboard", response_model=LeaderboardOut)
async def leaderboard(
    principal: CurrentPrincipal,
    db: DbDep,
    entity: Entity = "model",
    days: int = Query(default=90, ge=1, le=365),
    kind: str | None = Query(default=None, max_length=40),
    council_id: uuid.UUID | None = None,
    mode: str | None = Query(default=None, max_length=32),
) -> LeaderboardOut:
    """Bradley-Terry ratings from pairwise outcomes (challenges won and lost), with bootstrap intervals."""
    since, _ = aggregate.window(days)
    rows, truncated = await aggregate.load_outcomes(
        db, principal.id, since=since, council_id=council_id, mode=mode, kind=kind
    )
    return LeaderboardOut.model_validate(
        {
            "entity": entity,
            "kind": kind,
            "since": since,
            "metrics_version": METRICS_VERSION,
            "outcomes": len(rows),
            "truncated": truncated,
            "min_comparisons": aggregate.MIN_COMPARISONS,
            "min_runs": aggregate.MIN_RUNS,
            "entries": aggregate.leaderboard(rows, entity),
        }
    )


@router.get("/regressions", response_model=RegressionsOut)
async def regressions(
    principal: CurrentPrincipal,
    db: DbDep,
    group_by: GroupBy = "model",
    recent_days: int = Query(default=7, ge=1, le=90),
    baseline_days: int = Query(default=30, ge=1, le=365),
    council_id: uuid.UUID | None = None,
    mode: str | None = Query(default=None, max_length=32),
    alpha: float = Query(default=0.05, gt=0, lt=1),
    min_effect: float = Query(default=0.05, ge=0, le=1),
) -> RegressionsOut:
    """Each group's last ``recent_days`` against the ``baseline_days`` before them."""
    recent_since, until = aggregate.window(recent_days)
    baseline_since = recent_since - timedelta(days=baseline_days)
    common = {"group_by": group_by, "council_id": council_id, "mode": mode}
    recent, cut_recent = await aggregate.load_records(db, principal.id, since=recent_since, **common)
    baseline, cut_base = await aggregate.load_records(
        db, principal.id, since=baseline_since, until=recent_since, **common
    )
    return RegressionsOut.model_validate(
        {
            "group_by": group_by,
            "recent_since": recent_since,
            "baseline_since": baseline_since,
            "until": until,
            "metrics_version": METRICS_VERSION,
            "truncated": cut_recent or cut_base,
            "min_recent": aggregate.MIN_RECENT,
            "min_baseline": aggregate.MIN_BASELINE,
            "alpha": alpha,
            "results": aggregate.regressions(recent, baseline, alpha=alpha, min_effect=min_effect),
        }
    )
