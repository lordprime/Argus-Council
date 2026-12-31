"""The trial queue: leases, attempts and how a trial ends.

A trial is ``pending``, ``leased``, ``done`` or ``void``. A lease belongs to one worker *and* one
attempt number. Each write that ends or moves a trial first checks both, in the same transaction, so
a worker whose lease ran out cannot finish a trial that somebody else is now running (fencing).

Leasing is one UPDATE whose WHERE clause picks the rows. On Postgres the pick is ``FOR UPDATE SKIP
LOCKED``; SQLite runs one writer at a time, so there the same statement is atomic as it stands.

How often a trial is repeated: evidence rule 4 allows a trial hit by an infrastructure fault to be
repeated at most three times, and Task 8 has the fourth 503 void it. ``void_rules.max_attempts`` is
therefore the number of *repeats*: 3 means one first try and three more. A try that was handed back
(Ctrl-C) is kept as an attempt and is no fault, so it does not count.

Each function here commits its own transaction, because a lease nobody else can see is no lease.
"""

from __future__ import annotations

import uuid
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import bindparam, exists, func, insert, or_, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from argus.db.base import utcnow
from argus.providers.types import Usage
from argus.research import budget
from argus.research.blobs import sha256_text
from argus.research.faults import WORKER_LOST, repeated
from argus.research.packs.base import Raw, Score
from argus.research.record import row_hash
from argus.research.tables import (
    LabAttempt,
    LabBlob,
    LabProtocol,
    LabScore,
    LabStage,
    LabTrial,
)

Clock = Callable[[], datetime]
TTL_S = 120
RENEW_EVERY_S = 30
_FAULTS = ("retry", "lost", "void")  # attempt outcomes that use up a repeat
_QUIET = {"synchronize_session": False}
# Stages that only the code they were checked on may run.
PINNED = ("confirmatory", "replication")


class LeaseLost(RuntimeError):
    """The trial is no longer this worker's: its lease ran out and the trial moved on."""


@dataclass
class End:
    """How one attempt ended, and what that makes of its trial."""

    trial: LabTrial
    outcome: Literal["done", "void", "retry", "released", "lost"]
    failure: str | None = None
    category: str | None = None
    error: str | None = None
    scores: Sequence[Score] = ()
    # None: as stored with the attempt's output.
    cost_usd: float | None = None
    usage: Usage | None = None
    # False: what it cost is not known (a lost worker), so the worst case counts against the caps.
    cost_known: bool = True
    not_before: datetime | None = None
    detail: dict[str, Any] = field(default_factory=dict)  # added to the attempt's own

    @property
    def state(self) -> str:
        if self.outcome in ("done", "void"):
            return self.outcome
        return "pending"


# ------------------------------------------------------------------ leasing
async def lease(
    db: AsyncSession,
    worker_id: str,
    ttl: float = TTL_S,
    *,
    stage_id: uuid.UUID | None = None,
    commit: str = "",
    now: Clock = utcnow,
) -> LabTrial | None:
    """The next trial for ``worker_id``, with its attempt opened and its worst case reserved."""
    got = await lease_many(db, worker_id, 1, ttl, stage_id=stage_id, commit=commit, now=now)
    return got[0] if got else None


