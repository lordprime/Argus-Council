"""Agent memory: the per-run scratchpad (short-term) and ranked, decaying council memory (long-term).

Time is always passed in (``now=``), never read from the clock, so decay and expiry are exact.
"""

from __future__ import annotations

import asyncio
import types
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from argus.db.models import Council, MemoryItem, Run, User
from argus.knowledge import memory
from argus.knowledge.memory import (
    HALF_LIFE_HOURS,
    headline,
    key_scope,
    mmr,
    rank_items,
    recency,
    record_episode,
    score_items,
    search_memory,
    usage,
    write_memory,
)
from argus.providers.types import ToolCall
from argus.runtime.agent import AgentRunner, MemberSpec
from argus.runtime.oversight import ThoughtBus
from argus.runtime.scratchpad import Scratchpad, scratchpad_for
from argus.tools.base import ToolCallContext, ToolRegistry
from argus.tools.knowledge import knowledge_tools
from argus.tools.memory import ScratchpadRead, ScratchpadWrite
from tests import test_limit_extension as limits
from tests.test_limit_extension import QUIET, FakeLLM, make_ctx, reply

db, run_row = limits.db, limits.run_row  # the same fixtures

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
MEM = "/api/v1/memory"


def _item(text, *, kind="semantic", importance=0.5, written=T0, access=0, key="", tags=()):
    """A stand-in for a MemoryItem row, for the pure scoring functions."""
    return types.SimpleNamespace(
        id=uuid.uuid4(),
        key=key,
        text=text,
        tags=list(tags),
        kind=kind,
        importance=importance,
        access_count=access,
        updated_at=written,
        created_at=written,
    )


async def _owner(db):
    async with db.sessionmaker() as s:
        user = User(email=f"{uuid.uuid4().hex}@x.io", password_hash="x")
        s.add(user)
        await s.flush()
        council = Council(owner_id=user.id, name="c")
        s.add(council)
        await s.commit()
        return user.id, council.id


async def _write(db, owner, council, text, **kw):
    async with db.sessionmaker() as s:
        item = await write_memory(s, owner_id=owner, council_id=council, text=text, **kw)
        await s.commit()
        return item


async def _search(db, owner, council, query, **kw):
    async with db.sessionmaker() as s:
        out = await search_memory(s, owner_id=owner, council_id=council, query=query, **kw)
        await s.commit()
        return out


async def _all(db, owner, council):
    async with db.sessionmaker() as s:
        rows = await s.execute(
            select(MemoryItem).where(*memory.scope_filter(owner, council)).order_by(MemoryItem.created_at)
        )
        return list(rows.scalars())


# ------------------------------------------------------------------ scoring (pure)
def test_headline_takes_the_first_line_or_heading_and_first_sentence():
    assert headline("# Refund policy\n\nRefunds take 14 days. Exceptions apply.") == (
        "Refund policy: Refunds take 14 days."
    )
    assert headline("Prices rose 4%. Volumes fell.\nMore text.") == "Prices rose 4%."
    assert headline("- **Bold** bullet") == "Bold bullet"
    assert headline("") == ""
    assert len(headline("word " * 200, limit=50)) == 50


def test_recency_halves_per_kind_half_life_and_procedural_does_not_decay():
    week = T0 + timedelta(hours=HALF_LIFE_HOURS["episodic"])
    assert recency(_item("x", kind="episodic"), week) == pytest.approx(0.5)
    assert recency(_item("x", kind="semantic"), week) > 0.9  # facts fade over a season
    assert recency(_item("x", kind="procedural"), T0 + timedelta(days=3650)) == 1.0
    assert recency(_item("x"), T0 - timedelta(hours=1)) == 1.0  # never above 1 for a future write


def test_usage_saturates():
    assert usage(0) == 0.0
    assert 0 < usage(3) < usage(10) < usage(20) == 1.0 == usage(500)


