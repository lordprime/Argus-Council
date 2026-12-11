"""performance records: agent_performance and performance_outcomes

Each seat's record per run, and the pairwise outcomes the ratings are fitted from.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-11 12:00:00.000000
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json() -> sa.types.TypeEngine:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def _scope(table: str) -> list[Any]:
    """run, owner and council columns with their foreign keys."""
    return [
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("council_id", sa.Uuid(), nullable=True),
        sa.Column("run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False),
        sa.Column("metrics_version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"], ["runs.id"], name=op.f(f"fk_{table}_run_id_runs"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["users.id"], name=op.f(f"fk_{table}_owner_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["council_id"], ["councils.id"], name=op.f(f"fk_{table}_council_id_councils"), ondelete="SET NULL"
        ),
    ]


def upgrade() -> None:
    # Empty at first: runs finished before this version are recorded on demand
    # (POST /performance/runs/{id}/recompute).
    op.create_table(
        "agent_performance",
        sa.Column("id", sa.Uuid(), nullable=False),
        *_scope("agent_performance"),
        sa.Column("run_status", sa.String(length=24), nullable=False),
        sa.Column("member_id", sa.String(length=64), nullable=False),
        sa.Column("member_name", sa.String(length=120), nullable=False),
        sa.Column("role", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=200), nullable=False),
        sa.Column("tokens_in", sa.Integer(), nullable=False),
        sa.Column("tokens_out", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("counts", _json(), nullable=False),
        sa.Column("scores", _json(), nullable=False),
        sa.Column("context", _json(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_performance")),
        sa.UniqueConstraint(
            "run_id", "member_id", "metrics_version", name=op.f("uq_agent_performance_run_id")
        ),
    )
    op.create_index(op.f("ix_agent_performance_run_id"), "agent_performance", ["run_id"])
    op.create_index(op.f("ix_agent_performance_council_id"), "agent_performance", ["council_id"])
    op.create_index("ix_agent_performance_owner_run_at", "agent_performance", ["owner_id", "run_at"])

    op.create_table(
        "performance_outcomes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        *_scope("performance_outcomes"),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("source_key", sa.String(length=80), nullable=False),
        sa.Column("a_member_id", sa.String(length=64), nullable=False),
        sa.Column("a_role", sa.String(length=64), nullable=False),
        sa.Column("a_model", sa.String(length=270), nullable=False),
        sa.Column("b_member_id", sa.String(length=64), nullable=False),
        sa.Column("b_role", sa.String(length=64), nullable=False),
        sa.Column("b_model", sa.String(length=270), nullable=False),
        sa.Column("result", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_performance_outcomes")),
        sa.UniqueConstraint(
            "run_id", "kind", "source_key", "metrics_version", name=op.f("uq_performance_outcomes_run_id")
        ),
    )
    op.create_index(op.f("ix_performance_outcomes_run_id"), "performance_outcomes", ["run_id"])
    op.create_index(op.f("ix_performance_outcomes_council_id"), "performance_outcomes", ["council_id"])
    op.create_index("ix_performance_outcomes_owner_run_at", "performance_outcomes", ["owner_id", "run_at"])


def downgrade() -> None:
    op.drop_index("ix_performance_outcomes_owner_run_at", table_name="performance_outcomes")
    op.drop_index(op.f("ix_performance_outcomes_council_id"), table_name="performance_outcomes")
    op.drop_index(op.f("ix_performance_outcomes_run_id"), table_name="performance_outcomes")
    op.drop_table("performance_outcomes")
    op.drop_index("ix_agent_performance_owner_run_at", table_name="agent_performance")
    op.drop_index(op.f("ix_agent_performance_council_id"), table_name="agent_performance")
    op.drop_index(op.f("ix_agent_performance_run_id"), table_name="agent_performance")
    op.drop_table("agent_performance")
