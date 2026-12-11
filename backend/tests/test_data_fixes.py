"""Regression tests for audited data-handling defects: A2A metadata validation, streamed ledger
verification, webhook updates with nulls, notification cursors with tied timestamps, the research
library's get-or-create race and the cap on stored skill versions."""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import event, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from argus.db.models import KnowledgeBase, LedgerEntry, Notification
from argus.knowledge import service
from argus.services import ledger
from tests import test_limit_extension as limits
from tests.test_protocols import api_key, rpc  # noqa: F401 - api_key is a fixture
from tests.test_skill_versions import GOOD

db, run_row = limits.db, limits.run_row  # fixtures


async def _uid(client, headers) -> uuid.UUID:
    return uuid.UUID((await client.get("/api/v1/auth/me", headers=headers)).json()["id"])


# ------------------------------------------------------------------ A2A message/send metadata
@pytest.mark.parametrize(
    "params",
    [
        {"message": {"parts": [{"kind": "text", "text": "Topic"}], "metadata": "not an object"}},
        {"message": {"parts": [{"kind": "text", "text": "Topic"}], "metadata": [1, 2]}},
        {"message": {"parts": [{"kind": "text", "text": "Topic"}]}, "metadata": "nope"},
        {"message": {"parts": [{"kind": "text", "text": "Topic"}], "metadata": {"provider": 123}}},
        {"message": {"parts": [{"kind": "text", "text": "Topic"}], "metadata": {"model": ["x"]}}},
        {"message": {"parts": [{"kind": "text", "text": "Topic"}]}, "configuration": "blocking"},
    ],
)
async def test_a2a_malformed_metadata_is_invalid_params_not_a_500(client, api_key, params):  # noqa: F811
    r = await rpc(client, api_key, "message/send", params, path="/a2a")
    assert r.status_code == 200, r.text
    err = r.json()["error"]
    assert err["code"] == -32602 and ("metadata" in err["message"] or "configuration" in err["message"])
    # Nothing was started.
    runs = (await client.get("/api/v1/runs", headers={"Authorization": f"Bearer {api_key}"})).json()
    assert runs == [] or not runs.get("runs", runs.get("items"))


# ------------------------------------------------------------------ ledger verification
async def _ledger(db, owner_id, n):
    for i in range(n):
        await ledger.record(
            db.sessionmaker,
            owner_id=owner_id,
            protocol="mcp",
            direction="outbound",
            peer="peer",
            method=f"m{i}",
            status="ok",
            request={"i": i},
            response={"ok": i},
        )


def _count_batches():
    seen = []

    def on_execute(state):
        sql = str(state.statement)
        if "ledger_entries" in sql and "LIMIT" in sql.upper() and "count(" not in sql:
            seen.append(sql)

    return seen, on_execute


async def test_ledger_verify_streams_in_batches_with_identical_results(db, run_row):
    owner = run_row.owner_id
    assert await ledger.verify(db.sessionmaker, owner) == {"ok": True, "entries": 0, "head": ledger.GENESIS}
    await _ledger(db, owner, 7)
    whole = await ledger.verify(db.sessionmaker, owner)
    seen, listener = _count_batches()
    event.listen(Session, "do_orm_execute", listener)
    try:
        batched = await ledger.verify(db.sessionmaker, owner, batch_size=2)
    finally:
        event.remove(Session, "do_orm_execute", listener)
    assert batched == whole and whole["ok"] and whole["entries"] == 7
    assert len(seen) == 4  # ceil(7 / 2) keyset pages, never the whole ledger at once

    # Tampering is found at the same entry whatever the batch size.
    async with db.sessionmaker() as s:
        await s.execute(
            update(LedgerEntry)
            .where(LedgerEntry.owner_id == owner, LedgerEntry.seq == 5)
            .values(method="forged")
        )
        await s.commit()
    expected = {"ok": False, "entries": 7, "broken_at": 5, "reason": "hash mismatch"}
    for size in (1, 2, 3, 1000):
        assert await ledger.verify(db.sessionmaker, owner, batch_size=size) == expected

    async with db.sessionmaker() as s:
        await s.execute(
            LedgerEntry.__table__.delete().where(LedgerEntry.seq == 3, LedgerEntry.owner_id == owner)
        )
        await s.commit()
    gap = {"ok": False, "entries": 6, "broken_at": 4, "reason": "sequence gap"}
    for size in (1, 2, 1000):
        assert await ledger.verify(db.sessionmaker, owner, batch_size=size) == gap


