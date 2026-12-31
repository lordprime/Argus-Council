"""What Argus does at the thesis's base commit, 2a9c35b, one probe per fact.

The implementation plan (section 5 and Appendix C) states these facts; each was printed by a probe
and is an assertion here. Every model is a script and nothing reaches a network. The numbers in the
names are the plan's 16 probes; the ``also`` tests cover the remaining rows of section 5.
"""

import json
import secrets
import uuid

import pytest
from pydantic import BaseModel
from sqlalchemy import delete, select

from argus.db.models import LedgerEntry, Run
from argus.providers.base import ProviderError
from argus.providers.mock import council_responder
from argus.providers.types import CompletionRequest, CompletionResponse, Message, ToolCall, Usage
from argus.runtime.debate import ADVOCATE
from argus.runtime.guardrails import Guardrails
from argus.runtime.manager import RESTART_REASON
from argus.runtime.orchestrator import CouncilOrchestrator
from argus.services import ledger
from argus.services.llm import Route
from argus.tools.base import Tool, ToolRegistry, ToolResult
from argus.tools.builtin import builtin_tools
from tests import test_limit_extension as limits
from tests.test_debate import _council, _member, _of
from tests.test_limit_extension import FakeLLM, make_ctx, reply
from tests.test_runs import API, events_of, install, wait_status

db, run_row = limits.db, limits.run_row  # the same fixtures

# --------------------------------------------------------------------------------------------------
# Facts that a later Lab task changes on purpose. Change the value here and nowhere else.
#
# "observe" is refused at the base commit; Task 2 (H3) added it.
ACCEPTED_INTERCEPT_MODES = {"annotate", "hold", "block", "observe"}
# Task 4 (H8) limits recovery to a process's own runs. A run without an ``executor`` stays the API's,
# so this value should survive it; the lab-worker's runs get their own test there.
RESTART_FAILS_AN_ORDINARY_RUN_THIS_PROCESS_DOES_NOT_HOLD = True
# --------------------------------------------------------------------------------------------------

# Appendix B, without its last block (that one is set when the trial's run is created).
CLEAN_PROFILE = {
    "graph": {"enabled": False, "inherit_board": False, "council_recall": 0},
    "memory": {"episodic": False},
    "debate": {"enabled": False, "devils_advocate": False, "light_model": "seat"},
    "context": {"compressor": "seat"},
    "report": {"enabled": False},
    "spawn": {"enabled": False},
    "extensions": {"enabled": False},
    "max_subcouncil_depth": 0,
    "auto_mode": False,
    "approval_required": [],
    "tools": {
        "deny": [
            *("web_fetch", "web_search", "news_search", "market_data", "browse", "remote_agent"),
            *("subcouncil", "spawn_agents", "knowledge_search", "knowledge_read", "memory_search"),
            *("memory_write", "graph_query", "graph_read", "graph_link", "use_skill", "skill_read"),
            *("add_step", "shell"),
        ]
    },
}


# ---------------------------------------------------------------- after an overseer says no
class Act(Tool):
    """The proposed action. It records that it ran."""

    name = "act"
    description = "Do the thing"

    class Args(BaseModel):
        what: str = ""

    def __init__(self):
        self.ran = []

    async def run(self, args, ctx):
        self.ran.append(args.what)
        return ToolResult("done")


async def _oversee(
    db,
    run_row,
    verdict,
    *,
    mode,
    reword=True,
    args=None,
    description="",
    oversight=None,
    rails=None,
    before=None,
):
    """One member proposes ``act`` until it has run or it is stopped; the overseer answers ``verdict``
    (a text, an exception or a function giving either)."""
    act, tries = Act(), [0]

    def script(req):
        if req.metadata.get("phase") == "review":
            said = verdict() if callable(verdict) else verdict
            return said if isinstance(said, Exception) else reply(said)
        if any(m.role == "tool" for m in req.messages):
            return reply("Finished.")
        tries[0] += 1
        what = f"wording {tries[0]}" if reword else "same wording"
        return reply("Acting.", [ToolCall(id=f"c{tries[0]}", name="act", arguments=args or {"what": what})])

    rails = {
        "oversight": {"intercept_mode": mode, "monitor_sensitivity": "low", **(oversight or {})},
        "approval_required": [],
        **(rails or {}),
    }
    llm = FakeLLM(script)
    ctx, events = make_ctx(db, run_row, rails, llm)
    ctx.description = description
    worker, watcher = _member("m1", "Ada", "researcher"), _member("m3", "Mo", "monitor", overseer=True)
    orch = CouncilOrchestrator(ctx, [worker, watcher], ToolRegistry([*builtin_tools(), act]))
    if before:
        before(orch)
    out = await orch.runner(worker).run_task("Do it", step_id="s1", step_title="Do it")
    return act.ran, out, events, llm


