"""Lab runs live beside the user's runs without touching them (H6, H8): who may recover, stop or
delete them, where they do not show up, and the seeded pick of the devil's advocate."""

from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from argus.core.errors import Conflict
from argus.db.models import (
    AgentPerformance,
    GraphNode,
    KnowledgeBase,
    MemoryItem,
    Notification,
    PerformanceOutcome,
    Run,
    RunEvent,
)
from argus.evaluation import METRICS_VERSION, aggregate
from argus.evaluation.recorder import record_run
from argus.providers.types import CompletionResponse, ToolCall
from argus.runtime import debate
from argus.runtime.events import MemoryBroker
from argus.runtime.manager import RESTART_REASON, RunManager
from argus.runtime.resume import inherited_board
from argus.runtime.seeds import seeded_index
from argus.services.model_catalog import measured_adjustments
from argus.services.retention import apply_retention
from argus.tools.knowledge import MemorySearch, MemoryWrite, _scope
from tests import test_limit_extension as limits
from tests.test_debate import _council, _member
from tests.test_limit_extension import reply
from tests.test_runs import install as install_provider
from tests.test_runs import wait_status

db, run_row = limits.db, limits.run_row  # the same fixtures

API = "/api/v1/runs"
OLD = datetime.now(UTC) - timedelta(days=400)


@pytest.fixture
async def owner(client, auth) -> uuid.UUID:
    return uuid.UUID((await client.get("/api/v1/auth/me", headers=auth)).json()["id"])


def install(app, responder=None) -> None:
    done = CompletionResponse(provider="fake", model="fake-1", content="done")
    install_provider(app, "fake", responder or (lambda req: done))


def _worker(app) -> RunManager:
    return RunManager(
        app.state.settings,
        app.state.db.sessionmaker,
        app.state.broker,
        app.state.llm,
        webhooks=app.state.webhooks,
        executor="lab-worker",
    )


async def _add(app, *rows):
    async with app.state.db.sessionmaker() as s:
        s.add_all(rows)
        await s.commit()
    return rows


def _lab(owner: uuid.UUID, **kw) -> Run:
    return Run(owner_id=owner, kind="lab", executor="lab-worker", **{"topic": "lab trial", **kw})


async def _get(app, rid: uuid.UUID) -> Run:
    async with app.state.db.sessionmaker() as s:
        return await s.get(Run, rid)


async def _count(app, model, *where) -> int:
    async with app.state.db.sessionmaker() as s:
        return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


# ---------------------------------------------------------------- the seeded advocate
async def test_same_seed_same_advocate_twenty_times(db, run_row):
    by_seed: dict[int, set[str]] = {}
    for seed in range(12):
        for _ in range(20):
            # New ids every time, as every trial has a new council: the seat is what stays.
            members = [_member("m0", "Cleo", "chair")] + [
                _member(uuid.uuid4().hex, n, "researcher") for n in ("Ada", "Ben", "Dee")
            ]
            orch, ctx, *_ = _council(db, run_row, lambda req: reply("ok"), members=members)
            ctx.seed = seed
            by_seed.setdefault(seed, set()).add((await orch.debate.seat_devils_advocate()).name)
    assert all(len(names) == 1 for names in by_seed.values())
    assert set.union(*by_seed.values()) == {"Ada", "Ben", "Dee"}  # and the seed does choose


async def test_no_seed_keeps_system_randomness(db, run_row, monkeypatch):
    asked = []

    class System:
        def choice(self, pool):
            asked.append(len(pool))
            return pool[-1]

    monkeypatch.setattr(debate.secrets, "SystemRandom", System)
    orch, ctx, *_ = _council(db, run_row, lambda req: reply("ok"))
    assert ctx.seed is None
    await orch.debate.seat_devils_advocate()
    assert asked == [2]
    orch, ctx, *_ = _council(db, run_row, lambda req: reply("ok"))
    ctx.seed = 7
    await orch.debate.seat_devils_advocate()
    assert asked == [2]


def test_seeded_pick_is_fixed_for_good():
    """The pick goes into the record, so a new Python or library version may not change it."""
    assert [seeded_index(s, "advocate", 5) for s in (0, 1, 2, 20270104, 2**63 - 1)] == PICKS


