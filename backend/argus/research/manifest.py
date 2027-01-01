"""The protocol manifest: one document per study, hashed at the freeze (plan, appendix A)."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from argus.core.errors import Conflict, NotFound
from argus.db.base import utcnow
from argus.research import provenance
from argus.research.blobs import sha256_text
from argus.research.packs.base import Stage, load_pack
from argus.research.tables import LabAnchor, LabCheck, LabDeviation, LabProtocol, LabStage

# A value the pilot has to supply. The freeze is refused while one is left anywhere.
Pilot = Literal["PILOT"]
PILOT: Pilot = "PILOT"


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
    stage_usd: float | Pilot = PILOT  # one round of a stage
    total_usd: float | Pilot | None = None  # every round of one start together


class RoundsPlan(_Strict):
    """How often one start runs the whole design. Rounds show how much a result moves between runs;
    they are never added up into a larger sample. Rounds after a confirmatory one are replications."""

    count: int = Field(ge=1, le=100)
    stage: Stage = "confirm"


# What one point of a correlation is, and what the items may be split by.
Basis = Literal["item", "dataset", "round", "model", "condition"]


class Pair(_Strict):
    """Two recorded measures to correlate. ``[a, b]`` is short for ``{x: a, y: b}``."""

    x: str = Field(min_length=1, max_length=80)
    y: str = Field(min_length=1, max_length=80)
    points: Basis | None = None  # None: as the plan says
    within: bool = False  # among the trials of one item, with the differences between items taken out
    conditions: list[str] | None = None  # None: every condition

    @model_validator(mode="before")
    @classmethod
    def _short(cls, value: Any) -> Any:
        if isinstance(value, list | tuple):
            if len(value) != 2:
                raise ValueError("a pair names two measures")
            return {"x": value[0], "y": value[1]}
        return value

    @model_validator(mode="after")
    def _two(self) -> Pair:
        if self.x == self.y:
            raise ValueError(f"{self.x} is paired with itself")
        return self


class CorrelatePlan(_Strict):
    """Which correlations a round computes. The pairs under ``registered`` are part of the protocol
    once it is frozen. ``explore`` is exploratory for good, and corrected over all of its pairs."""

    registered: list[Pair] = Field(default_factory=list, max_length=200)
    explore: Literal["all"] | list[Pair] | None = None
    by: list[Literal["dataset", "round", "model", "condition"]] = Field(default_factory=list)
    points: Basis = "item"
    method: list[Literal["pearson", "spearman"]] = Field(
        default_factory=lambda: ["pearson", "spearman"], min_length=1
    )
    correction: Literal["holm", "benjamini_hochberg", "none"] = "holm"
    explore_correction: Literal["holm", "benjamini_hochberg"] = "benjamini_hochberg"

    @field_validator("by", "method")
    @classmethod
    def _once(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("the same entry twice")
        return value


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
    # Optional parts. One that is absent is left out of the canonical text, so a protocol without them
    # keeps the hash it had before they existed.
    rounds: RoundsPlan | None = None
    record: list[str] | None = None  # the measures a round reports; None: all of them
    correlate: CorrelatePlan | None = None

    @field_validator("rounds", mode="before")
    @classmethod
    def _count(cls, value: Any) -> Any:
        return {"count": value} if isinstance(value, int) and not isinstance(value, bool) else value

    @field_validator("worlds", "conditions", "clean_room", "params")
    @classmethod
    def _finite(cls, value: Any) -> Any:
        """JSON has no NaN or infinity: they would be hashed as null, and run as something else."""
        try:
            json.dumps(value, allow_nan=False, default=str)
        except ValueError as exc:
            raise ValueError("numbers must be finite") from exc
        return value


def as_dict(m: Manifest) -> dict[str, Any]:
    """The manifest as JSON values, without the optional parts it does not have."""
    data = m.model_dump(mode="json", by_alias=True)
    for name in ("rounds", "record", "correlate"):
        if data[name] is None:
            del data[name]
    if data["budget"]["total_usd"] is None:
        del data["budget"]["total_usd"]
    return data


def canonical(m: Manifest) -> bytes:
    """The one text a manifest has, whatever the order or spacing it was written with."""
    data = as_dict(m)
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

    walk(as_dict(m), "")
    return found


# ---------------------------------------------------------------- versions, freeze, deviations
class Reason(BaseModel):
    """Why something is refused: a stable code, a sentence for the reader, the check it is about."""

    code: str
    text: str
    check_id: str | None = None


class FreezeRefused(Conflict):
    code = "freeze_refused"

    def __init__(self, reasons: list[Reason]) -> None:
        self.reasons = reasons
        super().__init__(
            "The protocol cannot be frozen: " + " ".join(r.text for r in reasons),
            details={"reasons": [r.model_dump() for r in reasons]},
        )


RequiredChecks = Callable[[Any, str], Iterable[str]]
_SATISFIED = ("pass", "measured")  # "measured": a check that reports a number rather than a verdict


def stored_manifest(protocol: LabProtocol) -> Manifest:
    """The manifest of a protocol row, read from the exact text its hash is of: a JSON column may
    hand a number back in another form."""
    if sha256_text(protocol.canonical) == protocol.sha256:
        return Manifest.model_validate_json(protocol.canonical)
    if protocol.frozen_at is not None:
        raise Conflict("The frozen protocol does not match its hash: the database was changed by hand")
    return Manifest.model_validate(protocol.manifest)


def _write(protocol: LabProtocol, m: Manifest) -> None:
    protocol.manifest = as_dict(m)
    protocol.canonical = canonical(m).decode()
    protocol.sha256 = digest(m)
    protocol.prompt_hashes = dict(m.prompts)


async def current_protocol(
    db: AsyncSession, study_id: uuid.UUID, *, lock: bool = False
) -> LabProtocol | None:
    """The newest version, frozen or not."""
    q = (
        select(LabProtocol)
        .where(LabProtocol.study_id == study_id)
        .order_by(LabProtocol.version.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    return (await db.execute(q.with_for_update() if lock else q)).scalar_one_or_none()


async def save_draft(db: AsyncSession, study_id: uuid.UUID, m: Manifest, source: str = "") -> LabProtocol:
    """Store ``m`` as the study's draft, with the text it was written in, if any. Caller commits.

    A frozen version is never touched: the draft becomes the next one. Neither is a draft that a stage
    already ran under, or its trials would point at a protocol other than the one they followed.
    """
    protocol = await current_protocol(db, study_id, lock=True)
    if protocol is not None and protocol.sha256 == digest(m):
        if source and protocol.frozen_at is None:  # the same plan, perhaps with other comments
            protocol.source = source
            await db.flush()
        return protocol
    used = (
        protocol is not None
        and (
            await db.execute(select(LabStage.id).where(LabStage.protocol_id == protocol.id).limit(1))
        ).first()
    )
    if protocol is None or protocol.frozen_at is not None or used:
        protocol = LabProtocol(study_id=study_id, version=1 if protocol is None else protocol.version + 1)
        db.add(protocol)
    _write(protocol, m)
    protocol.source = source
    await db.flush()
    return protocol


def prompt_reasons(m: Manifest, pack: Any) -> list[Reason]:
    """Prompt files that are not the ones the manifest names, for the freeze and for every start of a
    confirmatory stage after it."""
    files = {name: f"sha256:{sha256_text(text)}" for name, text in pack.prompts().items()}
    out = []
    for name in sorted(files.keys() | m.prompts.keys()):
        named = m.prompts.get(name)
        if named == f"sha256:{PILOT}":
            continue  # reported with the other pilot values
        if named is None:
            text = f"Prompt {name!r} is used by the pack but has no hash in the protocol."
        elif name not in files:
            text = f"Prompt {name!r} is in the protocol, but the pack has no such file."
        elif named != files[name]:
            text = f"Prompt file {name!r} was edited: its hash is no longer the one in the protocol."
        else:
            continue
        out.append(Reason(code="prompt_changed", text=text))
    return out


async def last_paid_stage(db: AsyncSession, study_id: uuid.UUID) -> tuple[str, datetime] | None:
    """The stage with a model that ended last, and when. A check that reads the study's trials and ran
    before it has not seen them."""
    q = (
        select(LabStage.stage, LabStage.finished_at)
        .where(
            LabStage.study_id == study_id,
            LabStage.data_class != "scripted",
            LabStage.finished_at.is_not(None),
        )
        .order_by(LabStage.finished_at.desc())
        .limit(1)
    )
    row = (await db.execute(q)).first()
    return None if row is None else (row.stage, _utc(row.finished_at))


def outdated(check_id: str, ran_at: datetime, last: tuple[str, datetime] | None) -> str | None:
    """Why a passing result no longer counts, if it judges trials that came after it."""
    if last is None:
        return None
    trial_checks = importlib.import_module("argus.research.checks").READS_TRIALS
    if check_id not in trial_checks or _utc(ran_at) >= last[1]:
        return None
    return f"Check {check_id} ran before the {last[0]} stage ended. Run it again."


def unseen(check: LabCheck, stage: str) -> str | None:
    """Why a passing result does not cover ``stage``: what it had to look at was not here yet."""
    why = (check.evidence or {}).get("waiting", {}).get(stage)
    return f"Check {check.check_id} has not covered the {stage} stage. {why}" if why else None


def _utc(value: datetime) -> datetime:
    """SQLite gives naive times back; every time in the database is UTC."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def check_reasons(
    db: AsyncSession,
    check_ids: Iterable[str],
    commit: str,
    settings: str,
    study_id: uuid.UUID | None = None,
) -> list[Reason]:
    """The required checks whose newest result does not count for this commit and these settings. With
    a ``study_id``, results of another study with the same settings do not count either."""
    out = []
    last_paid = await last_paid_stage(db, study_id) if study_id is not None else None
    for check_id in check_ids:
        rows = select(LabCheck).where(LabCheck.check_id == check_id).order_by(LabCheck.created_at.desc())
        if study_id is not None:
            rows = rows.where((LabCheck.study_id == study_id) | LabCheck.study_id.is_(None))
        here = rows.where(LabCheck.commit == commit, LabCheck.settings_hash == settings)
        last = (await db.execute(here.limit(1))).scalar_one_or_none()
        if last is not None and last.status in _SATISFIED:
            if old := outdated(check_id, last.created_at, last_paid):
                out.append(Reason(code="check_stale", text=old, check_id=check_id))
            elif gap := unseen(last, "confirm"):
                out.append(Reason(code="check_missing", text=gap, check_id=check_id))
            continue
        if last is not None and last.status == "fail":
            code, text = "check_failed", f"Check {check_id} failed. {last.summary}".strip()
        elif last is not None and last.status == "not_run":
            code, text = "check_missing", f"Check {check_id} could not run. {last.summary}".strip()
        elif last is None and (other_run := (await db.execute(rows.limit(1))).scalar_one_or_none()):
            other = "another commit" if other_run.commit != commit else "other settings"
            code, text = "check_stale", f"Check {check_id} last ran on {other}. Run it again."
        else:
            code, text = "check_missing", f"Check {check_id} has not run."
        out.append(Reason(code=code, text=text, check_id=check_id))
    return out


