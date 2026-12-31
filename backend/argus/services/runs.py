"""Run creation shared by the REST API and the MCP / A2A protocol layers."""

from __future__ import annotations

import asyncio
import math
import uuid
from collections import Counter
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from argus.agents.roles import ROLES, roster_for
from argus.api.schemas import RunIn
from argus.core.errors import ArgusError, Conflict, NotFound
from argus.core.logging import get_logger
from argus.core.metrics import PROTOCOL_BLOCKING_WAITS, PROTOCOL_WAITS_SHED
from argus.db.models import KnowledgeBase, Run
from argus.runtime.events import TERMINAL_STATUSES
from argus.runtime.guardrails import Guardrails
from argus.runtime.manager import RunManager
from argus.services import autocouncil
from argus.services.councils import get_council
from argus.services.llm import Route

log = get_logger(__name__)

DEFAULT_SIZES = {"chat": 2, "coding": 6, "research": 6}
MAX_LINKED_KBS = 20


async def owned_kb_ids(
    db: AsyncSession, owner_id: uuid.UUID, ids: list[uuid.UUID] | list[str], *, drop_missing: bool = False
) -> list[str]:
    """``ids`` as strings, after checking the owner has every one of them.

    A run stores its links as strings, so ids arrive as strings or UUIDs: both are normalised before
    they are compared with the database's. With ``drop_missing`` (resuming a run), a knowledge base
    deleted since is left out instead of refusing the run."""
    try:
        ids = [i if isinstance(i, uuid.UUID) else uuid.UUID(str(i)) for i in ids]
    except ValueError as exc:
        raise NotFound("Knowledge base not found") from exc
    wanted = set(ids)
    if not wanted:
        return []
    found = set(
        (
            await db.execute(
                select(KnowledgeBase.id).where(
                    KnowledgeBase.owner_id == owner_id, KnowledgeBase.id.in_(wanted)
                )
            )
        ).scalars()
    )
    if drop_missing:
        ids = [i for i in ids if i in found]
    elif found != wanted:
        raise NotFound("Knowledge base not found")
    return [str(i) for i in dict.fromkeys(ids)]


def ephemeral_roster(mode: str, size: int, provider: str, model: str) -> list[dict]:
    taken: Counter[str] = Counter()
    members = []
    for i, role in enumerate(roster_for(mode, size)):
        spec = ROLES[role]
        taken[role] += 1
        members.append(
            {
                "id": str(uuid.uuid4()),
                "name": spec.title if taken[role] == 1 else f"{spec.title} {taken[role]}",
                "role": role,
                "provider": provider,
                "model": model,
                "system_prompt": spec.system_prompt,
                "temperature": None,
                "position": i,
                "enabled": True,
                "config": {"tools": list(spec.default_tools), "overseer": spec.overseer},
            }
        )
    return members


def _name_seats(seats: list[autocouncil.PlannedSeat]) -> None:
    """Default names for unnamed seats, numbered per role like the default rosters."""
    taken: Counter[str] = Counter()
    for s in seats:
        taken[s.role] += 1
        if not s.name:
            title = ROLES[s.role].title
            s.name = title if taken[s.role] == 1 else f"{title} {taken[s.role]}"


def _budget_usd(mode: str, manager: RunManager, guardrails: dict[str, Any]) -> float | None:
    """The dollar budget the run will get, so the planned council can be fitted to it."""
    try:
        return Guardrails.resolve(mode_defaults(mode, manager), guardrails).budget.usd
    except ValidationError:
        return None  # reported properly when the run's guardrails are resolved


def mode_defaults(mode: str, manager: RunManager) -> dict:
    """Base guardrail layer per mode (council and run settings override it)."""
    from argus.sandbox.client import RemoteSandbox

    if mode == "coding" and isinstance(getattr(manager, "sandbox", None), RemoteSandbox):
        # Commands run in an isolated, network-less sandbox: no per-command approval needed.
        return {"approval_required": ["package_install", "remote_agent", "network_write"]}
    return {}


