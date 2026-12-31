from __future__ import annotations

import asyncio
import base64
import contextlib
import secrets
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Literal

import orjson
from fastapi import APIRouter, Query, Request, status
from fastapi.responses import PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import load_only

from argus.api.deps import CacheDep, CurrentPrincipal, DbDep, SettingsDep, resolve_principal, write_scope
from argus.api.idempotency import idempotent
from argus.api.schemas import (
    A2ASendIn,
    ApprovalDecisionIn,
    AutoModeIn,
    BudgetIn,
    ExportIn,
    InterventionIn,
    PlanIn,
    ResumeIn,
    RunDetail,
    RunIn,
    RunOut,
)
from argus.api.sse import END, HEARTBEAT, SseHub
from argus.core.errors import ArgusError, Conflict, NotFound, Unauthorized
from argus.db.models import Artifact, Run
from argus.knowledge import service as knowledge
from argus.runtime.events import TERMINAL_STATUSES, load_events
from argus.runtime.manager import RunManager
from argus.runtime.snapshot import SnapshotReducer
from argus.services import autocouncil
from argus.services.llm import Route
from argus.services.runs import MAX_LINKED_KBS, create_and_start_run, owned_kb_ids, resume_run

# stream-ticket only grants read access to a run's own event stream.
router = APIRouter(
    prefix="/runs", tags=["runs"], dependencies=[write_scope("runs:write", exempt=("/stream-ticket",))]
)

TICKET_TTL_S = 300
HEARTBEAT_S = 15.0
SNAPSHOT_PAGE = 1000  # events per query when reducing a snapshot

RunView = Literal["active", "archived", "trash", "all"]


def _manager(request: Request) -> RunManager:
    return request.app.state.runs


async def _own_run(db, owner_id: uuid.UUID, run_id: uuid.UUID) -> Run:
    run = await db.get(Run, run_id)
    if run is None or run.owner_id != owner_id:
        raise NotFound("Run not found")
    return run


@router.post("", response_model=RunOut, status_code=status.HTTP_201_CREATED)
async def create_run(data: RunIn, principal: CurrentPrincipal, db: DbDep, request: Request, cache: CacheDep):
    principal.require_scope("runs:write")

    async def run() -> RunOut:
        return RunOut.model_validate(await create_and_start_run(db, _manager(request), principal.id, data))

    return await idempotent(request, cache, str(principal.id), 201, run)


@router.post("/plan")
async def plan_run(data: PlanIn, principal: CurrentPrincipal, db: DbDep, request: Request) -> dict:
    """Preview the council the server would compose for a task, with a model for every seat.

    Send the returned ``seats`` back as ``RunIn.seats`` to start exactly this council.
    """
    principal.require_scope("runs:write")
    plan = await autocouncil.plan_council(
        db,
        _manager(request).llm,
        principal.id,
        topic=data.topic,
        description=data.description,
        mode=data.mode,
        max_size=data.max_size,
        preferred=Route(data.provider, data.model) if data.provider and data.model else None,
        roles=data.roles,
        auto_roles=data.auto_council and data.roles is None,
        auto_models=data.auto_models,
        strategy=data.model_strategy,
        budget_usd=data.budget_usd,
    )
    return plan.as_dict()


@router.get("", response_model=list[RunOut])
async def list_runs(
    request: Request,
    principal: CurrentPrincipal,
    db: DbDep,
    status_: str | None = Query(default=None, alias="status"),
    mode: str | None = None,
    council_id: uuid.UUID | None = None,
    before: datetime | None = Query(default=None, description="Cursor: return runs created before this time"),
    before_id: uuid.UUID | None = Query(
        default=None, description="Cursor tie-breaker: with `before`, the id of the last run already seen"
    ),
    limit: int = Query(default=50, ge=1, le=200),
    view: RunView = Query(
        default="active",
        description="active (default), archived, trash, or all (everything not in the trash)",
    ),
):
    # Only the RunOut columns: never the result text or the council snapshot (polled every 10 s).
    columns = [f for f in RunOut.model_fields if f != "pending_approvals"]
    q = (
        select(Run)
        .options(load_only(*(getattr(Run, f) for f in columns)))
        .where(Run.owner_id == principal.id, Run.parent_run_id.is_(None), Run.kind == "user")
    )
    if view == "trash":
        q = q.where(Run.trashed_at.is_not(None))
    else:
        q = q.where(Run.trashed_at.is_(None))
        if view == "active":
            q = q.where(Run.archived_at.is_(None))
        elif view == "archived":
            q = q.where(Run.archived_at.is_not(None))
    if before and before_id:
        # Keyset on (created_at, id) so runs sharing a timestamp are not skipped at a page boundary.
        q = q.where(or_(Run.created_at < before, and_(Run.created_at == before, Run.id < before_id)))
    elif before:
        q = q.where(Run.created_at < before)
    if status_:
        q = q.where(Run.status == status_)
    if mode:
        q = q.where(Run.mode == mode)
    if council_id:
        q = q.where(Run.council_id == council_id)
    rows = await db.execute(q.order_by(Run.created_at.desc(), Run.id.desc()).limit(limit))
    runs = list(rows.scalars())
    manager = _manager(request)
    out = [RunOut.model_validate(r) for r in runs]
    for item in out:
        item.pending_approvals = manager.pending_approvals(item.id)
    return out


