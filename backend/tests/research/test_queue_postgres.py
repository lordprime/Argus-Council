"""Task 8 on Postgres: workers that lease at the same moment."""

from __future__ import annotations

import asyncio
import os

import pytest

from argus.research import queue
from argus.research.tables import LabAttempt, LabStage, LabStudy, LabTrial
from tests.research.lab_env import open_lab, sqlite_url

URL = os.environ.get("ARGUS_TEST_DATABASE_URL", "")
postgres = pytest.param(
    "postgres",
    marks=pytest.mark.skipif(not URL.startswith("postgresql"), reason="ARGUS_TEST_DATABASE_URL is not set"),
)


@pytest.fixture(params=["sqlite", postgres])
async def lab(request, tmp_path, monkeypatch):
    async with open_lab(sqlite_url(tmp_path) if request.param == "sqlite" else URL, monkeypatch) as lab:
        yield lab


async def _drain(lab, who):
    got = []
    while True:
        async with lab.sessionmaker() as s:
            trial = await queue.lease(s, who, now=lab.clock)
        if trial is None:
            return got
        got.append(trial.id)


async def test_eight_concurrent_leasers_never_get_the_same_trial(lab):
    study = await lab.study(stages={"pilot": 20})
    stage = await lab.start(study, "pilot", max_usd=10_000)
    got = await asyncio.gather(*(_drain(lab, f"w{i}") for i in range(8)))
    ids = [i for ids in got for i in ids]
    assert len(ids) == len(set(ids)) == stage.planned == 240
    assert sum(1 for ids in got if ids) > 1  # they really ran side by side
    assert len(await lab.rows(LabAttempt)) == 240


async def test_eight_leasers_against_a_cap_that_allows_three(lab):
    study = await lab.study(
        worlds={"noise": {"tests": 4}},
        conditions={"A": {}, "B": {}},
        budget={"trial_usd": 0.1, "stage_usd": 0.3},
    )
    stage = await lab.start(study, "pilot")

    async def one(who):
        async with lab.sessionmaker() as s:
            return await queue.lease(s, who, now=lab.clock)

    got = [t for t in await asyncio.gather(*(one(f"w{i}") for i in range(8))) if t is not None]
    assert len(got) == 3

    async def finish(trial):
        async with lab.sessionmaker() as s:
            await queue.finish(s, trial, cost_usd=0.1, now=lab.clock)

    await asyncio.gather(*(finish(t) for t in got))
    for table, key in ((LabStage, stage.id), (LabStudy, study.id)):
        row = await lab.get(table, key)
        assert (row.reserved_usd, row.spent_usd) == (0, pytest.approx(0.3))


async def test_two_workers_and_the_last_trial(lab):
    study = await lab.study(conditions={"A": {}}, worlds={"noise": {"tests": 4}}, stages={"scripted": 1})
    stage = await lab.start(study, "scripted")
    got = await asyncio.gather(*(_drain(lab, f"w{i}") for i in range(8)))
    assert sorted(map(len, got)) == [0] * 7 + [1]
    # The lease runs out, and again one of them gets it, for attempt 2.
    lab.clock.tick(121)
    got = await asyncio.gather(*(_drain(lab, f"w{i}") for i in range(8)))
    assert sorted(map(len, got)) == [0] * 7 + [1]
    [trial] = await lab.trials(stage)
    assert [a.outcome for a in await lab.attempts(trial)] == ["lost", "running"]


async def test_workers_side_by_side_finish_a_stage_once(lab):
    study = await lab.study(stages={"pilot": 10})
    stage = await lab.start(study, "pilot", max_usd=10_000)
    rows = await asyncio.gather(
        *(lab.worker(concurrency=2, sleep=None, poll_s=0.01).run_stage(stage.id) for _ in range(4))
    )
    assert {r.state for r in rows} == {"complete"}
    trials = await lab.rows(LabTrial)
    assert {(t.state, t.attempts) for t in trials} == {("done", 1)}
    assert [e for e, _ in lab.events] == ["lab.stage.finished"]


async def test_scripted_batches_side_by_side(lab):
    study = await lab.study(stages={"scripted": 40})
    stage = await lab.start(study, "scripted")
    workers = [lab.worker(batch=25, sleep=None, poll_s=0.01) for _ in range(4)]
    rows = await asyncio.gather(*(w.run_stage(stage.id) for w in workers))
    assert {r.state for r in rows} == {"complete"}
    assert {(t.state, t.attempts) for t in await lab.trials(stage)} == {("done", 1)}
    async with lab.sessionmaker() as s:
        from argus.research.record import altered_trials

        assert await altered_trials(s, stage.id) == []  # JSONB gives the same hashes back
