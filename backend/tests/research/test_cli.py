"""Task 8: the ``argus-lab`` command, on SQLite, with the scripted test pack."""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from argus.core.config import Settings
from argus.core.errors import ArgusError
from argus.db.models import User
from argus.providers.types import CompletionRequest, Message
from argus.research import cli, seams, stages
from argus.research.datasets import registry
from argus.research.runtime_env import LOCAL_USER, MeteredRouter, lab_runtime, pick_owner
from tests.research import scripted_datasets, scripted_pack
from tests.research.lab_env import sqlite_url

BACKEND = Path(__file__).parents[2]
RUN = ("run", scripted_pack.STUDY, "--stage", "scripted")


@pytest.fixture
def lab(tmp_path, monkeypatch, capsys):
    """Call the command as a shell would; returns its exit code and what it printed."""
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
        code = cli.main(args)
        out = capsys.readouterr()
        return code, out.out + out.err

    call.settings = settings
    call.db = tmp_path / "lab.db"
    return call


def query(lab, sql):
    with sqlite3.connect(lab.db) as db:
        return db.execute(sql).fetchall()


def test_a_scripted_stage_runs_from_nothing(lab):
    code, out = lab(*RUN)
    assert code == 0, out
    assert "18 of 18 trials done, 0 failed, 0 void" in out
    assert "Data class: scripted" in out and "scripted/team  1.0000" in out
    assert query(lab, "select key, status from lab_studies") == [(scripted_pack.STUDY, "active")]
    assert query(lab, "select email, role, is_active, password_hash from users") == [
        (LOCAL_USER, "member", 0, "!")
    ]
    assert lab(*RUN)[0] == 0  # again: nothing left to do
    assert query(lab, "select count(*), sum(attempts) from lab_trials") == [(18, 18)]


def test_repeats_have_seeds_of_their_own_and_are_reported_as_a_spread(lab, monkeypatch):
    def act(self, spec, m, cost):  # right for a share of units that differs between repeats
        right = spec.arm == "A" and spec.data_seed % 3 == 0
        return scripted_pack.Raw(output=json.dumps({"answer": spec.data_seed % 2 if right else 2}))

    monkeypatch.setattr(scripted_pack.ScriptedPack, "_act", act)
    code, out = lab(*RUN, "--repeat", "4", "--units", "9")
    assert code == 0, out
    assert "over 4 separate repeats, lowest to highest" in out
    means = query(
        lab,
        "select s.repeat, avg(c.value) from lab_scores c join lab_trials t on t.id = c.trial_id "
        "join lab_stages s on s.id = t.stage_id where t.arm = 'A' and t.world = 'noise' group by s.repeat",
    )
    low, high = min(v for _, v in means), max(v for _, v in means)
    assert len(means) == 4 and low < high
    assert f"right  noise  A  scripted/team  {low:.4f} to {high:.4f}" in out
    assert query(lab, "select count(distinct data_seed), count(distinct stage_id) from lab_trials") == [
        (72, 4)
    ]
    # More repeats add to those that are there.
    code, out = lab(*RUN, "--repeat", "5", "--units", "9")
    assert code == 0 and "over 5 separate repeats" in out
    assert query(lab, "select count(*) from lab_stages") == [(5,)]


def test_an_edited_draft_gets_repeats_of_its_own(lab, monkeypatch):
    lab(*RUN, "--repeat", "2")
    monkeypatch.setattr(seams, "settings_hash", lambda m: "edited")
    code, out = lab(*RUN, "--repeat", "2")
    assert code == 0 and "over 2 separate repeats" in out
    assert query(lab, "select repeat, settings_hash = 'edited' from lab_stages order by repeat") == [
        (0, 0),
        (1, 0),
        (2, 1),
        (3, 1),
    ]


def test_a_refused_stage_gives_every_reason(lab):
    code, out = lab("run", scripted_pack.STUDY, "--stage", "confirm")
    assert code == 1
    assert "The stage cannot start:" in out and "The protocol is not frozen" in out
    code, out = lab("run", scripted_pack.STUDY, "--stage", "confirm", "--repeat", "2")
    assert code == 1 and "runs once" in out
    code, out = lab("run", "no-such-study", "--stage", "scripted")
    assert code == 1 and "No study is called 'no-such-study'" in out


