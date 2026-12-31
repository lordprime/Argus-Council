"""``argus-lab go``: a plan file from start to finish, and on again after an interruption."""

from __future__ import annotations

import subprocess
import sys
import zipfile

import pytest

from argus.research import cli, planfile

TOUR = next(e.text for e in planfile.examples() if e.name == "scripted-tour")
SMALL = """
study: team-fdr
units: {per_world: 12}
stages: {scripted: 12}
rounds: {count: 2, stage: scripted}
correlate:
  registered: [[sent, any_false_finding]]
"""


@pytest.fixture
def go(tmp_path, monkeypatch, capsys):
    from argus.core.config import get_settings

    monkeypatch.setenv("ARGUS_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/lab.db")
    monkeypatch.setenv("ARGUS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()

    def run(text: str, *more: str) -> tuple[int, str]:
        (tmp_path / "plan.yaml").write_text(text)
        code = cli.main(["go", "plan.yaml", *more])
        out = capsys.readouterr()
        return code, out.out + out.err

    yield run
    get_settings.cache_clear()


def test_a_plan_runs_from_the_file_to_an_export_that_checks_itself(go, tmp_path):
    code, said = go(SMALL)
    assert code == 0, said
    for step in ("1 of 7. The plan", "4 of 7. The rounds", "6 of 7. The correlations", "7 of 7. The export"):
        assert step in said
    assert "2 of 2 done" in said and "any_false_finding" in said
    with zipfile.ZipFile(tmp_path / "team-fdr-rounds-scripted.zip") as z:
        z.extractall(tmp_path / "out")
    (check,) = (tmp_path / "out").rglob("verify_rounds.py")
    ran = subprocess.run([sys.executable, "-I", str(check)], capture_output=True, text=True, timeout=120)  # noqa: S603
    assert ran.returncode == 0, ran.stdout + ran.stderr


def test_the_same_command_does_nothing_twice(go):
    go(SMALL)
    code, said = go(SMALL)
    assert code == 0, said
    assert "All that this stage needs have passed" in said
    assert "round 1 of 2" not in said  # no trial ran again
    assert "2 of 2 done" in said


def test_a_confirmatory_plan_is_stored_and_waits_for_the_freeze(go):
    code, said = go(SMALL.replace("stage: scripted", "stage: confirm"))
    assert code == cli.REFUSED
    assert "argus-lab freeze team-fdr" in said and "stored as the draft" in said
    assert "The rounds" not in said


def test_a_mistake_in_the_file_is_shown_with_its_line_and_nothing_starts(go):
    code, said = go(SMALL.replace("study: team-fdr", "study: team-fdr\nround: 3"))
    assert code == cli.REFUSED
    assert "plan.yaml:3:" in said and "rounds" in said
    assert "1 of 7" not in said


def test_a_paid_stage_without_its_benchmarks_stops_before_the_checks(go, monkeypatch):
    from argus.research.datasets import registry

    def closed(name, **_):
        raise registry.DatasetError(f"{name}: the source answered HTTP 503")

    monkeypatch.setattr(registry, "fetch", closed)
    code, said = go(TOUR, "--stage", "smoke")
    assert code == cli.REFUSED
    assert "the source answered HTTP 503" in said and "4 of 4 benchmarks are not ready" in said
    assert "3 of 7" not in said
