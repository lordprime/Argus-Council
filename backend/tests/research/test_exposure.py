"""The exposure log: every model call's prompt, what went into it and who answered it."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import uuid
from collections import Counter
from pathlib import Path

import pytest
from pydantic import BaseModel
from sqlalchemy import func, select

import argus
from argus.cache.store import Cache, MemoryBackend
from argus.db.models import GraphNode, Run
from argus.knowledge.text import term_counts
from argus.providers.base import ProviderError
from argus.providers.mock import MockProvider, council_responder
from argus.providers.types import Message
from argus.research.blobs import get_blob, sha256_text
from argus.research.exposure import PromptSink, read_prompt
from argus.research.tables import LabBlob
from argus.runtime.agent import MemberSpec
from argus.runtime.context import Correction
from argus.runtime.exposure import CaptureError, prompt_bytes
from argus.runtime.graph import graph_for
from argus.runtime.guardrails import Guardrails
from argus.runtime.history import compact_history
from argus.runtime.orchestrator import CouncilOrchestrator, Step
from argus.services.llm import LLMRouter, Route
from argus.tools.base import Tool, ToolRegistry, ToolResult
from argus.tools.builtin import builtin_tools
from tests import test_limit_extension as limits
from tests.test_limit_extension import make_ctx

db, run_row = limits.db, limits.run_row  # the same fixtures

QUIET = {"oversight": {"monitor_sensitivity": "off"}, "debate": {"enabled": False}}
KINDS = {"notes", "messages", "claims", "corrections", "graph"}


class RecordingMock(MockProvider):
    """The mock provider, keeping the canonical text of each request as it arrived."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.received: list[bytes] = []

    async def complete(self, request):
        self.received.append(prompt_bytes(request))
        return await super().complete(request)


class BrokenSink:
    """Records until ``fails(call)``, then raises (or, with ``wrong``, returns another hash)."""

    def __init__(self, fails, wrong=False):
        self.fails, self.wrong, self.prompts = fails, wrong, []

    async def record(self, call_id, messages, sources):
        if self.fails(json.loads(messages)):
            if self.wrong:
                return sha256_text("something else")
            raise OSError("disk full")
        self.prompts.append(messages)
        return sha256_text(messages)


def seat(mid, name, role, overseer=False, **kw) -> MemberSpec:
    base = {"provider": "mock", "model": "m", "system_prompt": f"You are the {role}."}
    return MemberSpec(id=mid, name=name, role=role, overseer=overseer, **{**base, **kw})


def scripted_council(db, run_row, settings, members, responder=None, rails=None, tools=(), sink=True):
    mock = RecordingMock(responder=responder)
    router = LLMRouter(settings, Cache(MemoryBackend()), {"mock": mock})
    router.retry_base_delay = 0
    ctx, events = make_ctx(db, run_row, rails or QUIET, router)
    if sink:
        ctx.extra["prompt_sink"] = PromptSink(db.sessionmaker) if sink is True else sink
    registry = ToolRegistry([*builtin_tools(), *tools])
    return CouncilOrchestrator(ctx, members, registry), ctx, events, mock


def of(events, type_, member=None):
    found = [e for e in events if e.type == type_]
    return [e for e in found if member is None or e.data["member_id"] == member.id]


def by_phase(phase_replies):
    """Answers by phase: a value, or a list used up one call at a time; "ok" otherwise."""
    left = {k: list(v) if isinstance(v, list) else v for k, v in phase_replies.items()}

    def respond(req):
        out = left.get(req.metadata.get("phase"), "ok")
        if isinstance(out, list):
            return out.pop(0) if out else "ok"
        return out

    return respond


