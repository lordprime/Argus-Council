"""Hard caps. A trial's worst case is reserved before it starts, so trials running side by side
cannot add up to more than the stage's cap or the study's.

One conditional UPDATE decides, on both databases: of two workers that reach for the last dollar,
the database lets one through.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import case, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from argus.research.tables import LabStage, LabStudy, LabTrial

# Sums of cents in binary floating point: three trials of $0.10 must fit a cap of $0.30.
EPSILON = 1e-9


def _room(table: Any, usd: float) -> Any:
    return or_(
        table.cap_usd.is_(None),
        table.spent_usd + table.reserved_usd + usd <= table.cap_usd + EPSILON,
    )


async def _hold(db: AsyncSession, table: Any, row_id: uuid.UUID, usd: float) -> bool:
    res = await db.execute(
        update(table)
        .where(table.id == row_id, _room(table, usd))
        .values(reserved_usd=table.reserved_usd + usd)
        .execution_options(synchronize_session=False)
    )
    return bool(res.rowcount)  # type: ignore[attr-defined]


async def _drop(db: AsyncSession, table: Any, row_id: uuid.UUID, held: float, spent: float) -> None:
    left = table.reserved_usd - held
    await db.execute(
        update(table)
        .where(table.id == row_id)
        .values(reserved_usd=case((left > EPSILON, left), else_=0.0), spent_usd=table.spent_usd + spent)
        .execution_options(synchronize_session=False)
    )


async def reserve(db: AsyncSession, trial: LabTrial, usd: float) -> bool:
    """Hold ``usd``, the trial's worst case, on its stage and study. False: no room, nothing held.

    Runs in the caller's transaction. A scripted trial costs nothing and holds nothing.
    """
    if usd <= 0:
        return True
    if not await _hold(db, LabStage, trial.stage_id, usd):
        return False
    if not await _hold(db, LabStudy, trial.study_id, usd):
        await _drop(db, LabStage, trial.stage_id, usd, 0.0)
        return False
    await _note(db, trial, usd)
    return True


async def settle(db: AsyncSession, trial: LabTrial, actual_usd: float) -> None:
    """Replace what the trial held by what it cost."""
    held = trial.reserved_usd
    if held <= 0 and actual_usd <= 0:
        return
    await _drop(db, LabStage, trial.stage_id, held, actual_usd)
    await _drop(db, LabStudy, trial.study_id, held, actual_usd)
    await _note(db, trial, 0.0)


async def _note(db: AsyncSession, trial: LabTrial, usd: float) -> None:
    await db.execute(
        update(LabTrial)
        .where(LabTrial.id == trial.id)
        .values(reserved_usd=usd)
        .execution_options(synchronize_session=False)
    )
    trial.reserved_usd = usd


async def has_room(db: AsyncSession, stage_id: uuid.UUID) -> bool:
    """Would one more trial of this stage fit both caps right now?"""
    stage_room = select(LabStage.id).where(LabStage.id == stage_id, _room(LabStage, _worst(LabStage)))
    study_room = (
        select(LabStudy.id)
        .join(LabStage, LabStage.study_id == LabStudy.id)
        .where(LabStage.id == stage_id, _room(LabStudy, _worst(LabStage)))
    )
    return (await db.execute(stage_room)).first() is not None and (
        await db.execute(study_room)
    ).first() is not None


def _worst(stage: Any) -> Any:
    return stage.trial_cap_usd