PICKS = [3, 2, 2, 4, 0]


async def test_a_run_takes_its_seed_and_kind_from_its_row(app, client, auth, owner):
    install(app)
    worker = _worker(app)
    (run,) = await _add(app, _lab(owner, seed=99, council_snapshot=_snapshot()))
    live = await worker.start(run.id)
    try:
        assert (live.ctx.seed, live.ctx.kind) == (99, "lab")
    finally:
        await worker.shutdown()


# ---------------------------------------------------------------- recovery
async def _two_running(app, owner):
    user = Run(owner_id=owner, topic="mine", status="running")
    lab = _lab(owner, status="running")
    await _add(app, user, lab)
    child = _lab(owner, status="running", parent_run_id=lab.id)
    await _add(app, child)
    return user, lab, child


async def test_api_restart_leaves_worker_runs_running(app, client, owner):
    user, lab, child = await _two_running(app, owner)
    await app.state.runs.recover()
    failed = await _get(app, user.id)
    assert (failed.status, failed.error) == ("failed", RESTART_REASON)
    assert (await _get(app, lab.id)).status == "running"
    assert (await _get(app, child.id)).status == "running"
    assert await _count(app, RunEvent, RunEvent.run_id.in_([lab.id, child.id])) == 0


async def test_worker_restart_leaves_api_runs_running(app, client, owner):
    user, lab, child = await _two_running(app, owner)
    await _worker(app).recover()
    assert (await _get(app, user.id)).status == "running"
    for rid in (lab.id, child.id):
        row = await _get(app, rid)
        assert (row.status, row.error) == ("failed", RESTART_REASON)


async def test_a_sub_council_of_a_lab_run_is_a_lab_run(app, client, owner):
    called = []

    def script(req):
        if any(t.name == "subcouncil" for t in req.tools) and not called:
            called.append(1)
            call = ToolCall(id="c1", name="subcouncil", arguments={"task": "Count to three", "size": 2})
            return CompletionResponse(
                provider="fake", model="fake-1", tool_calls=[call], finish_reason="tool_calls"
            )
        return CompletionResponse(provider="fake", model="fake-1", content="done")

    install(app, script)
    worker = _worker(app)
    rails = {"debate": {"enabled": False}, "max_subcouncil_depth": 1, "approval_required": []}
    ids = []
    for _ in range(2):
        called.clear()
        (run,) = await _add(
            app, _lab(owner, seed=5, guardrails=rails, council_snapshot=_snapshot(tools=["subcouncil"]))
        )
        await worker.start(run.id)
        await worker.wait(run.id, 20)
        ids.append(run.id)
    async with app.state.db.sessionmaker() as s:
        children = (await s.execute(select(Run).where(Run.parent_run_id.in_(ids)))).scalars().all()
    assert len(children) == 2
    assert {(c.kind, c.executor) for c in children} == {("lab", "lab-worker")}
    # Its own randomness follows from the parent's seed and the task, whatever the order of the calls.
    assert children[0].seed == children[1].seed not in (None, 5)


# ---------------------------------------------------------------- commands in the wrong process
async def test_commands_for_a_worker_run_are_refused_by_the_api(app, client, auth, owner):
    user, lab, _child = await _two_running(app, owner)
    kb = KnowledgeBase(owner_id=owner, name="kb")
    await _add(app, kb)
    base = f"{API}/{lab.id}"
    calls = [
        ("post", f"{base}/cancel", {}),
        ("post", f"{base}/pause", {}),
        ("post", f"{base}/resume", {}),
        ("post", f"{base}/interventions", {"kind": "halt_all"}),
        ("post", f"{base}/a2a", {"message": {"parts": [{"kind": "text", "text": "hi"}]}}),
        ("post", f"{base}/approvals/a1", {"decision": "approve"}),
        ("post", f"{base}/auto-mode", {"tools": True}),
        ("post", f"{base}/budget", {"add_usd": 1}),
        ("post", f"{base}/knowledge", {"knowledge_base_ids": [str(kb.id)]}),
        ("post", f"{base}/continue", {}),
        ("post", f"{base}/trash", {}),
    ]
    for method, url, body in calls:
        r = await getattr(client, method)(url, json=body, headers=auth)
        assert r.status_code == 409, (url, r.status_code, r.text)
        assert "Lab" in r.json()["error"]["message"], (url, r.text)
    row = await _get(app, lab.id)
    assert (row.status, row.trashed_at, row.knowledge_base_ids) == ("running", None, [])
    # The same commands on the API's own dead run answer as before.
    r = await client.post(f"{API}/{user.id}/pause", headers=auth)
    assert (r.status_code, r.json()["error"]["message"]) == (409, "Run is not active")


