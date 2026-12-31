"""The Argus Lab: registered experiments and their record.

Every route answers 404 while the feature is not installed or switched off, so a server without the
Lab looks as if it had never heard of it. No route takes a result, a score or a data class, and what a
blinded stage may not show is left out where the answers are made (argus.research.views).
"""

from __future__ import annotations

import asyncio
import secrets
import shutil
import tempfile
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from argus.api.deps import CacheDep, CurrentPrincipal, DbDep, SettingsDep, resolve_principal, write_scope
from argus.api.idempotency import idempotent
from argus.api.sse import END, SseHub
from argus.core.errors import ArgusError, Conflict, NotFound, Unauthorized
from argus.db.session import Database
from argus.research import manifest as manifests
from argus.research import notify, seams, stages, views
from argus.research.api_models import (
    MAX_REPEAT,
    MAX_UNITS,
    AnchorIn,
    ChecksOut,
    ChecksRunIn,
    ComputeIn,
    DatasetsOut,
    DeviationIn,
    DeviationOut,
    FreezeIn,
    GateOut,
    LabStatusOut,
    MatrixOut,
    PacksOut,
    ProtocolIn,
    ProtocolOut,
    ResultsOut,
    SimulationOut,
    StageInfo,
    StartIn,
    StudiesOut,
    StudyIn,
    StudyOut,
    StudyPatch,
    StudySummary,
    TicketOut,
    TrialOut,
    TrialsOut,
    TrialState,
    UnblindIn,
)
from argus.research.offload import Offload
from argus.research.packs import base
from argus.research.packs.base import Stage
from argus.research.simulation_request import SimulationRequest
from argus.research.tables import LabStage, LabStudy
from argus.services.features import FeatureSwitches

TICKET_TTL_S = 300
POLL_S = 2.0  # the worker is another process: its progress is read from the database
HEARTBEAT_S = 15.0
SIMULATIONS = 2  # one account's, at once
MIME_ZIP = "application/zip"


def require_lab(request: Request) -> None:
    features: FeatureSwitches = request.app.state.features
    if not features.is_on("lab"):
        raise NotFound("Not found")


class LabRoute(APIRoute):
    """Answers in plain words when the Lab's dependency group (numpy and friends) is not installed."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def guarded(request: Request) -> Response:
            with views.lab_group():
                return await handler(request)

        return guarded


# The two exempt POSTs change nothing: one opens the caller's own stream, the other is arithmetic.
router = APIRouter(
    prefix="/research",
    tags=["research"],
    route_class=LabRoute,
    dependencies=[
        Depends(require_lab),
        write_scope("lab:write", exempt=("/stream-ticket", "/simulate")),
    ],
)

RepeatQuery = Annotated[int, Query(ge=0, le=MAX_REPEAT)]
StageQuery = Annotated[Stage | None, Query(description="Default: the running stage, else the latest one")]


def _offload(request: Request) -> Offload:
    state = request.app.state
    if not hasattr(state, "lab_offload"):
        state.lab_offload = Offload()
    return state.lab_offload


# ------------------------------------------------------------------ the Lab
@router.get("/status", response_model=LabStatusOut)
async def lab_status(principal: CurrentPrincipal, db: DbDep, request: Request) -> LabStatusOut:
    return await views.status_view(db, request.app.state.db.sessionmaker, principal.id)


@router.get("/packs", response_model=PacksOut)
async def list_packs(_: CurrentPrincipal) -> PacksOut:
    return PacksOut(packs=views.packs())


@router.get("/datasets", response_model=DatasetsOut)
async def list_datasets(_: CurrentPrincipal, db: DbDep) -> DatasetsOut:
    from argus.research.datasets.registry import dataset_infos

    return DatasetsOut(datasets=await dataset_infos(db))


@router.post("/simulate", response_model=SimulationOut, response_model_exclude_unset=True)
async def simulate(data: SimulationRequest, principal: CurrentPrincipal, request: Request) -> Any:
    """Scripted teams on generated p values. No model is called and nothing is stored: the same request
    gives the same counts."""
    mod = views.part("simulate", "run a simulation")
    message = "Your last simulations are still running. Wait for one to finish"
    return await _offload(request).run(
        ("simulate", principal.id), SIMULATIONS, message, lambda: mod.simulate(data)
    )


# ------------------------------------------------------------------ studies
@router.get("/studies", response_model=StudiesOut)
async def list_studies(principal: CurrentPrincipal, db: DbDep) -> StudiesOut:
    return StudiesOut(studies=await views.summaries(db, principal.id))


@router.post("/studies", response_model=StudySummary, status_code=status.HTTP_201_CREATED)
async def create_study(data: StudyIn, principal: CurrentPrincipal, db: DbDep) -> StudySummary:
    """A study from a pack, with the pack's draft protocol. An account has each study once."""
    key = next((k for k, name in base.STUDIES.items() if name == data.pack), None)
    if key is None or data.pack not in {p.name for p in views.packs()}:
        raise NotFound(f"No study pack is called {data.pack!r}")
    if (known := await stages.find_study(db, key, principal.id)) is not None:
        raise Conflict("You already have this study", details={"study_id": str(known.id)})
    study = await stages.create_study(db, principal.id, key, name=data.name)
    return views.summary(await views.study_view(db, study))


