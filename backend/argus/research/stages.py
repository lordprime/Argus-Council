"""Studies and their stages: what may start, starting it, stopping it, closing it.

Stages only move forward: scripted, smoke, pilot, confirm, replicate. ``gate`` gives every reason why
a stage cannot start, and ``start_stage`` refuses for the same reasons, so the button, the command
and the queue cannot disagree. Functions that write commit their own transaction.
"""

from __future__ import annotations

import asyncio
import math
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, insert, inspect, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from argus.core.errors import Conflict, NotFound
from argus.db.base import utcnow
from argus.providers.cli.provider import CLI_PROVIDERS
from argus.research import budget, seams
from argus.research.assign import expand, units_per_world, with_units
from argus.research.blobs import sha256_text
from argus.research.manifest import (
    PILOT,
    Manifest,
    as_dict,
    canonical,
    digest,
    last_paid_stage,
    outdated,
    unseen,
)
from argus.research.packs.base import STAGE_CLASS, STAGES, STUDIES, DataClass, Stage, TrialSpec, load_pack
from argus.research.queue import unfinished
from argus.research.record import head_hash
from argus.research.tables import (
    SCRIPTED_PROVIDERS,
    LabAnchor,
    LabCheck,
    LabDeviation,
    LabProtocol,
    LabScore,
    LabSeries,
    LabStage,
    LabStudy,
    LabTrial,
)

# The worst case of one trial while the protocol still says PILOT: what a smoke trial may cost before
# the pilot has measured it. A limit, not an estimate.
DEFAULT_TRIAL_USD = 1.0
MAX_TRIALS = 200_000  # in one stage: more would not fit the memory of the process that plans them
RETRY_MARGIN = 1.3  # the plan: cost per trial x planned trials, plus 30% for retries
NO_BASIS = "no basis for an estimate yet"
# Stages whose results count: a frozen protocol, passing checks, and one fixed set of units.
REGISTERED: tuple[Stage, ...] = ("confirm", "replicate")
SERIES_OPEN = ("running", "stopping")  # a series that still starts rounds, or waits for its last one
RERUN = ("check_stale", "check_not_run")  # reasons that running the check again can take away


@dataclass(frozen=True)
class Reason:
    """One thing in the way of a stage. ``check_id`` names the instrument check behind it, if any."""

    code: str
    text: str
    check_id: str | None = None


@dataclass
class Gate:
    can_start: bool
    reasons: list[Reason]
    trials: int
    estimate: dict[str, Any]  # {"usd": float | None, "basis": str}
    cap_usd: float | None
    data_class: DataClass


class StageRefused(Conflict):
    """The stage cannot start. ``reasons`` says why, all of it."""

    code = "stage_refused"

    def __init__(self, reasons: list[Reason]) -> None:
        super().__init__(
            "; ".join(r.text for r in reasons), details={"reasons": [asdict(r) for r in reasons]}
        )
        self.reasons = reasons


class RoundTaken(RuntimeError):
    """The stage a round was to start belongs to somebody else, or another worker started the round."""


class SeriesClosed(RuntimeError):
    """The series was stopped while its next round was being planned."""


# ------------------------------------------------------------------ studies
async def create_study(
    db: AsyncSession, owner_id: uuid.UUID, key: str, name: str | None = None, description: str = ""
) -> LabStudy:
    """The owner's study ``key``, with the pack's draft protocol. An existing one is returned as is."""
    study = await find_study(db, key, owner_id)
    if study is not None:
        return study
    if key not in STUDIES:
        raise NotFound(f"No study is called {key!r}. Known studies: {', '.join(sorted(STUDIES))}")
    pack = load_pack(STUDIES[key])
    m = Manifest.model_validate({**pack.default_manifest(), "study": key})
    study = LabStudy(
        owner_id=owner_id, key=key, name=name or pack.title, pack=STUDIES[key], description=description
    )
    db.add(study)
    try:
        await db.flush()
        db.add(
            LabProtocol(
                study_id=study.id,
                version=1,
                manifest=as_dict(m),
                canonical=canonical(m).decode(),
                sha256=digest(m),
            )
        )
        await db.commit()
    except IntegrityError:  # created at the same moment by somebody else
        await db.rollback()
        study = await find_study(db, key, owner_id)
        if study is None:
            raise
    return study