@router.get("/{run_id}", response_model=RunDetail)
async def get_run(run_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep):
    return await _own_run(db, principal.id, run_id)


@router.delete("/{run_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_run(run_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep):
    """Delete a run permanently (the UI moves runs to the trash first; see ``/trash``).

    Sub-runs are refused (409): the parent's event log, graph and cost totals point at them, so
    they are deleted with their parent (``runs.parent_run_id`` cascades), never on their own.
    """
    run = await _own_run(db, principal.id, run_id)
    if run.parent_run_id is not None:
        raise Conflict("Sub-runs are deleted with their parent run; delete the parent run instead")
    if run.status not in TERMINAL_STATUSES:
        raise ArgusError("Cancel the run before deleting it")
    await db.delete(run)


def _not_lab(run: Run, what: str) -> None:
    if run.kind != "user":
        raise Conflict(f"A Lab run is part of its study's record; it cannot be {what}")


async def _top_level(db, owner_id: uuid.UUID, run_id: uuid.UUID) -> Run:
    run = await _own_run(db, owner_id, run_id)
    if run.parent_run_id is not None:
        raise ArgusError("Sub-runs follow their parent run; archive or trash the parent instead")
    return run


@router.post("/{run_id}/archive", response_model=RunOut)
async def archive_run(run_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep):
    run = await _top_level(db, principal.id, run_id)
    if run.trashed_at is not None:
        raise ArgusError("Restore the run from the trash first")
    run.archived_at = run.archived_at or datetime.now(UTC)
    await db.flush()
    return run


@router.post("/{run_id}/unarchive", response_model=RunOut)
async def unarchive_run(run_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep):
    run = await _top_level(db, principal.id, run_id)
    run.archived_at = None
    await db.flush()
    return run


@router.post("/{run_id}/trash", response_model=RunOut)
async def trash_run(run_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep):
    """Move a finished run to the trash; it is purged after ``retention_trash_days``."""
    run = await _top_level(db, principal.id, run_id)
    _not_lab(run, "moved to the trash")
    if run.status not in TERMINAL_STATUSES:
        raise ArgusError("Cancel the run before moving it to the trash")
    run.trashed_at = run.trashed_at or datetime.now(UTC)
    await db.flush()
    return run


@router.post("/{run_id}/restore", response_model=RunOut)
async def restore_run(run_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep):
    run = await _top_level(db, principal.id, run_id)
    run.trashed_at = None
    await db.flush()
    return run


@router.post("/trash/empty")
async def empty_trash(principal: CurrentPrincipal, db: DbDep) -> dict:
    """Permanently delete every run in the caller's trash (artifact blobs are swept by retention)."""
    principal.require_scope("runs:write")
    rows = await db.execute(
        select(Run).where(
            Run.owner_id == principal.id,
            Run.parent_run_id.is_(None),
            Run.trashed_at.is_not(None),
            Run.kind == "user",
        )
    )
    runs = list(rows.scalars())
    for run in runs:
        await db.delete(run)
    return {"deleted": len(runs)}


class KnowledgeLinkIn(BaseModel):
    knowledge_base_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_LINKED_KBS)


