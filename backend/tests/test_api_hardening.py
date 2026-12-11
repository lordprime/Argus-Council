"""API hardening: keyset cursors on timestamp-ordered lists and bounds on stored request fields."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from argus.api.schemas import A2AUserMessage, InterventionIn
from argus.db.models import MemoryItem


async def _uid(client, headers) -> uuid.UUID:
    return uuid.UUID((await client.get("/api/v1/auth/me", headers=headers)).json()["id"])


# ------------------------------------------------------------------ memory cursor
async def test_memory_cursor_neither_skips_nor_repeats_tied_timestamps(app, client, auth):
    uid = await _uid(client, auth)
    same = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    async with app.state.db.sessionmaker() as s:
        for i in range(5):
            s.add(MemoryItem(owner_id=uid, text=f"m{i}", created_at=same, updated_at=same))
        older = datetime(2026, 11, 1, tzinfo=UTC)
        s.add(MemoryItem(owner_id=uid, text="older", created_at=older, updated_at=older))
        await s.commit()

    seen: list[str] = []
    params: dict = {"limit": 2}
    for _ in range(10):
        page = (await client.get("/api/v1/memory", headers=auth, params=params)).json()
        seen += [m["id"] for m in page["items"]]
        if "next_before" not in page:
            break
        params = {"limit": 2, "before": page["next_before"], "before_id": page["next_before_id"]}
    assert len(seen) == 6 and len(set(seen)) == 6

    # A page that is not full keeps the old shape: just the items.
    assert set((await client.get("/api/v1/memory", headers=auth)).json()) == {"items"}
    # A timestamp-only cursor still works.
    first = (await client.get("/api/v1/memory", headers=auth, params={"limit": 2})).json()
    rest = (
        await client.get("/api/v1/memory", headers=auth, params={"limit": 10, "before": first["next_before"]})
    ).json()
    assert [m["text"] for m in rest["items"]] == ["older"]


# ------------------------------------------------------------------ stored field bounds
def _seat(**extra) -> dict:
    return {"name": "Ana", "role": "researcher", **extra}


async def test_council_strings_are_bounded_to_their_columns(client, auth):
    # members.provider is VARCHAR(40): an over-long default used to reach the database (a 500 on
    # Postgres); it is now refused up front.
    r = await client.post("/api/v1/councils", headers=auth, json={"name": "c", "default_provider": "p" * 41})
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "validation_error"
    r = await client.post("/api/v1/councils", headers=auth, json={"name": "c", "default_model": "m" * 121})
    assert r.status_code == 422
    ok = await client.post("/api/v1/councils", headers=auth, json={"name": "c", "size": 1})
    assert ok.status_code == 201, ok.text
    r = await client.post(
        f"/api/v1/councils/{ok.json()['id']}/resize", headers=auth, json={"size": 2, "provider": "p" * 41}
    )
    assert r.status_code == 422


async def test_seat_config_and_guardrails_are_size_capped(client, auth):
    big = {"notes": "x" * 20_000}
    r = await client.post(
        "/api/v1/councils", headers=auth, json={"name": "c", "members": [_seat(config=big)]}
    )
    assert r.status_code == 422, r.text
    assert "config" in r.json()["error"]["message"]
    r = await client.post(
        "/api/v1/councils",
        headers=auth,
        json={"name": "c", "members": [_seat(config={"tools": ["web_search"], "overseer": False})]},
    )
    assert r.status_code == 201, r.text
    council = r.json()
    member = council["members"][0]["id"]
    r = await client.patch(
        f"/api/v1/councils/{council['id']}/members/{member}", headers=auth, json={"config": big}
    )
    assert r.status_code == 422

    domains = [f"host{i}.example.com" for i in range(4000)]
    r = await client.post(
        "/api/v1/councils",
        headers=auth,
        json={"name": "c", "size": 1, "guardrails": {"network": {"allow_domains": domains}}},
    )
    assert r.status_code == 422 and "guardrails" in r.json()["error"]["message"]


async def test_provider_options_are_size_capped(client, auth):
    body = {"name": "p", "kind": "mock", "options": {"blob": "x" * 20_000}}
    assert (await client.post("/api/v1/providers", headers=auth, json=body)).status_code == 422
    body["options"] = {"refusal_fallback": False}
    assert (await client.post("/api/v1/providers", headers=auth, json=body)).status_code == 201
    r = await client.patch("/api/v1/providers/p", headers=auth, json={"options": {"blob": "x" * 20_000}})
    assert r.status_code == 422


async def test_mcp_server_lists_and_headers_are_bounded(client, auth):
    base = {"name": "srv", "url": "https://mcp.example.com/mcp"}
    for bad in (
        {"headers": {"Authorization": "x" * 8001}},
        {"headers": {f"X-H{i}": "v" for i in range(51)}},
        {"tool_allow": ["t" * 201]},
        {"risk": ["r" * 65]},
    ):
        r = await client.post("/api/v1/mcp-servers", headers=auth, json={**base, **bad})
        assert r.status_code == 422, (bad, r.text)
    r = await client.patch(
        "/api/v1/mcp-servers/00000000-0000-0000-0000-000000000000",
        headers=auth,
        json={"tool_allow": ["t" * 201]},
    )
    assert r.status_code == 422


async def test_memory_tags_are_bounded(client, auth):
    r = await client.post("/api/v1/memory", headers=auth, json={"text": "note", "tags": ["t" * 201]})
    assert r.status_code == 422
    # Long-but-reasonable tags are still accepted (and stored trimmed, as before).
    r = await client.post("/api/v1/memory", headers=auth, json={"text": "note", "tags": ["t" * 100]})
    assert r.status_code == 201, r.text
    assert r.json()["tags"] == ["t" * 40]


def test_a2a_and_intervention_payloads_are_size_capped():
    part = [{"text": "hi"}]
    A2AUserMessage.model_validate({"parts": part, "metadata": {"to": "lead"}})
    with pytest.raises(ValidationError):
        A2AUserMessage.model_validate({"parts": part, "metadata": {"x": "y" * 20_000}})
    with pytest.raises(ValidationError):
        A2AUserMessage.model_validate({"parts": part, "contextBlob": "y" * 20_000})
    InterventionIn.model_validate({"kind": "hold", "target": {"member_id": "m1"}})
    with pytest.raises(ValidationError):
        InterventionIn.model_validate({"kind": "hold", "target": {"x": "y" * 20_000}})