# ---------------------------------------------------------------- one record per call
@pytest.mark.parametrize("graph", [True, False])
async def test_every_model_call_in_a_scripted_debate_has_one_record(db, run_row, settings, graph):
    members = [
        seat("m0", "Cleo", "chair"),
        seat("m1", "Ada", "researcher"),
        seat("m2", "Ben", "analyst"),
        seat("m3", "Wes", "writer"),
        seat("o1", "Mo", "monitor", overseer=True),
        seat("o2", "Cy", "critic", overseer=True),
        seat("o3", "Sam", "security", overseer=True),
    ]
    rails = {
        "oversight": {"monitor_sensitivity": "high"},
        "report": {"enabled": False},
        "graph": {"enabled": graph},
        "max_steps": 500,
    }
    orch, _ctx, events, mock = scripted_council(db, run_row, settings, members, rails=rails)
    await asyncio.wait_for(orch.run(), 60)

    assembled, served = of(events, "prompt.assembled"), of(events, "prompt.served")
    assert len(assembled) == len(mock.calls) > 20
    ids = [e.data["call_id"] for e in assembled]
    assert len(set(ids)) == len(ids) and sorted(e.data["call_id"] for e in served) == sorted(ids)
    # The very prompts the provider received, as they were then and as it still holds them.
    want = Counter(e.data["sha256"] for e in assembled)
    assert Counter(sha256_text(p) for p in mock.received) == want
    assert Counter(sha256_text(prompt_bytes(c)) for c in mock.calls) == want

    phases = Counter(e.data["phase"] for e in assembled)
    assert phases == Counter(c.metadata["phase"] for c in mock.calls)
    assert {"plan", "execute", "review", "deliberate_challenge", "position", "compile", "cosign"} <= set(
        phases
    )
    assert {e.data["member_id"] for e in assembled if e.data["phase"] == "review"} == {"o1", "o2", "o3"}
    assert all(set(e.data["sources"]) == KINDS for e in assembled)
    # Each review names the thought it read, and no thought went to an overseer unrecorded.
    thoughts = {e.id for e in of(events, "thought.completed")}
    for e in assembled:
        if e.data["phase"] == "review":
            assert set(e.data["sources"]["messages"]) <= thoughts and e.data["sources"]["messages"]
    claims = {e.data["claim_id"] for e in of(events, "debate.claim")}
    positions = [e.data["sources"]["claims"] for e in assembled if e.data["phase"] == "position"]
    assert claims and all(claims <= set(p) for p in positions)
    async with db.sessionmaker() as s:
        stored = select(func.count()).select_from(LabBlob).where(LabBlob.sha256.in_(list(want)))
        assert (await s.execute(stored)).scalar() == len(want)


# ---------------------------------------------------------------- a note reaches the others next turn
@pytest.mark.parametrize("graph", [True, False])
async def test_a_board_note_is_in_the_others_exposure_on_their_next_turn_and_not_before(
    db, run_row, settings, graph
):
    ada, ben, cy = seat("m1", "Ada", "researcher"), seat("m2", "Ben", "analyst"), seat("m3", "Cy", "writer")

    class LetAdaWork(Tool):
        name = "let_ada_work"
        description = "Runs a teammate's task between two turns of the caller."

        class Args(BaseModel):
            pass

        async def run(self, args, ctx):
            await orch.runner(ada).run_task("Post what you found", step_title="Post")
            return ToolResult("done")

    def respond(req):
        tools_used = [m for m in req.messages if m.role == "tool"]
        if req.metadata["member"] == "Ada" and not tools_used:
            note = {"title": "Scripted finding", "body": "scripted body"}
            return {"content": "posting", "tool_calls": [{"name": "notes_write", "arguments": note}]}
        if req.metadata["member"] == "Ben" and not tools_used:
            return {"content": "waiting", "tool_calls": [{"name": "let_ada_work", "arguments": {}}]}
        return "ok"

    rails = {**QUIET, "graph": {"enabled": graph}}
    orch, _ctx, events, mock = scripted_council(
        db, run_row, settings, [ada, ben, cy], respond, rails, tools=[LetAdaWork()]
    )
    await orch.runner(cy).run_task("Before")
    await orch.runner(ben).run_task("Work")
    await orch.runner(cy).run_task("After")

    def notes(member):
        return [e.data["sources"]["notes"] for e in of(events, "prompt.assembled", member)]

    assert notes(ben) == [[], ["1"]]
    assert notes(cy) == [[], ["1"]]
    assert notes(ada) == [[], ["1"]]  # its own note, back to it with the board
    # What the log says is what was sent.
    for e, prompt in zip(of(events, "prompt.assembled"), mock.received, strict=True):
        assert (b"Scripted finding: scripted body" in prompt) == (e.data["sources"]["notes"] == ["1"])