async def create_and_start_run(
    db: AsyncSession,
    manager: RunManager,
    owner_id: uuid.UUID,
    data: RunIn,
    *,
    parent_run_id: uuid.UUID | None = None,
) -> Run:
    council_guardrails: dict = {}
    if data.council_id:
        council = await get_council(db, owner_id, data.council_id)
        members = [
            {
                "id": str(m.id),
                "name": m.name,
                "role": m.role,
                "provider": m.provider,
                "model": m.model,
                "system_prompt": m.system_prompt,
                "temperature": m.temperature,
                "position": m.position,
                "enabled": m.enabled,
                "config": m.config,
            }
            for m in council.members
        ]
        council_guardrails = council.guardrails or {}
        snapshot = {"council_id": str(council.id), "name": council.name, "members": members}
        mode = data.mode if data.mode != "general" else council.mode
    elif data.seats:
        seats = [
            autocouncil.PlannedSeat(
                role=s.role, name=s.name or "", focus=s.focus, provider=s.provider, model=s.model
            )
            for s in data.seats
        ]
        _name_seats(seats)
        snapshot = {
            "council_id": None,
            "name": "Ad-hoc council",
            "members": autocouncil.snapshot_members(seats),
        }
        for member, seat in zip(snapshot["members"], data.seats, strict=True):
            member["config"].update(seat.seat_config())
        mode = data.mode
    elif data.auto_council or data.auto_models:
        size = data.size or (autocouncil.MAX_SEATS if data.auto_council else DEFAULT_SIZES.get(data.mode, 5))
        plan = await autocouncil.plan_council(
            db,
            manager.llm,
            owner_id,
            topic=data.topic,
            description=data.description,
            mode=data.mode,
            max_size=size,
            # Only a provider the caller actually chose counts as a preference (the fields have defaults).
            preferred=Route(data.provider, data.model)
            if {"provider", "model"} & data.model_fields_set and data.provider and data.model
            else None,
            roles=None if data.auto_council else roster_for(data.mode, size),
            auto_roles=data.auto_council,
            auto_models=data.auto_models,
            strategy=data.model_strategy,
            budget_usd=_budget_usd(data.mode, manager, data.guardrails),
        )
        if not plan.seats or not all(s.provider and s.model for s in plan.seats):
            raise ArgusError(
                "Could not plan a council: connect a provider first", details={"notes": plan.notes}
            )
        snapshot = {
            "council_id": None,
            "name": "Auto council" if data.auto_council else "Ad-hoc council",
            "members": autocouncil.snapshot_members(plan.seats),
            "plan": {k: v for k, v in plan.as_dict().items() if k != "seats"},
        }
        mode = data.mode
    else:
        size = data.size or DEFAULT_SIZES.get(data.mode, 5)
        snapshot = {
            "council_id": None,
            "name": "Ad-hoc council",
            "members": ephemeral_roster(data.mode, size, data.provider, data.model),
        }
        mode = data.mode
    try:
        rails = Guardrails.resolve(mode_defaults(mode, manager), council_guardrails, data.guardrails)
    except ValidationError as exc:
        raise ArgusError(
            "Invalid guardrails", details={"errors": exc.errors(include_url=False)[:10]}
        ) from exc
    run = Run(
        owner_id=owner_id,
        council_id=data.council_id,
        parent_run_id=parent_run_id,
        topic=data.topic,
        description=data.description,
        mode=mode,
        outputs=list(data.outputs),
        guardrails=rails.model_dump(),
        council_snapshot=snapshot,
        knowledge_base_ids=await owned_kb_ids(db, owner_id, data.knowledge_base_ids),
    )
    db.add(run)
    await db.commit()
    await manager.start(run.id)
    await db.refresh(run)
    # refresh() opened a transaction; end it so the pooled connection goes back to the pool. Callers
    # (blocking MCP/A2A calls) may now wait minutes for the run without pinning a connection.
    await db.commit()
    return run


