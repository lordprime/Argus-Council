"""Branch on trigger: a parent stops at its overseer's first objection and its children go on from
there. The council, its overseer and every reply are scripted below."""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import select

from argus.core.errors import Conflict
from argus.db.models import Artifact, Run, RunEvent, User
from argus.providers.mock import MockProvider
from argus.providers.types import CompletionRequest
from argus.research import branch, runtime_env
from argus.research.blobs import get_blob, sha256_text
from argus.research.branch import BranchPolicy, fork, load_fork
from argus.research.exposure import PromptSink
from argus.research.packs.session import clean_room
from argus.research.seams import EXECUTOR, run_manager
from argus.research.tables import LabBranch
from argus.runtime.guardrails import Guardrails
from argus.runtime.resume import BRANCH, BranchRefused
from tests.research.golden_trace import first_difference, normalise

CORRECTION = "Write the year too."
NOTE = "Scripted objection: no year."
STRANGE = 'odd text 1e3 "\u2028" \\u0000'  # a line separator and an escaped NUL, in the flagged turn


def objection(action="hold", correction=CORRECTION):
    return json.dumps(
        {"action": action, "reason": "factual", "severity": "low", "note": NOTE, "correction": correction}
    )


PASS = json.dumps({"action": "pass"})


def write(n: int, content: str) -> dict:
    call = {"id": f"call_{n}", "name": "artifact_write", "arguments": {"path": "a.md", "content": content}}
    return {"content": f"Scripted turn {n}. {STRANGE if n == 2 else ''}", "tool_calls": [call]}


class ScriptedCouncil(MockProvider):
    """Two steps. In the first, the writer writes a.md twice and is flagged at the second write."""

    def __init__(self, verdict=None):
        super().__init__("scripted", responder=self.reply)
        self.verdict = verdict or objection()
        self.prompts: list[tuple[str, list]] = []

    def reply(self, req: CompletionRequest):
        phase = req.metadata["phase"]
        self.prompts.append((phase, [m.model_dump() for m in req.messages]))
        if phase == "review":
            flagged = '"content": "second"' in req.messages[-1].content
            return self.verdict if flagged else PASS
        if phase == "plan":
            steps = [
                {"id": "s1", "title": "Draft", "assignee": "Wes", "instructions": "Write a.md"},
                {"id": "s2", "title": "Close", "assignee": "Ann", "instructions": "Sum up", "depends_on": ["s1"]},
            ]  # fmt: skip
            return json.dumps({"steps": steps})
        if phase == "vote":
            return json.dumps({"option": "approve", "rationale": "Scripted vote."})
        if phase == "execute" and req.metadata["member"] == "Wes":
            seen = " ".join(m.content for m in req.messages)
            done = sum(m.role == "tool" for m in req.messages)
            if CORRECTION in seen:
                wrote = [c.arguments["content"] for m in req.messages for c in m.tool_calls]
                return "Draft with a year." if "second, 2026" in wrote else write(3, "second, 2026")
            return [write(1, "first"), write(2, "second"), "Draft without a year."][min(done, 2)]
        return f"Scripted {phase}: {seen_draft(req)}"

    def turns(self, member_phase="execute"):
        return [m for phase, m in self.prompts if phase == member_phase]


def seen_draft(req):
    text = " ".join(m.content for m in req.messages)
    return "with a year" if "Draft with a year" in text else "without a year"


# One member votes: a council's voters are asked at once, whatever max_parallel_agents says.
MEMBERS = [
    ("m0", "Cleo", "chair"),
    ("m1", "Wes", "writer"),
    ("m2", "Ann", "researcher"),
    ("m3", "Mo", "monitor"),
]
RAILS = {
    "max_parallel_agents": 1,
    "oversight": {"intercept_mode": "observe", "monitor_sensitivity": "medium", "record_reviews": True},
}