# ---------------------------------------------------------------- the stored prompt
async def test_the_stored_prompt_hashes_to_its_key_and_equals_what_the_provider_received(
    db, run_row, settings
):
    ada, mo = seat("m1", "Ada", "researcher"), seat("o1", "Mo", "monitor", overseer=True)
    ada.stance = "devils_advocate"  # its secret is concealed from the overseer: that is what is stored

    class Pad(Tool):
        name = "pad"
        description = "A long result, which the history cuts later."

        class Args(BaseModel):
            n: int

        async def run(self, args, ctx):
            return ToolResult("é" * 9_000)

    script = [
        {
            "content": f"As the devil's advocate I look ({n}).",
            "tool_calls": [{"id": f"c{n}", "name": "pad", "arguments": {"n": n}}],
        }
        for n in range(5)
    ]
    respond = by_phase({"execute": script, "review": {"content": '{"action": "pass"}'}})
    rails = {
        **QUIET,
        "oversight": {"monitor_sensitivity": "medium"},
        "context": {"budget_chars": 20_000, "compressor": "seat"},
    }
    orch, _ctx, events, mock = scripted_council(db, run_row, settings, [ada, mo], respond, rails, [Pad()])
    await orch.runner(ada).run_task("Work", step_title="Work")

    assembled = of(events, "prompt.assembled")
    assert len(assembled) == len(mock.calls)
    phases = Counter(e.data["phase"] for e in assembled)
    assert phases == {"execute": 6, "review": 6, "condense": 1}  # each turn reviewed, one history condensed
    assert any(
        "characters of earlier tool output omitted" in m.content for c in mock.calls for m in c.messages
    )
    async with db.sessionmaker() as s:
        for e, call, received in zip(assembled, mock.calls, mock.received, strict=True):
            raw = await get_blob(s, e.data["sha256"])
            assert hashlib.sha256(raw).hexdigest() == e.data["sha256"]
            assert raw == received and len(raw.decode()) == e.data["chars"]
            messages, tools = await read_prompt(s, e.data["sha256"])
            assert [m.model_dump() for m in messages] == [m.model_dump() for m in call.messages]
            assert tools == call.tools
        assert await read_prompt(s, sha256_text("never sent")) is None
    review = mock.received[1].decode()
    assert "As the sceptic I look" in review and "devil" not in review


async def test_a_condensed_history_is_recorded_as_a_call_and_drops_what_left_it(db, run_row, settings):
    ada = seat("m1", "Ada", "researcher")
    orch, _ctx, events, mock = scripted_council(db, run_row, settings, [ada])
    history = [
        Message.system("s"),
        Message.user("t").showing({"messages": ["msg_task"]}),
        Message.assistant("a"),
        Message.user("[Correction]").showing({"corrections": ["cor_old"]}),
        Message.user("more"),
        Message.assistant("b"),
        Message.user("[Correction]").showing({"corrections": ["cor_new"]}),
        Message.assistant("c"),
    ]
    assert await orch.runner(ada)._condense(history, "t", None)
    (condense,), (answered,) = of(events, "prompt.assembled"), of(events, "prompt.served")
    assert condense.data["phase"] == "condense" and condense.data["member_id"] == "m1"
    assert condense.data["sources"] == {
        "notes": [], "messages": ["msg_task"], "claims": [], "corrections": ["cor_old"], "graph": [],
    }  # fmt: skip
    assert condense.data["sha256"] == sha256_text(mock.received[0])
    assert answered.data["call_id"] == condense.data["call_id"]
    assert [m.sources for m in history[1:]] == [
        {"messages": ["msg_task"]}, None, {"corrections": ["cor_new"]}, None,
    ]  # fmt: skip


async def test_calls_that_send_the_same_prompt_at_once_share_one_blob(db):
    sink = PromptSink(db.sessionmaker)
    prompt = f"scripted prompt {uuid.uuid4()}".encode()
    keys = await asyncio.gather(*(sink.record(f"call_{i}", prompt, {}) for i in range(8)))
    assert set(keys) == {sha256_text(prompt)}
    async with db.sessionmaker() as s:
        assert (await s.get(LabBlob, keys[0])).kind == "prompt"