# ------------------------------------------------------------------ webhook updates
async def test_webhook_update_treats_null_as_unchanged(client, auth):
    r = await client.post(
        "/api/v1/webhooks",
        headers=auth,
        json={"url": "https://hooks.example.com/a", "events": ["run.completed"], "description": "d"},
    )
    assert r.status_code == 201, r.text
    hook = r.json()
    url = f"/api/v1/webhooks/{hook['id']}"
    r = await client.patch(url, headers=auth, json={"events": None})
    assert r.status_code == 200, r.text
    assert r.json()["events"] == ["run.completed"]
    r = await client.patch(url, headers=auth, json={"url": None, "description": None, "enabled": None})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["url"], body["description"], body["enabled"]) == ("https://hooks.example.com/a", "d", True)
    # Real values still change, and an empty list is still refused.
    r = await client.patch(url, headers=auth, json={"events": ["run.failed"], "description": None})
    assert r.status_code == 200 and r.json()["events"] == ["run.failed"] and r.json()["description"] == "d"
    assert (await client.patch(url, headers=auth, json={"events": []})).status_code == 422
    listed = (await client.get("/api/v1/webhooks", headers=auth)).json()["webhooks"]
    assert listed[0]["events"] == ["run.failed"]


# ------------------------------------------------------------------ notification cursor
async def test_notification_cursor_neither_skips_nor_repeats_tied_timestamps(app, client, auth):
    uid = await _uid(client, auth)
    same = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    async with app.state.db.sessionmaker() as s:
        for i in range(5):
            s.add(Notification(user_id=uid, kind="run.completed", title=f"n{i}", created_at=same))
        s.add(
            Notification(
                user_id=uid, kind="run.completed", title="older", created_at=datetime(2026, 11, 1, tzinfo=UTC)
            )
        )
        await s.commit()
    seen: list[str] = []
    params: dict = {"limit": 2}
    for _ in range(10):
        page = (await client.get("/api/v1/notifications", headers=auth, params=params)).json()
        seen += [n["id"] for n in page["notifications"]]
        if "next_before" not in page:
            break
        params = {"limit": 2, "before": page["next_before"], "before_id": page["next_before_id"]}
    assert len(seen) == 6 and len(set(seen)) == 6
    # The old timestamp-only cursor still works (and still skips ties, as documented).
    first = (await client.get("/api/v1/notifications", headers=auth, params={"limit": 2})).json()
    old = (
        await client.get(
            "/api/v1/notifications", headers=auth, params={"limit": 10, "before": first["next_before"]}
        )
    ).json()
    assert [n["title"] for n in old["notifications"]] == ["older"]


# ------------------------------------------------------------------ research library race
async def test_only_one_research_library_per_owner(db, run_row):
    owner = run_row.owner_id
    async with db.sessionmaker() as s:
        lib = await service.library_kb(s, owner)
        await s.commit()
    async with db.sessionmaker() as s:
        s.add(KnowledgeBase(owner_id=owner, name="Second library", kind="library"))
        with pytest.raises(IntegrityError):
            await s.flush()
    async with db.sessionmaker() as s:
        assert (await service.library_kb(s, owner)).id == lib.id


async def test_a_request_that_loses_the_library_race_returns_the_winner(db, run_row, monkeypatch):
    owner = run_row.owner_id
    async with db.sessionmaker() as s:
        winner = await service.library_kb(s, owner)  # the other request, already committed
        await s.commit()
    real = service._find_library
    calls = []

    async def stale_first(session, owner_id):
        calls.append(owner_id)
        return None if len(calls) == 1 else await real(session, owner_id)  # the first look missed it

    monkeypatch.setattr(service, "_find_library", stale_first)
    async with db.sessionmaker() as s:
        mine = KnowledgeBase(owner_id=owner, name="mine")
        s.add(mine)
        await s.flush()  # work already in this transaction survives the failed insert
        got = await service.library_kb(s, owner)
        assert got.id == winner.id and len(calls) == 2
        await s.commit()
    async with db.sessionmaker() as s:
        kinds = (
            await s.execute(
                select(KnowledgeBase.kind, func.count())
                .where(KnowledgeBase.owner_id == owner)
                .group_by(KnowledgeBase.kind)
            )
        ).all()
    assert dict(kinds) == {"library": 1, "user": 1}


# ------------------------------------------------------------------ skill version cap
async def test_skill_versions_are_capped_to_the_newest(client, auth, monkeypatch):
    from argus.api.v1 import skills as skills_api

    monkeypatch.setattr(skills_api, "MAX_SKILL_VERSIONS", 5)
    r = await client.post("/api/v1/skills", headers=auth, json={"skill_md": GOOD})
    assert r.status_code == 201, r.text
    for i in range(2, 9):
        md = GOOD.replace("Step 1. Do it.", f"Step 1. Do it, take {i}.")
        assert (
            await client.put("/api/v1/skills/my-skill", headers=auth, json={"skill_md": md})
        ).status_code == 200
    v = (await client.get("/api/v1/skills/my-skill/versions", headers=auth)).json()
    assert [x["number"] for x in v["versions"]] == [8, 7, 6, 5, 4] and v["current"] == 8
    assert (await client.get("/api/v1/skills/my-skill/versions/3", headers=auth)).status_code == 404
    r = await client.post("/api/v1/skills/my-skill/versions/4/restore", headers=auth)
    assert r.status_code == 200 and r.json()["current_version"] == 9 and r.json()["version_count"] == 5
    assert skills_api.MAX_SKILL_VERSIONS == 5
