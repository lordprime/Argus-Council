"""Several rounds with one start: what they are, what they may cost, and how they go on, stop and grow.
Every trial here is scripted; the "paid" ones have prices the test pack makes up and no model behind them."""

from __future__ import annotations

import asyncio
import os
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import update

from argus.core.errors import ArgusError, Conflict
from argus.research import rounds, seams, stages
from argus.research.packs.base import PACKS, load_pack, same_items
from argus.research.stages import NO_BASIS, StageRefused
from argus.research.tables import (
    LabCheck,
    LabDeviation,
    LabProtocol,
    LabSeries,
    LabStage,
    LabStudy,
    LabTrial,
    LabWorker,
)
from tests.research import scripted_pack
from tests.research.lab_env import COMMIT, open_lab, sqlite_url

URL = os.environ.get("ARGUS_TEST_DATABASE_URL", "")
postgres = pytest.param(
    "postgres",
    marks=pytest.mark.skipif(not URL.startswith("postgresql"), reason="ARGUS_TEST_DATABASE_URL is not set"),
)
# Eight pilot trials a round, ten cents each.
PRICED = {"worlds": {"noise": {"tests": 4}}, "conditions": {"A": {"cost": 0.1}, "B": {"cost": 0.1}}}


@pytest.fixture(params=["sqlite"])
async def lab(request, tmp_path, monkeypatch):
    async with open_lab(sqlite_url(tmp_path) if request.param == "sqlite" else URL, monkeypatch) as lab:
        yield lab


both = pytest.mark.parametrize("lab", ["sqlite", postgres], indirect=True)


async def call(lab, fn, *args, **kw):
    """One request or command: a session of its own, as the API and the command line have."""
    async with lab.sessionmaker() as s:
        return await fn(s, *args, **kw)


async def begin(lab, study, stage, count, **kw):
    return await call(lab, rounds.start, study, stage, count, **kw)


async def look(lab, study, stage, count, **kw):
    return await call(lab, rounds.preview, study, stage, count, **kw)


async def state(lab, series):
    return await call(lab, rounds.fresh, series.id)


async def members(lab, series):
    return await call(lab, rounds.members, series)


async def drive(lab, series, **kw):
    """What the command does: run the open round, go on, until the series is not open any more."""
    while (now := await state(lab, series)).state in stages.SERIES_OPEN:
        last = (await members(lab, series))[-1]
        if last.state == "running":
            await lab.worker(**kw).run_stage(last.id)
        await rounds.go_on(lab, series.id, now=lab.clock)
    return now


def codes(reasons):
    return [r.code for r in reasons]


def plan(rows):
    return [(r.round_no, r.stage, r.repeat, r.data_class, r.state) for r in rows]


# ------------------------------------------------------------------ one start, N rounds
@both
async def test_rounds_of_a_stage_are_repeats_with_seeds_of_their_own(lab):
    study = await lab.study()
    series = await begin(lab, study, "scripted", 3, units=2)
    assert (series.state, series.rounds, series.units, series.cap_usd) == ("running", 3, 2, None)
    assert plan(await members(lab, series)) == [(1, "scripted", 0, "scripted", "running")]
    done = await drive(lab, series)
    assert (done.state, done.note, done.finished_at is not None) == ("complete", "", True)
    rows = await members(lab, series)
    assert plan(rows) == [(k + 1, "scripted", k, "scripted", "complete") for k in range(3)]
    seeds = [{t.data_seed for t in await lab.trials(r)} for r in rows]
    assert all(len(s) == 4 for s in seeds) and len(set.union(*seeds)) == 12
    assert {t.unit.split("/")[1] for t in await lab.rows(LabTrial)} == {"r0", "r1", "r2"}


async def test_a_series_never_takes_over_a_repeat_of_somebody_else(lab):
    study = await lab.study()
    alone = await lab.start(study, "scripted")
    await lab.worker().run_stage(alone.id)
    first = await drive(lab, await begin(lab, study, "scripted", 2))
    second = await drive(lab, await begin(lab, study, "scripted", 2))
    assert [r.repeat for r in await members(lab, first)] == [1, 2]
    assert [r.repeat for r in await members(lab, second)] == [3, 4]
    assert (await lab.get(LabStage, alone.id)).series_id is None


