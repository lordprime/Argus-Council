"""Runtime defects found in the reliability audit: corrections reach the piece of work they are
for, a broken or cancelled stream is still charged, secret-stance concealment stays linear,
earlier runs' graph bodies load lazily, and failures show on the run's timeline."""

from __future__ import annotations

import asyncio
import dataclasses
import random

import pytest
from sqlalchemy import select

from argus.db.models import GraphNode
from argus.providers.base import ProviderError
from argus.providers.pricing import estimate_cost
from argus.providers.types import Message, StreamEvent, Usage
from argus.runner.process import redact
from argus.runtime.agent import _ReasoningStream
from argus.runtime.context import Correction
from argus.runtime.council_bus import conceal
from argus.runtime.events import EventSink
from argus.runtime.history import compact_history, condense_split
from argus.runtime.oversight import OverseerAgent, Thought, ThoughtBus
from tests.test_debate import _council, _member, _of
from tests.test_limit_extension import FakeLLM, reply
from tests.test_runtime_core import db, run_row  # noqa: F401  (fixtures)


# ---------------------------------------------------------------- 1. corrections per piece of work
def _corr(text: str, seat: str | None = None) -> Correction:
    return Correction(f"cor_{text}", text, "thought", "user", target_member_id="m1", seat=seat)


def test_each_correction_is_taken_once_by_the_work_it_is_for(db, run_row):  # noqa: F811
    _, ctx, *_ = _council(db, run_row, lambda req: reply("ok"))
    queue = ctx.controls.pending["m1"]
    queue += [_corr("anyone"), _corr("step-a", "m1#a"), _corr("answer", "m1-a2a-x")]
    # Another of the member's steps takes only what is addressed to the member as a whole.
    assert [c.text for c in ctx.corrections_for("m1", "m1#b")[0]] == ["anyone"]
    # An answer task never takes the member's unaddressed corrections, only its own.
    assert [c.text for c in ctx.corrections_for("m1", "m1-a2a-x", shared=False)[0]] == ["answer"]
    assert [c.text for c in ctx.corrections_for("m1", "m1#a")[0]] == ["step-a"]
    assert ctx.corrections_for("m1", "m1#a")[0] == [] and "m1" not in ctx.controls.pending
    # Without a seat (the old call), everything queued is taken.
    ctx.controls.pending["m1"] += [_corr("x", "m1#a"), _corr("y")]
    assert [c.text for c in ctx.corrections_for("m1")[0]] == ["x", "y"]


async def test_concurrent_seats_of_one_member_get_their_own_corrections_and_notes(db, run_row):  # noqa: F811
    orch, ctx, _, _, m = _council(db, run_row, lambda req: reply("ok"))
    ada = m["Ada"]
    step, answer = orch.runner(ada), orch.runner(ada, seat=f"{ada.id}-a2a-q1")
    ctx.controls.pending[ada.id] += [_corr("for the answer", answer.delivery), _corr("for Ada")]
    orch.bus.notes[ada.id] += [(answer.delivery, "Mo", "answer note"), (step.delivery, "Mo", "step note")]
    step_msgs: list[Message] = []
    answer_msgs: list[Message] = []
    step._apply_corrections(step_msgs)
    answer._apply_corrections(answer_msgs)
    assert [x.content for x in step_msgs] == ["[Correction from user] for Ada", "[Note from Mo] step note"]
    assert [x.content for x in answer_msgs] == [
        "[Correction from user] for the answer",
        "[Note from Mo] answer note",
    ]
    step._apply_corrections(step_msgs)
    answer._apply_corrections(answer_msgs)
    assert len(step_msgs) == 2 and len(answer_msgs) == 2  # exactly once


async def test_a_thought_correction_follows_the_thought_and_falls_back_when_its_work_ends(db, run_row):  # noqa: F811
    orch, ctx, _, llm, m = _council(db, run_row, lambda req: reply("done"))
    ada = m["Ada"]
    answer = orch.runner(ada, seat=f"{ada.id}-a2a-q2")
    ctx.open_seat(answer.delivery)
    ctx.note_thought("th_1", ada.id, answer.delivery)
    assert ctx.seat_of(ada.id, "th_1") == answer.delivery
    assert ctx.seat_of(m["Ben"].id, "th_1") is None  # another member's thought
    ctx.controls.pending[ada.id].append(_corr("fix the units", answer.delivery))
    await answer.run_task("Answer Ben", step_title="Answer", phase="a2a_ask")
    assert any("fix the units" in x.content for x in llm.requests[-1].messages)  # the answer took it
    assert ctx.seat_of(ada.id, "th_1") is None  # its work is done: later corrections go to Ada
    # What is still addressed to a piece of work when it ends goes to the member's own work.
    ctx.controls.pending[ada.id].append(_corr("late", "m1-a2a-gone"))
    ctx.release_corrections(ada.id, "m1-a2a-gone")
    own: list[Message] = []
    orch.runner(ada)._apply_corrections(own)
    assert [x.content for x in own] == ["[Correction from user] late"]


