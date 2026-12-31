"""The summary over rounds. Every trial is scripted by the test; none of the numbers is a finding."""

from __future__ import annotations

import json
import math
import statistics

import pytest
from sqlalchemy import update

from argus.core.errors import Conflict
from argus.research import results, round_summary, rounds, stats, views
from argus.research.packs.base import Raw
from argus.research.tables import LabResult, LabStage, LabStudy, LabTrial
from tests.research import scripted_pack
from tests.research.lab_env import open_lab, sqlite_url
from tests.research.test_rounds import begin, call, drive, members

ONE_MODEL = {"models": [{"provider": "one", "model": "scripted-m1"}]}
UNITS = {"units": {"per_world": 12}, "stages": {"scripted": 20, "smoke": 1, "pilot": 12, "replicate": 12}}


@pytest.fixture
async def lab(tmp_path, monkeypatch):
    monkeypatch.setattr(results, "RESAMPLES", 200)  # what is tested is where the numbers go
    async with open_lab(sqlite_url(tmp_path), monkeypatch) as lab:
        yield lab


def same_items(monkeypatch, on=True):
    monkeypatch.setattr(scripted_pack.ScriptedPack, "same_items_across_repeats", on, raising=False)


def noisy(monkeypatch):
    """Right more often in B. Items differ in how hard they are, and a round adds chance."""

    def act(self, spec, m, cost):
        place = int(spec.unit.rsplit("/", 1)[1])
        right = place % 3 > 0 if spec.seed % 10 < 7 else spec.seed % 2 == 0
        right = right or (spec.arm == "B" and spec.seed % 5 == 0)
        truth = spec.data_seed % 2
        return Raw(output=json.dumps({"answer": truth if right else 1 - truth}))

    monkeypatch.setattr(scripted_pack.ScriptedPack, "_act", act)


async def compute(lab, study, series):
    async with lab.sessionmaker() as s:
        found = await round_summary.compute(s, await s.get_one(LabStudy, study.id), series)
        await s.commit()
        return found


async def read(lab, series):
    return await call(lab, round_summary.read, series)


def by(rows, kind, contrast, model=None):
    return next(r for r in rows if (r.kind, r.contrast) == (kind, contrast) and model in (None, r.model_key))


async def test_the_spread_is_that_of_the_rounds_and_never_a_larger_sample(lab, monkeypatch):
    noisy(monkeypatch)
    study = await lab.study(**UNITS)
    series = await drive(lab, await begin(lab, study, "scripted", 4))
    rows = await compute(lab, study, series)
    spread = [r for r in rows if r.kind == "rounds"]
    assert {r.contrast for r in spread} == {"H1", "rate:right:A", "rate:right:B", "rate:right:C"}
    for r in spread:
        # The numbers of each round are the ones that round gives by itself.
        alone = []
        for k in range(4):
            async with lab.sessionmaker() as s:
                own = await results.latest_results(s, study, "scripted", k)
            alone.append(next(o for o in own if o.contrast == r.contrast))
        values = [o.estimate for o in alone]
        assert [x["estimate"] for x in r.detail["rounds"]] == values and len(set(values)) > 1
        assert [x["result_id"] for x in r.detail["rounds"]] == [str(o.id) for o in alone]
        assert [(x["round"], x["stage"], x["repeat"], x["data_class"]) for x in r.detail["rounds"]] == [
            (k + 1, "scripted", k, "scripted") for k in range(4)
        ]
        assert r.estimate == pytest.approx(statistics.mean(values))
        assert (r.detail["low"], r.detail["high"]) == (min(values), max(values))
        assert r.detail["sd"] == pytest.approx(statistics.stdev(values))
        assert (r.n, r.ci_low, r.ci_high, r.p_value, r.p_adjusted) == (40, None, None, None, None)
        assert "not added up" in r.detail["method"] and r.data_class == "scripted"
        assert [(q["stage"], q["repeat"]) for q in r.query["rounds"]] == [("scripted", k) for k in range(4)]
        assert r.trial_set_hash == results.rounds_hash([o.trial_set_hash for o in alone])
    h1 = by(rows, "rounds", "H1")
    assert (h1.detail["of"], h1.detail["of_kind"], h1.detail["metric"]) == ("H1", "primary", "right")
    assert h1.series_id == series.id and h1.code_version


def test_the_spread_of_a_few_numbers():
    assert round_summary.spread_of([]) == {"mean": None, "low": None, "high": None, "sd": None}
    assert round_summary.spread_of([0.25]) == {"mean": 0.25, "low": 0.25, "high": 0.25, "sd": None}
    found = round_summary.spread_of([1.0, 2.0, 4.0])
    assert found["mean"] == pytest.approx(7 / 3) and found["sd"] == pytest.approx(statistics.stdev([1, 2, 4]))


