"""The Lab's tables: what the database refuses, what stays as written, and whose data it is."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from argus.db.base import Base
from argus.db.models import Run, User
from argus.db.session import Database
from argus.research import guards
from argus.research.guards import RecordLocked
from argus.research.tables import (
    LabAnchor,
    LabAttempt,
    LabBlob,
    LabBranch,
    LabDeviation,
    LabProtocol,
    LabStage,
    LabStudy,
    LabTrial,
)
from argus.services.account_export import delete_account
from tests.research.rows import NOW, add_stage, full_record, study_with_protocol, trial

CLASSES = ("scripted", "pilot", "confirmatory", "replication")


@pytest.fixture
async def db(settings):
    database = Database(settings)
    async with database.engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)  # another module may have left its rows here
    await database.create_all()
    yield database
    async with database.engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await database.dispose()


@pytest.fixture
async def s(db):
    async with db.sessionmaker() as session:
        yield session


@pytest.fixture
async def owner(s) -> uuid.UUID:
    return (await _user(s)).id


async def _user(s) -> User:
    user = User(email=f"{uuid.uuid4().hex}@example.com", password_hash="x")
    s.add(user)
    await s.commit()
    return user


async def _refused(s, exc: type[Exception], statement=None, **kw) -> None:
    with pytest.raises(exc, **kw):
        if statement is None:
            await s.flush()
        else:
            await s.execute(statement)
    await s.rollback()


# ---------------------------------------------------------------- constraints
@pytest.mark.parametrize("data_class", CLASSES)
@pytest.mark.parametrize("provider", ["scripted", "mock", "anthropic"])
async def test_db_rejects_scripted_provider_in_confirmatory_trial(s, owner, provider, data_class):
    """Both ways: no scripted output in a real stage, and no model's output passed off as scripted."""
    _, protocol = await study_with_protocol(s, owner)
    name = "scripted" if data_class == "scripted" else "confirm"
    stage = await add_stage(s, protocol, name, data_class)
    s.add(trial(stage, provider=provider))
    if (provider in ("scripted", "mock")) == (data_class == "scripted"):
        await s.flush()
    else:
        await _refused(s, IntegrityError, match="scripted_is_scripted")


async def test_no_later_update_turns_a_scripted_trial_into_evidence(s, owner):
    _, protocol = await study_with_protocol(s, owner)
    stage = await add_stage(s, protocol, "scripted", "scripted")
    s.add(trial(stage))
    await s.commit()
    await _refused(s, IntegrityError, update(LabTrial).values(data_class="confirmatory"))
    await _refused(s, IntegrityError, update(LabTrial).values(provider="anthropic"))
    await _refused(s, IntegrityError, update(LabStage).values(data_class="confirmatory"))


async def test_unknown_classes_and_states_are_refused(s, owner):
    _, protocol = await study_with_protocol(s, owner)
    stage = await add_stage(s, protocol, "confirm", "confirmatory")
    await s.commit()
    for kw in ({"data_class": "real"}, {"state": "finished"}):
        s.add(trial(stage, provider="anthropic", **kw))
        await _refused(s, IntegrityError)
        await s.refresh(stage)


async def test_one_trial_per_study_protocol_unit_arm_model_and_replicate(s, owner):
    _, protocol = await study_with_protocol(s, owner)
    stage = await add_stage(s, protocol, "scripted", "scripted")
    s.add(trial(stage))
    await s.commit()
    other_version = LabProtocol(study_id=protocol.study_id, version=2)
    s.add(other_version)
    await s.flush()
    for kw in (
        {"unit": "scripted/r1/noise/0001"},
        {"arm": "B"},
        {"model": "other"},
        {"replicate": 1},
        {"protocol_id": other_version.id},
    ):
        s.add(trial(stage, **kw))
        await s.flush()
    await s.commit()
    s.add(trial(stage, order_index=99))
    await _refused(s, IntegrityError)


# ---------------------------------------------------------------- what stays as written
async def _study_state(s, protocol_id: uuid.UUID) -> tuple:
    row = await s.get(LabProtocol, protocol_id, populate_existing=True)
    return row.sha256, row.frozen_at is not None, row.version


async def test_the_freeze_itself_is_an_allowed_update_and_a_draft_can_change(s, owner):
    study, protocol = await study_with_protocol(s, owner)
    protocol.sha256 = "1" * 64
    await s.commit()
    await s.execute(update(LabProtocol).where(LabProtocol.id == protocol.id).values(sha256="2" * 64))
    protocol.frozen_at = NOW
    await s.commit()
    assert (await _study_state(s, protocol.id))[1]
    draft_study, draft = await study_with_protocol(s, owner)
    await s.commit()
    await s.delete(draft)
    await s.commit()
    await s.delete(draft_study)
    await s.commit()
    assert await s.get(LabStudy, study.id) is not None


