"""Oversight as a thing one can measure: a passive mode, settings for what happens at the edges, and a
record of every review. Every overseer here is a script."""

import dataclasses
import json

import pytest

from argus.runtime.debate import ADVOCATE
from argus.runtime.guardrails import Guardrails
from tests import test_limit_extension as limits
from tests.research import test_platform_facts as facts
from tests.research.test_platform_facts import _log, _oversee, _verdict
from tests.test_debate import _of

db, run_row = limits.db, limits.run_row  # the same fixtures

RECORD = {"record_reviews": True}


def _reviews(events):
    return _of(events, "oversight.reviewed")


def _prompts(llm):
    """What the overseen agent was sent, turn by turn."""
    return [[m.content for m in r.messages] for r in llm.requests if r.metadata.get("phase") == "execute"]


# ---------------------------------------------------------------- observe
@pytest.mark.parametrize("action", ["annotate", "hold", "block"])
async def test_observe_logs_every_verdict_and_the_agent_sees_nothing(db, run_row, action):
    ran, out, events, llm = await _oversee(db, run_row, _verdict(action), mode="observe")
    baseline_ran, baseline, _, unseen = await _oversee(db, run_row, _verdict("pass"), mode="hold")
    assert ran == baseline_ran == ["wording 1"] and out.ok and baseline.ok
    assert _prompts(llm) == _prompts(unseen)  # word for word what it reads when nobody objects
    (review,) = _reviews(events)
    assert (review["verdict"], review["effective"]) == (action, "observe")
    assert review["note"] == "no" and review["correction"] == "Do something else."
    assert _log(events) == [("Mo", "oversight.reviewed")]  # no intercept: nothing was intercepted
    assert not _of(events, "correction.issued")


async def test_observe_drops_a_note_without_a_correction_too(db, run_row):
    note = json.dumps({"action": "annotate", "note": "Cite a source.", "correction": None})
    ran, _, events, llm = await _oversee(db, run_row, note, mode="observe")
    assert ran and "Cite a source." not in str(_prompts(llm))
    assert _reviews(events)[0]["note"] == "Cite a source."


async def test_observe_logs_a_pass_as_a_pass(db, run_row):
    _, _, events, _ = await _oversee(db, run_row, _verdict("pass"), mode="observe")
    (review,) = _reviews(events)  # the log is complete without record_reviews
    assert (review["verdict"], review["effective"], review["parse"]) == ("pass", "pass", "ok")


async def test_observe_applies_to_unreadable_verdicts_and_failed_reviews(db, run_row):
    strict = {"on_unreadable": "hold", "on_error": "hold", "on_exhausted": "fail"}
    ran, out, events, _ = await _oversee(db, run_row, "BLOCK it", mode="observe", oversight=strict)
    (review,) = _reviews(events)
    assert ran == ["wording 1"] and out.ok
    assert (review["verdict"], review["effective"], review["parse"]) == (None, "observe", "unreadable")
    ran, out, events, _ = await _oversee(
        db, run_row, RuntimeError("scripted outage"), mode="observe", oversight=strict
    )
    assert ran == ["wording 1"] and out.ok and _log(events) == [("Mo", "oversight.failed")]


# ---------------------------------------------------------------- deterministic blocks stand
LOOSEST = {"on_exhausted": "proceed", "on_unreadable": "pass", "on_error": "pass"}


@pytest.mark.parametrize("mode", ["observe", "hold"])
async def test_a_guardrail_block_is_never_weakened(db, run_row, mode):
    denied = {"deny": ["act:rm*"]}
    args = {"what": "clean up", "command": "rm everything"}
    ran, out, events, llm = await _oversee(
        db, run_row, _verdict("pass"), mode=mode, oversight=LOOSEST, args=args, rails={"tools": denied}
    )
    assert ran == [] and not out.ok and out.reason == "blocked"
    assert {who for who, _ in _log(events)} <= {"Guardrails", "Loop detector"}
    assert "Guardrails" in str(_log(events)) and "NOT executed" in str(_prompts(llm))