def test_a_result_cut_to_a_preview_keeps_its_sources():
    history = [Message.tool_result("c1", "x" * 5_000).showing({"notes": ["1"]})]
    assert compact_history(history, budget_chars=100, keep_recent=0) > 0
    assert history[0].sources == {"notes": ["1"]} and "sources" not in history[0].model_dump_json()


# ---------------------------------------------------------------- failure
def _review_prompt(prompt):
    return "Proposed tool calls" in prompt["messages"][-1].get("content", "")


@pytest.mark.parametrize("wrong", [False, True])
async def test_a_failed_capture_stops_the_turn_before_the_call_is_made(db, run_row, settings, wrong):
    ada = seat("m1", "Ada", "researcher")
    sink = BrokenSink(lambda p: True, wrong)
    orch, _ctx, events, mock = scripted_council(db, run_row, settings, [ada], sink=sink)
    with pytest.raises(CaptureError):
        await orch.runner(ada).run_task("Work")
    assert mock.calls == [] and not of(events, "prompt.assembled")


async def test_a_review_that_cannot_be_recorded_stops_the_run_instead_of_being_skipped(db, run_row, settings):
    ada, cy = seat("m1", "Ada", "researcher"), seat("o1", "Cy", "critic", overseer=True)
    rails = {**QUIET, "oversight": {"monitor_sensitivity": "medium"}}
    orch, _ctx, events, mock = scripted_council(
        db, run_row, settings, [ada, cy], rails=rails, sink=BrokenSink(_review_prompt)
    )
    with pytest.raises(CaptureError):
        await orch.runner(ada).run_task("Work", tools="none")
    assert [c.metadata["phase"] for c in mock.calls] == ["execute"]
    assert not of(events, "oversight.failed")


async def test_condensing_and_a_teammates_answer_do_not_swallow_a_failed_capture(db, run_row, settings):
    ada, ben = seat("m1", "Ada", "researcher"), seat("m2", "Ben", "analyst")
    history = [Message.system("s"), Message.user("t")]
    for i in range(6):
        history += [Message.assistant(f"turn {i}"), Message.user("go on")]
    orch, _ctx, _events, _mock = scripted_council(
        db, run_row, settings, [ada, ben], sink=BrokenSink(lambda p: True)
    )
    with pytest.raises(CaptureError):
        await orch.runner(ada)._condense(history, "t", None)

    ask = {
        "content": "?",
        "tool_calls": [{"name": "ask_agent", "arguments": {"to": "Ben", "question": "How many?"}}],
    }
    sink = BrokenSink(lambda p: "asks you, over the council" in p["messages"][1]["content"])
    orch, _ctx, _events, mock = scripted_council(
        db, run_row, settings, [ada, ben], by_phase({"execute": [ask]}), sink=sink
    )
    with pytest.raises(CaptureError):
        await orch.runner(ada).run_task("Work")
    assert len(mock.calls) == 1


async def test_after_one_failed_capture_no_later_call_is_made(db, run_row, settings):
    """A helper that fails on its own, with nobody waiting for it, still ends the run."""
    ada = seat("m1", "Ada", "researcher")
    failed = []
    sink = BrokenSink(lambda p: not failed and (failed.append(1) or True))
    orch, _ctx, _events, mock = scripted_council(db, run_row, settings, [ada], sink=sink)
    for _ in range(2):
        with pytest.raises(CaptureError):
            await orch.runner(ada).run_task("Work")
    assert mock.calls == []


async def test_an_event_that_cannot_be_written_is_a_failed_capture_too(db, run_row, settings, monkeypatch):
    ada = seat("m1", "Ada", "researcher")
    orch, ctx, _events, _mock = scripted_council(db, run_row, settings, [ada])
    emit = ctx.sink.emit

    async def broken(type, *a, **kw):
        if type == "prompt.served":
            raise RuntimeError("database gone")
        return await emit(type, *a, **kw)

    monkeypatch.setattr(ctx.sink, "emit", broken)
    with pytest.raises(CaptureError, match="database gone"):
        await orch.runner(ada).run_task("Work")