async def test_a_confirmatory_round_is_followed_by_replications(lab):
    study = await lab.study()
    assert codes((await look(lab, study, "confirm", 3)).reasons) == ["not_frozen"]
    await lab.freeze(study)
    found = await look(lab, study, "confirm", 3)
    assert found.can_start and [(r.number, r.stage, r.repeat, r.data_class) for r in found.rounds] == [
        (1, "confirm", 0, "confirmatory"),
        (2, "replicate", 0, "replication"),
        (3, "replicate", 1, "replication"),
    ]
    series = await drive(lab, await begin(lab, study, "confirm", 3))
    assert series.state == "complete"
    assert plan(await members(lab, series)) == [
        (1, "confirm", 0, "confirmatory", "complete"),
        (2, "replicate", 0, "replication", "complete"),
        (3, "replicate", 1, "replication", "complete"),
    ]
    # The confirmatory stage runs once: more of it are rounds of the replication.
    [reason] = (await look(lab, study, "confirm", 2)).reasons
    assert reason.code == "confirm_started" and "--stage replicate" in reason.text
    more = await drive(lab, await begin(lab, study, "replicate", 2))
    assert [(r.stage, r.repeat) for r in await members(lab, more)] == [("replicate", 2), ("replicate", 3)]


# ------------------------------------------------------------------ before the start
async def test_the_preview_counts_every_round_and_has_no_estimate_without_a_basis(lab):
    study = await lab.study(**PRICED)
    found = await look(lab, study, "pilot", 4, units=5, max_usd=50)
    assert (found.can_start, found.trials_total, [r.trials for r in found.rounds]) == (True, 80, [20] * 4)
    assert found.estimate == {"usd": None, "basis": NO_BASIS}
    assert (found.cap_usd, found.round_usd, found.units) == (50, 100, 5)
    smoke = await lab.start(study, "smoke")
    await lab.worker().run_stage(smoke.id)
    found = await look(lab, study, "pilot", 4, units=5)
    assert found.estimate["usd"] == pytest.approx(0.1 * 80 * 1.3)
    assert "4 smoke and pilot trials" in found.estimate["basis"]
    scripted = await look(lab, await lab.study(**PRICED), "scripted", 2)
    assert scripted.estimate["usd"] == 0 and scripted.cap_usd is None
    assert not await lab.rows(LabSeries)  # looking starts nothing
    for count in (0, 101):
        with pytest.raises(ArgusError, match="1 to 100"):
            await look(lab, study, "pilot", count)


async def test_the_preview_says_when_later_rounds_can_never_start(lab, monkeypatch):
    study = await lab.study()
    await lab.freeze(study)
    units = scripted_pack.ScriptedPack.units

    def few(self, stage, m):
        if stage == "replicate":
            raise ValueError("The stratum noise has 3 items for the replicate stage, and 4 are planned")
        return units(self, stage, m)

    monkeypatch.setattr(scripted_pack.ScriptedPack, "units", few)
    assert (await look(lab, study, "confirm", 1)).can_start
    found = await look(lab, study, "confirm", 3)
    [reason] = found.reasons
    assert not found.can_start and reason.code == "design_invalid"
    assert reason.text == (
        "Rounds after the first: The stratum noise has 3 items for the replicate stage, and 4 are planned"
    )
    with pytest.raises(StageRefused, match="3 items"):
        await begin(lab, study, "confirm", 3)
    assert not await lab.rows(LabSeries) and not await lab.rows(LabStage)


async def test_a_refused_start_leaves_nothing(lab):
    study = await lab.study(budget={"trial_usd": "PILOT", "stage_usd": "PILOT"})
    with pytest.raises(StageRefused, match="Set a spending cap for this stage") as err:
        await begin(lab, study, "pilot", 3)
    assert codes(err.value.reasons) == ["cap_missing"]
    assert not await lab.rows(LabSeries) and not await lab.rows(LabStage)
    # Either cap bounds it.
    series = await begin(lab, study, "pilot", 3, round_usd=30)
    assert (series.cap_usd, series.round_usd) == (None, 30)


