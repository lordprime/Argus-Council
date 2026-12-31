"""One parent run per unit, whoever gets there first.

The arms of a unit are separate trials, and any worker may lease any of them. The first one to be
leased runs the parent; the others wait for it and start their children from what it left. A row of
``lab_branches`` with a key made from the unit is the claim: the database lets one of them in. The
claim belongs to one attempt at a trial. When that attempt's lease is gone, so is its claim, and an
attempt that lost its claim can no longer write to it.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from argus.research.packs.base import TrialEnv, TrialSpec
from argus.research.queue import LeaseLost
from argus.research.record import utc
from argus.research.tables import LabAttempt, LabBranch, LabTrial

POLL_S = 0.5
_NAMESPACE = uuid.UUID("6f3c1f0e-3d0c-5b57-9f5e-0b5f6c3a4d11")


@dataclass(frozen=True)
class Parent:
    """What a unit's parent run came to."""

    run_id: str
    branch_id: str | None  # None: no overseer objected, and this is the outcome of every arm
    answer: str | None = None
    failure: str | None = None
    witness: str | None = None  # confirms | refutes | none; None when there was nothing to witness
    served_models: list[str] = field(default_factory=list)
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def triggered(self) -> bool:
        return self.branch_id is not None


async def shared_parent(
    spec: TrialSpec, env: TrialEnv, make: Callable[[], Awaitable[Parent]]
) -> tuple[Parent, bool]:
    """The unit's parent, and whether this call ran it."""
    if env.trial_id is None or env.attempt_id is None:  # run by hand, outside the queue
        return await make(), True
    async with env.sessionmaker() as s:
        stage = (await s.get_one(LabTrial, env.trial_id)).stage_id
    name = f"{stage}|{spec.unit}|{spec.model_key}|{spec.replicate}"
    key = uuid.uuid5(_NAMESPACE, name)
    while True:
        async with env.sessionmaker() as s:
            mine, parent = await _claim(s, key, env)
            await s.commit()
        if parent is not None:
            return parent, False
        if mine:
            break
        await asyncio.sleep(POLL_S)
    try:
        parent = await make()
        async with env.sessionmaker() as s:
            await _write(s, key, env, {"status": "ready", "parent": asdict(parent)}, parent.run_id)
            await s.commit()
    except BaseException:
        await asyncio.shield(_give_up(key, env))
        raise
    return parent, True


async def _claim(s: AsyncSession, key: uuid.UUID, env: TrialEnv) -> tuple[bool, Parent | None]:
    dialect: Any = postgresql if s.get_bind().dialect.name == "postgresql" else sqlite
    claim = {"status": "running", "attempt": str(env.attempt_id)}
    row = {"id": key, "trial_id": env.trial_id, "member_id": "", "messages_sha256": "", "state": claim}
    got = await s.execute(dialect.insert(LabBranch).values(row).on_conflict_do_nothing())
    if got.rowcount:
        return True, None
    state = await _locked(s, key)
    if state["status"] == "ready":
        return False, Parent(**state["parent"])
    if state["status"] == "running" and await _alive(s, uuid.UUID(state["attempt"]), env):
        return False, None
    await s.execute(update(LabBranch).where(LabBranch.id == key).values(state=claim, trial_id=env.trial_id))
    return True, None


async def _locked(s: AsyncSession, key: uuid.UUID) -> dict[str, Any]:
    """The claim's state, held until the transaction ends. The UPDATE takes the lock on both
    databases; SQLite knows no SELECT FOR UPDATE."""
    await s.execute(update(LabBranch).where(LabBranch.id == key).values(iteration=LabBranch.iteration))
    return (await s.execute(select(LabBranch.state).where(LabBranch.id == key))).scalar_one()


async def _alive(s: AsyncSession, attempt_id: uuid.UUID, env: TrialEnv) -> bool:
    """Does the attempt that made the claim still hold its lease?"""
    query = (
        select(LabTrial.lease_expires_at)
        .join(LabAttempt, LabAttempt.trial_id == LabTrial.id)
        .where(
            LabAttempt.id == attempt_id,
            LabAttempt.outcome == "running",
            LabTrial.state == "leased",
            LabTrial.attempts == LabAttempt.number,
        )
    )
    until = utc((await s.execute(query)).scalar_one_or_none())
    return until is not None and until > env.now()


async def _write(
    s: AsyncSession, key: uuid.UUID, env: TrialEnv, state: dict[str, Any], run_id: str | None = None
) -> None:
    held = await _locked(s, key)
    if held["status"] != "running" or held["attempt"] != str(env.attempt_id):
        raise LeaseLost("another attempt has taken over this unit's parent run")
    values: dict[str, Any] = {"state": state}
    if run_id is not None:
        values["run_id"] = uuid.UUID(run_id)
    await s.execute(update(LabBranch).where(LabBranch.id == key).values(**values))


async def _give_up(key: uuid.UUID, env: TrialEnv) -> None:
    """The parent was not finished: let the next trial of the unit run it."""
    try:
        async with env.sessionmaker() as s:
            await _write(s, key, env, {"status": "open"})
            await s.commit()
    except LeaseLost:
        pass