async def lease_many(
    db: AsyncSession,
    worker_id: str,
    limit: int,
    ttl: float = TTL_S,
    *,
    stage_id: uuid.UUID | None = None,
    commit: str = "",
    now: Clock = utcnow,
) -> list[LabTrial]:
    """Up to ``limit`` trials of one stage; more than one only where trials cost nothing.

    ``commit`` is the worker's code. A confirmatory stage was started on checks that passed for one
    commit, so a worker on another commit leaves it alone.
    """
    stages = select(LabStage).where(LabStage.state == "running")
    if stage_id is not None:
        stages = stages.where(LabStage.id == stage_id)
    if commit:
        stages = stages.where(or_(LabStage.data_class.not_in(PINNED), LabStage.commit == commit))
    rows = (await db.execute(stages.order_by(LabStage.created_at, LabStage.repeat))).scalars().all()
    targets = [(s.id, s.data_class, s.trial_cap_usd) for s in rows]
    for sid, _, _ in targets:
        await reclaim(db, sid, now=now)
    for sid, kind, worst in targets:
        trials = await _claim(db, sid, worker_id, limit if kind == "scripted" else 1, ttl, now())
        if not trials:
            continue
        if kind != "scripted" and not await budget.reserve(db, trials[0], worst):
            await db.rollback()  # no room under the cap: the trial stays pending, untouched
            continue
        await db.execute(
            insert(LabAttempt),
            [
                {
                    "trial_id": t.id,
                    "number": t.attempts,
                    "worker_id": worker_id,
                    "commit": commit,
                    "started_at": now(),
                }
                for t in trials
            ],
        )
        for t in trials:  # a snapshot: the queue's own statements are the only writers from here on
            db.expunge(t)
        await db.commit()
        return trials
    await db.commit()
    return []


def _locked(db: AsyncSession, picked: Any) -> Any:
    """The rows of ``picked`` for an ``IN``, skipping those another transaction holds.

    A CTE makes Postgres run the pick once, whatever its planner does with the UPDATE. SQLite needs no
    lock and must not get the CTE: Python's driver opens no transaction for a statement that starts
    with WITH, so a rollback would leave the trials leased.
    """
    if db.get_bind().dialect.name != "postgresql":
        return picked
    return select(picked.with_for_update(skip_locked=True).cte("picked").c.id)


async def _claim(
    db: AsyncSession, stage_id: uuid.UUID, worker_id: str, limit: int, ttl: float, at: datetime
) -> list[LabTrial]:
    picked = (
        select(LabTrial.id)
        .where(
            LabTrial.stage_id == stage_id,
            LabTrial.state == "pending",
            # On a pending trial this is the time before which it is not tried again.
            or_(LabTrial.lease_expires_at.is_(None), LabTrial.lease_expires_at <= at),
        )
        .order_by(LabTrial.order_index)
        .limit(limit)
    )
    res = await db.execute(
        update(LabTrial)
        .where(LabTrial.id.in_(_locked(db, picked)), LabTrial.state == "pending")
        .values(
            state="leased",
            lease_owner=worker_id,
            lease_expires_at=at + timedelta(seconds=ttl),
            attempts=LabTrial.attempts + 1,
        )
        .returning(LabTrial.id)
        .execution_options(**_QUIET)
    )
    return await _load(db, list(res.scalars()))


async def _load(db: AsyncSession, ids: list[uuid.UUID]) -> list[LabTrial]:
    if not ids:
        return []
    query = select(LabTrial).where(LabTrial.id.in_(ids)).order_by(LabTrial.order_index)
    rows = await db.execute(query.execution_options(populate_existing=True))
    return list(rows.scalars())


async def renew(db: AsyncSession, trial: LabTrial, ttl: float = TTL_S, *, now: Clock = utcnow) -> bool:
    """Extend the lease. False: it was lost, and the work must stop."""
    return trial.id in await renew_many(db, [trial], ttl, now=now)


async def renew_many(
    db: AsyncSession, trials: Sequence[LabTrial], ttl: float = TTL_S, *, now: Clock = utcnow
) -> set[uuid.UUID]:
    """Extend several leases of one worker; the ids of the trials it still holds."""
    held = await _held(db, trials, lease_expires_at=now() + timedelta(seconds=ttl))
    await db.commit()
    return held


async def _held(db: AsyncSession, trials: Sequence[LabTrial], **values: Any) -> set[uuid.UUID]:
    """The fence: which of ``trials`` are still leased to this worker for this attempt.

    It is an UPDATE, so the answer stays true until the transaction ends.
    """
    if not trials:
        return set()
    owner = trials[0].lease_owner
    res = await db.execute(
        update(LabTrial)
        .where(
            LabTrial.id.in_([t.id for t in trials]),
            LabTrial.state == "leased",
            LabTrial.lease_owner == owner,
        )
        .values(**(values or {"state": "leased"}))
        .returning(LabTrial.id, LabTrial.attempts)
        .execution_options(**_QUIET)
    )
    attempts = {row.id: row.attempts for row in res}
    return {t.id for t in trials if attempts.get(t.id) == t.attempts}


