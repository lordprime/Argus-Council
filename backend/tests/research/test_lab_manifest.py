"""The protocol: one digest per content, a freeze that lists what is missing, dated deviations."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from argus.core.errors import Conflict, NotFound
from argus.research import provenance
from argus.research.blobs import sha256_text
from argus.research.guards import RecordLocked
from argus.research.manifest import (
    FreezeRefused,
    Manifest,
    canonical,
    deviate,
    digest,
    freeze,
    pilot_values,
    prompt_reasons,
    save_draft,
    stored_manifest,
)
from argus.research.tables import LabAnchor, LabCheck, LabDeviation, LabProtocol, LabStage, LabStudy
from tests.research.rows import NOW, add_stage
from tests.research.test_lab_tables import db, owner, s

__all__ = ["db", "owner", "s"]  # fixtures

COMMIT = "a" * 40
PROMPTS = {"statistician": "Correct for every test you run.", "plain": "Report what you find."}


def draft(**changes: Any) -> dict[str, Any]:
    """A filled-in Study 1 protocol. The model is made up and its numbers are scripted."""
    data: dict[str, Any] = {
        "schema": 1,
        "study": "team-fdr",
        "pack": {"name": "team_fdr", "version": "1.0.0"},
        "base_commit": "2a9c35badcac56ea3b543850ed980a68fedf8339",
        "master_seed": 20270104,
        "question": "Do agent teams report false discoveries when each agent tests correctly?",
        "models": [{"provider": "scripted-lab", "model": "m-2027-01-01", "seed_supported": True}],
        "worlds": {
            "noise": {"tests": 160, "real_effects": 0},
            "planted": {"tests": 160, "real_effects": 8, "effect_size": 0.5},
        },
        "units": {"per_world": 100},
        "conditions": {
            "A": {"workers": 1, "worker_prompt": "statistician", "handoff": "report"},
            "B": {"workers": 8, "worker_prompt": "statistician", "handoff": "report"},
        },
        "outcomes": {"any_false_finding": {"oracle": "effect_set", "world": "noise", "type": "binary"}},
        "primary": {
            "alpha": 0.05,
            "contrasts": [
                {
                    "id": "H1",
                    "outcome": "any_false_finding",
                    "greater": "B",
                    "than": "A",
                    "test": "mcnemar_exact",
                }
            ],
        },
        "budget": {"trial_usd": 0.5, "stage_usd": 100.0},
        "prompts": {k: f"sha256:{sha256_text(v)}" for k, v in PROMPTS.items()},
    }
    return {**data, **changes}


def manifest(**changes: Any) -> Manifest:
    return Manifest.model_validate(draft(**changes))


class Pack(SimpleNamespace):
    """Stands in for a study pack: only what a freeze asks of one."""

    def __init__(self, prompts: dict[str, str] | None = None, version: str = "1.0.0") -> None:
        super().__init__(name="team_fdr", version=version, files=dict(prompts or PROMPTS))

    def prompts(self) -> dict[str, str]:
        return dict(self.files)


def need(*ids: str):
    return lambda pack, stage: list(ids) if stage == "confirm" else []


@pytest.fixture(autouse=True)
def clean_tree(monkeypatch):
    """A clean checkout of a known commit, whatever state this one is in."""
    monkeypatch.setenv("ARGUS_COMMIT", COMMIT)
    monkeypatch.setattr(provenance, "dirty_files", list)


@pytest.fixture
async def study(s, owner) -> uuid.UUID:
    row = LabStudy(owner_id=owner, key="team-fdr", name="Team false discovery", pack="team_fdr")
    s.add(row)
    await s.commit()
    return row.id


async def _check(s, m: Manifest, check_id: str, status: str = "pass", **kw: Any) -> None:
    values = {"commit": COMMIT, "settings_hash": provenance.settings_hash(m), "created_at": NOW, **kw}
    s.add(LabCheck(check_id=check_id, status=status, **values))
    await s.commit()


async def _reasons(s, study: uuid.UUID, pack: Any = None, *needed: str) -> dict[str, list[str]]:
    """The refusal's reasons by code. Refused means unchanged: the draft is still one."""
    with pytest.raises(FreezeRefused) as exc:
        await freeze(s, study, pack=pack or Pack(), required=need(*needed))
    await s.rollback()
    row = (await s.execute(select(LabProtocol).order_by(LabProtocol.version.desc()))).scalars().first()
    assert row is not None and row.frozen_at is None and row.commit == ""
    out: dict[str, list[str]] = {}
    for r in exc.value.details["reasons"]:
        assert r["text"] in exc.value.message
        out.setdefault(r["code"], []).append(r["text"])
    return out


