"""What a study pack gives the Lab, and what the Lab gives a pack."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from argus.providers.types import Usage

if TYPE_CHECKING:
    from argus.research.manifest import Manifest

Stage = Literal["scripted", "smoke", "pilot", "confirm", "replicate"]
STAGES: tuple[Stage, ...] = ("scripted", "smoke", "pilot", "confirm", "replicate")
DataClass = Literal["scripted", "pilot", "confirmatory", "replication"]
STAGE_CLASS: dict[Stage, DataClass] = {
    "scripted": "scripted",
    "smoke": "pilot",
    "pilot": "pilot",
    "confirm": "confirmatory",
    "replicate": "replication",
}
# The model of every trial of the scripted stage: known behaviour, no language model.
SCRIPTED_PROVIDER = "scripted"
SCRIPTED_MODEL = "team"


@dataclass(frozen=True)
class Unit:
    """One experimental unit (a generated dataset, a benchmark item). Every arm sees the same one."""

    id: str  # local to the stage and repeat: "noise/0007"
    world: str  # world or stratum
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TrialSpec:
    """One planned trial. ``unit`` is the full key ("confirm/r0/noise/0007")."""

    study: str
    stage: Stage
    repeat: int
    unit: str
    world: str
    arm: str
    provider: str
    model: str
    replicate: int
    seed: int  # this trial's own randomness
    data_seed: int  # the unit's data: equal for every arm, model and replicate of the unit
    order_index: int
    data_class: DataClass
    params: dict[str, Any] = field(default_factory=dict)

    @property
    def model_key(self) -> str:
        return f"{self.provider}/{self.model}"


@dataclass
class Raw:
    """What one trial produced, before any scoring. ``output`` is the exact text that is hashed,
    stored and scored (JSON when the pack's output is structured)."""

    output: str
    usage: Usage = field(default_factory=Usage)
    # refusal | unparseable | no_report | budget | loop | iteration_limit | blocked
    failure: str | None = None
    run_id: uuid.UUID | None = None
    served_models: list[str] = field(default_factory=list)
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Score:
    metric: str
    value: float | None  # None: the metric is not defined for this trial (no real effects to find)
    oracle: str
    oracle_version: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class TrialEnv:
    """What the worker hands a pack for one attempt."""

    settings: Any
    sessionmaker: Any
    llm: Any  # argus.services.llm.LLMRouter
    runs: Any  # argus.runtime.manager.RunManager with executor="lab-worker"
    owner_id: uuid.UUID
    manifest: Manifest
    trial_id: uuid.UUID | None = None
    attempt_id: uuid.UUID | None = None
    trial_cap_usd: float = 0.0
    prompts: Any = None  # argus.research.exposure.PromptSink
    cancelled: Callable[[], bool] = lambda: False


@runtime_checkable
class StudyPack(Protocol):
    name: str
    version: str
    title: str

    def default_manifest(self) -> dict[str, Any]:
        """The draft protocol, with ``PILOT`` where the pilot must supply a value."""

    def prompts(self) -> dict[str, str]:
        """Prompt name -> the exact text of the file, for the protocol's prompt hashes."""

    def units(self, stage: Stage, m: Manifest) -> list[Unit]: ...

    def spec(self, unit: Unit, arm: str, seed: int) -> dict[str, Any]:
        """Extra ``TrialSpec.params`` for this unit and arm."""

    async def execute(self, spec: TrialSpec, env: TrialEnv) -> Raw:
        """Run the trial with its model. Infrastructure faults raise; everything else is a ``Raw``."""

    def scripted(self, spec: TrialSpec, m: Manifest) -> Raw:
        """The same trial with known behaviour and no model."""

    def truth(self, spec: TrialSpec, m: Manifest) -> Any:
        """The correct answer, for the oracle only."""

    def score(self, raw: Raw, truth: Any) -> list[Score]:
        """Pure, and blind: it is never told the arm."""


class UnknownPack(KeyError):
    pass


def load_pack(name: str) -> StudyPack:
    """The pack registered under ``name`` (``argus.research.packs.<name>.pack.PACK``)."""
    import importlib

    if name not in PACKS:
        raise UnknownPack(name)
    return importlib.import_module(f"argus.research.packs.{name}.pack").PACK


# Study key -> pack module.
PACKS: tuple[str, ...] = ("team_fdr", "team_fdr_attack", "oversight_authority")
STUDIES: dict[str, str] = {
    "team-fdr": "team_fdr",
    "team-fdr-attack": "team_fdr_attack",
    "oversight-authority": "oversight_authority",
}