# ------------------------------------------------------------------ output
@dataclass
class Output:
    """One attempt's raw result, kept before anything looks at it."""

    trial: LabTrial
    raw: Raw
    cost_usd: float
    detail: dict[str, Any] = field(default_factory=dict)


async def store_outputs(db: AsyncSession, outputs: Sequence[Output]) -> set[uuid.UUID]:
    """Store raw outputs, usage and exposure, and commit them. The oracle is called only afterwards.

    Returns the trials that are still this worker's; the others are left as they are.
    """
    held = await _held(db, [o.trial for o in outputs])
    mine = [o for o in outputs if o.trial.id in held]
    if mine:
        await _put_outputs(db, {sha256_text(o.raw.output): o.raw.output.encode() for o in mine})
        await db.execute(
            _attempt_update("output_sha256", "cost_usd", "usage", "served_models", "detail", "run_id"),
            [
                {
                    **_attempt_key(o.trial),
                    "output_sha256": sha256_text(o.raw.output),
                    "cost_usd": o.cost_usd,
                    "usage": o.raw.usage.model_dump(mode="json"),
                    "served_models": o.raw.served_models,
                    "detail": o.detail,
                    "run_id": o.raw.run_id,
                }
                for o in mine
            ],
        )
    await db.commit()
    return held


async def _put_outputs(db: AsyncSession, blobs: dict[str, bytes]) -> None:
    dialect: Any = postgresql if db.get_bind().dialect.name == "postgresql" else sqlite
    rows = [
        # Sorted, so two workers that store the same texts take the locks in the same order.
        {"sha256": k, "kind": "output", "size": len(v), "data": zlib.compress(v, 6)}
        for k, v in sorted(blobs.items())
    ]
    await db.execute(dialect.insert(LabBlob).on_conflict_do_nothing(), rows)


def _attempt_key(trial: LabTrial) -> dict[str, Any]:
    return {"b_trial": trial.id, "b_number": trial.attempts}


def _attempt_update(*columns: str) -> Any:
    table = LabAttempt.__table__
    return (
        update(table)  # type: ignore[arg-type]
        .where(
            table.c.trial_id == bindparam("b_trial"),
            table.c.number == bindparam("b_number"),
            table.c.outcome == "running",
        )
        .values({c: bindparam(c) for c in columns})
    )


# ------------------------------------------------------------------ endings
async def finish(
    db: AsyncSession,
    trial: LabTrial,
    *,
    failure: str | None = None,
    scores: Sequence[Score] = (),
    cost_usd: float | None = None,
    usage: Usage | None = None,
    now: Clock = utcnow,
) -> None:
    """Close a trial for good. ``failure`` names an outcome that counts as a failure (rule 4)."""
    end = End(trial, "done", failure=failure, scores=scores, cost_usd=cost_usd, usage=usage)
    await end_one(db, end, now=now)


async def void(
    db: AsyncSession,
    trial: LabTrial,
    category: str,
    *,
    error: str | None = None,
    cost_usd: float = 0.0,
    cost_known: bool = True,
    now: Clock = utcnow,
) -> None:
    """Close a trial the infrastructure spoiled. It has no outcome and is never imputed."""
    end = End(trial, "void", category=category, error=error, cost_usd=cost_usd, cost_known=cost_known)
    await end_one(db, end, now=now)


