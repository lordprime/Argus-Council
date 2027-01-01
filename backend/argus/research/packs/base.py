"""What a study pack gives the Lab, and what the Lab gives a pack."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from argus.db.base import utcnow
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
    # ``detail["measures"]`` holds what happened in numbers (turns, calls, flags, corrections, ...): every
    # name in it can be reported and correlated (argus.research.measures).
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
    now: Callable[[], datetime] = utcnow  # the worker's clock, by which leases run out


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


def add_measures(*parts: Mapping[str, float]) -> dict[str, float]:
    """The numbers of several sessions of one trial together."""
    out: dict[str, float] = {}
    for part in parts:
        for name, value in part.items():
            out[name] = out.get(name, 0) + value
    return out


# ------------------------------------------------------------------ what a pack may add
@dataclass(frozen=True)
class RunRow:
    """One finished trial as a pack's analysis reads it."""

    unit: str
    world: str
    arm: str
    model_key: str
    replicate: int
    failed: bool
    values: Mapping[str, float | None]  # metric -> value; a failed trial has what the protocol says


@dataclass(frozen=True)
class DerivedArm:
    """A condition that needs no trials of its own: for each unit it is one of the trials there are.

    It can only point at a trial, so it adds no number that nobody measured.
    """

    sources: tuple[str, ...]  # the conditions it picks from
    metric: str  # the choice rests on this one, so it is hashed with the trials
    equals: float
    then: str  # the condition taken when a finished trial of the unit has that value
    otherwise: str

    def choose(self, rows: Mapping[str, RunRow]) -> str | None:
        """Which of the unit's finished trials it is, or None when there is none."""
        if not rows:
            return None
        said = {r.values.get(self.metric) for r in rows.values()}
        return self.then if self.equals in said else self.otherwise


@dataclass(frozen=True)
class Finding:
    """An estimate only this pack knows how to make. ``results`` stores it with its trials."""

    id: str
    label: str
    metric: str
    arms: tuple[str, ...]  # the conditions it was made from, derived ones by their own name
    estimate: float | None
    low: float | None
    high: float | None
    n: int
    world: str | None = None  # None: as the metric's outcome says
    detail: dict[str, Any] = field(default_factory=dict)  # with "recipe": see bundle_verify.recipe_values


class PackHooks(Protocol):
    """What a pack may have beside :class:`StudyPack`. Each is looked up by name."""

    # Repeats of one stage with a model use the same items, so that two rounds can agree on an item or not
    # (default: False, every repeat makes data of its own). Ask :func:`same_items`.
    same_items_across_repeats: bool

    # A measure and others that it is worked out from: their correlation is arithmetic and is refused.
    computed_from: Mapping[str, tuple[str, ...]]
    # The models of one entry of ``worlds`` and ``conditions`` and of the whole of ``params``, by section.
    # A plan file is checked against them, so that a mistake gets its line.
    shapes: Mapping[str, Any]
    # The conditions of a unit go on from one run they share, and are one run where nothing happens in it.
    shared_start: bool

    def applies(self, unit: Unit, arm: str) -> bool:
        """Whether the design has this condition for this unit (default: always)."""

    def answer(self, output: str) -> str:
        """The part of a structured output that a benchmark's oracle reads (default: all of it)."""

    def derived_arms(self, m: Manifest) -> dict[str, DerivedArm]:
        """Conditions computed from the trials of others (default: none)."""

    def estimates(self, m: Manifest, rows: Sequence[RunRow], seed: Callable[[str], int]) -> list[Finding]:
        """Descriptive estimates for one model's rows. ``seed`` gives each its random numbers."""


def same_items(pack: Any, stage: Stage) -> bool:
    """Whether the unit of one name is the same item in every repeat of ``stage``. Never for a scripted
    stage: its teams are drawn anew each time, so there is no item to agree on."""
    return stage != "scripted" and bool(getattr(pack, "same_items_across_repeats", False))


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