async def test_a_frozen_protocol_row_cannot_be_updated_or_deleted(s, owner):
    study, protocol = await study_with_protocol(s, owner, frozen=True)
    await s.commit()
    pid, sid = protocol.id, study.id
    before = await _study_state(s, pid)
    for change in ({"sha256": "9" * 64}, {"frozen_at": None}, {"manifest": {"x": 1}}):
        row = await s.get(LabProtocol, pid, populate_existing=True)
        for name, value in change.items():
            setattr(row, name, value)
        await _refused(s, RecordLocked)
    mine = LabProtocol.id == pid
    await _refused(s, RecordLocked, update(LabProtocol).where(mine).values(sha256="9" * 64))
    await _refused(s, RecordLocked, update(LabProtocol.__table__).values(frozen_at=None))
    await _refused(s, RecordLocked, delete(LabProtocol).where(mine))
    await _refused(s, RecordLocked, delete(LabProtocol))
    await s.delete(await s.get(LabProtocol, pid))
    await _refused(s, RecordLocked)
    assert await _study_state(s, pid) == before
    # Nor by way of its study, which would take the protocol with it.
    await s.delete(await s.get(LabStudy, sid))
    await _refused(s, RecordLocked, match="frozen protocol")
    await _refused(s, RecordLocked, delete(LabStudy).where(LabStudy.id == sid))
    assert await s.get(LabStudy, sid) is not None
    # The study's other fields and a second version are not locked.
    await s.execute(update(LabStudy).where(LabStudy.id == sid).values(name="renamed"))
    s.add(LabProtocol(study_id=sid, version=2))
    await s.commit()


async def test_a_bulk_change_of_drafts_passes_beside_a_frozen_one(s, owner):
    _, frozen = await study_with_protocol(s, owner, frozen=True)
    _, draft = await study_with_protocol(s, owner)
    await s.commit()
    await s.execute(update(LabProtocol).where(LabProtocol.id == draft.id).values(commit="abc"))
    await s.execute(delete(LabProtocol).where(LabProtocol.id == draft.id))
    await s.commit()
    assert await s.get(LabProtocol, frozen.id) is not None


async def test_deviations_and_anchors_are_append_only(s, owner):
    study, protocol = await study_with_protocol(s, owner, frozen=True)
    await s.commit()
    rows = [
        LabDeviation(protocol_id=protocol.id, reason="r"),
        LabAnchor(study_id=study.id, stage="freeze", head_hash="0" * 64),
    ]
    s.add_all(rows)
    await s.commit()
    pid = protocol.id
    fields = ((LabDeviation, "reason", rows[0].id), (LabAnchor, "head_hash", rows[1].id))
    for model, field, key in fields:
        row = await s.get(model, key)
        setattr(row, field, "changed")
        await _refused(s, RecordLocked, match="append-only")
        await s.delete(await s.get(model, key))
        await _refused(s, RecordLocked, match="append-only")
        await _refused(s, RecordLocked, update(model).values({field: "changed"}))
        await _refused(s, RecordLocked, delete(model))
        assert getattr(await s.get(model, key, populate_existing=True), field) != "changed"
    s.add(LabDeviation(protocol_id=pid, reason="another"))
    await s.commit()


async def test_an_anchored_study_is_kept_even_before_its_freeze(s, owner):
    study, _ = await study_with_protocol(s, owner)
    s.add(LabAnchor(study_id=study.id, stage="pilot", head_hash="0" * 64))
    await s.commit()
    await _refused(s, RecordLocked, delete(LabStudy).where(LabStudy.id == study.id))


async def test_trials_survive_the_deletion_of_their_run(s, owner):
    ids = await full_record(s, owner, note="a")
    await s.commit()
    await s.execute(delete(Run).where(Run.id == ids["run"]))
    await s.commit()
    for model, key in ((LabTrial, "trial"), (LabAttempt, "attempt"), (LabBranch, "branch")):
        row = await s.get(model, ids[key], populate_existing=True)
        assert row is not None and row.run_id is None, key
    assert (await s.get(LabTrial, ids["trial"])).output_sha256 == ids["blobs"]["output"]


async def test_erasing_an_account_takes_its_locked_study_and_only_its_own_blobs(s, db, tmp_path):
    leaver, stays = await _user(s), await _user(s)
    gone = await full_record(s, leaver.id, note="leaver")
    kept = await full_record(s, stays.id, note="stays")
    await s.commit()
    await delete_account(s, leaver, tmp_path)
    async with db.sessionmaker() as fresh:
        blobs = set((await fresh.execute(select(LabBlob.sha256))).scalars())
        assert blobs == set(kept["blobs"].values())  # the shared prompt is still the other's
        for table in Base.metadata.sorted_tables:
            if table.name in ("lab_blobs", "lab_branches") or not table.name.startswith("lab_"):
                continue
            n = (await fresh.execute(select(func.count()).select_from(table))).scalar()
            assert n == (0 if table.name in ("lab_datasets", "lab_items", "lab_workers") else 1), table.name
        branches = set((await fresh.execute(select(LabBranch.id))).scalars())
        assert branches == {kept["branch"], kept["loose_branch"]}
        assert await fresh.get(LabStudy, gone["study"]) is None
        # The way out was for that one transaction: the other record is as locked as before.
        with pytest.raises(RecordLocked):
            await fresh.execute(delete(LabStudy))


# ---------------------------------------------------------------- the schema
def test_the_migration_and_create_all_install_the_same_triggers():
    path = Path(guards.__file__).parents[2] / "alembic" / "versions" / "20270101_0030_lab_tables.py"
    spec = importlib.util.spec_from_file_location("migration_0030", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    for name in ("FUNCTION_SQL", "DROP_FUNCTION_SQL", "GUARDED_TABLES"):
        assert getattr(migration, name) == getattr(guards, name), name
    for table in guards.GUARDED_TABLES:
        assert migration.trigger_sql(table) == guards.trigger_sql(table)


def test_an_install_without_the_lab_group_still_has_the_tables_and_starts():
    code = """
import sys
class Missing:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("numpy", "scipy", "pyarrow"):
            raise ImportError(name)
sys.meta_path.insert(0, Missing())
import argus.main, argus.api.v1.research
from argus.db.base import Base
assert sum(t.startswith("lab_") for t in Base.metadata.tables) == 15
"""
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)  # noqa: S603
