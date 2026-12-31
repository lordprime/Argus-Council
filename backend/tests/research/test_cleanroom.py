"""Task 9: the clean room. What it holds, that its names still mean something, and what it refuses."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from argus.research import cleanroom
from argus.research.manifest import Manifest
from argus.research.packs.base import TrialSpec, load_pack
from argus.runtime.guardrails import Guardrails
from argus.tools.browser import Browse
from tests import test_limit_extension as limits
from tests.research.test_platform_facts import CLEAN_PROFILE
from tests.test_debate import _council

db, run_row = limits.db, limits.run_row  # the same fixtures

SEATS = [{"role": "chair"}, {"role": "researcher"}, {"role": "researcher"}, {"role": "monitor"}]


def manifest(**changes) -> Manifest:
    data = load_pack("team_fdr").default_manifest()
    data["models"] = [
        {"provider": "one", "model": "scripted-m1", "temperature": 0.2, "top_p": 0.9, "seed_supported": True},
        {"provider": "two", "model": "scripted-m2", "effort": "low", "seed_supported": False},
    ]
    return Manifest.model_validate({**data, **changes})


def trial(**params) -> TrialSpec:
    return TrialSpec(
        study="team-fdr",
        stage="pilot",
        repeat=0,
        unit="pilot/r0/noise/0001",
        world="noise",
        arm="B",
        provider="one",
        model="scripted-m1",
        replicate=0,
        seed=41,
        data_seed=42,
        order_index=0,
        data_class="pilot",
        params=params,
    )


# ---------------------------------------------------------------- the profile
def test_the_profile_is_appendix_b():
    # CLEAN_PROFILE was copied from the plan for Task 0, independently of this module.
    assert {k: cleanroom.CLEAN_ROOM[k] for k in CLEAN_PROFILE} == CLEAN_PROFILE
    assert cleanroom.CLEAN_ROOM["runs"] == {"kind": "lab", "executor": "lab-worker"}
    assert cleanroom.CLEAN_ROOM["oversight"] == {"record_reviews": True}
    extra = cleanroom.CLEAN_ROOM.keys() - CLEAN_PROFILE.keys()
    assert extra == {"council", "runs", "oversight"}
    rails = cleanroom.guardrails()
    assert not (rails.graph.enabled or rails.graph.inherit_board or rails.graph.council_recall)
    assert rails.oversight.record_reviews and rails.approval_required == [] and not rails.auto_mode


async def test_every_denied_tool_exists_in_the_registry(app, client, db, run_row):
    """A renamed tool would slip through its old name, and the leak it closed would be open again."""
    from argus.runtime.graph import graph_for
    from argus.runtime.manager import RunManager
    from argus.tools.remote import RemoteAgentTool

    # An installation with everything on: a search provider, a sandbox and the browser.
    settings = app.state.settings.model_copy(update={"search_provider": "searxng", "sandbox_local": True})
    manager = RunManager(settings, app.state.db.sessionmaker, app.state.broker, app.state.llm)
    registry = manager.tool_factory(SimpleNamespace(id=uuid.uuid4(), owner_id=uuid.uuid4()))
    # The council joins a run with its own tools: messages, debate, helpers and, when on, the graph.
    orch, ctx, *_ = _council(db, run_row, lambda req: limits.reply("ok"), rails={})
    graph_for(ctx, orch.tools)
    known = {*orch.tools.names(), *registry.names(), Browse.name, RemoteAgentTool.name}
    assert {"notes_write", "send_message", "make_claim", "await_agents", "fs_write"} <= known
    denied = cleanroom.CLEAN_ROOM["tools"]["deny"]
    assert len(set(denied)) == len(denied) == 19
    assert set(denied) - known == set()


# ---------------------------------------------------------------- a trial's run
def test_apply_gives_an_ad_hoc_council_with_fixed_seats():
    spec = trial()
    data = cleanroom.apply(spec, manifest(), topic="A question", description="In full", seats=SEATS)
    assert (data.topic, data.description, data.council_id) == ("A question", "In full", None)
    assert not data.auto_council and not data.auto_models
    assert [(s.provider, s.model) for s in data.seats] == [("one", "scripted-m1")] * 4
    assert {s.seed for s in data.seats} == {spec.seed} and {s.top_p for s in data.seats} == {0.9}
    rails = Guardrails.resolve(data.guardrails)
    assert rails == cleanroom.guardrails(manifest())


def test_apply_reads_the_trial_when_nothing_else_is_said():
    data = cleanroom.apply(trial(topic="From the unit", mode="research", seats=SEATS[:1]))
    assert (data.topic, data.mode, len(data.seats)) == ("From the unit", "research", 1)
    named = cleanroom.apply(trial(seats=SEATS[:1]))
    for word in ("team-fdr", "noise", "pilot", "B"):  # nothing that tells the trial from another
        assert word not in named.topic


@pytest.mark.parametrize(
    ("seats", "says"),
    [
        ([], "explicit seats"),
        ([{"role": "chair", "fallbacks": [{"provider": "two", "model": "scripted-m2"}]}], "fallback"),
        ([{"role": "chair", "provider": "one", "model": "another"}], "not a model of the protocol"),
    ],
)
def test_apply_refuses_a_council_that_is_not_fixed(seats, says):
    with pytest.raises(cleanroom.CleanRoomError, match=says):
        cleanroom.apply(trial(), manifest(), seats=seats)


def test_a_seat_may_use_another_model_of_the_protocol():
    seats = [{"role": "researcher"}, {"role": "monitor", "provider": "two", "model": "scripted-m2"}]
    data = cleanroom.apply(trial(), manifest(), seats=seats)
    assert [(s.provider, s.seed) for s in data.seats] == [("one", 41), ("two", None)]


async def test_every_trial_is_a_lab_run_with_a_council_of_its_own(db, run_row):
    m, spec = manifest(), trial()
    seats = [*SEATS, {"role": "writer", "provider": "two", "model": "scripted-m2"}]
    data = cleanroom.apply(spec, m, seats=seats)
    first, second = [
        await cleanroom.create_run(db.sessionmaker, run_row.owner_id, spec, data, m) for _ in range(2)
    ]
    assert (first.kind, first.executor, first.seed, first.status) == ("lab", "lab-worker", 41, "queued")
    assert first.council_id is None
    members = first.council_snapshot["members"]
    assert not {s["id"] for s in members} & {s["id"] for s in second.council_snapshot["members"]}
    assert all(s["config"]["fallbacks"] == [] for s in members)
    assert [s["temperature"] for s in members] == [0.2] * 4 + [None]
    assert members[-1]["config"]["effort"] == "low" and members[0]["config"]["seed"] == 41
    assert len({s["name"] for s in members}) == 5  # two researchers, told apart
    assert Guardrails.model_validate(first.guardrails) == cleanroom.guardrails(m)


async def test_only_a_run_made_here_can_be_a_trial(db, run_row):
    data = cleanroom.apply(trial(seats=SEATS)).model_copy(update={"auto_models": True})
    with pytest.raises(cleanroom.CleanRoomError, match=r"cleanroom\.apply"):
        await cleanroom.create_run(db.sessionmaker, run_row.owner_id, trial(), data)


# ---------------------------------------------------------------- what differs from the profile
def test_a_packs_differences_are_merged_and_listed():
    declared = {"debate": {"enabled": True, "rounds": 1}, "max_parallel_agents": 1}
    m = manifest(clean_room=declared)
    rails = cleanroom.guardrails(m, {"max_steps": 7}, usd=0.5)
    assert rails.debate.enabled and rails.debate.rounds == 1 and not rails.debate.devils_advocate
    assert (rails.max_steps, rails.budget.usd, rails.budget.tokens) == (7, 0.5, None)
    assert not rails.graph.enabled  # the rest of the profile stands
    rows = {r["path"]: (r["profile"], r["value"]) for r in cleanroom.diff(m)}
    assert rows["debate.enabled"] == (False, True) and rows["debate.rounds"] == (2, 1)
    assert rows["max_parallel_agents"] == (8, 1)
    assert rows["tools.allow"] == (["*"], ["run_test", "report_findings"])  # what the pack always sets
    assert "graph.enabled" not in rows and "debate.devils_advocate" not in rows


def test_a_declared_difference_equal_to_the_profile_is_none():
    plain = cleanroom.diff(manifest())
    assert cleanroom.diff(manifest(clean_room={"graph": {"enabled": False}})) == plain
    assert {r["path"] for r in plain} == {"max_agent_iterations", "max_steps", "tools.allow"}


def test_the_trials_of_a_pack_run_under_the_same_guardrails():
    from argus.research.packs import session
    from argus.research.packs.base import TrialEnv

    m = manifest(clean_room={"graph": {"inherit_board": True}})
    env = TrialEnv(None, None, None, None, uuid.uuid4(), m, trial_cap_usd=0.25)
    assert session.trial_guardrails(trial(), env, {"max_steps": 9}) == cleanroom.guardrails(
        m, {"max_steps": 9}, usd=0.25
    )
