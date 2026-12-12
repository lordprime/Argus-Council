"""Performance records: extraction from events, recording at run end, aggregates, ratings, the API."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from argus.db.models import AgentPerformance, PerformanceOutcome, Run, RunEvent, User
from argus.evaluation import METRICS_VERSION, aggregate
from argus.evaluation.extract import COUNT_KEYS, RunFacts, extract, scores_of, seats_from_snapshot
from argus.evaluation.recorder import extract_run, record_run
from tests.conftest import register_and_login

PERF = "/api/v1/performance"

SEATS = [
    {"id": "m-a", "name": "Ada", "role": "researcher", "provider": "alpha", "model": "a-1", "enabled": True},
    {"id": "m-b", "name": "Bo", "role": "critic", "provider": "beta", "model": "b-1", "enabled": True},
    {"id": "m-c", "name": "Cy", "role": "chair", "provider": "alpha", "model": "a-1", "enabled": True},
    {"id": "m-x", "name": "Off", "role": "writer", "provider": "alpha", "model": "a-1", "enabled": False},
]
A = {"kind": "agent", "member_id": "m-a", "name": "Ada", "role": "researcher"}
B = {"kind": "agent", "member_id": "m-b", "name": "Bo", "role": "critic"}
C = {"kind": "agent", "member_id": "m-c", "name": "Cy", "role": "chair"}
SYS = {"kind": "system"}


def scripted_events() -> list[tuple[str, dict, dict]]:
    """A small council run touching every metric family, as (type, actor, data)."""
    pos = "debate.position"
    return [
        ("phase.degraded", SYS, {"phase": "plan", "error": "provider down"}),
        (
            "run.plan",
            C,
            {"steps": [{"id": "s1", "assignee_member_id": "m-a"}, {"id": "s2", "assignee_member_id": "m-b"}]},
        ),
        (
            "thought.completed",
            A,
            {
                "text": "x" * 500,
                "tokens": {"in": 100, "out": 20},
                "cost_usd": 0.01,
                "latency_ms": 50,
                "finish": "stop",
                "model": "a-1",
                "provider": "alpha",
            },
        ),
        (
            "thought.completed",
            A,
            {
                "tokens": {"in": 50, "out": 10},
                "cost_usd": 0.005,
                "latency_ms": 30,
                "finish": "length",
                "model": "a-1",
            },
        ),
        (
            "thought.completed",
            B,
            {
                "tokens": {"in": 10, "out": 5},
                "cost_usd": 0.001,
                "latency_ms": 20,
                "finish": "stop",
                "model": "b-1",
            },
        ),
        (
            "tool.call.started",
            A,
            {"tool_call_id": "t1", "tool": "web_fetch", "args": {"url": "https://www.Example.com/a/"}},
        ),
        (
            "tool.call.completed",
            A,
            {
                "tool_call_id": "t1",
                "status": "ok",
                "result_preview": "see https://example.com/related",
                "duration_ms": 40,
            },
        ),
        ("citation.added", SYS, {"source_id": "src1", "n": 1, "url": "https://example.com/a", "title": "A"}),
        (
            "tool.call.started",
            A,
            {"tool_call_id": "t2", "tool": "web_fetch", "args": {"url": "https://down.test"}},
        ),
        (
            "tool.call.completed",
            A,
            {
                "tool_call_id": "t2",
                "status": "error",
                "result_preview": "connection refused",
                "duration_ms": 5,
            },
        ),
        ("task.completed", A, {"ok": True, "reason": "done"}),
        ("task.completed", B, {"ok": False, "reason": "refusal"}),
        ("step.status", A, {"step_id": "s1", "status": "done"}),
        ("step.status", B, {"step_id": "s2", "status": "failed", "reason": "provider error: 503"}),
        (
            "debate.claim",
            A,
            {
                "claim_id": "c1",
                "author_id": "m-a",
                "evidence": [{"source": "https://example.com/a"}],
                "confidence": 0.9,
            },
        ),
        (
            "debate.claim",
            A,
            {
                "claim_id": "c2",
                "author_id": "m-a",
                "evidence": [{"source": "https://made-up.test/x"}, {"source": "https://example.com/related"}],
                "confidence": 0.6,
            },
        ),
        ("debate.claim", B, {"claim_id": "c3", "author_id": "m-b", "evidence": [], "confidence": 0.5}),
        (
            "debate.challenge",
            B,
            {"challenge_id": "h1", "claim_id": "c2", "challenger_id": "m-b", "target_id": "m-a"},
        ),
        (
            "debate.response",
            A,
            {
                "challenge_id": "h1",
                "responder_id": "m-a",
                "stance": "concede",
                "evidence": [{"source": "[Source 1]"}],
            },
        ),
        (
            "debate.challenge",
            A,
            {"challenge_id": "h2", "claim_id": "c3", "challenger_id": "m-a", "target_id": "m-b"},
        ),
        (
            "debate.response",
            B,
            {
                "challenge_id": "h2",
                "responder_id": "m-b",
                "stance": "defend",
                "evidence": [{"source": "notes.md"}],
            },
        ),
        ("debate.resolution", A, {"challenge_id": "h2", "outcome": "accepted"}),
        ("debate.claim_status", SYS, {"claim_id": "c1", "status": "agreed"}),
        ("debate.claim_status", SYS, {"claim_id": "c2", "status": "conceded"}),
        (pos, A, {"member_id": "m-a", "round": 1, "stances": [{"claim_id": "c3", "stance": "object"}]}),
        (pos, B, {"member_id": "m-b", "round": 1, "stances": [{"claim_id": "c3", "stance": "endorse"}]}),
        (pos, C, {"member_id": "m-c", "round": 1, "stances": [{"claim_id": "c3", "stance": "endorse"}]}),
        (pos, A, {"member_id": "m-a", "round": 2, "stances": [{"claim_id": "c3", "stance": "endorse"}]}),
        (pos, B, {"member_id": "m-b", "round": 2, "stances": [{"claim_id": "c3", "stance": "endorse"}]}),
        (
            "vote.opened",
            C,
            {"vote_id": "v1", "options": [{"id": "approve"}, {"id": "revise"}, {"id": "abstain"}]},
        ),
        ("vote.cast", A, {"vote_id": "v1", "member_id": "m-a", "option_id": "approve"}),
        ("vote.cast", B, {"vote_id": "v1", "member_id": "m-b", "option_id": "revise"}),
        ("vote.cast", C, {"vote_id": "v1", "member_id": "m-c", "option_id": "approve"}),
        ("vote.closed", C, {"vote_id": "v1", "result_option_id": "approve"}),
        (
            "vote.opened",
            C,
            {"vote_id": "v2", "options": [{"id": "approve"}, {"id": "revise"}, {"id": "abstain"}]},
        ),
        ("vote.cast", A, {"vote_id": "v2", "member_id": "m-a", "option_id": "approve"}),
        (
            "vote.cast",
            B,
            {"vote_id": "v2", "member_id": "m-b", "option_id": "abstain", "rationale": "Provider error"},
        ),
        ("vote.cast", C, {"vote_id": "v2", "member_id": "m-c", "option_id": "approve"}),
        ("vote.closed", C, {"vote_id": "v2", "result_option_id": "approve"}),
        (
            "intercept.raised",
            C,
            {"target": {"thought_id": "th1", "member_id": "m-a"}, "reason": "loop", "action": "hold"},
        ),
        (
            "intercept.raised",
            C,
            {"target": {"thought_id": "th1", "member_id": "m-a"}, "reason": "drift", "action": "warn"},
        ),
        (
            "guardrail.violation",
            SYS,
            {"rule": "max_cost", "target": {"member_id": "m-a"}, "action": "halted"},
        ),
        ("provider.fallback", SYS, {"member_id": "m-b", "from": "beta", "to": "alpha"}),
        ("approval.requested", A, {"approval_id": "ap1", "member_id": "m-a"}),
        ("approval.resolved", SYS, {"approval_id": "ap1", "decision": "rejected"}),
    ]


def as_events(script):
    return [
        {"seq": i + 1, "type": t, "actor": actor, "data": data} for i, (t, actor, data) in enumerate(script)
    ]


def nonzero(counts):
    return {k: v for k, v in counts.items() if v}


# ---------------------------------------------------------------- extraction (pure)
def test_extract_counts_every_metric_family():
    facts = RunFacts("r1", "research", "halted", seats_from_snapshot({"members": SEATS}))
    ex = extract(facts, as_events(scripted_events()))
    recs = {r.seat.member_id: r for r in ex.records}
    assert set(recs) == {"m-a", "m-b", "m-c"}  # the disabled seat is left out
    a, b, c = recs["m-a"].counts, recs["m-b"].counts, recs["m-c"].counts
    assert set(a) == set(COUNT_KEYS)
    tool_errors = sum(v for k, v in a.items() if k.startswith("tool_err_"))
    assert nonzero(a) == {
        "thoughts": 2,
        "tokens_in": 150,
        "tokens_out": 30,
        "cost_usd": pytest.approx(0.015),
        "latency_ms": 80,
        "finish_length": 1,
        "tasks": 1,
        "tasks_ok": 1,
        "steps_assigned": 1,
        "steps_done": 1,
        "tool_calls": 2,
        "tool_ok": 1,
        "tool_error": 1,
        "tool_duration_ms": 45,
        next(k for k, v in a.items() if k.startswith("tool_err_") and v): 1,
        "claims": 2,
        "claims_with_evidence": 2,
        "claims_with_confidence": 2,
        "claims_upheld": 1,
        "claims_rejected": 1,
        # c1's URL was read, [Source 1] was recorded, example.com/related appeared in a tool result,
        # made-up.test was never seen.
        "citations": 4,
        "citations_checked": 4,
        "citations_valid": 3,
        "citations_fetched": 2,
        "citations_fabricated": 1,
        "challenges_raised": 1,
        "challenges_raised_settled": 1,
        "challenges_received": 1,
        "challenges_answered": 1,
        "challenges_conceded": 1,
        "calib_n": 2,
        "calib_p_sum": pytest.approx(1.5),
        "calib_y_sum": 1,
        "brier_sum": pytest.approx(0.01 + 0.36),
        "log_loss_sum": pytest.approx(0.105360516 + 0.916290732),
        "positions": 2,
        "stance_comparisons": 1,
        "stance_flips": 1,
        "stance_flips_to_majority": 1,
        "votes_cast": 2,
        "votes_counted": 2,
        "votes_with_result": 2,
        "votes_pivotal": 1,
        "intercepts_received": 2,
        "thoughts_intercepted": 1,
        "intercepts_loop": 1,
        "intercepts_hold": 1,
        "guardrail_violations": 1,
        "approvals_requested": 1,
        "approvals_rejected": 1,
        "blamed": 1,
    }
    assert tool_errors == 1
    assert nonzero(b) == {
        "thoughts": 1,
        "tokens_in": 10,
        "tokens_out": 5,
        "cost_usd": pytest.approx(0.001),
        "latency_ms": 20,
        "tasks": 1,
        "task_fail_refusal": 1,
        "steps_assigned": 1,
        "steps_failed": 1,
        "claims": 1,
        "claims_with_confidence": 1,
        "claims_unresolved": 1,
        "citations": 1,
        "citations_unchecked": 1,
        "challenges_raised": 1,
        "challenges_raised_settled": 1,
        "challenges_raised_upheld": 1,
        "challenges_received": 1,
        "challenges_answered": 1,
        "challenges_defended": 1,
        "positions": 2,
        "stance_comparisons": 1,
        "votes_cast": 2,
        "votes_abstained": 1,
        "votes_counted": 1,
        "provider_fallbacks": 1,
        "provider_errors": 3,  # the fallback, the failed step and the abstention
    }
    assert nonzero(c) == {
        "positions": 1,
        "votes_cast": 2,
        "votes_counted": 2,
        "votes_with_result": 2,
        "votes_pivotal": 1,
        "intercepts_issued": 2,
        "degraded_phases": 1,
    }
    assert recs["m-a"].calibration == [(0.9, 1), (0.6, 0)]
    assert recs["m-a"].models_used == {"alpha/a-1": 2}
    assert recs["m-a"].tools == {"web_fetch": 2}
    assert ex.run["degraded_phases"] == [{"phase": "plan", "error": "provider down"}]
    pairs = sorted((p.source_key, p.a_member_id, p.b_member_id, p.result) for p in ex.pairwise)
    assert pairs == [("h1", "m-b", "m-a", 1.0), ("h2", "m-a", "m-b", 0.0)]
    s = scores_of(a)
    assert s["fabricated_citation_rate"] == pytest.approx(0.25)
    assert s["brier"] == pytest.approx(0.185)
    assert s["claim_upheld_rate"] == 0.5 and s["concession_rate"] == 1.0
    assert scores_of(c)["task_success_rate"] is None


def test_extract_without_failure_blames_nobody_and_tolerates_junk():
    facts = RunFacts("r1", "chat", "completed", seats_from_snapshot({"members": SEATS}))
    ex = extract(facts, as_events(scripted_events()))
    assert all(r.counts["blamed"] == 0 for r in ex.records)
    junk = [
        {"type": "thought.completed", "actor": {}, "data": {}},
        {"type": "debate.claim_status", "data": {"claim_id": "nope"}},
        {"type": "debate.claim", "actor": A, "data": {"claim_id": "c9", "confidence": "very"}},
        {"type": "vote.cast", "data": {"vote_id": "missing"}},
        {"type": "tool.call.completed", "actor": A, "data": {"status": "weird"}},
        {"type": None},
    ]
    ex = extract(facts, junk)
    a = next(r for r in ex.records if r.seat.member_id == "m-a").counts
    assert a["claims"] == 1 and a["claims_with_confidence"] == 0 and a["tool_error"] == 1
    assert extract(RunFacts("r", "chat", "failed", []), []).records == []


def test_member_joined_adds_a_helper_seat():
    script = [
        (
            "member.joined",
            SYS,
            {
                "member": {
                    "id": "h-1",
                    "name": "Helper",
                    "role": "researcher",
                    "provider": "alpha",
                    "model": "a-2",
                }
            },
        ),
        ("thought.completed", {"kind": "agent", "member_id": "h-1"}, {"tokens": {"in": 3, "out": 1}}),
    ]
    ex = extract(RunFacts("r", "chat", "completed", []), as_events(script))
    (rec,) = ex.records
    assert (rec.seat.role, rec.seat.model, rec.seat.ephemeral) == ("researcher", "a-2", True)
    assert rec.counts["tokens_in"] == 3


# ---------------------------------------------------------------- recording (database)
async def owner_of(app, email="admin@example.com") -> uuid.UUID:
    async with app.state.db.sessionmaker() as s:
        return (await s.execute(select(User.id).where(User.email == email))).scalar_one()


async def insert_run(app, owner, *, status="completed", created_at=None, trashed=False, mode="research"):
    now = datetime.now(UTC)
    async with app.state.db.sessionmaker() as s:
        run = Run(
            owner_id=owner,
            topic="t",
            mode=mode,
            status=status,
            council_snapshot={"members": SEATS},
            created_at=created_at or now,
            trashed_at=now if trashed else None,
        )
        s.add(run)
        await s.commit()
        return run.id


async def insert_events(app, run_id, script):
    now = datetime.now(UTC)
    async with app.state.db.sessionmaker() as s:
        for i, (t, actor, data) in enumerate(script):
            s.add(
                RunEvent(
                    run_id=run_id,
                    seq=i + 1,
                    event_id=f"ev{i}",
                    type=t,
                    ts=now,
                    payload={"type": t, "seq": i + 1, "actor": actor, "data": data},
                )
            )
        await s.commit()


async def stored(app, run_id):
    async with app.state.db.sessionmaker() as s:
        records = (await s.scalars(select(AgentPerformance).where(AgentPerformance.run_id == run_id))).all()
        outcomes = (
            await s.scalars(select(PerformanceOutcome).where(PerformanceOutcome.run_id == run_id))
        ).all()
        return list(records), list(outcomes)


async def test_record_run_reads_stored_events_and_is_idempotent(client, auth, app):
    owner = await owner_of(app)
    run_id = await insert_run(app, owner, status="halted")
    await insert_events(app, run_id, scripted_events())
    assert await record_run(app.state.db.sessionmaker, run_id) == 3
    assert await record_run(app.state.db.sessionmaker, run_id) == 3  # recording again replaces
    records, outcomes = await stored(app, run_id)
    assert len(records) == 3 and len(outcomes) == 2
    a = next(r for r in records if r.member_id == "m-a")
    # thought.completed is read through JSON paths, without its text
    assert (a.tokens_in, a.tokens_out, a.latency_ms) == (150, 30, 80)
    assert a.cost_usd == pytest.approx(0.015)
    assert a.metrics_version == METRICS_VERSION and a.run_status == "halted"
    assert a.counts["blamed"] == 1 and a.counts["citations_fabricated"] == 1
    assert a.scores["brier"] == pytest.approx(0.185)
    assert a.context["calibration_pairs"] == [[0.9, 1], [0.6, 0]]
    assert a.context["tools"] == {"web_fetch": 2}
    h1 = next(o for o in outcomes if o.source_key == "h1")
    assert (h1.a_role, h1.a_model, h1.b_role, h1.b_model, h1.result) == (
        "critic",
        "beta/b-1",
        "researcher",
        "alpha/a-1",
        1.0,
    )
    # A status passed by the run manager wins over the stored one.
    await record_run(app.state.db.sessionmaker, run_id, status="completed")
    records, _ = await stored(app, run_id)
    assert {r.run_status for r in records} == {"completed"}
    assert all(r.counts["blamed"] == 0 for r in records)
    assert await record_run(app.state.db.sessionmaker, uuid.uuid4()) == 0


async def test_finished_run_is_recorded_end_to_end(client, auth, app):
    r = await client.post(
        "/api/v1/runs", headers=auth, json={"topic": "Solid-state batteries", "mode": "research"}
    )
    assert r.status_code == 201, r.text
    run_id = r.json()["id"]
    await app.state.runs.wait(uuid.UUID(run_id))
    run = (await client.get(f"/api/v1/runs/{run_id}", headers=auth)).json()
    assert run["status"] == "completed"
    body = (await client.get(f"{PERF}/runs/{run_id}", headers=auth)).json()
    seats = {m["id"] for m in run["council_snapshot"]["members"] if m.get("enabled", True)}
    assert {rec["member_id"] for rec in body["records"]} == seats
    totals = {
        k: sum(rec["counts"][k] for rec in body["records"]) for k in ("thoughts", "claims", "votes_cast")
    }
    assert all(v > 0 for v in totals.values()), totals
    assert sum(rec["tokens_in"] for rec in body["records"]) > 0
    # The mock council's claims cite example.org pages nobody fetched: caught as fabricated.
    assert sum(rec["counts"]["citations_fabricated"] for rec in body["records"]) >= 1
    assert body["outcomes"] and all(o["kind"] == "challenge" for o in body["outcomes"])
    evs = (await client.get(f"/api/v1/runs/{run_id}/events", headers=auth)).json()["events"]
    assert "performance.record_failed" not in {e["type"] for e in evs}
    assert evs[-1]["type"] == "run.status"

    before = len(body["records"])
    for _ in range(2):
        r = await client.post(f"{PERF}/runs/{run_id}/recompute", headers=auth)
        assert r.status_code == 200 and r.json()["records"] == before
    async with app.state.db.sessionmaker() as s:
        n = await s.scalar(
            select(func.count())
            .select_from(AgentPerformance)
            .where(AgentPerformance.run_id == uuid.UUID(run_id))
        )
    assert n == before


async def test_a_recording_failure_never_fails_the_run(client, auth, app, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr("argus.runtime.manager.record_run", broken)
    r = await client.post("/api/v1/runs", headers=auth, json={"topic": "t", "mode": "chat"})
    run_id = r.json()["id"]
    await app.state.runs.wait(uuid.UUID(run_id))
    assert (await client.get(f"/api/v1/runs/{run_id}", headers=auth)).json()["status"] == "completed"
    evs = (await client.get(f"/api/v1/runs/{run_id}/events", headers=auth)).json()["events"]
    failed = [e for e in evs if e["type"] == "performance.record_failed"]
    assert len(failed) == 1 and "disk on fire" in failed[0]["data"]["error"]
    assert evs[-1]["type"] == "run.status" and evs[-1]["data"]["status"] == "completed"
    assert (await client.get(f"{PERF}/runs/{run_id}", headers=auth)).json()["records"] == []
    # It can be recorded afterwards.
    monkeypatch.undo()
    assert (await client.post(f"{PERF}/runs/{run_id}/recompute", headers=auth)).json()["records"] > 0


async def test_run_endpoints_are_owner_scoped_and_need_a_finished_run(client, auth, app):
    owner = await owner_of(app)
    live = await insert_run(app, owner, status="running")
    r = await client.post(f"{PERF}/runs/{live}/recompute", headers=auth)
    assert r.status_code == 409
    other = await register_and_login(client, "other@example.com")
    assert (await client.get(f"{PERF}/runs/{live}", headers=other)).status_code == 404
    assert (await client.post(f"{PERF}/runs/{live}/recompute", headers=other)).status_code == 404
    assert (await client.get(f"{PERF}/runs/{uuid.uuid4()}", headers=auth)).status_code == 404
    assert (await client.get(f"{PERF}/aggregates")).status_code == 401


async def table_sizes(app) -> tuple[int, int]:
    async with app.state.db.sessionmaker() as s:
        return tuple(
            [
                await s.scalar(select(func.count()).select_from(m))
                for m in (AgentPerformance, PerformanceOutcome)
            ]
        )


async def test_a_live_run_returns_provisional_records_and_writes_nothing(client, auth, app):
    owner = await owner_of(app)
    run_id = await insert_run(app, owner, status="running")
    await insert_events(app, run_id, scripted_events())
    body = (await client.get(f"{PERF}/runs/{run_id}", headers=auth)).json()
    assert body["provisional"] is True and body["metrics_version"] == METRICS_VERSION
    assert [r["member_id"] for r in body["records"]] == ["m-c", "m-b", "m-a"]  # chair, critic, researcher
    assert all(r["id"] is None and r["run_status"] == "running" for r in body["records"])
    a = next(r for r in body["records"] if r["member_id"] == "m-a")
    assert (a["tokens_in"], a["tokens_out"]) == (150, 30)
    assert len(body["outcomes"]) == 2
    assert await table_sizes(app) == (0, 0)  # nothing written, however often it is read
    again = (await client.get(f"{PERF}/runs/{run_id}", headers=auth)).json()
    assert again["records"] == body["records"] and await table_sizes(app) == (0, 0)


async def test_live_records_match_what_recording_would_store(client, auth, app):
    owner = await owner_of(app)
    run_id = await insert_run(app, owner, status="running")
    await insert_events(app, run_id, scripted_events())
    live = (await client.get(f"{PERF}/runs/{run_id}", headers=auth)).json()
    async with app.state.db.sessionmaker() as s:
        run = await s.get(Run, run_id)
        assert run is not None
        records, _ = await extract_run(s, run)
        assert not s.new and not s.dirty  # transient: never added to the session
    assert len(records) == len(live["records"])
    await record_run(app.state.db.sessionmaker, run_id, status="running")
    done = (await client.get(f"{PERF}/runs/{run_id}", headers=auth)).json()
    assert done["provisional"] is True  # the run still runs, so the live view wins over stored rows
    async with app.state.db.sessionmaker() as s:
        run = await s.get(Run, run_id)
        run.status = "completed"
        await s.commit()
    await record_run(app.state.db.sessionmaker, run_id)
    stored_body = (await client.get(f"{PERF}/runs/{run_id}", headers=auth)).json()
    assert stored_body["provisional"] is False
    assert all(r["id"] for r in stored_body["records"])
    keep = ("member_id", "counts", "scores", "tokens_in", "tokens_out", "cost_usd", "latency_ms")
    pick = lambda body: [{k: r[k] for k in keep} for r in body["records"]]  # noqa: E731
    assert [r["context"]["tools"] for r in stored_body["records"]] == [
        r["context"]["tools"] for r in live["records"]
    ]
    assert pick(stored_body) == pick(live)
    assert stored_body["outcomes"] == live["outcomes"]


async def test_a_live_run_without_events_has_no_records(client, auth, app):
    owner = await owner_of(app)
    run_id = await insert_run(app, owner, status="queued")
    body = (await client.get(f"{PERF}/runs/{run_id}", headers=auth)).json()
    assert body["provisional"] is True and body["outcomes"] == []
    # Seats exist from the snapshot, with zero counts.
    assert all(r["tokens_in"] == 0 for r in body["records"])


def check_seat_stats(record):
    st = record["stats"]
    assert set(st["rates"]) == set(aggregate.RATES)
    for name, rate in st["rates"].items():
        assert rate["higher_is_better"] == aggregate._direction(aggregate.RATES[name].better)
        if rate["n"] == 0:
            assert rate["rate"] is rate["lo"] is rate["hi"] is None
        else:
            assert 0 <= rate["lo"] <= rate["rate"] <= rate["hi"] <= 1
    assert set(st["calibration"]) == {"n", "brier", "log_loss", "overconfidence", "ece", "auroc", "bins"}


async def test_live_records_carry_seat_stats(client, auth, app):
    owner = await owner_of(app)
    run_id = await insert_run(app, owner, status="running")
    await insert_events(app, run_id, scripted_events())
    body = (await client.get(f"{PERF}/runs/{run_id}", headers=auth)).json()
    assert body["provisional"] is True and body["records"]
    for rec in body["records"]:
        check_seat_stats(rec)
    assert await table_sizes(app) == (0, 0)


async def test_a_finished_run_returns_seat_stats_computed_from_stored_counts(client, auth, app):
    owner = await owner_of(app)
    seats = [
        ("ra", "researcher", "alpha", "a-1", counts(tasks=11, tasks_ok=9, _pairs=[[0.9, 1], [0.8, 0]])),
        ("cb", "critic", "beta", "b-1", counts(tasks=0)),
    ]
    run_id = await insert_records(app, owner, run_at=datetime.now(UTC), seats=seats)
    body = (await client.get(f"{PERF}/runs/{run_id}", headers=auth)).json()
    assert body["provisional"] is False
    by = {r["member_id"]: r for r in body["records"]}
    for rec in by.values():
        check_seat_stats(rec)
    task = by["ra"]["stats"]["rates"]["task_success_rate"]
    assert (task["k"], task["n"]) == (9, 11) and task["lo"] == pytest.approx(0.5230, abs=1e-3)
    assert by["ra"]["stats"]["calibration"]["n"] == 2 and len(by["ra"]["stats"]["calibration"]["bins"]) == 2
    assert by["cb"]["stats"]["rates"]["task_success_rate"]["rate"] is None
    assert by["cb"]["stats"]["calibration"]["bins"] == []


def test_seat_stats_survives_zero_missing_negative_and_junk_counts():
    empty = aggregate.seat_stats({}, None)
    assert set(empty["rates"]) == set(aggregate.RATES)
    for name, r in empty["rates"].items():  # blame_rate counts the record itself as one trial
        assert (r["n"], r["rate"]) == ((1, 0.0) if name == "blame_rate" else (0, None))
    assert empty["calibration"]["n"] == 0 and empty["calibration"]["brier"] is None
    assert empty["calibration"]["bins"] == []
    known = aggregate.seat_stats({"tasks": 11, "tasks_ok": 9}, [])["rates"]["task_success_rate"]
    assert (known["k"], known["n"]) == (9, 11)
    assert known["lo"] == pytest.approx(0.5230, abs=1e-3) and known["hi"] == pytest.approx(0.9487, abs=1e-3)
    absurd = aggregate.seat_stats(
        {
            "tasks": -5,
            "tasks_ok": -2,
            "tool_calls": 3,
            "tool_ok": 50,
            "claims": "x",
            "thoughts": float("nan"),
        },
        [[0.5, 1], [2, 1], [0.5, 7], "bad", [0.5], None],
    )
    assert absurd["rates"]["task_success_rate"]["n"] == 0
    tool = absurd["rates"]["tool_success_rate"]  # k above n is capped, so the interval stays in [0, 1]
    assert (tool["k"], tool["n"], tool["rate"]) == (3, 3, 1.0) and 0 <= tool["lo"] <= tool["hi"] <= 1
    assert absurd["calibration"]["n"] == 1


async def test_a_finished_run_returns_stored_records_not_provisional(client, auth, app):
    owner = await owner_of(app)
    run_id = await insert_run(app, owner, status="completed")
    await insert_events(app, run_id, scripted_events())
    empty = (await client.get(f"{PERF}/runs/{run_id}", headers=auth)).json()
    assert empty["provisional"] is False and empty["records"] == [] and empty["outcomes"] == []
    await record_run(app.state.db.sessionmaker, run_id)
    body = (await client.get(f"{PERF}/runs/{run_id}", headers=auth)).json()
    assert body["provisional"] is False and len(body["records"]) == 3 and len(body["outcomes"]) == 2


async def test_a_live_run_with_junk_events_still_answers(client, auth, app):
    owner = await owner_of(app)
    run_id = await insert_run(app, owner, status="running")
    await insert_events(
        app,
        run_id,
        [
            ("task.completed", {}, {}),
            ("vote.cast", {"kind": "agent", "member_id": "ghost"}, {"ballot": None}),
        ],
    )
    r = await client.get(f"{PERF}/runs/{run_id}", headers=auth)
    assert r.status_code == 200 and r.json()["provisional"] is True


# ---------------------------------------------------------------- aggregates, leaderboard, regressions
def counts(**values):
    out = dict.fromkeys(COUNT_KEYS, 0)
    out.update(values)
    return out


async def insert_records(app, owner, *, run_at, seats, outcomes=(), trashed=False):
    """A run with given seat records ``(member_id, role, provider, model, counts)`` and pairwise
    outcomes ``(a_member, b_member, result)``."""
    run_id = await insert_run(app, owner, created_at=run_at, trashed=trashed)
    by_id = {}
    async with app.state.db.sessionmaker() as s:
        for member_id, role, provider, model, c in seats:
            pairs = c.pop("_pairs", [])
            by_id[member_id] = (role, f"{provider}/{model}")
            s.add(
                AgentPerformance(
                    run_id=run_id,
                    owner_id=owner,
                    run_at=run_at,
                    run_status="completed",
                    mode="research",
                    member_id=member_id,
                    member_name=member_id,
                    role=role,
                    provider=provider,
                    model=model,
                    metrics_version=METRICS_VERSION,
                    cost_usd=c.get("cost_usd", 0),
                    counts=c,
                    scores=scores_of(c),
                    context={"calibration_pairs": pairs},
                )
            )
        for i, (a, b, result) in enumerate(outcomes):
            s.add(
                PerformanceOutcome(
                    run_id=run_id,
                    owner_id=owner,
                    run_at=run_at,
                    mode="research",
                    kind="challenge",
                    source_key=f"h{i}",
                    metrics_version=METRICS_VERSION,
                    a_member_id=a,
                    a_role=by_id[a][0],
                    a_model=by_id[a][1],
                    b_member_id=b,
                    b_role=by_id[b][0],
                    b_model=by_id[b][1],
                    result=result,
                )
            )
        await s.commit()
    return run_id


def two_seats(i, *, ok_a=3, cost_a=0.1, pairs=None):
    return [
        (
            "ra",
            "researcher",
            "alpha",
            "a-1",
            counts(tasks=3, tasks_ok=ok_a, thoughts=2, cost_usd=cost_a, _pairs=pairs or []),
        ),
        (
            "cb",
            "critic",
            "beta",
            "b-1",
            counts(tasks=3, tasks_ok=1, thoughts=2, cost_usd=0.3, latency_ms=100),
        ),
    ]


async def test_aggregates_add_exactly_with_intervals(client, auth, app):
    owner = await owner_of(app)
    now = datetime.now(UTC)
    for i in range(12):
        await insert_records(
            app,
            owner,
            run_at=now - timedelta(hours=i + 1),
            seats=two_seats(i, pairs=[[0.8, 1], [0.7, 1], [0.9, 0]]),
        )
    # Left out: a trashed run, an old run and another user's run.
    await insert_records(app, owner, run_at=now, seats=two_seats(0, ok_a=0), trashed=True)
    await insert_records(app, owner, run_at=now - timedelta(days=60), seats=two_seats(0, ok_a=0))
    other = await register_and_login(client, "other@example.com")
    await insert_records(
        app, await owner_of(app, "other@example.com"), run_at=now, seats=two_seats(0, ok_a=0)
    )

    r = await client.get(f"{PERF}/aggregates", params={"group_by": "role", "days": 30}, headers=auth)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["records"] == 24 and not body["truncated"]
    groups = {g["key"]: g for g in body["groups"]}
    assert [g["key"] for g in body["groups"]] == ["researcher", "critic"]  # best task success first
    research = groups["researcher"]["rates"]["task_success_rate"]
    assert (research["k"], research["n"], research["rate"], research["sufficient"]) == (36, 36, 1.0, True)
    critic = groups["critic"]["rates"]["task_success_rate"]
    assert (critic["k"], critic["n"]) == (12, 36) and critic["lo"] < 1 / 3 < critic["hi"]
    assert critic["lo"] == pytest.approx(0.2022, abs=1e-3) and critic["hi"] == pytest.approx(0.4967, abs=1e-3)
    cost = groups["critic"]["means"]["cost_usd"]
    assert cost["mean"] == pytest.approx(0.3) and cost["se"] == pytest.approx(0) and cost["n"] == 12
    assert groups["critic"]["ratios"]["latency_ms_per_thought"]["value"] == pytest.approx(50)
    calib = groups["researcher"]["calibration"]
    assert calib["pairs_kept"] == 36 and calib["sufficient"] and calib["ece"] is not None
    assert [(b["lo"], b["n"]) for b in calib["bins"]] == [(0.7, 12), (0.8, 12), (0.9, 12)]
    assert calib["bins"][0]["mean_y"] == 1.0 and groups["critic"]["calibration"]["bins"] == []
    assert groups["researcher"]["runs"] == 12 and groups["researcher"]["counts"]["tasks"] == 36
    assert "task_success_rate" in body["metrics"]["rates"]

    by_model = (await client.get(f"{PERF}/aggregates", params={"group_by": "model"}, headers=auth)).json()
    assert {g["key"] for g in by_model["groups"]} == {"alpha/a-1", "beta/b-1"}
    only = (await client.get(f"{PERF}/aggregates", params={"model": "beta/b-1"}, headers=auth)).json()
    assert [g["key"] for g in only["groups"]] == ["critic"]
    assert (
        await client.get(f"{PERF}/aggregates", params={"group_by": "nope"}, headers=auth)
    ).status_code == 422
    assert (await client.get(f"{PERF}/aggregates", params={"sort": "nope"}, headers=auth)).status_code == 400
    theirs = (await client.get(f"{PERF}/aggregates", headers=other)).json()
    assert theirs["records"] == 2


async def test_leaderboard_rates_models_from_pairwise_outcomes(client, auth, app):
    owner = await owner_of(app)
    now = datetime.now(UTC)
    for i in range(12):
        await insert_records(
            app,
            owner,
            run_at=now - timedelta(hours=i + 1),
            seats=two_seats(i),
            outcomes=[("ra", "cb", 1.0), ("cb", "ra", 0.0 if i % 2 else 1.0)],
        )
    body = (await client.get(f"{PERF}/leaderboard", params={"entity": "model"}, headers=auth)).json()
    assert body["outcomes"] == 24
    top, bottom = body["entries"]
    assert top["entity"] == "alpha/a-1" and not top["provisional"]
    assert top["wins"] == 18 and top["comparisons"] == 24 and top["runs"] == 12
    assert top["rating"] > 1000 > bottom["rating"]
    assert top["lo"] <= top["rating"] <= top["hi"]
    assert top["rank"] == 1
    again = (await client.get(f"{PERF}/leaderboard", params={"entity": "model"}, headers=auth)).json()
    assert again["entries"] == body["entries"]  # the bootstrap is seeded
    roles = (await client.get(f"{PERF}/leaderboard", params={"entity": "role"}, headers=auth)).json()
    assert roles["entries"][0]["entity"] == "researcher"


async def test_leaderboard_withholds_ratings_below_the_sample_gate(client, auth, app):
    owner = await owner_of(app)
    now = datetime.now(UTC)
    for i in range(3):
        await insert_records(
            app, owner, run_at=now - timedelta(hours=i + 1), seats=two_seats(i), outcomes=[("ra", "cb", 1.0)]
        )
    entries = (await client.get(f"{PERF}/leaderboard", headers=auth)).json()["entries"]
    assert len(entries) == 2
    assert all(e["provisional"] and e["rating"] is None and e["rank"] is None for e in entries)
    assert entries[0]["win_rate"] == 1.0
    empty = (await client.get(f"{PERF}/leaderboard", params={"kind": "nothing"}, headers=auth)).json()
    assert empty["entries"] == []


async def test_regression_check_flags_a_drop_and_a_cost_rise(client, auth, app):
    owner = await owner_of(app)
    now = datetime.now(UTC)
    for i in range(20):  # baseline: 10 to 29 days ago
        seats = [
            (
                "ra",
                "researcher",
                "alpha",
                "a-1",
                counts(tasks=5, tasks_ok=5, thoughts=2, cost_usd=0.1 + i / 1000, latency_ms=40),
            )
        ]
        await insert_records(app, owner, run_at=now - timedelta(days=10 + i), seats=seats)
    for i in range(10):  # recent: the last week
        seats = [
            (
                "ra",
                "researcher",
                "alpha",
                "a-1",
                counts(tasks=5, tasks_ok=2, thoughts=2, cost_usd=0.5 + i / 1000, latency_ms=40),
            )
        ]
        await insert_records(app, owner, run_at=now - timedelta(hours=1 + i), seats=seats)
    body = (await client.get(f"{PERF}/regressions", params={"group_by": "model"}, headers=auth)).json()
    rows = {(r["key"], r["metric"]): r for r in body["results"]}
    task = rows[("alpha/a-1", "task_success_rate")]
    assert task["tested"] and task["regressed"] and not task["improved"]
    assert (task["recent"]["k"], task["recent"]["n"], task["baseline"]["k"], task["baseline"]["n"]) == (
        20,
        50,
        100,
        100,
    )
    assert task["effect"] == pytest.approx(-0.6) and task["lo"] < -0.6 < task["hi"] < 0
    assert task["p_adjusted"] >= task["p"]
    cost = rows[("alpha/a-1", "cost_usd")]
    assert cost["kind"] == "distribution" and cost["regressed"] and cost["effect"] == pytest.approx(1.0)
    latency = rows[("alpha/a-1", "latency_ms_per_thought")]
    assert latency["tested"] and not latency["regressed"] and latency["effect"] == pytest.approx(0.0)
    assert body["results"][0]["regressed"]  # regressions first

    # Below the minimum sample the comparison is reported but not tested.
    short = (
        await client.get(f"{PERF}/regressions", params={"recent_days": 7, "baseline_days": 5}, headers=auth)
    ).json()
    task = next(r for r in short["results"] if r["metric"] == "task_success_rate")
    assert task["baseline"]["n"] == 10 and not task["tested"] and task["p"] is None and not task["regressed"]