def test_relevance_dominates_then_recency_importance_and_use_break_ties():
    now = T0 + timedelta(days=30)
    on_topic = _item("solar panel tariffs rose in march", written=T0 - timedelta(days=300), importance=0.1)
    fresh = _item("solar tariffs", written=now)
    passing = _item(
        "the solar farm report covers many regions, budgets, staffing, roads and tariffs in passing",
        written=now,
        importance=1.0,
        access=50,
    )
    ranked = score_items([on_topic, fresh, passing], ["solar", "tariffs", "march"], now)
    # The best match wins although it is old and unimportant; a note that barely matches stays
    # below the relevance floor however new, important and used it is.
    assert [s.item for s in ranked] == [on_topic, fresh]
    assert ranked[0].rel == 1.0 and ranked[1].rec == 1.0 and ranked[0].rec < 0.1
    # Equal relevance: the newer, more important, more used note wins.
    old = _item("grid storage costs", written=T0)
    new = _item("grid storage costs", written=now)
    assert [s.item for s in score_items([old, new], ["grid", "storage"], now)] == [new, old]
    low = _item("grid storage costs", importance=0.1)
    high = _item("grid storage costs", importance=0.9)
    assert [s.item for s in score_items([low, high], ["grid"], T0)] == [high, low]
    unused = _item("grid storage costs")
    used = _item("grid storage costs", access=8)
    assert [s.item for s in score_items([unused, used], ["grid"], T0)] == [used, unused]


def test_relevance_floor_drops_weak_matches():
    strong = _item("lithium lithium lithium battery prices lithium")
    weak = _item("a long note about many unrelated things: ports, shipping, weather, cargo, cranes, battery")
    ranked = score_items([strong, weak], ["lithium", "battery"], T0)
    assert ranked[0].item is strong and ranked[0].rel == 1.0
    assert all(s.rel >= memory.REL_FLOOR for s in ranked)
    assert weak not in [s.item for s in ranked]


def test_mmr_skips_near_copies_for_a_different_note():
    a = _item("vendor quote for the gpu was 80000 rupees itemised", importance=0.9)
    b = _item("the vendor quote for the gpu was 80000 rupees, itemised", importance=0.9)
    c = _item("gpu vendor quote includes a three year warranty")
    scored = score_items([a, b, c], ["gpu", "vendor", "quote"], T0)
    assert [s.item for s in scored] == [a, b, c]  # by score alone the copies come first
    assert [s.item for s in mmr(scored, 2)] == [a, c]
    assert [s.item for s in mmr(scored, 2, lam=1.0)] == [a, b]  # lambda 1 is pure relevance
    assert rank_items([a, b, c], "", 3, T0) == []  # no terms, nothing to rank


# ------------------------------------------------------------------ long-term memory (database)
async def test_write_updates_by_key_and_by_identical_text(db):
    owner, council = await _owner(db)
    first = await _write(
        db, owner, council, "Refund SLA is 14 days", key="refunds", kind="procedural", now=T0
    )
    second = await _write(db, owner, council, "Refund SLA is 10 days", key="refunds", importance=0.9)
    assert second.id == first.id
    (row,) = await _all(db, owner, council)
    assert (row.text, row.kind, row.importance) == ("Refund SLA is 10 days", "procedural", 0.9)
    assert row.key_scope == key_scope(owner, council, "refunds")
    # Without a key, the same text refreshes the note instead of adding a copy.
    await _write(db, owner, council, "The board meets monthly")
    await _write(db, owner, council, "  The board meets monthly ")
    assert len(await _all(db, owner, council)) == 2
    # The same key in another scope is another note.
    await _write(db, owner, None, "Refund SLA is 14 days", key="refunds")
    assert len(await _all(db, owner, None)) == 1


async def test_the_database_refuses_a_second_note_with_one_key(db):
    owner, council = await _owner(db)
    await _write(db, owner, council, "a", key="k")
    async with db.sessionmaker() as s:
        s.add(
            MemoryItem(
                owner_id=owner,
                council_id=council,
                key="k",
                text="b",
                key_scope=key_scope(owner, council, "k"),
            )
        )
        with pytest.raises(IntegrityError):
            await s.flush()


async def test_a_write_that_loses_the_key_race_updates_the_winner(db):
    owner, council = await _owner(db)
    winner = await _write(db, owner, council, "first", key="k")
    # The losing write saw no note with the key, then inserted: it gets the winner's note back.
    async with db.sessionmaker() as s:
        values = {"id": uuid.uuid4(), "owner_id": owner, "council_id": council, "key": "k", "text": "second"}
        item = await memory._insert_keyed(s, key_scope(owner, council, "k"), values)
        assert item.id == winner.id
        await s.commit()
    # And concurrent writes of one key leave one note.
    await asyncio.gather(*(_write(db, owner, council, f"take {i}", key="race") for i in range(5)))
    rows = [m for m in await _all(db, owner, council) if m.key == "race"]
    assert len(rows) == 1 and rows[0].text.startswith("take ")


