"""Tells the owner of a study what happened to it: webhooks and the inbox of the web interface.

The worker is a process of its own. It writes to the same outbox and inbox tables as the API, whose
dispatcher makes the deliveries, so an event survives a restart of either.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from argus.core.config import Settings
from argus.research.tables import LabStudy
from argus.services.notifications import Notifier
from argus.services.webhooks import WebhookDispatcher

Send = Callable[[uuid.UUID, str, dict[str, Any]], Awaitable[None]]


def sender(settings: Settings, sessionmaker: Any) -> Send:
    """The worker's ``hook``: stores an event for every webhook and inbox it concerns, and returns once
    it is stored. Nothing is delivered from here."""
    webhooks, inbox = WebhookDispatcher(settings, sessionmaker), Notifier(sessionmaker)

    async def send(owner_id: uuid.UUID, event: str, data: dict[str, Any]) -> None:
        await inbox.record(owner_id, event, data)
        await webhooks.enqueue(owner_id, event, data)

    return send


async def report_failed_checks(send: Send, owner_id: uuid.UUID, study: LabStudy | None, found: Any) -> int:
    """One ``lab.check.failed`` for each failed check in ``found``. Returns how many there were."""
    failed = [r for r in found if r.status == "fail"]
    for r in failed:
        await send(
            owner_id,
            "lab.check.failed",
            {
                "study_id": str(study.id) if study is not None else None,
                "study": study.key if study is not None else None,
                "check_id": r.id,
                "check": getattr(r, "name", ""),
                "summary": r.summary,
                "commit": getattr(r, "commit", None),
            },
        )
    return len(failed)
