"""The evidence bundle with several datasets and correlations: a stranger can work every one of them out
again. Every trial is scripted by the test; none of the numbers is a finding."""

from __future__ import annotations

import asyncio
import csv
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import update

from argus.providers.types import Usage
from argus.research import bundle_verify, correlation_text, correlations, results
from argus.research.correlations import Request
from argus.research.packs.base import Raw, Unit
from argus.research.tables import LabResult, LabStudy
from tests.research import scripted_pack
from tests.research.lab_env import open_lab, sqlite_url
from tests.research.test_bundle import (
    RICH,
    URL,
    edit_csv,
    export,
    finish,
    postgres,
    read,
    reseal,
    rich,
    run,
    set_in,
    verify,
)

PLAN = {
    "registered": [
        ["cost", "right"],
        ["disagreement", "turns"],
        {"x": "turns", "y": "part", "within": True},
        ["tokens", "cost"],
    ],
    "explore": "all",
    "by": ["dataset", "condition"],
}
SETS = {"noise": ("=sums", "logic"), "planted": ("logic",)}


def units(self, stage, m):
    n = getattr(m.stages, stage)
    return [
        Unit(
            f"{w}/{i:04d}", w, {"dataset": SETS[w][i % len(SETS[w])], "stratum": "even" if i % 4 < 2 else ""}
        )
        for w in m.worlds
        for i in range(n)
    ]


def act(self, spec, m, cost):
    """Harder items take more turns and come out right less often; a few trials fail."""
    hard, luck = spec.data_seed % 7, spec.seed % 1009 / 1009
    turns = 1 + (hard + spec.seed % 5) // 2
    usage = Usage(input_tokens=50 * turns + hard, output_tokens=3 * turns)
    detail = {"measures": {"turns": turns, "calls": spec.seed % 4, "cost": 2, "said": "a text"}}
    if spec.arm == "B" and spec.data_seed % 11 == 0:
        return Raw(output="", failure="refusal", usage=usage, detail=detail)
    right = luck < 0.9 - hard / 10 + (0.1 if spec.arm == "B" else 0)
    return Raw(output=json.dumps({"right": right, "part": round(luck, 3)}), usage=usage, detail=detail)


async def correlate(lab, study, *requests, stage="scripted"):
    async with lab.sessionmaker() as s:
        study = await s.get_one(LabStudy, study.id)
        out = await correlations.compute_planned(s, study, stage)
        for request in requests:
            out += await correlations.compute(s, study, stage, 0, request)
        await s.commit()
        return out


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    root = tmp_path_factory.mktemp("correlations")

    async def go(monkeypatch):
        async with open_lab(sqlite_url(root), monkeypatch) as lab:
            rich(monkeypatch, act)
            monkeypatch.setattr(scripted_pack.ScriptedPack, "units", units)
            study = await lab.study(**RICH | {"correlate": PLAN, "replicates": {"default": 2}})
            await finish(lab, study, "scripted")
            async with lab.sessionmaker() as s:
                await results.compute(s, await s.get_one(LabStudy, study.id), "scripted")
                await s.commit()
            stored = await correlate(
                lab,
                study,
                Request("all", within=True),
                Request((("turns", "right"),), points="dataset"),
                Request((("turns", "calls"),), by=("model",), conditions=("A", "=C")),
            )
            path, folder = await export(lab, study, root / "out")
            again, _ = await export(lab, study, root / "again")
            async with lab.sessionmaker() as s:
                files = await correlations.export_files(s, study, "scripted")
            return SimpleNamespace(path=path, again=again, folder=folder, stored=stored, files=files)

    with pytest.MonkeyPatch.context() as monkeypatch:
        yield asyncio.run(go(monkeypatch))


@pytest.fixture
def folder(made, tmp_path):
    return Path(shutil.copytree(made.folder, tmp_path / "bundle"))


def related(folder):
    return [r for r in read(folder, "results.json")["results"] if r["kind"] == "correlation"]


# ------------------------------------------------------------ anyone can check it
def test_python_alone_recomputes_every_correlation(made):
    code, out = verify(made.folder)
    assert code == 0, out
    found = related(made.folder)
    computed = [r for r in found if r["estimate"] is not None]
    assert len(found) == len(made.stored) and len(computed) > 100
    assert f"{len(computed)} correlations recomputed from the trials, all equal" in out
    methods = {r["detail"]["method"] for r in computed}
    assert methods == {"pearson", "spearman", "phi", "point_biserial", "repeated_measures"}
    kinds = {r["kind"] for r in read(made.folder, "results.json")["results"]}
    assert kinds >= {"by_dataset", "heterogeneity", "correlation", "primary", "descriptive"}


def test_intervals_and_p_values_come_out_the_same_from_the_files_alone(made):
    code, out = run(made.folder, "recompute.py")
    total = len(read(made.folder, "results.json")["results"])
    assert code == 0 and f"{total} results recomputed from the CSV files, 0 differ" in out, out[-2000:]
    source = (made.folder / "recompute.py").read_text() + (made.folder / "verify.py").read_text()
    assert "import argus" not in source and "from argus" not in source