async def find_study(db: AsyncSession, key: str, owner_id: uuid.UUID | None = None) -> LabStudy | None:
    """The study with this key. Without an owner it is found only when a single one has the key."""
    query = select(LabStudy).where(LabStudy.key == key)
    if owner_id is not None:
        query = query.where(LabStudy.owner_id == owner_id)
    rows = (await db.execute(query.limit(2))).scalars().all()
    return rows[0] if len(rows) == 1 else None


async def current_protocol(db: AsyncSession, study_id: uuid.UUID) -> LabProtocol | None:
    """The study's newest protocol version."""
    query = select(LabProtocol).where(LabProtocol.study_id == study_id)
    return (await db.execute(query.order_by(LabProtocol.version.desc()).limit(1))).scalar_one_or_none()


async def get_stage(db: AsyncSession, protocol_id: uuid.UUID, stage: str, repeat: int = 0) -> LabStage | None:
    query = select(LabStage).where(
        LabStage.protocol_id == protocol_id, LabStage.stage == stage, LabStage.repeat == repeat
    )
    return (await db.execute(query)).scalar_one_or_none()


# ------------------------------------------------------------------ the gate
async def gate(
    db: AsyncSession,
    study: LabStudy,
    stage: Stage,
    *,
    units: int | None = None,
    repeat: int = 0,
    max_usd: float | None = None,
    trial_usd: float | None = None,
) -> Gate:
    """Whether ``stage`` can start now, and every reason why not."""
    found = await _examine(db, study, stage, units, repeat, max_usd, trial_usd)
    return found.gate


@dataclass
class _Plan:
    """A gate, with what ``start_stage`` needs once it is open."""

    gate: Gate
    protocol: LabProtocol | None = None
    existing: LabStage | None = None
    trials: list[TrialSpec] = field(default_factory=list)
    units: int = 0
    trial_cap: float = 0.0
    commit: str = ""
    settings_hash: str = ""


async def _examine(
    db: AsyncSession,
    study: LabStudy,
    stage: Stage,
    units: int | None,
    repeat: int,
    max_usd: float | None,
    trial_usd: float | None,
    series: LabSeries | None = None,
) -> _Plan:
    if stage not in STAGES:
        raise NotFound(f"No stage is called {stage!r}. Stages: {', '.join(STAGES)}")
    reasons: list[Reason] = []
    closed = Gate(False, reasons, 0, {"usd": None, "basis": NO_BASIS}, None, STAGE_CLASS[stage])
    protocol = await current_protocol(db, study.id)
    if protocol is None:
        reasons.append(Reason("no_protocol", "The study has no protocol yet"))
        return _Plan(closed)
    m = Manifest.model_validate(protocol.manifest)
    pack = load_pack(m.pack.name)
    existing = await get_stage(db, protocol.id, stage, repeat)
    if series is not None and existing is not None and existing.series_id != series.id:
        raise RoundTaken(f"{stage} repeat {repeat} is no round of this series")
    commit = await asyncio.to_thread(seams.code_commit)  # asks git
    plan = _Plan(closed, protocol, existing, commit=commit, settings_hash=seams.settings_hash(m))
    planned = units_per_world(m, stage)
    plan.units = units if units is not None else existing.units if existing else planned

    reasons += _model_reasons(m, stage)
    reasons += await _order_reasons(db, study, protocol, stage, repeat, existing, plan)
    if stage in REGISTERED:
        reasons += await _registered_reasons(db, protocol, m, pack, plan.commit)
    if stage == "confirm" and existing is None and plan.units != planned:
        reasons.append(Reason("units_fixed", f"The protocol fixes {planned} units per world"))
    reasons += await _check_reasons(db, study, pack, stage, plan)

    size = _design_size(m, stage, plan.units)
    if size > MAX_TRIALS:
        text = f"{size:,} trials are planned. One stage holds up to {MAX_TRIALS:,}"
        reasons.append(Reason("design_too_large", text))
    elif not any(r.code in ("model_unset", "scripted_model") for r in reasons):
        try:
            sized = with_units(m, stage, plan.units)
            plan.trials = await asyncio.to_thread(expand, sized, stage, repeat, pack=pack)
        except ValidationError as exc:
            text = "; ".join(e["msg"] for e in exc.errors())
            reasons.append(Reason("units_invalid", f"{plan.units} units per world are not allowed: {text}"))
        except ValueError as exc:
            reasons.append(Reason("design_invalid", str(exc)))

    cap = None
    if stage != "scripted":
        cap, plan.trial_cap, why = _caps(m, stage, existing, max_usd, trial_usd)
        reasons += why
    reasons += await _series_reasons(db, study, stage, existing, series, plan.units, cap)
    if stage != "scripted":
        if study.cap_usd is not None and study.cap_usd - study.spent_usd < plan.trial_cap:
            reasons.append(
                Reason("study_cap", f"The study's cap of ${study.cap_usd:.2f} has no room for another trial")
            )
    plan.gate = Gate(
        can_start=not reasons,
        reasons=reasons,
        trials=len(plan.trials),
        estimate=await _estimate(db, study, stage, len(plan.trials)),
        cap_usd=cap,
        data_class=STAGE_CLASS[stage],
    )
    return plan