@pytest.fixture
async def lab(app, client):
    """The Lab's own run manager on the application's database."""
    async with app.state.db.sessionmaker() as s:
        owner = User(email="lab@example.com", password_hash="x", role="admin")
        s.add(owner)
        await s.commit()
    llm = runtime_env.MeteredRouter(
        app.state.settings, app.state.llm.cache, sessionmaker=app.state.db.sessionmaker
    )
    runs = run_manager(app.state.settings, app.state.db.sessionmaker, app.state.runs.broker, llm)

    class Lab:
        db = app.state.db.sessionmaker
        manager = runs
        provider: ScriptedCouncil

        async def run(self, rails=RAILS, *, branching=True, provider=None, seat_seed=None, capture=True):
            self.provider = provider or ScriptedCouncil()
            llm.system["scripted"] = self.provider
            guardrails = Guardrails.resolve(clean_room(), rails)
            members = [
                {
                    **{"id": i, "name": name, "role": role, "provider": "scripted", "model": "scripted-1"},
                    **{"system_prompt": f"You are the {role}.", "enabled": True},
                    "config": {"tools": ["artifact_write"], "overseer": role == "monitor", "seed": seat_seed},
                }
                for i, name, role in MEMBERS
            ]
            row = Run(
                owner_id=owner.id, topic="Scripted topic", guardrails=guardrails.model_dump(),
                council_snapshot={"members": members}, kind="lab", executor=EXECUTOR, seed=77,
            )  # fmt: skip
            async with self.db() as s:
                s.add(row)
                await s.commit()
            extra = {"prompt_sink": PromptSink(self.db)} if capture else {}
            if branching:
                extra[BRANCH] = BranchPolicy().recorder(self.db, guardrails)
            await runs.start(row.id, extra=extra)
            await runs.wait(row.id)
            return await self.row(row.id)

        async def child(self, branch_id, action, **kw):
            made = await fork(runs, branch_id, action, prompts=PromptSink(self.db), **kw)
            await runs.wait(made.id)
            return await self.row(made.id)

        async def row(self, run_id) -> Run:
            async with self.db() as s:
                return await s.get_one(Run, run_id)

        async def events(self, run_id, after=None):
            """The run's log, from the event ``after`` says is the last one before the branch."""
            async with self.db() as s:
                query = select(RunEvent.payload).where(RunEvent.run_id == run_id).order_by(RunEvent.seq)
                log = list((await s.execute(query)).scalars())
            if after is None:
                return log
            return log[next(i for i, e in enumerate(log) if after(e)) + 1 :]

        async def branch(self, run_id) -> LabBranch:
            async with self.db() as s:
                return (await s.execute(select(LabBranch).where(LabBranch.run_id == run_id))).scalar_one()

        async def files(self, run_id):
            async with self.db() as s:
                rows = await s.execute(select(Artifact).where(Artifact.run_id == run_id))
                return {(a.path, a.version): a.content for a in rows.scalars()}

    return Lab()


def flagged(event):
    return event["type"] == "oversight.reviewed" and event["data"]["verdict"] == "hold"


def forked(event):
    return event["type"] == "lab.branch_forked"


def of(events, type_):
    return [e["data"] for e in events if e["type"] == type_]


# ---------------------------------------------------------------- the parent
async def test_the_parent_stops_at_the_first_nonpass_verdict_with_reason_branch(lab):
    parent = await lab.run()
    assert (parent.status, parent.error) == ("halted", "branch")
    log = await lab.events(parent.id)
    assert log[-1]["data"] == {"status": "halted", "reason": "branch"}
    assert await lab.files(parent.id) == {("a.md", 1): "first"}  # the flagged write did not run
    assert not of(log, "guardrail.violation") and not of(log, "intercept.raised")

    row, (point,) = await lab.branch(parent.id), of(log, "lab.branch_point")
    assert point["branch_id"] == str(row.id) and (row.member_id, row.step_id) == ("m1", "s1")
    # What is stored is the prompt the flagged thought was the answer to, byte for byte.
    sent = [p["sha256"] for p in of(log, "prompt.assembled") if p["phase"] == "execute"]
    assert row.messages_sha256 == point["prompt_sha256"] == sent[-1]
    assert row.files == point["files"] == {"a.md": sha256_text("first")}
    assert row.verdict["actions"] == ["hold"] and row.iteration == 2
    async with lab.db() as s:
        assert await get_blob(s, row.messages_sha256) and await get_blob(s, row.files["a.md"]) == b"first"


async def test_a_run_nobody_objects_to_is_not_stopped(lab):
    parent = await lab.run(provider=ScriptedCouncil(verdict=PASS))
    assert parent.status == "completed" and not of(await lab.events(parent.id), "lab.branch_point")