async def test_search_ranks_skips_expired_and_superseded_and_counts_recalls(db):
    owner, council = await _owner(db)
    old = await _write(db, owner, council, "Office rent is 40000 a month", key="rent", now=T0)
    await _write(db, owner, council, "Rent deposit was paid", now=T0 + timedelta(days=1))
    await _write(db, owner, council, "Rent discount this quarter", expires_at=T0 + timedelta(days=5), now=T0)
    await _write(db, owner, council, "Office rent is 45000 a month", supersedes=old.id, now=T0)
    now = T0 + timedelta(days=10)
    found = await _search(db, owner, council, "office rent", now=now, touch=True)
    texts = [m.text for _, m in found]
    assert texts[0] == "Office rent is 45000 a month"
    assert "Office rent is 40000 a month" not in texts  # superseded: kept, not recalled
    assert "Rent discount this quarter" not in texts  # expired
    before = await _search(db, owner, council, "rent discount", now=T0 + timedelta(days=2))
    assert "Rent discount this quarter" in [m.text for _, m in before]
    rows = {m.text: m for m in await _all(db, owner, council)}
    assert rows["Office rent is 40000 a month"].superseded_by == found[0][1].id
    recalled = rows["Office rent is 45000 a month"]
    assert recalled.access_count == 1 and memory.aware(recalled.last_accessed_at) == now
    assert memory.aware(recalled.updated_at) == T0  # a recall is not a write
    # Browsing (no query) and untouched searches do not count.
    await _search(db, owner, council, "")
    await _search(db, owner, council, "office rent", now=now)
    assert {m.text: m for m in await _all(db, owner, council)}[recalled.text].access_count == 1


async def test_search_filters_by_kind_and_supersede_must_be_in_scope(db):
    owner, council = await _owner(db)
    await _write(db, owner, council, "deploy with the blue green script", kind="procedural")
    await _write(db, owner, council, "deploy failed on friday", kind="episodic")
    found = await _search(db, owner, council, "deploy", kinds=["procedural"])
    assert [m.kind for _, m in found] == ["procedural"]
    other = await _write(db, owner, None, "elsewhere")
    with pytest.raises(memory.NotFound):
        await _write(db, owner, council, "x", supersedes=other.id)
    with pytest.raises(memory.ArgusError):
        await _write(db, owner, council, "x", kind="dream")


async def test_a_full_scope_first_forgets_expired_notes(db, monkeypatch):
    monkeypatch.setattr(memory, "MAX_MEMORY_PER_SCOPE", 2)
    owner, council = await _owner(db)
    await _write(db, owner, council, "keeps", now=T0)
    await _write(db, owner, council, "goes stale", expires_at=T0 + timedelta(days=1), now=T0)
    with pytest.raises(memory.MemoryFull):
        await _write(db, owner, council, "too many", now=T0)
    await _write(db, owner, council, "fits once the stale note is gone", now=T0 + timedelta(days=2))
    assert [m.text for m in await _all(db, owner, council)] == ["keeps", "fits once the stale note is gone"]


async def _runs(db, owner, n):
    async with db.sessionmaker() as s:
        runs = [Run(owner_id=owner, topic=f"t{i}") for i in range(n)]
        s.add_all(runs)
        await s.commit()
        return [r.id for r in runs]


async def test_run_episodes_are_keyed_per_run_and_pruned_oldest_first(db, monkeypatch):
    monkeypatch.setattr(memory, "MAX_EPISODES_PER_SCOPE", 2)
    owner, council = await _owner(db)
    runs = await _runs(db, owner, 3)
    for i, run in enumerate(runs):
        async with db.sessionmaker() as s:
            await record_episode(
                s,
                owner_id=owner,
                council_id=council,
                run_id=run,
                question=f"Question {i}?",
                outcome=f"# Answer {i}\n\nThe answer is {i}. More detail.",
                now=T0 + timedelta(hours=i),
            )
            await s.commit()
    rows = await _all(db, owner, council)
    assert [m.run_id for m in rows] == runs[1:]
    assert rows[-1].text == 'Run of 2026-12-01: asked "Question 2?". Outcome: Answer 2: The answer is 2.'
    assert {(m.kind, m.created_by, m.importance) for m in rows} == {("episodic", "council", 0.4)}
    async with db.sessionmaker() as s:  # recording the same run again updates its note
        await record_episode(
            s, owner_id=owner, council_id=council, run_id=runs[2], question="Q", outcome="Changed", now=T0
        )
        await s.commit()
    assert len(await _all(db, owner, council)) == 2


