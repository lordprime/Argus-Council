"""What a caller may ask of a simulation. Apart from the simulation itself, which needs numpy: the API
describes its routes on an installation without the Lab's dependency group too."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_DATASETS = 200_000
MAX_TESTS = 2_000
MAX_CELLS = 64_000_000  # datasets x tests: under a minute on one core
MAX_AGENT_COUNTS = 8
# The shift of a real effect's z statistic at which Benjamini-Hochberg over 160 tests with 8 real
# effects finds 72.5% of them, the middle of the plan's 70 to 75%.
DEFAULT_EFFECT_Z = 3.7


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