async def test_overseer_annotations_are_addressed_to_the_thinking_work(db, run_row):  # noqa: F811
    orch, _ctx, _, _, m = _council(db, run_row, lambda req: reply("ok"))
    runner = orch.runner(m["Ada"])
    bus: ThoughtBus = orch.bus

    class Annotates:
        actor = m["Mo"].actor

        def wants(self, thought, sensitivity):
            return True

        async def review(self, thought, ctx):
            from argus.runtime.oversight import Verdict

            return Verdict("annotate", note="check the units", by=m["Mo"].actor)

    bus.overseers = [Annotates()]
    thought = Thought("th_9", m["Ada"].actor, "41 GW", [], "s1", "Step", final=False, seat=runner.delivery)
    await bus.review(thought)
    assert bus.take_notes(m["Ada"].id, "someone-else", shared=False) == []
    assert bus.take_notes(m["Ada"].id, runner.delivery, shared=False) == [("Mo", "check the units")]


# ---------------------------------------------------------------- 2. partial streams are charged
class StreamingLLM(FakeLLM):
    """Streams ``chunks`` of text, then fails (``fail``), waits for ever (``hang``) or finishes."""

    def __init__(self, script, chunks, *, fail=None, hang=False, before_output=False):
        super().__init__(script)
        self.chunks, self.fail, self.hang, self.before_output = chunks, fail, hang, before_output
        self.streamed = 0
        self.completed = 0

    async def complete(self, req, route, **kw):
        self.completed += 1
        return self._respond(req)

    async def stream(self, req, route, **kw):
        self.streamed += 1
        if self.fail is not None and self.before_output:
            raise self.fail
        for chunk in self.chunks:
            yield StreamEvent(type="text", text=chunk)
        if self.hang:
            await asyncio.Future()
        if self.fail is not None:
            raise self.fail
        yield StreamEvent(type="done", response=self._respond(req))


def _priced(m, model="claude-opus-5-5"):
    return dataclasses.replace(m, model=model)


async def test_a_stream_failing_part_way_is_charged_once_as_an_estimate(db, run_row):  # noqa: F811
    orch, ctx, events, _, m = _council(db, run_row, lambda req: reply("Answer."))
    llm = StreamingLLM(
        lambda req: reply("Answer.", tokens=100),
        ["x" * 400, "y" * 400],
        fail=ProviderError("reset", retryable=True),
    )
    ctx.llm = llm
    ada = _priced(m["Ada"])
    out = await orch.runner(ada).run_task("Work", step_title="Work")
    assert out.ok and llm.streamed == 1 and llm.completed == 1
    (partial,) = _of(events, "thought.partial_usage")
    assert partial["estimated"] is True and partial["reason"] == "stream_failed"
    assert partial["tokens"]["out"] == 200  # 800 characters received, about four to a token
    assert partial["error_category"] == "provider_error" and partial["member_id"] == ada.id
    assert partial["cost_usd"] > 0
    # The run is charged for the broken stream and for the completion that replaced it, once each.
    used = ctx.engine.usage
    assert used.output_tokens == 200 + 100 and used.input_tokens == partial["tokens"]["in"] + 100
    assert ctx.ledger.calls == 2
    assert ctx.by_member[ada.id]["tokens"] == used.total_tokens
    (done,) = _of(events, "thought.completed")
    assert done["tokens"] == {"in": 100, "out": 100}  # the thought itself carries only real usage
    expected = estimate_cost(
        "claude-opus-5-5", Usage(input_tokens=partial["tokens"]["in"], output_tokens=200)
    )
    assert partial["cost_usd"] == pytest.approx(expected)
    assert used.cost_usd == pytest.approx(partial["cost_usd"] + done["cost_usd"])


async def test_a_stream_failing_before_any_output_charges_nothing_extra(db, run_row):  # noqa: F811
    orch, ctx, events, _, m = _council(db, run_row, lambda req: reply("Answer."))
    llm = StreamingLLM(
        lambda req: reply("Answer.", tokens=10),
        [],
        fail=ProviderError("overloaded", retryable=True),
        before_output=True,
    )
    ctx.llm = llm
    await orch.runner(_priced(m["Ada"])).run_task("Work", step_title="Work")
    assert _of(events, "thought.partial_usage") == []
    assert ctx.engine.usage.total_tokens == 20 and ctx.ledger.calls == 1