async def test_episodes_never_displace_notes_someone_wrote(db, monkeypatch):
    monkeypatch.setattr(memory, "MAX_MEMORY_PER_SCOPE", 2)
    owner, council = await _owner(db)
    await _write(db, owner, council, "one")
    await _write(db, owner, council, "two", kind="episodic")  # written by an agent, not automatic
    async with db.sessionmaker() as s:
        assert (
            await record_episode(
                s, owner_id=owner, council_id=council, run_id=uuid.uuid4(), question="q", outcome="o"
            )
            is None
        )
    assert [m.text for m in await _all(db, owner, council)] == ["one", "two"]


# ------------------------------------------------------------------ scratchpad (short-term)
def test_scratchpad_folds_the_oldest_notes_into_headlines_when_full():
    pad = Scratchpad(max_entries=3, max_chars=10_000)
    for i in range(5):
        pad.write(f"Finding {i}. Supporting detail {i}.")
    assert [e.id for e in pad.entries] == [3, 4, 5]
    assert pad.summary == ["Finding 0.", "Finding 1."] and pad.folded == 2
    view = pad.render()
    assert view.splitlines()[0] == "Earlier notes, folded:" and "#5 Finding 4." in view


def test_scratchpad_is_bounded_by_characters_and_its_summary_too():
    pad = Scratchpad(max_entries=100, max_chars=1_000, summary_chars=60)
    for i in range(6):
        pad.write(f"note {i} " + "x" * 290)
    assert pad.chars() <= 1_000 and len(pad.entries) == 3
    assert sum(len(s) + 3 for s in pad.summary) <= 60 and pad.dropped > 0
    assert f"(+{pad.dropped} older not shown)" in pad.render()
    big = Scratchpad(max_entries=5, max_chars=1_000)
    big.write("y" * 5_000)  # one note is cut to ENTRY_CHARS and always kept
    assert len(big.entries) == 1 and big.chars() == 1_000


def test_scratchpad_keys_entries_and_removal():
    pad = Scratchpad()
    pad.write("first plan", key="plan")
    pad.write("an open question")
    pad.write("better plan", key="plan")
    assert [(e.id, e.key, e.text) for e in pad.entries] == [
        (2, "", "an open question"),
        (1, "plan", "better plan"),
    ]
    pad.write("answered", entry=2)
    assert pad.find(entry=2).text == "answered"
    with pytest.raises(KeyError):
        pad.write("x", entry=99)
    assert pad.remove(key="plan").id == 1
    with pytest.raises(ValueError):
        pad.write("   ")
    pad.clear()
    assert not pad and pad.prompt_view() == ""
    pad.write("z" * 600)
    assert "z" * 239 + "…" in pad.prompt_view() and "z" * 240 not in pad.prompt_view()


async def test_scratchpad_tools_are_private_to_each_member(db, run_row):
    ctx, _ = make_ctx(db, run_row, {**QUIET, "memory": {"scratchpad_entries": 2}}, FakeLLM(lambda r: reply()))

    def call(member):
        return ToolCallContext(ctx, member, member, "researcher", None, "c1")

    write, read = ScratchpadWrite(), ScratchpadRead()
    assert write.is_read_only() and read.runs_in_parallel() and not write.runs_in_parallel()
    for text in ("one", "two", "three"):
        out = await write.invoke({"text": text, "key": text}, call("m1"))
    assert "folded 1" in out.content
    assert (
        await read.invoke({}, call("m1"))
    ).content == "Earlier notes, folded:\n- one: one\n#2 [two] two\n#3 [three] three"
    assert (await read.invoke({}, call("m2"))).content == "Your scratchpad is empty."
    assert (await write.invoke({"delete": True}, call("m1"))).is_error
    assert (await write.invoke({"delete": True, "entry": 7}, call("m1"))).is_error
    assert not (await write.invoke({"delete": True, "key": "two"}, call("m1"))).is_error
    assert scratchpad_for(ctx, "m1").max_entries == 2 and len(ctx.scratchpads["m1"].entries) == 1
    await write.invoke({"clear": True}, call("m1"))
    assert not ctx.scratchpads["m1"]