def test_the_pilot_command_of_the_plan_runs_under_its_cap(lab):
    code, out = lab(
        *("run", scripted_pack.STUDY, "--stage", "pilot", "--units", "3", "--max-usd", "25"),
    )
    assert code == 0, out
    assert "36 of 36 trials done" in out and "$0.00 of $25.00 spent" in out
    code, out = lab("status")
    assert code == 0
    assert re.search(r"scripted-study: Scripted test pack \(protocol v1, draft\)", out)
    assert "pilot repeat 0 (pilot): complete, 36 of 36 trials done" in out


def test_the_cap_is_shown_when_it_is_reached(lab, monkeypatch):
    conditions = {"A": {"cost": 1.0}, "B": {"cost": 1.0}}
    monkeypatch.setattr(
        scripted_pack.PACK, "default_manifest", lambda: scripted_pack.manifest_dict(conditions=conditions)
    )
    code, out = lab("run", scripted_pack.STUDY, "--stage", "smoke", "--max-usd", "3")
    assert code == 3
    assert "3 of 8 trials done" in out and "$3.00 of $3.00 spent" in out
    assert "The spending cap is reached. Raise it to go on" in out
    assert "stopped" in lab("status")[1] and "spending cap reached" in lab("status")[1]


def test_commands_of_parts_that_are_not_installed_say_so(lab, monkeypatch):
    lab(*RUN)
    monkeypatch.setattr(seams, "module", lambda name: None)
    monkeypatch.setattr(seams, "settings_hash", lambda m: "x")
    for command, part in (
        ("check", "checks"),
        ("score", "scoring"),
        ("results", "results"),
        ("export", "bundle"),
    ):
        code, out = lab(command, scripted_pack.STUDY)
        assert code == 1 and f"argus.research.{part} is not there" in out
    assert "Traceback" not in out


def test_commands_call_the_parts_that_are_installed(lab, monkeypatch, tmp_path):
    lab(*RUN)
    called = {}

    async def compute(db, study, stage, repeat=0):
        called["results"] = (study.key, stage, repeat)
        row = {"contrast": "H1", "model_key": "scripted/team", "estimate": None, "ci_low": None}
        row |= {"ci_high": None, "p_value": None, "p_adjusted": None, "n": 3, "data_class": "scripted"}
        return [SimpleNamespace(**row)]

    def run_checks(ids, study, **where):
        called["checks"] = (ids, study.key)
        return [SimpleNamespace(id="C12", status="fail", summary="scripted")]

    async def build(db, study, stage, out, repeat=0, **kw):
        called["bundle"] = (study.key, stage, repeat)
        out.write_bytes(b"zip")
        return out

    parts = {
        "results": SimpleNamespace(compute=compute),
        "checks": SimpleNamespace(run_checks=run_checks),
        "scoring": SimpleNamespace(
            rescore=lambda db, study, stage, repeat: SimpleNamespace(checked=18, changed=[], unreadable=[])
        ),
        "bundle": SimpleNamespace(build=build),
    }
    monkeypatch.setattr(seams, "module", parts.get)
    code, out = lab("results", scripted_pack.STUDY, "--stage", "scripted")
    assert (code, called["results"]) == (0, (scripted_pack.STUDY, "scripted", 0))
    assert "H1  scripted/team  - [-, -]  p -  n 3  scripted" in out
    code, out = lab("check", scripted_pack.STUDY, "--ids", "C12")
    assert (code, called["checks"]) == (1, (["C12"], scripted_pack.STUDY)) and re.search(
        r"C12 +fail +scripted", out
    )
    code, out = lab("score", scripted_pack.STUDY)
    assert code == 0 and "18 scores worked out again from the stored outputs, 0 differ" in out
    code, out = lab("export", scripted_pack.STUDY, "--out", str(tmp_path / "x.zip"))
    assert code == 0 and (tmp_path / "x.zip").read_bytes() == b"zip"
    assert called["bundle"] == (scripted_pack.STUDY, "confirm", 0)