async def test_the_caps_of_the_protocol_hold_without_being_named(lab):
    study = await lab.study(budget={"trial_usd": 1, "stage_usd": 20, "total_usd": 30})
    series = await begin(lab, study, "pilot", 3)
    [first] = await members(lab, series)
    assert (series.cap_usd, series.round_usd, first.cap_usd) == (30, 20, 20)
    await call(lab, rounds.stop, series, after_round=False)
    await lab.edit(study, budget={"trial_usd": 1, "stage_usd": 20, "total_usd": 30}, question="Frozen?")
    await lab.freeze(study)
    found = await look(lab, study, "confirm", 2, max_usd=31)
    assert codes(found.reasons) == ["cap_above_protocol"] and "$30.00" in found.reasons[0].text


@both
async def test_two_starts_at_once_start_one_series(lab):
    study = await lab.study()

    async def one(key):
        try:
            return await begin(lab, study, "scripted", 2, idempotency_key=key)
        except StageRefused as exc:
            return codes(exc.reasons)

    got = await asyncio.gather(one("a"), one("b"), one("a"))
    assert len(await lab.rows(LabSeries)) == len(await lab.rows(LabStage)) == 1
    [row] = await lab.rows(LabSeries)
    won, lost = [g for g in got if isinstance(g, LabSeries)], [g for g in got if isinstance(g, list)]
    assert {s.id for s in won} == {row.id} and all(r == ["rounds_running"] for r in lost)
    again = await begin(lab, study, "scripted", 2, idempotency_key=row.idempotency_key)
    assert again.id == row.id
    with pytest.raises(Conflict, match="other rounds"):
        await begin(lab, study, "scripted", 3, idempotency_key=row.idempotency_key)


async def test_nothing_else_of_the_study_starts_between_two_rounds(lab):
    study = await lab.study()
    series = await begin(lab, study, "scripted", 2)
    await lab.worker().run_stage((await members(lab, series))[0].id)  # done, and the next not started
    for stage, repeat in (("smoke", 0), ("scripted", 1)):
        with pytest.raises(StageRefused, match="Rounds of this study are running") as err:
            await lab.start(study, stage, repeat=repeat)
        assert codes(err.value.reasons) == ["rounds_running"]
    with pytest.raises(StageRefused, match="Rounds of this study are running"):
        await begin(lab, study, "scripted", 2)


@both
async def test_stopping_from_everywhere_at_once_ends_in_one_place(lab):
    """The button of the series, the one of the stage and a worker at its cap, with a resume in between.
    Whoever comes too late is told so, and nobody waits for the other for ever."""
    study = await lab.study()
    for _ in range(5):
        series = await begin(lab, study, "scripted", 2)
        [first] = await members(lab, series)
        got = await asyncio.gather(
            call(lab, stages.halt, first.id),
            call(lab, rounds.stop, series, after_round=False),
            call(lab, stages.stop_stage, study),
            call(lab, rounds.resume, series),
            call(lab, stages.halt, first.id),
            return_exceptions=True,
        )
        assert all(isinstance(g, Conflict) for g in got if isinstance(g, BaseException)), got
        if (await state(lab, series)).state in stages.SERIES_OPEN:  # the resume was the last to come
            await call(lab, rounds.stop, series, after_round=False)
        assert (await state(lab, series)).state == "stopped"
        assert [r.state for r in await members(lab, series)] == ["stopped"]


# ------------------------------------------------------------------ money
async def test_the_cap_of_all_rounds_is_never_passed(lab):
    """8 trials of $0.10 a round, and $2.00 for everything: two rounds and half of a third."""
    study = await lab.study(**PRICED, budget={"trial_usd": 0.1, "stage_usd": 5})
    series = await begin(lab, study, "pilot", 4, max_usd=2.0)
    assert (await members(lab, series))[0].cap_usd == 2.0  # the smaller of the two caps
    ended = await drive(lab, series)
    rows = await members(lab, series)
    assert [(r.state, round(r.spent_usd, 6), round(r.cap_usd, 6)) for r in rows] == [
        ("complete", 0.8, 2.0),
        ("complete", 0.8, 1.2),
        ("stopped", 0.4, 0.4),
    ]
    assert ended.state == "stopped" and "Round 3 reached its spending cap" in ended.note
    # No way of going on that leaves the total as it is gets past it.
    last = rows[-1]
    with pytest.raises(StageRefused, match=r"has spent \$0.40 of the \$0.40"):
        await call(lab, rounds.resume, series)
    with pytest.raises(StageRefused, match=r"All rounds together may cost \$2.00, which leaves \$0.40"):
        await lab.start(study, "pilot", repeat=last.repeat, max_usd=5)
    with pytest.raises(StageRefused, match="units per world"):  # a finished round does not grow either
        await lab.start(study, "pilot", repeat=0, units=3)
    assert (await state(lab, series)).state == "stopped"
    assert sum(r.spent_usd for r in await members(lab, series)) == pytest.approx(2.0)
    with pytest.raises(StageRefused, match=r"have cost \$2.00 already, more than a cap of \$1.50"):
        await call(lab, rounds.resume, series, max_usd=1.5)
    # With more to spend it goes on where it was, and stops at the new cap.
    series = await call(lab, rounds.resume, series, max_usd=3.0)
    assert (series.state, series.cap_usd, series.note) == ("running", 3.0, "")
    ended = await drive(lab, series)
    rows = await members(lab, series)
    assert [r.state for r in rows] == ["complete"] * 3 + ["stopped"]
    assert sum(r.spent_usd for r in rows) == pytest.approx(3.0) and rows[-1].spent_usd == pytest.approx(0.6)
    assert ended.state == "stopped"
    assert (await call(lab, rounds.resume, series, max_usd=9)).state == "running"
    assert (await drive(lab, series)).state == "complete"