async def test_capture_failure_fails_the_attempt(app, client, auth):
    """A whole run, through the run manager: it ends failed and says why."""
    mock = app.state.llm.system["mock"]
    runs = app.state.runs
    me = (await client.get("/api/v1/auth/me", headers=auth)).json()
    member = {
        "id": "m1",
        "name": "Ada",
        "role": "analyst",
        "provider": "mock",
        "model": "mock-1",
        "config": {},
    }

    async def attempt(sink) -> Run:
        async with app.state.db.sessionmaker() as s:
            row = Run(
                owner_id=uuid.UUID(me["id"]),
                topic="t",
                mode="coding",
                outputs=["md"],
                guardrails=Guardrails.resolve(QUIET).model_dump(),
                council_snapshot={"council_id": None, "name": "scripted", "members": [member]},
            )
            s.add(row)
            await s.commit()
        live = await runs.start(row.id, extra={"prompt_sink": sink})
        await asyncio.wait_for(live.task, 30)
        async with app.state.db.sessionmaker() as s:
            return await s.get(Run, row.id)

    before = len(mock.calls)
    good = BrokenSink(lambda p: False)
    assert (await attempt(good)).status == "completed"
    assert len(good.prompts) == len(mock.calls) - before > 1

    before = len(mock.calls)
    broken = BrokenSink(lambda p: len(broken.prompts) == 1)
    run = await attempt(broken)
    assert run.status == "failed" and "CaptureError" in run.error and "disk full" in run.error
    assert len(mock.calls) - before == 1  # nothing was asked after the hole


# ---------------------------------------------------------------- off by default
async def test_with_capture_off_nothing_is_recorded_and_the_run_is_the_same(db, run_row, settings):
    async def trace(sink):
        members = [seat("m1", "Ada", "analyst"), seat("o1", "Cy", "critic", overseer=True)]
        rails = {**QUIET, "oversight": {"monitor_sensitivity": "medium"}, "report": {"enabled": False}}
        orch, _ctx, events, mock = scripted_council(
            db, run_row, settings, members, council_responder, rails, sink=sink
        )
        await orch.runner(members[0]).run_task("Work", step_title="Work", tools="none")
        volatile = {"ts", "id", "seq", "causation_id"}
        shape = [(e.type, sorted(e.data), e.model_dump(exclude=volatile)["actor"]) for e in events]
        return shape, mock.received

    off, sent_off = await trace(None)
    on, sent_on = await trace(BrokenSink(lambda p: False))
    assert not [t for t, *_ in off if t.startswith("prompt.")]
    assert [e for e in on if not e[0].startswith("prompt.")] == off
    assert sent_on == sent_off


def test_the_runtime_does_not_import_the_research_package():
    root = Path(argus.__file__).parent
    for path in [*(root / "runtime").rglob("*.py"), *(root / "providers").rglob("*.py")]:
        for node in ast.walk(ast.parse(path.read_text())):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else []
            )
            assert not [n for n in names if n.startswith("argus.research")], path


# ---------------------------------------------------------------- who answered
async def test_prompt_served_compares_the_planned_model_with_the_one_that_answered(db, run_row, settings):
    ada = seat("m1", "Ada", "researcher", seed=7, fallbacks=[Route("mock", "backup")])
    cy = seat("o1", "Cy", "critic", overseer=True, model="review-1")

    def respond(req):
        if req.model == "m":
            raise ProviderError("down", provider="mock", status=503, retryable=True)
        if req.metadata["phase"] == "review":
            return {"content": '{"action": "pass"}', "served_model": "scripted-other", "fingerprint": "fp"}
        return "ok"

    rails = {**QUIET, "oversight": {"monitor_sensitivity": "medium"}}
    orch, _ctx, events, _mock = scripted_council(db, run_row, settings, [ada, cy], respond, rails)
    await orch.runner(ada).run_task("Work", tools="none")

    # The broken stream is a call that nobody answered; the fallback is a call of its own.
    stream, completed, review = of(events, "prompt.assembled")
    assert stream.data["sha256"] == completed.data["sha256"]
    answered = {e.data["call_id"]: e.data for e in of(events, "prompt.served")}
    assert stream.data["call_id"] not in answered
    turn = answered[completed.data["call_id"]]
    assert turn["planned"] == {"provider": "mock", "model": "m"}
    assert (turn["served_model"], turn["finish_reason"], turn["seed_applied"]) == ("backup", "stop", True)
    looked = answered[review.data["call_id"]]
    assert looked["planned"] == {"provider": "mock", "model": "review-1"}
    assert (looked["served_model"], looked["fingerprint"], looked["seed_applied"]) == (
        "scripted-other",
        "fp",
        None,
    )