@pytest.mark.parametrize("field", ["estimate", "ci_low", "ci_high", "p_value", "p_adjusted", "n"])
def test_a_changed_correlation_with_new_sums_is_found(folder, field):
    data = read(folder, "results.json")
    r = next(r for r in data["results"] if r["kind"] == "correlation" and r["ci_low"] is not None)
    r[field] = r[field] + 1 if field == "n" else r[field] * 0.9 + 0.01
    (folder / "results.json").write_text(json.dumps(data))
    reseal(folder)
    code, out = verify(folder)
    if field in ("ci_low", "ci_high", "p_value"):  # they need numpy: verify.py says that it left them out
        code, out = run(folder, "recompute.py")
    assert code == 1 and field in out and "FAIL" in out


def test_a_number_given_to_a_refused_pair_or_a_missing_row_is_found(folder):
    whole = read(folder, "results.json")
    refused = next(r for r in whole["results"] if r["detail"].get("refused"))
    refused["estimate"] = 0.4
    (folder / "results.json").write_text(json.dumps(whole))
    reseal(folder)
    assert "estimate is 0.4, recomputed None" in verify(folder)[1]
    refused["estimate"] = None
    whole["results"].remove(refused)
    (folder / "results.json").write_text(json.dumps(whole))
    reseal(folder)
    code, out = verify(folder)
    assert code == 1 and "its family of tests is not complete" in out


def test_the_table_of_measures_is_checked_against_the_trials(made, folder):
    with (folder / "data/measures.csv").open(newline="") as f:
        given = list(csv.DictReader(f))
    assert len(given) == 640 and {r["round"] for r in given} == {"scripted/r0"}
    assert {"right", "part", "turns", "calls", "recorded:cost", "seconds", "tokens"} <= set(given[0])
    assert "said" not in given[0]
    edit_csv(folder, "measures", lambda rows: set_in(rows, "turns", "99.0"))
    code, out = verify(folder)
    assert code == 1 and "measures: trial 0, turns is not what was recorded" in out


def test_the_lab_and_the_bundle_agree_on_every_measure(made):
    """Two programs that share no code: the Lab's table and the one verify.py makes from the raw files."""
    ours = correlation_text.read_table(made.files["data.csv"])
    with (made.folder / "data/measures.csv").open(newline="") as f:
        theirs = list(csv.DictReader(f))
    assert len(ours) == len(theirs) and set(ours[0]) == set(theirs[0])
    for a, b in zip(ours, theirs, strict=True):
        assert a == b


# ------------------------------------------------------------ results by dataset
def test_the_rows_by_dataset_recompute_and_a_change_is_found(folder):
    data = read(folder, "results.json")
    spread = next(r for r in data["results"] if r["contrast"] == "H1@datasets")
    assert [d["dataset"] for d in spread["detail"]["datasets"]] == ["=sums", "logic"]
    assert spread["p_value"] is not None
    spread["estimate"] += 0.01
    spread["detail"]["datasets"][0]["estimate"] += 0.01
    next(r for r in data["results"] if r["contrast"] == "H1@logic")["estimate"] = 0.5
    (folder / "results.json").write_text(json.dumps(data))
    reseal(folder)
    out = verify(folder)[1]
    assert "result H1@datasets" in out and "result H1@logic" in out
    assert "the effects of the datasets are not what the scores give" in out
    spread["estimate"] -= 0.01
    spread["p_value"] = 0.0321
    (folder / "results.json").write_text(json.dumps(data))
    assert "H1@datasets (scripted/team): p_value is 0.0321" in run(folder, "recompute.py")[1]


# ------------------------------------------------------------ what people read
def test_every_text_with_a_correlation_says_that_it_shows_no_cause(made):
    tex = (made.folder / "tables/correlations.tex").read_text()
    for text in (
        tex,
        (made.folder / "tables/correlations.caption.txt").read_text(),
        (made.folder / "analysis/correlations.R").read_text(),
        made.files["README.txt"],
        made.files["correlations.R"],
    ):
        assert "does not show cause" in text.replace("\n", " ") and "scripted" in text
    assert "do not show cause" in (made.folder / "README.md").read_text()
    # The protocol was a draft, so nothing in it is called registered.
    assert "not registered: the protocol was not frozen" in tex
    assert (
        "Cost in USD" in tex and r"\input{correlations}" in (made.folder / "tables/preview.tex").read_text()
    )
    names = {p.name for p in (made.folder / "tables").glob("*.tex")}
    assert {"by-dataset-1-scripted-team.tex", "rates-by-dataset-1-scripted-team.tex"} <= names
    assert "heterogeneity-1-scripted-team.tex" in names


