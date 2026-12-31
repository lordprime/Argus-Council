"""Task 8: the worker. Real processes only where a kill or a signal is the point; no real waiting."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from argus.core.errors import NotFound
from argus.providers.base import ProviderError
from argus.providers.types import CompletionResponse, Usage
from argus.research import seams, stages
from argus.research.blobs import get_blob, sha256_text
from argus.research.faults import classify, repeated
from argus.research.packs.base import Raw, Score
from argus.research.record import altered_trials
from argus.research.runtime_env import MeteredRouter
from argus.research.tables import LabStage, LabTrial, LabWorker
from argus.runtime.guardrails import GuardrailBreach, Violation
from tests.research import scripted_pack
from tests.research.lab_env import COMMIT, open_lab, sqlite_url
from tests.research.scripted_pack import PACK

BACKEND = Path(__file__).parents[2]
ONE_WORLD = {"worlds": {"noise": {"tests": 4}}}
ONE_MODEL = {"models": [{"provider": "one", "model": "scripted-m1"}]}


@pytest.fixture
async def lab(tmp_path, monkeypatch):
    async with open_lab(sqlite_url(tmp_path), monkeypatch) as lab:
        yield lab


async def _run(lab, stage_name, worker=None, **changes):
    study = await lab.study(**changes)
    stage = await lab.start(study, stage_name)
    worker = worker or lab.worker()
    return await worker.run_stage(stage.id), worker


@pytest.mark.parametrize("stage_name", ["scripted", "pilot"])
async def test_a_stage_runs_to_its_end_and_every_trial_is_on_record(lab, stage_name):
    row, _ = await _run(lab, stage_name)
    trials = await lab.trials(row)
    assert (row.state, row.planned, len(trials)) == (
        "complete",
        len(trials),
        18 if stage_name == "scripted" else 24,
    )
    assert {t.state for t in trials} == {"done"}
    trial = trials[0]
    [attempt] = await lab.attempts(trial)
    assert (attempt.outcome, attempt.commit) == ("done", COMMIT)
    assert attempt.served_models == [trial.model]
    assert attempt.detail["pack_version"] == "1.0.0"
    async with lab.sessionmaker() as s:
        output = await get_blob(s, trial.output_sha256)
        assert await altered_trials(s, row.id) == []
    assert sha256_text(output) == trial.output_sha256 == attempt.output_sha256
    [score] = await lab.scores(trial)
    assert (score.metric, score.value, score.attempt_id) == ("right", 1.0, attempt.id)
    assert await lab.rows(LabWorker) == []  # it left in good order


@pytest.mark.parametrize("stage_name", ["scripted", "pilot"])
async def test_the_oracle_is_called_after_the_output_is_stored_and_never_sees_the_arm(
    lab, monkeypatch, stage_name
):
    import sqlite3

    seen = []

    def score(self, raw: Raw, truth):
        # A second connection sees committed rows only.
        with sqlite3.connect(lab.db.engine.url.database) as db:
            key = sha256_text(raw.output)
            stored = db.execute("select count(*) from lab_attempts where output_sha256 = ?", [key])
            assert stored.fetchone()[0] >= 1
        seen.append((raw.detail, raw.run_id, raw.served_models))
        return [Score("right", 1.0, "scripted_oracle", "1")]

    monkeypatch.setattr(scripted_pack.ScriptedPack, "score", score)
    row, worker = await _run(lab, stage_name)
    assert row.state == "complete" and worker.notes == []
    assert len(seen) == row.planned and all(s == ({}, None, []) for s in seen)


@pytest.mark.parametrize("stage_name", ["scripted", "pilot"])
@pytest.mark.parametrize("failure", ["refusal", "unparseable", "budget", "loop", "iteration_limit"])
async def test_a_failure_is_final_and_counts(lab, stage_name, failure):
    row, _ = await _run(
        lab, stage_name, conditions={"A": {"does": failure}, "B": {}}, **ONE_WORLD, **ONE_MODEL
    )
    failed = [t for t in await lab.trials(row) if t.arm == "A"]
    assert failed and row.state == "complete"
    for t in failed:
        assert (t.state, t.failure, t.attempts) == ("done", failure, 1)
        [attempt] = await lab.attempts(t)
        assert (attempt.outcome, attempt.category) == ("done", failure)
        assert [s.value for s in await lab.scores(t)] == [0.0]
    async with lab.sessionmaker() as s:
        assert (await stages.counts(s, row.id))["failed"] == len(failed)


@pytest.mark.parametrize("stage_name", ["scripted", "pilot"])
async def test_a_503_is_retried_and_the_fourth_voids_the_trial(lab, stage_name):
    began = lab.clock()
    changes = {"stages": {"scripted": 2, "pilot": 2}, "conditions": {"A": {"does": "503"}, "B": {}}}
    row, worker = await _run(lab, stage_name, **changes, **ONE_WORLD, **ONE_MODEL)
    assert (row.state, worker.notes) == ("complete", [])
    trials = await lab.trials(row)
    assert [(t.state, t.attempts) for t in trials if t.arm == "A"] == [("void", 4)] * 2
    assert [(t.state, t.attempts) for t in trials if t.arm == "B"] == [("done", 1)] * 2
    spoiled = next(t for t in trials if t.arm == "A")
    tries = await lab.attempts(spoiled)
    assert [(a.outcome, a.category) for a in tries] == [
        *[("retry", "provider_5xx")] * 3,
        ("void", "provider_5xx"),
    ]
    assert await lab.scores(spoiled) == [] and spoiled.failure is None
    # Each try waited longer than the one before: 15, 30 and 60 seconds.
    assert lab.clock() - began >= timedelta(seconds=105)


async def test_a_503_that_goes_away_leaves_one_result(lab, monkeypatch):
    act, tries = PACK._act, []

    def flaky(spec, m, cost):
        tries.append(spec.unit)
        if len(tries) <= 3:
            raise ProviderError("scripted fault", status=503, retryable=True)
        return act(spec, m, cost)

    monkeypatch.setattr(PACK, "_act", flaky)
    changes = {"stages": {"pilot": 1}, "conditions": {"A": {}}}
    row, _ = await _run(lab, "pilot", **changes, **ONE_WORLD, **ONE_MODEL)
    [trial] = await lab.trials(row)
    assert (trial.state, trial.attempts, len(await lab.scores(trial))) == ("done", 4, 1)
    assert [a.outcome for a in await lab.attempts(trial)] == ["retry"] * 3 + ["done"]


async def test_a_broken_worker_stops_the_stage_after_three_voids(lab):
    changes = {"void_rules": {"retry_on": [], "max_attempts": 1}, "conditions": {"A": {"does": "503"}}}
    for stage_name in ("scripted", "pilot"):
        row, worker = await _run(lab, stage_name, **changes)
        assert row.state == "stopped"
        assert [t.state for t in await lab.trials(row)].count("void") == 3
        assert "3 trials in a row were void (provider_5xx)" in worker.notes[0]


async def test_a_wrong_key_stops_the_stage_and_uses_up_no_trial(lab, monkeypatch):
    async def execute(spec, env):
        raise ProviderError("bad key", status=401)

    monkeypatch.setattr(PACK, "execute", execute)
    row, worker = await _run(lab, "pilot")
    assert row.state == "stopped" and "bad key" in worker.notes[0]
    trials = await lab.trials(row)
    assert {t.state for t in trials} == {"pending"}
    assert [a.outcome for a in await lab.attempts(trials[0])] == ["released"]
    assert row.spent_usd == 1.0  # this router cannot say what the call cost, so the worst case counts


def test_the_category_decides_between_failure_fault_and_setup():
    def breach(rule):
        return GuardrailBreach(Violation(rule, 1, 2, "halted", "scripted"))

    cases = {
        ("failure", "budget"): breach("budget.usd"),
        ("failure", "iteration_limit"): breach("max_steps"),
        ("failure", "blocked"): breach("tools.deny"),
        ("fault", "provider_5xx"): ProviderError("x", status=503),
        ("fault", "provider_timeout"): TimeoutError(),
        ("fault", "provider_rate_limited"): ProviderError("x", status=429),
        ("fault", "provider_unreachable"): ProviderError("x", retryable=True),
        ("fault", "provider_error"): ProviderError("x", status=400),
        ("fault", "lab_error"): KeyError("x"),
        ("setup", "provider_auth"): ProviderError("x", status=401),
        ("setup", "model_missing"): ProviderError("x", status=404),
        ("setup", "provider_missing"): NotFound("x"),
    }
    for (kind, category), exc in cases.items():
        verdict = classify(exc, "m")
        assert (verdict.kind, verdict.category) == (kind, category)
    default = scripted_pack.manifest().void_rules.retry_on
    again = {c for (kind, c) in cases if kind == "fault" and repeated(c, default)}
    assert again == {"provider_5xx", "provider_timeout", "provider_rate_limited", "provider_unreachable"}


async def test_a_guardrail_breach_is_a_scored_failure(lab, monkeypatch):
    async def execute(spec, env):
        raise GuardrailBreach(Violation("budget.usd", 1, 2, "halted", "Spend budget exhausted"))

    monkeypatch.setattr(PACK, "execute", execute)
    row, _ = await _run(lab, "smoke", conditions={"A": {}}, **ONE_WORLD, **ONE_MODEL)
    [trial] = await lab.trials(row)
    assert (trial.state, trial.failure) == ("done", "budget")
    assert [s.value for s in await lab.scores(trial)] == [0.0]


async def test_an_oracle_that_breaks_keeps_the_output_and_stops_the_stage(lab, monkeypatch):
    def score(raw, truth):
        raise ValueError("scripted oracle fault")

    monkeypatch.setattr(PACK, "score", score)
    for stage_name in ("scripted", "pilot"):
        row, worker = await _run(lab, stage_name)
        assert "oracle failed" in worker.notes[0]
        done = [t for t in await lab.trials(row) if t.state == "done"]
        assert done and all(t.output_sha256 and t.attempts == 1 for t in done)
        [attempt] = await lab.attempts(done[0])
        assert "scripted oracle fault" in attempt.detail["score_error"]


async def test_the_lease_is_renewed_while_a_trial_runs_and_a_lost_one_stops_the_work(lab, monkeypatch):
    study = await lab.study(conditions={"A": {}}, stages={"pilot": 1}, **ONE_WORLD, **ONE_MODEL)
    stage = await lab.start(study, "pilot")
    started, stopped = asyncio.Event(), []

    async def execute(spec, env):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.append(env.cancelled())
            raise

    monkeypatch.setattr(PACK, "execute", execute)
    worker = lab.worker(worker_id="slow", renew_every_s=0.02)
    task = asyncio.create_task(worker.run_stage(stage.id))
    await asyncio.wait_for(started.wait(), 5)
    [trial] = await lab.trials(stage)
    lab.clock.tick(60)
    for _ in range(200):  # the renewal moves the lease with the clock
        await asyncio.sleep(0.01)
        if (await lab.get(LabTrial, trial.id)).lease_expires_at.replace(
            tzinfo=UTC
        ) == lab.clock() + timedelta(seconds=120):
            break
    else:
        pytest.fail("the lease was not renewed")
    # Somebody else has the trial now.
    async with lab.sessionmaker() as s:
        row = await s.get_one(LabTrial, trial.id)
        row.lease_owner, row.attempts = "other", 2
        await s.commit()
    for _ in range(200):
        await asyncio.sleep(0.01)
        if stopped:
            break
    assert stopped == [True]
    worker.stop()
    await asyncio.wait_for(task, 5)
    row = await lab.get(LabTrial, trial.id)
    assert (row.state, row.lease_owner, row.attempts) == ("leased", "other", 2)


async def test_stop_finishes_the_current_trial_and_abort_hands_it_back(lab, monkeypatch):
    study = await lab.study(stages={"pilot": 2})
    stage = await lab.start(study, "pilot")
    started, go = asyncio.Event(), asyncio.Event()
    execute = PACK.execute

    async def waits(spec, env):
        started.set()
        await go.wait()
        return await execute(spec, env)

    monkeypatch.setattr(PACK, "execute", waits)
    worker = lab.worker()
    task = asyncio.create_task(worker.run_stage(stage.id))
    await asyncio.wait_for(started.wait(), 5)
    worker.stop()
    go.set()
    await asyncio.wait_for(task, 5)
    assert [t.state for t in await lab.trials(stage)].count("done") == 1

    started.clear()
    go.clear()
    worker = lab.worker()
    task = asyncio.create_task(worker.run_stage(stage.id))
    await asyncio.wait_for(started.wait(), 5)
    worker.abort()
    await asyncio.wait_for(task, 5)
    states = [t.state for t in await lab.trials(stage)]
    assert (states.count("done"), states.count("leased")) == (1, 0)
    handed_back = (await lab.trials(stage))[1]
    assert [a.outcome for a in await lab.attempts(handed_back)] == ["released"]

    go.set()
    assert (await lab.worker().run_stage(stage.id)).state == "complete"
    assert all(t.state == "done" for t in await lab.trials(stage))


async def test_concurrent_slots_share_the_stage_without_doubling_a_trial(lab):
    row, _ = await _run(lab, "pilot", worker=lab.worker(concurrency=4))
    assert row.state == "complete"
    assert {t.attempts for t in await lab.trials(row)} == {1}
    assert len(PACK.calls) == row.planned


async def test_the_service_takes_trials_from_every_running_stage(lab):
    study = await lab.study()
    rows = [await lab.start(study, "scripted", repeat=r) for r in range(2)]
    worker = lab.worker(sleep=None, poll_s=0.01, batch=5)
    task = asyncio.create_task(worker.run_forever())
    for _ in range(500):
        await asyncio.sleep(0.01)
        if {(await lab.get(LabStage, r.id)).state for r in rows} == {"complete"}:
            break
    [beat] = await lab.rows(LabWorker)
    assert (beat.worker_id, beat.slots) == (worker.worker_id, 1)
    worker.stop()
    await asyncio.wait_for(task, 5)
    assert [e for e, _ in lab.events] == ["lab.stage.finished"] * 2
    assert await lab.rows(LabWorker) == []


async def test_units_added_while_the_worker_runs_are_run_too(lab, monkeypatch):
    study = await lab.study(conditions={"A": {}}, **ONE_WORLD, **ONE_MODEL)
    stage = await lab.start(study, "pilot", units=1)
    execute = PACK.execute

    async def adds(spec, env):
        if spec.order_index == 0:
            await lab.start(study, "pilot", units=4)
        return await execute(spec, env)

    monkeypatch.setattr(PACK, "execute", adds)
    worker = lab.worker()
    row = await worker.run_stage(stage.id)
    assert (row.state, row.planned, worker.notes) == ("complete", 4, [])
    assert {t.state for t in await lab.trials(stage)} == {"done"}


async def test_the_service_fails_runs_a_dead_worker_left_open(lab):
    class Runs:
        executor = "lab-worker"
        recovered = 0

        async def recover(self):
            self.recovered += 1

    lab.runs = Runs()
    long_ago = lab.clock() - timedelta(hours=1)
    for seen_at, recovered in ((long_ago, 1), (lab.clock(), 1)):  # a live worker's runs are its own
        async with lab.sessionmaker() as s:
            s.add(LabWorker(worker_id="other", seen_at=seen_at))
            await s.commit()
        worker = lab.worker()
        worker.stop()
        await worker.run_forever()
        assert lab.runs.recovered == recovered
    assert [w.worker_id for w in await lab.rows(LabWorker)] == ["other"]


async def test_what_scoring_adds_is_kept_with_the_attempt(lab, monkeypatch):
    async def score(pack, raw, truth, sandbox):
        return [Score("right", 0.0, "scripted_oracle", "1")], {"execution": {"passed": 3}}

    monkeypatch.setattr(seams, "score", score)
    row, _ = await _run(lab, "smoke")
    [attempt] = await lab.attempts((await lab.trials(row))[0])
    assert attempt.detail["execution"] == {"passed": 3}
    async with lab.sessionmaker() as s:
        assert await altered_trials(s, row.id) == []


async def test_text_no_database_takes_is_cleaned_and_noted(lab, monkeypatch):
    monkeypatch.setattr(PACK, "_act", lambda *a, **k: Raw(output="a\ud800b", detail={"note": "x\0y"}))
    monkeypatch.setattr(PACK, "score", lambda raw, truth: [])
    row, _ = await _run(lab, "smoke")
    [attempt] = await lab.attempts((await lab.trials(row))[0])
    assert attempt.detail["output_repaired"] is True and attempt.detail["note"] == "xy"


async def test_prompt_hashes_and_the_cost_of_a_failed_attempt_are_kept(lab, monkeypatch):
    class Sink:
        def __init__(self, sessionmaker):
            pass

        async def record(self, call_id, messages, sources):
            return sha256_text(messages)

    class Router(MeteredRouter):
        def __init__(self):
            pass

    async def answered(self, *args, **kwargs):
        return CompletionResponse(content="scripted", model="m", provider="one", usage=Usage(cost_usd=0.125))

    monkeypatch.setattr("argus.services.llm.LLMRouter.complete", answered)
    monkeypatch.setattr(seams, "prompt_sink", Sink)
    lab.llm = Router()
    calls = []

    async def execute(spec, env):
        assert env.trial_cap_usd == 1.0 and env.attempt_id
        await env.prompts.record("c1", "a prompt", {})
        await asyncio.create_task(env.llm.complete())  # a task of the trial's own is counted too
        calls.append(env.trial_id)
        if len(calls) == 1:
            raise ProviderError("scripted fault", status=500)
        return Raw(output="{}", usage=Usage(cost_usd=0.125))

    monkeypatch.setattr(PACK, "execute", execute)
    monkeypatch.setattr(PACK, "score", lambda raw, truth: [])
    row, _ = await _run(lab, "smoke", conditions={"A": {}}, **ONE_WORLD, **ONE_MODEL)
    [trial] = await lab.trials(row)
    first, second = await lab.attempts(trial)
    for attempt in (first, second):
        assert (attempt.cost_usd, attempt.detail["prompts"]) == (0.125, [sha256_text("a prompt")])
    assert (trial.cost_usd, row.spent_usd) == (0.25, 0.25)


# ------------------------------------------------------------------ real processes
def _spawn(tmp_path, *args, **env):
    marker = tmp_path / "marker"
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "tests.research.scripted_lab_main", *args],
        cwd=BACKEND,
        env={
            **os.environ,
            "ARGUS_ENV": "test",
            "ARGUS_DATABASE_URL": sqlite_url(tmp_path),
            "ARGUS_SECRET_KEY": "test-secret-key-long-enough-1234567890",
            "ARGUS_MODEL_PRICE_FEED_URL": "",
            "SCRIPTED_PACK_MARKER": str(marker),
            **env,
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return process, marker


def _wait_for(marker, lines=1, limit_s=60.0):
    deadline = time.monotonic() + limit_s
    while time.monotonic() < deadline:
        if marker.exists() and len(marker.read_text().split()) >= lines:
            return
        time.sleep(0.02)
    pytest.fail("the scripted trial did not start")


async def test_kill_the_worker_mid_trial(lab, tmp_path, monkeypatch):
    """The first attempt is kept as lost and a second one starts after 120 seconds."""
    process, marker = _spawn(
        tmp_path, "run", scripted_pack.STUDY, "--stage", "scripted", SCRIPTED_PACK_DOES="hang"
    )
    try:
        await asyncio.to_thread(_wait_for, marker)
    finally:
        process.send_signal(signal.SIGKILL)
        process.wait()
        process.stdout.close()

    [stage] = await lab.rows(LabStage)
    held = [t for t in await lab.trials(stage) if t.state == "leased"]
    assert held
    monkeypatch.setattr(seams, "settings_hash", lambda m: stage.settings_hash)
    monkeypatch.setattr(PACK, "_act", lambda *a, **k: Raw(output='{"answer": 1}'))
    # The worker leased by the real clock; go on from there on one that a test can move.
    expires = held[0].lease_expires_at.replace(tzinfo=UTC)
    lab.clock.at = expires - timedelta(seconds=1)
    assert expires - datetime.now(UTC) <= timedelta(seconds=120)
    from argus.research import queue

    async with lab.sessionmaker() as s:
        assert await queue.reclaim(s, stage.id, now=lab.clock) == 0
    assert (await lab.trials(stage))[0].state == "leased"
    lab.clock.tick(1)
    row = await lab.worker().run_stage(stage.id)
    assert row.state == "complete"
    for trial in await lab.trials(stage):
        first, second = await lab.attempts(trial)
        assert (first.outcome, first.category, second.outcome) == ("lost", "worker_lost", "done")
        assert first.worker_id != second.worker_id


@pytest.mark.parametrize("sent", [signal.SIGINT, signal.SIGTERM])
async def test_ctrl_c_and_the_same_command_resumes(lab, tmp_path, sent):
    command = ("run", scripted_pack.STUDY, "--stage", "scripted")
    env = {"SCRIPTED_PACK_DOES": "slow", "SCRIPTED_PACK_UNITS": "30"}
    process, marker = _spawn(tmp_path, *command, **env)
    await asyncio.to_thread(_wait_for, marker, 5)
    process.send_signal(sent)
    out, _ = await asyncio.to_thread(process.communicate, timeout=30)
    assert process.returncode == 130, out
    assert "Go on with the same command: argus-lab run scripted-study --stage scripted" in out
    [stage] = await lab.rows(LabStage)
    trials = await lab.trials(stage)
    states = [t.state for t in trials]
    assert 5 <= states.count("done") < 120 and states.count("leased") == 0

    process, _ = _spawn(tmp_path, *command, **env)
    out, _ = await asyncio.to_thread(process.communicate, timeout=60)
    assert process.returncode == 0, out
    trials = await lab.trials(stage)
    assert [t.state for t in trials] == ["done"] * 120
    for trial in trials:
        outcomes = [a.outcome for a in await lab.attempts(trial)]
        assert outcomes in (["done"], ["released", "done"])
    assert len(marker.read_text().split()) == 120  # no trial ran twice
