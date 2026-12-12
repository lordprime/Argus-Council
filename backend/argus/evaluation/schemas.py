"""Response models of the /performance API."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class CalibrationBinOut(BaseModel):
    lo: float
    hi: float
    n: int
    mean_p: float
    mean_y: float


class SeatRateOut(BaseModel):
    k: float
    n: float
    rate: float | None
    lo: float | None  # Wilson 95% interval
    hi: float | None
    higher_is_better: bool | None


class SeatCalibrationOut(BaseModel):
    n: int
    brier: float | None
    log_loss: float | None
    overconfidence: float | None
    ece: float | None
    auroc: float | None
    bins: list[CalibrationBinOut]


class SeatStatsOut(BaseModel):
    rates: dict[str, SeatRateOut]
    calibration: SeatCalibrationOut


class SeatRecordOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID | None  # None for provisional records of a run still going
    run_id: uuid.UUID
    council_id: uuid.UUID | None
    run_at: datetime
    run_status: str
    mode: str
    member_id: str
    member_name: str
    role: str
    provider: str
    model: str
    metrics_version: int
    tokens_in: int
    tokens_out: int
    cost_usd: float
    latency_ms: int
    counts: dict[str, float]
    scores: dict[str, float | None]
    context: dict[str, Any]
    stats: SeatStatsOut | None = None  # computed on read from counts and calibration pairs, never stored


class PairOutcomeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str
    source_key: str
    a_member_id: str
    a_role: str
    a_model: str
    b_member_id: str
    b_role: str
    b_model: str
    result: float


class RunPerformanceOut(BaseModel):
    run_id: uuid.UUID
    metrics_version: int
    records: list[SeatRecordOut]
    outcomes: list[PairOutcomeOut]
    provisional: bool = False  # True: computed now from the events so far, not stored


class RecomputeOut(BaseModel):
    run_id: uuid.UUID
    metrics_version: int
    records: int


class RateOut(BaseModel):
    k: float
    n: float
    rate: float | None
    lo: float | None  # Wilson 95% interval
    hi: float | None
    shrunk: float | None  # Beta posterior mean, for sorting
    sufficient: bool


class MeanOut(BaseModel):
    n: int
    total: float
    mean: float | None
    se: float | None  # standard error clustered by run
    lo: float | None
    hi: float | None
    sufficient: bool


class RatioOut(BaseModel):
    num: float
    den: float
    value: float | None


class CalibrationOut(BaseModel):
    n: float
    pairs_kept: int
    brier: float | None
    brier_se: float | None
    log_loss: float | None
    overconfidence: float | None
    ece: float | None
    ace: float | None
    auroc: float | None
    sufficient: bool
    bins: list[CalibrationBinOut] = []


class GroupOut(BaseModel):
    key: str
    label: str
    runs: int
    seat_records: int
    rates: dict[str, RateOut]
    means: dict[str, MeanOut]
    ratios: dict[str, RatioOut]
    calibration: CalibrationOut
    counts: dict[str, float]


class AggregatesOut(BaseModel):
    group_by: str
    since: datetime
    until: datetime
    metrics_version: int
    records: int
    truncated: bool
    groups: list[GroupOut]
    metrics: dict[str, Any]


class LeaderboardEntryOut(BaseModel):
    entity: str
    rating: float | None  # Bradley-Terry, Elo-like scale centred on 1000
    lo: float | None  # run-resampled bootstrap 95% interval
    hi: float | None
    rank: int | None
    comparisons: int
    runs: int
    wins: float
    win_rate: float | None
    win_rate_lo: float | None
    win_rate_hi: float | None
    provisional: bool


class LeaderboardOut(BaseModel):
    entity: str
    kind: str | None
    since: datetime
    metrics_version: int
    outcomes: int
    truncated: bool
    min_comparisons: int
    min_runs: int
    entries: list[LeaderboardEntryOut]


class SideOut(BaseModel):
    k: float | None = None
    n: float
    value: float | None


class RegressionOut(BaseModel):
    key: str
    label: str
    metric: str
    kind: str  # "rate" or "distribution"
    higher_is_better: bool | None
    recent: SideOut
    baseline: SideOut
    effect: float | None  # difference of rates, or rank-biserial correlation
    lo: float | None  # Newcombe 95% interval of the difference (rates)
    hi: float | None
    p: float | None
    p_adjusted: float | None  # Holm
    tested: bool
    regressed: bool
    improved: bool


class RegressionsOut(BaseModel):
    group_by: str
    recent_since: datetime
    baseline_since: datetime
    until: datetime
    metrics_version: int
    truncated: bool
    min_recent: int
    min_baseline: int
    alpha: float
    results: list[RegressionOut]
