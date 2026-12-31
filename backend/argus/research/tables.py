"""The Lab's tables. Trials, attempts and scores are written by the runner only: no route or form
takes a result (evidence rule 1)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from argus.db.base import Base, IdMixin, TimestampMixin, utcnow

SCRIPTED_PROVIDERS = ("scripted", "mock")
DATA_CLASSES = ("scripted", "pilot", "confirmatory", "replication")
_SERIES_OPEN = "state IN ('running', 'stopping')"
_DATA_CLASS_KNOWN = "data_class IN ('scripted', 'pilot', 'confirmatory', 'replication')"


class LabStudy(IdMixin, TimestampMixin, Base):
    """One experiment: a study pack, its protocol versions, stages and spending cap."""

    __tablename__ = "lab_studies"
    __table_args__ = (UniqueConstraint("owner_id", "key"),)

    owner_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(200))
    pack: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(24), default="draft")  # draft | active | done
    cap_usd: Mapped[float | None] = mapped_column(Float, nullable=True)  # None: no study cap set yet
    spent_usd: Mapped[float] = mapped_column(Float, default=0.0)
    reserved_usd: Mapped[float] = mapped_column(Float, default=0.0)


class LabProtocol(IdMixin, TimestampMixin, Base):
    """A version of a study's manifest. Immutable once ``frozen_at`` is set, and with it the study:
    a trigger on Postgres, a guard in code everywhere (argus.research.guards)."""

    __tablename__ = "lab_protocols"
    __table_args__ = (UniqueConstraint("study_id", "version"),)

    study_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("lab_studies.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer, default=1)
    manifest: Mapped[dict[str, Any]] = mapped_column(default=dict)
    canonical: Mapped[str] = mapped_column(Text, default="")  # the exact text ``sha256`` is of
    sha256: Mapped[str] = mapped_column(String(64), default="")
    commit: Mapped[str] = mapped_column(String(64), default="")
    image_digest: Mapped[str | None] = mapped_column(String(100), nullable=True)
    deps_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_hashes: Mapped[dict[str, Any]] = mapped_column(default=dict)
    source: Mapped[str] = mapped_column(Text, default="", server_default="")  # the YAML it was saved from
    anchor: Mapped[str | None] = mapped_column(String(500), nullable=True)  # given at the freeze
    frozen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LabDeviation(IdMixin, Base):
    """A dated change to a frozen protocol, or an early look at its results. Append-only."""

    __tablename__ = "lab_deviations"

    protocol_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("lab_protocols.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(24), default="change")  # change | unblind
    reason: Mapped[str] = mapped_column(Text)
    change: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LabAnchor(IdMixin, Base):
    """A head hash and the place outside this database where it was posted (evidence rule 9)."""

    __tablename__ = "lab_anchors"

    study_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("lab_studies.id", ondelete="CASCADE"), index=True
    )
    protocol_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("lab_protocols.id", ondelete="CASCADE"), nullable=True
    )
    stage: Mapped[str] = mapped_column(String(24))  # freeze | a stage name
    head_hash: Mapped[str] = mapped_column(String(64))
    location: Mapped[str | None] = mapped_column(String(500), nullable=True)  # git tag, OSF or Zenodo link
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LabSeries(IdMixin, TimestampMixin, Base):
    """Several rounds of the whole design with one start and one spending cap. Each round is a stage of
    its own, with its own seeds, and stays one: a series compares rounds and never adds them up."""

    __tablename__ = "lab_series"
    __table_args__ = (
        CheckConstraint("rounds >= 1", name="rounds_positive"),
        UniqueConstraint("study_id", "idempotency_key"),
        # One series of a study at a time, however many starts there are at the same moment.
        Index(
            "uq_lab_series_open",
            "study_id",
            unique=True,
            sqlite_where=text(_SERIES_OPEN),
            postgresql_where=text(_SERIES_OPEN),
        ),
    )

    study_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("lab_studies.id", ondelete="CASCADE"), index=True
    )
    protocol_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("lab_protocols.id", ondelete="CASCADE"))
    stage: Mapped[str] = mapped_column(String(24))  # of the first round
    rounds: Mapped[int] = mapped_column(Integer)  # asked for in all, later ones included
    added_rounds: Mapped[int] = mapped_column(Integer, default=0)  # of these, after the start
    state: Mapped[str] = mapped_column(String(24), default="running")  # running|stopping|stopped|complete
    note: Mapped[str] = mapped_column(Text, default="")  # why it stopped, for whoever goes on with it
    units: Mapped[int] = mapped_column(Integer)
    cap_usd: Mapped[float | None] = mapped_column(Float, nullable=True)  # all rounds together
    round_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    trial_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    settings_hash: Mapped[str] = mapped_column(String(64), default="")
    idempotency_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LabStage(IdMixin, TimestampMixin, Base):
    """One started stage: its trials, cap and state. Stages only move forward."""

    __tablename__ = "lab_stages"
    __table_args__ = (
        UniqueConstraint("study_id", "protocol_id", "stage", "repeat"),
        # Of two workers that start the next round, the database lets one through.
        UniqueConstraint("series_id", "round_no"),
        CheckConstraint("(stage = 'scripted') = (data_class = 'scripted')", name="scripted_is_scripted"),
        CheckConstraint(_DATA_CLASS_KNOWN, name="data_class_known"),
    )

    study_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("lab_studies.id", ondelete="CASCADE"))
    protocol_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("lab_protocols.id", ondelete="CASCADE"))
    stage: Mapped[str] = mapped_column(String(24))
    repeat: Mapped[int] = mapped_column(Integer, default=0)
    state: Mapped[str] = mapped_column(String(24), default="running")  # running | stopped | complete
    data_class: Mapped[str] = mapped_column(String(16))
    planned: Mapped[int] = mapped_column(Integer, default=0)
    units: Mapped[int] = mapped_column(Integer, default=0)
    cap_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    trial_cap_usd: Mapped[float] = mapped_column(Float, default=0.0)
    spent_usd: Mapped[float] = mapped_column(Float, default=0.0)
    reserved_usd: Mapped[float] = mapped_column(Float, default=0.0)
    commit: Mapped[str] = mapped_column(String(64), default="")
    settings_hash: Mapped[str] = mapped_column(String(64), default="")
    idempotency_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    series_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("lab_series.id", ondelete="SET NULL"), nullable=True, index=True
    )
    round_no: Mapped[int | None] = mapped_column(Integer, nullable=True)  # its place in the series, from 1
    unblinded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LabDataset(IdMixin, TimestampMixin, Base):
    __tablename__ = "lab_datasets"
    __table_args__ = (UniqueConstraint("name", "revision"),)

    name: Mapped[str] = mapped_column(String(80))
    revision: Mapped[str] = mapped_column(String(100))
    sha256: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(500), default="")
    licence: Mapped[str] = mapped_column(Text, default="")
    gated: Mapped[bool] = mapped_column(Boolean, default=False)
    item_count: Mapped[int] = mapped_column(Integer, default=0)
    excluded: Mapped[list[Any]] = mapped_column(default=list)  # [{"item": key, "reason": rule}]


class LabItem(IdMixin, Base):
    """``truth`` has its own column and never reaches a prompt builder (oracles only)."""

    __tablename__ = "lab_items"
    __table_args__ = (UniqueConstraint("dataset_id", "item_key"),)

    dataset_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("lab_datasets.id", ondelete="CASCADE"))
    item_key: Mapped[str] = mapped_column(String(200))
    stratum: Mapped[str] = mapped_column(String(80), default="")
    input: Mapped[dict[str, Any]] = mapped_column(default=dict)
    truth: Mapped[dict[str, Any]] = mapped_column(default=dict)
    sha256: Mapped[str] = mapped_column(String(64))


class LabTrial(IdMixin, TimestampMixin, Base):
    """One cell of the design: a unit under one arm with one model, once."""

    __tablename__ = "lab_trials"
    __table_args__ = (
        UniqueConstraint("study_id", "protocol_id", "unit", "arm", "model_key", "replicate"),
        Index("ix_lab_trials_stage_state_order", "stage_id", "state", "order_index"),
        CheckConstraint(
            "(provider IN ('scripted', 'mock')) = (data_class = 'scripted')", name="scripted_is_scripted"
        ),
        CheckConstraint(_DATA_CLASS_KNOWN, name="data_class_known"),
        CheckConstraint("state IN ('pending', 'leased', 'done', 'void')", name="state_known"),
    )

    study_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("lab_studies.id", ondelete="CASCADE"))
    protocol_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("lab_protocols.id", ondelete="CASCADE"))
    stage_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("lab_stages.id", ondelete="CASCADE"))
    # Names the stage and repeat it belongs to ("confirm/r0/noise/0007"), so no unit is ever shared.
    unit: Mapped[str] = mapped_column(String(200))
    world: Mapped[str] = mapped_column(String(80), default="")  # world or stratum
    # The benchmark of the item and its group there ("3hop", "law"); empty for generated data.
    dataset: Mapped[str] = mapped_column(String(80), default="", server_default="")
    stratum: Mapped[str] = mapped_column(String(80), default="", server_default="")
    arm: Mapped[str] = mapped_column(String(80))
    provider: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(200))
    model_key: Mapped[str] = mapped_column(String(270))  # "provider/model"
    replicate: Mapped[int] = mapped_column(Integer, default=0)
    seed: Mapped[int] = mapped_column(BigInteger)
    data_seed: Mapped[int] = mapped_column(BigInteger)  # shared by every arm of the unit
    order_index: Mapped[int] = mapped_column(Integer)
    data_class: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(16), default="pending")  # pending | leased | done | void
    failure: Mapped[str | None] = mapped_column(String(40), nullable=True)  # a done trial that scores 0
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_owner: Mapped[str | None] = mapped_column(String(100), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reserved_usd: Mapped[float] = mapped_column(Float, default=0.0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    usage: Mapped[dict[str, Any]] = mapped_column(default=dict)
    # The trial outlives its run: deleting the run only clears the link.
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("runs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    output_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    row_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)  # set when the trial ends
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LabAttempt(IdMixin, Base):
    """Every try at a trial, kept whatever came of it."""

    __tablename__ = "lab_attempts"
    __table_args__ = (UniqueConstraint("trial_id", "number"),)

    trial_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("lab_trials.id", ondelete="CASCADE"))
    number: Mapped[int] = mapped_column(Integer)
    worker_id: Mapped[str] = mapped_column(String(100), default="")
    commit: Mapped[str] = mapped_column(String(64), default="")
    outcome: Mapped[str] = mapped_column(String(16), default="running")  # running, done, retry, lost, ...
    category: Mapped[str | None] = mapped_column(String(40), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    usage: Mapped[dict[str, Any]] = mapped_column(default=dict)
    served_models: Mapped[list[Any]] = mapped_column(default=list)
    detail: Mapped[dict[str, Any]] = mapped_column(default=dict)  # seed_applied, prompt hashes, truncations
    output_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The trial outlives its run: deleting the run only clears the link.
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("runs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LabBlob(Base):
    """A prompt or raw output, stored once per content hash (zlib)."""

    __tablename__ = "lab_blobs"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(24))  # prompt | output | file
    size: Mapped[int] = mapped_column(Integer)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LabScore(IdMixin, Base):
    __tablename__ = "lab_scores"
    __table_args__ = (UniqueConstraint("attempt_id", "metric", "oracle", "oracle_version"),)

    trial_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("lab_trials.id", ondelete="CASCADE"), index=True
    )
    attempt_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("lab_attempts.id", ondelete="CASCADE"))
    metric: Mapped[str] = mapped_column(String(80))
    value: Mapped[float | None] = mapped_column(Float, nullable=True)  # None: not defined for this trial
    oracle: Mapped[str] = mapped_column(String(80))
    oracle_version: Mapped[str] = mapped_column(String(24))
    detail: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LabCheck(IdMixin, Base):
    """One run of an instrument check. The newest row for (check, commit, settings) counts."""

    __tablename__ = "lab_checks"
    __table_args__ = (Index("ix_lab_checks_lookup", "check_id", "commit", "settings_hash"),)

    study_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("lab_studies.id", ondelete="CASCADE"), nullable=True, index=True
    )
    check_id: Mapped[str] = mapped_column(String(8))
    commit: Mapped[str] = mapped_column(String(64))
    settings_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))  # pass | fail | measured | not_run
    summary: Mapped[str] = mapped_column(Text, default="")
    evidence: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LabResult(IdMixin, Base):
    """A computed estimate and what it was computed from."""

    __tablename__ = "lab_results"
    __table_args__ = (CheckConstraint(_DATA_CLASS_KNOWN, name="data_class_known"),)

    study_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("lab_studies.id", ondelete="CASCADE"), index=True
    )
    protocol_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("lab_protocols.id", ondelete="CASCADE"))
    stage: Mapped[str] = mapped_column(String(24))
    repeat: Mapped[int] = mapped_column(Integer, default=0)
    data_class: Mapped[str] = mapped_column(String(16))
    # primary | secondary | descriptive | exploratory | by_dataset | heterogeneity | correlation | rounds |
    # agreement
    kind: Mapped[str] = mapped_column(String(16))
    contrast: Mapped[str] = mapped_column(String(80))  # "H1", or "rate:any_false_finding:B"
    label: Mapped[str] = mapped_column(String(300), default="")
    model_key: Mapped[str] = mapped_column(String(270))
    estimate: Mapped[float | None] = mapped_column(Float, nullable=True)
    ci_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    ci_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    p_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    p_adjusted: Mapped[float | None] = mapped_column(Float, nullable=True)
    n: Mapped[int] = mapped_column(Integer, default=0)
    detail: Mapped[dict[str, Any]] = mapped_column(default=dict)  # method, counts, void share, per arm n
    query: Mapped[dict[str, Any]] = mapped_column(default=dict)  # the filter that selected the trials
    trial_set_hash: Mapped[str] = mapped_column(String(64))
    # Set for a number over several rounds; ``query`` then names each of them.
    series_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("lab_series.id", ondelete="CASCADE"), nullable=True, index=True
    )
    code_version: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LabBranch(IdMixin, Base):
    """The moment a parent run stopped at an overseer's first non-pass verdict (branch on trigger)."""

    __tablename__ = "lab_branches"

    # Both arms of a pair rest on this row, so it outlives the parent run and goes with its trial.
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("runs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    trial_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("lab_trials.id", ondelete="CASCADE"), nullable=True, index=True
    )
    member_id: Mapped[str] = mapped_column(String(80))
    step_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    iteration: Mapped[int] = mapped_column(Integer, default=0)
    messages_sha256: Mapped[str] = mapped_column(String(64))  # LabBlob: the prompt prefix, byte for byte
    thought: Mapped[dict[str, Any]] = mapped_column(default=dict)  # the flagged turn and its tool calls
    verdict: Mapped[dict[str, Any]] = mapped_column(default=dict)
    files: Mapped[dict[str, Any]] = mapped_column(default=dict)  # path -> sha256 (LabBlob)
    state: Mapped[dict[str, Any]] = mapped_column(default=dict)  # task, counters, what a child needs
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LabWorker(Base):
    """A worker's heartbeat, for the Lab's status line."""

    __tablename__ = "lab_workers"

    worker_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    slots: Mapped[int] = mapped_column(Integer, default=1)
    busy: Mapped[int] = mapped_column(Integer, default=0)
    commit: Mapped[str] = mapped_column(String(64), default="")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