def _design_size(m: Manifest, stage: Stage, units: int) -> int:
    """The number of trials, worked out before any of them is made. The variance subset counts as if it
    were every unit, so this is an upper bound."""
    models = 1 if stage == "scripted" else len(m.models)
    times = m.replicates.default
    if stage == "confirm" and m.replicates.variance_subset is not None:
        times = max(times, m.replicates.variance_subset.times)
    return units * len(m.worlds) * len(m.conditions) * models * times


def _model_reasons(m: Manifest, stage: Stage) -> list[Reason]:
    if stage == "scripted":
        return []
    if any(PILOT in (p.provider, p.model) for p in m.models):
        return [Reason("model_unset", "The protocol names no model yet")]
    out = [
        Reason("scripted_model", f"{p.key} is scripted and can only run in the scripted stage")
        for p in m.models
        if p.provider in SCRIPTED_PROVIDERS
    ]
    return out + [
        Reason("cli_model", f"{p.key} is a CLI agent, whose prompts and version cannot be pinned")
        for p in m.models
        if p.provider in CLI_PROVIDERS
    ]


async def _order_reasons(
    db: AsyncSession,
    study: LabStudy,
    protocol: LabProtocol,
    stage: Stage,
    repeat: int,
    existing: LabStage | None,
    plan: _Plan,
) -> list[Reason]:
    out = []
    if stage == "confirm" and repeat:
        out.append(
            Reason("confirm_once", "The confirmatory stage runs once. A further batch is a replication")
        )
    if stage == "replicate" and not existing:
        query = select(LabStage.id).where(
            LabStage.study_id == study.id, LabStage.stage == "confirm", LabStage.state == "complete"
        )
        if (await db.execute(query.limit(1))).first() is None:
            out.append(Reason("confirm_first", "There is no complete confirmatory stage to replicate"))
    if existing is not None:
        if stage in REGISTERED and plan.units != existing.units:
            out.append(
                Reason(
                    "units_added",
                    f"This stage started with {existing.units} units per world and keeps them. "
                    "A further batch is a replication",
                )
            )
        elif plan.units < existing.units:
            out.append(Reason("units_fewer", f"This stage already has {existing.units} units per world"))
        if protocol.frozen_at is None and existing.settings_hash != plan.settings_hash:
            out.append(
                Reason(
                    "settings_changed",
                    "The protocol was edited after this stage started. Start a new repeat instead",
                )
            )
        return out
    started = select(LabStage.stage, LabStage.state).where(LabStage.protocol_id == protocol.id)
    others = [(row.stage, row.state) for row in await db.execute(started) if row.stage != stage]
    later = [s for s, _ in others if STAGES.index(s) > STAGES.index(stage)]
    if later:
        out.append(Reason("stage_behind", f"Stages only move forward, and the {later[0]} stage has started"))
    out += [
        Reason("stage_running", f"The {s} stage is still running. Stop it or let it finish first")
        for s in sorted({s for s, state in others if state == "running" and s not in later})
    ]
    return out


