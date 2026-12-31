"""Task 8: leases, attempts and the end of a trial, on SQLite with a clock that does not run."""

from __future__ import annotations

import pytest

from argus.providers.types import Usage
from argus.research import queue
from argus.research.packs.base import Raw, Score
from argus.research.queue import LeaseLost, Output
from argus.research.record import altered_trials, head_hash
from argus.research.tables import LabStage, LabTrial
from tests.research.lab_env import open_lab, sqlite_url


@pytest.fixture
async def lab(tmp_path, monkeypatch):
    async with open_lab(sqlite_url(tmp_path), monkeypatch) as lab:
        yield lab


async def _stage(lab, **changes):
    study = await lab.study(**changes)
    return await lab.start(study, "pilot")


async def _lease(lab, who="w1", **kw):
    async with lab.sessionmaker() as s:
        return await queue.lease(s, who, now=lab.clock, **kw)


async def test_trials_are_leased_in_their_planned_order(lab):
    stage = await _stage(lab)
    got = [await _lease(lab, f"w{i}") for i in range(4)]
    assert [t.order_index for t in got] == [0, 1, 2, 3]
    assert {(t.state, t.attempts) for t in got} == {("leased", 1)}
    row = (await lab.trials(stage))[0]
    assert (row.state, row.lease_owner) == ("leased", "w0")
    [attempt] = await lab.attempts(row)
    assert (attempt.number, attempt.outcome, attempt.worker_id) == (1, "running", "w0")


async def test_an_expired_lease_gives_a_new_attempt_and_keeps_the_first_as_lost(lab):
    stage = await _stage(lab)
    first = await _lease(lab, "w1")
    lab.clock.tick(119)
    assert (await _lease(lab, "w2")).id != first.id
    lab.clock.tick(1)
    again = await _lease(lab, "w3")
    assert (again.id, again.attempts, again.lease_owner) == (first.id, 2, "w3")
    lost, running = await lab.attempts(first)
    assert (lost.outcome, lost.category, lost.worker_id) == ("lost", "worker_lost", "w1")
    assert (running.outcome, running.worker_id) == ("running", "w3")
    # Nobody knows what the lost attempt cost, so the caps count its worst case and the row says so.
    assert lost.detail == {"cost_unknown": True, "counted_usd": 1.0}
    assert (await lab.get(LabStage, stage.id)).spent_usd == 1.0


async def test_a_renewed_lease_does_not_expire(lab):
    await _stage(lab)
    mine = await _lease(lab, "w1")
    for _ in range(10):
        lab.clock.tick(30)
        async with lab.sessionmaker() as s:
            assert await queue.renew(s, mine, now=lab.clock)
    assert (await _lease(lab, "w2")).id != mine.id


async def test_a_worker_that_lost_its_lease_can_change_nothing(lab):
    stage = await _stage(lab)
    old = await _lease(lab, "w1")
    lab.clock.tick(121)
    # The same worker process may take the trial again: the attempt number tells the two apart.
    new = await _lease(lab, "w1")
    assert (new.id, new.attempts) == (old.id, 2)
    score = [Score("right", 1.0, "scripted_oracle", "1")]
    async with lab.sessionmaker() as s:
        assert not await queue.renew(s, old, now=lab.clock)
        assert await queue.store_outputs(s, [Output(old, Raw("late"), 0.5)]) == set()
        for late in (
            queue.finish(s, old, scores=score, cost_usd=0.5, now=lab.clock),
            queue.void(s, old, "provider_5xx", now=lab.clock),
            queue.fault(s, old, "provider_5xx", now=lab.clock),
            queue.release(s, old, now=lab.clock),
        ):
            with pytest.raises(LeaseLost):
                await late
    row = await lab.get(LabTrial, new.id)
    assert (row.state, row.attempts, row.output_sha256) == ("leased", 2, None)
    assert [a.outcome for a in await lab.attempts(row)] == ["lost", "running"]
    assert await lab.scores(row) == []
    async with lab.sessionmaker() as s:
        await queue.finish(s, new, scores=score, cost_usd=0.25, now=lab.clock)
    row = await lab.get(LabTrial, new.id)
    assert (row.state, row.cost_usd) == ("done", 0.25)
    assert (await lab.get(LabStage, stage.id)).spent_usd == 1.25  # 1.00 for the lost one


