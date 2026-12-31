"""In-app notifications: rows a user sees in the header bell when their runs finish or need approval, and
when a stage or check of the Lab ends."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from argus.core.logging import get_logger
from argus.db.models import Notification, Run

log = get_logger(__name__)

KINDS = (
    "run.completed",
    "run.failed",
    "run.halted",
    "approval.requested",
    "lab.stage.finished",
    "lab.check.failed",
    "lab.budget.reached",
    "lab.rounds.finished",
)

_TITLES = {
    "run.completed": "Run completed",
    "run.failed": "Run failed",
    "run.halted": "Run halted by a guardrail",
    "approval.requested": "Approval needed",
    "lab.stage.finished": "Lab stage finished",
    "lab.check.failed": "Lab check failed",
    "lab.budget.reached": "Lab spending cap reached",
    "lab.rounds.finished": "Lab rounds ended",
}
# What a row keeps of its event, for the link it opens.
_KEPT = (
    *("approval_id", "status", "mode", "study_id", "stage", "repeat", "data_class", "check_id"),
    "series_id",
)


def _clip(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def render(kind: str, topic: str, data: dict[str, Any]) -> tuple[str, str]:
    title = f"{_TITLES[kind]}: {_clip(topic, 200)}" if topic else _TITLES[kind]
    if kind == "approval.requested":
        body = str(data.get("summary") or "A council member is waiting for your decision.")
    elif kind == "run.completed":
        usage = data.get("usage") or {}
        body = f"Finished in {usage.get('steps', 0)} steps." if usage else "The council finished."
    elif kind == "lab.check.failed":
        body = f"{data.get('check_id')} {data.get('check') or ''}: {data.get('summary') or 'no detail'}"
    elif kind == "lab.rounds.finished":
        body = _rounds_line(data)
    elif kind.startswith("lab."):
        body = _stage_line(data)
    else:
        body = str(data.get("error") or "")
    return title[:300], _clip(body, 2000)


def _stage_line(data: dict[str, Any]) -> str:
    """How far a stage got, and what kind of data it holds. Never how it came out."""
    n = data.get("trials") or {}
    parts = [f"{data.get('stage')} stage, {data.get('data_class')} data"]
    parts.append(f"{n.get('done', 0)} of {data.get('planned', 0)} trials done")
    parts.append(f"{n.get('failed', 0)} failed, {n.get('void', 0)} void")
    if data.get("cap_usd") is not None:
        parts.append(f"${data.get('cost_usd') or 0:.2f} of ${data['cap_usd']:.2f} spent")
    return ". ".join(parts) + "."


def _rounds_line(data: dict[str, Any]) -> str:
    parts = [f"{data.get('stage')} stage, {data.get('data_class')} data"]
    parts.append(f"{data.get('rounds_done', 0)} of {data.get('rounds', 0)} rounds done")
    if data.get("cap_usd") is not None:
        parts.append(f"${data.get('cost_usd') or 0:.2f} of ${data['cap_usd']:.2f} spent")
    if data.get("note"):
        parts.append(str(data["note"]).rstrip("."))
    return ". ".join(parts) + "."


class Notifier:
    """Turns RunManager notify events into Notification rows without blocking the run.

    ``tasks`` may be shared with another dispatcher (the webhook one) so a single drain covers both.
    """

    def __init__(
        self, sessionmaker: async_sessionmaker, tasks: set[asyncio.Task[None]] | None = None
    ) -> None:
        self.sessionmaker = sessionmaker
        self.tasks: set[asyncio.Task[None]] = tasks if tasks is not None else set()

    def emit(self, user_id: uuid.UUID, event: str, data: dict[str, Any]) -> None:
        if event not in KINDS:
            return
        try:
            task = asyncio.get_running_loop().create_task(self.record(user_id, event, data))
        except RuntimeError:  # no running loop
            return
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def record(self, user_id: uuid.UUID, kind: str, data: dict[str, Any]) -> Notification | None:
        try:
            run_id = uuid.UUID(str(data["run_id"])) if data.get("run_id") else None
        except ValueError:
            run_id = None
        try:
            async with self.sessionmaker() as s:
                topic = str(data.get("topic") or data.get("study") or "")
                if run_id is not None and not topic:
                    topic = (await s.execute(select(Run.topic).where(Run.id == run_id))).scalar() or ""
                title, body = render(kind, topic, data)
                extra = {k: data[k] for k in _KEPT if data.get(k) is not None}
                row = Notification(
                    user_id=user_id, kind=kind, title=title, body=body, run_id=run_id, data=extra
                )
                s.add(row)
                await s.commit()
                return row
        except Exception:
            log.exception("notifications.record_failed", kind=kind, run_id=str(run_id))
            return None

    async def drain(self) -> None:
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)


def out(n: Notification) -> dict[str, Any]:
    return {
        "id": str(n.id),
        "kind": n.kind,
        "title": n.title,
        "body": n.body,
        "run_id": str(n.run_id) if n.run_id else None,
        "data": n.data or {},
        "read_at": n.read_at.isoformat() if n.read_at else None,
        "created_at": n.created_at.isoformat(),
    }


async def unread_count(db: AsyncSession, user_id: uuid.UUID) -> int:
    q = (
        select(func.count())
        .select_from(Notification)
        .where(Notification.user_id == user_id, Notification.read_at.is_(None))
    )
    return int((await db.execute(q)).scalar() or 0)


async def mark_all_read(db: AsyncSession, user_id: uuid.UUID) -> int:
    result = await db.execute(
        update(Notification)
        .where(Notification.user_id == user_id, Notification.read_at.is_(None))
        .values(read_at=datetime.now(UTC))
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]
