"""``argus-lab rounds``: from an empty database to the export, with the scripted test pack."""

from __future__ import annotations

import json
import re
import zipfile

import pytest

from argus.research import cli, results, rounds, seams, stages
from tests.research import scripted_pack
from tests.research.test_cli import lab, query

__all__ = ["lab"]  # the fixture
STUDY = scripted_pack.STUDY
RUN = ("rounds", "run", STUDY, "--stage", "scripted")
SERIES = "select state, rounds, added_rounds, note from lab_series order by created_at"
MEMBERS = "select round_no, stage, repeat, state from lab_stages order by round_no"


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(results, "RESAMPLES", 100)


def priced(monkeypatch, **changes):
    conditions = {"A": {"cost": 0.1}, "B": {"cost": 0.1}}
    plan = scripted_pack.manifest_dict(
        conditions=conditions, worlds={"noise": {"tests": 4}}, budget={"trial_usd": 0.1, "stage_usd": 5}
    )
    monkeypatch.setattr(scripted_pack.PACK, "default_manifest", lambda: {**plan, **changes})


def test_one_command_runs_every_round_and_again_does_nothing(lab):
    code, out = lab(*RUN, "--rounds", "3")
    assert code == 0, out
    for k in (1, 2, 3):
        assert f"round {k} of 3 (scripted repeat {k - 1}, scripted), 18 trials" in out
    assert "Rounds of scripted: complete, 3 of 3 done" in out
    assert query(lab, SERIES) == [("complete", 3, 0, "")]
    code, out = lab(*RUN, "--rounds", "3")
    assert code == 0 and "rounds add" in out and "round 1 of" not in out
    assert query(lab, MEMBERS) == [(k + 1, "scripted", k, "complete") for k in range(3)]
    code, out = lab(*RUN, "--rounds", "5")
    assert code == 1 and "3 rounds of this stage were started before, not 5" in out
    assert lab(*RUN, "--rounds", "1", "--new")[0] == 0
    assert [r[0:2] for r in query(lab, SERIES)] == [("complete", 3), ("complete", 1)]
    code, out = lab(*RUN[:-1], "pilot")
    assert code == 1 and "--rounds N" in out


def test_status_results_add_and_export(lab, tmp_path):
    lab(*RUN, "--rounds", "2")
    code, out = lab("rounds", "status", STUDY)
    assert code == 0 and "round 2: scripted repeat 1 (scripted): complete, 18 of 18 trials done" in out
    code, out = lab("rounds", "results", STUDY)
    assert code == 0, out
    assert re.search(
        r"H1  scripted/team  B above A on right\n  round 1 \(scripted repeat 0, scripted\)  0 ", out
    )
    assert "standard deviation between rounds 0" in out and "Every round makes new units" in out
    code, out = lab("rounds", "add", STUDY, "1")
    assert code == 0 and f"argus-lab rounds run {STUDY} --stage scripted" in out
    code, out = lab(*RUN)
    assert code == 0 and "round 3 of 3" in out and "round 1 of 3" not in out
    assert query(lab, SERIES) == [("complete", 3, 1, "")]
    code, out = lab("rounds", "export", STUDY, "--out", str(tmp_path / "all.zip"))
    assert code == 0 and "verify_rounds.py" in out
    with zipfile.ZipFile(tmp_path / "all.zip") as z:
        [name] = [n for n in z.namelist() if n.endswith("rounds/summary.json")]
        summary = json.loads(z.read(name))
    assert len(summary["rounds"]) == 3 and summary["contrasts"][0]["mean"] == 0
    code, out = lab("rounds", "status", "team-fdr")
    assert code == 1 and "There is no study" in out


def test_the_number_of_rounds_may_come_from_the_protocol(lab, monkeypatch):
    plan = scripted_pack.manifest_dict(rounds={"count": 2, "stage": "scripted"})
    monkeypatch.setattr(scripted_pack.PACK, "default_manifest", lambda: plan)
    code, out = lab(*RUN)
    assert code == 0 and "2 of 2 done" in out


def test_a_refused_start_says_why_and_leaves_nothing(lab):
    code, out = lab("rounds", "run", STUDY, "--stage", "confirm", "--rounds", "2")
    assert code == 1 and "The protocol is not frozen" in out
    assert query(lab, SERIES) == []