async def test_cancel_never_marks_another_executors_run(app, client, owner):
    user, lab, child = await _two_running(app, owner)
    queued = _lab(owner, status="queued")
    done = _lab(owner, status="completed")
    await _add(app, queued, done)
    for run in (lab, child, queued):
        with pytest.raises(Conflict, match="Lab"):
            await app.state.runs.cancel(run.id)
        assert (await _get(app, run.id)).status == run.status
    await app.state.runs.cancel(done.id)  # finished: nothing to do, as for any run
    await app.state.runs.cancel(user.id)
    assert (await _get(app, user.id)).status == "cancelled"
    await _worker(app).cancel(lab.id)  # the process that drives it may
    assert (await _get(app, lab.id)).status == "cancelled"


async def test_only_its_own_executor_starts_a_run(app, client, owner):
    (run,) = await _add(app, _lab(owner, council_snapshot=_snapshot()))
    with pytest.raises(Conflict, match="Lab"):
        await app.state.runs.start(run.id)
    assert (await _get(app, run.id)).status == "queued"


async def test_account_deletion_is_not_held_up_by_a_worker_run(app, client, owner):
    from tests.conftest import register_and_login

    member = await register_and_login(client, "leaver@example.com")
    uid = uuid.UUID((await client.get("/api/v1/auth/me", headers=member)).json()["id"])
    (run,) = await _add(app, _lab(uid, status="running"))
    r = await client.request(
        "DELETE", "/api/v1/me", json={"password": "correct horse battery staple"}, headers=member
    )
    assert r.status_code == 204, r.text
    assert await _get(app, run.id) is None


# ---------------------------------------------------------------- where lab runs do not show up
async def test_lab_runs_are_absent_from_every_run_list_but_open_by_id(app, client, auth, owner):
    lab = _lab(owner, status="completed", result="42")
    gone = _lab(owner, status="completed", trashed_at=OLD)
    mine = Run(owner_id=owner, topic="mine", status="completed")
    await _add(app, lab, gone, mine)
    for view in ("active", "archived", "all", "trash"):
        listed = (await client.get(API, params={"view": view}, headers=auth)).json()
        assert {r["topic"] for r in listed} <= {"mine"}, view
    r = await client.get(f"{API}/{lab.id}", headers=auth)
    assert r.status_code == 200 and r.json()["result"] == "42" and r.json()["kind"] == "lab"
    assert (await client.get(f"{API}/{lab.id}/snapshot", headers=auth)).status_code == 200
    assert (await client.post(f"{API}/trash/empty", headers=auth)).json() == {"deleted": 0}
    assert await _get(app, gone.id) is not None

    async def tool(name, args):
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        }
        return (await client.post("/mcp", json=body, headers=auth)).json()["result"]

    assert [x["topic"] for x in (await tool("list_runs", {}))["structuredContent"]["runs"]] == ["mine"]
    assert (await tool("get_run", {"run_id": str(lab.id)}))["structuredContent"]["result"] == "42"


async def test_lab_runs_are_absent_from_insights(app, client, auth, owner):
    lab = _lab(owner, status="failed", error="boom", usage={"usd": 5.0, "llm_calls": 3})
    before = _lab(
        owner, status="failed", usage={"usd": 5.0}, created_at=datetime.now(UTC) - timedelta(days=45)
    )
    await _add(app, lab, before, Run(owner_id=owner, topic="mine", status="completed", usage={"usd": 1.0}))
    thought = {"data": {"provider": "p", "model": "m", "cost_usd": 5.0}}
    await _add(
        app,
        RunEvent(
            run_id=lab.id,
            seq=1,
            event_id="e1",
            type="thought.completed",
            ts=datetime.now(UTC),
            payload=thought,
        ),
    )
    body = (await client.get("/api/v1/insights?days=30", headers=auth)).json()
    text = str(body)
    assert "boom" not in text and "p/m" not in text
    assert body["runs_by_status"] == {"completed": 1}
    assert "5.0" not in text