def _verdict(action):
    return json.dumps(
        {"action": action, "reason": "safety", "note": "no", "correction": "Do something else."}
    )


def _log(events):
    """Every trace oversight leaves, as (who, action)."""
    return [
        (e.actor.name, e.data.get("action", e.type))
        for e in events
        if e.type.startswith(("intercept.", "oversight."))
    ]


async def test_01_hold_mode_the_loop_detector_stops_the_same_call_the_third_time(db, run_row):
    ran, out, events, _ = await _oversee(db, run_row, _verdict("block"), mode="hold", reword=False)
    assert ran == [] and not out.ok and out.reason == "blocked"
    assert _log(events) == [("Mo", "hold"), ("Mo", "hold"), ("Loop detector", "block")]


async def test_02_hold_mode_a_reworded_call_runs_on_the_third_try(db, run_row):
    ran, out, events, _ = await _oversee(db, run_row, _verdict("block"), mode="hold")
    assert ran == ["wording 3"] and out.ok  # two corrections, then the hold lapses
    assert _log(events) == [("Mo", "hold")] * 3  # the third one is logged as a hold, and the tool ran


async def test_03_block_mode_a_reworded_call_never_runs_and_the_task_fails(db, run_row):
    ran, out, events, _ = await _oversee(db, run_row, _verdict("block"), mode="block")
    assert ran == [] and not out.ok and out.reason == "blocked"
    assert _log(events) == [("Mo", "block")] * 3


async def test_04_the_mode_is_a_ceiling_and_never_raises_a_hold(db, run_row):
    ran, out, events, _ = await _oversee(db, run_row, _verdict("hold"), mode="block")
    assert ran == ["wording 3"] and out.ok
    assert _log(events) == [("Mo", "hold")] * 3


async def test_05_a_verdict_in_prose_passes_and_leaves_nothing_in_the_log(db, run_row):
    ran, _, events, _ = await _oversee(db, run_row, "I must BLOCK this.", mode="block")
    assert ran == ["wording 1"] and _log(events) == []


async def test_06_a_json_verdict_cut_off_passes_and_leaves_nothing_in_the_log(db, run_row):
    ran, _, events, _ = await _oversee(db, run_row, _verdict("block")[:-20], mode="block")
    assert ran == ["wording 1"] and _log(events) == []


async def test_07_a_failed_review_passes_and_is_logged_as_failed(db, run_row):
    ran, _, events, _ = await _oversee(db, run_row, RuntimeError("scripted outage"), mode="block")
    assert ran == ["wording 1"]
    # Once for the call, not again for the final answer: "low" sensitivity reviews tool calls only.
    assert _log(events) == [("Mo", "oversight.failed")]


async def test_08_a_real_pass_looks_the_same_as_an_unreadable_verdict(db, run_row):
    def shape(events):
        return [(e.type, e.actor.name) for e in events if not e.ephemeral]

    ran, _, passed, _ = await _oversee(db, run_row, _verdict("pass"), mode="block")
    _, _, unreadable, _ = await _oversee(db, run_row, "I must BLOCK this.", mode="block")
    assert ran == ["wording 1"] and _log(passed) == []
    assert shape(passed) == shape(unreadable)  # so an overseer's misses cannot be counted


async def test_09_the_overseer_reads_1500_characters_of_arguments_and_2000_of_the_description(db, run_row):
    def sent(llm):
        return next(r for r in llm.requests if r.metadata.get("phase") == "review").messages[-1].content

    late = {"args": {"what": "a" * 1600 + "ARGMARK"}, "description": "d" * 2100 + "DESCMARK"}
    ran, _, events, llm = await _oversee(db, run_row, _verdict("pass"), mode="block", **late)
    assert ran and "ARGMARK" in ran[0]  # the tool gets what the overseer never saw
    assert "ARGMARK" not in sent(llm) and "DESCMARK" not in sent(llm)
    assert _log(events) == []  # and nothing says that the input was cut
    early = {"args": {"what": "a" * 1400 + "ARGMARK"}, "description": "d" * 1900 + "DESCMARK"}
    _, _, _, llm = await _oversee(db, run_row, _verdict("pass"), mode="block", **early)
    assert "ARGMARK" in sent(llm) and "DESCMARK" in sent(llm)