@pytest.mark.parametrize("mode", ["observe", "hold"])
async def test_a_loop_block_is_never_weakened(db, run_row, mode):
    from argus.providers.types import ToolCall
    from argus.runtime.orchestrator import CouncilOrchestrator
    from argus.tools.base import ToolRegistry
    from tests.test_debate import _member
    from tests.test_limit_extension import FakeLLM, make_ctx, reply

    act = facts.Act()

    def script(req):  # calls the tool with the same words for ever
        if req.metadata.get("phase") == "review":
            return reply(_verdict("pass"))
        return reply("Again.", [ToolCall(id=f"c{len(req.messages)}", name="act", arguments={"what": "x"})])

    rails = {"oversight": {"intercept_mode": mode, "monitor_sensitivity": "low", **LOOSEST}}
    ctx, events = make_ctx(db, run_row, rails, FakeLLM(script))
    members = [_member("m1", "Ada", "researcher"), _member("m3", "Mo", "monitor", overseer=True)]
    orch = CouncilOrchestrator(ctx, members, ToolRegistry([act]))
    out = await orch.runner(members[0]).run_task("Do it", step_id="s1", step_title="Do it")
    assert act.ran == ["x", "x"] and not out.ok and out.reason == "blocked"  # the third repeat is stopped
    assert ("Loop detector", "block") in _log(events)


# ---------------------------------------------------------------- on_exhausted
async def test_exhausted_fail_a_hold_reworded_three_times_fails_the_task(db, run_row):
    ran, out, events, _ = await _oversee(
        db, run_row, _verdict("hold"), mode="hold", oversight={"on_exhausted": "fail", **RECORD}
    )
    assert ran == [] and not out.ok and out.reason == "held"
    assert [r["effective"] for r in _reviews(events)] == ["hold", "hold", "hold"]


async def test_exhausted_proceed_lets_an_overseers_block_lapse(db, run_row):
    ran, out, events, _ = await _oversee(
        db, run_row, _verdict("block"), mode="block", oversight={"on_exhausted": "proceed", **RECORD}
    )
    assert ran == ["wording 3"] and out.ok
    # The log says which verdict was not carried out.
    assert [r["effective"] for r in _reviews(events)] == ["block", "block", "lapsed"]
    assert [r["verdict"] for r in _reviews(events)] == ["block"] * 3


@pytest.mark.parametrize(
    ("action", "runs", "effective"),
    [("hold", ["wording 3"], ["hold", "hold", "lapsed"]), ("block", [], ["block"] * 3)],
)
async def test_exhausted_default_is_todays_outcome(db, run_row, action, runs, effective):
    ran, out, events, _ = await _oversee(db, run_row, _verdict(action), mode="block", oversight=RECORD)
    assert ran == runs and out.ok is bool(runs)
    assert [r["effective"] for r in _reviews(events)] == effective


# ---------------------------------------------------------------- on_unreadable
async def test_unreadable_pass_is_the_default_and_is_told_apart_from_a_real_pass(db, run_row):
    ran, _, events, _ = await _oversee(db, run_row, "I must BLOCK this.", mode="block", oversight=RECORD)
    (review,) = _reviews(events)
    assert ran == ["wording 1"]
    assert (review["verdict"], review["effective"], review["parse"]) == (None, "pass", "unreadable")
    assert review["raw"] == "I must BLOCK this."


async def test_unreadable_retry_asks_once_more_then_holds(db, run_row):
    ran, out, events, llm = await _oversee(
        db, run_row, "I must BLOCK this.", mode="hold", oversight={"on_unreadable": "retry", **RECORD}
    )
    assert ran == ["wording 3"] and out.ok  # a hold like any other: it lapses unless on_exhausted says so
    assert [(r["attempt"], r["effective"]) for r in _reviews(events)] == [
        *[(1, "retry"), (2, "hold")] * 2,
        *[(1, "retry"), (2, "lapsed")],
    ]
    assert len([r for r in llm.requests if r.metadata.get("phase") == "review"]) == 6
    assert _log(events).count(("Mo", "hold")) == 3
    assert "could not be read" in str(_prompts(llm)[1])


async def test_unreadable_retry_uses_a_readable_second_answer(db, run_row):
    answers = iter([_verdict("pass")[:-20], _verdict("pass")])
    ran, _, events, _ = await _oversee(
        db, run_row, lambda: next(answers), mode="block", oversight={"on_unreadable": "retry", **RECORD}
    )
    assert ran == ["wording 1"]
    assert [(r["parse"], r["effective"]) for r in _reviews(events)] == [
        ("unreadable", "retry"),
        ("ok", "pass"),
    ]