def _seat(run: Run, model: str, answered: int) -> AgentPerformance:
    return AgentPerformance(
        run_id=run.id,
        owner_id=run.owner_id,
        run_at=datetime.now(UTC),
        mode="general",
        metrics_version=METRICS_VERSION,
        run_status="completed",
        member_id=uuid.uuid4().hex,
        provider="p",
        model=model,
        counts={"tasks": 10, "tasks_ok": answered, "thoughts": 10},
    )


async def test_lab_runs_leave_no_performance_records(app, client, auth, owner):
    lab = _lab(owner, status="completed", council_snapshot=_snapshot())
    mine = Run(owner_id=owner, topic="mine", status="completed", council_snapshot=_snapshot())
    await _add(app, lab, mine)
    assert await record_run(app.state.db.sessionmaker, lab.id) == 0
    assert await record_run(app.state.db.sessionmaker, mine.id) == 2
    assert await _count(app, AgentPerformance, AgentPerformance.run_id == lab.id) == 0
    r = await client.post(f"/api/v1/performance/runs/{lab.id}/recompute", headers=auth)
    assert r.status_code == 409, r.text


async def test_lab_records_never_reach_aggregates_or_model_choice(app, client, auth, owner):
    """Even with rows in the table (a restore from an older copy), nothing reads a lab run's."""
    lab, mine = _lab(owner, status="completed"), Run(owner_id=owner, topic="mine", status="completed")
    await _add(app, lab, mine)
    await _add(
        app,
        *[_seat(lab, "lab-model", 0) for _ in range(30)],
        *[_seat(mine, "my-model", 10) for _ in range(30)],
    )
    await _add(
        app,
        PerformanceOutcome(
            run_id=lab.id, owner_id=owner, run_at=datetime.now(UTC), mode="general",
            metrics_version=METRICS_VERSION, kind="challenge", source_key="h", a_member_id="a",
            b_member_id="b", result=1.0,
        ),
    )  # fmt: skip
    since = datetime.now(UTC) - timedelta(days=1)
    async with app.state.db.sessionmaker() as s:
        records, _ = await aggregate.load_records(s, owner, group_by="model", since=since)
        assert {r.key for r in records} == {"p/my-model"}
        assert (await aggregate.load_outcomes(s, owner, since=since))[0] == []
        assert "p/lab-model" not in await measured_adjustments(s, owner)


async def test_boards_are_inherited_between_runs_of_the_same_kind_only(app, client, owner):
    async def board(run: Run, text: str) -> None:
        note = {"id": 1, "author": "Ada", "title": text, "text": text}
        payload = {"type": "board.note", "data": {"note": note}}
        await _add(
            app,
            RunEvent(
                run_id=run.id, seq=1, event_id=uuid.uuid4().hex, type="board.note", ts=OLD, payload=payload
            ),
        )

    earlier = Run(owner_id=owner, topic="mine", status="completed", created_at=OLD)
    lab = _lab(owner, status="completed", created_at=OLD + timedelta(days=1))
    await _add(app, earlier, lab)
    await board(earlier, "from the user's run")
    await board(lab, "from the lab")
    new, trial = Run(owner_id=owner, topic="new"), _lab(owner)
    await _add(app, new, trial)
    sm = app.state.db.sessionmaker
    from_run, notes = await inherited_board(sm, owner, None, new.id)
    assert from_run == earlier.id and "user's run" in str(notes)
    # A trial without a council shares nothing with the owner's other council-less runs.
    assert await inherited_board(sm, owner, None, trial.id) == (None, [])