async def _registered_reasons(
    db: AsyncSession, protocol: LabProtocol, m: Manifest, pack: Any, commit: str
) -> list[Reason]:
    """Evidence rule 3: a frozen protocol, unchanged, on the code it was frozen with."""
    if protocol.frozen_at is None:
        return [Reason("not_frozen", "The protocol is not frozen. Run: argus-lab freeze " + m.study)]
    out = []
    pinned = {k: _hex(v) for k, v in (protocol.prompt_hashes or m.prompts).items()}
    current = {k: sha256_text(v) for k, v in pack.prompts().items()}
    changed = sorted(k for k in pinned.keys() | current.keys() if pinned.get(k) != current.get(k))
    if changed:
        out.append(Reason("prompt_changed", f"Prompt files changed after the freeze: {', '.join(changed)}"))
    if seams.tree_dirty():
        out.append(Reason("tree_dirty", "The code has changes that are not committed"))
    if protocol.commit and protocol.commit != commit:
        query = select(LabDeviation.change).where(LabDeviation.protocol_id == protocol.id)
        noted = [c.get("commit") for c in (await db.execute(query)).scalars()]
        if commit not in noted:
            out.append(
                Reason(
                    "commit_changed",
                    f"The protocol was frozen on commit {protocol.commit[:12]} and this is {commit[:12]}. "
                    f'Go back, or record a deviation with the change {{"commit": "{commit}"}}',
                )
            )
    return out


async def open_series(db: AsyncSession, study_id: uuid.UUID) -> LabSeries | None:
    """The study's rounds that are not finished and not stopped. There is one at most."""
    query = select(LabSeries).where(LabSeries.study_id == study_id, LabSeries.state.in_(SERIES_OPEN))
    return (await db.execute(query.execution_options(populate_existing=True))).scalar_one_or_none()


async def spent_elsewhere(db: AsyncSession, series_id: uuid.UUID, stage: LabStage | None) -> float:
    """What the other rounds of a series cost, with what their running trials may still cost."""
    query = select(func.sum(LabStage.spent_usd + LabStage.reserved_usd))
    query = query.where(LabStage.series_id == series_id)
    if stage is not None:
        query = query.where(LabStage.id != stage.id)
    return float((await db.execute(query)).scalar() or 0.0)


async def _series_reasons(
    db: AsyncSession,
    study: LabStudy,
    stage: Stage,
    existing: LabStage | None,
    series: LabSeries | None,
    units: int,
    cap: float | None,
) -> list[Reason]:
    """What a series of rounds forbids, whoever starts the stage: the button, the command or a resume."""
    out = []
    if existing is None:
        busy = await open_series(db, study.id)
        if busy is not None and (series is None or busy.id != series.id):
            text = "Rounds of this study are running. Stop them or let them finish first"
            out.append(Reason("rounds_running", text))
    elif series is None and existing.series_id is not None:
        series = await db.get(LabSeries, existing.series_id, populate_existing=True)
    if series is None:
        return out
    if existing is not None and units > existing.units and stage not in REGISTERED:
        text = f"Every round has {existing.units} units per world. Another number needs rounds of its own"
        out.append(Reason("units_added", text))
    if series.cap_usd is not None and cap is not None:
        left = series.cap_usd - await spent_elsewhere(db, series.id, existing)
        if cap > left + budget.EPSILON:
            text = f"All rounds together may cost ${series.cap_usd:.2f}, which leaves ${max(0.0, left):.2f}"
            out.append(Reason("series_cap", f"{text} for this one"))
    return out


def _hex(value: str) -> str:
    return str(value).removeprefix("sha256:")


