"""Fetching benchmarks. Part of ``/api/v1/research``, whose switch and scopes hold here too."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request, status
from pydantic import BaseModel

from argus.api.deps import CurrentPrincipal, DbDep, SettingsDep
from argus.api.v1.research_common import LabRoute
from argus.core.errors import Conflict, NotFound
from argus.research import views
from argus.research.datasets import UnknownDataset, registry
from argus.research.datasets.jobs import Fetches, FetchJob

router = APIRouter(route_class=LabRoute)


class FetchJobsOut(BaseModel):
    jobs: list[FetchJob]


def fetches(request: Request) -> Fetches:
    state = request.app.state
    if not hasattr(state, "lab_fetches"):
        state.lab_fetches = Fetches()
    return state.lab_fetches


@router.get("/datasets/fetch", response_model=FetchJobsOut)
async def list_fetches(_: CurrentPrincipal, request: Request) -> FetchJobsOut:
    """The downloads since this server started, the newest one of each benchmark."""
    return FetchJobsOut(jobs=list(fetches(request).jobs.values()))


@router.post("/datasets/{name}/fetch", response_model=FetchJobsOut, status_code=status.HTTP_202_ACCEPTED)
async def fetch_dataset(
    name: str, _: CurrentPrincipal, request: Request, settings: SettingsDep
) -> FetchJobsOut:
    """Download one benchmark from its source and compute its checksum. One that is here is only checked,
    and one that needs a person's own access says so (``by_hand``)."""
    try:
        e = registry.entry(name)
    except UnknownDataset as exc:
        raise NotFound(str(exc)) from exc
    if e.parse is None:
        raise Conflict(f"{name} is made new for every trial, so there is nothing to download")
    return FetchJobsOut(jobs=fetches(request).start([name], settings.data_dir))


@router.post(
    "/studies/{study_id}/datasets/fetch",
    response_model=FetchJobsOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def fetch_datasets(
    study_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep, request: Request, settings: SettingsDep
) -> FetchJobsOut:
    """Download every open benchmark the study can draw from that is not on this machine yet."""
    study = await views.own_study(db, principal.id, study_id)
    names = [
        e.name
        for e in registry.for_study(study.key)
        if e.fetchable and registry.on_machine(e, settings.data_dir) is None
    ]
    return FetchJobsOut(jobs=fetches(request).start(names, settings.data_dir))
