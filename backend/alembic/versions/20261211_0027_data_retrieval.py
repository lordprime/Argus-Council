"""data retrieval: at most one research library per owner (partial unique index)

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-11 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_WHERE = "kind = 'library'"


def upgrade() -> None:
    # Two concurrent first uses could each create a library. Keep each owner's oldest one and turn
    # any extra into an ordinary knowledge base (nothing is deleted), so the index can be built.
    op.execute(
        sa.text(
            """
            UPDATE knowledge_bases SET kind = 'user'
            WHERE kind = 'library' AND EXISTS (
                SELECT 1 FROM knowledge_bases AS older
                WHERE older.owner_id = knowledge_bases.owner_id
                  AND older.kind = 'library'
                  AND (older.created_at < knowledge_bases.created_at
                       OR (older.created_at = knowledge_bases.created_at
                           AND older.id < knowledge_bases.id))
            )
            """
        )
    )
    op.create_index(
        "uq_knowledge_bases_owner_library",
        "knowledge_bases",
        ["owner_id"],
        unique=True,
        sqlite_where=sa.text(_WHERE),
        postgresql_where=sa.text(_WHERE),
    )


def downgrade() -> None:
    op.drop_index("uq_knowledge_bases_owner_library", table_name="knowledge_bases")