def test_the_cap_of_all_rounds_holds_at_the_shell(lab, monkeypatch):
    priced(monkeypatch)
    args = ("rounds", "run", STUDY, "--stage", "pilot", "--rounds", "2")
    code, out = lab(*args, "--max-usd", "1.2")  # eight trials of $0.10 a round
    assert code == cli.UNFINISHED and "round 2 of 2" in out
    assert "stopped, 1 of 2 done, $1.20 of $1.20 spent. Round 2 reached its spending cap" in out
    code, out = lab(*args)
    assert code == 1 and "Round 2 has spent $0.40 of the $0.40 it may cost. Give it a higher cap" in out
    code, out = lab(*args, "--max-usd", "2")
    assert code == 0 and "2 of 2 done, $1.60 of $2.00 spent" in out


def test_the_same_command_goes_on_after_an_interruption(lab, monkeypatch):
    """Ctrl-C during the second round: the trial under way is finished and nothing is lost."""
    from argus.research import cli_rounds

    ran, real = [], cli_rounds.Worker

    class Interrupted(real):
        async def _after(self, stage_id):
            ended = await super()._after(stage_id)
            ran.append(stage_id)
            if len(set(ran)) == 2:
                self.stop()
            return ended

    monkeypatch.setattr(cli_rounds, "Worker", Interrupted)
    code, out = lab("rounds", "run", STUDY, "--stage", "pilot", "--rounds", "3", "--max-usd", "50")
    assert code == cli.INTERRUPTED and "The same command goes on" in out
    done = query(lab, "select count(*) from lab_trials where state = 'done'")[0][0]
    assert 24 < done < 48 and query(lab, SERIES)[0][0] == "running"
    monkeypatch.setattr(cli_rounds, "Worker", real)
    code, out = lab("rounds", "run", STUDY, "--stage", "pilot", "--rounds", "3")
    assert code == 0 and "round 2 of 3" in out and "round 1 of 3" not in out
    assert query(lab, "select count(*), max(attempts) from lab_trials") == [(72, 1)]


@pytest.mark.parametrize("now", [False, True])
def test_a_second_shell_stops_the_rounds(lab, monkeypatch, now):
    from argus.research import cli_rounds

    real, told = cli_rounds.Worker, []

    class Watched(real):
        async def _after(self, stage_id):
            if not told:
                told.append(1)
                async with self.env.sessionmaker() as s:
                    [series] = [r for r in await rounds.of_study(s, (await _stage(s, stage_id)).study_id)]
                    await rounds.stop(s, series, after_round=not now)
            return await super()._after(stage_id)

    async def _stage(s, stage_id):
        return await s.get_one(stages.LabStage, stage_id)

    monkeypatch.setattr(cli_rounds, "Worker", Watched)
    code, out = lab("rounds", "run", STUDY, "--stage", "pilot", "--rounds", "2", "--max-usd", "50")
    assert code == cli.UNFINISHED
    text = "Stopped by hand in round 1" if now else "Stopped after round 1 of 2, as asked"
    assert text in out and query(lab, SERIES)[0][3] == text
    assert query(lab, MEMBERS) == [(1, "pilot", 0, "stopped" if now else "complete")]
    code, out = lab("rounds", "stop", STUDY)
    assert code == 1 and "not running" in out
    monkeypatch.setattr(cli_rounds, "Worker", real)
    assert lab("rounds", "run", STUDY, "--stage", "pilot")[0] == 0


def test_checks_run_again_between_paid_rounds_at_the_shell(lab, monkeypatch):
    """The real check of the record: it reads what the last round left."""
    monkeypatch.setattr(seams, "required_checks", lambda pack, stage: [] if stage == "scripted" else ["C11"])
    lab(*RUN, "--rounds", "1")
    assert lab("check", STUDY, "--ids", "C11")[0] == 0
    code, out = lab("rounds", "run", STUDY, "--stage", "pilot", "--rounds", "2", "--max-usd", "50")
    assert code == 0, out
    between = out[out.index("pilot repeat 0 (pilot): complete") : out.index("round 2 of 2")]
    assert re.search(r"C11 +pass", between)


def test_help_is_there_for_every_action(capsys):
    for action in ("run", "stop", "status", "add", "results", "export"):
        with pytest.raises(SystemExit) as done:
            cli.main(["rounds", action, "--help"])
        assert done.value.code == 0 and "usage: argus-lab rounds" in capsys.readouterr().out
