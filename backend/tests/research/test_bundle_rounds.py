"""The evidence of several rounds in one zip. Every trial is scripted by the test; none of the numbers is a
finding."""

from __future__ import annotations

import ast
import csv
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import update

from argus.research import bundle_rounds, round_summary, rounds
from argus.research.bundle import BundleTooLarge
from argus.research.packs.base import Raw
from argus.research.tables import LabStudy, LabTrial
from tests.research import scripted_pack
from tests.research.test_bundle import BACKEND, RICH, act, lab, postgres, reseal, rich, run, unzipped, verify
from tests.research.test_round_summary import ONE_MODEL, same_items
from tests.research.test_rounds import begin, call, drive, members

__all__ = ["lab"]  # the fixture
CHECK = "rounds/verify_rounds.py"


async def finish(lab, series):
    """Void trials in a row stop a round, and a person goes on with it."""
    for _ in range(9):
        done = await drive(lab, series)
        if done.state == "complete":
            return done
        await call(lab, rounds.resume, series)
    raise AssertionError(done.note)


async def compute(lab, study, series):
    async with lab.sessionmaker() as s:
        await round_summary.compute(s, await s.get_one(LabStudy, study.id), series)
        await s.commit()


async def export(lab, study, series, folder, **kw):
    folder.mkdir()
    async with lab.sessionmaker() as s:
        study = await s.get_one(LabStudy, study.id)
        path = await bundle_rounds.build(s, study, series, folder, settings=lab.settings, **kw)
    return path, unzipped(path, folder)


def reseal_rounds(folder):
    reseal(folder / "rounds")


def summary_of(folder):
    return json.loads((folder / "rounds/summary.json").read_text())


@pytest.mark.parametrize("lab", ["sqlite", postgres], indirect=True)
async def test_a_stranger_can_check_all_rounds_and_what_they_show(lab, tmp_path, monkeypatch):
    rich(monkeypatch)
    same_items(monkeypatch)
    study = await lab.study(**RICH, **ONE_MODEL)
    series = await finish(lab, await begin(lab, study, "pilot", 3, max_usd=90))
    await compute(lab, study, series)
    path, folder = await export(lab, study, series, tmp_path / "one")
    assert path.name == "scripted-study-rounds-pilot.zip"
    names = [f"round-0{k + 1}-pilot-r{k}" for k in range(3)]
    assert sorted(p.name for p in folder.iterdir()) == [*names, "rounds"]
    for name in names:  # each is the ordinary bundle of its round
        code, out = verify(folder / name)
        assert code == 0 and "The bundle holds." in out, out
        assert (folder / name / "data/trials.parquet").exists()
    code, out = run(folder, CHECK, "-S")
    assert code == 0, out
    assert out.count("The bundle holds.") == 3 and "The rounds hold." in out
    summary = summary_of(folder)
    told = len([a for a in summary["agreement"] if a["icc"] is not None])
    assert told > 4 and f"{4 * len(summary['contrasts'])} numbers of the spread and {told} agreements" in out
    assert [r["folder"] for r in summary["rounds"]] == names and summary["same_items"]
    assert {c["contrast"] for c in summary["contrasts"]} >= {"H1", "H2", "H3", "S1", "S2", "S3"}
    # The table holds the same, and names that a spreadsheet would run are quoted in it.
    rows = list(csv.DictReader((folder / "rounds/summary.csv").open(encoding="utf-8")))
    assert len(rows) == 3 * len(summary["contrasts"])
    assert {r["contrast"] for r in rows} >= {"H1", "rate:right:=C"} and rows[0]["round"] == "1"
    for name in ("README.txt", "summary.caption.txt"):
        text = (folder / "rounds" / name).read_text()
        assert "Data classes: pilot (for planning only" in text and "not added up" in text
    # The same data gives the same bytes.
    again, _ = await export(lab, study, series, tmp_path / "two")
    assert again.read_bytes() == path.read_bytes()