@router.get("/studies/{study_id}", response_model=StudyOut)
async def get_study(study_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> StudyOut:
    return await views.study_view(db, await views.own_study(db, principal.id, study_id))


@router.patch("/studies/{study_id}", response_model=StudyOut)
async def update_study(
    study_id: uuid.UUID, data: StudyPatch, principal: CurrentPrincipal, db: DbDep
) -> StudyOut:
    study = await views.own_study(db, principal.id, study_id)
    if data.name is not None:
        study.name = data.name
    if data.description is not None:
        study.description = data.description
    if "cap_usd" in data.model_fields_set:
        study.cap_usd = data.cap_usd
    await db.flush()
    await db.refresh(study)
    return await views.study_view(db, study)


# ------------------------------------------------------------------ the protocol
@router.get("/studies/{study_id}/protocol", response_model=ProtocolOut)
async def get_protocol(study_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> ProtocolOut:
    return await views.protocol_view(db, await views.own_study(db, principal.id, study_id))


@router.put("/studies/{study_id}/protocol", response_model=ProtocolOut)
async def save_protocol(
    study_id: uuid.UUID, data: ProtocolIn, principal: CurrentPrincipal, db: DbDep
) -> ProtocolOut:
    """Replace the draft. A draft that a stage already ran under is kept, and the new one is the next
    version."""
    study = await views.own_study(db, principal.id, study_id)
    protocol = await views.the_protocol(db, study)
    if protocol.frozen_at is not None:
        raise Conflict("The protocol is frozen and cannot be edited. Record a deviation instead")
    views.check_manifest(study, data.manifest)
    await manifests.save_draft(db, study.id, data.manifest)
    return await views.protocol_view(db, study)


@router.post("/studies/{study_id}/freeze", response_model=ProtocolOut)
async def freeze(study_id: uuid.UUID, data: FreezeIn, principal: CurrentPrincipal, db: DbDep) -> ProtocolOut:
    """Fix the protocol for good. A refusal lists everything that is in the way, in
    ``details.reasons``."""
    study = await views.own_study(db, principal.id, study_id)
    if data.confirm_key.strip() != study.key:
        raise ArgusError(f"Type the study's key, {study.key}, to freeze its protocol")
    if seams.module("checks") is None:
        await _refuse_without_checks(db, study)
    await manifests.freeze(db, study.id, data.anchor)
    return await views.protocol_view(db, study)


async def _refuse_without_checks(db: AsyncSession, study: LabStudy) -> None:
    protocol = await views.the_protocol(db, study)
    if protocol.frozen_at is not None:
        return  # ``freeze`` says so
    m = manifests.stored_manifest(protocol)
    reasons = await manifests.freeze_reasons(db, m, required=lambda pack, stage: [])
    text = "The instrument checks are not installed."
    raise manifests.FreezeRefused([*reasons, manifests.Reason(code="checks_unavailable", text=text)])


@router.post(
    "/studies/{study_id}/deviations", response_model=DeviationOut, status_code=status.HTTP_201_CREATED
)
async def add_deviation(
    study_id: uuid.UUID, data: DeviationIn, principal: CurrentPrincipal, db: DbDep
) -> DeviationOut:
    study = await views.own_study(db, principal.id, study_id)
    protocol = await views.the_protocol(db, study)
    return views.deviation_view(await manifests.deviate(db, protocol.id, data.reason, data.change))


@router.post("/studies/{study_id}/anchors", response_model=ProtocolOut, status_code=status.HTTP_201_CREATED)
async def add_anchor(
    study_id: uuid.UUID, data: AnchorIn, principal: CurrentPrincipal, db: DbDep
) -> ProtocolOut:
    """Say where the hash of the freeze or of a finished stage was posted."""
    study = await views.own_study(db, principal.id, study_id)
    await views.add_anchor(db, study, data.stage, data.location, data.head_hash)
    return await views.protocol_view(db, study)


# ------------------------------------------------------------------ stages
@router.get("/studies/{study_id}/stages/{stage}/gate", response_model=GateOut)
async def stage_gate(
    study_id: uuid.UUID,
    stage: Stage,
    principal: CurrentPrincipal,
    db: DbDep,
    units: Annotated[int | None, Query(ge=1, le=MAX_UNITS)] = None,
    repeat: RepeatQuery = 0,
    max_usd: Annotated[float | None, Query(gt=0, le=1_000_000)] = None,
) -> GateOut:
    """Whether the stage can start, every reason why not, and what it is likely to cost."""
    study = await views.own_study(db, principal.id, study_id)
    return await views.gate_view(db, study, stage, units, repeat, max_usd)


@router.post(
    "/studies/{study_id}/stages/{stage}/start",
    response_model=StageInfo,
    status_code=status.HTTP_201_CREATED,
)
async def start_stage(
    study_id: uuid.UUID,
    stage: Stage,
    data: StartIn,
    principal: CurrentPrincipal,
    db: DbDep,
    request: Request,
    cache: CacheDep,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=100)],
) -> Any:
    """Start a stage or go on with a stopped one. The worker takes its trials from here. Repeating the
    call with the same Idempotency-Key starts nothing twice."""
    study = await views.own_study(db, principal.id, study_id)

    async def run() -> StageInfo:
        row = await stages.start_stage(
            db,
            study,
            stage,
            units=data.units,
            repeat=data.repeat,
            max_usd=data.max_usd,
            idempotency_key=idempotency_key,
        )
        return await views.stage_info(db, row)

    return await idempotent(request, cache, str(principal.id), 201, run)