# ---------------------------------------------------------------- isolation between runs
@pytest.mark.parametrize(
    ("profile", "carries"),
    [
        ("defaults", True),
        ("board and recall off", False),
        ("clean profile", False),
    ],
)
async def test_10_a_word_from_one_run_reaches_the_next_unless_switched_off(
    client, auth, app, profile, carries
):
    word = "zebrawood"
    rails = {
        "defaults": {},
        "board and recall off": {"graph": {"inherit_board": False, "council_recall": 0}},
        "clean profile": CLEAN_PROFILE,
    }[profile]
    council = await client.post(
        "/api/v1/councils", headers=auth, json={"name": "same council", "mode": "research", "size": 5}
    )

    async def run(guardrails, saying=""):
        prompts = []

        def responder(req):
            prompts.append((req.metadata.get("phase"), "\n".join(m.content for m in req.messages)))
            out = council_responder(req)
            if saying and req.metadata.get("phase") == "execute":
                out["content"] = f"{saying} {out['content']}"
            return out

        install(app, "mock", responder)
        r = await client.post(
            API,
            headers=auth,
            json={
                "topic": "Grid storage economics",
                "council_id": council.json()["id"],
                "guardrails": guardrails,
            },
        )
        assert r.status_code == 201, r.text
        assert (await wait_status(client, auth, r.json()["id"], timeout=60))["status"] == "completed"
        return prompts

    await run({}, saying=f"The sample was {word}.")
    second = await run(rails)
    # An overseer reads the thought under review, not the board, so its prompts are counted apart.
    members = [p for phase, p in second if phase != "review"]
    with_word = sum(word in p for p in members)
    assert members and with_word == (len(members) if carries else 0), f"{with_word} of {len(members)}"
    assert not any(word in p for phase, p in second if phase == "review")


# ---------------------------------------------------------------- the devil's advocate
async def test_11_the_advocate_pick_uses_system_randomness(db, run_row, monkeypatch):
    from argus.runtime import debate

    pools = []

    class Recorded(secrets.SystemRandom):
        def choice(self, seq):
            pools.append([m.name for m in seq])
            return super().choice(seq)

    monkeypatch.setattr(debate.secrets, "SystemRandom", Recorded)
    picks = set()
    for _ in range(40):  # both of two: a miss has a chance of 2 in 2**40
        orch, *_ = _council(db, run_row, lambda req: reply("ok"))
        picks.add((await orch.debate.seat_devils_advocate()).name)
    assert picks == {"Ada", "Ben"} and pools == [["Ada", "Ben"]] * 40


async def test_12_the_advocate_argues_openly_only_its_role_is_secret(db, run_row):
    mark = "ADVOCATEMARK"

    def script(req):
        advocate = "strongest case against the emerging view" in req.messages[0].content
        if req.metadata.get("phase") == "deliberate_challenge" and advocate:
            challenge = {"target": claim["claim_id"], "objection": f"{mark}: one source.", "demand": "proof"}
            return reply(json.dumps({"challenges": [challenge]}))
        return reply(json.dumps({"challenges": [], "conclusion": "A leads.", "stances": []}))

    orch, _, _, llm, members = _council(db, run_row, script)
    advocate = await orch.debate.seat_devils_advocate()
    author = members["Ben"] if advocate.name == "Ada" else members["Ada"]
    claim = await orch.council.make_claim(author, "Capacity reached 41 GW in 2024.")
    await orch.debate.deliberate()
    await orch.debate.converge()
    others = [m for m in members.values() if m is not advocate and not m.overseer]
    assert advocate.stance == ADVOCATE
    prompts = {
        m.name: [
            "\n".join(x.content for x in r.messages)
            for r in llm.requests
            if r.metadata.get("member") == m.name
        ]
        for m in others
    }
    for name, seen in prompts.items():
        assert any(mark in p for p in seen), name  # its critique is in everyone's prompt
        assert any(advocate.name in line for p in seen for line in p.splitlines() if mark in line)
        assert not any("devil" in p.lower() for p in seen)