async def test_the_owner_is_the_one_named_or_the_only_admin_or_a_local_account(lab):
    async with lab_runtime(lab.settings) as rt:

        async def add(email, role="admin"):
            async with rt.sessionmaker() as s:
                user = User(email=email, password_hash="!", role=role)
                s.add(user)
                await s.commit()
                return user.id

        local = await pick_owner(rt.sessionmaker)
        assert await pick_owner(rt.sessionmaker) == local
        admin = await add("a@example.com")
        assert await pick_owner(rt.sessionmaker) == admin
        member = await add("m@example.com", "member")
        assert await pick_owner(rt.sessionmaker, "M@example.com") == member
        await add("b@example.com")
        with pytest.raises(ArgusError, match="--owner"):
            await pick_owner(rt.sessionmaker)
        with pytest.raises(ArgusError, match="No account"):
            await pick_owner(rt.sessionmaker, "nobody@example.com")


async def test_the_lab_never_answers_from_the_response_cache(lab):
    async with lab_runtime(lab.settings) as rt:
        assert isinstance(rt.llm, MeteredRouter)
        request = CompletionRequest(model="m", messages=[Message.user("x")], temperature=0)
        assert not rt.llm._cacheable(request)
        assert not rt.llm._cacheable(request.model_copy(update={"metadata": {"cache": True}}))


def test_help_is_there_for_every_command(capsys):
    script = tomllib.loads((BACKEND / "pyproject.toml").read_text())["project"]["scripts"]
    assert script == {"argus-lab": "argus.research.cli:main"}
    for args in ([], *[[c] for c in "run status freeze check score results export worker".split()]):
        with pytest.raises(SystemExit) as done:
            cli.main([*args, "--help"])
        assert done.value.code == 0
        out = capsys.readouterr().out
        assert "usage: argus-lab" in out and len(out.splitlines()) > 4


def test_running_trials_needs_no_numpy():
    code = (
        "import sys; import argus.research.cli, argus.research.worker; "
        "print([m for m in ('numpy', 'scipy', 'pyarrow') if m in sys.modules])"
    )
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "[]"


def test_a_fresh_study_gets_the_pack_protocol(lab):
    lab(*RUN)
    [(version, sha, text)] = query(lab, "select version, sha256, canonical from lab_protocols")
    m = scripted_pack.manifest()
    assert (version, sha, text) == (1, stages.digest(m), stages.canonical(m).decode())


def test_a_dataset_is_pinned_and_found_by_the_studies(lab, tmp_path, monkeypatch):
    lab.settings.data_dir = str(tmp_path / "data")
    code, out = lab("datasets", "list")
    assert code == 0 and re.search(r"musique_ans +v1.0 .* not on this machine", out)
    assert re.search(r"team_fdr_worlds .* made for every trial", out)
    given = tmp_path / "scripted.zip"
    given.write_bytes(scripted_datasets.musique_file())
    code, out = lab("datasets", "pin", "musique_ans", "--file", str(given))
    assert code == 0 and scripted_datasets.sha(given.read_bytes()) in out
    kept = registry.cached_path("musique_ans", "v1.0", lab.settings.data_dir)
    assert kept.read_bytes() == given.read_bytes() and str(kept) in out
    assert re.search(r"musique_ans .* on this machine", lab("datasets", "list")[1])
    assert lab("datasets", "pin", "musique_ans", "--file", str(given))[0] == 0  # the same file again
    given.write_bytes(b"scripted: something else")
    code, out = lab("datasets", "pin", "musique_ans", "--file", str(given))
    assert code == 1 and "another file is already" in out


def test_a_wrong_or_unnamed_dataset_is_refused_in_words(lab, tmp_path):
    lab.settings.data_dir = str(tmp_path / "data")
    given = tmp_path / "scripted.gz"
    given.write_bytes(b"scripted")
    code, out = lab("datasets", "pin", "humaneval_plus", "--file", str(given))
    assert code == 1 and "DOES NOT match" in out and not (tmp_path / "data").exists()
    assert lab("datasets", "pin")[0] == 1
    code, out = lab("datasets", "pin", "scripted_unknown")
    assert code == 1 and "No dataset named" in out