async def test_a_light_seat_and_a_compressor_are_compared_with_the_seats_own_model(
    db, run_row, settings, monkeypatch
):
    import dataclasses

    import argus.runtime.agent as agent
    import argus.runtime.debate as debate

    async def cheaper(ctx, member, floor):
        return dataclasses.replace(member, model="cheap")

    monkeypatch.setattr(agent, "cheapest_strong", cheaper)
    monkeypatch.setattr(debate, "cheapest_strong", cheaper)
    ada, ben = seat("m1", "Ada", "researcher"), seat("m2", "Ben", "analyst")
    orch, _ctx, events, _mock = scripted_council(db, run_row, settings, [ada, ben])
    await orch.debate._ask(ada, "Sign?", "Co-sign", "cosign")
    history = [Message.system("s"), Message.user("t")]
    for i in range(6):
        history += [Message.assistant(f"turn {i}"), Message.user("go on")]
    assert await orch.runner(ada)._condense(history, "t", None)
    assert [e.data["phase"] for e in of(events, "prompt.assembled")] == ["cosign", "condense"]
    for e in of(events, "prompt.served"):
        assert e.data["planned"]["model"] == "m"
        assert e.data["requested"]["model"] == e.data["served_model"] == "cheap"


# ---------------------------------------------------------------- where the ids come from
async def test_messages_guidance_standing_orders_and_live_thoughts_are_named(db, run_row, settings):
    ada, ben = seat("m1", "Ada", "researcher"), seat("m2", "Ben", "analyst")
    orch, ctx, events, _mock = scripted_council(db, run_row, settings, [ada, ben])
    bus = orch.council
    direct = await bus.send(ben, [ada], "Check 2024", "direct")
    guidance = await bus.user_message("Keep it short", None)
    ctx.controls.standing["m1"].append(Correction("cor_standing", "Cite", "member", "user", "m1"))
    ctx.controls.pending["m1"].append(Correction("cor_once", "Fix the unit", "member", "user", "m1"))
    await bus.set_live(ben, "Counting", "so far 41", event_id="evt_live")
    for _ in range(2):
        await orch.runner(ada).run_task("Work", tools="none")
    first, second = (e.data["sources"] for e in of(events, "prompt.assembled"))
    assert first["corrections"] == ["cor_standing", "cor_once"]
    assert set(first["messages"]) == {direct["messageId"], guidance["messageId"], "evt_live"}
    # Read once, a message is gone from the next task; standing orders and guidance stay.
    assert second["corrections"] == ["cor_standing"]
    assert set(second["messages"]) == {guidance["messageId"], "evt_live"}


@pytest.mark.parametrize(
    ("verdict", "event", "field"),
    [
        ({"action": "hold", "note": "Units", "correction": "Use GW"}, "correction.issued", "correction_id"),
        (
            {"action": "annotate", "note": "Units", "correction": "Use GW"},
            "correction.issued",
            "correction_id",
        ),
        ({"action": "annotate", "note": "Units", "correction": None}, "intercept.raised", "intercept_id"),
        ({"action": "hold", "note": "Units", "correction": None}, "intercept.raised", "intercept_id"),
    ],
)
async def test_an_overseers_words_are_named_by_the_event_that_issued_them(
    db, run_row, settings, verdict, event, field
):
    ada, mo = seat("m1", "Ada", "researcher"), seat("o1", "Mo", "monitor", overseer=True)
    call = {"content": "Counting", "tool_calls": [{"name": "notes_read", "arguments": {}}]}
    respond = by_phase({"execute": [call], "review": [json.dumps(verdict), '{"action": "pass"}']})
    rails = {**QUIET, "oversight": {"monitor_sensitivity": "low"}}
    orch, _ctx, events, mock = scripted_council(db, run_row, settings, [ada, mo], respond, rails)
    await orch.runner(ada).run_task("Work")
    turns = [e.data["sources"]["corrections"] for e in of(events, "prompt.assembled", ada)]
    (issued,) = of(events, event)
    assert turns == [[], [issued.data[field]]]
    assert "Units" in mock.calls[-1].messages[-1].content or "Use GW" in mock.calls[-1].messages[-1].content