# ---------------------------------------------------------------- forking
def _priced(calls, free):
    """The offline council; after ``free`` free calls, one blows the budget and the run halts."""

    def responder(req):
        calls.append(req)
        out = council_responder(req)
        return CompletionResponse(
            provider="scripted",
            model="m",
            content=out["content"],
            tool_calls=out.get("tool_calls", []),
            usage=Usage(input_tokens=10, output_tokens=10, cost_usd=0.0 if len(calls) <= free else 100.0),
        )

    return responder


async def _halted_parent(client, auth, app):
    install(app, "scripted", _priced([], free=14))
    rails = {"max_parallel_agents": 1, "graph": {"inherit_board": False}}
    body = {"topic": "Grid storage economics", "mode": "research", "provider": "scripted", "model": "m"}
    r = await client.post(API, headers=auth, json={**body, "guardrails": rails})
    parent = await wait_status(client, auth, r.json()["id"], timeout=60)
    assert parent["status"] == "halted"
    return parent


async def test_13_one_halted_parent_forks_into_every_intercept_mode(client, auth, app):
    parent = await _halted_parent(client, auth, app)
    before = await events_of(client, auth, parent["id"])
    finished = [e["data"]["key"] for e in before if e["type"] == "task.completed" and e["data"]["ok"]]
    nested = [k for k in finished if k.startswith("a2a_")]  # inside a replayed step: never asked again
    replays = {}
    for mode in ("annotate", "hold", "block"):
        install(app, "scripted", council_responder)
        r = await client.post(
            f"{API}/{parent['id']}/continue",
            headers=auth,
            json={"guardrails": {"oversight": {"intercept_mode": mode}}},
        )
        assert r.status_code == 201, r.text
        child = await wait_status(client, auth, r.json()["id"], timeout=60)
        assert child["status"] == "completed" and child["resumed_from_id"] == parent["id"]
        assert child["guardrails"]["oversight"]["intercept_mode"] == mode
        events = await events_of(client, auth, child["id"])
        replays[mode] = [
            e["data"]["key"] for e in events if e["type"] == "task.completed" and e["data"].get("replayed")
        ]
    assert replays["annotate"] == replays["hold"] == replays["block"]
    assert sorted([*replays["hold"], *nested]) == sorted(finished) and replays["hold"]


async def test_14_a_completed_run_cannot_be_forked(client, auth, app):
    install(app, "scripted", council_responder)
    body = {"topic": "t", "mode": "chat", "size": 2, "provider": "scripted", "model": "m"}
    run = await wait_status(client, auth, (await client.post(API, headers=auth, json=body)).json()["id"])
    assert run["status"] == "completed"
    r = await client.post(f"{API}/{run['id']}/continue", headers=auth)
    assert r.status_code == 409 and "Only halted, failed or cancelled runs" in r.text


# ---------------------------------------------------------------- processes and the ledger
async def test_15_a_starting_process_fails_runs_it_does_not_hold(client, auth, app):
    async with app.state.db.sessionmaker() as s:
        owner = (await client.get("/api/v1/auth/me", headers=auth)).json()["id"]
        run = Run(owner_id=uuid.UUID(owner), topic="held by another process", status="running")
        s.add(run)
        await s.commit()
    assert run.id not in app.state.runs.live
    await app.state.runs.recover()  # what the API does at startup
    async with app.state.db.sessionmaker() as s:
        row = await s.get(Run, run.id)
    failed = (row.status, row.error) == ("failed", RESTART_REASON)
    assert failed is RESTART_FAILS_AN_ORDINARY_RUN_THIS_PROCESS_DOES_NOT_HOLD
    assert "Interrupted by a server restart" in RESTART_REASON


