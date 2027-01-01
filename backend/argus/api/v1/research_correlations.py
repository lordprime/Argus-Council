"""Correlations between recorded measures. Part of ``/api/v1/research``; its switch and scopes hold here.

What is stored is what can be read: no route takes a number, and a confirmatory stage with trials still
to run answers with none.
"""

from __future__ import annotations

import asyncio
import io
import uuid
import zipfile
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from argus.api.deps import CurrentPrincipal, DbDep
from argus.api.v1.research_common import MIME_ZIP, LabRoute, RepeatQuery, StageQuery, closed, offload
from argus.core.errors import Conflict, NotFound
from argus.research import views
from argus.research.correlation_models import CorrelateIn, CorrelationsOut, MeasuresOut, Name, PointsOut
from argus.research.manifest import Basis
from argus.research.packs.base import Stage
from argus.research.tables import LabSeries, LabStage, LabStudy

router = APIRouter(route_class=LabRoute)
SeriesQuery = Annotated[uuid.UUID | None, Query(description="Every round of these, side by side")]


def _part() -> Any:
    return views.part("correlations", "correlate measures")


@contextmanager
def _open_only(mod: Any) -> Any:
    try:
        yield
    except mod.StageBlinded as exc:
        raise Conflict(str(exc)) from exc
    except mod.NoSuchStage as exc:
        raise NotFound(str(exc)) from exc


async def _series(db: AsyncSession, study: LabStudy, series_id: uuid.UUID) -> LabSeries:
    series = await db.get(LabSeries, series_id)
    if series is None or series.study_id != study.id:
        raise NotFound("These rounds were not found")
    return series


async def _where(
    db: AsyncSession, study: LabStudy, stage: Stage | None, repeat: int, series_id: uuid.UUID | None
) -> tuple[LabStage | None, LabSeries | None]:
    """The stage or the series a request is about."""
    if series_id is not None:
        return None, await _series(db, study, series_id)
    return await views.need_stage(db, study, stage, repeat), None


@router.get("/studies/{study_id}/correlations/measures", response_model=MeasuresOut)
async def list_measures(
    study_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbDep,
    stage: StageQuery = None,
    repeat: RepeatQuery = 0,
) -> MeasuresOut:
    """What was measured in a stage, and what one point of a correlation can be."""
    study, mod = await views.own_study(db, principal.id, study_id), _part()
    row = await views.need_stage(db, study, stage, repeat)
    await closed(db, row)
    with _open_only(mod):
        return await mod.measures_view(db, study, row.stage, row.repeat)


@router.post("/studies/{study_id}/correlations/compute", response_model=CorrelationsOut)
async def compute_correlations(
    study_id: uuid.UUID, data: CorrelateIn, principal: CurrentPrincipal, db: DbDep, request: Request
) -> CorrelationsOut:
    """Correlate measures of the stored trials. Only what a frozen protocol names is registered; whatever
    is asked for here is exploratory and corrected over all that was asked for. Earlier rows are kept."""
    study, mod = await views.own_study(db, principal.id, study_id), _part()
    row, series = await _where(db, study, data.stage, data.repeat, data.series_id)
    asked = mod.Request(
        pairs=data.pairs if isinstance(data.pairs, str) else tuple(data.pairs),
        by=tuple(data.by),
        points=data.points,
        within=data.within,
        conditions=None if data.conditions is None else tuple(data.conditions),
        method=None if data.method is None else tuple(data.method),
        correction=data.correction,
    )
    queue = offload(request)
    message = "Correlations are being computed already"

    def run[T](fn: Callable[[], T]) -> Awaitable[T]:
        return queue.run(("correlate-work", principal.id), 1, message, fn)

    with queue.turn(("correlate", principal.id), 1, message), _open_only(mod):
        if series is not None:
            await mod.compute_series(db, study, series, asked, run=run)
            return await mod.read_series(db, series)
        assert row is not None
        await closed(db, row)
        await mod.compute(db, study, row.stage, row.repeat, asked, run=run)
        return await mod.read(db, study, row.stage, row.repeat)


@router.get("/studies/{study_id}/correlations", response_model=CorrelationsOut)
async def get_correlations(
    study_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbDep,
    stage: StageQuery = None,
    repeat: RepeatQuery = 0,
    series_id: SeriesQuery = None,
) -> CorrelationsOut:
    """The newest answer to each request that was computed, the newest first."""
    study, mod = await views.own_study(db, principal.id, study_id), _part()
    row, series = await _where(db, study, stage, repeat, series_id)
    if series is not None:
        return await mod.read_series(db, series)
    assert row is not None
    return await mod.read(db, study, row.stage, row.repeat)


@router.get("/studies/{study_id}/correlations/points", response_model=PointsOut)
async def correlation_points(
    study_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbDep,
    x: Annotated[Name, Query()],
    y: Annotated[Name, Query()],
    stage: StageQuery = None,
    repeat: RepeatQuery = 0,
    points: Basis = "item",
    by: Literal["dataset", "model", "condition"] | None = None,
    level: Annotated[str | None, Query(max_length=270)] = None,
    within: Annotated[bool, Query(description="Trials, less the mean of their item")] = False,
    condition: Annotated[list[str] | None, Query(max_length=100)] = None,
    series_id: SeriesQuery = None,
) -> PointsOut:
    """The points behind one correlation: at most 2,000, spread over all of them, and how many there are."""
    study, mod = await views.own_study(db, principal.id, study_id), _part()
    row, series = await _where(db, study, stage, repeat, series_id)
    if row is not None:
        await closed(db, row)
    with _open_only(mod):
        return await mod.points(
            db,
            study,
            row.stage if row is not None else "",
            row.repeat if row is not None else 0,
            x=x,
            y=y,
            points=points,
            by=by,
            level=level,
            within=within,
            conditions=condition,
            series=series,
        )


@router.get(
    "/studies/{study_id}/correlations/export",
    response_class=Response,
    responses={200: {"content": {MIME_ZIP: {}}, "description": "The data, the correlations and an R script"}},
)
async def export_correlations(
    study_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbDep,
    stage: StageQuery = None,
    repeat: RepeatQuery = 0,
    series_id: SeriesQuery = None,
) -> Response:
    """One row per trial with every measure, the stored correlations, and a script that works them out
    again in R."""
    study, mod = await views.own_study(db, principal.id, study_id), _part()
    row, series = await _where(db, study, stage, repeat, series_id)
    if row is not None:
        await closed(db, row)
    with _open_only(mod):
        files = await mod.export_files(
            db, study, row.stage if row else "", row.repeat if row else 0, series=series
        )
    where = f"{row.stage}-r{row.repeat}-{row.data_class}" if row is not None else "rounds"
    name = f"{study.key}-{where}-correlations"
    body = await asyncio.to_thread(_zipped, name, files)
    headers = {"Content-Disposition": f'attachment; filename="{name}.zip"'}
    return Response(body, media_type=MIME_ZIP, headers=headers)


def _zipped(folder: str, files: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(zipfile.ZipInfo(f"{folder}/{name}", (1980, 1, 1, 0, 0, 0)), text)
    return out.getvalue()
