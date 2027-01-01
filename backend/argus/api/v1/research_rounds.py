"""Several rounds of a study with one start. Part of ``/api/v1/research``; its switch and scopes hold here.

A caller finds only series of their own studies. The worker goes on from one round to the next; nothing
here waits for it. What a closed confirmatory round may not show is left out where the summary is made
(argus.research.round_summary).
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Header, Request, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from argus.api.deps import CacheDep, CurrentPrincipal, DbDep
from argus.api.idempotency import idempotent
from argus.api.v1.research_common import MIME_ZIP, LabRoute, closed, offload
from argus.core.errors import Conflict, NotFound
from argus.research import rounds, views
from argus.research.api_models import MAX_UNITS, EstimateOut, ReasonOut, StageInfo, _In
from argus.research.packs.base import DataClass, Stage
from argus.research.record import utc
from argus.research.tables import LabSeries, LabStudy

router = APIRouter(route_class=LabRoute)

Usd = Annotated[float | None, Field(default=None, gt=0, le=1_000_000)]
Count = Annotated[int, Field(ge=1, le=rounds.MAX_ROUNDS)]
Reason = Annotated[str, Field(default="", max_length=5000)]


# ------------------------------------------------------------------ requests
class RoundsIn(_In):
    """``max_usd`` caps all rounds together, ``round_usd`` each of them. Left out, the protocol's hold."""

    stage: Stage = Field(description="Of the first round. After a confirmatory one the others replicate it")
    rounds: Count
    units: int | None = Field(default=None, ge=1, le=MAX_UNITS, description="Units per world")
    max_usd: Usd
    round_usd: Usd
    reason: Reason = Field(description="Needed when a frozen protocol plans fewer rounds")


class RoundsStopIn(_In):
    after_round: bool = Field(default=True, description="False: stop the current round too")


class RoundsResumeIn(_In):
    max_usd: Usd
    round_usd: Usd


class RoundsAddIn(_In):
    rounds: Count
    max_usd: Usd
    reason: Reason = Field(description="Needed when a frozen protocol plans fewer rounds")


# ------------------------------------------------------------------ answers
class PlannedRoundOut(BaseModel):
    number: int
    stage: Stage
    repeat: int
    data_class: DataClass
    trials: int


class RoundsPreviewOut(BaseModel):
    can_start: bool
    reasons: list[ReasonOut]
    rounds: list[PlannedRoundOut]
    trials_total: int
    estimate: EstimateOut
    cap_usd: float | None  # of all rounds together


class SeriesOut(BaseModel):
    id: uuid.UUID
    stage: Stage
    rounds: int
    added_rounds: int
    state: Literal["running", "stopping", "stopped", "complete"]
    note: str | None
    units: int
    cap_usd: float | None
    spent_usd: float
    started_at: datetime
    finished_at: datetime | None
    same_items: bool
    members: list[StageInfo]


class SeriesListOut(BaseModel):
    series: list[SeriesOut]


class RoundValue(BaseModel):
    round: int
    stage: Stage
    repeat: int
    data_class: DataClass
    estimate: float | None
    ci_low: float | None
    ci_high: float | None
    n: int


class SpreadOut(BaseModel):
    """One number in every round. The rounds are never added up, so there is no interval of the mean."""

    contrast: str
    label: str
    kind: Literal["primary", "secondary", "descriptive"]
    outcome: str
    model_key: str
    measure: Literal["difference", "rate", "share"]
    rounds: list[RoundValue]
    mean: float | None
    low: float | None
    high: float | None
    sd: float | None


class AgreementOut(BaseModel):
    outcome: str
    condition: str
    model_key: str
    icc: float | None
    ci_low: float | None
    ci_high: float | None
    units: int
    rounds: int
    note: str | None  # why there is no correlation


class SeriesResultsOut(BaseModel):
    series_id: uuid.UUID
    computed_at: datetime | None
    stale: bool
    blinded: bool
    same_items: bool
    contrasts: list[SpreadOut]
    agreement: list[AgreementOut]


# ------------------------------------------------------------------ finding and showing
async def _own(db: AsyncSession, owner_id: uuid.UUID, series_id: uuid.UUID) -> tuple[LabStudy, LabSeries]:
    series = await db.get(LabSeries, series_id)
    study = await db.get(LabStudy, series.study_id) if series is not None else None
    if series is None or study is None or study.owner_id != owner_id:
        raise NotFound("Rounds not found")
    return study, series


async def _view(db: AsyncSession, series: LabSeries) -> SeriesOut:
    members = await views.stage_infos(db, await rounds.members(db, series))
    return SeriesOut(
        id=series.id,
        stage=series.stage,  # type: ignore[arg-type]
        rounds=series.rounds,
        added_rounds=series.added_rounds,
        state=series.state,  # type: ignore[arg-type]
        note=series.note or None,
        units=series.units,
        cap_usd=series.cap_usd,
        spent_usd=sum(m.cost_usd for m in members),
        started_at=views._utc(series.created_at),
        finished_at=utc(series.finished_at),
        same_items=await rounds.items_shared(db, series),
        members=members,
    )