def test_the_list_of_correlations_holds_the_stored_numbers(made):
    listed = correlation_text.read_table(made.files["correlations.csv"])
    assert listed == correlation_text.read_table((made.folder / "tables/correlations.csv").read_text())
    stored = {(r.detail["family_id"], r.contrast): r for r in made.stored}
    assert len(listed) == len(stored)
    for row, r in zip(listed, related(made.folder), strict=True):
        mine = stored[r["detail"]["family_id"], r["contrast"]]
        assert row["estimate"] == ("" if mine.estimate is None else repr(mine.estimate))
        assert row["p_adjusted"] == ("" if mine.p_adjusted is None else repr(mine.p_adjusted))
        assert (row["refused"] == "") == (mine.estimate is not None)


def test_the_r_script_names_columns_that_exist(made):
    script = made.files["correlations.R"]
    listed = made.files["correlations.csv"].splitlines()[0].split(",")
    data = made.files["data.csv"].splitlines()[0].split(",")
    assert set(re.findall(r"\br\$(\w+)", script)) <= set(listed)
    assert set(re.findall(r"\bpart\$(\w+)", script)) <= set(data)
    assert "cor.test(" in script and "rmcorr" in script


@pytest.mark.skipif(shutil.which("Rscript") is None, reason="R is not installed")
def test_r_gives_the_same_correlations(made, tmp_path):
    for name, text in made.files.items():
        (tmp_path / name).write_text(text)
    for where, script in ((tmp_path, "correlations.R"), (made.folder, "analysis/correlations.R")):
        done = subprocess.run(["Rscript", script], cwd=where, capture_output=True, text=True)  # noqa: S603, S607
        assert done.returncode == 0, done.stdout[-1500:] + done.stderr[-1500:]
        assert f"{len(made.stored)} correlations, 0 different" in done.stdout
        assert "Data class: scripted" in done.stdout and "does not show cause" in done.stdout


@pytest.mark.skipif(shutil.which("pdflatex") is None, reason="LaTeX is not installed")
def test_the_tables_compile(folder):
    done = subprocess.run(
        ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", "preview.tex"],  # noqa: S607
        cwd=folder / "tables",
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout[-2000:]


def test_the_same_data_gives_the_same_bytes(made):
    assert made.path.read_bytes() == made.again.read_bytes()


# ------------------------------------------------------------ what is left out
async def test_a_family_that_rests_on_older_trials_goes_as_a_whole(tmp_path, monkeypatch):
    async with open_lab(sqlite_url(tmp_path), monkeypatch) as lab:
        rich(monkeypatch, act)
        monkeypatch.setattr(scripted_pack.ScriptedPack, "units", units)
        study = await lab.study(**RICH | {"correlate": PLAN})
        await finish(lab, study, "scripted")
        await correlate(lab, study)
        async with lab.sessionmaker() as s:
            one = (await s.execute(LabResult.__table__.select())).mappings().first()
            await s.execute(
                update(LabResult).where(LabResult.id == one["id"]).values(trial_set_hash="0" * 64)
            )
            await s.commit()
        _, folder = await export(lab, study, tmp_path / "out")
        families = {r["detail"]["family_id"] for r in related(folder)}
        assert one["detail"]["family_id"] not in families and len(families) == 1
        assert "rested on trials that have changed since" in (folder / "README.md").read_text()
        assert verify(folder)[0] == 0


@pytest.mark.parametrize("url", ["sqlite", postgres])
async def test_both_databases_give_correlations_that_hold(url, tmp_path, monkeypatch):
    async with open_lab(sqlite_url(tmp_path) if url == "sqlite" else URL, monkeypatch) as lab:
        rich(monkeypatch, act)
        monkeypatch.setattr(scripted_pack.ScriptedPack, "units", units)
        study = await lab.study(**RICH | {"correlate": PLAN})
        await finish(lab, study, "scripted")
        rows = await correlate(lab, study, Request("all", within=True))
        _, folder = await export(lab, study, tmp_path / "out")
        assert len(related(folder)) == len(rows)
        assert verify(folder)[0] == 0 and run(folder, "recompute.py")[0] == 0


def test_the_measures_of_a_withheld_detail_are_numbers_only():
    from argus.research.bundle import _numbers

    detail = {"measures": {"turns": 3, "quote": "the item's text", "list": [1]}, "note": "text"}
    assert _numbers(detail) == {"measures": {"turns": 3}}
    assert _numbers({"note": "text"}) == {}


def test_ranks_and_ties_of_the_standard_library_match_scipy():
    from scipy import stats as sp

    xs, ys = [3.0, 1.0, 3.0, 2.0, 5.0, 1.0, 1.0, 9.0], [1.0, 0.5, 2.0, 2.0, 4.0, 0.5, 3.0, 3.5]
    assert bundle_verify.ranks(xs) == sp.rankdata(xs).tolist()
    assert bundle_verify.pearson(xs, ys) == pytest.approx(sp.pearsonr(xs, ys).statistic)
