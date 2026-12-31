"""Record a finished run's performance: load its events, extract, replace its rows.

Recording is idempotent: the run's rows of the current ``METRICS_VERSION`` are deleted and written
again in one transaction, so recording twice leaves one row per seat. The run manager calls
:func:`record_run` when a run finishes (whatever its status) and never lets a failure here fail the
run; ``POST /performance/runs/{id}/recompute`` calls it for runs finished before.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from argus.db.models import AgentPerformance, PerformanceOutcome, Run, RunEvent
from argus.evaluation import METRICS_VERSION
from argus.evaluation.extract import TOOLS_KEPT, Extraction, RunFacts, extract, scores_of, seats_from_snapshot

# Events read whole (their payloads are small). thought.completed is read as a few scalars only, since
# it carries the model's full text.
FULL_EVENTS = (
    "member.joined",
    "council.role_assigned",
    "task.completed",
    "run.plan",
    "step.added",
    "step.status",
    "tool.call.started",
    "tool.call.completed",
    "citation.added",
    "artifact.upserted",
    "debate.claim",
    "debate.claim_status",
    "debate.challenge",
    "debate.response",
    "debate.resolution",
    "debate.position",
    "vote.opened",
    "vote.cast",
    "vote.closed",
    "intercept.raised",
    "correction.issued",
    "guardrail.violation",
    "approval.requested",
    "approval.resolved",
    "context.compacted",
    "context.condensed",
    "provider.fallback",
    "phase.degraded",
)
MAX_EVENTS = 200_000  # per run; a run this long is recorded from its first events only


def _path(*path: str, number: bool = False) -> Any:
    expr = RunEvent.payload[path]
    return expr.as_float() if number else expr.as_string()


_THOUGHT = {
    "member_id": _path("actor", "member_id"),
    "name": _path("actor", "name"),
    "role": _path("actor", "role"),
    "kind": _path("actor", "kind"),
    "provider": _path("data", "provider"),
    "model": _path("data", "model"),
    "finish": _path("data", "finish"),
    "tokens_in": _path("data", "tokens", "in", number=True),
    "tokens_out": _path("data", "tokens", "out", number=True),
    "reasoning_tokens": _path("data", "reasoning_tokens", number=True),
    "cost_usd": _path("data", "cost_usd", number=True),
    "estimated_cost_usd": _path("data", "estimated_cost_usd", number=True),
    "latency_ms": _path("data", "latency_ms", number=True),
}
_ACTOR_KEYS = ("member_id", "name", "role", "kind")


async def load_events(session: AsyncSession, run_id: uuid.UUID) -> list[dict[str, Any]]:
    """The run's events the extractor reads, in ``seq`` order, as ``{seq, type, actor, data, step_id}``."""
    out: list[dict[str, Any]] = []
    rows = await session.execute(
        select(RunEvent.seq, RunEvent.type, RunEvent.payload)
        .where(RunEvent.run_id == run_id, RunEvent.type.in_(FULL_EVENTS))
        .order_by(RunEvent.seq)
        .limit(MAX_EVENTS)
    )
    for seq, etype, payload in rows:
        payload = payload or {}
        out.append(
            {
                "seq": seq,
                "type": etype,
                "actor": payload.get("actor") or {},
                "data": payload.get("data") or {},
                "step_id": payload.get("step_id"),
            }
        )
    rows = await session.execute(
        select(RunEvent.seq, *(c.label(k) for k, c in _THOUGHT.items()))
        .where(RunEvent.run_id == run_id, RunEvent.type == "thought.completed")
        .order_by(RunEvent.seq)
        .limit(MAX_EVENTS)
    )
    for row in rows:
        values = dict(zip(_THOUGHT, row[1:], strict=True))
        actor = {k: values.pop(k) for k in _ACTOR_KEYS}
        out.append({"seq": row[0], "type": "thought.completed", "actor": actor, "data": values})
    out.sort(key=lambda e: e["seq"])
    return out