# ------------------------------------------------------------------ starting
@router.post("/studies/{study_id}/rounds/preview", response_model=RoundsPreviewOut)
async def preview_rounds(
    study_id: uuid.UUID, data: RoundsIn, principal: CurrentPrincipal, db: DbDep
) -> RoundsPreviewOut:
    """What the rounds would be and cost, every reason why the first cannot start, and why a later one
    never could. Without a cap in the request its absence is no reason: it is given with the start."""
    study = await views.own_study(db, principal.id, study_id)
    found = await rounds.preview(
        db,
        study,
        data.stage,
        data.rounds,
        units=data.units,
        max_usd=data.max_usd,
        round_usd=data.round_usd,
        reason=data.reason,
    )
    named = data.max_usd is not None or data.round_usd is not None
    reasons = [r for r in found.reasons if named or r.code != "cap_missing"]
    return RoundsPreviewOut(
        can_start=not reasons,
        reasons=[ReasonOut(code=r.code, text=r.text, check_id=r.check_id) for r in reasons],
        rounds=[PlannedRoundOut.model_validate(r, from_attributes=True) for r in found.rounds],
        trials_total=found.trials_total,
        estimate=EstimateOut(**found.estimate),
        cap_usd=found.cap_usd,
    )


@router.post("/studies/{study_id}/rounds", response_model=SeriesOut, status_code=status.HTTP_201_CREATED)
async def start_rounds(
    study_id: uuid.UUID,
    data: RoundsIn,
    principal: CurrentPrincipal,
    db: DbDep,
    request: Request,
    cache: CacheDep,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=100)],
) -> Any:
    """Start the rounds. The worker runs them one after the other. Repeating the call with the same
    Idempotency-Key starts nothing twice."""
    study = await views.own_study(db, principal.id, study_id)

    async def run() -> SeriesOut:
        series = await rounds.start(
            db,
            study,
            data.stage,
            data.rounds,
            units=data.units,
            max_usd=data.max_usd,
            round_usd=data.round_usd,
            idempotency_key=idempotency_key,
            reason=data.reason,
        )
        return await _view(db, series)

    return await idempotent(request, cache, str(principal.id), 201, run)


@router.get("/studies/{study_id}/rounds", response_model=SeriesListOut)
async def list_rounds(study_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> SeriesListOut:
    """Every start of rounds, the newest first."""
    study = await views.own_study(db, principal.id, study_id)
    return SeriesListOut(series=[await _view(db, s) for s in await rounds.of_study(db, study.id)])


# ------------------------------------------------------------------ stopping, resuming, adding
@router.post("/rounds/{series_id}/stop", response_model=SeriesOut)
async def stop_rounds(
    series_id: uuid.UUID, data: RoundsStopIn, principal: CurrentPrincipal, db: DbDep
) -> SeriesOut:
    """Start no more rounds. The current one finishes, or stops where it is; it can go on later."""
    _, series = await _own(db, principal.id, series_id)
    return await _view(db, await rounds.stop(db, series, data.after_round))


@router.post("/rounds/{series_id}/resume", response_model=SeriesOut)
async def resume_rounds(
    series_id: uuid.UUID, data: RoundsResumeIn, principal: CurrentPrincipal, db: DbDep
) -> SeriesOut:
    """Go on: first with the round that was interrupted, then with the rest. ``max_usd`` replaces the cap
    of all rounds together."""
    _, series = await _own(db, principal.id, series_id)
    return await _view(db, await rounds.resume(db, series, data.max_usd, round_usd=data.round_usd))


@router.post("/rounds/{series_id}/add", response_model=SeriesOut)
async def add_rounds(
    series_id: uuid.UUID, data: RoundsAddIn, principal: CurrentPrincipal, db: DbDep
) -> SeriesOut:
    """More rounds. Beyond what a frozen protocol plans they are a deviation, recorded with its reason."""
    _, series = await _own(db, principal.id, series_id)
    return await _view(db, await rounds.add(db, series, data.rounds, data.max_usd, data.reason))


# ------------------------------------------------------------------ results
@router.get("/rounds/{series_id}/results", response_model=SeriesResultsOut)
async def round_results(series_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> SeriesResultsOut:
    """Every number in every round and how far it moves, as computed last. Closed (``blinded``) while a
    confirmatory round has trials to run."""
    _, series = await _own(db, principal.id, series_id)
    summary = views.part("round_summary", "compare rounds")
    return SeriesResultsOut.model_validate(await summary.read(db, series))


@router.post("/rounds/{series_id}/results/compute", response_model=SeriesResultsOut)
async def compute_round_results(
    series_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep, request: Request
) -> SeriesResultsOut:
    """Compute the results of every complete round that has none, or old ones, and set them side by side."""
    study, series = await _own(db, principal.id, series_id)
    summary, results = views.part("round_summary", "compare rounds"), views.part("results", "compute results")
    with offload(request).turn(("compute", principal.id), 1, "Results are being computed already"):
        await _open(db, series)
        try:
            await summary.compute(db, study, series)
        except results.StageBlinded as exc:
            raise Conflict(str(exc)) from exc
    return SeriesResultsOut.model_validate(await summary.read(db, series))


async def _open(db: AsyncSession, series: LabSeries) -> None:
    for row in await rounds.members(db, series):
        await closed(db, row)


@router.get(
    "/rounds/{series_id}/export",
    response_class=Response,
    responses={
        200: {"content": {MIME_ZIP: {}}, "description": "The bundles of all rounds, and their summary"}
    },
)
async def export_rounds(
    series_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep, request: Request
) -> Response:
    study, series = await _own(db, principal.id, series_id)
    await _open(db, series)
    bundle = views.part("bundle_rounds", "export rounds")
    name = f"{study.key}-rounds-{series.stage}.zip"
    folder = Path(await asyncio.to_thread(tempfile.mkdtemp, prefix="argus-lab-"))
    try:
        with offload(request).turn(("export", principal.id), 1, "A bundle is being made already"):
            made = await bundle.build(db, study, series, folder / name, settings=request.app.state.settings)
    except BaseException:
        await asyncio.to_thread(shutil.rmtree, folder, ignore_errors=True)
        raise
    sent = BackgroundTask(shutil.rmtree, folder, ignore_errors=True)
    return FileResponse(made, media_type=MIME_ZIP, filename=name, background=sent)