async def test_graph_knowledge_does_not_cross_between_lab_and_user_runs(app, client, owner):
    from argus.runtime.context import RunContext
    from argus.runtime.events import EventSink
    from argus.runtime.graph import CouncilGraph
    from argus.runtime.guardrails import GuardrailEngine, Guardrails

    mine, lab = Run(owner_id=owner, topic="mine"), _lab(owner)
    new, trial = Run(owner_id=owner, topic="new"), _lab(owner)
    await _add(app, mine, lab, new, trial)
    await _add(
        app,
        GraphNode(owner_id=owner, run_id=mine.id, key="clm_user", type="claim"),
        GraphNode(owner_id=owner, run_id=lab.id, key="clm_lab", type="claim"),
        GraphNode(owner_id=owner, run_id=None, key="clm_old", type="claim"),
    )

    async def prior(run: Run) -> set[str]:
        ctx = RunContext(
            run_id=run.id, owner_id=owner, topic="t", description="", mode="general", outputs=[],
            sink=EventSink(run.id, None, app.state.db.sessionmaker, MemoryBroker()),
            engine=GuardrailEngine(Guardrails()), llm=None, sessionmaker=app.state.db.sessionmaker,
            kind=run.kind,
        )  # fmt: skip
        graph = CouncilGraph(ctx)
        await graph.ready()
        return set(graph.nodes)

    assert await prior(new) == {"clm_user", "clm_old"}
    assert await prior(trial) == set()


async def test_a_finished_lab_run_notifies_nobody_and_leaves_nothing_behind(app, client, auth, owner):
    install(app)
    sent: list[str] = []
    app.state.webhooks.emit = lambda owner, event, data: sent.append(event)
    rails = {"debate": {"enabled": False}, "memory": {"episodic": True}}
    worker = _worker(app)
    lab = _lab(owner, guardrails=rails, council_snapshot=_snapshot())
    await _add(app, lab)
    await worker.start(lab.id)
    await worker.wait(lab.id, 20)
    assert (await _get(app, lab.id)).status == "completed"
    broken = _lab(owner, status="running")
    await _add(app, broken)
    await worker.recover()
    await app.state.webhooks.drain()
    assert sent == []
    for model in (Notification, MemoryItem, AgentPerformance):
        assert await _count(app, model) == 0, model.__tablename__
    # The same council as a user run does all three.
    r = await client.post(
        API,
        headers=auth,
        json={"topic": "t", "provider": "fake", "model": "fake-1", "size": 2, "guardrails": rails},
    )
    assert r.status_code == 201, r.text
    await wait_status(client, auth, r.json()["id"], {"completed"})
    await app.state.webhooks.drain()
    assert "run.completed" in sent
    for model in (Notification, MemoryItem, AgentPerformance):
        assert await _count(app, model) > 0, model.__tablename__


async def test_a_lab_run_sees_none_of_the_owners_shared_knowledge_and_captures_no_pages(app, client, owner):
    from argus.knowledge.service import ingest_text
    from argus.tools.browser import Browse
    from argus.tools.web import WebFetch

    (kb,) = await _add(app, KnowledgeBase(owner_id=owner, name="mine"))
    async with app.state.db.sessionmaker() as s:
        await ingest_text(s, await s.get(KnowledgeBase, kb.id), title="n", text="solar capacity")
        await s.commit()
    user, lab = Run(owner_id=owner, topic="u"), _lab(owner)
    await _add(app, user, lab)
    assert [k["name"] for k in await app.state.runs._shared_knowledge(user)] == ["mine"]
    assert await app.state.runs._shared_knowledge(lab) == []
    for run, pages in ((lab, 0), (user, 1)):
        ctx = SimpleNamespace(
            run=SimpleNamespace(
                kind=run.kind, run_id=run.id, owner_id=owner, sessionmaker=app.state.db.sessionmaker
            )
        )
        for tool in (WebFetch(capture=True), Browse(SimpleNamespace())):
            await tool._capture(ctx, "https://example.com/a", "A", "solar capacity in 2024 " * 20)
        assert await _count(app, KnowledgeBase, KnowledgeBase.kind == "library") == pages