async def test_a_finished_stream_is_charged_from_its_response_only(db, run_row):  # noqa: F811
    orch, ctx, events, _, m = _council(db, run_row, lambda req: reply("Answer."))
    ctx.llm = StreamingLLM(lambda req: reply("Answer.", tokens=10), ["Ans", "wer."])
    await orch.runner(m["Ada"]).run_task("Work", step_title="Work")
    assert _of(events, "thought.partial_usage") == []
    assert ctx.engine.usage.total_tokens == 20 and ctx.ledger.calls == 1


async def test_a_stream_cancelled_part_way_is_still_charged(db, run_row):  # noqa: F811
    orch, ctx, events, _, m = _council(db, run_row, lambda req: reply("never"))
    ctx.llm = StreamingLLM(lambda req: reply("never"), ["z" * 40], hang=True)
    streaming = asyncio.Event()
    ctx.sink.listeners.append(lambda env: env.type == "thought.delta" and streaming.set())
    ada = _priced(m["Ada"])
    task = asyncio.create_task(orch.runner(ada).run_task("Work", step_title="Work"))
    await streaming.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ctx.engine.usage.output_tokens == 10 and ctx.engine.usage.input_tokens > 0
    assert ctx.by_member[ada.id]["usd"] > 0
    (partial,) = _of(events, "thought.partial_usage")
    assert partial["reason"] == "cancelled" and partial["error_category"] == "cancelled"


# ---------------------------------------------------------------- 3. concealment stays linear
def _reference_feed(member, chunks):
    """The earlier _ReasoningStream: the whole text concealed again on every chunk."""
    parts, sent, out = [], 0, []
    for chunk in chunks:
        parts.append(chunk)
        shown = conceal(member, "".join(parts))
        upto = len(shown) - _ReasoningStream.HOLD
        if upto <= sent:
            out.append("")
            continue
        out.append(shown[sent:upto])
        sent = upto
    return out


_PIECES = [
    "As the devil's advocate, ",
    "I was assigned to argue against this. ",
    "My role is to oppose the plan; ",
    "let me argue the other side: ",
    "standing orders say so. ",
    "The figures (41 GW, 12%) look fine, ",
    "but the grid in Bavaria lags behind the targets! ",
    "Devil" + chr(0x2019) + "s-advocates aside, is it AC or DC? ",
    "Plain words without any break at all for a while and then more words ",
    "assigned\nto argue ",
    "\n\n",
]


@pytest.mark.parametrize("seed", range(6))
def test_the_reasoning_stream_conceals_exactly_as_before(seed):
    rng = random.Random(seed)  # noqa: S311  (test data, not secrets)
    member = dataclasses.replace(_member("m1", "Ada", "researcher"), stance="devils_advocate")
    text = "".join(rng.choice(_PIECES) for _ in range(300))
    chunks, i = [], 0
    while i < len(text):
        n = rng.choice([1, 2, 3, 7, 25, 120, 400])
        chunks.append(text[i : i + n])
        i += n
    stream = _ReasoningStream(member)
    got = [stream.feed(c) for c in chunks]
    assert got == _reference_feed(member, chunks)
    assert stream.text == text
    # Only a bounded window is concealed again on each chunk, not the whole text so far.
    assert len(stream._tail) < 4 * _ReasoningStream.WINDOW


def test_known_secrets_are_redacted_in_one_pass_longest_first():
    secrets = ["abc", "abcdef", "", "zz"]
    assert redact("x abcdef y abc zz", secrets) == "x [REDACTED] y [REDACTED] [REDACTED]"
    assert redact("a.b*c", ["a.b*c"]) == "[REDACTED]"  # values are literal, never patterns
    assert redact("nothing here", []) == "nothing here"


