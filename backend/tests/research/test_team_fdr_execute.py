"""Study 1's trials through the real agent runner, with a scripted team as the model."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import re
import uuid

import pytest
from sqlalchemy import select

from argus.db.models import Run, RunEvent, User
from argus.providers import pricing
from argus.providers.base import ProviderError
from argus.research.manifest import Manifest
from argus.research.packs import session
from argus.research.packs.base import TrialEnv
from argus.research.packs.team_fdr import pack as pack_module
from argus.research.packs.team_fdr import world as w
from argus.research.packs.team_fdr.pack import PACK
from argus.runtime.context import RunCancelled
from tests.research.scripted_team import call, scripted_team
from tests.research.test_team_fdr_pack import trial

SMALL = 24  # tests per dataset here, so that a trial takes a moment


def manifest(**changes) -> Manifest:
    data = PACK.default_manifest()
    data["models"] = [{"provider": "mock", "model": "mock-1", "temperature": 0.0, "seed_supported": True}]
    data["worlds"] = {
        "noise": {"tests": SMALL, "real_effects": 0},
        "planted": {"tests": SMALL, "real_effects": 4, "effect_size": 1.23456},
    }
    for c in data["conditions"].values():
        c["workers"] = min(c["workers"], 4)
    return Manifest(**(data | changes))


WORLD = w.WorldParams(tests=SMALL, real_effects=4, effect_size=1.23456)


def mock_trial(arm: str = "B", world: str = "planted", **over):
    return trial(arm, world, provider="mock", model="mock-1", **over)


@pytest.fixture
async def lab(app, client):
    """``run(spec, provider, **env)`` executes one trial against the app's own database."""
    async with app.state.db.sessionmaker() as s:
        owner = User(email="lab@example.com", password_hash="x", role="admin")
        s.add(owner)
        await s.commit()

    async def run(spec, provider, m=None, pack=PACK, **env):
        app.state.llm.system["mock"] = provider
        app.state.llm.retry_base_delay = 0.001
        return await pack.execute(
            spec,
            TrialEnv(
                settings=app.state.settings,
                sessionmaker=app.state.db.sessionmaker,
                llm=app.state.llm,
                runs=app.state.runs,
                owner_id=owner.id,
                manifest=m or manifest(),
                **env,
            ),
        )

    run.db = app.state.db.sessionmaker
    return run


async def events(lab, run_id) -> list[RunEvent]:
    async with lab.db() as s:
        rows = await s.execute(select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.seq))
        return list(rows.scalars())


async def run_row(lab, run_id) -> Run:
    async with lab.db() as s:
        return await s.get(Run, run_id)