async def test_the_scratchpad_is_shown_to_its_agent_every_turn(db, run_row):
    prompts = []

    def script(req):
        prompts.append(req.messages[0].content)
        if len(prompts) == 1:
            return reply(
                "",
                [
                    ToolCall(
                        id="c1", name="scratchpad_write", arguments={"text": "Plan: check X", "key": "plan"}
                    )
                ],
            )
        return reply("done")

    ctx, _ = make_ctx(db, run_row, QUIET, FakeLLM(script))
    member = MemberSpec(
        id="m1",
        name="Ada",
        role="researcher",
        provider="fake",
        model="m",
        system_prompt="",
        tools=["scratchpad_*"],
    )
    runner = AgentRunner(member, ctx, ToolRegistry(knowledge_tools()), ThoughtBus(ctx, []), "brief")
    out = await runner.run_task("go")
    assert out.ok and out.text == "done"
    assert "Your scratchpad" not in prompts[0]
    assert "Your scratchpad" in prompts[1] and "#1 [plan] Plan: check X" in prompts[1]
    # A member without the scratchpad tools is not shown a pad.
    ctx.scratchpads["m2"] = ctx.scratchpads["m1"]
    other = AgentRunner(
        MemberSpec(
            id="m2", name="Ben", role="analyst", provider="fake", model="m", system_prompt="", tools=["echo"]
        ),
        ctx,
        ToolRegistry(knowledge_tools()),
        ThoughtBus(ctx, []),
        "brief",
    )
    assert "Your scratchpad" not in other._system_prompt()


def test_roles_with_working_tools_get_the_scratchpad():
    from argus.agents.roles import ROLES

    for role in ROLES.values():
        if "memory_*" in role.default_tools or "notes_*" in role.default_tools:
            assert "scratchpad_*" in role.default_tools, role.key


# ------------------------------------------------------------------ API
async def test_memory_api_kinds_filters_patch_and_supersede(client, auth):
    later = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    fact = (await client.post(MEM, headers=auth, json={"text": "VAT is 20%", "importance": 0.8})).json()
    assert (fact["kind"], fact["importance"], fact["access_count"], fact["expired"]) == (
        "semantic",
        0.8,
        0,
        False,
    )
    how = await client.post(
        MEM, headers=auth, json={"text": "File VAT quarterly", "kind": "procedural", "expires_at": later}
    )
    assert how.status_code == 201 and how.json()["expires_at"] is not None
    stale = (await client.post(MEM, headers=auth, json={"text": "VAT form due", "expires_at": past})).json()
    assert stale["expired"] is True
    newer = (
        await client.post(MEM, headers=auth, json={"text": "VAT is 21%", "supersedes": fact["id"]})
    ).json()
    assert (await client.post(MEM, headers=auth, json={"text": "x", "kind": "dream"})).status_code == 422
    assert (await client.post(MEM, headers=auth, json={"text": "x", "importance": 2})).status_code == 422

    async def listed(**params):
        r = await client.get(MEM, headers=auth, params=params)
        assert r.status_code == 200, r.text
        return [i["text"] for i in r.json()["items"]]

    assert await listed(kind="procedural") == ["File VAT quarterly"]
    assert set(await listed(kind=["procedural", "semantic"])) == {
        "File VAT quarterly",
        "VAT is 20%",
        "VAT form due",
        "VAT is 21%",
    }
    assert set(await listed(active="true")) == {"File VAT quarterly", "VAT is 21%"}
    assert await listed(scope="global", q="vat") == ["VAT is 21%", "File VAT quarterly"]  # ranked recall
    items = {i["text"]: i for i in (await client.get(MEM, headers=auth)).json()["items"]}
    assert items["VAT is 20%"]["superseded_by"] == newer["id"]
    assert items["VAT is 21%"]["access_count"] == 0  # the API browses; it does not count recalls

    r = await client.patch(
        f"{MEM}/{stale['id']}", headers=auth, json={"expires_at": None, "importance": 0.2, "kind": "episodic"}
    )
    assert r.status_code == 200 and (r.json()["expired"], r.json()["importance"], r.json()["kind"]) == (
        False,
        0.2,
        "episodic",
    )
    # Deleting the newer note makes the one it superseded current again.
    assert (await client.delete(f"{MEM}/{newer['id']}", headers=auth)).status_code == 204
    items = {i["text"]: i for i in (await client.get(MEM, headers=auth)).json()["items"]}
    assert items["VAT is 20%"]["superseded_by"] is None
    r = await client.patch(
        f"{MEM}/{fact['id']}", headers=auth, json={"current": True, "text": "VAT is 20% (checked)"}
    )
    assert r.json()["text"] == "VAT is 20% (checked)"
    assert (await client.patch(f"{MEM}/{uuid.uuid4()}", headers=auth, json={})).status_code == 404