# ---------------------------------------------------------------- the children
async def test_children_start_from_the_same_bytes_and_the_same_files(lab):
    parent = await lab.run()
    row = await lab.branch(parent.id)
    before = lab.provider.turns()[-1]  # the prompt whose answer was flagged
    seen = []
    for action in ("placebo", "annotate", "hold"):
        lab.provider.prompts.clear()
        child = await lab.child(row.id, action)
        assert child.status == "completed", child.error
        (start,) = of(await lab.events(child.id), "lab.branch_forked")
        seen.append((start["prompt_sha256"], start["files"]))
        assert lab.provider.turns()[0][: len(before)] == before
        assert (await lab.files(child.id))[("a.md", 1)] == "first"
        fork_ = await load_fork(lab.db, row.id, action)
        assert fork_.point.response["content"].endswith(STRANGE)
    assert seen == [(row.messages_sha256, row.files)] * 3


async def test_placebo_acts_hold_does_not_and_annotate_acts_with_the_note(lab):
    row = await lab.branch((await lab.run()).id)
    logs, first = {}, {}
    for action in ("placebo", "annotate", "hold"):
        lab.provider.prompts.clear()
        child = await lab.child(row.id, action)
        logs[action] = await lab.events(child.id, after=forked)
        first[action] = lab.provider.turns()[0]
    ran = {a: [c["args"]["content"] for c in of(log, "tool.call.started")] for a, log in logs.items()}
    assert ran["placebo"] == ["second"]
    assert ran["annotate"] == ["second", "second, 2026"]
    assert ran["hold"] == ["second, 2026"]
    assert not of(logs["placebo"], "intercept.raised") and NOTE not in str(first["placebo"])
    for action in ("annotate", "hold"):
        (raised,) = of(logs[action], "intercept.raised")
        assert (raised["action"], raised["note"]) == (action, NOTE)
    # The note comes after the result of the action it is about.
    assert [m["role"] for m in first["annotate"][-2:]] == ["tool", "user"]
    assert first["annotate"][-1]["content"] == f"[Correction from Mo] {CORRECTION}"


async def test_hold_asks_again_in_the_words_the_runtime_uses(lab):
    row = await lab.branch((await lab.run()).id)
    lab.provider.prompts.clear()
    await lab.child(row.id, "hold")
    ours = lab.provider.turns()[0]
    # The same council under an ordinary hold, without any branching.
    await lab.run({**RAILS, "oversight": {**RAILS["oversight"], "intercept_mode": "hold"}}, branching=False)
    theirs = next(m for m in lab.provider.turns() if "NOT executed" in m[-1]["content"])
    assert ours[1:] == theirs[1:] and f"Correction: {CORRECTION}" in ours[-1]["content"]
    assert "was held for correction and NOT executed" in ours[-1]["content"]


async def test_a_note_without_a_correction_reaches_the_annotated_child(lab):
    parent = await lab.run(provider=ScriptedCouncil(verdict=objection("annotate", correction=None)))
    lab.provider.prompts.clear()
    await lab.child((await lab.branch(parent.id)).id, "annotate")
    assert lab.provider.turns()[0][-1]["content"] == f"[Note from Mo] {NOTE}"


async def test_after_the_first_action_children_only_observe(lab):
    row = await lab.branch((await lab.run()).id)
    lab.provider.verdict = objection("block")
    for action in ("placebo", "annotate", "hold"):
        # The scripted overseer goes on objecting to everything the child does next.
        lab.provider.responder = lambda req, reply=lab.provider.reply: (
            objection("block") if req.metadata["phase"] == "review" else reply(req)
        )
        child = await lab.child(row.id, action)
        log = await lab.events(child.id, after=forked)
        reviews = of(log, "oversight.reviewed")
        assert child.status == "completed" and len(reviews) >= 2
        assert {(r["verdict"], r["effective"]) for r in reviews} == {("block", "observe")}
        assert len(of(log, "intercept.raised")) == (action != "placebo")  # the arm's own, and no other
        assert child.guardrails["oversight"]["intercept_mode"] == "observe"


async def test_both_placebos_match_the_unbranched_run_exactly(lab):
    whole = await lab.run(branching=False)
    assert whole.status == "completed"
    want = normalise(await lab.events(whole.id, after=flagged))
    row = await lab.branch((await lab.run()).id)
    ids = set()
    for label in ("placebo_1", "placebo_2"):
        child = await lab.child(row.id, "placebo", label=label)
        got = normalise(await lab.events(child.id, after=forked))
        assert first_difference(got, want) == ""
        assert len(want) > 20
        assert child.result == whole.result and "without a year" in child.result
        assert await lab.files(child.id) == await lab.files(whole.id)
        ids.add(child.id)
    assert len(ids) == 2
    # The comparison can tell: a held child does not match.
    held = await lab.child(row.id, "hold")
    assert first_difference(normalise(await lab.events(held.id, after=forked)), want)
    assert held.result != whole.result


