"""rounds of a study with one start, the benchmark of each trial, and the text a protocol came from

Revision ID: 0031
Revises: 0030
Create Date: 2027-01-02 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "lab_series",
        sa.Column("study_id", sa.Uuid(), nullable=False),
        sa.Column("protocol_id", sa.Uuid(), nullable=False),
        sa.Column("stage", sa.String(length=24), nullable=False),
        sa.Column("rounds", sa.Integer(), nullable=False),
        sa.Column("added_rounds", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("units", sa.Integer(), nullable=False),
        sa.Column("cap_usd", sa.Float(), nullable=True),
        sa.Column("round_usd", sa.Float(), nullable=True),
        sa.Column("trial_usd", sa.Float(), nullable=True),
        sa.Column("settings_hash", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("rounds >= 1", name=op.f("ck_lab_series_rounds_positive")),
        sa.ForeignKeyConstraint(
            ["protocol_id"],
            ["lab_protocols.id"],
            name=op.f("fk_lab_series_protocol_id_lab_protocols"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["study_id"],
            ["lab_studies.id"],
            name=op.f("fk_lab_series_study_id_lab_studies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lab_series")),
        sa.UniqueConstraint("study_id", "idempotency_key", name=op.f("uq_lab_series_study_id")),
    )
    op.create_index(op.f("ix_lab_series_study_id"), "lab_series", ["study_id"])
    is_open = sa.text("state IN ('running', 'stopping')")
    op.create_index(
        "uq_lab_series_open",
        "lab_series",
        ["study_id"],
        unique=True,
        sqlite_where=is_open,
        postgresql_where=is_open,
    )
    with op.batch_alter_table("lab_protocols") as batch_op:
        batch_op.add_column(sa.Column("source", sa.Text(), server_default="", nullable=False))
    with op.batch_alter_table("lab_stages") as batch_op:
        batch_op.add_column(sa.Column("series_id", sa.Uuid(), nullable=True))
        batch_op.add_column(sa.Column("round_no", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            op.f("fk_lab_stages_series_id_lab_series"),
            "lab_series",
            ["series_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index(op.f("ix_lab_stages_series_id"), ["series_id"])
        batch_op.create_unique_constraint(op.f("uq_lab_stages_series_id"), ["series_id", "round_no"])
    with op.batch_alter_table("lab_trials") as batch_op:
        batch_op.add_column(sa.Column("dataset", sa.String(length=80), server_default="", nullable=False))
        batch_op.add_column(sa.Column("stratum", sa.String(length=80), server_default="", nullable=False))
    with op.batch_alter_table("lab_results") as batch_op:
        batch_op.add_column(sa.Column("series_id", sa.Uuid(), nullable=True))
        batch_op.create_foreign_key(
            op.f("fk_lab_results_series_id_lab_series"),
            "lab_series",
            ["series_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.create_index(op.f("ix_lab_results_series_id"), ["series_id"])


def downgrade() -> None:
    with op.batch_alter_table("lab_results") as batch_op:
        batch_op.drop_index(op.f("ix_lab_results_series_id"))
        batch_op.drop_constraint(op.f("fk_lab_results_series_id_lab_series"), type_="foreignkey")
        batch_op.drop_column("series_id")
    with op.batch_alter_table("lab_trials") as batch_op:
        batch_op.drop_column("stratum")
        batch_op.drop_column("dataset")
    with op.batch_alter_table("lab_stages") as batch_op:
        batch_op.drop_constraint(op.f("uq_lab_stages_series_id"), type_="unique")
        batch_op.drop_index(op.f("ix_lab_stages_series_id"))
        batch_op.drop_constraint(op.f("fk_lab_stages_series_id_lab_series"), type_="foreignkey")
        batch_op.drop_column("round_no")
        batch_op.drop_column("series_id")
    with op.batch_alter_table("lab_protocols") as batch_op:
        batch_op.drop_column("source")
    op.drop_index("uq_lab_series_open", table_name="lab_series")
    op.drop_index(op.f("ix_lab_series_study_id"), table_name="lab_series")
    op.drop_table("lab_series")
