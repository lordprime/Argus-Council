"""What the Lab's routes share, whichever file they are in."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Query, Request, Response
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from argus.core.errors import Conflict
from argus.research import views
from argus.research.api_models import MAX_REPEAT
from argus.research.offload import Offload
from argus.research.packs.base import Stage
from argus.research.tables import LabStage

MIME_ZIP = "application/zip"
RepeatQuery = Annotated[int, Query(ge=0, le=MAX_REPEAT)]
StageQuery = Annotated[Stage | None, Query(description="Default: the running stage, else the latest one")]


class LabRoute(APIRoute):
    """Answers in plain words when the Lab's dependency group (numpy and friends) is not installed."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def guarded(request: Request) -> Response:
            with views.lab_group():
                return await handler(request)

        return guarded


def offload(request: Request) -> Offload:
    state = request.app.state
    if not hasattr(state, "lab_offload"):
        state.lab_offload = Offload()
    return state.lab_offload


async def closed(db: AsyncSession, row: LabStage) -> None:
    """Refuse to show outcomes of a confirmatory stage that still has trials to run."""
    if (await views.stage_info(db, row)).blinded:
        raise Conflict(
            "The results of this confirmatory stage are closed until every trial has ended. "
            "Opening them sooner needs a reason and is recorded as a deviation"
        )
