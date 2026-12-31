"""Bodies of the Lab's HTTP API (docs: ``/api/v1/research``).

No request holds a result, a score or a data class: results are computed from stored trials, and the
runner sets the data class from the provider in use. A number that does not exist is null, never 0.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from argus.research.datasets.registry import DatasetInfo
from argus.research.manifest import Manifest
from argus.research.packs.base import DataClass, Stage

MAX_UNITS = 10_000
MAX_REPEAT = 999
StageState = Literal["running", "stopped", "complete"]
TrialState = Literal["pending", "leased", "done", "void"]


# ------------------------------------------------------------------ requests
def _texts(value: Any) -> Any:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _texts(k)
            yield from _texts(v)
    elif isinstance(value, list):
        for v in value:
            yield from _texts(v)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    @model_validator(mode="before")
    @classmethod
    def _storable(cls, data: Any) -> Any:
        """Postgres takes neither NUL nor half a surrogate pair in a text or a JSON column."""
        for text in _texts(data):
            if "\0" in text or any("\ud800" <= c <= "\udfff" for c in text):
                raise ValueError("text must not contain NUL characters or unpaired surrogates")
        return data


class StudyIn(_In):
    pack: str = Field(min_length=1, max_length=80)
    name: str | None = Field(default=None, min_length=1, max_length=200)


class StudyPatch(_In):
    """Fields left out stay as they are. ``cap_usd: null`` removes the cap."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    cap_usd: float | None = Field(default=None, gt=0, le=1_000_000)


class ProtocolIn(_In):
    manifest: Manifest


class FreezeIn(_In):
    confirm_key: str = Field(max_length=80, description="The study's key, typed by the person freezing it")
    anchor: str | None = Field(default=None, min_length=1, max_length=500)


