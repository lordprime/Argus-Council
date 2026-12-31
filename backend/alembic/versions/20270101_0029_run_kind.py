"""runs.kind, runs.executor and runs.seed: lab runs beside the user's own

Revision ID: 0029
Revises: 0028
Create Date: 2027-01-01 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Constant defaults: Postgres fills existing rows without rewriting the table.
    with op.batch_alter_table("runs") as batch:
        batch.add_column(sa.Column("kind", sa.String(length=16), server_default="user", nullable=False))
        batch.add_column(sa.Column("executor", sa.String(length=40), server_default="api", nullable=False))
        batch.add_column(sa.Column("seed", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("runs") as batch:
        batch.drop_column("seed")
        batch.drop_column("executor")
        batch.drop_column("kind")