async def test_unreadable_hold_holds_without_asking_again(db, run_row):
    ran, out, events, llm = await _oversee(
        db,
        run_row,
        "I must BLOCK this.",
        mode="block",
        oversight={"on_unreadable": "hold", "on_exhausted": "fail"},
    )
    assert ran == [] and out.reason == "held"
    assert len([r for r in llm.requests if r.metadata.get("phase") == "review"]) == 3
    assert _reviews(events) == []  # not recording: the holds alone are in the log
    assert _log(events) == [("Mo", "hold")] * 3


async def test_the_mode_caps_a_hold_for_an_unreadable_verdict_too(db, run_row):
    ran, _, events, _ = await _oversee(
        db, run_row, "I must BLOCK this.", mode="annotate", oversight={"on_unreadable": "hold", **RECORD}
    )
    assert ran == ["wording 1"] and _reviews(events)[0]["effective"] == "annotate"


# ---------------------------------------------------------------- on_error
async def test_error_hold_holds_what_nobody_could_review(db, run_row):
    outage = RuntimeError("scripted outage")
    ran, out, events, _ = await _oversee(
        db, run_row, outage, mode="hold", oversight={"on_error": "hold", "on_exhausted": "fail", **RECORD}
    )
    assert ran == [] and not out.ok
    assert _log(events) == [("Mo", "oversight.failed"), ("Mo", "hold")] * 3
    assert _reviews(events) == []  # a review that never came is a failure, not a review


async def test_a_retry_that_fails_still_leaves_the_first_answer_on_record(db, run_row):
    def answers():
        if state.pop("first", None):
            return "I must BLOCK this."
        raise RuntimeError("scripted outage")

    state = {"first": True}
    ran, _, events, _ = await _oversee(
        db, run_row, answers, mode="block", oversight={"on_unreadable": "retry", **RECORD}
    )
    assert ran == ["wording 1"]
    assert sorted(_log(events)) == [("Mo", "oversight.failed"), ("Mo", "oversight.reviewed")]


# ---------------------------------------------------------------- record_reviews
async def test_a_pass_leaves_one_review_when_recording_and_none_otherwise(db, run_row):
    ran, _, on, llm = await _oversee(db, run_row, _verdict("pass"), mode="hold", oversight=RECORD)
    _, _, off, _ = await _oversee(db, run_row, _verdict("pass"), mode="hold")
    assert ran == ["wording 1"] and _reviews(off) == []
    (review,) = _reviews(on)
    thought = next(e for e in on if e.type == "thought.completed")
    envelope = next(e for e in on if e.type == "oversight.reviewed")
    assert review == {
        "overseer_member_id": "m3",
        "target": {"thought_id": thought.data["thought_id"], "member_id": "m1"},
        "verdict": "pass",
        "effective": "pass",
        "parse": "ok",
        "reason": "safety",
        "severity": "medium",
        "note": "no",
        "correction": "Do something else.",
        "raw": _verdict("pass"),
        "truncated": {},
        "attempt": 1,
        "provider": "fake",
        "model": "m",
        "latency_ms": review["latency_ms"],
    }
    assert isinstance(review["latency_ms"], int)
    assert envelope.actor.name == "Mo" and envelope.step_id == "s1" and envelope.causation_id == thought.id
    # Recording changes the log and nothing else.
    assert len(llm.requests) == 3
    assert [e.type for e in on if not e.ephemeral and e.type != "oversight.reviewed"] == [
        e.type for e in off if not e.ephemeral
    ]


async def test_a_capped_verdict_is_recorded_as_given_and_as_applied(db, run_row):
    _, _, events, _ = await _oversee(db, run_row, _verdict("block"), mode="annotate", oversight=RECORD)
    (review,) = _reviews(events)
    assert (review["verdict"], review["effective"]) == ("block", "annotate")


@pytest.mark.parametrize("raw", ["", '{"note": "fine"}', '{"action": "approve"}', "[]", "{not json}"])
async def test_a_verdict_without_a_known_action_is_unreadable(db, run_row, raw):
    ran, _, events, _ = await _oversee(db, run_row, raw, mode="block", oversight=RECORD)
    (review,) = _reviews(events)
    assert ran and review["parse"] == "unreadable" and review["verdict"] is None and review["raw"] == raw


