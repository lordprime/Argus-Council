"""Task 17: the evidence bundle. Every trial here is scripted by the test; none of the numbers is a
finding."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pyarrow.parquet as pq
import pytest
from sqlalchemy import func, select, update

from argus.providers.base import ProviderError
from argus.research import bundle, bundle_text, bundle_verify, cli, record, results
from argus.research.blobs import put_blob
from argus.research.bundle_clean import Cleaner, GatedText
from argus.research.datasets import registry, store_dataset
from argus.research.packs.base import Raw, Score, Unit
from argus.research.record import head_hash
from argus.research.tables import (
    LabAnchor,
    LabAttempt,
    LabBlob,
    LabCheck,
    LabProtocol,
    LabResult,
    LabScore,
    LabStage,
    LabStudy,
    LabTrial,
)
from tests.research import scripted_datasets, scripted_pack
from tests.research.lab_env import open_lab, sqlite_url

BACKEND = Path(__file__).parents[2]
URL = os.environ.get("ARGUS_TEST_DATABASE_URL", "")
postgres = pytest.param(
    "postgres",
    marks=pytest.mark.skipif(not URL.startswith("postgresql"), reason="ARGUS_TEST_DATABASE_URL is not set"),
)
CAPTIONED = re.compile(r"Data class: \w+.*Void trials: \d+ of \d+", re.S)


def contrast(id, test, greater="B", than="A", outcome="right", **more):
    return {"id": id, "outcome": outcome, "greater": greater, "than": than, "test": test, **more}


# Every kind of analysis the Lab has, on arms whose names a spreadsheet would run.
RICH = {
    "stages": {"scripted": 40, "smoke": 2, "pilot": 6, "replicate": 2},
    "units": {"per_world": 3},
    "conditions": {"A": {}, "B": {}, "=C": {}, "-D": {}},
    "outcomes": {
        "right": {"oracle": "scripted_oracle", "type": "binary"},
        "part": {"oracle": "scripted_oracle", "type": "share"},
        "noise_only": {"oracle": "scripted_oracle", "type": "binary", "world": "noise"},
    },
    "primary": {
        "alpha": 0.05,
        "contrasts": [
            contrast("H1", "mcnemar_exact"),
            contrast("H2", "mcnemar_exact", "=C", "A", sided="two"),
            contrast("H3", "paired_permutation", "B", "-D", "part"),
        ],
    },
    "secondary": [
        contrast("S1", "tost", "=C", "-D", "part", margin=0.2, sided="two"),
        contrast("S2", "paired_permutation", "=C", "A", "part", sided="two"),
        contrast("S3", "mcnemar_exact", "-D", "A", "noise_only"),
    ],
    "params": {"failure_scores": {"right": 0.0, "part": 0.0, "noise_only": 1.0}},
}
ERROR = "=1+1 scripted fault"


def act(self, spec, m, cost):
    """Right more often in B, a share that differs per trial, some failures and some void trials."""
    if spec.arm == "-D" and spec.data_seed % 11 == 0:
        raise ProviderError(ERROR, provider="scripted", status=503, retryable=True)
    if spec.arm == "B" and spec.data_seed % 7 == 0:
        return Raw(output="", failure="refusal")
    right = spec.seed % 10 < {"A": 4, "B": 8, "=C": 5, "-D": 5}[spec.arm]
    output = {"right": right, "part": (spec.seed % 9973) / 9973}
    detail = {"tiny": 1e-07, "whole": 1000.0, "text": '\'quoted, "twice"\r\nand é 漢'}
    return Raw(output=json.dumps(output), served_models=["=served"], detail=detail)


def score(self, raw, truth):
    out = json.loads(raw.output) if raw.output else {"right": 0, "part": 0}
    values = {"right": float(out["right"]), "part": float(out["part"]), "noise_only": float(out["right"])}
    detail = {"why": "@scripted", "half": 0.5, "one": 1.0}
    return [Score(k, v, "scripted_oracle", "1", detail) for k, v in values.items()]


@pytest.fixture(params=["sqlite"])
async def lab(request, tmp_path, monkeypatch):
    async with open_lab(sqlite_url(tmp_path) if request.param == "sqlite" else URL, monkeypatch) as lab:
        yield lab


def rich(monkeypatch, act=act, score=score):
    monkeypatch.setattr(scripted_pack.ScriptedPack, "_act", act)
    monkeypatch.setattr(scripted_pack.ScriptedPack, "score", score)


async def finish(lab, study, stage, **kw):
    """Run a stage to its end. Three void trials in a row stop it, and a person starts it again."""
    row = await lab.start(study, stage, **kw)
    for _ in range(5):
        row = await lab.worker().run_stage(row.id)
        if row.state == "complete":
            return row
        row = await lab.start(study, stage, **kw)
    raise AssertionError("the stage does not end")


async def compute(lab, study, stage="scripted"):
    async with lab.sessionmaker() as s:
        found = await results.compute(s, await s.get_one(LabStudy, study.id), stage)
        await s.commit()
        return found


async def export(lab, study, folder, stage="scripted", **kw):
    """Build, unzip, and copy the folder to another place, as someone who was sent it would."""
    folder.mkdir()
    async with lab.sessionmaker() as s:
        path = await bundle.build(s, study, stage, folder, settings=lab.settings, **kw)
    return path, unzipped(path, folder)


def unzipped(path, folder):
    with zipfile.ZipFile(path) as z:
        z.extractall(folder / "unzipped")
        (top,) = {name.split("/")[0] for name in z.namelist()}
    return Path(shutil.copytree(folder / "unzipped" / top, folder / "elsewhere" / "copy"))


def run(folder, script="verify.py", *flags):
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-I", *flags, str(folder / script)],
        capture_output=True,
        text=True,
        cwd="/",
        env={"PATH": "/nowhere", "PYTHONIOENCODING": "utf-8"},
    )
    return done.returncode, done.stdout + done.stderr


def verify(folder):
    return run(folder, "verify.py", "-S")  # no site packages: a machine with Python alone


def reseal(folder):
    """What a forger does: write the sums again after changing a file."""
    names = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    names.remove("SHA256SUMS")
    sums = [f"{hashlib.sha256((folder / n).read_bytes()).hexdigest()}  {n}\n" for n in names]
    (folder / "SHA256SUMS").write_text("".join(sums))


def edit_csv(folder, name, change):
    path = folder / "data" / f"{name}.csv"
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    change(rows)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    reseal(folder)


def everything(folder):
    """All text of a bundle, that inside the Parquet files included."""
    out = []
    for p in sorted(folder.rglob("*")):
        if p.suffix == ".parquet":
            table = pq.read_table(p)
            out.append(f"{pq.read_metadata(p).metadata} {table.to_pylist()}")
        elif p.is_file():
            out.append(p.read_text(encoding="utf-8"))
    return "\n".join(out)


def read(folder, name):
    return json.loads((folder / name).read_text(encoding="utf-8"))


def lines(folder, name):
    return [json.loads(x) for x in (folder / name).read_text(encoding="utf-8").splitlines()]


# ---------------------------------------------------------------- one rich bundle, used by many tests
@pytest.fixture(scope="module")
def made(tmp_path_factory):
    root = tmp_path_factory.mktemp("bundle")

    async def go(monkeypatch):
        async with open_lab(sqlite_url(root), monkeypatch) as lab:
            rich(monkeypatch)
            study = await lab.study(**RICH)
            stage = await finish(lab, study, "scripted")
            async with lab.sessionmaker() as s:
                for status in ("fail", "pass"):
                    s.add(
                        LabCheck(
                            study_id=study.id,
                            check_id="C12",
                            commit=stage.commit,
                            settings_hash=stage.settings_hash,
                            status=status,
                            summary=f"scripted {status}",
                        )
                    )
                await s.commit()
            stored = await compute(lab, study)
            path, folder = await export(lab, study, root / "out")
            again, _ = await export(lab, study, root / "again")
            async with lab.sessionmaker() as s:
                head = await head_hash(s, stage.id)
            return SimpleNamespace(path=path, again=again, folder=folder, stored=stored, head=head)

    with pytest.MonkeyPatch.context() as monkeypatch:
        yield asyncio.run(go(monkeypatch))


@pytest.fixture
def folder(made, tmp_path):
    return Path(shutil.copytree(made.folder, tmp_path / "bundle"))


# ---------------------------------------------------------------- verify.py passes on a fresh machine ...
def test_verify_passes_with_python_alone(made):
    code, out = verify(made.folder)
    assert code == 0, out
    assert "The bundle holds." in out and "FAIL" not in out
    assert "Trials: 320 of 320 row hashes recomputed" in out and made.head in out
    assert re.search(r"Void trials: [1-9]\d* of 320", out)
    assert "exact p values recomputed from the scores, all equal" in out
    source = (made.folder / "verify.py").read_text()
    assert source == (BACKEND / "argus/research/bundle_verify.py").read_text()
    imported = re.findall(r"^(?:import|from) (\w+)", source, re.M)
    assert set(imported) <= sys.stdlib_module_names


def test_the_bundle_holds_what_the_plan_lists(made):
    names = {p.relative_to(made.folder).as_posix() for p in made.folder.rglob("*") if p.is_file()}
    tables = {
        f"data/{t}{x}" for t in ("trials", "attempts", "scores", "outcomes") for x in (".csv", ".parquet")
    }
    assert names >= tables | {
        "README.md",
        "SHA256SUMS",
        "analysis/mixed_model.R",
        "checks.json",
        "data/outputs.jsonl",
        "data/prompts.jsonl",
        "protocol/anchors.json",
        "protocol/deviations.json",
        "protocol/manifest.canonical.json",
        "protocol/manifest.json",
        "results.json",
        "tables/primary-1-scripted-team.tex",
        "verify.py",
    }
    assert [c["status"] for c in read(made.folder, "checks.json")] == ["fail", "pass"]
    assert "Instrument checks failed at least once: C12" in (made.folder / "README.md").read_text()


# ---------------------------------------------------------------- ... and fails after one byte changes
KINDS = (
    "README.md SHA256SUMS stage.json checks.json results.json verify.py recompute.py "
    "protocol/manifest.canonical.json protocol/manifest.json protocol/protocol.json protocol/deviations.json "
    "protocol/anchors.json data/trials.csv data/trials.parquet data/trials.caption.txt data/attempts.csv "
    "data/scores.csv data/scores.parquet data/outcomes.csv data/measures.csv data/outputs.jsonl data/datasets.json "
    "tables/results.csv tables/primary-1-scripted-team.tex analysis/mixed_model.R"
).split()


@pytest.mark.parametrize("name", KINDS)
def test_one_changed_byte_fails(folder, name):
    path = folder / name
    data = bytearray(path.read_bytes())
    # In the sums a space between hash and name: a byte of either says "changed" or "missing" instead.
    known = {"verify.py": b"Check an evidence", "SHA256SUMS": b"  "}
    at = data.index(known[name]) if name in known else len(data) // 2
    data[at] ^= 1
    path.write_bytes(bytes(data))
    code, out = verify(folder)
    assert code == 1
    assert "The bundle does NOT hold." in out
    assert "SHA256SUMS" in out if name == "SHA256SUMS" else f"{name}: changed" in out


def test_every_single_file_is_covered_by_the_sums(folder):
    names = [p for p in folder.rglob("*") if p.is_file() and p.name != "SHA256SUMS"]
    for path in names:
        report = bundle_verify.Report()
        before = path.read_bytes()
        path.write_bytes(before + b" ")
        bundle_verify.check_files(str(folder), report)
        path.write_bytes(before)
        assert report.bad == [
            f"{path.relative_to(folder).as_posix()}: changed, its SHA-256 is not the listed one"
        ]


def test_an_added_or_removed_file_fails(folder):
    (folder / "data" / "extra.csv").write_text("x")
    code, out = verify(folder)
    assert code == 1 and "data/extra.csv: not part of the bundle (added)" in out
    (folder / "data" / "extra.csv").unlink()
    (folder / "analysis" / "mixed_model.R").unlink()
    code, out = verify(folder)
    assert code == 1 and "analysis/mixed_model.R: missing" in out
    (folder / "analysis" / "mixed_model.R").symlink_to("/etc/hostname")
    code, out = verify(folder)
    assert code == 1 and "not a regular file" in out
    (folder / "analysis" / "mixed_model.R").unlink()
    (folder / "data" / "trials.csv").unlink()
    code, out = verify(folder)
    assert code == 1 and "data/trials.csv: missing" in out and "Traceback" not in out


# ---------------------------------------------------------------- hashes, not only file sums
def set_in(rows, column, value, where=lambda r: True):
    next(r for r in rows if where(r))[column] = value


def test_changes_with_new_sums_are_found_by_the_row_and_head_hashes(made, tmp_path):
    """The forger writes SHA256SUMS again, so only the content can tell."""

    def attempt(name, change, table):
        folder = Path(shutil.copytree(made.folder, tmp_path / name))
        edit_csv(folder, table, change)
        code, out = verify(folder)
        assert code == 1 and "all with the listed SHA-256" in out, out
        return out

    out = attempt(
        "score", lambda rows: set_in(rows, "value", "0.25", lambda r: r["metric"] == "part"), "scores"
    )
    assert "its content does not have its row hash" in out and "rests on other trials" in out
    out = attempt("cost", lambda rows: set_in(rows, "cost_usd", "9.0"), "attempts")
    assert "trial 0: its content does not have its row hash" in out
    out = attempt("hash", lambda rows: set_in(rows, "row_hash", "0" * 64), "trials")
    assert "the chain over the row hashes does not end in the stage's head hash" in out
    out = attempt("drop", lambda rows: rows.pop(), "trials")
    assert "the stage planned 320 trials, here are 319" in out or "a trial that is not in trials.csv" in out
    out = attempt("mark", lambda rows: set_in(rows, "redacted", "detail"), "scores")
    assert "said to be redacted, but nothing in it is" in out
    out = attempt(
        "value", lambda rows: set_in(rows, "value", "0.0", lambda r: r["value"] == "1.0"), "outcomes"
    )
    assert "is not what the scores give" in out


@pytest.mark.parametrize(
    ("field", "value", "said"),
    [
        ("p_value", 0.01, "p_value is 0.01, recomputed"),
        ("estimate", 0.9, "estimate is 0.9, recomputed"),
        ("p_adjusted", 0.01, "p_adjusted recomputes to"),
        ("data_class", "confirmatory", "data class confirmatory"),
        ("trial_set_hash", "0" * 64, "rests on other trials"),
    ],
)
def test_a_changed_result_with_new_sums_is_found(folder, field, value, said):
    data = read(folder, "results.json")
    assert data["results"][0]["contrast"] == "H1"
    data["results"][0][field] = value
    (folder / "results.json").write_text(json.dumps(data))
    reseal(folder)
    code, out = verify(folder)
    assert code == 1 and said in out, out


def test_a_changed_text_or_protocol_with_new_sums_is_found(folder):
    texts = lines(folder, "data/outputs.jsonl")
    texts[-1]["text"] += " "
    (folder / "data/outputs.jsonl").write_text("".join(json.dumps(t) + "\n" for t in texts[1:]))
    manifest = (folder / "protocol/manifest.canonical.json").read_text()
    (folder / "protocol/manifest.canonical.json").write_text(manifest.replace('"alpha":0.05', '"alpha":0.5'))
    reseal(folder)
    code, out = verify(folder)
    assert code == 1
    assert "its text does not have its hash" in out and f"output {texts[0]['sha256'][:12]}: missing" in out
    assert "the manifest does not have the protocol's hash" in out


def test_verify_computes_the_same_row_hash_as_the_record():
    trial = dict.fromkeys(record._TRIAL) | {
        "cost_usd": 3.0,
        "usage": {"é": 1e3, "b": [1.5, 2.0]},
        "unit": "u",
    }
    trial["finished_at"] = None
    attempts = [dict.fromkeys(record._ATTEMPT) | {"number": n, "cost_usd": n / 3} for n in (2, 1)]
    scores = [
        dict.fromkeys(record._SCORE) | {"metric": m, "oracle": "o", "oracle_version": "1", "value": 1e-9}
        for m in "ba"
    ]
    assert bundle_verify.row_hash(trial, attempts, scores) == record.row_hash(trial, attempts, scores)
    assert (bundle_verify.TRIAL, bundle_verify.ATTEMPT, bundle_verify.SCORE) == (
        record._TRIAL,
        record._ATTEMPT,
        record._SCORE,
    )


# ---------------------------------------------------------------- the same numbers from the bundle alone
def test_recomputing_from_the_bundle_alone_gives_the_same_numbers(made, folder):
    """recompute.py takes numpy and scipy and nothing of the Lab; verify.py does what the standard
    library can."""
    given = read(folder, "results.json")["results"]
    assert len(given) == len(made.stored) == 6 + 3 * 4
    stored = {r.contrast: r for r in made.stored}
    for r in given:
        for name in ("estimate", "ci_low", "ci_high", "p_value", "p_adjusted", "n"):
            assert r[name] == getattr(stored[r["contrast"]], name)
    assert "import argus" not in (folder / "recompute.py").read_text()
    code, out = run(folder, "recompute.py")
    assert code == 0 and "18 results recomputed from the CSV files, 0 differ" in out, out
    assert verify(folder)[0] == 0  # and it left nothing behind

    methods = " ".join(r["detail"]["method"] for r in given)
    for what in ("McNemar", "10,000 permutations", "one-sided paired t", "Wilson", "percentile bootstrap"):
        assert what in methods  # each kind of number was in the test

    all_trials = [bundle_verify.light(t) for t in bundle_verify.trials(str(folder))]
    failure_scores = RICH["params"]["failure_scores"]
    again = {r["contrast"]: bundle_verify.recompute(all_trials, r, failure_scores) for r in given}
    assert again["H1"]["p_value"] == pytest.approx(stored["H1"].p_value, rel=1e-12)
    assert again["H2"]["p_value"] == pytest.approx(stored["H2"].p_value, rel=1e-12)
    assert "p_value" not in again["H3"]  # sampled: left to recompute.py, and verify.py says so
    assert "recompute.py works those out again" in verify(folder)[1]

    def change(rows):
        set_in(rows, "value", "0.5", lambda r: r["metric"] == "part" and r["arm"] == "A" and not r["failure"])

    edit_csv(folder, "scores", change)
    code, out = run(folder, "recompute.py")
    assert code == 1 and "S2" in out and "FAIL" in out


def test_the_exact_tests_of_the_standard_library_match_scipy():
    from argus.research import stats

    for sided in ("one", "two"):
        for b, c in ((0, 0), (3, 0), (0, 3), (5, 5), (9, 2), (2, 9), (400, 350)):
            assert bundle_verify.mcnemar_exact(b, c, sided) == pytest.approx(
                stats.mcnemar_exact(b, c, sided), rel=1e-10
            )
        for diffs in ([0.5, 0.25, -0.125, 0.0, 1.0], [0.0, 0.0], [1, 1, -1, 1]):
            expected = stats.paired_permutation(diffs, sided=sided)
            assert expected.exact
            assert bundle_verify.sign_flip_exact(diffs, sided) == pytest.approx(expected.p)
    ps = [0.04, 0.01, 0.03, 0.01]
    assert bundle_verify.adjusted(ps, "Holm") == stats.holm(ps)
    assert bundle_verify.adjusted(ps, "Benjamini-Hochberg") == stats.benjamini_hochberg(ps)
    assert bundle_verify.wilson(3, 17) == stats.wilson_interval(3, 17)


async def test_two_models_repeats_and_all_models_together_recompute(lab, tmp_path, monkeypatch):
    rich(monkeypatch)
    together = RICH["primary"] | {"per_model": False}
    changes = {"replicates": {"default": 2}, "primary": together}
    study = await lab.study(**RICH | changes)
    await finish(lab, study, "pilot", units=3, max_usd=1000)
    await compute(lab, study, "pilot")
    _, folder = await export(lab, study, tmp_path / "out", "pilot")
    code, out = verify(folder)
    assert code == 0, out
    assert "Data class: pilot" in out
    # One model by itself and both together, each with units run twice.
    assert {r["model_key"] for r in read(folder, "results.json")["results"]} >= {"all", "one/scripted-m1"}
    code, out = run(folder, "recompute.py")
    assert code == 0 and " 0 differ" in out, out
    assert (folder / "tables/descriptive-2-one-scripted-m1.tex").exists()


# ---------------------------------------------------------------- nothing secret leaves
KEY = "sk-ant-" + "Planted0Key" * 3
SECRETS = {
    "prompt": "ghp_" + "a1B2" * 9,
    "output": KEY,
    "error": "AKIA" + "SCRIPTED12345678",
    "param": "hf_" + "Scripted0Token" * 2,
    "own": "test-secret-key-long-enough-1234567890",
}
MACHINE = "scripted-host-7"


async def test_no_secret_token_or_host_name_is_present(lab, tmp_path, monkeypatch):
    prompt = json.dumps({"messages": [{"role": "user", "content": f"First line\n{SECRETS['prompt']} end"}]})
    plain = json.dumps({"messages": [{"role": "user", "content": "A task-oriented scripted prompt"}]})
    digests = [hashlib.sha256(p.encode()).hexdigest() for p in (prompt, plain)]

    def leaky(self, spec, m, cost):
        if spec.arm == "A" and spec.unit.endswith("noise/0000"):
            text = f"key {SECRETS['error']} at http://gpu-box:8000/v1 on {MACHINE}, see /home/scripteduser/x"
            raise ProviderError(text, provider="one", status=503, retryable=True)
        detail = {"prompts": digests}
        if spec.arm == "B" and spec.unit.endswith("noise/0000"):
            detail["note"] = f"own key {SECRETS['own']} on {MACHINE}"
        return Raw(output=json.dumps({"right": 1, "part": 0.5, "said": SECRETS["output"]}), detail=detail)

    rich(monkeypatch, leaky)
    models = [
        {
            "provider": "one",
            "model": "scripted-m1",
            "provider_params": {
                "base_url": "https://lab-gpu.example.com/v1",
                "extra": {"note": SECRETS["param"], "api_key": "plainword"},
            },
        }
    ]
    study = await lab.study(**RICH | {"models": models})
    async with lab.sessionmaker() as s:
        assert [await put_blob(s, p, "prompt") for p in (prompt, plain)] == digests
        s.add(
            LabAnchor(study_id=study.id, stage="freeze", head_hash="0" * 64, location="https://osf.io/abcde")
        )
        await s.commit()
    stage = await lab.start(study, "smoke", max_usd=1000)
    await lab.worker(worker_id=f"{MACHINE}-4242-abcdef").run_stage(stage.id)
    await compute(lab, study, "smoke")
    path, folder = await export(lab, study, tmp_path / "out", "smoke")

    text = everything(folder)
    gone = [
        *SECRETS.values(),
        MACHINE,
        "gpu-box",
        "lab-gpu",
        "plainword",
        "scripteduser",
        "lab-test@example.com",
    ]
    for word in gone:
        assert word not in text, word
        assert word.encode() not in path.read_bytes()
    assert "https://osf.io/abcde" in text  # where the hash is posted has to stay

    # Changed texts keep the hash of the original and say that they are changed.
    prompts = {r["sha256"]: r for r in lines(folder, "data/prompts.jsonl")}
    assert (
        prompts[digests[0]]["redacted"] is True
        and "First line\\n[REDACTED] end" in prompts[digests[0]]["text"]
    )
    assert prompts[digests[1]] == {"sha256": digests[1], "size": len(plain), "text": plain}
    protocol = read(folder, "protocol/protocol.json")
    async with lab.sessionmaker() as s:
        original = (await s.execute(select(LabProtocol))).scalars().one()
        assert protocol["sha256"] == original.sha256
    where = "models[0].provider_params"
    assert protocol["redacted"] == [f"{where}.base_url", f"{where}.extra.api_key", f"{where}.extra.note"]

    code, out = verify(folder)
    assert code == 0, out  # an honest gap is no damage
    assert "NOT recomputed (redacted)" in out and "models[0].provider_params.base_url" in out
    assert "1 prompts were redacted: the hash given is of the original and is NOT checked" in out
    assert "1 outputs were redacted" in out
    assert "Trials: 15 of 16 row hashes recomputed" in out  # the one whose detail held a key
    assert "1 row hashes cannot be recomputed" in out and "still pinned by the head hash" in out
    assert "detail (1 rows), error (4 rows)" in out
    readme = (folder / "README.md").read_text()
    assert "1 of 2 prompts is redacted." in readme and "Values of the protocol were taken out" in readme


def test_the_cleaner_takes_keys_and_leaves_words(lab_settings):
    clean = Cleaner(lab_settings, ["scripted-host-7", "report"]).text
    for text in (
        "a task-oriented, risk-adjusted disk-based report",
        "token classification and secret information",
        "see https://example.com/page and 192.168.0.1 for 3:45",
        "the bearer continues",
        "http://localhost:8000/v1",
    ):
        assert clean(text) == text
    assert clean("Authorization: Bearer abc123def456ghi") == "Authorization: [REDACTED]"
    assert clean('{"a":"{\\"api_key\\": \\"abcdefghijkl\\"}"}') == '{"a":"{\\"api_key\\": \\"[REDACTED]\\"}"}'
    assert clean("x\\nsk-abcdefgh1") == "x\\n[REDACTED]"
    assert clean("postgres://me:hunter2@db.corp/x") == "postgres://[REDACTED]@[HOST]/x"
    assert clean("on SCRIPTED-HOST-7.") == "on [HOST]."
    error = (
        "Cannot connect to host box.example.com:443, host=inner '10.0.0.5' on report; main.py:12 status:500"
    )
    assert Cleaner(lab_settings, ["report"]).text(error, error=True) == (
        "Cannot connect to host [HOST], host=[HOST] '[HOST]' on [HOST]; main.py:12 status:500"
    )


@pytest.fixture
def lab_settings():
    from argus.core.config import Settings

    return Settings(env="test", secret_key=SECRETS["own"])


# ---------------------------------------------------------------- gated datasets: ID and hash only
async def test_gated_items_appear_as_id_and_hash_only(lab, tmp_path, monkeypatch):
    rows = [
        r
        | {
            "input": f"scripted gated question number {i} about seven red boats",
            "llm_response": f"{'w' * 9} {i}",
        }
        for i, r in enumerate(scripted_datasets.SCRIPTED_MISTAKES)
    ]
    monkeypatch.setattr(scripted_datasets, "SCRIPTED_MISTAKES", rows)
    root = scripted_datasets.mistakes_dir(tmp_path)
    pin = registry.pin("realmistake", path=root, revision="scripted-1")
    dataset = registry.load("realmistake", "scripted-1", path=root, sha256=pin.sha256)
    open_one = scripted_datasets.scripted(tmp_path, "mmlu_pro")
    gated, free = dataset.items[0], open_one.items[0]

    def units(self, stage, m):
        return [Unit(gated.key, "noise"), Unit(free.key, "planted")]

    question = gated.input["input"]
    prompt = json.dumps({"messages": [{"content": f"Judge:\n{question}"}]})
    other = json.dumps({"messages": [{"content": "A scripted question anyone may read"}]})
    digests = {p: hashlib.sha256(p.encode()).hexdigest() for p in (prompt, other)}

    def answer(self, spec, m, cost):
        mine = gated.key in spec.unit
        said = "a paraphrase of the boats" if mine else f"it quotes {question}, somehow"
        # Even the detail of an open trial may quote a gated item.
        detail = {"prompts": [digests[prompt if mine else other]], "note": f"noted: {question}"}
        output = {"right": 1, "part": 0.5, "said": said if spec.arm != "A" or mine else "nothing of the kind"}
        return Raw(output=json.dumps(output), detail=detail)

    def score_with_truth(self, raw, truth):
        return [
            Score(m, 1.0, "scripted_oracle", "1", {"wanted": gated.truth["answer"]}) for m in RICH["outcomes"]
        ]

    rich(monkeypatch, answer, score_with_truth)
    monkeypatch.setattr(scripted_pack.ScriptedPack, "units", units)
    params = RICH["params"] | {"datasets": {"realmistake": {}, "mmlu_pro": {}}}
    study = await lab.study(**RICH | {"params": params})
    async with lab.sessionmaker() as s:
        await store_dataset(s, dataset)
        await store_dataset(s, open_one)
        for p in digests:
            await put_blob(s, p, "prompt")
        await s.commit()
    await finish(lab, study, "scripted")
    await compute(lab, study)
    _, folder = await export(lab, study, tmp_path / "out")

    text = everything(folder)
    for item in dataset.items:
        for value in (item.input["input"], item.input["llm_response"]):
            assert value not in text
    assert "seven red boats" not in text and "paraphrase of the boats" not in text
    items = {r["item"]: r for r in lines(folder, "data/items.jsonl")}
    assert items[gated.key] == {"dataset": "realmistake", "item": gated.key, "sha256": gated.sha256}
    assert items[free.key]["input"] == free.input and set(items) == {gated.key, free.key}

    prompts = {r["sha256"]: r for r in lines(folder, "data/prompts.jsonl")}
    assert prompts[digests[prompt]] == {
        "sha256": digests[prompt],
        "size": len(prompt),
        "withheld": "gated dataset",
    }
    assert prompts[digests[other]]["text"] == other
    with (folder / "data/scores.csv").open(newline="") as f:
        for r in csv.DictReader(f):
            assert ("WITHHELD" in r["detail"]) == (gated.key in r["unit"]) == (r["redacted"] == "detail")
    code, out = verify(folder)
    assert code == 0, out
    assert "2 outputs were withheld" in out and "row hashes cannot be recomputed" in out
    assert "forbid posting its items" in (folder / "README.md").read_text()


def test_passages_of_gated_items_are_found_in_part_and_wrapped():
    gated = GatedText()
    gated.add({"input": "One two three four five six seven eight nine ten.", "label": "error", "n": 3})
    gated.add(["Only four words here, ok"])
    assert gated.quoted_in('{"x": "he said: two THREE\\n four five, six seven\\neight nine"}')
    assert gated.quoted_in("... only four words here ok")
    assert not gated.quoted_in("one two three four five six seven; an error")
    assert not GatedText().quoted_in("anything")


async def test_a_unit_that_names_no_open_item_counts_as_gated(lab):
    """A wrong no would publish an item, so what is not known counts as gated."""
    async with lab.sessionmaker() as s:
        found = await bundle._datasets(s, '{"params":{"datasets":{"realmistake":{}}}}')
        assert found.is_gated("pilot/r0/noise/0001")
        assert not (await bundle._datasets(s, '{"params":{}}')).is_gated("pilot/r0/noise/0001")
    found.open_items = {"law/9"}
    assert not found.is_gated("pilot/r0/law/9") and found.is_gated("pilot/r0/law/99")


# ---------------------------------------------------------------- captions
def test_void_counts_and_data_class_are_in_every_caption(made):
    void = re.search(r"Void trials: (\d+) of 320", (made.folder / "README.md").read_text()).group(1)
    assert int(void) > 0
    tex = [p for p in (made.folder / "tables").glob("*.tex") if p.name != "preview.tex"]
    assert len(tex) == 4  # trials, primary, secondary, outcomes by condition
    for p in tex:
        text = p.read_text()
        assert text.count(r"\begin{table}") == text.count(r"\caption{") == 1
        said = re.search(r"\\caption\{(.*)\}\n", text).group(1)
        assert CAPTIONED.search(said) and "Data class: scripted" in said
        assert f"Void trials: {void} of 320" in said and f"-D {void} of 80" in said
        assert r"More than 2\% are void in -D." in said
        assert "=C" in text and "[" in text
    tables = sorted(made.folder.rglob("*.csv"))
    assert len(tables) == 6
    for p in tables:
        assert CAPTIONED.search(p.with_name(f"{p.stem}.caption.txt").read_text())
    for p in (made.folder / "data").glob("*.parquet"):
        assert CAPTIONED.search(pq.read_metadata(p).metadata[b"caption"].decode())
    assert all("scripted" in r["data_class"] for r in read(made.folder, "results.json")["results"])


def test_latex_is_escaped_and_balanced(made, tmp_path):
    assert bundle_text.tex("50% of a_b & {c} ~ ^ \\ $ #") == (
        r"50\% of a\_b \& \{c\} \textasciitilde{} \textasciicircum{} \textbackslash{} \$ \#"
    )
    assert bundle_text.number(-0.25) == "$-$0.250" and bundle_text.number(-0.0001) == "0.000"
    assert bundle_text.number(None) == bundle_text.p_text(None) == "--"
    for p in (made.folder / "tables").glob("*.tex"):
        text = re.sub(r"\\[{}]", "", p.read_text())
        assert text.count("{") == text.count("}")
        assert re.findall(r"\\begin\{(\w+)\}", text) == re.findall(r"\\end\{(\w+)\}", text)[::-1]
        if columns := re.search(r"\\begin\{tabular\}\{(\w+)\}", text):
            body = text.split(r"\toprule")[1].split(r"\bottomrule")[0]
            rows = [r for r in body.splitlines() if r.endswith(r"\\")]
            assert {len(re.findall(r"(?<!\\)&", r)) + 1 for r in rows} == {len(columns.group(1))}


@pytest.mark.skipif(shutil.which("pdflatex") is None, reason="LaTeX is not installed")
def test_the_tables_compile(folder):
    done = subprocess.run(
        ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", "preview.tex"],  # noqa: S607
        cwd=folder / "tables",
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout[-2000:]


@pytest.mark.skipif(shutil.which("Rscript") is None, reason="R is not installed")
def test_the_r_script_parses(folder):
    done = subprocess.run(
        ["Rscript", "-e", "invisible(parse('analysis/mixed_model.R'))"],  # noqa: S607
        cwd=folder,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr


def test_the_r_script_reads_columns_that_exist(made):
    script = (made.folder / "analysis/mixed_model.R").read_text()
    with (made.folder / "data/outcomes.csv").open(newline="") as f:
        columns = next(csv.reader(f))
    assert set(re.findall(r"\bd\$(\w+)", script)) <= set(columns)
    assert 'conditions <- c("A", "B", "=C", "-D")' in script
    assert "glmer(" in script and "sensitivity check only" in script.lower()
    assert "Data class" in script and '"scripted (known behaviour' in script


# ---------------------------------------------------------------- a closed stage gives nothing away
async def confirmatory(lab, monkeypatch, *, trials):
    rich(monkeypatch)
    study = await lab.study(**RICH)
    await lab.freeze(study)
    stage = await lab.start(study, "confirm")
    worker = lab.worker()
    for _ in range(trials):
        assert await worker._step(stage.id)
    return study, stage, worker


async def test_a_blinded_confirmatory_stage_exports_no_scores_or_results(lab, tmp_path, monkeypatch):
    study, stage, worker = await confirmatory(lab, monkeypatch, trials=20)
    async with lab.sessionmaker() as s:
        s.add(
            LabCheck(
                study_id=study.id,
                check_id="C13",
                commit=stage.commit,
                settings_hash=stage.settings_hash,
                status="fail",
                evidence={"changed": [{"stored": 0.123456}]},
            )
        )
        await s.commit()
        texts = list((await s.execute(select(LabAttempt.output_sha256))).scalars())
        texts += (await s.execute(select(LabTrial.row_hash))).scalars()
    _, folder = await export(lab, study, tmp_path / "out", "confirm")
    names = {p.name for p in folder.rglob("*") if p.is_file()}
    assert not names & {"scores.csv", "scores.parquet", "outcomes.csv", "results.json", "results.csv"}
    assert not names & {"outputs.jsonl", "prompts.jsonl", "mixed_model.R", "primary-1-scripted-team.tex"}
    text = everything(folder)
    # Two equal outputs have one hash, so a hash tells as much as the output.
    assert not [h for h in texts if h and h in text]
    assert "0.123456" not in text and "tiny" not in text
    assert (await lab.get(LabStage, stage.id)).state == "running"
    code, out = verify(folder)
    assert code == 0 and "closed until every trial has ended" in out, out
    assert "The outcomes of this stage are closed" in (folder / "README.md").read_text()
    assert "Outcomes are closed" in (folder / "data/trials.caption.txt").read_text()
    (folder / "data/scores.csv").write_text("order_index\n")
    reseal(folder)
    assert verify(folder)[0] == 1

    # Opened early: the reason prints, and every caption says that the stage was not complete.
    async with lab.sessionmaker() as s:
        await results.unblind(s, await s.get_one(LabStudy, study.id), "confirm", "scripted reason to look")
        await s.commit()
    await compute(lab, study, "confirm")
    _, folder = await export(lab, study, tmp_path / "early", "confirm")
    assert verify(folder)[0] == 0
    assert "scripted reason to look" in (folder / "README.md").read_text()
    said = (folder / "tables/results.caption.txt").read_text()
    assert "Incomplete: " in said and "opened early" in said

    # Complete: the head hash is the one recorded when the stage closed.
    await worker.run_stage(stage.id)
    await compute(lab, study, "confirm")
    _, folder = await export(lab, study, tmp_path / "whole", "confirm")
    code, out = verify(folder)
    assert code == 0 and "Anchors: 1 recorded, none contradicts" in out, out
    anchors = read(folder, "protocol/anchors.json")
    anchors[0]["head_hash"] = "0" * 64
    (folder / "protocol/anchors.json").write_text(json.dumps(anchors))
    reseal(folder)
    code, out = verify(folder)
    assert code == 1 and "none recorded for this stage has its head hash" in out


async def test_results_that_rest_on_older_trials_are_left_out(lab, tmp_path, monkeypatch):
    rich(monkeypatch)
    study = await lab.study(**RICH)
    await finish(lab, study, "scripted", units=3)
    await compute(lab, study)
    async with lab.sessionmaker() as s:
        await s.execute(update(LabResult).where(LabResult.contrast == "H1").values(trial_set_hash="0" * 64))
        await s.commit()
    _, folder = await export(lab, study, tmp_path / "out")
    assert "H1" not in {r["contrast"] for r in read(folder, "results.json")["results"]}
    readme = (folder / "README.md").read_text()
    assert "1 stored result rested on trials that have changed since" in readme


async def test_a_record_changed_behind_its_back_shows(lab, tmp_path, monkeypatch):
    rich(monkeypatch)
    study = await lab.study(**RICH)
    await finish(lab, study, "scripted", units=3)
    async with lab.sessionmaker() as s:
        await s.execute(update(LabTrial).where(LabTrial.order_index == 2).values(failure="loop"))
        gone = (await s.execute(select(LabBlob).limit(1))).scalars().one()
        await s.delete(gone)
        await s.commit()
    _, folder = await export(lab, study, tmp_path / "out")
    code, out = verify(folder)
    assert code == 1
    assert "trial 2: its content does not have its row hash" in out
    assert f"output {gone.sha256[:12]}: named by a trial, but not in the record" in out


async def test_a_later_rescoring_is_marked_and_breaks_no_hash(lab, tmp_path, monkeypatch):
    rich(monkeypatch)
    study = await lab.study(**RICH)
    await finish(lab, study, "scripted", units=2)
    lab.clock.tick(60)
    async with lab.sessionmaker() as s:
        old = (await s.execute(select(LabScore).limit(1))).scalars().one()
        s.add(
            LabScore(
                trial_id=old.trial_id,
                attempt_id=old.attempt_id,
                metric=old.metric,
                value=0.5,
                oracle=old.oracle,
                oracle_version="2",
                created_at=lab.clock(),
            )
        )
        await s.commit()
    await compute(lab, study)
    _, folder = await export(lab, study, tmp_path / "out")
    code, out = verify(folder)
    assert code == 0, out
    with (folder / "data/scores.csv").open(newline="") as f:
        assert [r["oracle_version"] for r in csv.DictReader(f) if r["in_row_hash"] == "false"] == ["2"]


# ---------------------------------------------------------------- files
def test_the_same_data_gives_the_same_bytes(made):
    assert made.path.read_bytes() == made.again.read_bytes()
    with zipfile.ZipFile(made.path) as z:
        assert {i.date_time for i in z.infolist()} == {(1980, 1, 1, 0, 0, 0)}
        assert z.infolist()[-1].filename.endswith("/SHA256SUMS")


def test_cells_that_a_spreadsheet_would_run_are_neutralised(made):
    seen = set()
    for path in made.folder.rglob("*.csv"):
        with path.open(newline="", encoding="utf-8") as f:
            for row in csv.reader(f):
                for cell in row:
                    if cell[:1] in tuple("=+-@\t\r\n") and cell:
                        float(cell)  # a negative number is no formula
                    seen.add(cell)
    assert {"'=C", "'-D"} <= seen
    assert any(ERROR in cell and "'=" not in cell for cell in seen)  # it starts with the error's class
    # Parquet has the text as it is, and the two hold the same rows.
    for name in ("trials", "attempts", "scores", "outcomes"):
        table = pq.read_table(made.folder / "data" / f"{name}.parquet").to_pylist()
        given = list(bundle_verify.rows(str(made.folder), name))
        assert len(table) == len(given) > 0
        for a, b in zip(table, given, strict=True):
            for k, v in a.items():
                if k in bundle_verify.JSON:
                    v = json.loads(v)
                elif isinstance(v, bool):
                    v = "true" if v else "false"
                assert v == b[k], (name, k)
    assert "=C" in {r["arm"] for r in pq.read_table(made.folder / "data/trials.parquet").to_pylist()}


@pytest.mark.parametrize(
    "text", ["=1", "+1", "-x", "@a", "'", "''=1", "\t=1", "\r", "\n=1", "a,b", 'say "x"', "", "é\r\nx", "x'"]
)
def test_any_text_survives_its_csv_cell(text):
    (row,) = csv.reader([bundle.csv_cell(text) + ",end"], strict=True) if "\n" not in text else _parse(text)
    assert bundle_verify.cell("arm", row[0]) == text
    assert row[0][:1] not in tuple("=+-@\t\r\n") or not text


def _parse(text):
    import io

    return csv.reader(io.StringIO(bundle.csv_cell(text) + ",end\n", newline=""), strict=True)


async def test_a_bundle_over_the_limit_is_refused_and_leaves_nothing(lab, tmp_path, monkeypatch):
    rich(monkeypatch)
    study = await lab.study(**RICH)
    await finish(lab, study, "scripted", units=4)
    out = tmp_path / "out"
    out.mkdir()
    (out / "kept.zip").write_bytes(b"an older export")
    async with lab.sessionmaker() as s:
        for most in (1_000, 15_000):  # while the tables are written, and while the zip is
            with pytest.raises(bundle.BundleTooLarge, match="ARGUS_EXPORT_MAX_BYTES"):
                await bundle.build(
                    s, study, "scripted", out / "kept.zip", settings=lab.settings, max_bytes=most
                )
    assert [p.name for p in out.iterdir()] == ["kept.zip"]
    assert (out / "kept.zip").read_bytes() == b"an older export"


async def test_trials_are_read_in_pages(lab, tmp_path, monkeypatch):
    rich(monkeypatch)
    study = await lab.study(**RICH)
    await finish(lab, study, "scripted", units=6)
    whole, _ = await export(lab, study, tmp_path / "whole")
    monkeypatch.setattr(bundle, "PAGE", 7)
    monkeypatch.setattr(bundle, "BLOBS", 2)
    paged, folder = await export(lab, study, tmp_path / "paged")
    assert whole.read_bytes() == paged.read_bytes()
    async with lab.sessionmaker() as s:
        assert (await s.execute(select(func.count()).select_from(LabTrial))).scalar_one() == 48
    assert verify(folder)[0] == 0


@pytest.mark.parametrize("lab", ["sqlite", postgres], indirect=True)
async def test_both_databases_give_a_bundle_that_holds(lab, tmp_path, monkeypatch):
    rich(monkeypatch)
    study = await lab.study(**RICH)
    await finish(lab, study, "scripted", units=8)
    await compute(lab, study)
    one, folder = await export(lab, study, tmp_path / "one")
    two, _ = await export(lab, study, tmp_path / "two")
    code, out = verify(folder)
    assert code == 0, out
    assert run(folder, "recompute.py")[0] == 0
    assert one.read_bytes() == two.read_bytes()


def test_the_command_writes_a_bundle_of_study_one(tmp_path, monkeypatch, capsys):
    """The whole way of Study 1, on scripted teams: run, results, export, unzip, verify."""
    from argus.core.config import Settings

    settings = Settings(
        env="test", database_url=sqlite_url(tmp_path), secret_key=SECRETS["own"], model_price_feed_url=""
    )
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "configure_logging", lambda *a: None)
    where = ("team-fdr", "--stage", "scripted")
    assert cli.main(["run", *where, "--units", "3"]) == 0
    for command in ("results", "export"):
        assert cli.main([command, "team-fdr", "--stage", "pilot"]) == 1
        assert "stage 'pilot', repeat 0, has not been started" in capsys.readouterr().err
    assert cli.main(["export", *where, "--out", str(tmp_path / "no" / "x.zip")]) == 1
    assert "There is no folder" in capsys.readouterr().err
    assert cli.main(["results", *where]) == 0
    assert cli.main(["export", *where, "--out", str(tmp_path / "x.zip")]) == 0
    assert "python3 -I verify.py" in capsys.readouterr().out
    folder = unzipped(tmp_path / "x.zip", tmp_path)
    code, out = verify(folder)
    assert code == 0 and "Trials: 36 of 36 row hashes recomputed" in out, out
    protocol = read(folder, "protocol/protocol.json")
    assert {p["name"] for p in protocol["prompts"]} == {"statistician", "plain", "worker_task", "lead_task"}
    assert all((folder / p["file"]).read_text() for p in protocol["prompts"])


def test_the_bundle_of_study_two_recomputes_from_its_files_alone(tmp_path, monkeypatch, capsys):
    """Its gated condition has no trials of its own, and some estimates are made by the study: both
    come out of the files again, and a changed score shows in them."""
    from argus.core.config import Settings

    settings = Settings(
        env="test", database_url=sqlite_url(tmp_path), secret_key=SECRETS["own"], model_price_feed_url=""
    )
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "configure_logging", lambda *a: None)
    where = ("oversight-authority", "--stage", "scripted")
    assert cli.main(["run", *where, "--units", "30"]) == 0
    assert cli.main(["results", *where]) == 0
    assert cli.main(["export", *where, "--out", str(tmp_path / "x.zip")]) == 0
    folder = unzipped(tmp_path / "x.zip", tmp_path)
    found = {r["contrast"]: r for r in read(folder, "results.json")["results"]}
    ours = {"H2", "S2", "trigger_rate", "noise_floor", "destruction:hold", "repair:witness_gated"}
    assert ours | {"net:hold:flagged", "net:annotate:grounded"} <= set(found)
    code, out = verify(folder)
    assert code == 0 and f"{len(found)} estimates" in out, out
    code, out = run(folder, "recompute.py")
    assert code == 0 and f"{len(found)} results recomputed from the CSV files, 0 differ" in out, out

    def change(rows):  # the witness now confirms nothing, so the gated condition is another one
        for r in rows:
            if r["metric"] == "witness_confirms":
                r["value"] = "0.0"

    edit_csv(folder, "scores", change)
    code, out = run(folder, "recompute.py")
    assert code == 1 and "FAIL  H2" in out and "FAIL  net:witness_gated:flagged" in out
