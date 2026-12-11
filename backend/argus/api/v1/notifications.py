from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Query
from sqlalchemy import and_, or_, select

from argus.api.deps import CurrentPrincipal, DbDep, write_scope
from argus.core.errors import NotFound
from argus.db.models import Notification
from argus.services.notifications import mark_all_read, out, unread_count

# Marking read changes only the caller's own inbox, so viewers may do it too: reads need no scope,
# and the write scope check is skipped for the two read-marking POSTs.
router = APIRouter(
    prefix="/notifications",
    tags=["notifications"],
    dependencies=[write_scope("runs:write", exempt=("/read", "/read-all"))],
)


@router.get("")
async def list_notifications(
    principal: CurrentPrincipal,
    db: DbDep,
    unread: bool | None = None,
    limit: int = Query(default=30, ge=1, le=100),
    before: datetime | None = Query(default=None, description="Cursor: notifications created before this"),
    before_id: uuid.UUID | None = Query(
        default=None,
        description="Cursor tie-breaker: with `before`, also the notifications created at exactly "
        "`before` whose id sorts below this (pass `next_before` and `next_before_id` from a page)",
    ),
) -> dict:
    q = select(Notification).where(Notification.user_id == principal.id)
    if unread is True:
        q = q.where(Notification.read_at.is_(None))
    elif unread is False:
        q = q.where(Notification.read_at.is_not(None))
    if before is not None and before_id is not None:
        # Keyset on (created_at, id): notifications sharing a timestamp across a page boundary are
        # neither skipped nor repeated.
        q = q.where(
            or_(
                Notification.created_at < before,
                and_(Notification.created_at == before, Notification.id < before_id),
            )
        )
    elif before is not None:
        q = q.where(Notification.created_at < before)
    rows = list(
        (await db.execute(q.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit)))
        .scalars()
        .all()
    )
    body: dict = {"notifications": [out(n) for n in rows], "unread": await unread_count(db, principal.id)}
    if len(rows) == limit:
        # A full page may have more after it: the cursor for the next one.
        body["next_before"] = rows[-1].created_at.isoformat()
        body["next_before_id"] = str(rows[-1].id)
    return body


@router.get("/unread-count")
async def get_unread_count(principal: CurrentPrincipal, db: DbDep) -> dict:
    return {"unread": await unread_count(db, principal.id)}


@router.post("/read-all")
async def read_all(principal: CurrentPrincipal, db: DbDep) -> dict:
    marked = await mark_all_read(db, principal.id)
    return {"marked": marked, "unread": 0}


@router.post("/{notification_id}/read")
async def read_one(notification_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> dict:
    n = await db.get(Notification, notification_id)
    if n is None or n.user_id != principal.id:
        raise NotFound("Notification not found")
    if n.read_at is None:
        n.read_at = datetime.now(UTC)
        await db.flush()
    return out(n)