async def test_a_changed_number_is_found(lab, tmp_path, monkeypatch):
    rich(monkeypatch)
    same_items(monkeypatch)
    study = await lab.study(**RICH, **ONE_MODEL)
    series = await finish(lab, await begin(lab, study, "pilot", 2, max_usd=90))
    await compute(lab, study, series)
    _, folder = await export(lab, study, series, tmp_path / "one")
    good = (folder / "rounds/summary.json").read_text()

    def forged(change):
        summary = json.loads(good)
        change(summary)
        (folder / "rounds/summary.json").write_text(json.dumps(summary))
        reseal_rounds(folder)
        code, out = run(folder, CHECK, "-S")
        assert code == 1 and "The rounds do NOT hold." in out
        return out

    contrast = next(i for i, c in enumerate(json.loads(good)["contrasts"]) if c["sd"])
    icc = next(i for i, a in enumerate(json.loads(good)["agreement"]) if a["icc"] is not None)
    assert "sd is 9" in forged(lambda s: s["contrasts"][contrast].update(sd=9))
    assert "mean is 9" in forged(lambda s: s["contrasts"][contrast].update(mean=9))
    assert "estimate is 9" in forged(lambda s: s["contrasts"][contrast]["rounds"][1].update(estimate=9))
    assert "agreement on" in forged(lambda s: s["agreement"][icc].update(icc=0.99))
    assert "other trials" in forged(lambda s: s["contrasts"][0].update(trial_set_hash="0" * 64))
    (folder / "rounds/summary.json").write_text(good)
    reseal_rounds(folder)
    assert run(folder, CHECK, "-S")[0] == 0
    # A forger who changes a score of one round and seals that round again.
    round_2 = folder / "round-02-pilot-r1"
    text = (round_2 / "data/outputs.jsonl").read_text()
    (round_2 / "data/outputs.jsonl").write_text(text + " ")
    code, out = run(folder, CHECK, "-S")
    assert code == 1 and "round-02-pilot-r1: data/outputs.jsonl: changed" in out
    (folder / "rounds/more.txt").write_text("x")
    assert "rounds/more.txt: not part of the bundle" in run(folder, CHECK, "-S")[1]


async def test_a_confirm_series_names_every_class_and_agrees_within_the_replications(
    lab, tmp_path, monkeypatch
):
    def steady(self, spec, m, cost):
        place = int(spec.unit.rsplit("/", 1)[1])
        right = place % 2 if spec.seed % 10 < 8 else spec.seed % 2
        return Raw(output=json.dumps({"right": right, "part": right / 2}))

    from tests.research.test_bundle import score

    rich(monkeypatch, steady, score)
    same_items(monkeypatch)
    study = await lab.study(**{**RICH, **ONE_MODEL, "stages": {**RICH["stages"], "replicate": 12}})
    await lab.freeze(study)
    series = await finish(lab, await begin(lab, study, "confirm", 3))
    await compute(lab, study, series)
    _, folder = await export(lab, study, series, tmp_path / "one")
    code, out = run(folder, CHECK, "-S")
    assert code == 0, out
    summary = summary_of(folder)
    assert [r["data_class"] for r in summary["rounds"]] == ["confirmatory", "replication", "replication"]
    assert len(summary["data_classes"]) == 2 and all(
        text in (folder / "rounds" / name).read_text()
        for name in ("README.txt", "summary.caption.txt", "rounds.R")
        for text in summary["data_classes"]
    )
    told = [a for a in summary["agreement"] if a["icc"] is not None]
    assert told and all([r["round"] for r in a["rounds"]] == [2, 3] for a in told)


async def test_a_closed_round_stays_closed_in_the_zip(lab, tmp_path, monkeypatch):
    study = await lab.study()
    await lab.freeze(study)
    series = await begin(lab, study, "confirm", 2)
    done = 0

    def some():
        nonlocal done
        done += 1
        if done == 9:
            worker.stop()

    worker = lab.worker(on_progress=some)
    await worker.run_stage((await members(lab, series))[0].id)
    _, folder = await export(lab, study, series, tmp_path / "one")
    code, out = run(folder, CHECK, "-S")
    assert code == 0 and "There is no summary in this bundle" in out, out
    assert summary_of(folder)["contrasts"] == [] == summary_of(folder)["agreement"]
    assert "are closed" in (folder / "rounds/README.txt").read_text()
    assert not (folder / "round-01-confirm-r0/data/scores.csv").exists()
    assert "scripted_oracle" not in (folder / "rounds/summary.json").read_text()


