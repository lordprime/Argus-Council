"""The protocol manifest: one document per study, hashed at the freeze (plan, appendix A)."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# A value the pilot has to supply. The freeze is refused while one is left anywhere.
PILOT = "PILOT"
Pilot = Literal["PILOT"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class PackRef(_Strict):
    name: str
    version: str


class ModelPlan(_Strict):
    """An exact, dated model id. Nothing here falls back to another model."""

    provider: str
    model: str
    temperature: float | None = None
    top_p: float | None = None
    effort: str | None = None
    seed_supported: bool | Pilot = PILOT
    provider_params: dict[str, Any] = Field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.provider}/{self.model}"


class UnitPlan(_Strict):
    per_world: int = Field(ge=1)  # confirmatory units; the other stages take theirs from ``stages``


class VarianceSubset(_Strict):
    units: int = Field(ge=0)
    times: int = Field(ge=1)


class ReplicatePlan(_Strict):
    default: int = Field(default=1, ge=1)
    variance_subset: VarianceSubset | None = None


class StageUnits(_Strict):
    """Units per world for the stages before the freeze, and for a replication."""

    scripted: int = Field(default=200, ge=1)
    smoke: int = Field(default=5, ge=1)
    pilot: int = Field(default=20, ge=1, le=60)
    replicate: int = Field(default=100, ge=1)


class Outcome(_Strict):
    oracle: str
    world: str | None = None  # None: every world
    type: Literal["binary", "share"]


class Contrast(_Strict):
    id: str
    outcome: str
    greater: str
    than: str
    test: Literal["mcnemar_exact", "paired_permutation", "tost"]
    sided: Literal["one", "two"] = "one"
    margin: float | None = None  # tost only


class Primary(_Strict):
    alpha: float = Field(gt=0, lt=1)
    correction: Literal["holm", "none"] = "holm"
    contrasts: list[Contrast]
    per_model: bool = True


class VoidRules(_Strict):
    retry_on: list[str] = Field(default_factory=lambda: ["provider_5xx", "provider_timeout", "worker_lost"])
    max_attempts: int = Field(default=3, ge=1, le=10)


class BudgetPlan(_Strict):
    trial_usd: float | Pilot = PILOT
    stage_usd: float | Pilot = PILOT


class Manifest(_Strict):
    schema_: Literal[1] = Field(default=1, alias="schema")
    study: str
    pack: PackRef
    base_commit: str
    master_seed: int = Field(ge=0, lt=2**63)
    question: str
    models: list[ModelPlan] = Field(min_length=1)
    worlds: dict[str, dict[str, Any]]  # each pack validates its own
    units: UnitPlan
    stages: StageUnits = Field(default_factory=StageUnits)
    replicates: ReplicatePlan = Field(default_factory=ReplicatePlan)
    conditions: dict[str, dict[str, Any]]
    outcomes: dict[str, Outcome]
    primary: Primary
    secondary: list[Contrast] = Field(default_factory=list)
    void_rules: VoidRules = Field(default_factory=VoidRules)
    budget: BudgetPlan = Field(default_factory=BudgetPlan)
    clean_room: Literal["default"] | dict[str, Any] = "default"  # a dict: differences from the profile
    prompts: dict[str, str] = Field(default_factory=dict)  # name -> "sha256:<hex>" or "sha256:PILOT"
    params: dict[str, Any] = Field(default_factory=dict)  # pack settings with no field of their own


def canonical(m: Manifest) -> bytes:
    """The one text a manifest has, whatever the order or spacing it was written with."""
    data = m.model_dump(mode="json", by_alias=True)
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(m: Manifest) -> str:
    return hashlib.sha256(canonical(m)).hexdigest()


def pilot_values(m: Manifest) -> list[str]:
    """The dotted paths still marked ``PILOT``."""
    found: list[str] = []

    def walk(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, f"{path}.{k}" if path else str(k))
        elif isinstance(value, list):
            for i, v in enumerate(value):
                walk(v, f"{path}[{i}]")
        elif isinstance(value, str) and (value == PILOT or value == f"sha256:{PILOT}"):
            found.append(path)

    walk(m.model_dump(mode="json", by_alias=True), "")
    return found
