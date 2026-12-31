from __future__ import annotations

import secrets
import uuid
from typing import Any

from fastapi import APIRouter, Query, Request, status
from sqlalchemy import select

from argus.api.deps import CurrentPrincipal, DbDep, SettingsDep, write_scope
from argus.api.schemas import WebhookIn, WebhookPatch
from argus.core.crypto import SecretBox
from argus.core.errors import ArgusError, NotFound
from argus.db.models import Webhook, WebhookDelivery
from argus.services.llm import validate_base_url
from argus.services.webhooks import EVENTS, RUN_EVENTS

router = APIRouter(prefix="/webhooks", tags=["webhooks"], dependencies=[write_scope("webhooks:write")])


def _offered(request: Request) -> list[str]:
    """The events a hook can subscribe to here. Without the Lab, its events are not named."""
    return list(EVENTS if request.app.state.features.is_on("lab") else RUN_EVENTS)


def _check(url: str, events: list[str], settings, offered: list[str]) -> str:  # type: ignore[no-untyped-def]
    # Checked against every event, so that a hook of the Lab can still be edited while the Lab is off.
    unknown = sorted(set(events) - set(EVENTS) - {"*"})
    if unknown:
        raise ArgusError(f"Unknown events: {', '.join(unknown)}", details={"allowed": offered})
    clean = validate_base_url(url, settings.connections_allow_private_urls, require_dns=False)
    if settings.is_production and not clean.startswith("https://"):
        raise ArgusError("Webhook URLs must use https in production")
    return clean


def _out(h: Webhook, pending: int | None = None) -> dict[str, Any]:
    out = {
        "id": str(h.id),
        "url": h.url,
        "events": h.events,
        "description": h.description,
        "enabled": h.enabled,
        "failure_count": h.failure_count,
        "last_status": h.last_status,
        "last_delivery_at": h.last_delivery_at.isoformat() if h.last_delivery_at else None,
        "created_at": h.created_at.isoformat(),
    }
    if pending is not None:
        out["pending_deliveries"] = pending  # queued or awaiting a retry
    return out


async def _own(db, owner_id: uuid.UUID, hook_id: uuid.UUID) -> Webhook:
    hook = await db.get(Webhook, hook_id)
    if hook is None or hook.owner_id != owner_id:
        raise NotFound("Webhook not found")
    return hook


@router.get("/events")
async def list_events(_: CurrentPrincipal, request: Request) -> dict:
    return {"events": _offered(request)}


@router.get("")
async def list_hooks(principal: CurrentPrincipal, db: DbDep, request: Request) -> dict:
    hooks = list(
        (
            await db.execute(
                select(Webhook).where(Webhook.owner_id == principal.id).order_by(Webhook.created_at)
            )
        ).scalars()
    )
    pending = await request.app.state.webhooks.pending_counts([h.id for h in hooks])
    return {"webhooks": [_out(h, pending.get(h.id, 0)) for h in hooks]}


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_hook(
    data: WebhookIn, principal: CurrentPrincipal, db: DbDep, settings: SettingsDep, request: Request
) -> dict:
    url = _check(data.url, data.events, settings, _offered(request))
    secret = f"whsec_{secrets.token_urlsafe(32)}"
    hook = Webhook(
        owner_id=principal.id,
        url=url,
        events=data.events,
        description=data.description,
        enabled=data.enabled,
        secret_enc=SecretBox(settings).encrypt(secret),
    )
    db.add(hook)
    await db.flush()
    return {**_out(hook), "secret": secret}


@router.patch("/{hook_id}")
async def update_hook(
    hook_id: uuid.UUID,
    data: WebhookPatch,
    principal: CurrentPrincipal,
    db: DbDep,
    settings: SettingsDep,
    request: Request,
) -> dict:
    hook = await _own(db, principal.id, hook_id)
    # An explicit null means "unchanged", like leaving the field out: every column here is
    # required, so writing None would fail the update (or, for events, wipe the subscription).
    values = {k: v for k, v in data.model_dump(exclude_unset=True).items() if v is not None}
    if "url" in values or "events" in values:
        url, events = values.get("url") or hook.url, values.get("events") or hook.events
        values["url"] = _check(url, events, settings, _offered(request))
    if values.get("enabled"):
        hook.failure_count = 0
    for k, v in values.items():
        setattr(hook, k, v)
    await db.flush()
    return _out(hook)


@router.post("/{hook_id}/rotate-secret")
async def rotate(hook_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep, settings: SettingsDep) -> dict:
    hook = await _own(db, principal.id, hook_id)
    secret = f"whsec_{secrets.token_urlsafe(32)}"
    hook.secret_enc = SecretBox(settings).encrypt(secret)
    return {**_out(hook), "secret": secret}


@router.delete("/{hook_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_hook(hook_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep):
    await db.delete(await _own(db, principal.id, hook_id))


@router.post("/{hook_id}/test")
async def test_hook(hook_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep, request: Request) -> dict:
    hook = await _own(db, principal.id, hook_id)
    target = (hook.id, hook.url, hook.secret_enc)
    # Do not hold this request's DB connection across the outbound call.
    await db.commit()
    ok = await request.app.state.webhooks.send_test(*target)
    await db.refresh(hook)
    return {"ok": ok, **_out(hook)}


@router.get("/{hook_id}/deliveries")
async def deliveries(
    hook_id: uuid.UUID, principal: CurrentPrincipal, db: DbDep, limit: int = Query(default=50, ge=1, le=200)
) -> dict:
    await _own(db, principal.id, hook_id)
    rows = await db.execute(
        select(WebhookDelivery)
        .where(WebhookDelivery.webhook_id == hook_id)
        .order_by(WebhookDelivery.id.desc())
        .limit(limit)
    )
    return {
        "deliveries": [
            {
                "id": d.id,
                "ts": d.ts.isoformat(),
                "event": d.event,
                "delivery_id": d.delivery_id,
                "attempt": d.attempt,
                "status_code": d.status_code,
                "ok": d.ok,
                "error": d.error,
                "duration_ms": d.duration_ms,
            }
            for d in rows.scalars()
        ]
    }