async def test_a_round_does_not_start_with_no_room_for_a_trial(lab):
    study = await lab.study(**PRICED, budget={"trial_usd": 0.1, "stage_usd": 5})
    ended = await drive(lab, await begin(lab, study, "pilot", 3, max_usd=0.85))
    assert [r.state for r in await members(lab, ended)] == ["complete"]
    assert ended.note == (
        "Round 2 could not start. The rounds so far cost $0.80 of the $0.85 for all of them. "
        "What is left has no room for one trial of up to $0.10"
    )
    with pytest.raises(StageRefused, match="no room for one trial"):
        await call(lab, rounds.resume, ended)
    assert (await state(lab, ended)).note == ended.note  # a refusal changes nothing


async def test_the_cap_of_one_round_holds_too(lab):
    study = await lab.study(**PRICED, budget={"trial_usd": 0.1, "stage_usd": 5})
    ended = await drive(lab, await begin(lab, study, "pilot", 2, max_usd=5, round_usd=0.5))
    [row] = await members(lab, ended)
    assert (row.state, row.spent_usd) == ("stopped", pytest.approx(0.5))
    with pytest.raises(StageRefused, match=r"\$0.50 of the \$0.50"):
        await call(lab, rounds.resume, ended, max_usd=7)
    await call(lab, rounds.resume, ended, round_usd=1)
    assert (await drive(lab, ended)).state == "complete"


@both
async def test_many_trials_at_once_do_not_pass_the_cap_of_all_rounds(lab):
    study = await lab.study(**PRICED, budget={"trial_usd": 0.1, "stage_usd": 5})
    series = await begin(lab, study, "pilot", 4, max_usd=1.1)
    ended = await drive(lab, series, concurrency=6, poll_s=0.01)
    rows = await members(lab, series)
    assert ended.state == "stopped" and [r.state for r in rows] == ["complete", "stopped"]
    assert sum(r.spent_usd for r in rows) == pytest.approx(1.1) and not any(r.reserved_usd for r in rows)


# ------------------------------------------------------------------ going on
@both
async def test_two_workers_at_the_end_of_a_round_start_one_next_round(lab):
    study = await lab.study()
    series = await begin(lab, study, "scripted", 3)
    for number in (2, 3):
        await lab.worker().run_stage((await members(lab, series))[-1].id)
        await asyncio.gather(*(call(lab, rounds.advance, series.id, now=lab.clock) for _ in range(6)))
        assert [r.round_no for r in await members(lab, series)] == list(range(1, number + 1))
    await lab.worker().run_stage((await members(lab, series))[-1].id)
    steps = await asyncio.gather(*(call(lab, rounds.step, series.id, now=lab.clock) for _ in range(6)))
    assert sum(s.ended is not None for s in steps) == 1  # one of them has the news to tell
    assert (await state(lab, series)).state == "complete"
    assert await call(lab, rounds.advance, series.id) is None and len(await lab.rows(LabStage)) == 3


