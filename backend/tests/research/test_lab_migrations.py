"""The Lab's migrations on Postgres: up, down and up again, with rows already there."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from tests.research.pg import ScratchDb, needs_postgres

pytestmark = needs_postgres


@pytest.fixture
def pg():
    db = ScratchDb()
    db.create()
    yield db
    db.drop()


def _user(db: ScratchDb) -> uuid.UUID:
    uid = uuid.uuid4()
    db.execute(
        "INSERT INTO users (id, email, display_name, password_hash, role, is_active, totp_enabled,"
        " totp_recovery, created_at, updated_at) VALUES (:id, :email, '', 'x', 'member', true, false,"
        " '[]', now(), now())",
        id=uid,
        email=f"{uid.hex}@example.com",
    )
    return uid


def _run(db: ScratchDb, owner: uuid.UUID) -> uuid.UUID:
    rid = uuid.uuid4()
    db.execute(
        "INSERT INTO runs (id, owner_id, topic, description, mode, status, outputs, guardrails,"
        " council_snapshot, usage, result, last_seq, knowledge_base_ids, created_at, updated_at) VALUES"
        " (:id, :owner, 't', '', 'general', 'completed', '[]', '{}', '{}', '{}', '', 0, '[]', now(), now())",
        id=rid,
        owner=owner,
    )
    return rid


def test_run_kind_migration_up_down_up_gives_existing_rows_the_defaults(pg):
    pg.upgrade("0028")
    rid = _run(pg, _user(pg))
    for _ in range(2):
        pg.upgrade("0029")
        (row,) = pg.execute("SELECT id, kind, executor, seed FROM runs")
        assert dict(row) == {"id": rid, "kind": "user", "executor": "api", "seed": None}
        # Written by code from before the change, too: the defaults are the database's own.
        pg.execute("UPDATE runs SET seed = :seed", seed=2**63 - 1)  # a 63-bit seed fits
        pg.downgrade("0028")
        (columns,) = pg.execute(
            "SELECT array_agg(column_name::text) AS names FROM information_schema.columns"
            " WHERE table_name = 'runs'"
        )
        assert not {"kind", "executor", "seed"} & set(columns["names"])


def _count(db: ScratchDb, table: str) -> int:
    return db.execute(f"SELECT count(*) AS n FROM {table}")[0]["n"]  # noqa: S608 - names from this file


def _frozen_study(db: ScratchDb) -> tuple[uuid.UUID, uuid.UUID]:
    owner, study = _user(db), uuid.uuid4()
    db.execute(
        "INSERT INTO lab_studies (id, owner_id, key, name, pack, description, status, spent_usd,"
        " reserved_usd, created_at, updated_at) VALUES (:id, :owner, 'k', 'n', 'p', '', 'draft', 0, 0,"
        " now(), now())",
        id=study,
        owner=owner,
    )
    db.execute(
        "INSERT INTO lab_protocols (id, study_id, version, manifest, canonical, sha256, commit,"
        " prompt_hashes, created_at, updated_at) VALUES (:id, :study, 1, '{}', '{}', 'x', '', '{}', now(),"
        " now())",
        id=uuid.uuid4(),
        study=study,
    )
    db.execute("UPDATE lab_protocols SET sha256 = 'y'")  # still a draft
    db.execute("UPDATE lab_protocols SET frozen_at = now()")  # the freeze
    db.execute(
        "INSERT INTO lab_deviations (id, protocol_id, kind, reason, change, created_at)"
        " SELECT :id, id, 'change', 'r', '{}', now() FROM lab_protocols",
        id=uuid.uuid4(),
    )
    db.execute(
        "INSERT INTO lab_anchors (id, study_id, stage, head_hash, created_at)"
        " VALUES (:id, :study, 'freeze', 'h', now())",
        id=uuid.uuid4(),
        study=study,
    )
    return owner, study


def test_lab_tables_migration_matches_the_models_and_reverses(pg):
    pg.upgrade("head")
    pg.check()  # raises when the models and the migrations differ
    pg.downgrade("0029")
    left = pg.execute(
        "SELECT tablename AS name FROM pg_tables WHERE tablename LIKE 'lab\\_%'"
        " UNION ALL SELECT proname FROM pg_proc WHERE proname LIKE 'argus\\_lab%'"
    )
    assert left == []
    pg.upgrade("head")
    pg.check()


def test_postgres_itself_keeps_a_frozen_protocol_whatever_the_client(pg):
    pg.upgrade("head")
    owner, _study = _frozen_study(pg)
    for sql in (
        "UPDATE lab_protocols SET sha256 = 'z'",
        "UPDATE lab_protocols SET frozen_at = NULL",
        "DELETE FROM lab_protocols",
        "DELETE FROM lab_studies",
        "DELETE FROM users",
        "UPDATE lab_deviations SET reason = 'z'",
        "DELETE FROM lab_deviations",
        "UPDATE lab_anchors SET location = 'z'",
        "DELETE FROM lab_anchors",
        # The way out for an erasure opens deletes only.
        "WITH x AS (SELECT set_config('argus.lab_erase', 'account', true) AS v)"
        " UPDATE lab_protocols SET sha256 = v FROM x",
    ):
        with pytest.raises(IntegrityError, match=r"frozen protocol|append-only"):
            pg.execute(sql)
    assert pg.execute("SELECT sha256 FROM lab_protocols")[0]["sha256"] == "y"
    (gone,) = pg.execute(
        "WITH x AS MATERIALIZED (SELECT set_config('argus.lab_erase', 'account', true) AS v)"
        " DELETE FROM users USING x WHERE id = :id AND v = 'account' RETURNING id",
        id=owner,
    )
    assert gone["id"] == owner
    assert [_count(pg, t) for t in ("lab_studies", "lab_protocols", "lab_deviations", "lab_anchors")] == [
        0
    ] * 4