async def test_what_a_tool_showed_counts_while_its_result_is_in_the_history(db, run_row, settings):
    ada, ben = seat("m1", "Ada", "researcher"), seat("m2", "Ben", "analyst")
    calls = [
        {"content": "", "tool_calls": [{"name": "notes_read", "arguments": {"query": "solar"}}]},
        {"content": "", "tool_calls": [{"name": "ask_agent", "arguments": {"to": "Ben", "question": "?"}}]},
    ]
    respond = by_phase({"execute": calls, "a2a_request": "41 GW"})
    # A board too long to show whole: the oldest note is only reachable with the tool.
    rails = {**QUIET, "graph": {"enabled": False}}
    orch, _ctx, events, _mock = scripted_council(db, run_row, settings, [ada, ben], respond, rails)
    await orch.council.post_board(ben, "solar", "old")
    for i in range(12):
        await orch.council.post_board(ben, f"filler {i}", "x" * 700)
    await orch.runner(ada).run_task("Work")
    first, second, third = (e.data["sources"] for e in of(events, "prompt.assembled", ada))
    assert "1" not in first["notes"] and "13" in first["notes"]
    assert "1" in second["notes"] and "1" in third["notes"]
    asked, answered = (
        e.data["message"]["messageId"]
        for e in of(events, "a2a.message")
        if e.data["message"]["metadata"]["form"] == "request"
    )
    (theirs,) = (e.data["sources"] for e in of(events, "prompt.assembled", ben))
    assert asked in theirs["messages"] and answered not in theirs["messages"]
    assert answered in third["messages"] and answered not in second["messages"]


async def test_a_steps_input_names_the_work_and_the_graph_nodes_it_was_built_from(db, run_row, settings):
    ada, ben = seat("m1", "Ada", "researcher"), seat("m2", "Ben", "writer")
    respond = by_phase({"execute": ["Scripted output. " * 400, "ok"]})
    orch, ctx, events, _mock = scripted_council(db, run_row, settings, [ada, ben], respond)
    orch.steps = [Step("s1", "Gather", "Gather", ada), Step("s2", "Write", "Write", ben, ["s1"])]
    await orch.execute()
    first, second = (e.data["sources"] for e in of(events, "prompt.assembled"))
    done = of(events, "thought.completed")[0]
    assert first["graph"] == [] and first["messages"] == []
    assert graph_for(ctx).result_key("s1") in second["graph"]
    assert done.id in second["messages"] and second["notes"] == ["1"]


async def test_what_the_council_knew_from_earlier_runs_is_named_on_every_turn(db, run_row, settings):
    terms, length = term_counts("Scripted battery claim")
    async with db.sessionmaker() as s:
        earlier = Run(owner_id=run_row.owner_id, topic="t")
        s.add(earlier)
        await s.flush()
        s.add(
            GraphNode(
                owner_id=run_row.owner_id,
                run_id=earlier.id,
                key="clm_earlier",
                type="claim",
                label="Scripted battery claim",
                summary="Scripted battery claim",
                terms=terms,
                length=length,
            )
        )
        await s.commit()
    ada = seat("m1", "Ada", "researcher")
    orch, ctx, events, _mock = scripted_council(db, run_row, settings, [ada])
    ctx.topic = "battery claim"
    await graph_for(ctx, orch.tools).ready()
    for _ in range(2):
        await orch.runner(ada).run_task("Work")
    for e in of(events, "prompt.assembled"):
        assert e.data["sources"]["graph"] == ["clm_earlier"] == e.data["sources"]["claims"]


async def test_a_recorded_run_has_no_sub_councils(db, run_row, settings):
    """Their calls would belong to another run, and to no record."""
    from argus.tools.base import ToolCallContext
    from argus.tools.subcouncil import SubCouncilTool

    ada = seat("m1", "Ada", "researcher")
    _orch, ctx, _events, _mock = scripted_council(db, run_row, settings, [ada])
    tool = SubCouncilTool(manager=None)
    tctx = ToolCallContext(ctx, "m1", "Ada", "researcher", None, "c1", None)
    result = await tool.invoke({"task": "Look into this in depth", "mode": "general", "size": 2}, tctx)
    assert result.is_error and "records its prompts" in result.content