async def test_the_service_runs_all_rounds_by_itself_and_tells_once(lab):
    study = await lab.study()
    series = await begin(lab, study, "scripted", 3)
    await serve(lab, series)
    assert (await state(lab, series)).state == "complete"
    assert [e for e, _ in lab.events] == ["lab.stage.finished"] * 3 + ["lab.rounds.finished"]
    told = lab.events[-1][1]
    assert (told["state"], told["rounds"], told["rounds_done"], told["data_class"]) == (
        "complete",
        3,
        3,
        "scripted",
    )
    assert not {"scores", "estimate", "results"} & set(told)


async def serve(lab, series, until=None, **kw):
    """``argus-lab worker`` until the series has ended."""

    async def stand_still(seconds):
        await asyncio.sleep(0.005)

    worker = lab.worker(sleep=stand_still, **kw)
    task = asyncio.create_task(worker.run_forever())
    try:
        async with asyncio.timeout(20):
            while not (
                await until()
                if until
                else (await state(lab, series)).state not in stages.SERIES_OPEN and len(lab.events) > 0
            ):
                assert not task.done(), task.exception()
                await asyncio.sleep(0.01)
            await asyncio.gather(*worker._series.values())
    finally:
        worker.stop()
        await task
    return worker


async def test_a_series_goes_on_after_every_worker_died_between_two_rounds(lab):
    study = await lab.study()
    series = await begin(lab, study, "scripted", 2)
    await lab.worker().run_stage((await members(lab, series))[0].id)  # and then the machine went down
    assert await call(lab, rounds.waiting) != []
    await serve(lab, series)
    assert (await state(lab, series)).state == "complete"


async def test_another_worker_waits_before_it_takes_over(lab):
    study = await lab.study()
    series = await begin(lab, study, "scripted", 2)
    await lab.worker().run_stage((await members(lab, series))[0].id)
    async with lab.sessionmaker() as s:
        s.add(LabWorker(worker_id="the-one-that-closed-it", seen_at=lab.clock(), started_at=lab.clock()))
        await s.commit()
    worker = lab.worker()
    await worker._look_after_series()
    assert not worker._series
    lab.clock.tick(61)
    await worker._look_after_series()
    await asyncio.gather(*worker._series.values())
    assert len(await members(lab, series)) == 2


async def test_an_error_while_going_on_is_tried_again_later(lab, monkeypatch):
    study = await lab.study()
    series = await begin(lab, study, "scripted", 2)
    await lab.worker().run_stage((await members(lab, series))[0].id)
    worker, good, tries = lab.worker(), rounds.go_on, []

    async def broken(*args, **kw):
        tries.append(1)
        raise OSError("the database restarts")

    monkeypatch.setattr(rounds, "go_on", broken)
    for _ in range(3):
        await worker._look_after_series()
        await asyncio.gather(*worker._series.values())
    assert len(tries) == 1 and (await state(lab, series)).state == "running"
    monkeypatch.setattr(rounds, "go_on", good)
    lab.clock.tick(61)
    await worker._look_after_series()
    await asyncio.gather(*worker._series.values())
    assert len(await members(lab, series)) == 2


# ------------------------------------------------------------------ checks between rounds
def scripted_checks(lab, monkeypatch, results=None):
    """Checks whose outcome the test gives, stored by the test's clock. Returns the calls."""
    calls = []

    async def run_checks(ids, study, *, sessionmaker, settings):
        calls.append(list(ids))
        found = []
        async with sessionmaker() as s:
            protocol = await stages.current_protocol(s, study.id)
            for i in ids:
                status = (results or {}).get((i, len(calls)), "pass")
                row = LabCheck(
                    study_id=study.id,
                    check_id=i,
                    commit=COMMIT,
                    settings_hash=protocol.sha256,
                    status=status,
                    summary=f"Scripted: {status}",
                    evidence={},
                    created_at=lab.clock(),
                )
                s.add(row)
                found.append(SimpleNamespace(id=i, name=i, status=status, summary=row.summary, commit=COMMIT))
            await s.commit()
        return found

    module = SimpleNamespace(run_checks=run_checks, READS_TRIALS=("C11",))
    there = seams.module
    monkeypatch.setattr(seams, "module", lambda name: module if name == "checks" else there(name))
    monkeypatch.setitem(__import__("sys").modules, "argus.research.checks", module)
    monkeypatch.setattr(seams, "required_checks", lambda pack, stage: ["C11", "C12"])
    return run_checks, calls