async def _check_reasons(
    db: AsyncSession, study: LabStudy, pack: Any, stage: Stage, plan: _Plan
) -> list[Reason]:
    """The stage's instrument checks, on this commit and these settings."""
    needed = seams.required_checks(pack, stage)
    if needed is None:
        if stage in REGISTERED:
            return [Reason("checks_unavailable", "The instrument checks are not installed")]
        return []
    if not needed:
        return []
    query = (
        select(LabCheck)
        .where(
            LabCheck.check_id.in_(needed),
            (LabCheck.study_id == study.id) | LabCheck.study_id.is_(None),
        )
        .order_by(LabCheck.created_at)
    )
    here: dict[str, LabCheck] = {}
    elsewhere: set[str] = set()
    for row in (await db.execute(query)).scalars():
        if row.commit == plan.commit and row.settings_hash == plan.settings_hash:
            here[row.check_id] = row  # the newest wins
        else:
            elsewhere.add(row.check_id)
    out = []
    last_paid = await last_paid_stage(db, study.id)
    for check_id in needed:
        found = here.get(check_id)
        if found is not None and found.status in ("pass", "measured"):
            if old := outdated(check_id, found.created_at, last_paid):
                out.append(Reason("check_stale", old.removesuffix("."), check_id))
            elif gap := unseen(found, stage):
                out.append(Reason("check_not_run", gap, check_id))
            continue
        if found is not None and found.status == "fail":
            out.append(Reason("check_failed", f"Check {check_id} failed: {found.summary}", check_id))
        elif found is not None:
            text = f"Check {check_id} could not run: {found.summary}"
            out.append(Reason("check_not_run", text, check_id))
        elif check_id in elsewhere:
            text = f"Check {check_id} ran on other code or settings. Run it again"
            out.append(Reason("check_stale", text, check_id))
        else:
            out.append(Reason("check_not_run", f"Check {check_id} has not run", check_id))
    return out


async def checks_to_rerun(db: AsyncSession, study: LabStudy, stage: Stage) -> list[str]:
    """Checks that ``stage`` needs and that have not run on what is here now. A failed one is not among
    them: that is for a person to look into."""
    protocol = await current_protocol(db, study.id)
    if protocol is None:
        return []
    m = Manifest.model_validate(protocol.manifest)
    commit = await asyncio.to_thread(seams.code_commit)
    gate = Gate(False, [], 0, {}, None, STAGE_CLASS[stage])
    plan = _Plan(gate, protocol, commit=commit, settings_hash=seams.settings_hash(m))
    found = await _check_reasons(db, study, load_pack(m.pack.name), stage, plan)
    return [r.check_id for r in found if r.check_id and r.code in RERUN]


def _caps(
    m: Manifest, stage: Stage, existing: LabStage | None, max_usd: float | None, trial_usd: float | None
) -> tuple[float | None, float, list[Reason]]:
    """The stage's cap, one trial's worst case, and what is wrong with them."""
    planned = m.budget.stage_usd if isinstance(m.budget.stage_usd, int | float) else None
    cap = max_usd
    if cap is None:
        cap = existing.cap_usd if existing is not None else planned
    fixed = m.budget.trial_usd if isinstance(m.budget.trial_usd, int | float) else None
    before = existing.trial_cap_usd if existing is not None else None
    trial = trial_usd or before or fixed or DEFAULT_TRIAL_USD
    out = []
    if stage in REGISTERED:
        if planned is not None and cap is not None and cap > planned:
            out.append(Reason("cap_above_protocol", f"The protocol caps this stage at ${planned:.2f}"))
        if fixed is not None and trial != fixed:
            out.append(Reason("cap_above_protocol", f"The protocol caps a trial at ${fixed:.2f}"))
    if cap is None or not math.isfinite(cap) or cap <= 0:
        out.append(Reason("cap_missing", "Set a spending cap for this stage (--max-usd)"))
    elif cap < trial:
        out.append(
            Reason("cap_too_small", f"A cap of ${cap:.2f} has no room for one trial of up to ${trial:.2f}")
        )
    return cap, trial, out


