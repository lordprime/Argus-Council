"""Which stored prompts and outputs belong to one account, for its export and its erasure.

A blob is stored once per content, so it carries no owner: it belongs to everyone whose rows name
its hash. The hashes are found wherever they are written (columns and JSON alike), so a new field
that records one needs no change here.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

import orjson
from sqlalchemy import ColumnElement, Table, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from argus.db.base import Base
from argus.db.models import Run, RunEvent
from argus.research.tables import LabAttempt, LabBlob, LabBranch, LabScore, LabStudy, LabTrial

_SHA256 = re.compile(rb"\b[0-9a-f]{64}\b")
_EVENTS = ("prompt.assembled", "prompt.served")  # the exposure log's events


def _owned(owner_id: uuid.UUID, mine: bool) -> list[Any]:
    """Selects over every row that can name a blob: the owner's, or everybody else's."""

    def whose(column: Any) -> ColumnElement[bool]:
        return column == owner_id if mine else column != owner_id

    trials = select(LabTrial.id).join(LabStudy).where(whose(LabStudy.owner_id))
    runs = select(Run.id).where(whose(Run.owner_id), Run.kind == "lab")
    t: dict[str, Table] = Base.metadata.tables  # type: ignore[assignment]
    return [
        select(t["lab_trials"]).where(LabTrial.id.in_(trials)),
        select(t["lab_attempts"]).where(LabAttempt.trial_id.in_(trials)),
        select(t["lab_scores"]).where(LabScore.trial_id.in_(trials)),
        select(t["lab_branches"]).where(or_(LabBranch.trial_id.in_(trials), LabBranch.run_id.in_(runs))),
        select(RunEvent.payload).where(RunEvent.run_id.in_(runs), RunEvent.type.in_(_EVENTS)),
    ]


async def _hashes(s: AsyncSession, owner_id: uuid.UUID, mine: bool) -> set[str]:
    found: set[str] = set()
    for query in _owned(owner_id, mine):
        rows = await s.stream(query)
        async for row in rows:
            found.update(m.decode() for m in _SHA256.findall(orjson.dumps(list(row), default=str)))
    return found


async def owned_blobs(s: AsyncSession, owner_id: uuid.UUID) -> list[str]:
    """The blobs named by this account's trials and lab runs."""
    wanted = sorted(await _hashes(s, owner_id, mine=True))
    out: list[str] = []
    for i in range(0, len(wanted), 500):
        out += (
            await s.execute(select(LabBlob.sha256).where(LabBlob.sha256.in_(wanted[i : i + 500])))
        ).scalars()
    return out


async def erase_blobs(s: AsyncSession, owner_id: uuid.UUID) -> int:
    """Delete the blobs only this account's rows name, and its branches without a trial (they would
    outlive their run). Call it before the rows go. Caller commits."""
    keys = await owned_blobs(s, owner_id)
    if keys:
        keys = sorted(set(keys) - await _hashes(s, owner_id, mine=False))
    for i in range(0, len(keys), 500):
        await s.execute(delete(LabBlob).where(LabBlob.sha256.in_(keys[i : i + 500])))
    runs = select(Run.id).where(Run.owner_id == owner_id)
    await s.execute(delete(LabBranch).where(LabBranch.trial_id.is_(None), LabBranch.run_id.in_(runs)))
    return len(keys)
