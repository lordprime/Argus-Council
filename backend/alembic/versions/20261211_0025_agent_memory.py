"""agent memory: kind, importance, usage, expiry and supersession on memory_items

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-11 12:00:00.000000
"""

import hashlib
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def key_scope(owner_id: object, council_id: object, key: str) -> str:
    """Same as ``argus.knowledge.memory.key_scope`` (kept here so the migration stays frozen)."""
    return hashlib.sha256(f"{owner_id}:{council_id or '-'}:{key}".encode()).hexdigest()


def backfill_key_scope(conn: sa.engine.Connection) -> int:
    """Give every keyed note its ``key_scope``. Where a scope already holds the same key more than
    once (two writes that raced before this migration), only the newest copy gets it: later writes
    with that key update the newest copy. Returns how many rows were set."""
    items = sa.table(
        "memory_items",
        sa.column("id", sa.Uuid()),
        sa.column("owner_id", sa.Uuid()),
        sa.column("council_id", sa.Uuid()),
        sa.column("key", sa.String()),
        sa.column("updated_at", sa.DateTime(timezone=True)),
        sa.column("key_scope", sa.String()),
    )
    rows = conn.execute(
        sa.select(items.c.id, items.c.owner_id, items.c.council_id, items.c.key)
        .where(items.c.key != "")
        .order_by(items.c.updated_at.desc(), items.c.id)
    ).all()
    seen: set[str] = set()
    for row in rows:
        scope = key_scope(row.owner_id, row.council_id, row.key)
        if scope in seen:
            continue
        seen.add(scope)
        conn.execute(sa.update(items).where(items.c.id == row.id).values(key_scope=scope))
    return len(seen)


def upgrade() -> None:
    with op.batch_alter_table("memory_items", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("kind", sa.String(length=16), nullable=False, server_default="semantic")
        )
        batch_op.add_column(sa.Column("importance", sa.Float(), nullable=False, server_default="0.5"))
        batch_op.add_column(sa.Column("access_count", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("last_accessed_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("author_role", sa.String(length=40), nullable=True))
        batch_op.add_column(sa.Column("key_scope", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("superseded_by", sa.Uuid(), nullable=True))
        batch_op.create_unique_constraint(batch_op.f("uq_memory_items_key_scope"), ["key_scope"])
        batch_op.create_foreign_key(
            batch_op.f("fk_memory_items_superseded_by_memory_items"),
            "memory_items",
            ["superseded_by"],
            ["id"],
            ondelete="SET NULL",
        )
    backfill_key_scope(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("memory_items", schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f("fk_memory_items_superseded_by_memory_items"), type_="foreignkey")
        batch_op.drop_constraint(batch_op.f("uq_memory_items_key_scope"), type_="unique")
        batch_op.drop_column("superseded_by")
        batch_op.drop_column("key_scope")
        batch_op.drop_column("author_role")
        batch_op.drop_column("expires_at")
        batch_op.drop_column("last_accessed_at")
        batch_op.drop_column("access_count")
        batch_op.drop_column("importance")
        batch_op.drop_column("kind")