async def _estimate(db: AsyncSession, study: LabStudy, stage: Stage, trials: int) -> dict[str, Any]:
    if stage == "scripted":
        return {"usd": 0.0, "basis": "scripted trials cost nothing"}
    query = select(func.count(), func.sum(LabTrial.cost_usd)).where(
        LabTrial.study_id == study.id, LabTrial.data_class == "pilot", LabTrial.state == "done"
    )
    n, total = (await db.execute(query)).one()
    if not n:
        return {"usd": None, "basis": NO_BASIS}
    mean = float(total or 0.0) / n
    return {
        "usd": mean * trials * RETRY_MARGIN,
        "basis": f"mean of {n} smoke and pilot trials, plus 30% for retries",
    }


# ------------------------------------------------------------------ starting and stopping
async def start_stage(
    db: AsyncSession,
    study: LabStudy,
    stage: Stage,
    units: int | None = None,
    repeat: int = 0,
    max_usd: float | None = None,
    idempotency_key: str | None = None,
    *,
    trial_usd: float | None = None,
    series: LabSeries | None = None,
    round_no: int | None = None,
) -> LabStage:
    """Start a stage, or take an interrupted one up again. Raises :class:`StageRefused`.

    Safe to call twice: a stage exists once per protocol and repeat, and the same
    ``idempotency_key`` returns the stage it started. ``LabStage.units`` counts units per world.

    With ``series`` it starts that series' round ``round_no`` (argus.research.rounds). A series that is
    not stored yet is stored with it, in the same transaction.
    """
    study_id = study.id
    if idempotency_key is not None:
        query = select(LabStage).where(
            LabStage.study_id == study_id, LabStage.idempotency_key == idempotency_key
        )
        known = (await db.execute(query)).scalar_one_or_none()
        if known is not None:
            if (known.stage, known.repeat) != (stage, repeat):
                raise Conflict("This Idempotency-Key was already used to start another stage")
            return known
    plan = await _examine(db, study, stage, units, repeat, max_usd, trial_usd, series)
    series_id = series.id if series is not None else None
    row = plan.existing
    if row is not None and row.state == "complete" and plan.units == row.units:
        if stage in REGISTERED or row.settings_hash == plan.settings_hash:
            return row
    if plan.gate.reasons or plan.protocol is None:
        raise StageRefused(plan.gate.reasons)
    protocol_id = plan.protocol.id
    try:
        if row is None:
            if series is not None:
                await _hold_series(db, series)
            row = LabStage(
                study_id=study_id,
                protocol_id=protocol_id,
                stage=stage,
                repeat=repeat,
                data_class=plan.gate.data_class,
                idempotency_key=idempotency_key,
                series_id=series_id,
                round_no=round_no,
            )
            db.add(row)
        row.state = "running"
        row.finished_at = None
        row.units = plan.units
        row.cap_usd = plan.gate.cap_usd
        row.trial_cap_usd = plan.trial_cap
        row.commit = plan.commit
        row.settings_hash = plan.settings_hash
        await db.flush()
        row.planned = await _add_trials(db, row, plan.trials)
        if study.status == "draft":
            study.status = "active"
        await db.commit()
    except IntegrityError:  # two starts at once: the other one won
        await db.rollback()
        row = await get_stage(db, protocol_id, stage, repeat)
        if series_id is not None and (row is None or row.series_id != series_id):
            raise RoundTaken(f"another start took round {round_no} or its place") from None
        if row is None:
            raise
    return row