async def test_a_series_row_is_no_result_of_a_stage(lab):
    study = await lab.study()
    series = await drive(lab, await begin(lab, study, "scripted", 2))
    await compute(lab, study, series)
    async with lab.sessionmaker() as s:
        study = await s.get_one(LabStudy, study.id)
        for k in range(2):
            rows = await results.latest_results(s, study, "scripted", k)
            assert rows and not any(r.series_id for r in rows)
            view = await views.results_view(
                s, study, await s.get_one(LabStage, (await members(lab, series))[k].id)
            )
            assert {r.kind for r in view.results} == {"primary", "rate"} and not view.stale


async def test_a_confirm_series_names_the_class_of_every_round(lab, monkeypatch):
    noisy(monkeypatch)
    same_items(monkeypatch)
    study = await lab.study(**ONE_MODEL, **UNITS)
    await lab.freeze(study)
    series = await drive(lab, await begin(lab, study, "confirm", 3))
    rows = await compute(lab, study, series)
    h1 = by(rows, "rounds", "H1")
    assert h1.detail["data_classes"] == ["confirmatory", "replication"] and h1.data_class == "replication"
    # The confirmatory round has items of its own, so only the replications can agree on one.
    icc = by(rows, "agreement", "icc:right:A")
    assert [(r["round"], r["stage"]) for r in icc.detail["rounds"]] == [(2, "replicate"), (3, "replicate")]
    assert icc.estimate is not None and (icc.n, icc.data_class) == (24, "replication")
    assert [q["stage"] for q in icc.query["rounds"]] == ["replicate"] * 2
    seen = await read(lab, series)
    assert seen["same_items"] and [r["data_class"] for r in seen["contrasts"][0]["rounds"]] == [
        *("confirmatory", "replication", "replication"),
    ]


async def test_agreement_is_the_correlation_of_the_same_items(lab, monkeypatch):
    noisy(monkeypatch)
    same_items(monkeypatch)
    study = await lab.study(**UNITS)
    series = await drive(lab, await begin(lab, study, "pilot", 3))
    rows = await compute(lab, study, series)
    icc = [r for r in rows if r.kind == "agreement"]
    assert len(icc) == 3 * 2  # one outcome, three conditions, two models
    stage_rows = await members(lab, series)
    table: dict[str, list[float]] = {}
    for stage in stage_rows:
        for t in sorted(await lab.trials(stage), key=lambda t: t.unit):
            if (t.arm, t.model_key) == ("A", "one/scripted-m1"):
                [score] = await lab.scores(t)
                table.setdefault(t.unit.split("/", 2)[2], []).append(score.value)
    a = by(rows, "agreement", "icc:right:A", "one/scripted-m1")
    assert a.estimate == pytest.approx(stats.intraclass([table[u] for u in sorted(table)]).absolute)
    assert 0.2 < a.estimate < 1 and a.ci_low < a.estimate < a.ci_high
    assert (a.n, a.p_value, a.detail["note"]) == (24, None, None) and "ICC(2,1)" in a.detail["method"]
    view = (await read(lab, series))["agreement"][0]
    assert view == {
        **{"outcome": "right", "condition": "A", "model_key": "one/scripted-m1", "icc": a.estimate},
        **{"ci_low": a.ci_low, "ci_high": a.ci_high, "units": 24, "rounds": 3, "note": None},
    }


@pytest.mark.parametrize(
    ("case", "note"),
    [
        ("new units", "Every round makes new units"),
        ("scripted", "drawn anew in every round"),
        ("one round", "Two rounds are needed"),
        ("confirm and one replication", "Only one round used these items"),
        ("few units", "8 units have a value in every round. At least 10 are needed"),
        ("no variation", "the same value in every round"),
    ],
)
async def test_agreement_is_refused_in_words(lab, monkeypatch, case, note):
    same_items(monkeypatch, case != "new units")
    if case != "no variation":
        noisy(monkeypatch)
    sizes = {**UNITS, "stages": {**UNITS["stages"], "pilot": 4}} if case == "few units" else UNITS
    study = await lab.study(**ONE_MODEL, **sizes)
    stage = "scripted" if case == "scripted" else "pilot"
    if case.startswith("confirm"):
        await lab.freeze(study)
        stage = "confirm"
    series = await drive(lab, await begin(lab, study, stage, 1 if case == "one round" else 2))
    rows = [r for r in await compute(lab, study, series) if r.kind == "agreement"]
    assert len(rows) == 3
    for r in rows:
        assert note in r.detail["note"] and (r.estimate, r.ci_low, r.ci_high) == (None, None, None)
    seen = await read(lab, series)
    assert note in seen["agreement"][0]["note"] and seen["agreement"][0]["icc"] is None
    assert seen["same_items"] is (case not in ("new units", "scripted"))