async def fault(
    db: AsyncSession,
    trial: LabTrial,
    category: str,
    *,
    error: str | None = None,
    cost_usd: float = 0.0,
    cost_known: bool = True,
    usage: Usage | None = None,
    detail: dict[str, Any] | None = None,
    delay_s: float = 0.0,
    now: Clock = utcnow,
) -> Literal["retry", "void"]:
    """An infrastructure fault: try the trial again if the protocol allows one more, else void it."""
    left = await _repeats_left(db, trial, category)
    end = End(
        trial,
        "retry" if left > 0 else "void",
        category=category,
        error=error,
        cost_usd=cost_usd,
        cost_known=cost_known,
        usage=usage,
        detail=detail or {},
        not_before=now() + timedelta(seconds=delay_s) if left > 0 and delay_s > 0 else None,
    )
    await end_one(db, end, now=now)
    return "retry" if left > 0 else "void"


async def release(
    db: AsyncSession,
    trial: LabTrial,
    *,
    category: str | None = None,
    error: str | None = None,
    cost_usd: float = 0.0,
    cost_known: bool = True,
    usage: Usage | None = None,
    detail: dict[str, Any] | None = None,
    now: Clock = utcnow,
) -> None:
    """Hand a trial back unfinished. The attempt is kept and uses up no repeat."""
    end = End(
        trial,
        "released",
        category=category,
        error=error,
        cost_usd=cost_usd,
        cost_known=cost_known,
        usage=usage,
        detail=detail or {},
    )
    await end_one(db, end, now=now)


async def end_one(db: AsyncSession, end: End, *, now: Clock = utcnow) -> None:
    """End one attempt. Raises :class:`LeaseLost` when the trial is no longer this worker's."""
    if not await end_many(db, [end], now=now):
        raise LeaseLost(f"trial {end.trial.id} is no longer leased for attempt {end.trial.attempts}")


async def end_many(db: AsyncSession, ends: Sequence[End], *, now: Clock = utcnow) -> set[uuid.UUID]:
    """End several attempts of one worker in one transaction; the ids of those that were still its."""
    held = await _held(db, [e.trial for e in ends])
    mine = [e for e in ends if e.trial.id in held]
    if mine:
        for e in mine:
            if e.trial in db:  # written by the statements below, not by the session's own flush
                db.expunge(e.trial)
        await _apply(db, mine, now())
    await db.commit()
    return held


async def reclaim(db: AsyncSession, stage_id: uuid.UUID, *, now: Clock = utcnow) -> int:
    """Take back expired leases. The attempt stays, marked ``lost``; the trial runs again or is void."""
    at = now()
    expired = select(LabTrial.id).where(
        LabTrial.stage_id == stage_id, LabTrial.state == "leased", LabTrial.lease_expires_at <= at
    )
    res = await db.execute(
        update(LabTrial)
        .where(LabTrial.id.in_(_locked(db, expired)), LabTrial.state == "leased")
        .values(lease_expires_at=at)
        .returning(LabTrial.id)
        .execution_options(**_QUIET)
    )
    trials = await _load(db, list(res.scalars()))
    ends = [
        End(
            t,
            "lost" if await _repeats_left(db, t, WORKER_LOST) > 0 else "void",
            category=WORKER_LOST,
            error="The worker stopped renewing its lease",
            cost_known=t.data_class == "scripted",
        )
        for t in trials
    ]
    for t in trials:
        db.expunge(t)
    if ends:
        await _apply(db, ends, at)
    await db.commit()
    return len(ends)


async def _repeats_left(db: AsyncSession, trial: LabTrial, category: str) -> int:
    """How many more tries this trial has if its current one ends in ``category``."""
    protocol = await db.get_one(LabProtocol, trial.protocol_id)
    rules = protocol.manifest.get("void_rules") or {}
    retry_on = rules.get("retry_on", ["provider_5xx", "provider_timeout", WORKER_LOST])
    if not repeated(category, retry_on):
        return 0
    faults = select(func.count()).where(
        LabAttempt.trial_id == trial.id,
        LabAttempt.outcome.in_(_FAULTS),
        LabAttempt.number < trial.attempts,
    )
    used = (await db.execute(faults)).scalar_one()
    return max(0, int(rules.get("max_attempts", 3)) - used)


