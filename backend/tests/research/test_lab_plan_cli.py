"""``argus-lab plan``: the whole plan is checked and shown before anything runs."""

from __future__ import annotations

import json
import sqlite3

import pytest

from argus.core.config import Settings
from argus.research import cli, planfile, seams
from argus.research.manifest import digest
from tests.research import scripted_pack
from tests.research.lab_env import sqlite_url

PLAN = """\
# Mine
study: scripted-study
rounds: {count: 2, stage: scripted}
record: [right, cost]
"""


@pytest.fixture
def lab(tmp_path, monkeypatch, capsys):
    scripted_pack.install()
    settings = Settings(
        env="test",
        database_url=sqlite_url(tmp_path),
        secret_key="test-secret-key-long-enough-1234567890",
        model_price_feed_url="",
    )
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "configure_logging", lambda *a: None)
    monkeypatch.setattr(seams, "code_commit", lambda: "c" * 40)
    monkeypatch.setattr(seams, "required_checks", lambda pack, stage: [])

    def call(*args):
        code = cli.main([str(a) for a in args])
        out = capsys.readouterr()
        return code, out.out + out.err

    call.file = tmp_path / "plan.yaml"
    call.file.write_text(PLAN)
    call.query = lambda sql: sqlite3.connect(tmp_path / "lab.db").execute(sql).fetchall()
    return call


def test_a_plan_is_shown_before_anything_runs(lab):
    code, out = lab("plan", lab.file)
    assert code == 0, out
    assert "scripted-study: 2 rounds of the scripted stage" in out
    assert "18 trials in a round, 36 in all" in out
    assert "$0.00" in out and "Nothing has run" in out
    assert digest(planfile.parse(PLAN).manifest) in out
    assert lab.query("select count(*) from lab_studies") == [(0,)]  # and nothing is stored
    code, out = lab("plan", lab.file, "--stage", "pilot")
    assert code == 0 and "1 round of the pilot stage" in out and "no estimate yet" in out


def test_a_plan_as_json(lab):
    code, out = lab("plan", lab.file, "--json")
    said = json.loads(out)
    assert code == 0 and said["ok"] and said["report"]["trials_total"] == 36 and said["problems"] == []
    lab.file.write_text("study: scripted-study\nroundz: 2\n")
    code, out = lab("plan", lab.file, "--json")
    said = json.loads(out)
    assert code == 1 and not said["ok"] and said["problems"][0]["line"] == 2 and said["report"] is None


def test_every_problem_is_printed_with_its_line(lab):
    lab.file.write_text("study: scripted-study\nroundz: 2\nstages: {pilot: 90}\n")
    code, out = lab("plan", lab.file)
    assert code == 1
    assert f"{lab.file}:2:1  roundz: there is no such setting. Did you mean rounds?" in out
    assert f"{lab.file}:3:10  stages.pilot: must be 60 or less, not 90" in out
    code, out = lab("plan", lab.file, "--save")
    assert code == 1 and lab.query("select count(*) from lab_studies") == [(0,)]


def test_files_that_cannot_be_read(lab, tmp_path):
    code, out = lab("plan", tmp_path / "none.yaml")
    assert code == 1 and "none.yaml" in out
    lab.file.write_bytes(b"study: \xff\xfe\n")
    code, out = lab("plan", lab.file)
    assert code == 1 and "UTF-8" in out
    lab.file.write_bytes(b"x" * 1_100_000)
    assert lab("plan", lab.file)[0] == 1
    code, out = lab("plan")
    assert code == 1 and "--examples" in out


def test_the_examples_can_be_listed_and_printed(lab):
    code, out = lab("plan", "--examples")
    assert code == 0 and all(e.name in out and e.title in out for e in planfile.examples())
    code, out = lab("plan", "--example", "study-1-team-false-discovery")
    assert code == 0 and out.startswith("# Study 1") and planfile.parse(out)
    code, out = lab("plan", "--example", "study-1")
    assert code == 1 and "study-1-team-false-discovery" in out


def test_a_plan_is_stored_as_the_studys_draft_with_its_own_text(lab):
    code, out = lab("plan", lab.file, "--save")
    assert code == 0 and "draft" in out
    sha = digest(planfile.parse(PLAN).manifest)
    assert lab.query("select version, sha256, source, frozen_at from lab_protocols") == [(1, sha, PLAN, None)]
    # The stages run by it.
    code, out = lab("run", "scripted-study", "--stage", "scripted")
    assert code == 0, out
    # And it comes back as it was written, comments and all.
    code, out = lab("plan", "--export", "scripted-study")
    assert (code, out) == (0, PLAN)


def test_a_frozen_plan_stays_and_a_changed_one_becomes_the_next_version(lab, monkeypatch):
    lab("plan", lab.file, "--save")
    with sqlite3.connect(lab.file.parent / "lab.db") as db:
        db.execute("update lab_protocols set frozen_at = '2027-01-04 09:00:00'")
    code, out = lab("plan", lab.file, "--save")
    assert code == 0 and "version 1, which is frozen" in out
    lab.file.write_text(PLAN.replace("count: 2", "count: 3"))
    code, out = lab("plan", lab.file, "--save")
    assert code == 0 and "version 2" in out and "Version 1 is frozen and stays as it is" in out


def test_an_export_goes_to_a_file_and_never_over_another(lab, tmp_path):
    lab("run", "scripted-study", "--stage", "scripted")  # a draft that no file made
    out = tmp_path / "out.yaml"
    code, said = lab("plan", "--export", "scripted-study", "--out", out)
    assert code == 0 and str(out) in said
    ((sha,),) = lab.query("select sha256 from lab_protocols")
    assert digest(planfile.parse(out.read_text()).manifest) == sha
    code, said = lab("plan", "--export", "scripted-study", "--out", out)
    assert code == 1 and "there already" in said
    assert lab("plan", "--export", "team-fdr")[0] == 1


def test_the_estimate_comes_from_the_studys_own_trials(lab):
    lab("run", "scripted-study", "--stage", "smoke")
    code, out = lab("plan", lab.file, "--stage", "pilot")
    assert code == 0 and "mean of" in out