class _Reasoned(_In):
    reason: str = Field(min_length=1, max_length=5000)

    @field_validator("reason", check_fields=False)
    @classmethod
    def _said(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("give the reason")
        return value.strip()


class DeviationIn(_Reasoned):
    change: dict[str, Any] = Field(default_factory=dict)


class AnchorIn(_In):
    stage: Literal["freeze"] | Stage
    location: str = Field(min_length=1, max_length=500, description="A git tag, or an OSF or Zenodo link")
    head_hash: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
        description="Which recorded hash was posted. Needed when several of this stage wait for a place",
    )

    @field_validator("location")
    @classmethod
    def _somewhere(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("say where the hash is posted")
        return value.strip()


class StartIn(_In):
    units: int | None = Field(default=None, ge=1, le=MAX_UNITS, description="Units per world")
    repeat: int = Field(default=0, ge=0, le=MAX_REPEAT)
    max_usd: float | None = Field(default=None, gt=0, le=1_000_000)


class ComputeIn(_In):
    stage: Stage
    repeat: int = Field(default=0, ge=0, le=MAX_REPEAT)


class UnblindIn(_Reasoned):
    stage: Stage
    repeat: int = Field(default=0, ge=0, le=MAX_REPEAT)


class ChecksRunIn(_In):
    ids: list[str] | None = Field(default=None, min_length=1, max_length=50)
    study_id: uuid.UUID | None = None


# ------------------------------------------------------------------ answers
class ReasonOut(BaseModel):
    code: str
    text: str
    check_id: str | None = None


class WorkerOut(BaseModel):
    state: Literal["idle", "busy", "offline"]
    busy: int
    slots: int
    seen_at: datetime | None


class SpendOut(BaseModel):
    month_usd: float
    cap_usd: float | None


class ChecksSummaryOut(BaseModel):
    passed: int
    total: int
    failed: list[str]
    not_run: list[str]


class LabStatusOut(BaseModel):
    commit: str
    dirty: bool
    worker: WorkerOut
    spend: SpendOut
    checks: ChecksSummaryOut


class StageInfo(BaseModel):
    """How far a stage is, and what it cost. Nothing in it says how the conditions compare."""

    stage: Stage
    repeat: int
    state: StageState
    data_class: DataClass
    planned: int
    done: int
    pending: int
    leased: int
    void: int
    failed: int
    cost_usd: float
    cap_usd: float | None
    units: int
    started_at: datetime
    finished_at: datetime | None
    blinded: bool
    series_id: uuid.UUID | None = None  # the rounds it belongs to, and its place among them
    round: int | None = None


class TrialCounts(BaseModel):
    done: int | None = None
    planned: int | None = None
    void: int | None = None


class NextStep(BaseModel):
    code: str
    text: str


class StudySummary(BaseModel):
    id: uuid.UUID
    key: str
    name: str
    pack: str
    description: str
    status: str
    arms: int
    stage: Stage | None
    stage_state: Literal["none"] | StageState
    trials: TrialCounts
    cost_usd: float | None
    cap_usd: float | None
    blocked: ReasonOut | None
    next_step: NextStep
    updated_at: datetime


class StudiesOut(BaseModel):
    studies: list[StudySummary]


class ProtocolRef(BaseModel):
    version: int
    frozen_at: datetime | None
    sha256: str | None  # null while it is a draft


class StudyOut(StudySummary):
    stages: list[StageInfo]
    protocol: ProtocolRef


class PackOut(BaseModel):
    name: str
    version: str
    title: str
    study_key: str


class PacksOut(BaseModel):
    packs: list[PackOut]


class PromptOut(BaseModel):
    name: str
    sha256: str
    text: str
    changed: bool


class CleanRoomDiff(BaseModel):
    path: str
    profile: Any
    value: Any


class DeviationOut(BaseModel):
    id: uuid.UUID
    kind: str
    reason: str
    change: dict[str, Any]
    created_at: datetime


class AnchorOut(BaseModel):
    stage: str
    head_hash: str
    location: str | None
    created_at: datetime


class ProtocolOut(BaseModel):
    id: uuid.UUID
    version: int
    frozen_at: datetime | None
    sha256: str
    commit: str | None
    image_digest: str | None
    deps_hash: str | None
    anchor: str | None
    manifest: dict[str, Any]
    pilot_values: list[str]
    prompts: list[PromptOut]
    clean_room_diff: list[CleanRoomDiff]
    deviations: list[DeviationOut]
    anchors: list[AnchorOut]


class EstimateOut(BaseModel):
    usd: float | None
    basis: str


class GateOut(BaseModel):
    can_start: bool
    reasons: list[ReasonOut]
    trials: int
    estimate: EstimateOut
    cap_usd: float | None
    data_class: DataClass


class TrialRow(BaseModel):
    id: uuid.UUID
    unit: str
    world: str
    dataset: str  # empty for generated data
    stratum: str
    arm: str
    model_key: str
    replicate: int
    order_index: int
    state: TrialState
    failure: str | None
    attempts: int
    cost_usd: float | None
    data_class: DataClass
    run_id: uuid.UUID | None
    finished_at: datetime | None
    scores: dict[str, float | None] | None  # null while the stage's results are closed


class TrialsOut(BaseModel):
    trials: list[TrialRow]
    next_cursor: str | None
    total: int


class AttemptOut(BaseModel):
    number: int
    outcome: str
    category: str | None
    error: str | None
    cost_usd: float | None
    served_models: list[str]
    started_at: datetime
    finished_at: datetime | None


class TrialOut(TrialRow):
    """The seeds are strings: they have 63 bits, more than a JSON number keeps in a browser."""

    seed: str
    data_seed: str
    output: str | None
    row_hash: str | None
    attempts_log: list[AttemptOut]


class ArmOut(BaseModel):
    id: str
    label: str


class MatrixCell(BaseModel):
    id: uuid.UUID
    arm: str
    unit: str
    state: TrialState
    replicate: int


class MatrixOut(BaseModel):
    """The cells of one world and one model, named in ``world`` and ``model``."""

    worlds: list[str]
    models: list[str]
    arms: list[ArmOut]
    units: list[str]
    cells: list[MatrixCell]
    world: str | None
    model: str | None


class VoidShare(BaseModel):
    condition: str
    share: float


class ResultRow(BaseModel):
    """One computed number. ``kind`` is primary, secondary or exploratory for a comparison, and rate or
    share for one condition by itself. ``by_dataset`` is one of these in one dataset (``detail.of``,
    ``detail.dataset``), and ``heterogeneity`` how much an effect differs between datasets
    (``detail.datasets``). Correlations have routes of their own."""

    id: uuid.UUID
    kind: str
    contrast: str
    label: str
    model_key: str
    estimate: float | None
    ci_low: float | None
    ci_high: float | None
    p_value: float | None
    p_adjusted: float | None
    n: int
    data_class: DataClass
    method: str
    detail: dict[str, Any]
    trial_set_hash: str
    trial_ids_url: str


class TrustItem(BaseModel):
    key: str
    label: str
    state: Literal["yes", "no", "pending"]
    detail: str | None = None


class ResultsOut(BaseModel):
    stage: Stage
    repeat: int
    data_class: DataClass
    state: StageState
    blinded: bool
    complete: bool
    void_share: list[VoidShare]
    results: list[ResultRow]
    trust: list[TrustItem]
    stale: bool


class CheckOut(BaseModel):
    id: str
    name: str
    passes_when: str
    status: Literal["pass", "fail", "measured", "not_run", "stale"]
    summary: str
    evidence: dict[str, Any] | None
    ran_at: datetime | None
    commit: str | None


class ChecksOut(BaseModel):
    commit: str
    settings_hash: str | None  # null without a study: the settings are a study's
    checks: list[CheckOut]


class DatasetsOut(BaseModel):
    datasets: list[DatasetInfo]


class TicketOut(BaseModel):
    ticket: str
    expires_at: datetime


class SimulationPoint(BaseModel):
    agents: int
    rate: float
    ci_low: float | None
    ci_high: float | None
    k: int
    n: int
    recall: float | None = None
    fdp: float | None = None


class SimulationSeries(BaseModel):
    id: str
    label: str
    points: list[SimulationPoint]


class SimulationOut(BaseModel):
    data_class: Literal["scripted"]
    kind: str
    params: dict[str, Any]
    series: list[SimulationSeries]
    elapsed_ms: int