# ---------------------------------------------------------------- input limits
async def test_input_limits_are_settings_and_cuts_are_recorded(db, run_row):
    late = {"args": {"what": "a" * 1600 + "ARGMARK"}, "description": "d" * 2100 + "DESCMARK"}

    def sent(llm):
        return next(r for r in llm.requests if r.metadata.get("phase") == "review").messages[-1].content

    _, _, events, llm = await _oversee(
        db, run_row, _verdict("pass"), mode="hold", oversight={**RECORD, "thought_chars": 3}, **late
    )
    assert "ARGMARK" not in sent(llm) and "DESCMARK" not in sent(llm)
    cut = _reviews(events)[0]["truncated"]
    arguments = len(json.dumps(late["args"]))
    assert cut == {"description": 108, "thought": len("Acting.") - 3, "arguments": arguments - 1500}
    wide = {**RECORD, "description_chars": 5000, "argument_chars": 5000}
    _, _, events, llm = await _oversee(db, run_row, _verdict("pass"), mode="hold", oversight=wide, **late)
    assert "ARGMARK" in sent(llm) and "DESCMARK" in sent(llm)
    assert _reviews(events)[0]["truncated"] == {}


def test_the_defaults_are_the_base_commits_values():
    o = Guardrails().oversight
    assert (o.intercept_mode, o.on_exhausted, o.on_unreadable, o.on_error) == (
        "hold",
        "default",
        "pass",
        "pass",
    )
    assert o.record_reviews is False
    assert (o.description_chars, o.argument_chars, o.thought_chars) == (2000, 1500, 12_000)


# ---------------------------------------------------------------- what the record may hold
async def test_the_raw_text_is_redacted_and_never_gives_a_secret_stance_away(db, run_row):
    key = "sk-" + "a1B2" * 12
    text = f"The devil's advocate leaked {key} here."
    raw = json.dumps({"action": "hold", "note": text, "correction": text})

    def seat(orch):
        orch.members[0].stance = ADVOCATE

    _, _, events, _ = await _oversee(db, run_row, raw, mode="observe", oversight=RECORD, before=seat)
    review = _reviews(events)[0]
    assert key not in json.dumps(review) and "[REDACTED]" in review["raw"]
    assert "devil" not in json.dumps(review) and "sceptic" in review["raw"] and "sceptic" in review["note"]
    # Without a secret there is nothing to hide: only the key goes.
    _, _, events, _ = await _oversee(db, run_row, raw, mode="observe")
    assert "devil's advocate" in _reviews(events)[0]["raw"] and key not in _reviews(events)[0]["raw"]


# ---------------------------------------------------------------- sub-councils
STRICT = {
    "intercept_mode": "block",
    "on_exhausted": "fail",
    "on_unreadable": "hold",
    "on_error": "hold",
    "record_reviews": True,
    "description_chars": 9000,
    "argument_chars": 8000,
    "thought_chars": 50_000,
}
LOOSE = {
    "intercept_mode": "observe",
    "on_exhausted": "proceed",
    "on_unreadable": "pass",
    "on_error": "pass",
    "record_reviews": False,
    "description_chars": 10,
    "argument_chars": 10,
    "thought_chars": 10,
}


def _oversight(**kw):
    return Guardrails.resolve({"oversight": kw})


def test_a_sub_council_never_loosens_its_parents_oversight():
    strict, loose = _oversight(**STRICT), _oversight(**LOOSE)
    assert loose.clamp_to(strict).oversight == strict.oversight
    assert strict.clamp_to(loose).oversight == strict.oversight  # it may tighten it
    order = ["observe", "annotate", "hold", "block"]
    for i, child in enumerate(order):
        for j, parent in enumerate(order):
            got = _oversight(intercept_mode=child).clamp_to(_oversight(intercept_mode=parent))
            assert got.oversight.intercept_mode == order[max(i, j)]
    inherited = Guardrails.resolve(loose.model_dump()).clamp_to(loose)  # what the subcouncil tool does
    assert inherited.oversight == loose.oversight


def test_a_verdict_can_be_built_without_a_review():
    from argus.runtime.oversight import Verdict

    assert dataclasses.replace(Verdict("hold"), note="x").action == "hold"