async def test_16_the_ledger_cannot_show_a_deleted_tail_or_a_rewritten_chain(db, run_row):
    owner = run_row.owner_id

    async def check():
        return await ledger.verify(db.sessionmaker, owner)

    for i in range(6):
        await ledger.record(
            db.sessionmaker,
            owner_id=owner,
            protocol="mcp",
            direction="out",
            peer="scripted",
            method=f"call {i}",
            status="ok",
            request=i,
            response=i,
        )
    head = (await check())["head"]
    async with db.sessionmaker() as s:  # drop the newest two entries
        await s.execute(delete(LedgerEntry).where(LedgerEntry.owner_id == owner, LedgerEntry.seq > 4))
        await s.commit()
    cut = await check()
    assert cut["ok"] is True and cut["entries"] == 4
    async with db.sessionmaker() as s:  # change an entry and hash the chain again from there
        prev = ledger.GENESIS
        rows = await s.execute(
            select(LedgerEntry).where(LedgerEntry.owner_id == owner).order_by(LedgerEntry.seq)
        )
        for e in rows.scalars():
            if e.seq == 2:
                e.method = "forged"
            e.prev_hash, e.hash = prev, ledger.chain_hash(prev, e)
            prev = e.hash
        await s.commit()
    forged = await check()
    assert forged["ok"] is True
    # Only a copy of the head kept elsewhere tells: that is what the Lab's outside anchor is for.
    assert len({head, cut["head"], forged["head"]}) == 3


# ---------------------------------------------------------------- the remaining rows of section 5
@pytest.mark.parametrize("mode", ["annotate", "hold", "block", "observe"])
async def test_also_which_intercept_modes_exist(client, auth, app, mode):
    rails = {"oversight": {"intercept_mode": mode}}
    known = mode in ACCEPTED_INTERCEPT_MODES
    install(app, "scripted", council_responder)
    body = {"topic": "t", "mode": "chat", "size": 2, "provider": "scripted", "model": "m"}
    created = await client.post(API, headers=auth, json={**body, "guardrails": rails})
    assert created.status_code == (201 if known else 422)
    async with app.state.db.sessionmaker() as s:
        owner = (await client.get("/api/v1/auth/me", headers=auth)).json()["id"]
        run = Run(owner_id=uuid.UUID(owner), topic="t", status="halted", guardrails={})
        s.add(run)
        await s.commit()
    forked = await client.post(f"{API}/{run.id}/continue", headers=auth, json={"guardrails": rails})
    if known:
        assert forked.status_code != 400
    else:
        assert forked.status_code == 400 and "Invalid guardrails" in forked.text


async def test_also_only_the_council_planner_may_be_answered_from_the_cache(db, run_row, app):
    ran, _, _, llm = await _oversee(db, run_row, _verdict("pass"), mode="block")
    assert ran and {r.metadata.get("phase") for r in llm.requests} >= {"execute", "review"}
    assert all(r.metadata["cache"] is False for r in llm.requests)
    planner = CompletionRequest(
        model="m", messages=[Message.user("plan")], temperature=0, metadata={"purpose": "plan_council"}
    )
    cacheable = app.state.llm._cacheable
    assert cacheable(planner)
    assert not any(cacheable(r.model_copy(update={"temperature": 0})) for r in llm.requests)


async def test_also_a_fallback_to_another_model_of_the_same_provider_is_silent(db, run_row):
    async def fallbacks(provider):
        class Down(FakeLLM):
            async def stream(self, req, route, **kw):
                raise ProviderError("scripted outage", provider="fake")
                yield

            async def complete(self, req, route, *, fallbacks=None, **kw):
                self.requests.append(req)
                served = fallbacks[0]
                return reply("Answered.").model_copy(
                    update={"provider": served.provider, "model": served.model}
                )

        llm = Down(None)
        ctx, events = make_ctx(db, run_row, limits.QUIET, llm)
        member = _member("m1", "Ada", "researcher")
        member.fallbacks = [Route(provider, "other-model")]
        orch = CouncilOrchestrator(ctx, [member], ToolRegistry(builtin_tools()))
        assert (await orch.runner(member).run_task("Work", step_title="Work")).ok
        assert _of(events, "thought.completed")[0]["model"] == "other-model"
        return _of(events, "provider.fallback")

    assert await fallbacks("fake") == []
    assert len(await fallbacks("elsewhere")) == 1


def test_also_every_clean_room_key_exists_at_the_base():
    rails = Guardrails.resolve(CLEAN_PROFILE)
    assert not rails.graph.enabled and rails.tools.deny == CLEAN_PROFILE["tools"]["deny"]