def _aware(ts: datetime | None) -> datetime:
    if ts is None:
        return datetime.now(UTC)
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def rows_for(run: Run, ex: Extraction) -> tuple[list[AgentPerformance], list[PerformanceOutcome]]:
    """The rows to store for one extraction (not yet added to a session)."""
    run_at = _aware(run.created_at)
    seats = {r.seat.member_id: r.seat for r in ex.records}
    records = []
    for r in ex.records:
        s, c = r.seat, r.counts
        records.append(
            AgentPerformance(
                run_id=run.id,
                owner_id=run.owner_id,
                council_id=run.council_id,
                run_at=run_at,
                run_status=str(ex.run.get("status") or run.status)[:24],
                mode=run.mode,
                member_id=s.member_id[:64],
                member_name=s.name[:120],
                role=s.role[:64],
                provider=s.provider[:64],
                model=s.model[:200],
                metrics_version=METRICS_VERSION,
                tokens_in=int(c["tokens_in"]),
                tokens_out=int(c["tokens_out"]),
                cost_usd=round(float(c["cost_usd"]), 8),
                latency_ms=int(c["latency_ms"]),
                counts={k: (round(v, 8) if isinstance(v, float) else v) for k, v in c.items()},
                scores=scores_of(c),
                context={
                    "overseer": s.overseer,
                    "ephemeral": s.ephemeral,
                    "stance": s.stance,
                    "models_used": dict(r.models_used),
                    "tools": dict(r.tools.most_common(TOOLS_KEPT)),
                    "calibration_pairs": [[p, y] for p, y in r.calibration],
                    "run": ex.run,
                },
            )
        )
    outcomes = []
    for o in ex.pairwise:
        a, b = seats.get(o.a_member_id), seats.get(o.b_member_id)
        if a is None or b is None:
            continue
        outcomes.append(
            PerformanceOutcome(
                run_id=run.id,
                owner_id=run.owner_id,
                council_id=run.council_id,
                run_at=run_at,
                mode=run.mode,
                kind=o.kind,
                source_key=o.source_key[:80],
                metrics_version=METRICS_VERSION,
                a_member_id=a.member_id[:64],
                a_role=a.role[:64],
                a_model=f"{a.provider}/{a.model}"[:270],
                b_member_id=b.member_id[:64],
                b_role=b.role[:64],
                b_model=f"{b.provider}/{b.model}"[:270],
                result=o.result,
            )
        )
    return records, outcomes


async def extract_run(
    session: AsyncSession, run: Run, *, status: str | None = None
) -> tuple[list[AgentPerformance], list[PerformanceOutcome]]:
    """Load the run's events so far and build its records. The rows are transient: nothing is added to
    the session (they hold only plain ids, no relationships), so the caller decides whether to store them."""
    events = await load_events(session, run.id)
    facts = RunFacts(
        run_id=str(run.id),
        mode=run.mode,
        status=status or run.status,
        seats=seats_from_snapshot(run.council_snapshot),
        depth=1 if run.parent_run_id else 0,
    )
    return rows_for(run, extract(facts, events))


async def record_run(
    sessionmaker: async_sessionmaker, run_id: uuid.UUID, *, status: str | None = None
) -> int:
    """Extract and store a run's records, replacing those of the same metrics version. Returns how
    many seat records were written (0 for an unknown run or a lab run). ``status`` overrides the
    stored one (the manager passes the status it is finishing the run with)."""
    async with sessionmaker() as session:
        run = await session.get(Run, run_id)
        if run is None or run.kind != "user":
            return 0  # a lab run is evidence for its study, never for model choice
        records, outcomes = await extract_run(session, run, status=status)
        for model in (AgentPerformance, PerformanceOutcome):
            await session.execute(
                delete(model).where(model.run_id == run.id, model.metrics_version == METRICS_VERSION)
            )
        session.add_all([*records, *outcomes])
        await session.commit()
        return len(records)