async def resume_run(
    db: AsyncSession, manager: RunManager, owner_id: uuid.UUID, run_id: uuid.UUID, guardrails: dict[str, Any]
) -> Run:
    """Start a new run that continues a halted, failed or cancelled one (``argus.runtime.resume``).

    Same topic, council, outputs and knowledge; the old guardrails with ``guardrails`` merged over
    them. Limits and budget start fresh: the work it replays costs nothing again.
    """
    from argus.runtime.resume import RESUMABLE_STATUSES

    old = await db.get(Run, run_id)
    if old is None or old.owner_id != owner_id:
        raise NotFound("Run not found")
    if old.kind != "user":
        raise Conflict("The Lab repeats its own trials; this run cannot be continued")
    if old.parent_run_id is not None:
        raise ArgusError("Resume the top-level run; sub-councils resume with it")
    if old.status not in RESUMABLE_STATUSES:
        raise Conflict(f"Only halted, failed or cancelled runs can be resumed (this one is {old.status})")
    try:
        rails = Guardrails.resolve(old.guardrails, guardrails)
    except ValidationError as exc:
        raise ArgusError(
            "Invalid guardrails", details={"errors": exc.errors(include_url=False)[:10]}
        ) from exc
    run = Run(
        owner_id=owner_id,
        council_id=old.council_id,
        topic=old.topic,
        description=old.description,
        mode=old.mode,
        outputs=list(old.outputs or []),
        guardrails=rails.model_dump(),
        council_snapshot=old.council_snapshot,
        knowledge_base_ids=await owned_kb_ids(db, owner_id, old.knowledge_base_ids or [], drop_missing=True),
        resumed_from_id=old.id,
    )
    db.add(run)
    await db.commit()
    await manager.start(run.id)
    await db.refresh(run)
    await db.commit()
    return run


async def wait_terminal(
    sessionmaker: async_sessionmaker,
    run_id: uuid.UUID,
    timeout_s: float,
    *,
    manager: RunManager | None = None,
    poll_s: float = 1.0,
) -> Run:
    """Wait until the run is terminal or the timeout passes; returns the latest row.

    A run live in this process is awaited through its task (no database traffic while it runs).
    Otherwise (another replica, or a run that is not live) the row is polled every ``poll_s``.
    Each check uses its own short session, so no connection is held between checks.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(timeout_s, 0.0)
    while True:
        async with sessionmaker() as s:
            run = await s.get(Run, run_id)
        if run is None:
            raise NotFound("Run not found")
        remaining = deadline - loop.time()
        if run.status in TERMINAL_STATUSES or remaining <= 0:
            return run
        live = manager.live.get(run_id) if manager is not None else None
        task = getattr(live, "task", None)
        if task is not None and not task.done():
            # Wakes when the run task ends; never cancels it.
            await asyncio.wait({task}, timeout=remaining)
        else:
            await asyncio.sleep(min(poll_s, remaining))


class BlockingWaits:
    """Bounds how many inbound protocol calls may wait for a run at once in this process."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.active = 0

    def try_acquire(self) -> bool:
        if self.active >= self.limit:
            return False
        self.active += 1
        PROTOCOL_BLOCKING_WAITS.inc()
        return True

    def release(self) -> None:
        self.active -= 1
        PROTOCOL_BLOCKING_WAITS.dec()


def wait_seconds(value: Any, default: float) -> float:
    """Parse a client-supplied wait (seconds); invalid values mean ``default``."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return default
    return seconds if math.isfinite(seconds) else default


async def wait_for_run(state: Any, run: Run, timeout_s: float, *, protocol: str) -> Run:
    """Blocking-call wait for ``run`` (MCP ``wait_seconds``, A2A ``blocking``).

    The wait is capped by ``ARGUS_PROTOCOL_MAX_WAIT_S``. When ``ARGUS_PROTOCOL_MAX_BLOCKING_WAITS``
    callers are already waiting, the run's current state is returned at once (the client polls).
    The caller must not hold a DB transaction (``create_and_start_run`` commits before returning).
    """
    timeout = min(max(timeout_s, 0.0), state.settings.protocol_max_wait_s)
    if timeout <= 0:
        return run
    waits: BlockingWaits = state.blocking_waits
    if not waits.try_acquire():
        PROTOCOL_WAITS_SHED.labels(protocol).inc()
        log.warning("protocol.blocking_wait_shed", protocol=protocol, run_id=str(run.id), limit=waits.limit)
        return run
    try:
        return await wait_terminal(state.db.sessionmaker, run.id, timeout, manager=state.runs)
    finally:
        waits.release()
