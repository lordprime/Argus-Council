"""the Lab's tables, and the triggers that keep a frozen protocol, its deviations and anchors as written

Revision ID: 0030
Revises: 0029
Create Date: 2027-01-01 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

# The same text as argus.research.guards, which creates it where the tables come from create_all.
FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION argus_lab_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' AND current_setting('argus.lab_erase', true) = 'account' THEN
    RETURN OLD;
  END IF;
  IF TG_TABLE_NAME = 'lab_protocols' THEN
    IF OLD.frozen_at IS NULL THEN
      IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
      RETURN NEW;
    END IF;
    RAISE EXCEPTION 'a frozen protocol cannot be changed or deleted; record a deviation'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'integrity_constraint_violation';
END $$
"""
DROP_FUNCTION_SQL = "DROP FUNCTION IF EXISTS argus_lab_immutable()"
GUARDED_TABLES = ("lab_protocols", "lab_deviations", "lab_anchors")


def trigger_sql(table: str) -> str:
    return (
        f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION argus_lab_immutable()"
    )


def upgrade() -> None:
    op.create_table(
        "lab_blobs",
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("sha256", name=op.f("pk_lab_blobs")),
    )
    op.create_table(
        "lab_datasets",
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("revision", sa.String(length=100), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=500), nullable=False),
        sa.Column("licence", sa.Text(), nullable=False),
        sa.Column("gated", sa.Boolean(), nullable=False),
        sa.Column("item_count", sa.Integer(), nullable=False),
        sa.Column("excluded", _JSON, nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lab_datasets")),
        sa.UniqueConstraint("name", "revision", name=op.f("uq_lab_datasets_name")),
    )
    op.create_table(
        "lab_workers",
        sa.Column("worker_id", sa.String(length=100), nullable=False),
        sa.Column("slots", sa.Integer(), nullable=False),
        sa.Column("busy", sa.Integer(), nullable=False),
        sa.Column("commit", sa.String(length=64), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("worker_id", name=op.f("pk_lab_workers")),
    )
    op.create_table(
        "lab_items",
        sa.Column("dataset_id", sa.Uuid(), nullable=False),
        sa.Column("item_key", sa.String(length=200), nullable=False),
        sa.Column("stratum", sa.String(length=80), nullable=False),
        sa.Column("input", _JSON, nullable=False),
        sa.Column("truth", _JSON, nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["lab_datasets.id"],
            name=op.f("fk_lab_items_dataset_id_lab_datasets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lab_items")),
        sa.UniqueConstraint("dataset_id", "item_key", name=op.f("uq_lab_items_dataset_id")),
    )
    op.create_table(
        "lab_studies",
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("pack", sa.String(length=80), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("cap_usd", sa.Float(), nullable=True),
        sa.Column("spent_usd", sa.Float(), nullable=False),
        sa.Column("reserved_usd", sa.Float(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["users.id"], name=op.f("fk_lab_studies_owner_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lab_studies")),
        sa.UniqueConstraint("owner_id", "key", name=op.f("uq_lab_studies_owner_id")),
    )
    op.create_table(
        "lab_checks",
        sa.Column("study_id", sa.Uuid(), nullable=True),
        sa.Column("check_id", sa.String(length=8), nullable=False),
        sa.Column("commit", sa.String(length=64), nullable=False),
        sa.Column("settings_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("evidence", _JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["study_id"],
            ["lab_studies.id"],
            name=op.f("fk_lab_checks_study_id_lab_studies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lab_checks")),
    )
    op.create_index(
        "ix_lab_checks_lookup", "lab_checks", ["check_id", "commit", "settings_hash"], unique=False
    )
    op.create_index(op.f("ix_lab_checks_study_id"), "lab_checks", ["study_id"], unique=False)
    op.create_table(
        "lab_protocols",
        sa.Column("study_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("manifest", _JSON, nullable=False),
        sa.Column("canonical", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("commit", sa.String(length=64), nullable=False),
        sa.Column("image_digest", sa.String(length=100), nullable=True),
        sa.Column("deps_hash", sa.String(length=64), nullable=True),
        sa.Column("prompt_hashes", _JSON, nullable=False),
        sa.Column("anchor", sa.String(length=500), nullable=True),
        sa.Column("frozen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["study_id"],
            ["lab_studies.id"],
            name=op.f("fk_lab_protocols_study_id_lab_studies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lab_protocols")),
        sa.UniqueConstraint("study_id", "version", name=op.f("uq_lab_protocols_study_id")),
    )
    op.create_table(
        "lab_anchors",
        sa.Column("study_id", sa.Uuid(), nullable=False),
        sa.Column("protocol_id", sa.Uuid(), nullable=True),
        sa.Column("stage", sa.String(length=24), nullable=False),
        sa.Column("head_hash", sa.String(length=64), nullable=False),
        sa.Column("location", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["protocol_id"],
            ["lab_protocols.id"],
            name=op.f("fk_lab_anchors_protocol_id_lab_protocols"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["study_id"],
            ["lab_studies.id"],
            name=op.f("fk_lab_anchors_study_id_lab_studies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lab_anchors")),
    )
    op.create_index(op.f("ix_lab_anchors_study_id"), "lab_anchors", ["study_id"], unique=False)
    op.create_table(
        "lab_deviations",
        sa.Column("protocol_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("change", _JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["protocol_id"],
            ["lab_protocols.id"],
            name=op.f("fk_lab_deviations_protocol_id_lab_protocols"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lab_deviations")),
    )
    op.create_index(op.f("ix_lab_deviations_protocol_id"), "lab_deviations", ["protocol_id"], unique=False)
    op.create_table(
        "lab_results",
        sa.Column("study_id", sa.Uuid(), nullable=False),
        sa.Column("protocol_id", sa.Uuid(), nullable=False),
        sa.Column("stage", sa.String(length=24), nullable=False),
        sa.Column("repeat", sa.Integer(), nullable=False),
        sa.Column("data_class", sa.String(length=16), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("contrast", sa.String(length=80), nullable=False),
        sa.Column("label", sa.String(length=300), nullable=False),
        sa.Column("model_key", sa.String(length=270), nullable=False),
        sa.Column("estimate", sa.Float(), nullable=True),
        sa.Column("ci_low", sa.Float(), nullable=True),
        sa.Column("ci_high", sa.Float(), nullable=True),
        sa.Column("p_value", sa.Float(), nullable=True),
        sa.Column("p_adjusted", sa.Float(), nullable=True),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("detail", _JSON, nullable=False),
        sa.Column("query", _JSON, nullable=False),
        sa.Column("trial_set_hash", sa.String(length=64), nullable=False),
        sa.Column("code_version", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "data_class IN ('scripted', 'pilot', 'confirmatory', 'replication')",
            name=op.f("ck_lab_results_data_class_known"),
        ),
        sa.ForeignKeyConstraint(
            ["protocol_id"],
            ["lab_protocols.id"],
            name=op.f("fk_lab_results_protocol_id_lab_protocols"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["study_id"],
            ["lab_studies.id"],
            name=op.f("fk_lab_results_study_id_lab_studies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lab_results")),
    )
    op.create_index(op.f("ix_lab_results_study_id"), "lab_results", ["study_id"], unique=False)
    op.create_table(
        "lab_stages",
        sa.Column("study_id", sa.Uuid(), nullable=False),
        sa.Column("protocol_id", sa.Uuid(), nullable=False),
        sa.Column("stage", sa.String(length=24), nullable=False),
        sa.Column("repeat", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("data_class", sa.String(length=16), nullable=False),
        sa.Column("planned", sa.Integer(), nullable=False),
        sa.Column("units", sa.Integer(), nullable=False),
        sa.Column("cap_usd", sa.Float(), nullable=True),
        sa.Column("trial_cap_usd", sa.Float(), nullable=False),
        sa.Column("spent_usd", sa.Float(), nullable=False),
        sa.Column("reserved_usd", sa.Float(), nullable=False),
        sa.Column("commit", sa.String(length=64), nullable=False),
        sa.Column("settings_hash", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=True),
        sa.Column("unblinded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "(stage = 'scripted') = (data_class = 'scripted')",
            name=op.f("ck_lab_stages_scripted_is_scripted"),
        ),
        sa.CheckConstraint(
            "data_class IN ('scripted', 'pilot', 'confirmatory', 'replication')",
            name=op.f("ck_lab_stages_data_class_known"),
        ),
        sa.ForeignKeyConstraint(
            ["protocol_id"],
            ["lab_protocols.id"],
            name=op.f("fk_lab_stages_protocol_id_lab_protocols"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["study_id"],
            ["lab_studies.id"],
            name=op.f("fk_lab_stages_study_id_lab_studies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lab_stages")),
        sa.UniqueConstraint(
            "study_id", "protocol_id", "stage", "repeat", name=op.f("uq_lab_stages_study_id")
        ),
    )
    op.create_table(
        "lab_trials",
        sa.Column("study_id", sa.Uuid(), nullable=False),
        sa.Column("protocol_id", sa.Uuid(), nullable=False),
        sa.Column("stage_id", sa.Uuid(), nullable=False),
        sa.Column("unit", sa.String(length=200), nullable=False),
        sa.Column("world", sa.String(length=80), nullable=False),
        sa.Column("arm", sa.String(length=80), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=200), nullable=False),
        sa.Column("model_key", sa.String(length=270), nullable=False),
        sa.Column("replicate", sa.Integer(), nullable=False),
        sa.Column("seed", sa.BigInteger(), nullable=False),
        sa.Column("data_seed", sa.BigInteger(), nullable=False),
        sa.Column("order_index", sa.Integer(), nullable=False),
        sa.Column("data_class", sa.String(length=16), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("failure", sa.String(length=40), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(length=100), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reserved_usd", sa.Float(), nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=False),
        sa.Column("usage", _JSON, nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("output_sha256", sa.String(length=64), nullable=True),
        sa.Column("row_hash", sa.String(length=64), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "(provider IN ('scripted', 'mock')) = (data_class = 'scripted')",
            name=op.f("ck_lab_trials_scripted_is_scripted"),
        ),
        sa.CheckConstraint(
            "data_class IN ('scripted', 'pilot', 'confirmatory', 'replication')",
            name=op.f("ck_lab_trials_data_class_known"),
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'leased', 'done', 'void')", name=op.f("ck_lab_trials_state_known")
        ),
        sa.ForeignKeyConstraint(
            ["protocol_id"],
            ["lab_protocols.id"],
            name=op.f("fk_lab_trials_protocol_id_lab_protocols"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["runs.id"], name=op.f("fk_lab_trials_run_id_runs"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["stage_id"],
            ["lab_stages.id"],
            name=op.f("fk_lab_trials_stage_id_lab_stages"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["study_id"],
            ["lab_studies.id"],
            name=op.f("fk_lab_trials_study_id_lab_studies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lab_trials")),
        sa.UniqueConstraint(
            "study_id",
            "protocol_id",
            "unit",
            "arm",
            "model_key",
            "replicate",
            name=op.f("uq_lab_trials_study_id"),
        ),
    )
    op.create_index(op.f("ix_lab_trials_run_id"), "lab_trials", ["run_id"], unique=False)
    op.create_index(
        "ix_lab_trials_stage_state_order", "lab_trials", ["stage_id", "state", "order_index"], unique=False
    )
    op.create_table(
        "lab_attempts",
        sa.Column("trial_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.String(length=100), nullable=False),
        sa.Column("commit", sa.String(length=64), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("category", sa.String(length=40), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("cost_usd", sa.Float(), nullable=False),
        sa.Column("usage", _JSON, nullable=False),
        sa.Column("served_models", _JSON, nullable=False),
        sa.Column("detail", _JSON, nullable=False),
        sa.Column("output_sha256", sa.String(length=64), nullable=True),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"], ["runs.id"], name=op.f("fk_lab_attempts_run_id_runs"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["trial_id"],
            ["lab_trials.id"],
            name=op.f("fk_lab_attempts_trial_id_lab_trials"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lab_attempts")),
        sa.UniqueConstraint("trial_id", "number", name=op.f("uq_lab_attempts_trial_id")),
    )
    op.create_index(op.f("ix_lab_attempts_run_id"), "lab_attempts", ["run_id"], unique=False)
    op.create_table(
        "lab_branches",
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("trial_id", sa.Uuid(), nullable=True),
        sa.Column("member_id", sa.String(length=80), nullable=False),
        sa.Column("step_id", sa.String(length=80), nullable=True),
        sa.Column("iteration", sa.Integer(), nullable=False),
        sa.Column("messages_sha256", sa.String(length=64), nullable=False),
        sa.Column("thought", _JSON, nullable=False),
        sa.Column("verdict", _JSON, nullable=False),
        sa.Column("files", _JSON, nullable=False),
        sa.Column("state", _JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"], ["runs.id"], name=op.f("fk_lab_branches_run_id_runs"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["trial_id"],
            ["lab_trials.id"],
            name=op.f("fk_lab_branches_trial_id_lab_trials"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lab_branches")),
    )
    op.create_index(op.f("ix_lab_branches_run_id"), "lab_branches", ["run_id"], unique=False)
    op.create_index(op.f("ix_lab_branches_trial_id"), "lab_branches", ["trial_id"], unique=False)
    op.create_table(
        "lab_scores",
        sa.Column("trial_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("metric", sa.String(length=80), nullable=False),
        sa.Column("value", sa.Float(), nullable=True),
        sa.Column("oracle", sa.String(length=80), nullable=False),
        sa.Column("oracle_version", sa.String(length=24), nullable=False),
        sa.Column("detail", _JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["attempt_id"],
            ["lab_attempts.id"],
            name=op.f("fk_lab_scores_attempt_id_lab_attempts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["trial_id"],
            ["lab_trials.id"],
            name=op.f("fk_lab_scores_trial_id_lab_trials"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lab_scores")),
        sa.UniqueConstraint(
            "attempt_id", "metric", "oracle", "oracle_version", name=op.f("uq_lab_scores_attempt_id")
        ),
    )
    op.create_index(op.f("ix_lab_scores_trial_id"), "lab_scores", ["trial_id"], unique=False)
    if op.get_bind().dialect.name == "postgresql":
        op.execute(FUNCTION_SQL)
        for table in GUARDED_TABLES:
            op.execute(trigger_sql(table))


def downgrade() -> None:
    op.drop_index(op.f("ix_lab_scores_trial_id"), table_name="lab_scores")
    op.drop_table("lab_scores")
    op.drop_index(op.f("ix_lab_branches_trial_id"), table_name="lab_branches")
    op.drop_index(op.f("ix_lab_branches_run_id"), table_name="lab_branches")
    op.drop_table("lab_branches")
    op.drop_index(op.f("ix_lab_attempts_run_id"), table_name="lab_attempts")
    op.drop_table("lab_attempts")
    op.drop_index("ix_lab_trials_stage_state_order", table_name="lab_trials")
    op.drop_index(op.f("ix_lab_trials_run_id"), table_name="lab_trials")
    op.drop_table("lab_trials")
    op.drop_table("lab_stages")
    op.drop_index(op.f("ix_lab_results_study_id"), table_name="lab_results")
    op.drop_table("lab_results")
    op.drop_index(op.f("ix_lab_deviations_protocol_id"), table_name="lab_deviations")
    op.drop_table("lab_deviations")
    op.drop_index(op.f("ix_lab_anchors_study_id"), table_name="lab_anchors")
    op.drop_table("lab_anchors")
    op.drop_table("lab_protocols")
    op.drop_index(op.f("ix_lab_checks_study_id"), table_name="lab_checks")
    op.drop_index("ix_lab_checks_lookup", table_name="lab_checks")
    op.drop_table("lab_checks")
    op.drop_table("lab_studies")
    op.drop_table("lab_items")
    op.drop_table("lab_workers")
    op.drop_table("lab_datasets")
    op.drop_table("lab_blobs")
    if op.get_bind().dialect.name == "postgresql":
        op.execute(DROP_FUNCTION_SQL)