@pytest.mark.parametrize("way", ["command", "service"])
async def test_checks_that_read_trials_run_again_before_the_next_round(lab, monkeypatch, way):
    study = await lab.study()
    run_checks, calls = scripted_checks(lab, monkeypatch)
    await run_checks(["C11", "C12"], study, sessionmaker=lab.sessionmaker, settings=None)
    lab.clock.tick(1)
    series = await begin(lab, study, "pilot", 3)

    def tick():
        lab.clock.tick(0.001)  # a round takes a while, so what was checked before it is out of date

    if way == "service":
        await serve(lab, series, on_progress=tick)
    else:
        await drive(lab, series, on_progress=tick)
    ended = await state(lab, series)
    assert (ended.state, ended.note) == ("complete", "")
    assert calls == [["C11", "C12"], ["C11"], ["C11"]]  # C12 does not read trials


async def test_a_check_that_fails_stops_the_rounds_with_its_text(lab, monkeypatch):
    study = await lab.study()
    run_checks, calls = scripted_checks(lab, monkeypatch, {("C11", 2): "fail"})
    await run_checks(["C11", "C12"], study, sessionmaker=lab.sessionmaker, settings=None)
    lab.clock.tick(1)
    series = await begin(lab, study, "pilot", 3)
    await serve(lab, series, on_progress=lambda: lab.clock.tick(0.001))
    ended = await state(lab, series)
    assert ended.state == "stopped"
    assert ended.note == "Round 2 could not start. Check C11 failed: Scripted: fail"
    names = [e for e, _ in lab.events]
    assert names == ["lab.stage.finished", "lab.check.failed", "lab.rounds.finished"]
    assert len(await members(lab, series)) == 1 and len(calls) == 2


async def test_trials_of_other_stages_do_not_wait_for_the_checks(lab, monkeypatch):
    """The checks of one series take their time, and another study's trials run meanwhile."""
    study = await lab.study()
    run_checks, _ = scripted_checks(lab, monkeypatch)
    await run_checks(["C11", "C12"], study, sessionmaker=lab.sessionmaker, settings=None)
    lab.clock.tick(1)
    series = await begin(lab, study, "pilot", 2)
    go, reached = rounds.go_on, asyncio.Event()
    gate = asyncio.Event()

    async def slow(*args, **kw):
        reached.set()
        await gate.wait()
        return await go(*args, **kw)

    monkeypatch.setattr(rounds, "go_on", slow)

    async def other_ran():
        if not reached.is_set():
            return False
        if not other:
            async with lab.sessionmaker() as s:
                twin = LabStudy(owner_id=lab.owner_id, key="twin", name="Twin", pack=study.pack)
                s.add(twin)
                await s.flush()
                m = scripted_pack.manifest()
                s.add(LabProtocol(study_id=twin.id, manifest=m.model_dump(mode="json", by_alias=True)))
                await s.commit()
            monkeypatch.setattr(seams, "required_checks", lambda pack, stage: [])
            other.append(await lab.start(twin, "scripted"))
        ran = (await lab.get(LabStage, other[0].id)).state == "complete"
        if ran:
            assert len(await members(lab, series)) == 1  # still held
            gate.set()
        return ran

    other = []
    await serve(lab, series, other_ran)
    assert len(await members(lab, series)) == 2


# ------------------------------------------------------------------ stopping
async def test_stop_after_the_round_lets_it_finish(lab):
    study = await lab.study()
    series = await begin(lab, study, "scripted", 3)
    series = await call(lab, rounds.stop, series)
    assert series.state == "stopping" and (await members(lab, series))[0].state == "running"
    ended = await drive(lab, series)
    assert (ended.state, ended.note) == ("stopped", "Stopped after round 1 of 3, as asked")
    assert [r.state for r in await members(lab, series)] == ["complete"]
    with pytest.raises(Conflict, match="not running"):
        await call(lab, rounds.stop, series)
    await call(lab, rounds.resume, series)
    # Changed your mind while it was finishing: that takes the stop back.
    assert (await call(lab, rounds.stop, series)).state == "stopping"
    assert (await call(lab, rounds.resume, series)).state == "running"
    assert (await drive(lab, series)).state == "complete"
    assert len(await members(lab, series)) == 3