_TRIALS: Any = LabTrial.__table__
_TRIAL_END = (
    "state failure cost_usd usage reserved_usd lease_owner lease_expires_at finished_at output_sha256 "
    "run_id row_hash"
).split()
_TRIAL_UPDATE = (
    update(_TRIALS).where(_TRIALS.c.id == bindparam("b_id")).values({c: bindparam(c) for c in _TRIAL_END})
)
_ATTEMPT_END = "outcome category error cost_usd usage detail finished_at".split()


async def _apply(db: AsyncSession, ends: Sequence[End], at: datetime) -> None:
    """Write the endings of trials that are known to be held, in the caller's transaction."""
    log = await _attempt_log(db, [e.trial.id for e in ends])
    attempts, trials, scores = [], [], []
    for e in ends:
        trial, attempt = e.trial, log[e.trial.id][-1]
        cost = attempt["cost_usd"] if e.cost_usd is None else e.cost_usd
        usage = attempt["usage"] if e.usage is None else e.usage.model_dump(mode="json")
        detail = {**attempt["detail"], **e.detail}
        counted = cost
        if not e.cost_known:  # the caps count all it was allowed to cost
            counted = max(cost, trial.reserved_usd)
            detail |= {"cost_unknown": True, "counted_usd": counted}
        await budget.settle(db, trial, counted)
        attempt |= {
            "outcome": e.outcome,
            "category": e.failure if e.outcome == "done" else e.category,
            "error": e.error[:2000].replace("\0", "") if e.error else None,
            "cost_usd": cost,
            "usage": usage,
            "detail": detail,
            "finished_at": at,
        }
        attempts.append(
            {"b_trial": trial.id, "b_number": trial.attempts, **{c: attempt[c] for c in _ATTEMPT_END}}
        )
        own = [
            {
                "trial_id": trial.id,
                "attempt_id": attempt["id"],
                "metric": s.metric,
                "value": s.value,
                "oracle": s.oracle,
                "oracle_version": s.oracle_version,
                "detail": s.detail,
                "created_at": at,
            }
            for s in e.scores
        ]
        scores += own
        trial.state = e.state
        trial.failure = e.failure
        trial.cost_usd += cost
        total = Usage.model_validate(trial.usage or {}) + Usage.model_validate(usage or {})
        trial.usage = total.model_dump(mode="json")
        trial.reserved_usd = 0.0
        trial.lease_owner = None
        trial.lease_expires_at = e.not_before
        if e.outcome == "done":
            trial.output_sha256 = attempt["output_sha256"]
            trial.run_id = attempt["run_id"]
        if e.state != "pending":
            trial.finished_at = at
            trial.row_hash = row_hash(trial, log[trial.id], own)
        trials.append({"b_id": trial.id, **{c: getattr(trial, c) for c in _TRIAL_END}})
    await db.execute(_attempt_update(*_ATTEMPT_END), attempts)
    if scores:
        await db.execute(insert(LabScore), scores)
    await db.execute(_TRIAL_UPDATE, trials)


async def _attempt_log(db: AsyncSession, trial_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[dict[str, Any]]]:
    table: Any = LabAttempt.__table__
    log: dict[uuid.UUID, list[dict[str, Any]]] = {}
    query = select(table).where(table.c.trial_id.in_(trial_ids)).order_by(table.c.number)
    for row in (await db.execute(query)).mappings():
        log.setdefault(row["trial_id"], []).append(dict(row))
    return log


async def attempt_id(db: AsyncSession, trial: LabTrial) -> uuid.UUID:
    """The id of the attempt a lease opened."""
    query = select(LabAttempt.id).where(LabAttempt.trial_id == trial.id, LabAttempt.number == trial.attempts)
    return (await db.execute(query)).scalar_one()


async def unfinished(db: AsyncSession, stage_id: uuid.UUID) -> tuple[bool, bool]:
    """Does the stage still have pending trials, and leased ones?"""

    def some(state: str) -> Any:
        return exists().where(LabTrial.stage_id == stage_id, LabTrial.state == state)

    row = (await db.execute(select(some("pending"), some("leased")))).one()
    return bool(row[0]), bool(row[1])