async def _hold_series(db: AsyncSession, series: LabSeries) -> None:
    """Keep the series as it is until this transaction ends, so that no round starts after a stop."""
    if inspect(series).transient:
        db.add(series)
        await db.flush()  # the stage's row points at it
        return
    res = await db.execute(
        update(LabSeries)
        .where(LabSeries.id == series.id, LabSeries.state == "running")
        .values(updated_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    if not res.rowcount:  # type: ignore[attr-defined]
        await db.rollback()
        raise SeriesClosed("the series was stopped")


async def _add_trials(db: AsyncSession, row: LabStage, trials: list[TrialSpec]) -> int:
    """Insert what is planned and not there yet, after what is; the number of trials in the stage."""
    cell = (LabTrial.unit, LabTrial.arm, LabTrial.model_key, LabTrial.replicate)
    there = {tuple(r) for r in await db.execute(select(*cell).where(LabTrial.stage_id == row.id))}
    new = [t for t in trials if (t.unit, t.arm, t.model_key, t.replicate) not in there]
    if new:
        await db.execute(
            insert(LabTrial),
            [
                {
                    "study_id": row.study_id,
                    "protocol_id": row.protocol_id,
                    "stage_id": row.id,
                    "unit": t.unit,
                    "world": t.world,
                    "dataset": str(t.params.get("dataset") or ""),
                    "stratum": str(t.params.get("stratum") or "")[:80],
                    "arm": t.arm,
                    "provider": t.provider,
                    "model": t.model,
                    "model_key": t.model_key,
                    "replicate": t.replicate,
                    "seed": t.seed,
                    "data_seed": t.data_seed,
                    "order_index": len(there) + i,
                    "data_class": t.data_class,
                }
                for i, t in enumerate(new)
            ],
        )
    return len(there) + len(new)


async def stop_stage(
    db: AsyncSession, study: LabStudy, stage: Stage | None = None, repeat: int | None = None
) -> LabStage | None:
    """Stop leasing trials of the study's running stage; the ones under way finish.

    Returns the stopped stage, or None when none was running. Starting it again goes on from there. The
    rounds it belongs to stop with it.
    """
    query = select(LabStage).where(LabStage.study_id == study.id, LabStage.state == "running")
    if stage is not None:
        query = query.where(LabStage.stage == stage)
    if repeat is not None:
        query = query.where(LabStage.repeat == repeat)
    rows = (await db.execute(query.order_by(LabStage.created_at))).scalars().all()
    for row in rows:
        await _lock_series(db, row.series_id)
    for row in rows:
        row.state = "stopped"
        await _stop_series(db, row, "was stopped by hand")
    await db.commit()
    return rows[-1] if rows else None


async def _lock_series(db: AsyncSession, series_id: uuid.UUID | None) -> None:
    """Whoever changes a series and its stage takes the series first, so that two of them never wait for
    each other. SQLite has one writer and no row locks."""
    if series_id is not None:
        await db.execute(select(LabSeries.id).where(LabSeries.id == series_id).with_for_update())


async def _stop_series(db: AsyncSession, row: LabStage, why: str) -> None:
    """A series does not go past a round that stopped. ``why`` ends the sentence that starts with it."""
    if row.series_id is None:
        return
    await db.execute(
        update(LabSeries)
        .where(LabSeries.id == row.series_id, LabSeries.state.in_(SERIES_OPEN))
        .values(state="stopped", note=f"Round {row.round_no} {why}"[:2000])
        .execution_options(synchronize_session=False)
    )


async def running_ids(db: AsyncSession) -> list[uuid.UUID]:
    query = select(LabStage.id).where(LabStage.state == "running").order_by(LabStage.created_at)
    return list((await db.execute(query)).scalars())


async def halt(db: AsyncSession, stage_id: uuid.UUID, why: str = "was stopped") -> bool:
    """Stop one running stage, and the rounds it belongs to. True for the caller that stopped it."""
    await _lock_series(db, (await db.get_one(LabStage, stage_id)).series_id)
    res = await db.execute(
        update(LabStage)
        .where(LabStage.id == stage_id, LabStage.state == "running")
        .values(state="stopped")
        .execution_options(synchronize_session=False)
    )
    stopped = bool(res.rowcount)  # type: ignore[attr-defined]
    if stopped:
        await _stop_series(db, await db.get_one(LabStage, stage_id), why)
    await db.commit()
    return stopped


async def close_stage(
    db: AsyncSession, stage_id: uuid.UUID, *, now: Callable[[], datetime] = utcnow
) -> str | None:
    """Mark a stage complete once every trial has ended, and record its head hash for posting.

    The head hash goes to one caller, whichever closed the stage; everybody else gets None.
    """
    if any(await unfinished(db, stage_id)):
        return None
    res = await db.execute(
        update(LabStage)
        .where(LabStage.id == stage_id, LabStage.state != "complete")
        .values(state="complete", finished_at=now())
        .execution_options(synchronize_session=False)
    )
    if not res.rowcount:  # type: ignore[attr-defined]
        await db.commit()
        return None
    stage = await db.get_one(LabStage, stage_id, populate_existing=True)
    head = await head_hash(db, stage_id)
    if stage.data_class != "scripted":
        db.add(
            LabAnchor(
                study_id=stage.study_id, protocol_id=stage.protocol_id, stage=stage.stage, head_hash=head
            )
        )
    await db.commit()
    return head


async def cap_reached(db: AsyncSession, stage_id: uuid.UUID) -> bool:
    """Trials are left, none is running, and the cap of the stage or the study fits no more."""
    if (await db.get_one(LabStage, stage_id)).data_class == "scripted":
        return False
    pending, leased = await unfinished(db, stage_id)
    return pending and not leased and not await budget.has_room(db, stage_id)


# ------------------------------------------------------------------ reading
async def counts(db: AsyncSession, stage_id: uuid.UUID) -> dict[str, int]:
    """Trials by state, and how many done ones failed. No outcome is in here (blinding)."""
    query = (
        select(LabTrial.state, func.count(), func.count(LabTrial.failure))
        .where(LabTrial.stage_id == stage_id)
        .group_by(LabTrial.state)
    )
    out = {"pending": 0, "leased": 0, "done": 0, "void": 0, "failed": 0}
    for state, n, failed in await db.execute(query):
        out[state] = n
        out["failed"] += failed
    return out


@dataclass(frozen=True)
class Spread:
    """One arm's mean of a metric in each repeat. Repeats are compared, never added up."""

    world: str
    arm: str
    model_key: str
    metric: str
    means: tuple[float, ...]

    @property
    def low(self) -> float:
        return min(self.means)

    @property
    def high(self) -> float:
        return max(self.means)


async def pick_repeats(
    db: AsyncSession, protocol: LabProtocol, stage: Stage, n: int, settings_hash: str
) -> list[int]:
    """The numbers of the ``n`` repeats a run should have: those made with these settings, then new ones.

    A draft may be edited between two runs. Its earlier repeats stay as they were; the edited draft
    gets repeats, and so seeds, of its own.
    """
    if stage in REGISTERED:
        return list(range(n))
    query = select(LabStage.repeat, LabStage.settings_hash).where(
        LabStage.protocol_id == protocol.id, LabStage.stage == stage
    )
    rows = {row.repeat: row.settings_hash for row in await db.execute(query)}
    same = sorted(r for r, value in rows.items() if value == settings_hash)[:n]
    first = max(rows, default=-1) + 1
    return same + list(range(first, first + n - len(same)))


async def repeat_spread(db: AsyncSession, stage_ids: list[uuid.UUID]) -> list[Spread]:
    """Per arm and metric, the mean of each of these repeats, as scored when the trials ended."""
    query = (
        select(
            LabTrial.world,
            LabTrial.arm,
            LabTrial.model_key,
            LabScore.metric,
            LabStage.repeat,
            func.avg(LabScore.value),
        )
        .join(LabTrial, LabTrial.id == LabScore.trial_id)
        .join(LabStage, LabStage.id == LabTrial.stage_id)
        .where(
            LabStage.id.in_(stage_ids),
            LabStage.state == "complete",
            LabScore.value.is_not(None),
            LabScore.created_at <= LabTrial.finished_at,
        )
        .group_by(LabTrial.world, LabTrial.arm, LabTrial.model_key, LabScore.metric, LabStage.repeat)
        .order_by(LabScore.metric, LabTrial.world, LabTrial.model_key, LabTrial.arm, LabStage.repeat)
    )
    out: list[Spread] = []
    for world, arm, model_key, metric, _repeat, mean in await db.execute(query):
        last = out[-1] if out else None
        if last and (last.world, last.arm, last.model_key, last.metric) == (world, arm, model_key, metric):
            out[-1] = replace(last, means=(*last.means, float(mean)))
        else:
            out.append(Spread(world, arm, model_key, metric, (float(mean),)))
    return out