async def test_a_completed_run_is_remembered_when_its_council_asks(client, auth, app):
    from tests.test_runs import API

    council = (
        await client.post(
            "/api/v1/councils",
            headers=auth,
            json={"name": "ep", "size": 2, "mode": "chat", "guardrails": {"memory": {"episodic": True}}},
        )
    ).json()

    async def finished(body):
        r = await client.post(API, headers=auth, json=body)
        assert r.status_code == 201, r.text
        live = app.state.runs.live.get(uuid.UUID(r.json()["id"]))
        if live is not None and live.task is not None:
            await live.task
        return (await client.get(f"{API}/{r.json()['id']}", headers=auth)).json()

    run = await finished({"topic": "Grid storage economics", "mode": "chat", "council_id": council["id"]})
    assert run["status"] == "completed", run
    items = (
        await client.get(MEM, headers=auth, params={"council_id": council["id"], "kind": "episodic"})
    ).json()["items"]
    assert len(items) == 1 and items[0]["run_id"] == run["id"]
    assert items[0]["text"].startswith("Run of ") and '"Grid storage economics"' in items[0]["text"]
    # Off by default: a run without the setting records nothing.
    plain = await finished({"topic": "Another question", "mode": "chat", "size": 2})
    assert plain["status"] == "completed"
    assert (await client.get(MEM, headers=auth, params={"scope": "global"})).json()["items"] == []


# ------------------------------------------------------------------ migration
def test_migration_0025_adds_the_columns_backfills_keys_and_round_trips(tmp_path):
    from pathlib import Path

    from alembic.config import Config

    from alembic import command

    url = f"sqlite+aiosqlite:///{tmp_path}/m.db"
    cfg = Config()  # no ini file: leave the test run's logging alone
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "0024")
    engine = sa.create_engine(f"sqlite:///{tmp_path}/m.db")
    owner = uuid.uuid4()

    def at(t):
        return t.strftime("%Y-%m-%d %H:%M:%S.%f")

    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO users (id, email, display_name, password_hash, role, is_active, totp_enabled, totp_recovery, created_at, updated_at) VALUES (:id, 'a@x.io', '', 'x', 'member', 1, 0, '[]', :t, :t)"
            ),
            {"id": owner.hex, "t": at(T0)},
        )
        rows = [  # two copies of one key (a race before 0025), one unkeyed note
            ("k", "older", T0),
            ("k", "newer", T0 + timedelta(hours=1)),
            ("", "plain", T0),
        ]
        for key, text, when in rows:
            conn.execute(
                sa.text(
                    "INSERT INTO memory_items (id, owner_id, council_id, key, text, tags, created_by, created_at, updated_at) VALUES (:id, :o, NULL, :k, :x, '[]', '', :t, :t)"
                ),
                {"id": uuid.uuid4().hex, "o": owner.hex, "k": key, "x": text, "t": at(when)},
            )
    command.upgrade(cfg, "0025")
    with engine.begin() as conn:
        got = {
            r.text: r
            for r in conn.execute(
                sa.text(
                    "SELECT text, key_scope, kind, importance, access_count, superseded_by FROM memory_items"
                )
            )
        }
    assert got["newer"].key_scope == key_scope(owner, None, "k") and got["older"].key_scope is None
    assert got["plain"].key_scope is None
    assert {(r.kind, r.importance, r.access_count, r.superseded_by) for r in got.values()} == {
        ("semantic", 0.5, 0, None)
    }
    command.downgrade(cfg, "0024")
    with engine.begin() as conn:
        cols = {c["name"] for c in sa.inspect(conn).get_columns("memory_items")}
    assert "kind" not in cols and "key_scope" not in cols and {"key", "text"} <= cols
    engine.dispose()