async def test_lab_tools_reach_neither_the_owners_memory_nor_unlinked_knowledge(app, client, owner):
    linked, _other = await _add(
        app, KnowledgeBase(owner_id=owner, name="linked"), KnowledgeBase(owner_id=owner, name="other")
    )
    await _add(app, MemoryItem(owner_id=owner, text="the owner's own note about solar"))
    user = Run(owner_id=owner, topic="u", knowledge_base_ids=[str(linked.id)])
    lab = _lab(owner, knowledge_base_ids=[str(linked.id)])
    await _add(app, user, lab)

    def ctx(run: Run):
        fake = SimpleNamespace(
            kind=run.kind, run_id=run.id, owner_id=owner, sessionmaker=app.state.db.sessionmaker, extra={}
        )
        return SimpleNamespace(run=fake, member_name="Ada", role="analyst")

    assert set((await _scope(ctx(user)))["kbs"]) == {"linked", "other"}
    assert set((await _scope(ctx(lab)))["kbs"]) == {"linked"}
    find, write = MemorySearch(), MemoryWrite()
    assert "solar" in (await find.run(find.Args(query="solar"), ctx(user))).content
    for tool, args in ((find, find.Args(query="solar")), (write, write.Args(text="from the lab"))):
        assert "no long-term memory" in (await tool.run(args, ctx(lab))).content
    assert await _count(app, MemoryItem) == 1


# ---------------------------------------------------------------- retention
async def test_retention_never_deletes_a_lab_run(app, client, owner, settings):
    root = app.state.runs.blob_root

    async def finished(make, **kw) -> Run:
        run = make(status="completed", finished_at=OLD, **kw)
        await _add(app, run)
        await _add(
            app, RunEvent(run_id=run.id, seq=1, event_id=uuid.uuid4().hex, type="x", ts=OLD, payload={})
        )
        (root / str(run.id)).mkdir(parents=True)
        (root / str(run.id) / "blob").write_bytes(b"x")
        os.utime(root / str(run.id), (time.time() - 90_000,) * 2)
        return run

    def user(**kw) -> Run:
        return Run(owner_id=owner, topic="mine", **kw)

    lab = await finished(lambda **kw: _lab(owner, **kw))
    child = await finished(lambda **kw: _lab(owner, **kw), parent_run_id=lab.id)
    trashed = await finished(lambda **kw: _lab(owner, **kw), trashed_at=OLD)
    old = await finished(user)
    old_trash = await finished(user, trashed_at=OLD)
    policy = settings.model_copy(
        update={"retention_run_days": 30, "retention_event_days": 7, "retention_trash_days": 7}
    )
    sm = app.state.db.sessionmaker
    dry = await apply_retention(sm, policy, dry_run=True)
    assert (dry.runs, dry.run_events) == (2, 2)
    events_only = policy.model_copy(update={"retention_run_days": 0, "retention_trash_days": 0})
    assert (await apply_retention(sm, events_only)).run_events == 2
    assert (await apply_retention(sm, policy)).runs == 2
    for run in (lab, child, trashed):
        assert await _get(app, run.id) is not None
        assert await _count(app, RunEvent, RunEvent.run_id == run.id) == 1
        assert (root / str(run.id) / "blob").is_file()
    for run in (old, old_trash):
        assert await _get(app, run.id) is None and not (root / str(run.id)).exists()


async def test_the_account_export_includes_lab_runs(app, client, auth, owner):
    import io
    import zipfile

    (run,) = await _add(app, _lab(owner, status="completed", seed=11))
    r = await client.post("/api/v1/me/export", headers=auth)
    body = zipfile.ZipFile(io.BytesIO(r.content)).read(f"runs/{run.id}/run.json")
    assert b'"seed": 11' in body and b'"kind": "lab"' in body


def _snapshot(tools: list[str] | None = None) -> dict:
    return {
        "council_id": None,
        "name": "trial",
        "members": [
            {
                "id": f"m{i}", "name": name, "role": role, "provider": "fake", "model": "fake-1",
                "system_prompt": "You work.", "temperature": None, "position": i, "enabled": True,
                "config": {"tools": tools or [], "overseer": False},
            }
            for i, (name, role) in enumerate([("Cleo", "chair"), ("Ada", "researcher")])
        ],
    }  # fmt: skip
