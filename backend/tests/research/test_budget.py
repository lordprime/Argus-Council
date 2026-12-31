"""Task 8: the caps. The worst case is held before a trial starts."""

from __future__ import annotations

import pytest

from argus.research import budget, queue, stages
from argus.research.tables import LabStage, LabStudy, LabTrial
from tests.research.lab_env import open_lab, sqlite_url


@pytest.fixture
async def lab(tmp_path, monkeypatch):
    async with open_lab(sqlite_url(tmp_path), monkeypatch) as lab:
        yield lab


async def _lease(lab):
    async with lab.sessionmaker() as s:
        return await queue.lease(s, "w", now=lab.clock)


EIGHT = {"worlds": {"noise": {"tests": 4}}, "conditions": {"A": {"cost": 0.1}, "B": {"cost": 0.1}}}


async def test_eight_trials_against_a_cap_that_allows_three(lab):
    # 0.1 + 0.1 + 0.1 is more than 0.3 in binary floating point; the cap must still fit three.
    study = await lab.study(**EIGHT, budget={"trial_usd": 0.1, "stage_usd": 0.3})
    stage = await lab.start(study, "pilot")
    assert stage.planned == 8
    got = [await _lease(lab) for _ in range(8)]
    assert [t is not None for t in got] == [True] * 3 + [False] * 5
    row = await lab.get(LabStage, stage.id)
    assert row.reserved_usd == pytest.approx(0.3) and row.spent_usd == 0
    async with lab.sessionmaker() as s:
        assert not await stages.cap_reached(s, stage.id)  # three are running: wait and see
        for trial in got[:3]:
            await queue.finish(s, trial, cost_usd=0.1, now=lab.clock)
    assert await _lease(lab) is None
    row = await lab.get(LabStage, stage.id)
    assert (row.reserved_usd, row.spent_usd) == (0, pytest.approx(0.3))
    async with lab.sessionmaker() as s:
        assert await stages.cap_reached(s, stage.id)


async def test_the_worker_stops_the_stage_at_the_cap_and_says_so(lab):
    study = await lab.study(**EIGHT, budget={"trial_usd": 0.1, "stage_usd": 0.3})
    stage = await lab.start(study, "pilot")
    worker = lab.worker()
    row = await worker.run_stage(stage.id)
    assert (row.state, row.spent_usd <= row.cap_usd + 1e-9) == ("stopped", True)
    assert [t.state for t in await lab.trials(stage)].count("done") == 3
    assert [e for e, _ in lab.events] == ["lab.budget.reached"]
    assert "cap is reached" in worker.notes[0]
    # A higher cap goes on where it stopped.
    await lab.start(study, "pilot", max_usd=5)
    assert (await lab.worker().run_stage(stage.id)).state == "complete"
    assert [e for e, _ in lab.events] == ["lab.budget.reached", "lab.stage.finished"]


async def test_the_study_cap_holds_across_stages_and_leaves_nothing_reserved(lab):
    study = await lab.study(**EIGHT, budget={"trial_usd": 0.1, "stage_usd": 5})
    async with lab.sessionmaker() as s:
        (await s.get_one(LabStudy, study.id)).cap_usd = 0.2
        await s.commit()
    stage = await lab.start(study, "pilot")
    assert [await _lease(lab) is not None for _ in range(4)] == [True, True, False, False]
    assert (await lab.get(LabStage, stage.id)).reserved_usd == pytest.approx(0.2)
    assert (await lab.get(LabStudy, study.id)).reserved_usd == pytest.approx(0.2)
    waiting = [t for t in await lab.trials(stage) if t.state == "pending"]
    assert len(waiting) == 6 and all(t.attempts == 0 and t.reserved_usd == 0 for t in waiting)


async def test_settling_gives_back_what_was_not_spent(lab):
    study = await lab.study(**EIGHT, budget={"trial_usd": 0.1, "stage_usd": 5})
    stage = await lab.start(study, "pilot")
    trial = await _lease(lab)
    async with lab.sessionmaker() as s:
        await budget.settle(s, trial, 0.04)
        await s.commit()
    row, whole = await lab.get(LabStage, stage.id), await lab.get(LabStudy, study.id)
    assert (row.reserved_usd, row.spent_usd) == (whole.reserved_usd, whole.spent_usd) == (0, 0.04)
    assert (await lab.get(LabTrial, trial.id)).reserved_usd == 0


async def test_scripted_trials_cost_and_hold_nothing(lab):
    study = await lab.study(conditions={"A": {}, "B": {"cost": 5.0}})
    stage = await lab.start(study, "scripted")
    trial = await _lease(lab)
    assert trial.reserved_usd == 0
    async with lab.sessionmaker() as s:
        await queue.release(s, trial, now=lab.clock)
    row = await lab.worker().run_stage(stage.id)
    assert (row.state, row.cap_usd, row.spent_usd, row.reserved_usd) == ("complete", None, 0, 0)
    assert {t.cost_usd for t in await lab.trials(stage)} == {0}