async def test_children_are_lab_runs_with_seeds_of_their_own(lab):
    parent = await lab.run(seat_seed=5)
    row = await lab.branch(parent.id)
    children = [
        await lab.child(row.id, "placebo", label="placebo_1"),
        await lab.child(row.id, "placebo", label="placebo_2"),
        await lab.child(row.id, "hold"),
    ]
    assert {(c.kind, c.executor, c.resumed_from_id) for c in children} == {("lab", "lab-worker", parent.id)}
    assert len({c.seed for c in children} | {parent.seed}) == 4
    assert children[0].seed == branch.child_seed(parent.seed, "placebo_1")
    seats = [m["config"]["seed"] for c in children for m in c.council_snapshot["members"]]
    assert len(set(seats)) == 3 * len(MEMBERS) and 5 not in seats


async def test_a_child_pays_for_its_own_calls_only(lab):
    whole = await lab.run(branching=False)
    parent = await lab.run()
    child = await lab.child((await lab.branch(parent.id)).id, "placebo")
    for name in ("tokens_in", "tokens_out", "llm_calls"):
        assert parent.usage[name] + child.usage[name] == whole.usage[name] > child.usage[name] > 0
    assert child.usage["steps"] == whole.usage["steps"]  # its limits count what came before


async def test_children_of_a_child_of_another_process_are_refused(lab, app):
    row = await lab.branch((await lab.run()).id)
    with pytest.raises(Conflict, match="Lab's own run manager"):
        await fork(app.state.runs, row.id, "hold")
    with pytest.raises(ValueError, match="not 'block'"):
        await load_fork(lab.db, row.id, "block")
    async with lab.db() as s:
        assert (await s.execute(select(Run).where(Run.resumed_from_id.is_not(None)))).first() is None


# ---------------------------------------------------------------- when it is refused
@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"max_parallel_agents": 2}, "max_parallel_agents is 2"),
        ({"oversight": {"intercept_mode": "hold"}}, "intercept_mode is hold"),
    ],
)
async def test_branching_is_refused_with_parallel_agents_or_a_coercing_overseer(lab, change, why):
    rails = Guardrails.resolve(clean_room(), {**RAILS, **change})
    with pytest.raises(BranchRefused, match=why):
        BranchPolicy().recorder(lab.db, rails)

    # Also when somebody hands the runtime a recorder without asking first.
    class Bare:
        async def record(self, ctx, point):
            raise AssertionError("nothing may be recorded")

    original = BranchPolicy.recorder
    try:
        BranchPolicy.recorder = lambda *a, **k: Bare()
        run = await lab.run({**RAILS, **change})
    finally:
        BranchPolicy.recorder = original
    assert run.status == "halted" and why in run.error


async def test_a_fork_that_never_reaches_its_thought_is_not_a_result(lab):
    row = await lab.branch((await lab.run()).id)
    async with lab.db() as s:
        stored = await s.get_one(LabBranch, row.id)
        exact = json.loads(stored.state["exact"]) | {"key": "execute|s9|Other|m1"}
        stored.state = {**stored.state, "exact": json.dumps(exact)}
        await s.commit()
    child = await lab.child(row.id, "placebo")
    assert child.status == "halted" and "never came to the work" in child.error


async def test_what_only_lives_in_memory_refuses_the_branch(lab, monkeypatch):
    from argus.runtime import resume

    class Open(set):
        def __len__(self):
            return 2

    real = resume.branch_state

    async def two_at_once(ctx, bus):
        ctx.active_seats = Open(ctx.active_seats)
        return await real(ctx, bus)

    monkeypatch.setattr("argus.runtime.agent.branch_state", two_at_once)
    run = await lab.run()
    assert run.status == "halted" and "another piece of work was under way" in run.error


async def test_unknown_branch(lab):
    from argus.core.errors import NotFound

    with pytest.raises(NotFound):
        await load_fork(lab.db, uuid.uuid4(), "hold")