# ---------------------------------------------------------------- 4. earlier runs' bodies are lazy
async def test_earlier_runs_graph_bodies_load_on_demand(db):  # noqa: F811
    from argus.runtime.graph import graph_for
    from argus.tools.base import ToolCallContext
    from argus.tools.graph import GraphRead
    from tests.test_graph_context import LONG_OUTPUT, _ctx, _owner, _two_step_run
    from tests.test_graph_context import _council as _graph_council

    owner = await _owner(db)
    council = await _graph_council(db, owner)
    _, first, _, _ = await _two_step_run(db, owner=owner, council=council)
    g1 = first.extra["graph"]
    await first.sink.emit(
        "debate.challenge",
        {
            "challenge_id": "chl_old",
            "claim_id": "clm_x",
            "challenger_id": "m2",
            "target_id": "m1",
            "objection": "Is that AC or DC capacity?",
            "demand": "clarification",
            "round": 0,
        },
    )
    await g1.close()
    s1 = g1.result_key("s1")
    old_challenge = g1.nodes["chl_old"].body

    ctx, _ = await _ctx(db, owner, council, FakeLLM(lambda req: reply("ok")))
    graph = graph_for(ctx)
    await graph.ready()
    node = graph.nodes[s1]
    assert node.prior and node.lazy and node.body == ""  # no body read at the start of the run
    assert node.summary and node.terms  # what the context and graph_query use is there
    assert s1 in graph.render_query("German solar capacity")  # search still works without bodies

    read = await GraphRead().run(
        GraphRead.Args(node_id=s1), ToolCallContext(ctx, "m1", "Ada", "researcher", None, "c1")
    )
    assert not read.is_error and "Grid constraints" in read.content
    assert graph.nodes[s1].body == LONG_OUTPUT and not graph.nodes[s1].lazy

    # Changing an earlier run's node never overwrites its stored body with a part of it.
    graph.set_status(s1, "superseded")
    graph.add_response({"challenge_id": "chl_old", "stance": "defend", "argument": "AC."}, author="Ada")
    assert graph.nodes["chl_old"].lazy and "AC." in graph.nodes["chl_old"].body
    await graph.flush()
    async with db.sessionmaker() as s:
        rows = {
            r.key: r
            for r in (await s.execute(select(GraphNode).where(GraphNode.key.in_([s1, "chl_old"])))).scalars()
        }
    assert rows[s1].body == LONG_OUTPUT and rows[s1].status == "superseded"
    assert rows["chl_old"].body == f"{old_challenge}\n\nAda (defend): AC."


# ---------------------------------------------------------------- 5. failures on the timeline
async def test_publishing_happens_outside_the_write_lock_and_in_order(db, run_row):  # noqa: F811
    class SlowBroker:
        def __init__(self):
            self.published: list[int] = []
            self.gate = asyncio.Event()
            self.first_waiting = asyncio.Event()

        async def publish(self, channel, payload):
            import json

            seq = json.loads(payload)["seq"]
            if not self.published and not self.gate.is_set():
                self.first_waiting.set()
                await self.gate.wait()
            self.published.append(seq)

    broker = SlowBroker()
    sink = EventSink(run_row.id, None, db.sessionmaker, broker)
    first = asyncio.create_task(sink.emit("note.a", {}))
    await broker.first_waiting.wait()
    # The first event's publish is stuck; the next ones are still stored, and wait to publish after it.
    second = asyncio.create_task(sink.emit("note.b", {}))
    stored = asyncio.Event()
    sink.listeners.append(lambda env: env.type == "note.c" and stored.set())
    third = asyncio.create_task(sink.emit("note.c", {}))
    await stored.wait()
    assert sink.seq == 3 and broker.published == []
    broker.gate.set()
    envs = await asyncio.gather(first, second, third)
    assert [e.seq for e in envs] == [1, 2, 3] and broker.published == [1, 2, 3]


async def test_steps_cancelled_mid_run_get_a_closing_status(db, run_row):  # noqa: F811
    from argus.runtime.orchestrator import Step

    started = asyncio.Event()

    class Hanging(FakeLLM):
        async def stream(self, req, route, **kw):
            started.set()
            await asyncio.Future()
            yield  # pragma: no cover

    orch, ctx, events, _, m = _council(db, run_row, lambda req: reply("ok"))
    ctx.llm = Hanging(lambda req: reply("ok"))
    orch.steps = [Step("s1", "Gather", "Gather", m["Ada"])]
    task = asyncio.create_task(orch.execute())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    statuses = [(e["status"], e.get("error_category")) for e in _of(events, "step.status")]
    assert statuses == [("running", None), ("cancelled", "cancelled")]


async def test_a_step_that_crashes_names_its_member_step_and_category(db, run_row):  # noqa: F811
    from argus.runtime.orchestrator import Step

    def script(req):
        raise KeyError("boom")

    orch, _ctx, events, _, m = _council(db, run_row, script)
    orch.steps = [Step("s1", "Gather", "Gather", m["Ada"])]
    with pytest.raises(KeyError) as info:
        await orch.execute()
    closing = _of(events, "step.status")[-1]
    assert closing["status"] == "failed" and closing["member_id"] == m["Ada"].id
    assert closing["error_category"] == "tool_bug" and "KeyError" in closing["reason"]
    assert info.value.argus_where == {"step_id": "s1", "member_id": m["Ada"].id}  # for the run's error event