@router.get("/{run_id}/knowledge")
async def run_knowledge(run_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> dict:
    """Knowledge bases linked to this run."""
    run = await _own_run(db, principal.id, run_id)
    return {"linked": await knowledge.linked_summary(db, principal.id, run.knowledge_base_ids or [])}


@router.post("/{run_id}/knowledge")
async def link_knowledge(
    run_id: uuid.UUID, data: KnowledgeLinkIn, principal: CurrentPrincipal, db: DbDep, request: Request
) -> dict:
    """Link knowledge bases to a run, before or while it runs; live agents use them from their next turn."""
    run = await _own_run(db, principal.id, run_id)
    _not_lab(run, "given other knowledge")
    await owned_kb_ids(db, principal.id, data.knowledge_base_ids)
    current = [str(i) for i in run.knowledge_base_ids or []]
    added = [str(i) for i in dict.fromkeys(data.knowledge_base_ids) if str(i) not in current]
    if len(current) + len(added) > MAX_LINKED_KBS:
        raise ArgusError(f"A run can link at most {MAX_LINKED_KBS} knowledge bases")
    run.knowledge_base_ids = current + added
    await db.flush()
    linked = await knowledge.linked_summary(db, principal.id, run.knowledge_base_ids)
    await db.commit()
    live = False
    if added:
        names = [k["name"] for k in linked if k["id"] in added]
        live = await _manager(request).knowledge_changed(
            run_id,
            linked,
            {"action": "linked", "knowledge_base_ids": added, "names": names},
            user_name=principal.user.display_name or "You",
        )
    return {"linked": linked, "added": added, "live": live}


@router.delete("/{run_id}/knowledge/{kb_id}")
async def unlink_knowledge(
    run_id: uuid.UUID, kb_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep, request: Request
) -> dict:
    run = await _own_run(db, principal.id, run_id)
    _not_lab(run, "given other knowledge")
    current = [str(i) for i in run.knowledge_base_ids or []]
    if str(kb_id) not in current:
        raise NotFound("That knowledge base is not linked to this run")
    gone = next((k for k in await knowledge.linked_summary(db, principal.id, [kb_id])), None)
    run.knowledge_base_ids = [i for i in current if i != str(kb_id)]
    await db.flush()
    linked = await knowledge.linked_summary(db, principal.id, run.knowledge_base_ids)
    await db.commit()
    await _manager(request).knowledge_changed(
        run_id,
        linked,
        {"action": "unlinked", "knowledge_base_ids": [str(kb_id)], "names": [gone["name"]] if gone else []},
        user_name=principal.user.display_name or "You",
    )
    return {"linked": linked}


@router.post("/{run_id}/continue", response_model=RunOut, status_code=status.HTTP_201_CREATED)
async def continue_run(
    run_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbDep,
    request: Request,
    cache: CacheDep,
    data: ResumeIn | None = None,
):
    """Resume a halted, failed or cancelled run where it stopped, as a new run.

    The new run replays every task the old one finished (no model calls) and does only the rest.
    """
    principal.require_scope("runs:write")

    async def run() -> RunOut:
        new = await resume_run(db, _manager(request), principal.id, run_id, (data or ResumeIn()).guardrails)
        return RunOut.model_validate(new)

    return await idempotent(request, cache, str(principal.id), 201, run)


@router.post("/{run_id}/pause", status_code=status.HTTP_202_ACCEPTED)
async def pause(run_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep, request: Request) -> dict:
    await _own_run(db, principal.id, run_id)
    await _manager(request).pause(run_id)
    return {"status": "paused"}


@router.post("/{run_id}/resume", status_code=status.HTTP_202_ACCEPTED)
async def resume(run_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep, request: Request) -> dict:
    await _own_run(db, principal.id, run_id)
    await _manager(request).resume(run_id)
    return {"status": "running"}


@router.post("/{run_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
async def cancel(run_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep, request: Request) -> dict:
    await _own_run(db, principal.id, run_id)
    await _manager(request).cancel(run_id)
    return {"status": "cancelling"}


@router.post("/{run_id}/interventions", status_code=status.HTTP_202_ACCEPTED)
async def intervene(
    run_id: uuid.UUID, data: InterventionIn, principal: CurrentPrincipal, db: DbDep, request: Request
) -> dict:
    await _own_run(db, principal.id, run_id)
    name = principal.user.display_name or "You"
    return await _manager(request).intervene(run_id, data.model_dump(), user_name=name)


@router.post("/{run_id}/a2a", status_code=status.HTTP_202_ACCEPTED)
async def a2a_message(
    run_id: uuid.UUID, data: A2ASendIn, principal: CurrentPrincipal, db: DbDep, request: Request
) -> dict:
    """Talk to a live council in A2A form (the params of ``message/send``). The message reaches the
    addressed members at their next turn and stays in their instructions for the rest of the run."""
    principal.require_scope("runs:write")
    await _own_run(db, principal.id, run_id)
    name = principal.user.display_name or "You"
    return await _manager(request).a2a_user_message(run_id, data.message.model_dump(), user_name=name)


@router.post("/{run_id}/approvals/{approval_id}", status_code=status.HTTP_202_ACCEPTED)
async def decide(
    run_id: uuid.UUID,
    approval_id: str,
    data: ApprovalDecisionIn,
    principal: CurrentPrincipal,
    db: DbDep,
    request: Request,
) -> dict:
    await _own_run(db, principal.id, run_id)
    decision = {
        "decision": "approved" if data.decision == "approve" else "rejected",
        "by_user_id": str(principal.id),
        **({"edited_args": data.edited_args} if data.edited_args else {}),
        **({"reason": data.reason} if data.reason else {}),
    }
    await _manager(request).resolve_approval(run_id, approval_id, decision)
    return {"decision": decision["decision"]}


@router.post("/{run_id}/auto-mode", status_code=status.HTTP_202_ACCEPTED)
async def auto_mode(
    run_id: uuid.UUID, data: AutoModeIn, principal: CurrentPrincipal, db: DbDep, request: Request
) -> dict:
    await _own_run(db, principal.id, run_id)
    return await _manager(request).set_auto_mode(run_id, tools=data.tools, extensions=data.extensions)


@router.post("/{run_id}/budget", status_code=status.HTTP_202_ACCEPTED)
async def adjust_budget(
    run_id: uuid.UUID, data: BudgetIn, principal: CurrentPrincipal, db: DbDep, request: Request
) -> dict:
    """Raise a live run's budget now and/or set the reserve it draws on instead of halting."""
    principal.require_scope("runs:write")
    await _own_run(db, principal.id, run_id)
    return await _manager(request).adjust_budget(run_id, **data.model_dump(exclude_none=True))


@router.get("/{run_id}/events")
async def events(
    run_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbDep,
    request: Request,
    after_seq: int = Query(default=0, ge=0),
    before_seq: int | None = Query(default=None, ge=1),
    limit: int = Query(default=500, ge=1, le=2000),
) -> dict:
    await _own_run(db, principal.id, run_id)
    evs = await load_events(request.app.state.db.sessionmaker, run_id, after_seq, before_seq, limit)
    return {"events": evs, "has_more": len(evs) == limit}


@router.get("/{run_id}/snapshot")
async def snapshot(
    run_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbDep,
    request: Request,
    at_seq: int | None = Query(default=None, ge=0),
) -> dict:
    await _own_run(db, principal.id, run_id)
    # Reduce page by page: memory stays at one page however long the event log is.
    reducer = SnapshotReducer(at_seq)
    before = at_seq + 1 if at_seq is not None else None
    after = 0
    while True:
        page = await load_events(request.app.state.db.sessionmaker, run_id, after, before, SNAPSHOT_PAGE)
        reducer.feed(page)
        if len(page) < SNAPSHOT_PAGE or reducer.done:
            return reducer.result()
        after = page[-1]["seq"]


@router.post("/{run_id}/stream-ticket")
async def stream_ticket(run_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep, cache: CacheDep) -> dict:
    await _own_run(db, principal.id, run_id)
    ticket = secrets.token_urlsafe(32)
    await cache.set(
        cache.key("ticket", ticket), {"user": str(principal.id), "run": str(run_id)}, ttl=TICKET_TTL_S
    )
    return {"ticket": ticket, "expires_at": (datetime.now(UTC) + timedelta(seconds=TICKET_TTL_S)).isoformat()}


def _is_terminal(ev: dict) -> bool:
    return ev["type"] == "run.status" and ev["data"].get("status") in TERMINAL_STATUSES


async def _run_finished(sessionmaker, run_id: uuid.UUID) -> bool:
    async with sessionmaker() as s:
        status = (await s.execute(select(Run.status).where(Run.id == run_id))).scalar_one_or_none()
    return status is None or status in TERMINAL_STATUSES


async def _sse(request: Request, run_id: uuid.UUID, after_seq: int) -> AsyncIterator[bytes]:
    """Replay durable history after ``after_seq``, then follow the live feed.

    Live durable events are delivered in ``seq`` order without gaps: anything the live feed
    skipped is backfilled from the database. The stream ends on the run's terminal event, when
    the run's row is already terminal (checked on every heartbeat), on server shutdown, or when
    the client stalls so long that a durable event could not be buffered; in the last two cases
    the client reconnects with ``Last-Event-ID``.
    """
    broker = request.app.state.broker
    sessionmaker = request.app.state.db.sessionmaker
    hub: SseHub = request.app.state.sse
    buf = hub.open()
    ready = asyncio.Event()

    async def pump() -> None:
        try:
            async for payload in broker.subscribe(str(run_id), ready):
                ev = orjson.loads(payload)
                if not buf.offer((payload, ev), ephemeral=bool(ev.get("ephemeral"))):
                    return
        finally:
            buf.close()  # a dead live feed ends the stream; the client resumes from its last id

    pump_task = asyncio.create_task(pump())
    last = after_seq

    async def history(before_seq: int | None = None) -> AsyncIterator[dict]:
        nonlocal last
        while True:
            batch = await load_events(sessionmaker, run_id, last, before_seq, 1000)
            for ev in batch:
                last = ev["seq"]
                yield ev
            if len(batch) < 1000:
                return

    try:
        await asyncio.wait_for(ready.wait(), 10)
        # Replay durable history first, then switch to live.
        async for ev in history():
            yield _frame(ev["seq"], ev["type"], orjson.dumps(ev))
            if _is_terminal(ev):
                return
        while not await request.is_disconnected():
            item = await buf.get(HEARTBEAT_S)
            if item is END:
                return
            if item is HEARTBEAT:
                if await _run_finished(sessionmaker, run_id):
                    async for ev in history():
                        yield _frame(ev["seq"], ev["type"], orjson.dumps(ev))
                    return
                yield b": keep-alive\n\n"
                continue
            payload, ev = item
            if not ev.get("ephemeral"):
                if ev["seq"] <= last:
                    continue
                if ev["seq"] > last + 1:
                    async for missed in history(before_seq=ev["seq"]):
                        yield _frame(missed["seq"], missed["type"], orjson.dumps(missed))
                        if _is_terminal(missed):
                            return
                last = ev["seq"]
            yield _frame(ev["seq"], ev["type"], payload)
            if _is_terminal(ev):
                return
    finally:
        hub.release(buf)
        pump_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await pump_task


def _frame(seq: int, type_: str, data: bytes) -> bytes:
    return b"id: %d\nevent: %s\ndata: %s\n\n" % (seq, type_.encode(), data)


@router.get("/{run_id}/events/stream")
async def stream(
    run_id: uuid.UUID,
    request: Request,
    db: DbDep,
    cache: CacheDep,
    settings: SettingsDep,
    after_seq: int = Query(default=0, ge=0),
    ticket: str | None = None,
):
    if ticket:
        key = cache.key("ticket", ticket)
        claim = await cache.take(key)  # single use, atomically
        if not claim or claim.get("run") != str(run_id):
            raise Unauthorized("Invalid or expired stream ticket")
        owner = uuid.UUID(claim["user"])
    else:
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            raise Unauthorized("Authentication required")
        owner = (await resolve_principal(db, settings, auth[7:].strip(), cache)).id
    await _own_run(db, owner, run_id)
    last_event_id = request.headers.get("last-event-id")
    if last_event_id and last_event_id.isdigit():
        after_seq = max(after_seq, int(last_event_id))
    await db.close()  # don't hold a pooled connection for the life of the stream
    return StreamingResponse(
        _sse(request, run_id, after_seq),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _browser_frames(request: Request, relay, live, member_id: str, session_id: str):
    hub: SseHub = request.app.state.sse
    gate = hub.open()  # lets server shutdown end this stream even while frames are flowing
    try:
        async with relay.watch(session_id) as viewer:
            while not gate.ended:
                frame = await viewer.get(wait_s=1.0)
                if frame is not None:
                    yield b"event: frame\ndata: %s\n\n" % base64.b64encode(frame)
                    continue
                if viewer.ended or await request.is_disconnected():
                    break
                # Quiet second: stop if the run ended or the member's session was replaced.
                if live.ctx.run_id not in _manager(request).live:
                    break
                if live.ctx.extra.get("browser_sessions", {}).get(member_id) != session_id:
                    break
    finally:
        hub.release(gate)
    yield b"event: end\ndata: {}\n\n"


@router.get("/{run_id}/browser/{member_id}/frames")
async def browser_frames(
    run_id: uuid.UUID,
    member_id: str,
    request: Request,
    db: DbDep,
    cache: CacheDep,
    settings: SettingsDep,
    ticket: str | None = None,
):
    if ticket:
        key = cache.key("ticket", ticket)
        claim = await cache.take(key)  # single use, atomically
        if not claim or claim.get("run") != str(run_id):
            raise Unauthorized("Invalid or expired stream ticket")
        owner = uuid.UUID(claim["user"])
    else:
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            raise Unauthorized("Authentication required")
        owner = (await resolve_principal(db, settings, auth[7:].strip(), cache)).id
    await _own_run(db, owner, run_id)
    await db.close()  # don't hold a pooled connection for the life of the stream
    live = _manager(request).live.get(run_id)
    session_id = live.ctx.extra.get("browser_sessions", {}).get(member_id) if live else None
    relay = getattr(request.app.state, "frame_relay", None) if session_id else None
    if not session_id or relay is None:
        raise NotFound("No live browser for this member")
    return StreamingResponse(
        _browser_frames(request, relay, live, member_id, session_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/{run_id}/artifacts")
async def artifacts(run_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> dict:
    await _own_run(db, principal.id, run_id)
    rows = await db.execute(
        select(
            Artifact.path,
            Artifact.version,
            Artifact.size,
            Artifact.kind,
            Artifact.mime,
            Artifact.created_by,
            Artifact.created_at,
        )
        .where(Artifact.run_id == run_id, Artifact.deleted.is_(False))
        .order_by(Artifact.path, Artifact.version)
    )
    latest: dict[str, dict] = {}
    for r in rows:
        latest[r.path] = {
            "path": r.path,
            "version": r.version,
            "size": r.size,
            "kind": r.kind,
            "mime": r.mime,
            "created_by": r.created_by,
            "updated_at": r.created_at.isoformat(),
        }
    return {"artifacts": list(latest.values())}


@router.get("/{run_id}/artifacts/content", response_class=PlainTextResponse)
async def artifact_content(
    run_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbDep,
    path: str = Query(max_length=500),
    version: int | None = Query(default=None, ge=1),
):
    await _own_run(db, principal.id, run_id)
    q = select(Artifact).where(Artifact.run_id == run_id, Artifact.path == path, Artifact.deleted.is_(False))
    q = q.where(Artifact.version == version) if version else q.order_by(Artifact.version.desc()).limit(1)
    art = (await db.execute(q)).scalar_one_or_none()
    if art is None:
        raise NotFound("Artifact not found")
    if art.content is None:
        raise ArgusError("Binary artifact: use /artifacts/download")
    # Served as plain text with nosniff so browsers never render model-produced HTML/JS inline.
    return PlainTextResponse(
        art.content or "", headers={"Content-Disposition": "inline", "X-Artifact-Version": str(art.version)}
    )


@router.post("/{run_id}/exports", status_code=status.HTTP_201_CREATED)
async def create_export(
    run_id: uuid.UUID, data: ExportIn, principal: CurrentPrincipal, db: DbDep, request: Request
) -> dict:
    await _own_run(db, principal.id, run_id)
    return await _manager(request).export(run_id, data.format)


@router.get("/{run_id}/artifacts/download")
async def download_artifact(
    run_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbDep,
    request: Request,
    path: str = Query(max_length=500),
    version: int | None = Query(default=None, ge=1),
):
    await _own_run(db, principal.id, run_id)
    q = select(Artifact).where(Artifact.run_id == run_id, Artifact.path == path, Artifact.deleted.is_(False))
    q = q.where(Artifact.version == version) if version else q.order_by(Artifact.version.desc()).limit(1)
    art = (await db.execute(q)).scalar_one_or_none()
    if art is None:
        raise NotFound("Artifact not found")
    if art.content is not None:
        data = art.content.encode()
    else:
        root = _manager(request).blob_root.resolve()
        blob = (root / (art.blob_path or "")).resolve()
        if root not in blob.parents or not blob.is_file():
            raise NotFound("Artifact content missing")
        data = blob.read_bytes()
    filename = art.path.rsplit("/", 1)[-1].replace('"', "")
    return Response(
        data,
        media_type=art.mime,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Artifact-Version": str(art.version),
            "X-Content-SHA256": art.sha256,
        },
    )