@router.post("/studies/{study_id}/stop", response_model=StageInfo)
async def stop_stage(study_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> StageInfo:
    """Start no more trials. The ones under way finish, and the stage can go on later."""
    study = await views.own_study(db, principal.id, study_id)
    row = await stages.stop_stage(db, study)
    if row is None:
        raise Conflict("No stage of this study is running")
    return await views.stage_info(db, row)


# ------------------------------------------------------------------ trials
@router.get("/studies/{study_id}/trials", response_model=TrialsOut)
async def list_trials(
    study_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbDep,
    stage: StageQuery = None,
    repeat: RepeatQuery = 0,
    arm: Annotated[list[str] | None, Query(max_length=100)] = None,
    model: Annotated[str | None, Query(max_length=270)] = None,
    world: Annotated[str | None, Query(max_length=80)] = None,
    state: TrialState | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[
        str | None, Query(pattern=r"^\d{0,9}$", description="``next_cursor`` of the page before")
    ] = None,
) -> TrialsOut:
    """The trials of one stage in the order they run. ``arm`` may be given several times."""
    study = await views.own_study(db, principal.id, study_id)
    row = await views.find_stage(db, study, stage, repeat)
    after = int(cursor) if cursor else -1
    arms = [a for a in arm or () if a]
    return await views.trials_view(
        db, row, arms=arms, model=model, world=world, state=state, limit=limit, after=after
    )


@router.get("/studies/{study_id}/matrix", response_model=MatrixOut)
async def trial_matrix(
    study_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbDep,
    stage: StageQuery = None,
    repeat: RepeatQuery = 0,
    world: Annotated[str | None, Query(max_length=80)] = None,
    model: Annotated[str | None, Query(max_length=270)] = None,
) -> MatrixOut:
    """Which trials of one world and model exist, run and are finished (default: the first of each)."""
    study = await views.own_study(db, principal.id, study_id)
    return await views.matrix_view(
        db, study, await views.find_stage(db, study, stage, repeat), world or None, model or None
    )


@router.get("/trials/{trial_id}", response_model=TrialOut)
async def get_trial(trial_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> TrialOut:
    return await views.trial_view(db, await views.own_trial(db, principal.id, trial_id))


# ------------------------------------------------------------------ results
@router.get("/studies/{study_id}/results", response_model=ResultsOut)
async def get_results(
    study_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbDep,
    stage: StageQuery = None,
    repeat: RepeatQuery = 0,
) -> ResultsOut:
    """The results computed last, and why they may be trusted. While a confirmatory stage has trials to
    run they are closed (``blinded``)."""
    study = await views.own_study(db, principal.id, study_id)
    return await views.results_view(db, study, await views.need_stage(db, study, stage, repeat))


async def _closed(db: AsyncSession, row: LabStage) -> None:
    if (await views.stage_info(db, row)).blinded:
        raise Conflict(
            "The results of this confirmatory stage are closed until every trial has ended. "
            "Opening them sooner needs a reason and is recorded as a deviation"
        )


@router.post("/studies/{study_id}/results/compute", response_model=ResultsOut)
async def compute_results(
    study_id: uuid.UUID, data: ComputeIn, principal: CurrentPrincipal, db: DbDep, request: Request
) -> ResultsOut:
    """Compute everything the protocol registers from the stored trials. Earlier rows are kept."""
    study = await views.own_study(db, principal.id, study_id)
    row = await views.need_stage(db, study, data.stage, data.repeat)
    results = views.part("results", "compute results")
    with _offload(request).turn(("compute", principal.id), 1, "Results are being computed already"):
        await _closed(db, row)
        try:
            await results.compute(db, study, data.stage, data.repeat)
        except results.StageBlinded as exc:
            raise Conflict(str(exc)) from exc
    return await views.results_view(db, study, row)


@router.post("/studies/{study_id}/unblind", response_model=ResultsOut)
async def unblind(study_id: uuid.UUID, data: UnblindIn, principal: CurrentPrincipal, db: DbDep) -> ResultsOut:
    """Open a confirmatory stage before it is complete. The reason is recorded as a deviation."""
    study = await views.own_study(db, principal.id, study_id)
    row = await views.need_stage(db, study, data.stage, data.repeat)
    if not (await views.stage_info(db, row)).blinded:
        raise Conflict("The results of this stage are not closed")
    results = views.part("results", "open results")
    await results.unblind(db, study, data.stage, data.reason, data.repeat)
    return await views.results_view(db, study, row)


@router.get(
    "/studies/{study_id}/export",
    response_class=Response,
    responses={200: {"content": {MIME_ZIP: {}}, "description": "The evidence bundle of one stage"}},
)
async def export_bundle(
    study_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbDep,
    request: Request,
    stage: StageQuery = None,
    repeat: RepeatQuery = 0,
) -> Response:
    study = await views.own_study(db, principal.id, study_id)
    row = await views.need_stage(db, study, stage, repeat)
    await _closed(db, row)  # the bundle holds every score
    bundle = views.part("bundle", "export a bundle")
    name = f"{study.key}-{row.stage}-r{row.repeat}-{row.data_class}.zip"
    folder = Path(await asyncio.to_thread(tempfile.mkdtemp, prefix="argus-lab-"))
    try:
        with _offload(request).turn(("export", principal.id), 1, "A bundle is being made already"):
            made = await bundle.build(
                db,
                study,
                row.stage,
                out=folder / name,
                repeat=row.repeat,
                settings=request.app.state.settings,
            )
    except BaseException:
        await asyncio.to_thread(shutil.rmtree, folder, ignore_errors=True)
        raise
    sent = BackgroundTask(shutil.rmtree, folder, ignore_errors=True)
    return FileResponse(made, media_type=MIME_ZIP, filename=name, background=sent)


# ------------------------------------------------------------------ live progress
@router.post("/studies/{study_id}/stream-ticket", response_model=TicketOut)
async def stream_ticket(
    study_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep, cache: CacheDep
) -> TicketOut:
    """A single-use ticket for ``/stream``, for clients that cannot send a header."""
    await views.own_study(db, principal.id, study_id)
    ticket = secrets.token_urlsafe(32)
    claim = {"user": str(principal.id), "study": str(study_id)}
    await cache.set(cache.key("ticket", ticket), claim, ttl=TICKET_TTL_S)
    return TicketOut(ticket=ticket, expires_at=datetime.now(UTC) + timedelta(seconds=TICKET_TTL_S))


@router.get(
    "/studies/{study_id}/stream",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}, "description": "``progress`` events"}},
)
async def stream(
    study_id: uuid.UUID,
    request: Request,
    db: DbDep,
    cache: CacheDep,
    settings: SettingsDep,
    ticket: str | None = None,
) -> StreamingResponse:
    """Server-sent ``progress`` events, each a stage's current state, until no stage is running."""
    if ticket:
        claim = await cache.take(cache.key("ticket", ticket))  # single use, atomically
        if not claim or claim.get("study") != str(study_id):
            raise Unauthorized("Invalid or expired stream ticket")
        owner = uuid.UUID(claim["user"])
    else:
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            raise Unauthorized("Authentication required")
        owner = (await resolve_principal(db, settings, auth[7:].strip(), cache)).id
    await views.own_study(db, owner, study_id)
    await db.close()  # don't hold a pooled connection for the life of the stream
    return StreamingResponse(
        _progress(request, study_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _progress(request: Request, study_id: uuid.UUID) -> AsyncIterator[bytes]:
    """A stage's state whenever it changed. A client that reconnects gets the state as it is then, so
    there is nothing to resume from."""
    state = request.app.state
    hub: SseHub = state.sse
    buf = hub.open()  # nothing is put into it: it wakes this loop when the server shuts down
    sent: dict[tuple[str, int], StageInfo] = {}
    quiet = 0.0
    try:
        while not await request.is_disconnected() and state.features.is_on("lab"):
            async with state.db.sessionmaker() as s:
                infos = await views.progress(s, study_id)
                # One that ended since the last look is no longer among those to follow.
                gone = {k for k, i in sent.items() if i.state == "running"}
                gone -= {(i.stage, i.repeat) for i in infos}
                infos += await views.named_stages(s, study_id, gone) if gone else []
            for info in infos:
                if sent.get((info.stage, info.repeat)) != info:
                    sent[info.stage, info.repeat], quiet = info, 0.0
                    yield b"event: progress\ndata: %s\n\n" % info.model_dump_json().encode()
            if not any(i.state == "running" for i in infos):
                return
            if await buf.get(POLL_S) is END:
                return
            quiet += POLL_S
            if quiet >= HEARTBEAT_S:
                quiet = 0.0
                yield b": keep-alive\n\n"
    finally:
        hub.release(buf)


# ------------------------------------------------------------------ instrument checks
@router.get("/checks", response_model=ChecksOut)
async def get_checks(
    principal: CurrentPrincipal, db: DbDep, request: Request, study_id: uuid.UUID | None = None
) -> ChecksOut:
    """Checks C1 to C13 on the running code, with a study's settings or, without one, the Lab's own."""
    study = await views.own_study(db, principal.id, study_id) if study_id else None
    return await views.checks_view(request.app.state.db.sessionmaker, study)


@router.post("/checks/run", response_model=ChecksOut, status_code=status.HTTP_202_ACCEPTED)
async def run_checks(
    data: ChecksRunIn, principal: CurrentPrincipal, db: DbDep, request: Request
) -> ChecksOut:
    """Run checks in the background and answer at once with where they stand. ``ran_at`` moves as each
    one ends."""
    state = request.app.state
    study = await views.own_study(db, principal.id, data.study_id) if data.study_id else None
    checks = views.part("checks", "run the instrument checks")
    if unknown := [i for i in data.ids or () if i not in checks.CHECKS]:
        raise NotFound(f"No check is called {', '.join(unknown)}")
    settings = state.settings

    async def job() -> Any:
        own = Database(settings)  # a connection belongs to the loop that opened it
        try:
            return await checks.run_checks(data.ids, study, sessionmaker=own.sessionmaker, settings=settings)
        finally:
            await own.dispose()

    async def tell(found: Any) -> None:
        send = notify.sender(settings, state.db.sessionmaker)
        await notify.report_failed_checks(send, principal.id, study, found)

    message = "Checks are running already. Wait until they are done"
    before = await views.checks_view(state.db.sessionmaker, study)
    # On a thread with a loop of its own: a check runs thousands of scripted trials.
    _offload(request).start(("checks", principal.id), 1, message, lambda: asyncio.run(job()), then=tell)
    return before