# ---------------------------------------------------------------- the digest
def _shuffled(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _shuffled(value[k]) for k in reversed(value)}
    return [_shuffled(v) for v in value] if isinstance(value, list) else value


def test_key_order_and_whitespace_do_not_change_the_digest():
    want = digest(manifest())
    for text in (
        json.dumps(draft()),
        json.dumps(draft(), indent=4),
        json.dumps(_shuffled(draft()), separators=(" ,\n", " :\t")),
    ):
        assert digest(Manifest.model_validate_json(text)) == want
    # Defaults written out are the same protocol as defaults left out.
    full = json.loads(canonical(manifest()))
    assert digest(Manifest.model_validate(full)) == want


def _leaves(value: Any, path: tuple = ()):  # type: ignore[no-untyped-def]
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _leaves(v, (*path, k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _leaves(v, (*path, i))
    else:
        yield path


def test_any_value_changes_the_digest():
    full = json.loads(canonical(manifest()))
    other = {bool: lambda v: not v, int: lambda v: v + 1, float: lambda v: v / 2, str: lambda v: v + "x"}
    seen = {digest(manifest())}
    changed = 0
    for path in _leaves(full):
        data = copy.deepcopy(full)
        at = data
        for step in path[:-1]:
            at = at[step]
        old = at[path[-1]]
        at[path[-1]] = "x" if old is None else other[type(old)](old)
        try:
            m = Manifest.model_validate(data)
        except ValidationError:
            continue  # a fixed choice, like the schema's number or a test's name
        assert digest(m) not in seen, path
        seen.add(digest(m))
        changed += 1
    assert changed > 25
    # Lists have an order that means something, unlike keys.
    two = [*draft()["models"], {"provider": "scripted-lab", "model": "other"}]
    assert digest(manifest(models=two)) != digest(manifest(models=two[::-1]))


def test_unknown_fields_and_numbers_that_json_cannot_hold_are_refused():
    with pytest.raises(ValidationError):
        manifest(note="not in the schema")
    with pytest.raises(ValidationError, match="finite"):
        manifest(params={"x": [1.0, float("nan")]})


# ---------------------------------------------------------------- the freeze
async def test_freeze_is_refused_while_a_value_is_pilot(s, study):
    m = manifest(
        budget={"trial_usd": "PILOT", "stage_usd": "PILOT"},
        prompts={k: "sha256:PILOT" for k in PROMPTS},
        models=[{"provider": "PILOT", "model": "PILOT"}],
    )
    assert len(pilot_values(m)) == 7
    await save_draft(s, study, m)
    await s.commit()
    reasons = await _reasons(s, study)
    assert set(reasons) == {"pilot_value"}
    text = " ".join(reasons["pilot_value"])
    for path in ("models[0].seed_supported", "budget.trial_usd", "budget.stage_usd", "prompts.plain"):
        assert path in text


async def test_freeze_is_refused_while_a_check_is_missing_failed_or_stale(s, study):
    m = manifest()
    await save_draft(s, study, m)
    await s.commit()
    other = provenance.settings_hash(manifest(params={"x": 1}))
    await _check(s, m, "C1")
    await _check(s, m, "C2", "fail", summary="Prompts differ.")
    await _check(s, m, "C3", commit="b" * 40)
    await _check(s, m, "C4", settings_hash=other)
    await _check(s, m, "C6", "not_run")
    # The newest result counts: a pass before a failure is history.
    await _check(s, m, "C7", created_at=NOW - timedelta(hours=1))
    await _check(s, m, "C7", "fail")
    await _check(s, m, "C8", "measured")
    reasons = await _reasons(s, study, None, *[f"C{i}" for i in range(1, 9)])
    assert reasons["check_failed"] == ["Check C2 failed. Prompts differ.", "Check C7 failed."]
    assert reasons["check_stale"] == [
        "Check C3 last ran on another commit. Run it again.",
        "Check C4 last ran on other settings. Run it again.",
    ]
    assert reasons["check_missing"] == ["Check C5 has not run.", "Check C6 could not run."]
    assert set(reasons) == {"check_failed", "check_stale", "check_missing"}


async def test_freeze_is_refused_while_the_working_tree_is_dirty(s, study, monkeypatch):
    m = manifest()
    await save_draft(s, study, m)
    await s.commit()
    await _check(s, m, "C1")
    monkeypatch.setattr(provenance, "dirty_files", lambda: [f"f{i}.py" for i in range(7)])
    reasons = await _reasons(s, study, None, "C1")
    assert reasons["tree_dirty"] == [
        "The code differs from its commit: f0.py, f1.py, f2.py, f3.py, f4.py and 2 more."
    ]
    assert "check_stale" in reasons  # the check passed on the commit, not on this code
    monkeypatch.setattr(provenance, "dirty_files", list)
    monkeypatch.setenv("ARGUS_COMMIT", f"{COMMIT}-dirty")  # an image built from changed files
    assert "tree_dirty" in await _reasons(s, study, None, "C1")
    monkeypatch.setenv("ARGUS_COMMIT", "")
    monkeypatch.setattr(provenance, "_head", lambda: None)
    assert "commit_unknown" in await _reasons(s, study, None, "C1")


async def test_a_check_that_passed_on_changed_code_does_not_count_for_the_commit(s, study, monkeypatch):
    m = manifest()
    await save_draft(s, study, m)
    monkeypatch.setattr(provenance, "dirty_files", lambda: ["argus/runtime/agent.py"])
    await _check(s, m, "C1", commit=provenance.code_commit())
    monkeypatch.setattr(provenance, "dirty_files", list)  # the change is taken back
    assert set(await _reasons(s, study, None, "C1")) == {"check_stale"}


async def test_every_reason_is_listed_at_once(s, study, monkeypatch):
    await save_draft(s, study, manifest(budget={"trial_usd": "PILOT", "stage_usd": 1.0}))
    await s.commit()
    monkeypatch.setattr(provenance, "dirty_files", lambda: ["x.py"])
    pack = Pack({**PROMPTS, "plain": "Something else."}, version="1.0.1")
    reasons = await _reasons(s, study, pack, "C1", "C3")
    assert set(reasons) == {"pilot_value", "pack_version", "prompt_changed", "tree_dirty", "check_missing"}
    assert len(reasons["check_missing"]) == 2


async def test_edited_prompt_file_blocks_confirm(s, study, tmp_path):
    files = {k: tmp_path / f"{k}.md" for k in PROMPTS}
    for name, path in files.items():
        path.write_text(PROMPTS[name])

    class FilePack(Pack):
        def prompts(self) -> dict[str, str]:
            return {k: p.read_text() for k, p in files.items() if p.exists()}

    pack, m = FilePack(), manifest()
    await save_draft(s, study, m)
    await s.commit()
    files["statistician"].write_text(PROMPTS["statistician"] + "\n")  # one byte is enough
    (text,) = (await _reasons(s, study, pack))["prompt_changed"]
    assert "'statistician' was edited" in text
    files["statistician"].write_text(PROMPTS["statistician"])
    protocol = await freeze(s, study, pack=pack, required=need())
    await s.commit()
    # And after the freeze: the gate of the confirmatory stage asks the same question again.
    frozen = stored_manifest(protocol)
    assert prompt_reasons(frozen, pack) == []
    files["plain"].write_text("Report nothing.")
    assert [r.code for r in prompt_reasons(frozen, pack)] == ["prompt_changed"]
    files["plain"].unlink()
    assert "no such file" in prompt_reasons(frozen, pack)[0].text
    extra = Pack({**PROMPTS, "new": "A prompt nobody registered."})
    assert "has no hash in the protocol" in prompt_reasons(frozen, extra)[0].text


async def test_freeze_stores_the_digest_commit_image_digest_lock_hash_and_time(s, study, monkeypatch):
    monkeypatch.setenv("ARGUS_IMAGE_DIGEST", "sha256:" + "d" * 64)
    m = manifest()
    await save_draft(s, study, m)
    await _check(s, m, "C1")
    protocol = await freeze(s, study, anchor="https://osf.example/abc", pack=Pack(), required=need("C1"))
    await s.commit()
    row = await s.get(LabProtocol, protocol.id, populate_existing=True)
    assert row.sha256 == digest(m) == sha256_text(row.canonical)
    assert row.canonical.encode() == canonical(m)
    assert (row.commit, row.image_digest) == (COMMIT, "sha256:" + "d" * 64)
    assert row.deps_hash == provenance.deps_hash() and len(row.deps_hash) == 64
    assert row.frozen_at is not None and row.prompt_hashes == m.prompts
    assert row.anchor == "https://osf.example/abc"
    (anchor,) = (await s.execute(select(LabAnchor))).scalars()
    assert (anchor.stage, anchor.head_hash, anchor.location) == ("freeze", digest(m), row.anchor)
    with pytest.raises(Conflict, match="already frozen"):
        await freeze(s, study, pack=Pack(), required=need())
    with pytest.raises(NotFound):
        await freeze(s, uuid.uuid4(), pack=Pack(), required=need())


async def test_the_required_checks_come_from_the_checks_module_by_default(s, study, monkeypatch):
    asked = []

    def required_checks(pack, stage):
        asked.append((pack.name, stage))
        return ["C9"]

    module = SimpleNamespace(required_checks=required_checks)
    monkeypatch.setitem(sys.modules, "argus.research.checks", module)
    await save_draft(s, study, manifest())
    await s.commit()
    with pytest.raises(FreezeRefused, match="C9 has not run"):
        await freeze(s, study, pack=Pack())
    assert asked == [("team_fdr", "confirm")]


# ---------------------------------------------------------------- versions and deviations
async def test_a_draft_after_a_freeze_is_the_next_version(s, study):
    first = await save_draft(s, study, manifest())
    assert (await save_draft(s, study, manifest(question="Another?"))).id == first.id  # still a draft
    await freeze(s, study, pack=Pack(), required=need())
    await s.commit()
    assert first.version == 1
    assert (await save_draft(s, study, manifest(question="Another?"))).id == first.id  # nothing new
    second = await save_draft(s, study, manifest(question="A third?"))
    await s.commit()
    assert (second.version, second.frozen_at) == (2, None)
    kept = await s.get(LabProtocol, first.id, populate_existing=True)
    assert stored_manifest(kept).question == "Another?"
    frozen = await freeze(s, study, pack=Pack(), required=need())
    assert frozen.id == second.id


async def test_a_draft_that_a_stage_ran_under_is_left_as_it_was(s, study):
    """The pilot's trials point at the protocol they followed, not at the one it led to."""
    pilot = await save_draft(s, study, manifest(budget={"trial_usd": "PILOT", "stage_usd": 5.0}))
    await add_stage(s, pilot, "pilot", "pilot")
    await s.commit()
    filled = await save_draft(s, study, manifest(budget={"trial_usd": 0.4, "stage_usd": 5.0}))
    await s.commit()
    assert filled.version == 2
    ran = (await s.execute(select(LabProtocol).join(LabStage))).scalar_one()
    assert pilot_values(stored_manifest(ran)) == ["budget.trial_usd"]


async def test_deviations_are_dated_have_a_reason_and_need_a_frozen_protocol(s, study):
    protocol = await save_draft(s, study, manifest())
    pid = protocol.id
    with pytest.raises(Conflict, match="still a draft"):
        await deviate(s, pid, "Provider retired the model.", {"model": "m2"})
    await freeze(s, study, pack=Pack(), required=need())
    await s.commit()
    with pytest.raises(Conflict, match="needs a reason"):
        await deviate(s, pid, "  ", {})
    with pytest.raises(NotFound):
        await deviate(s, uuid.uuid4(), "r", {})
    row = await deviate(s, pid, "Provider retired the model.", {"model": "m2"})
    await deviate(s, pid, "Looked early.", {}, kind="unblind")
    await s.commit()
    kept = (await s.execute(select(LabDeviation).order_by(LabDeviation.created_at))).scalars().all()
    assert [(d.kind, d.reason, d.change) for d in kept] == [
        ("change", "Provider retired the model.", {"model": "m2"}),
        ("unblind", "Looked early.", {}),
    ]
    assert row.created_at is not None
    assert (await s.get(LabProtocol, pid, populate_existing=True)).sha256 == digest(manifest())
    row.reason = "Something else."
    with pytest.raises(RecordLocked):
        await s.flush()


# ---------------------------------------------------------------- provenance
@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A git repository with this package's layout, and provenance pointed at it."""
    monkeypatch.undo()  # drop clean_tree: this is about the real functions
    monkeypatch.delenv("ARGUS_COMMIT", raising=False)
    monkeypatch.setenv("GIT_DIR", "/nonexistent")  # as inside a hook of some other repository
    package = tmp_path / "backend" / "argus"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (tmp_path / "backend" / "uv.lock").write_text("lock")

    def git(*args: str) -> str:
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
        cmd = ["git", *who, *args]
        return subprocess.run(cmd, cwd=tmp_path, env=env, check=True, capture_output=True, text=True).stdout.strip()  # noqa: S603  # fmt: skip

    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "one")
    monkeypatch.setattr(provenance, "_PACKAGE", package)
    monkeypatch.setattr(provenance, "_BAKED", tmp_path / "app")
    provenance._head.cache_clear()
    yield SimpleNamespace(root=tmp_path, package=package, git=git)
    provenance._head.cache_clear()


def test_code_commit_and_dirty_tree_come_from_git(checkout):
    head = checkout.git("rev-parse", "HEAD")
    assert provenance.code_commit() == head and not provenance.tree_dirty()
    (checkout.package / "new.py").write_text("x = 1\n")
    assert provenance.dirty_files() == ["backend/argus/new.py"]
    assert provenance.tree_dirty() and provenance.code_commit() == f"{head}-dirty"
    # Committing it does not help a process that started before: its code is the old one.
    checkout.git("add", "-A")
    checkout.git("commit", "-q", "-m", "two")
    assert provenance.code_commit() == f"{head}-dirty"
    assert "HEAD moved" in provenance.dirty_files()[0]
    provenance._head.cache_clear()  # a new process
    assert provenance.code_commit() == checkout.git("rev-parse", "HEAD")


def test_an_image_says_its_commit_and_lock_without_git(checkout, monkeypatch):
    app = checkout.root / "app"
    app.mkdir()
    checkout.git("rm", "-q", "--cached", "backend/argus/__init__.py")  # below a checkout, not part of it
    (checkout.root / "backend" / "uv.lock").unlink()
    assert provenance.code_commit() == provenance.UNKNOWN and not provenance.tree_dirty()
    installed = provenance.deps_hash()
    assert len(installed) == 64
    (app / "COMMIT").write_text(f"{COMMIT}\n")
    (app / "uv.lock").write_text("the image's lock")
    assert provenance.code_commit() == COMMIT and not provenance.tree_dirty()
    assert provenance.deps_hash() == sha256_text("the image's lock") != installed
    (app / "COMMIT").write_text("")  # built without the argument
    assert provenance.code_commit() == provenance.UNKNOWN
    monkeypatch.setenv("ARGUS_COMMIT", f"{COMMIT}-dirty")
    assert provenance.code_commit() == f"{COMMIT}-dirty" and provenance.tree_dirty()


def test_settings_hash_covers_what_a_trial_does_and_nothing_else():
    base = provenance.settings_hash(manifest())
    assert base == provenance.settings_hash(Manifest.model_validate(_shuffled(draft())))
    behaviour = {
        "models": [{"provider": "scripted-lab", "model": "another"}],
        "worlds": {"noise": {"tests": 80}},
        "conditions": {"A": {"workers": 2}},
        "clean_room": {"context": {"compressor": "off"}},
        "prompts": {"plain": "sha256:" + "0" * 64},
        "params": {"x": 1},
        "pack": {"name": "team_fdr", "version": "1.0.1"},
        "budget": {"trial_usd": 0.6, "stage_usd": 100.0},
    }
    hashes = {k: provenance.settings_hash(manifest(**{k: v})) for k, v in behaviour.items()}
    assert len({base, *hashes.values()}) == len(behaviour) + 1
    design = {
        "question": "Q?",
        "units": {"per_world": 7},
        "master_seed": 1,
        "budget": {"trial_usd": 0.5, "stage_usd": 1.0},
    }
    for key, value in design.items():
        assert provenance.settings_hash(manifest(**{key: value})) == base, key
