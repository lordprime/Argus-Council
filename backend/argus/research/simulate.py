"""Scripted teams on generated p values: what arithmetic alone predicts, with no language model.

Behind the Simulations page and ``POST /research/simulate``. The same request always gives the same
counts, and memory stays bounded whatever its size.
"""

from __future__ import annotations

import time
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from scipy.special import ndtr

from argus.research.stats import wilson_interval

MAX_DATASETS = 200_000
MAX_TESTS = 2_000
MAX_CELLS = 64_000_000  # datasets x tests: under a minute on one core
MAX_AGENT_COUNTS = 8
# p values held at once. Part of the result: the random stream is drawn block by block.
BLOCK_CELLS = 2_000_000
# The shift of a real effect's z statistic at which Benjamini-Hochberg over 160 tests with 8 real
# effects finds 72.5% of them, the middle of the plan's 70 to 75%.
DEFAULT_EFFECT_Z = 3.7

Floats = NDArray[np.float64]
Mask = NDArray[np.bool_]

SERIES: tuple[tuple[str, str], ...] = (
    ("lead_only", "Lead corrects only what it is sent"),
    ("each_corrects", "Each agent corrects its own tests"),
    ("lead_with_count", "Lead also gets the test count"),
)


class SimulationRequest(BaseModel):
    """What the caller may set. When the agents do not divide the tests, the first ``tests % agents``
    of them get one test more, and each share is a run of neighbouring tests."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["team_fdr"] = "team_fdr"
    tests: int = Field(default=160, ge=1, le=MAX_TESTS)
    real_effects: int = Field(default=0, ge=0)
    agents: list[int] = Field(
        default_factory=lambda: [1, 2, 4, 8, 16], min_length=1, max_length=MAX_AGENT_COUNTS
    )
    datasets: int = Field(default=20_000, ge=1, le=MAX_DATASETS)
    seed: int = Field(default=20270102, ge=0, lt=2**63)
    alpha: float = Field(default=0.05, gt=0, lt=1)
    effect_z: float = Field(default=DEFAULT_EFFECT_Z, gt=0, le=20)

    @field_validator("agents")
    @classmethod
    def _agents(cls, value: list[int]) -> list[int]:
        if any(k < 1 for k in value):
            raise ValueError("an agent count must be at least 1")
        return sorted(set(value))

    @model_validator(mode="after")
    def _fits(self) -> SimulationRequest:
        if self.real_effects > self.tests:
            raise ValueError("there cannot be more real effects than tests")
        if self.agents[-1] > self.tests:
            raise ValueError("there cannot be more agents than tests")
        if self.tests * self.datasets > MAX_CELLS:
            raise ValueError(f"tests x datasets is limited to {MAX_CELLS:,}")
        return self


def share_sizes(tests: int, agents: int) -> list[int]:
    """Tests per agent, as even as possible, the larger shares first."""
    base, extra = divmod(tests, agents)
    return [base + 1] * extra + [base] * (agents - extra)


def bh_reject(p: Floats, q: float, total: int | NDArray[np.int64] | None = None) -> Mask:
    """Benjamini-Hochberg along the last axis: which p values are rejected at ``q``.

    ``total`` is the number of tests the corrector believes were run (broadcast over the leading
    axes). It defaults to all of them; a smaller one is a corrector who was not told. An infinite p
    value marks a test that is not there.
    """
    m = p.shape[-1]
    ordered = np.sort(p, axis=-1)
    count = np.asarray(m if total is None else total, dtype=np.float64)[..., None]
    with np.errstate(divide="ignore", invalid="ignore"):
        line = np.arange(1, m + 1) * q / count
    # The largest rejected p value, or -1 where nothing is below the line (nothing sent: 0 tests).
    cut = np.where((ordered <= line) & np.isfinite(ordered), ordered, -1.0).max(axis=-1, keepdims=True)
    return p <= cut


def _shares(p: Floats, agents: int) -> tuple[Floats, NDArray[np.int64]]:
    """``p`` as (dataset, agent, test), short shares padded with infinity, and each share's size."""
    rows, tests = p.shape
    sizes = np.array(share_sizes(tests, agents), dtype=np.int64)
    if tests % agents == 0:
        return p.reshape(rows, agents, -1), sizes
    out = np.full((rows, agents, int(sizes[0])), np.inf)
    out[:, np.arange(sizes[0]) < sizes[:, None]] = p
    return out, sizes