async def test_a_summary_that_is_missing_or_out_of_date_is_said(lab, tmp_path):
    study = await lab.study()
    series = await drive(lab, await begin(lab, study, "scripted", 2))
    _, folder = await export(lab, study, series, tmp_path / "one")
    assert "No summary has been computed" in (folder / "rounds/README.txt").read_text()
    assert run(folder, CHECK, "-S")[0] == 0
    await compute(lab, study, series)
    trial = (await lab.trials((await members(lab, series))[0]))[0]
    async with lab.sessionmaker() as s:
        await s.execute(update(LabTrial).where(LabTrial.id == trial.id).values(failure="refusal"))
        await s.commit()
    _, folder = await export(lab, study, series, tmp_path / "two")
    assert "after the summary was computed" in (folder / "rounds/README.txt").read_text()
    assert summary_of(folder)["contrasts"] == []


async def test_the_limit_counts_all_rounds_together(lab, tmp_path):
    study = await lab.study()
    series = await drive(lab, await begin(lab, study, "scripted", 3))
    path, _ = await export(lab, study, series, tmp_path / "one")
    size = path.stat().st_size
    with pytest.raises(BundleTooLarge):
        await export(lab, study, series, tmp_path / "two", max_bytes=size - 1000)
    assert not list((tmp_path / "two").iterdir())


@pytest.mark.skipif(shutil.which("Rscript") is None, reason="R is not on this machine")
async def test_the_r_script_prints_and_draws_every_number(lab, tmp_path, monkeypatch):
    rich(monkeypatch, act)
    study = await lab.study(**RICH, **ONE_MODEL)
    series = await finish(lab, await begin(lab, study, "scripted", 3))
    await compute(lab, study, series)
    _, folder = await export(lab, study, series, tmp_path / "one")
    done = subprocess.run(  # noqa: S603, ASYNC221
        [shutil.which("Rscript"), "rounds/rounds.R"], cwd=folder, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stdout + done.stderr
    first = summary_of(folder)["contrasts"][0]
    assert "== H1 | scripted/team" in done.stdout and "Data classes: scripted (known" in done.stdout
    assert f"mean {first['mean']:.4f} from {first['low']:.4f} to {first['high']:.4f}" in done.stdout
    assert f"standard deviation between rounds {first['sd']:.4f}" in done.stdout
    assert (folder / "rounds.pdf").stat().st_size > 2000


def test_the_check_needs_nothing_but_an_old_python():
    source = (Path(BACKEND) / "argus/research/bundle_verify_rounds.py").read_text()
    tree = ast.parse(source, feature_version=(3, 9))
    names = {
        (n.module if isinstance(n, ast.ImportFrom) else a.name).split(".")[0]
        for n in ast.walk(tree)
        if isinstance(n, ast.Import | ast.ImportFrom)
        for a in n.names
    }
    assert names <= {"__future__", "csv", "hashlib", "importlib", "json", "math", "os", "re"} | {
        *("subprocess", "sys", "typing"),
    }


def test_both_ways_of_working_out_the_agreement_give_the_same():
    """The one in the bundle shares no code with the Lab's."""
    import numpy as np

    from argus.research import bundle_verify_rounds, stats

    rng = np.random.default_rng(4)
    for k in (2, 5):
        table = rng.normal(size=(20, 1)) + rng.normal(size=(20, k))
        again = bundle_verify_rounds.icc(table.tolist())
        assert again == pytest.approx(stats.intraclass(table).absolute)
    assert scripted_pack.PACK.name  # the pack that makes the data of this file