async def test_a_failing_overseer_is_recorded_and_the_thought_goes_on(db, run_row):  # noqa: F811
    def script(req):
        if req.metadata.get("phase") == "review":
            raise ProviderError("overseer down", status=503)
        return reply("Done.")

    rails = {"oversight": {"monitor_sensitivity": "high"}}
    orch, _ctx, events, _, m = _council(db, run_row, script, rails)
    assert any(isinstance(o, OverseerAgent) for o in orch.bus.overseers)
    out = await orch.runner(m["Ada"]).run_task("Work", step_title="Work")
    assert out.ok and out.text == "Done."
    (failed,) = _of(events, "oversight.failed")
    assert failed["overseer_member_id"] == m["Mo"].id and failed["fatal"] is False
    assert failed["error_category"] == "provider_error" and "overseer down" in failed["detail"]
    assert failed["target"]["member_id"] == m["Ada"].id


async def test_a_failed_auto_export_is_on_the_timeline(db, run_row, monkeypatch):  # noqa: F811
    import argus.services.exports as exports
    from argus.runtime.manager import RunManager

    async def broken(*a, **kw):
        raise RuntimeError("no pandoc")

    monkeypatch.setattr(exports, "export_markdown", broken)
    _, ctx, events, _, _ = _council(db, run_row, lambda req: reply("ok"))
    ctx.outputs = ["md", "pdf"]
    await RunManager._auto_export(object.__new__(RunManager), ctx, "# Report")
    (failed,) = _of(events, "export.failed")
    assert failed == {
        "format": "pdf",
        "error": "RuntimeError: no pandoc",
        "error_category": "tool_bug",
        "fatal": False,
    }


# ---------------------------------------------------------------- 6. helpers leave nothing behind
async def test_a_helper_leaving_clears_its_notes_loop_history_and_corrections(db, run_row):  # noqa: F811
    orch, ctx, _, _, m = _council(db, run_row, lambda req: reply("ok"))
    helper = dataclasses.replace(_member("h1", "Hal", "researcher"), ephemeral=True)
    orch.add_member(helper)
    orch.bus.notes["h1"].append((None, "Mo", "note"))
    orch.bus.loops.check(Thought("th", helper.actor, "same", [], "s1", "Step", final=False))
    ctx.controls.pending["h1"].append(_corr("late"))
    ctx.controls.standing["h1"].append(_corr("always"))
    orch.remove_member("h1")
    assert "h1" not in orch.bus.notes and not any(k.startswith("h1|") for k in orch.bus.loops.history)
    assert "h1" not in ctx.controls.pending and "h1" not in ctx.controls.standing
    # A permanent member is never removed, and keeps its state.
    orch.bus.notes[m["Ada"].id].append((None, "Mo", "keep"))
    orch.remove_member(m["Ada"].id)
    assert orch.bus.notes[m["Ada"].id]


# ---------------------------------------------------------------- 7. compaction keeps the framing
def _history():
    msgs = [Message.system("S" * 5_000), Message.user("TASK " + "t" * 5_000)]
    for i in range(4):
        msgs.append(Message.assistant(f"turn {i}"))
        msgs.append(Message.tool_result(f"c{i}", "r" * 10_000))
    return msgs


@pytest.mark.parametrize("keep", [0, -1, 1])
def test_compaction_never_cuts_the_framing_and_always_ends(keep):
    msgs = _history()
    compact_history(msgs, budget_chars=1, keep_recent=keep)  # an impossible budget
    assert (
        msgs[0].content == "S" * 5_000
        and msgs[1].content.startswith("TASK ")
        and len(msgs[1].content) == 5_005
    )
    cut = [m for m in msgs if m.role == "tool" and "omitted" in m.content]
    assert len(cut) == (4 if keep <= 0 else 3)
    compact_history(msgs, budget_chars=1, keep_recent=keep)  # again: nothing more to cut, no loop


def test_condensing_with_no_kept_turns_condenses_everything_after_the_task():
    msgs = _history()
    assert condense_split(msgs, keep_turns=0) == len(msgs)
    assert condense_split(msgs, keep_turns=2) == 6
    assert condense_split(msgs[:3], keep_turns=0) is None  # too little to condense