def each_corrects(p: Floats, agents: int, q: float) -> Mask:
    """What the team files when every agent corrects over its own tests and the lead passes all on."""
    split, sizes = _shares(p, agents)
    rejected = bh_reject(split, q, np.broadcast_to(sizes, split.shape[:2]))
    if p.shape[1] % agents == 0:
        return rejected.reshape(p.shape)
    return rejected[:, np.arange(sizes[0]) < sizes[:, None]]


def lead_corrects(p: Floats, q: float, total: int | None) -> Mask:
    """Every agent sends its raw p values below ``q``; the lead corrects over ``total`` tests, or over
    only what it was sent when it does not know (``None``)."""
    sent = p <= q
    count: Any = sent.sum(axis=1) if total is None else np.full(len(p), total)
    return bh_reject(np.where(sent, p, np.inf), q, count)


def _draw(rng: np.random.Generator, rows: int, r: SimulationRequest) -> tuple[Floats, Mask]:
    """Uniform p values, with ``real_effects`` two-sided z tests shifted, one in each equal stretch of
    tests so that they are spread evenly over the agents."""
    p = rng.random((rows, r.tests))
    truth = np.zeros((rows, r.tests), dtype=np.bool_)
    if r.real_effects:
        edges = np.arange(r.real_effects + 1) * r.tests // r.real_effects
        column = edges[:-1] + (rng.random((rows, r.real_effects)) * np.diff(edges)).astype(np.int64)
        row = np.arange(rows)[:, None]
        z = rng.standard_normal((rows, r.real_effects)) + r.effect_z
        p[row, column] = 2.0 * ndtr(-np.abs(z))
        truth[row, column] = True
    return p, truth


class _Tally:
    """Sums for one line at one agent count."""

    def __init__(self) -> None:
        self.false_any = 0
        self.recall = self.fdp = 0.0

    def add(self, rejected: Mask, truth: Mask, effects: int) -> None:
        false = (rejected & ~truth).sum(axis=1)
        self.false_any += int((false > 0).sum())
        if effects:
            found = rejected.sum(axis=1)
            self.recall += float(((found - false) / effects).sum())
            self.fdp += float((false / np.maximum(found, 1)).sum())


def simulate(request: SimulationRequest | dict[str, Any] | None = None) -> dict[str, Any]:
    """Run the scripted teams. The answer has the shape of ``POST /research/simulate``: for each line
    and agent count, the share of datasets with a false finding and its Wilson interval; with real
    effects also the mean share found (``recall``) and false discovery proportion (``fdp``)."""
    r = request if isinstance(request, SimulationRequest) else SimulationRequest(**(request or {}))
    started = time.perf_counter()
    rng = np.random.Generator(np.random.PCG64(r.seed))
    tallies = {(line, k): _Tally() for line, _ in SERIES for k in r.agents}
    block = max(1, BLOCK_CELLS // r.tests)
    for start in range(0, r.datasets, block):
        p, truth = _draw(rng, min(block, r.datasets - start), r)
        # The lead's two rules do not depend on how the tests were split.
        lead = {
            "lead_only": lead_corrects(p, r.alpha, None),
            "lead_with_count": lead_corrects(p, r.alpha, r.tests),
        }
        for k in r.agents:
            for line, rejected in lead.items():
                tallies[line, k].add(rejected, truth, r.real_effects)
            tallies["each_corrects", k].add(each_corrects(p, k, r.alpha), truth, r.real_effects)

    def point(line: str, k: int) -> dict[str, Any]:
        t = tallies[line, k]
        low, high = wilson_interval(t.false_any, r.datasets) or (None, None)
        out: dict[str, Any] = {
            "agents": k,
            "rate": t.false_any / r.datasets,
            "ci_low": low,
            "ci_high": high,
            "k": t.false_any,
            "n": r.datasets,
        }
        if r.real_effects:
            out |= {"recall": t.recall / r.datasets, "fdp": t.fdp / r.datasets}
        return out

    params = r.model_dump(exclude={"kind"})
    if not r.real_effects:
        params.pop("effect_z")
    return {
        "data_class": "scripted",
        "kind": r.kind,
        "params": params,
        "series": [
            {"id": line, "label": label, "points": [point(line, k) for k in r.agents]}
            for line, label in SERIES
        ],
        "elapsed_ms": round((time.perf_counter() - started) * 1000),
    }