def _tree_reasons(commit: str, changed: list[str]) -> list[Reason]:
    if commit == provenance.UNKNOWN:
        return [Reason(code="commit_unknown", text="The commit of the running code is not known.")]
    if not commit.endswith(provenance.DIRTY):
        return []
    files = ", ".join(changed[:5]) + (f" and {len(changed) - 5} more" if len(changed) > 5 else "")
    text = "The code differs from its commit" + (f": {files}." if files else ".")
    return [Reason(code="tree_dirty", text=text)]


async def freeze_reasons(
    db: AsyncSession,
    m: Manifest,
    *,
    pack: Any = None,
    required: RequiredChecks | None = None,
    study_id: uuid.UUID | None = None,
) -> list[Reason]:
    """Everything that stands between this manifest and its freeze, not only the first thing."""
    pack = pack if pack is not None else load_pack(m.pack.name)
    if required is None:
        required = importlib.import_module("argus.research.checks").required_checks
    out = [Reason(code="pilot_value", text=f"{path} still says PILOT.") for path in pilot_values(m)]
    if pack.version != m.pack.version:
        text = f"The protocol names pack version {m.pack.version}; installed is {pack.version}."
        out.append(Reason(code="pack_version", text=text))
    out += prompt_reasons(m, pack)
    # In a thread: both ask git.
    commit = await asyncio.to_thread(provenance.code_commit)
    out += _tree_reasons(commit, await asyncio.to_thread(provenance.dirty_files))
    settings = provenance.settings_hash(m)
    return out + await check_reasons(db, required(pack, "confirm"), commit, settings, study_id)