async def test_a_summary_shows_when_it_is_out_of_date(lab, monkeypatch):
    noisy(monkeypatch)
    study = await lab.study()
    series = await begin(lab, study, "scripted", 2)
    with pytest.raises(Conflict, match="None of these rounds is complete"):
        await compute(lab, study, series)
    assert (await read(lab, series)) | {"series_id": 0} == {
        **{"series_id": 0, "computed_at": None, "stale": False, "blinded": False, "same_items": False},
        **{"contrasts": [], "agreement": []},
    }
    [first] = await members(lab, series)
    await lab.worker().run_stage(first.id)
    [h1, *_] = await compute(lab, study, series)
    assert h1.estimate is not None and h1.detail["sd"] is None  # one round has no spread
    assert not (await read(lab, series))["stale"]
    await drive(lab, series)
    assert (await read(lab, series))["stale"]  # another round ended
    rows = await compute(lab, study, series)
    seen = await read(lab, series)
    assert not seen["stale"] and len(seen["contrasts"][0]["rounds"]) == 2
    assert seen["computed_at"] is not None and len(await lab.rows(LabResult, LabResult.kind == "rounds")) == 8
    async with lab.sessionmaker() as s:
        assert not await results.is_stale(s, rows[0])
        trial = (await lab.trials(first))[0]
        await s.execute(update(LabTrial).where(LabTrial.id == trial.id).values(failure="refusal"))
        await s.commit()
    assert (await read(lab, series))["stale"]
    async with lab.sessionmaker() as s:
        assert await results.is_stale(
            s, await s.get_one(LabResult, by(rows, "rounds", f"rate:right:{trial.arm}").id)
        )
    # Computing again works the changed round out again, and leaves the other as it is.
    before = await lab.rows(LabResult, LabResult.series_id.is_(None), LabResult.repeat == 1)
    await compute(lab, study, series)
    assert not (await read(lab, series))["stale"]
    after = await lab.rows(LabResult, LabResult.series_id.is_(None), LabResult.repeat == 1)
    assert len(after) == len(before)


async def test_a_closed_confirmatory_round_gives_nothing(lab):
    study = await lab.study()
    await lab.freeze(study)
    series = await begin(lab, study, "confirm", 2)
    [first] = await members(lab, series)
    done = 0

    def some():
        nonlocal done
        done += 1
        if done == 9:
            worker.stop()

    worker = lab.worker(on_progress=some)
    await worker.run_stage(first.id)
    with pytest.raises(results.StageBlinded):
        await compute(lab, study, series)
    assert not await lab.rows(LabResult)
    seen = await read(lab, series)
    assert seen["blinded"] and seen["contrasts"] == [] == seen["agreement"]
    # Its results open when it is complete, while the replications run.
    await lab.worker().run_stage(first.id)
    await call(lab, rounds.advance, series.id)
    rows = await compute(lab, study, series)
    assert [r["round"] for r in by(rows, "rounds", "H1").detail["rounds"]] == [1]


async def test_the_studys_own_benchmark_pack_says_why_scripted_rounds_have_no_agreement(lab):
    """The real pack of Study 2, its scripted teams, two rounds."""
    from argus.research import stages

    async with lab.sessionmaker() as s:
        study = await stages.create_study(s, lab.owner_id, "oversight-authority")
    series = await drive(lab, await begin(lab, study, "scripted", 2, units=5))
    assert series.state == "complete"
    rows = await compute(lab, study, series)
    [note] = {r.detail["note"] for r in rows if r.kind == "agreement"}
    assert note == round_summary.NEW_SCRIPTED
    own = [r for r in rows if r.kind == "rounds" and r.contrast.startswith("net:")]
    assert own and all(r.detail["measure"] == "difference" for r in own)
    assert all(len(r.contrast) <= 80 for r in rows)
    seen = await read(lab, series)
    first = seen["contrasts"][0]
    assert first["kind"] == "primary" and not math.isnan(first["mean"])


async def test_scripted_rounds_never_stand_beside_rounds_with_a_model(lab):
    """No start makes such a series. A database changed by hand is not summed up either."""
    study = await lab.study()
    series = await drive(lab, await begin(lab, study, "scripted", 1))
    pilot = await lab.start(study, "pilot")
    await lab.worker().run_stage(pilot.id)
    async with lab.sessionmaker() as s:
        await s.execute(
            update(LabStage).where(LabStage.id == pilot.id).values(series_id=series.id, round_no=2)
        )
        await s.commit()
    with pytest.raises(ValueError, match="never set side by side"):
        await compute(lab, study, series)
