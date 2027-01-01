"""Bodies of the correlation routes. A number that does not exist is null, never 0."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from argus.research.api_models import MAX_REPEAT, _In
from argus.research.manifest import Basis
from argus.research.packs.base import DataClass, Stage

Name = Annotated[str, Field(min_length=1, max_length=80)]
Correction = Literal["holm", "benjamini_hochberg", "none"]
MethodName = Literal["pearson", "spearman", "phi", "point_biserial", "repeated_measures"]


class CorrelateIn(_In):
    """What to correlate. ``planned`` computes what the protocol names, as the protocol says, so nothing
    else can be set with it. Anything asked for here is exploratory."""

    stage: Stage | None = None
    repeat: int = Field(default=0, ge=0, le=MAX_REPEAT)
    series_id: uuid.UUID | None = None  # every finished round of it, each by itself
    pairs: Literal["planned", "all"] | list[tuple[Name, Name]] = Field(max_length=200)
    by: list[Literal["dataset", "round", "model", "condition"]] = Field(default_factory=list, max_length=4)
    points: Basis = "item"
    within: bool = False
    conditions: list[Name] | None = Field(default=None, min_length=1, max_length=100)
    method: list[Literal["pearson", "spearman"]] | None = Field(default=None, min_length=1, max_length=2)
    correction: Correction | None = None


class MeasureOut(BaseModel):
    name: str
    label: str
    kind: Literal["number", "binary", "category"]
    levels: list[str]  # of a category: ask for one as "dataset=gsm8k"
    units: int  # items that have it
    constant: bool


class BasisOut(BaseModel):
    id: Basis
    label: str
    n: int
    available: bool
    why: str | None


class MeasuresOut(BaseModel):
    measures: list[MeasureOut]
    points: list[BasisOut]
    datasets: list[str]
    models: list[str]
    conditions: list[str]


class SplitOut(BaseModel):
    by: Literal["dataset", "model", "condition"]
    level: str


class RoundValue(BaseModel):
    round: int
    estimate: float | None
    n: int


class FamilyOut(BaseModel):
    """Correlations that were corrected together, and what they may be used for."""

    id: str
    registered: bool
    named: bool  # in the protocol, frozen or not
    correction: Correction
    size: int
    computed_at: datetime
    text: str


class CorrelationRow(BaseModel):
    """``n`` counts points: items for ``within``. With ``series_id`` the numbers are those of the first
    round that has the row, and ``rounds`` puts every round beside them; no round is added to another."""

    id: uuid.UUID
    family_id: str
    x: str
    y: str
    x_label: str
    y_label: str
    method: MethodName
    points: Basis
    within: bool
    split: SplitOut | None
    estimate: float | None
    ci_low: float | None
    ci_high: float | None
    p_value: float | None
    p_adjusted: float | None
    n: int
    refused: str | None
    registered: bool
    data_class: DataClass
    rounds: list[RoundValue]
    trial_set_hash: str


class CorrelationsOut(BaseModel):
    stage: Stage
    repeat: int | None
    series_id: uuid.UUID | None
    data_class: DataClass
    blinded: bool
    stale: bool
    families: list[FamilyOut]
    rows: list[CorrelationRow]


class PointOut(BaseModel):
    label: str
    x: float
    y: float
    group: str


class PointsOut(BaseModel):
    x: str
    y: str
    x_label: str
    y_label: str
    points: list[PointOut]
    shown: int
    total: int
