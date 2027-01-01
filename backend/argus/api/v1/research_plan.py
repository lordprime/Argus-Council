"""A study's plan as one YAML file. Part of ``/api/v1/research``, whose switch and scopes hold here too."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from argus.api.deps import CurrentPrincipal, DbDep
from argus.api.v1.research_common import LabRoute, offload
from argus.core.errors import Conflict
from argus.research import manifest as manifests
from argus.research import plan_report, planfile, views
from argus.research.api_models import _In
from argus.research.manifest import Manifest
from argus.research.plan_report import PlanReport
from argus.research.record import utc
from argus.research.tables import LabProtocol, LabStudy

MAX_CHARS = 200_000  # a plan with every setting written out has a few thousand
MIME_YAML = "text/yaml"

router = APIRouter(route_class=LabRoute)


class PlanIn(_In):
    text: str = Field(max_length=MAX_CHARS, description="The plan file")


class PlanProblem(BaseModel):
    line: int | None
    column: int | None
    path: str | None
    text: str


class PlanChecked(BaseModel):
    ok: bool
    problems: list[PlanProblem]
    sha256: str | None = Field(description="The hash the protocol would have")
    report: PlanReport | None


class PlanOut(BaseModel):
    text: str
    version: int
    sha256: str
    frozen_at: datetime | None
    report: PlanReport


class PlanExample(BaseModel):
    name: str
    title: str
    study_key: str
    text: str


class PlanExamplesOut(BaseModel):
    examples: list[PlanExample]


async def _parsed(request: Request, study: LabStudy, owner: uuid.UUID, text: str) -> Manifest:
    """The plan, away from the event loop: a file at the limit takes seconds to read."""
    message = "Your last plan is still being read. Wait for it to finish"
    parsed = await offload(request).run(("plan", owner), 2, message, lambda: planfile.parse(text))
    planfile.belongs(parsed, study.key)
    return parsed.manifest


async def _view(db: AsyncSession, study: LabStudy, protocol: LabProtocol) -> PlanOut:
    m = manifests.stored_manifest(protocol)
    return PlanOut(
        text=await planfile.text_of(protocol),
        version=protocol.version,
        sha256=protocol.sha256,
        frozen_at=utc(protocol.frozen_at),
        report=await plan_report.report(db, study, m),
    )


@router.post("/studies/{study_id}/plan/validate", response_model=PlanChecked)
async def validate_plan(
    study_id: uuid.UUID, data: PlanIn, principal: CurrentPrincipal, db: DbDep, request: Request
) -> Any:
    """What a plan comes to, or every problem in it with its line. Nothing is stored."""
    study = await views.own_study(db, principal.id, study_id)
    try:
        m = await _parsed(request, study, principal.id, data.text)
    except planfile.PlanProblems as exc:
        return {"ok": False, "problems": exc.problems, "sha256": None, "report": None}
    report = await plan_report.report(db, study, m)
    return {"ok": True, "problems": [], "sha256": manifests.digest(m), "report": report}


@router.get("/studies/{study_id}/plan", response_model=PlanOut)
async def get_plan(study_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> PlanOut:
    """The study's newest protocol as a plan file: the text it was saved from, or all of it written out."""
    study = await views.own_study(db, principal.id, study_id)
    return await _view(db, study, await views.the_protocol(db, study))


@router.put("/studies/{study_id}/plan", response_model=PlanOut)
async def put_plan(
    study_id: uuid.UUID, data: PlanIn, principal: CurrentPrincipal, db: DbDep, request: Request
) -> PlanOut:
    """Make the plan the study's draft protocol. A refusal has every problem in ``details.problems``."""
    study = await views.own_study(db, principal.id, study_id)
    if (await views.the_protocol(db, study)).frozen_at is not None:
        raise Conflict("The protocol is frozen and cannot be edited. Record a deviation instead")
    m = await _parsed(request, study, principal.id, data.text)
    # The study may have been frozen while the plan was read: the row is locked and asked again.
    now = await manifests.current_protocol(db, study.id, lock=True)
    if now is not None and now.frozen_at is not None:
        raise Conflict("The protocol is frozen and cannot be edited. Record a deviation instead")
    return await _view(db, study, await manifests.save_draft(db, study.id, m, data.text))


@router.get(
    "/studies/{study_id}/plan.yaml",
    response_class=Response,
    responses={200: {"content": {MIME_YAML: {}}, "description": "The plan as a file"}},
)
async def download_plan(study_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep) -> Response:
    study = await views.own_study(db, principal.id, study_id)
    protocol = await views.the_protocol(db, study)
    name = f"{study.key}-plan-v{protocol.version}.yaml"
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    return Response(await planfile.text_of(protocol), media_type=MIME_YAML, headers=headers)


@router.get("/plan-examples", response_model=PlanExamplesOut)
async def plan_examples(_: CurrentPrincipal) -> Any:
    """The plans that come with the Lab. Each explains itself."""
    return {"examples": [e.__dict__ for e in planfile.examples()]}