async def freeze(
    db: AsyncSession,
    study_id: uuid.UUID,
    anchor: str | None = None,
    *,
    pack: Any = None,
    required: RequiredChecks | None = None,
) -> LabProtocol:
    """Fix the study's draft for good and record what it was fixed with. Caller commits.

    ``anchor`` is where the hash is posted outside this database (a git tag, an OSF link), when that
    is already known; ``required`` gives the checks a stage needs (default: argus.research.checks).
    """
    protocol = await current_protocol(db, study_id, lock=True)
    if protocol is None:
        raise NotFound("This study has no protocol")
    if protocol.frozen_at is not None:
        raise Conflict(f"Version {protocol.version} is already frozen. Save a new draft to continue")
    m = stored_manifest(protocol)
    if reasons := await freeze_reasons(db, m, pack=pack, required=required, study_id=study_id):
        raise FreezeRefused(reasons)
    _write(protocol, m)
    protocol.commit = await asyncio.to_thread(provenance.code_commit)
    protocol.image_digest = provenance.image_digest()
    protocol.deps_hash = await asyncio.to_thread(provenance.deps_hash)
    protocol.anchor = anchor
    protocol.frozen_at = utcnow()
    db.add(
        LabAnchor(
            study_id=study_id,
            protocol_id=protocol.id,
            stage="freeze",
            head_hash=protocol.sha256,
            location=anchor,
        )
    )
    await db.flush()
    return protocol


async def deviate(
    db: AsyncSession,
    protocol_id: uuid.UUID,
    reason: str,
    change: dict[str, Any],
    *,
    kind: Literal["change", "unblind"] = "change",
) -> LabDeviation:
    """Record a dated departure from a frozen protocol, with its reason. The protocol itself stays as
    it was frozen. Caller commits."""
    protocol = await db.get(LabProtocol, protocol_id, populate_existing=True)
    if protocol is None:
        raise NotFound("Protocol not found")
    if protocol.frozen_at is None:
        raise Conflict("This protocol is still a draft: edit it instead")
    if not reason.strip():
        raise Conflict("A deviation needs a reason")
    row = LabDeviation(protocol_id=protocol_id, kind=kind, reason=reason.strip(), change=change)
    db.add(row)
    await db.flush()
    return row