async def test_stop_between_two_rounds_stops_at_once(lab):
    study = await lab.study()
    series = await begin(lab, study, "scripted", 3)
    await lab.worker().run_stage((await members(lab, series))[0].id)
    assert (await call(lab, rounds.stop, series)).state == "stopped"


async def test_stop_now_and_resume_with_the_open_round(lab):
    study = await lab.study()
    series = await begin(lab, study, "pilot", 2)
    [first] = await members(lab, series)
    done = 0

    def count():
        nonlocal done
        done += 1
        if done == 5:
            worker.stop()

    worker = lab.worker(on_progress=count)
    await worker.run_stage(first.id)
    series = await call(lab, rounds.stop, series, after_round=False)
    assert (series.state, series.note) == ("stopped", "Stopped by hand in round 1")
    [first] = await members(lab, series)
    assert first.state == "stopped"
    assert await call(lab, rounds.advance, series.id) is None
    before = [t.id for t in await lab.trials(first) if t.state == "done"]
    assert len(before) == 5
    series = await call(lab, rounds.resume, series)
    ended = await drive(lab, series)
    rows = await members(lab, series)
    assert ended.state == "complete" and [r.state for r in rows] == ["complete"] * 2
    assert {t.attempts for t in await lab.trials(rows[0])} == {1}  # none of the five ran again


@pytest.mark.parametrize("by", ["the stop button of a stage", "a broken oracle"])
async def test_a_round_that_stops_stops_the_series(lab, monkeypatch, by):
    study = await lab.study()
    series = await begin(lab, study, "scripted", 2)
    if by == "a broken oracle":

        def score(self, raw, truth):
            raise RuntimeError("scripted oracle fault")

        monkeypatch.setattr(scripted_pack.ScriptedPack, "score", score)
        await serve(lab, series)
        note = "Round 1 was stopped. The stage stopped because the oracle failed: RuntimeError: scripted"
        assert [e for e, _ in lab.events].count("lab.rounds.finished") == 1
    else:
        async with lab.sessionmaker() as s:
            await stages.stop_stage(s, study)
        note = "Round 1 was stopped by hand"
    ended = await state(lab, series)
    assert ended.state == "stopped" and ended.note.startswith(note)


async def test_a_reached_cap_tells_of_the_budget_and_of_the_rounds(lab):
    study = await lab.study(**PRICED, budget={"trial_usd": 0.1, "stage_usd": 5})
    series = await begin(lab, study, "pilot", 2, max_usd=0.3)
    await serve(lab, series)
    assert [e for e, _ in lab.events] == ["lab.budget.reached", "lab.rounds.finished"]
    assert lab.events[-1][1]["note"] == "Round 1 reached its spending cap. Raise it to go on"


@both
async def test_no_round_starts_after_a_stop(lab, monkeypatch):
    """The stop arrives while the next round is being planned."""
    study = await lab.study()
    series = await begin(lab, study, "scripted", 2)
    await lab.worker().run_stage((await members(lab, series))[0].id)
    examine = stages._examine

    async def slow(*args, **kw):
        found = await examine(*args, **kw)
        await call(lab, rounds.stop, series, after_round=False)
        return found

    monkeypatch.setattr(stages, "_examine", slow)
    assert await call(lab, rounds.advance, series.id) is None
    assert (await state(lab, series)).state == "stopped" and len(await lab.rows(LabStage)) == 1


# ------------------------------------------------------------------ edited, frozen, added
async def test_an_edited_draft_does_not_go_on(lab):
    study = await lab.study()
    series = await begin(lab, study, "scripted", 3)
    await lab.worker().run_stage((await members(lab, series))[0].id)
    await lab.edit(study, question="Another question?")
    ended = await drive(lab, series)
    text = "The protocol was edited after these rounds started. Start new rounds instead"
    assert (ended.state, ended.note) == ("stopped", f"Round 2 could not start. {text}")
    for change in (rounds.resume, lambda s, x: rounds.add(s, x, 1)):
        with pytest.raises(StageRefused, match="edited after these rounds started"):
            await call(lab, change, series)
    assert (await begin(lab, study, "scripted", 1)).id != series.id


