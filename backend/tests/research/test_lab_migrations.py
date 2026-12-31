"""The Lab's migrations on Postgres: up, down and up again, with rows already there."""

from __future__ import annotations

import uuid

import pytest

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
