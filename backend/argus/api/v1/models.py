from __future__ import annotations

from fastapi import APIRouter, Request

from argus.api.deps import AdminPrincipal, CurrentPrincipal, DbDep, write_scope
from argus.api.schemas import ModelPreferenceIn, Strategy
from argus.api.v1.providers import UpstreamError
from argus.core.errors import Conflict
from argus.services.model_catalog import ModelsView

router = APIRouter(tags=["models"], dependencies=[write_scope("providers:write")])


@router.get("/models")
async def list_models(
    request: Request, principal: CurrentPrincipal, db: DbDep, strategy: Strategy = "balanced"
) -> dict:
    view = await ModelsView.for_request(request, db, principal.id)
    return await view.snapshot(strategy)


@router.put("/models/preferences")
async def set_preferences(
    data: ModelPreferenceIn,
    request: Request,
    principal: CurrentPrincipal,
    db: DbDep,
    strategy: Strategy = "balanced",
) -> dict:
    view = await ModelsView.for_request(request, db, principal.id)
    return await view.set_preference(data.provider, data.model, data.excluded, data.pinned_roles, strategy)


@router.post("/models/feed/refresh")
async def refresh_feed(request: Request, _: AdminPrincipal) -> dict:
    feed = request.app.state.price_feed
    if not feed.enabled:
        raise Conflict("The price feed is turned off")
    if not await feed.refresh(force=True):
        raise UpstreamError("The price feed could not be refreshed")
    status = feed.status()
    return {"fetched_at": status["fetched_at"], "entries": status["entries"]}