async def test_a_worker_lost_four_times_voids_the_trial(lab):
    stage = await _stage(lab)
    for number in range(1, 5):
        trial = await _lease(lab)
        assert (trial.order_index, trial.attempts) == (0, number)
        lab.clock.tick(121)
    assert (await _lease(lab)).order_index == 1
    row = (await lab.trials(stage))[0]
    assert row.state == "void" and row.row_hash and row.finished_at
    assert [a.outcome for a in await lab.attempts(row)] == ["lost", "lost", "lost", "void"]


async def test_a_released_trial_uses_up_no_repeat(lab):
    stage = await _stage(lab)
    for _ in range(6):
        async with lab.sessionmaker() as s:
            await queue.release(s, await _lease(lab), now=lab.clock)
    fates = []
    for _ in range(4):
        async with lab.sessionmaker() as s:
            fates.append(await queue.fault(s, await _lease(lab), "provider_5xx", now=lab.clock))
    assert fates == ["retry", "retry", "retry", "void"]
    row = (await lab.trials(stage))[0]
    assert (row.state, row.attempts) == ("void", 10)
    assert len(await lab.attempts(row)) == 10


async def test_a_fault_the_protocol_does_not_list_is_not_repeated(lab):
    stage = await _stage(lab, void_rules={"retry_on": ["worker_lost"], "max_attempts": 3})
    async with lab.sessionmaker() as s:
        assert await queue.fault(s, await _lease(lab), "provider_5xx", now=lab.clock) == "void"
    assert (await lab.trials(stage))[0].state == "void"


async def test_a_trial_waiting_for_its_next_try_does_not_hold_up_the_others(lab):
    await _stage(lab)
    async with lab.sessionmaker() as s:
        await queue.fault(s, await _lease(lab), "provider_5xx", delay_s=60, now=lab.clock)
    assert (await _lease(lab)).order_index == 1
    lab.clock.tick(60)
    assert (await _lease(lab)).order_index == 0


async def test_only_running_stages_are_leased_from_and_pinned_ones_need_their_commit(lab):
    study = await lab.study()
    pilot = await lab.start(study, "pilot")
    async with lab.sessionmaker() as s:
        (await s.get_one(LabStage, pilot.id)).state = "stopped"
        await s.commit()
    assert await _lease(lab) is None
    await lab.freeze(study)
    await lab.start(study, "confirm")
    assert await _lease(lab, commit="d" * 40) is None
    assert (await _lease(lab, commit="c" * 40)).data_class == "confirmatory"


async def test_the_row_hash_covers_output_attempts_and_scores(lab):
    stage = await _stage(lab)
    trial = await _lease(lab)
    raw = Raw("the output", usage=Usage(input_tokens=5, cost_usd=0.5), detail={"n": 1.0})
    async with lab.sessionmaker() as s:
        await queue.store_outputs(s, [Output(trial, raw, 0.5, raw.detail)])
        await queue.finish(s, trial, scores=[Score("right", 1.0, "o", "1")], now=lab.clock)
    row = await lab.get(LabTrial, trial.id)
    assert row.usage["input_tokens"] == 5 and row.cost_usd == 0.5 and row.output_sha256

    async def altered():
        async with lab.sessionmaker() as s:
            return await altered_trials(s, stage.id), await head_hash(s, stage.id)

    bad, head = await altered()
    assert bad == []
    [score], [attempt] = await lab.scores(row), await lab.attempts(row)
    for thing, field, value in (
        (score, "value", 0.0),
        (attempt, "output_sha256", "0" * 64),
        (row, "arm", "Z"),
        (row, "failure", "refusal"),
    ):
        before = getattr(thing, field)
        async with lab.sessionmaker() as s:
            setattr(await s.get_one(type(thing), thing.id), field, value)
            await s.commit()
            assert (await altered())[0] == [row.id], field
            setattr(await s.get_one(type(thing), thing.id), field, before)
            await s.commit()
    assert await altered() == ([], head)
    async with lab.sessionmaker() as s:
        await queue.void(s, await _lease(lab), "provider_5xx", now=lab.clock)
    assert (await altered())[1] != head