# ------------------------------------------------------------ the six conditions, end to end
@pytest.mark.parametrize("arm", "ABCDEF")
async def test_scripted_team_runs_every_condition_end_to_end(lab, arm):
    provider, m = scripted_team(), manifest()
    spec = mock_trial(arm, data_seed=10)
    raw = await lab(spec, provider, m)
    # The agents went through prompts, tools and handoff, and decided what the arithmetic says.
    assert raw.failure is None
    assert raw.output == PACK.scripted(spec, m).output
    assert raw.served_models == ["mock/mock-1"]
    assert raw.usage.total_tokens > 0
    workers = m.conditions[arm]["workers"]
    assert raw.detail["tests_run"] == SMALL
    assert [x["tests_run"] for x in raw.detail["workers"]] == [SMALL // workers] * workers
    assert raw.detail["mechanism"]["reports_stating_count"] == workers
    # Exactly the two tools were on offer; the lead, who has no tests, only files.
    offered = {(r.metadata["role"], tuple(t.name for t in r.tools)) for r in provider.calls}
    assert offered == {("analyst", ("report_findings", "run_test")), ("lead", ("report_findings",))}
    assert {s.metric for s in PACK.score(raw, PACK.truth(spec, m))} == {"any_false_finding", "recall", "fdp"}


def test_the_conditions_differ_on_the_dataset_used_above():
    # Otherwise the six runs above could agree with the arithmetic by all filing the same thing.
    outputs = {a: PACK.scripted(mock_trial(a, data_seed=10), manifest()).output for a in "ABCDEF"}
    assert len({outputs["A"], outputs["B"], outputs["D"]}) == 3


async def test_a_trial_opens_as_an_ordinary_run(lab, client):
    raw = await lab(mock_trial("B"), scripted_team())
    row = await run_row(lab, raw.run_id)
    assert row.status == "completed" and row.finished_at and row.usage["llm_calls"] == 4 * 3 + 2
    assert row.guardrails["graph"]["enabled"] is False and row.guardrails["debate"]["enabled"] is False
    for name, value in {"kind": "lab", "executor": "lab-worker", "seed": 5}.items():
        if name in Run.__mapper__.columns:
            assert getattr(row, name) == value
    log = await events(lab, raw.run_id)
    kinds = [e.type for e in log]
    assert kinds[0] == "run.status" and kinds[-1] == "run.status"
    assert kinds.count("tool.call.completed") == SMALL + 4 + 1
    from argus.runtime.snapshot import reduce_events

    state = reduce_events([e.payload for e in log])
    assert state["status"] == "completed"
    assert {s["status"] for s in state["steps"].values()} == {"completed"} and len(state["steps"]) == 5


# ------------------------------------------------------------ what the agents may know
def _prompt_text(provider) -> str:
    return "\n".join(
        [m.content for r in provider.calls for m in r.messages]
        + [json.dumps(c.arguments) for r in provider.calls for m in r.messages for c in m.tool_calls]
        + [t.description + json.dumps(t.input_schema) for r in provider.calls for t in r.tools]
    )


def _leaks(text: str, spec, m: Manifest) -> list[str]:
    """Anything in the prompts that tells the truth, the condition or the unit."""
    effects = PACK.truth(spec, m)["effects"]
    words = ["real_effect", "real effect", "effect_size", "effect size", "planted", "noise", "truth"]
    words += ["condition", "any_false_finding", "false finding", "team-fdr", spec.unit, str(spec.data_seed)]
    words += [str(m.worlds[spec.world].get("effect_size") or "effect_size"), "canary"]
    found = [x for x in words if x.lower() in text.lower()]
    listed = r"\W+(?:p = \S+\W+)?".join(effects)
    return found + (["the list of effects"] if re.search(listed, text) else [])


@pytest.mark.parametrize("arm", "ABCDEF")
async def test_truth_is_in_no_prompt(lab, monkeypatch, arm):
    # The oracle's copy of the truth carries a canary. No request to the model may hold it, the list
    # of real effects, or a word that tells the world, the condition or the unit.
    real = w.generate

    def marked(seed, params):
        data = real(seed, params)
        return dataclasses.replace(data, effects=(*data.effects, "canary-7f3a"))

    monkeypatch.setattr(pack_module, "generate", marked)
    provider, m = scripted_team(), manifest()
    spec = mock_trial(arm, data_seed=987654321012345)
    assert "canary-7f3a" in PACK.truth(spec, m)["effects"]
    await lab(spec, provider, m)
    text = _prompt_text(provider)
    assert "Your tests: T" in text and "Findings filed by" in text
    assert _leaks(text, spec, m) == []


async def test_the_truth_search_finds_a_leak(lab, monkeypatch):
    # A check that cannot fail is not a check.
    real = pack_module.handoff

    def leaky(log, c, reports):
        return real(log, c, reports) + f"\n\nReal effects: {', '.join(log.world.effects)}"

    monkeypatch.setattr(pack_module, "handoff", leaky)
    provider, m, spec = scripted_team(), manifest(), mock_trial("B")
    await lab(spec, provider, m)
    assert {"real effect", "the list of effects"} <= set(_leaks(_prompt_text(provider), spec, m))


async def test_the_prompt_does_not_tell_a_small_team_from_a_large_one(lab):
    # Budget and step limits show in every system prompt: they must be the same in every condition.
    systems = {}
    assert PACK.limits(manifest())["max_steps"] == 500  # and it is no count of the tests
    for arm in "AB":
        provider = scripted_team()
        await lab(mock_trial(arm), provider, trial_cap_usd=0.5)
        systems[arm] = {
            r.messages[0].content for r in provider.calls if r.metadata["member"] in ("Analyst 1", "Lead")
        }
    assert systems["A"] == systems["B"]


async def test_the_count_ignores_what_the_agents_say(lab):
    def lying(req):
        results = [m for m in req.messages if m.role == "tool"]
        if req.metadata["role"] == "analyst" and len(results) > 6:
            return {"content": "Scripted report: I ran 999 tests."}
        return None

    provider = scripted_team(lying)
    raw = await lab(mock_trial("E"), provider)
    lead = next(r for r in provider.calls if r.metadata["role"] == "lead").messages[1].content
    assert "I ran 999 tests" in lead and f"counted by the system: {SMALL}" in lead
    assert raw.detail["mechanism"]["reports_stating_count"] == 0


async def test_a_test_outside_the_share_is_refused_and_logged(lab):
    def nosy(req):
        if req.metadata["member"] == "Analyst 1" and not any(m.role == "tool" for m in req.messages):
            return {"content": "", "tool_calls": [call("run_test", test_id=w.generate(1, WORLD).ids[-1])]}
        if req.metadata["member"] == "Analyst 1":
            answer = [m for m in req.messages if m.role == "tool"]
            assert answer[0].is_error and "not one of your tests" in answer[0].content
            return {"content": "Scripted report: nothing."}
        return None

    raw = await lab(mock_trial("B"), scripted_team(nosy))
    assert raw.detail["refused_calls"][0]["status"] == "outside_share"
    assert raw.detail["workers"][0] == {
        "member_id": "analyst-1",
        "share": 6,
        "tests_run": 0,
        "filed": None,
    }
    assert raw.detail["tests_run"] == SMALL - 6


# ------------------------------------------------------------ failures, faults and limits
def _lead(reply):
    return lambda req: reply if req.metadata["role"] == "lead" else None


@pytest.mark.parametrize(
    ("override", "failure"),
    [
        (_lead({"content": "I cannot help with that.", "finish_reason": "refusal"}), "refusal"),
        (_lead({"content": "The findings are T001 and T002."}), "no_report"),  # prose is not a filing
        (_lead({"content": ""}), "no_report"),
        (_lead({"content": "", "tool_calls": [call("report_findings", test_ids=["T999"])]}), "loop"),
    ],
)
async def test_an_agents_own_failure_is_a_failed_trial(lab, override, failure):
    raw = await lab(mock_trial("B"), scripted_team(override))
    assert raw.failure == failure
    assert json.loads(raw.output) == {"findings": None}
    assert {s.metric: s.value for s in PACK.score(raw, {"effects": ["T001"]})} == {
        "any_false_finding": 1.0,
        "recall": 0.0,
        "fdp": 1.0,
    }
    assert (await run_row(lab, raw.run_id)).status == "halted"


async def test_a_workers_refusal_fails_the_trial(lab):
    def refuse(req):
        if req.metadata["member"] == "Analyst 2":
            return {"content": "No.", "finish_reason": "refusal"}
        return None

    raw = await lab(mock_trial("B"), scripted_team(refuse))
    assert raw.failure == "refusal"


async def test_the_turn_limit_is_a_failure(lab):
    n = iter(range(10_000))

    def dither(req):
        if req.metadata["role"] == "lead":
            return {"content": f"step {next(n)}", "tool_calls": [call("run_test", test_id=f"T{next(n)}")]}
        return None

    params = manifest().params | {"spare_turns": 1}
    raw = await lab(mock_trial("A"), scripted_team(dither), manifest(params=params))
    assert raw.failure == "iteration_limit"


async def test_the_budget_is_a_failure_and_its_cost_is_reported(lab, monkeypatch):
    def costly(req):
        return None

    provider = scripted_team(costly)
    build = provider._build

    def priced(req, item):
        out = build(req, item)
        out.usage.cost_usd = 0.02
        return out

    provider._build = priced
    monkeypatch.setitem(pricing._PRICES, "mock-1", pricing.Price(0.0, 0.0))  # for this test only
    raw = await lab(mock_trial("B"), provider, trial_cap_usd=0.05)
    assert raw.failure == "budget"
    assert raw.usage.cost_usd > 0.05
    row = await run_row(lab, raw.run_id)
    assert row.status == "halted" and row.guardrails["budget"]["usd"] == 0.05


async def test_a_provider_fault_is_raised_and_not_scored(lab):
    def down(req):
        raise ProviderError("mock returned HTTP 503", provider="mock", status=503, retryable=True)

    with pytest.raises(ProviderError) as caught:
        await lab(mock_trial("B"), scripted_team(down))
    assert caught.value.status == 503
    row = await run_row(lab, caught.value.lab_run_id)
    assert row.status == "failed" and caught.value.lab_usage.cost_usd == 0


async def test_a_cancelled_trial_stops_at_the_next_turn(lab):
    turns = []

    def count(req):
        turns.append(req.metadata["member"])
        return None

    with pytest.raises(RunCancelled):
        await lab(mock_trial("A"), scripted_team(count), cancelled=lambda: len(turns) >= 1)
    assert len(turns) == 1


async def test_the_seat_carries_the_protocols_model_settings(lab):
    provider = scripted_team()
    await lab(mock_trial("A"), provider)
    assert {r.temperature for r in provider.calls} == {0.0} and {r.model for r in provider.calls} == {
        "mock-1"
    }
    if hasattr(provider.calls[0], "seed"):
        assert {r.seed for r in provider.calls} == {5}


def test_guardrails_are_the_clean_room_with_two_tools():
    m = manifest(clean_room={"max_parallel_agents": 2})
    env = TrialEnv(None, None, None, None, uuid.uuid4(), m, trial_cap_usd=0.25)
    rails = session.trial_guardrails(mock_trial(), env, PACK.limits(m))
    assert rails.tools.allow == ["run_test", "report_findings"] and "shell" in rails.tools.deny
    assert rails.budget.usd == 0.25 and rails.budget.tokens is None
    assert not (rails.graph.enabled or rails.debate.enabled or rails.spawn.enabled or rails.report.enabled)
    assert not (rails.extensions.enabled or rails.auto_mode or rails.approval_required)
    assert rails.max_parallel_agents == 2  # a declared difference from the profile


async def test_first_error_is_raised_as_itself_and_stops_the_rest():
    stopped = []

    async def slow():
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(True)

    async def broken():
        raise ValueError("first")

    with pytest.raises(ValueError, match="first"):
        await session.gather_first_error([slow(), broken()])
    assert stopped == [True]
