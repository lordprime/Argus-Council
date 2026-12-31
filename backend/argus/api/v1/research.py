"""The Argus Lab: registered experiments and their record. Every route answers 404 while the feature
is not installed or switched off, so a server without the Lab looks as if it had never heard of it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import select

from argus.api.deps import CurrentPrincipal, DbDep, write_scope
from argus.core.errors import NotFound
from argus.research.tables import LabWorker
from argus.services.features import LAB_WORKER_FRESH_S, FeatureSwitches


def require_lab(request: Request) -> None:
    features: FeatureSwitches = request.app.state.features
    if not features.is_on("lab"):
        raise NotFound("Not found")


router = APIRouter(
    prefix="/research", tags=["research"], dependencies=[Depends(require_lab), write_scope("lab:write")]
)


class WorkerOut(BaseModel):
    state: Literal["idle", "busy", "offline"]
    busy: int
    slots: int
    seen_at: datetime | None


class LabStatusOut(BaseModel):
    worker: WorkerOut


async def worker_status(db: Any, now: datetime | None = None) -> WorkerOut:
    """All workers that reported lately, taken together; the last one seen when none did."""
    fresh = (now or datetime.now(UTC)) - timedelta(seconds=LAB_WORKER_FRESH_S)
    rows = list((await db.execute(select(LabWorker).order_by(LabWorker.seen_at.desc()).limit(100))).scalars())
    live = [w for w in rows if w.seen_at.replace(tzinfo=w.seen_at.tzinfo or UTC) > fresh]
    busy = sum(w.busy for w in live)
    return WorkerOut(
        state="offline" if not live else "busy" if busy else "idle",
        busy=busy,
        slots=sum(w.slots for w in live),
        seen_at=rows[0].seen_at if rows else None,
    )


@router.get("/status", response_model=LabStatusOut)
async def lab_status(_: CurrentPrincipal, db: DbDep) -> LabStatusOut:
    return LabStatusOut(worker=await worker_status(db))