async def test_added_rounds_go_on_with_a_complete_series(lab):
    study = await lab.study()
    series = await drive(lab, await begin(lab, study, "scripted", 1))
    series = await call(lab, rounds.add, series, 2)
    assert (series.rounds, series.added_rounds, series.state, series.finished_at) == (3, 2, "running", None)
    assert (await drive(lab, series)).state == "complete"
    assert [r.repeat for r in await members(lab, series)] == [0, 1, 2]
    # While it runs it only gets longer, and what is stopped stays stopped.
    running = await begin(lab, study, "scripted", 1)
    assert (await call(lab, rounds.add, running, 1)).state == "running"
    await call(lab, rounds.stop, running, after_round=False)
    assert (await call(lab, rounds.add, running, 1)).state == "stopped"
    with pytest.raises(ArgusError, match="up to 100 rounds"):
        await call(lab, rounds.add, running, 98)


async def test_scripted_rounds_cannot_be_added_once_a_paid_stage_ran(lab):
    study = await lab.study()
    series = await drive(lab, await begin(lab, study, "scripted", 1))
    await lab.worker().run_stage((await lab.start(study, "smoke")).id)
    with pytest.raises(StageRefused, match="Stages only move forward"):
        await call(lab, rounds.add, series, 1)
    assert (await state(lab, series)).rounds == 1


async def test_more_rounds_than_a_frozen_protocol_plans_need_a_reason(lab):
    study = await lab.study(rounds={"count": 2}, budget={"trial_usd": 1, "stage_usd": 5, "total_usd": 50})
    await lab.freeze(study)
    [reason] = (await look(lab, study, "confirm", 3)).reasons
    assert reason.code == "rounds_above_protocol" and "plans 2 rounds and this would make 3" in reason.text
    series = await drive(lab, await begin(lab, study, "confirm", 2))
    assert series.state == "complete"
    with pytest.raises(Conflict, match="needs a reason"):
        await call(lab, rounds.add, series, 1, reason="  ")
    assert not await lab.rows(LabDeviation) and (await state(lab, series)).rounds == 2
    series = await call(lab, rounds.add, series, 1, max_usd=60, reason="Round 2 was far from round 1")
    [row] = await lab.rows(LabDeviation)
    assert (row.kind, row.reason) == ("change", "Round 2 was far from round 1")
    assert row.change == {
        "series": str(series.id),
        "rounds.count": {"protocol": 2, "now": 3},
        "budget.total_usd": {"protocol": 50, "now": 60},
    }
    assert (await drive(lab, series)).state == "complete"
    assert plan(await members(lab, series))[-1] == (3, "replicate", 1, "replication", "complete")
    # A second series is more rounds as well.
    assert codes((await look(lab, study, "replicate", 1)).reasons) == ["rounds_above_protocol"]
    await begin(lab, study, "replicate", 1, reason="One more")
    assert len(await lab.rows(LabDeviation)) == 2


async def test_a_protocol_frozen_without_rounds_may_be_replicated_freely(lab):
    study = await lab.study()
    await lab.freeze(study)
    series = await drive(lab, await begin(lab, study, "confirm", 1))
    series = await call(lab, rounds.add, series, 1)
    assert plan(await members(lab, series))[-1] == (2, "replicate", 0, "replication", "running")
    assert not await lab.rows(LabDeviation)


async def test_a_stage_of_a_series_is_never_left_out_when_the_clock_jumps(lab):
    """``waiting`` finds a series by its rounds, not by when they ended."""
    study = await lab.study()
    series = await begin(lab, study, "scripted", 2)
    assert await call(lab, rounds.waiting) == []
    await lab.worker().run_stage((await members(lab, series))[0].id)
    [(found, ended_at)] = await call(lab, rounds.waiting)
    assert found == series.id and ended_at is not None
    async with lab.sessionmaker() as s:
        far = lab.clock() + timedelta(days=9)
        await s.execute(update(LabStage).values(finished_at=far))
        await s.commit()
    worker = lab.worker()  # the only one there is
    await worker._look_after_series()
    await asyncio.gather(*worker._series.values())
    assert len(await members(lab, series)) == 2


def test_only_a_benchmark_study_uses_the_same_items_in_every_repeat():
    found = {name: same_items(load_pack(name), "confirm") for name in PACKS if name != scripted_pack.NAME}
    assert found == {"team_fdr": False, "team_fdr_attack": False, "oversight_authority": True}
    # A scripted team is drawn anew each time: there is no item in it.
    assert not same_items(load_pack("oversight_authority"), "scripted")
