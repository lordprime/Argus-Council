"""What the Lab's readers see: the pages, the HTTP API and the MCP tools show the same thing because
they all get it here.

Outcomes of a blinded stage stay out of every answer: no score, no raw output, no estimate. What is
left (progress, cost, failures, void trials) is what somebody needs to look after a running stage.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from argus.core.errors import ArgusError, Conflict, NotFound, ServiceUnavailable
from argus.research import manifest as manifests
from argus.research import seams, stages
from argus.research.api_models import (
    AnchorOut,
    ArmOut,
    AttemptOut,
    CheckOut,
    ChecksOut,
    ChecksSummaryOut,
    CleanRoomDiff,
    DeviationOut,
    EstimateOut,
    GateOut,
    LabStatusOut,
    MatrixCell,
    MatrixOut,
    NextStep,
    PackOut,
    PromptOut,
    ProtocolOut,
    ProtocolRef,
    ReasonOut,
    ResultRow,
    ResultsOut,
    SpendOut,
    StageInfo,
    StudyOut,
    StudySummary,
    TrialCounts,
    TrialOut,
    TrialRow,
    TrialsOut,
    TrustItem,
    VoidShare,
    WorkerOut,
)
from argus.research.blinding import is_blinded
from argus.research.blobs import get_blob, sha256_text
from argus.research.manifest import PILOT, Manifest
from argus.research.packs import base
from argus.research.packs.base import STAGES, Stage, UnknownPack, load_pack
from argus.research.record import head_hash, utc
from argus.research.tables import (
    LabAnchor,
    LabAttempt,
    LabCheck,
    LabDeviation,
    LabProtocol,
    LabResult,
    LabScore,
    LabStage,
    LabStudy,
    LabTrial,
    LabWorker,
)
from argus.services.features import LAB_WORKER_FRESH_S

API = "/api/v1/research"
CHECK_IDS = tuple(f"C{i}" for i in range(1, 14))
VOID_LIMIT = 0.02
NOUN: dict[str, str] = {
    "scripted": "scripted stage",
    "smoke": "smoke stage",
    "pilot": "pilot",
    "confirm": "confirmatory stage",
    "replicate": "replication",
}
# Reasons that are the next thing to do rather than something in the way of it.
_TO_DO: dict[str, NextStep] = {
    "model_unset": NextStep(code="finish_protocol", text="Finish the protocol: name a model"),
    "not_frozen": NextStep(code="freeze_protocol", text="Freeze the protocol"),
}


# ------------------------------------------------------------------ parts that may be missing
_GROUP = ("numpy", "scipy", "pyarrow")


def _of_the_group(exc: ModuleNotFoundError) -> bool:
    return (exc.name or "").split(".")[0] in _GROUP


@contextmanager
def lab_group() -> Iterator[None]:
    """Says in plain words that this installation lacks the Lab's dependency group."""
    try:
        yield
    except ModuleNotFoundError as exc:
        if not _of_the_group(exc):
            raise
        raise ServiceUnavailable(
            f"This server has no {str(exc.name).split('.')[0]}, which this part of the Lab needs. "
            "Install the dependency group 'lab' (uv sync --group lab)"
        ) from exc


def part(name: str, what: str) -> Any:
    """``argus.research.<name>``, or a plain refusal while that part is not installed."""
    with lab_group():
        if (mod := seams.module(name)) is None:
            raise ServiceUnavailable(f"This server cannot {what}: argus.research.{name} is not installed")
        return mod


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


# ------------------------------------------------------------------ finding things
async def own_study(db: AsyncSession, owner_id: uuid.UUID, study_id: uuid.UUID) -> LabStudy:
    study = await db.get(LabStudy, study_id)
    if study is None or study.owner_id != owner_id:
        raise NotFound("Study not found")
    return study


async def own_trial(db: AsyncSession, owner_id: uuid.UUID, trial_id: uuid.UUID) -> LabTrial:
    query = (
        select(LabTrial)
        .join(LabStudy, LabStudy.id == LabTrial.study_id)
        .where(LabTrial.id == trial_id, LabStudy.owner_id == owner_id)
    )
    trial = (await db.execute(query)).scalar_one_or_none()
    if trial is None:
        raise NotFound("Trial not found")
    return trial


async def the_protocol(db: AsyncSession, study: LabStudy) -> LabProtocol:
    protocol = await stages.current_protocol(db, study.id)
    if protocol is None:
        raise NotFound("This study has no protocol")
    return protocol


async def stage_rows(db: AsyncSession, study_id: uuid.UUID) -> list[LabStage]:
    """The study's stages in their order. After a protocol was edited, a stage may have been started
    again: the newest one counts, as it does for the results."""
    query = select(LabStage).where(LabStage.study_id == study_id).order_by(LabStage.created_at)
    query = query.execution_options(populate_existing=True)
    newest = {(r.stage, r.repeat): r for r in (await db.execute(query)).scalars()}
    return sorted(newest.values(), key=lambda r: (STAGES.index(r.stage), r.repeat))  # type: ignore[arg-type]


def latest(rows: Sequence[LabStage]) -> LabStage | None:
    """The stage a page opens on: the running one, else the last one reached."""
    return next((r for r in rows if r.state == "running"), rows[-1] if rows else None)


async def find_stage(db: AsyncSession, study: LabStudy, stage: Stage | None, repeat: int) -> LabStage | None:
    """The stage asked for, or without a name the latest one. None: nothing has been started yet."""
    rows = await stage_rows(db, study.id)
    if stage is None:
        return latest(rows)
    for r in rows:
        if (r.stage, r.repeat) == (stage, repeat):
            return r
    raise NotFound(f"The {NOUN[stage]}, repeat {repeat}, has not been started")


async def need_stage(db: AsyncSession, study: LabStudy, stage: Stage | None, repeat: int) -> LabStage:
    row = await find_stage(db, study, stage, repeat)
    if row is None:
        raise NotFound("No stage of this study has been started")
    return row


# ------------------------------------------------------------------ stages
def _info(row: LabStage, n: dict[str, int]) -> StageInfo:
    total = n["pending"] + n["leased"] + n["done"] + n["void"]
    pending = max(row.planned, total) - n["done"] - n["void"]
    return StageInfo.model_validate(
        {
            "stage": row.stage,
            "repeat": row.repeat,
            "state": row.state,
            "data_class": row.data_class,
            "planned": row.planned,
            **n,
            "cost_usd": row.spent_usd,
            "cap_usd": row.cap_usd,
            "units": row.units,
            "started_at": utc(row.created_at),
            "finished_at": utc(row.finished_at),
            "blinded": is_blinded(row, pending),
            "series_id": row.series_id,
            "round": row.round_no,
        }
    )


async def stage_info(db: AsyncSession, row: LabStage) -> StageInfo:
    return _info(row, await stages.counts(db, row.id))


async def stage_infos(db: AsyncSession, rows: Sequence[LabStage]) -> list[StageInfo]:
    query = (
        select(LabTrial.stage_id, LabTrial.state, func.count(), func.count(LabTrial.failure))
        .where(LabTrial.stage_id.in_([r.id for r in rows]))
        .group_by(LabTrial.stage_id, LabTrial.state)
    )
    found = {r.id: {"pending": 0, "leased": 0, "done": 0, "void": 0, "failed": 0} for r in rows}
    for stage_id, state, n, failed in await db.execute(query) if rows else ():
        found[stage_id][state] = n
        found[stage_id]["failed"] += failed
    return [_info(r, found[r.id]) for r in rows]


async def progress(db: AsyncSession, study_id: uuid.UUID) -> list[StageInfo]:
    """The stages to follow live: the running ones, else the latest."""
    rows = await stage_rows(db, study_id)
    running = [r for r in rows if r.state == "running"]
    return await stage_infos(db, running or [r for r in (latest(rows),) if r is not None])


async def named_stages(
    db: AsyncSession, study_id: uuid.UUID, keys: Iterable[tuple[str, int]]
) -> list[StageInfo]:
    wanted = set(keys)
    rows = [r for r in await stage_rows(db, study_id) if (r.stage, r.repeat) in wanted]
    return await stage_infos(db, rows)


# ------------------------------------------------------------------ studies
def packs() -> list[PackOut]:
    """The study packs of this installation. A pack that has not been built yet is left out."""
    out = []
    for key, name in base.STUDIES.items():
        if (pack := _pack(name)) is not None:
            out.append(PackOut(name=name, version=pack.version, title=pack.title, study_key=key))
    return out


def _pack(name: str) -> Any | None:
    try:
        return load_pack(name)
    except UnknownPack:
        return None
    except ModuleNotFoundError as exc:
        if (exc.name or "").startswith("argus."):
            return None
        raise


async def study_view(db: AsyncSession, study: LabStudy) -> StudyOut:
    rows = await stage_rows(db, study.id)
    infos = await stage_infos(db, rows)
    protocol = await the_protocol(db, study)
    now = latest(rows)
    current = next((i for r, i in zip(rows, infos, strict=True) if r is now), None)
    blocked, step = await _next(db, study, protocol, rows, infos)
    return StudyOut(
        id=study.id,
        key=study.key,
        name=study.name,
        pack=study.pack,
        description=study.description,
        status=study.status,
        arms=len(protocol.manifest.get("conditions") or {}),
        stage=current.stage if current else None,
        stage_state=current.state if current else "none",
        trials=TrialCounts(done=current.done, planned=current.planned, void=current.void)
        if current
        else TrialCounts(),
        cost_usd=study.spent_usd if rows else None,
        cap_usd=study.cap_usd,
        blocked=blocked,
        next_step=step,
        updated_at=max(
            _utc(at) for at in (study.updated_at, protocol.updated_at, *(r.updated_at for r in rows))
        ),
        stages=infos,
        protocol=ProtocolRef(
            version=protocol.version,
            frozen_at=utc(protocol.frozen_at),
            sha256=protocol.sha256 if protocol.frozen_at else None,
        ),
    )


async def summaries(db: AsyncSession, owner_id: uuid.UUID) -> list[StudySummary]:
    query = select(LabStudy).where(LabStudy.owner_id == owner_id).order_by(LabStudy.created_at)
    return [summary(await study_view(db, s)) for s in (await db.execute(query)).scalars().all()]


def summary(study: StudyOut) -> StudySummary:
    return StudySummary.model_validate(study.model_dump(include=set(StudySummary.model_fields)))


async def _next(
    db: AsyncSession,
    study: LabStudy,
    protocol: LabProtocol,
    rows: Sequence[LabStage],
    infos: Sequence[StageInfo],
) -> tuple[ReasonOut | None, NextStep]:
    """What stands in the study's way, if anything, and what to do now."""
    if (running := next((r for r in rows if r.state == "running"), None)) is not None:
        return None, NextStep(code="wait", text=f"The {NOUN[running.stage]} is running")
    if (series := await stages.open_series(db, study.id)) is not None:  # between two rounds
        done = sum(r.series_id == series.id for r in rows)
        return None, NextStep(code="wait", text=f"{done} of {series.rounds} rounds are done")
    stage: Stage
    if (stopped := next((r for r in rows if r.state == "stopped"), None)) is not None:
        stage, repeat, verb = stopped.stage, stopped.repeat, "Continue"  # type: ignore[assignment]
        if await stages.cap_reached(db, stopped.id):
            text = f"The {NOUN[stage]} reached its spending cap"
            step = NextStep(code="raise_cap", text=f"Raise the cap and continue the {NOUN[stage]}")
            return ReasonOut(code="cap_reached", text=text), step
    else:
        last = rows[-1].stage if rows else None
        if last in stages.REGISTERED:
            return None, await _after_the_last(db, study, rows[-1])
        stage = STAGES[STAGES.index(last) + 1] if last else STAGES[0]  # type: ignore[arg-type]
        repeat, verb = 0, "Run"
    try:
        gate = await stages.gate(db, study, stage, repeat=repeat)
    except (UnknownPack, ModuleNotFoundError) as exc:
        if isinstance(exc, ModuleNotFoundError) and not (exc.name or "").startswith("argus."):
            raise
        text = f"The study pack {study.pack} is not installed"
        return ReasonOut(code="pack_missing", text=text), NextStep(code="install_pack", text=text)
    reasons = [r for r in gate.reasons if r.code != "cap_missing"]  # asked for when the stage is started
    hard = [r for r in reasons if r.code not in _TO_DO and r.code != "checks_unavailable"]
    if any(r.code in _TO_DO for r in reasons):
        # While the protocol is a draft that is the thing to do; the checks come after it.
        if left := _pilot_left(protocol, stage):
            return None, NextStep(code="fill_pilot_values", text=f"Fill the protocol: {left} still to set")
        return None, next(_TO_DO[r.code] for r in reasons if r.code in _TO_DO)
    if hard or reasons:
        first = next((r for r in hard if r.check_id is None), (hard or reasons)[0])
        step = (
            NextStep(code="run_check", text=f"Run check {first.check_id}")
            if first.check_id and first.code != "check_failed"
            else NextStep(code="fix_check", text=f"Look into check {first.check_id}")
            if first.check_id
            else NextStep(code="fix", text=first.text)
        )
        return ReasonOut(code=first.code, text=first.text, check_id=first.check_id), step
    code = f"{verb.lower()}_{stage}"
    return None, NextStep(code=code, text=f"{verb} the {NOUN[stage]}")


def _pilot_left(protocol: LabProtocol, stage: Stage) -> int:
    """Values the pilot has to supply, once the study is past the pilot."""
    if stage not in stages.REGISTERED:
        return 0
    return len(manifests.pilot_values(Manifest.model_validate(protocol.manifest)))


async def _after_the_last(db: AsyncSession, study: LabStudy, row: LabStage) -> NextStep:
    computed = select(LabResult.id).where(
        LabResult.protocol_id == row.protocol_id,
        LabResult.stage == row.stage,
        LabResult.repeat == row.repeat,
        LabResult.kind != "correlation",
    )
    computed = computed.where(LabResult.series_id.is_(None))
    if (await db.execute(computed.limit(1))).first() is None:
        return NextStep(code="compute_results", text="Compute the results")
    if any(a.location is None for a in await _anchors(db, study.id)):
        return NextStep(code="post_anchor", text="Post the hash of the record outside")
    return NextStep(code="export_bundle", text="Export the evidence bundle")


# ------------------------------------------------------------------ the protocol
async def _anchors(db: AsyncSession, study_id: uuid.UUID) -> list[AnchorOut]:
    """Each recorded hash once. Rows are append-only, so the place it was posted at is a later row."""
    query = select(LabAnchor).where(LabAnchor.study_id == study_id).order_by(LabAnchor.created_at)
    out: dict[tuple[str, str], AnchorOut] = {}
    for a in (await db.execute(query)).scalars():
        known = out.get((a.stage, a.head_hash))
        if known is None:
            out[a.stage, a.head_hash] = AnchorOut(
                stage=a.stage,
                head_hash=a.head_hash,
                location=a.location,
                created_at=_utc(a.created_at),
            )
        elif a.location is not None:
            known.location = a.location
    return list(out.values())


async def add_anchor(
    db: AsyncSession, study: LabStudy, stage: str, location: str, head: str | None = None
) -> None:
    """Say where a recorded hash was posted. The hash itself is never taken from the caller."""
    known = [a for a in await _anchors(db, study.id) if a.stage == stage]
    if head is not None:
        known = [a for a in known if a.head_hash == head]
    elif waiting := [a for a in known if a.location is None]:
        known = waiting
    if not known:
        raise NotFound("There is no such recorded hash. The freeze and the end of each stage give one")
    if len(known) > 1:
        raise Conflict(
            f"{len(known)} hashes are recorded for this stage. Say which one was posted (head_hash)",
            details={"head_hashes": [a.head_hash for a in known]},
        )
    source = (
        await db.execute(
            select(LabAnchor.protocol_id)
            .where(LabAnchor.study_id == study.id, LabAnchor.head_hash == known[0].head_hash)
            .limit(1)
        )
    ).scalar()
    db.add(
        LabAnchor(
            study_id=study.id,
            protocol_id=source,
            stage=stage,
            head_hash=known[0].head_hash,
            location=location,
        )
    )
    await db.flush()


async def protocol_view(db: AsyncSession, study: LabStudy) -> ProtocolOut:
    protocol = await the_protocol(db, study)
    m = Manifest.model_validate(protocol.manifest)
    pack = load_pack(m.pack.name)
    pinned = protocol.prompt_hashes or m.prompts
    versions = select(LabProtocol.id).where(LabProtocol.study_id == study.id)
    # Of every version: a new draft must not make the record of the frozen one disappear.
    query = select(LabDeviation).where(LabDeviation.protocol_id.in_(versions))
    deviations = (await db.execute(query.order_by(LabDeviation.created_at))).scalars()
    return ProtocolOut(
        id=protocol.id,
        version=protocol.version,
        frozen_at=utc(protocol.frozen_at),
        sha256=protocol.sha256,
        commit=protocol.commit or None,
        image_digest=protocol.image_digest,
        deps_hash=protocol.deps_hash,
        anchor=protocol.anchor,
        manifest=protocol.manifest,
        pilot_values=manifests.pilot_values(m),
        prompts=[_prompt(name, text, pinned.get(name)) for name, text in sorted(pack.prompts().items())],
        clean_room_diff=clean_room_diff(m),
        deviations=[deviation_view(d) for d in deviations],
        anchors=await _anchors(db, study.id),
    )


def _prompt(name: str, text: str, pinned: str | None) -> PromptOut:
    key = sha256_text(text)
    named = (pinned or "").removeprefix("sha256:")
    return PromptOut(name=name, sha256=key, text=text, changed=named not in ("", PILOT, key))


def deviation_view(d: LabDeviation) -> DeviationOut:
    return DeviationOut(
        id=d.id,
        kind=d.kind,
        reason=d.reason,
        change=d.change,
        created_at=_utc(d.created_at),
    )


def clean_room_diff(m: Manifest) -> list[CleanRoomDiff]:
    """The settings in which the study's trials differ from the clean-room profile."""
    if (mod := seams.module("cleanroom")) is not None:
        try:
            return [CleanRoomDiff.model_validate(row) for row in mod.diff(m)]
        except (ValueError, ValidationError):
            pass  # a draft with values that do not fit yet: show what it declares
    declared = m.clean_room if isinstance(m.clean_room, dict) else {}
    return [CleanRoomDiff(path=path, profile=None, value=value) for path, value in _leaves(declared)]


def _leaves(value: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _leaves(v, f"{path}.{k}" if path else str(k))
    else:
        yield path, value


class ManifestRefused(ArgusError):
    """A manifest that is well formed and belongs to another study."""

    status_code = 422
    code = "validation_error"

    def __init__(self, path: Sequence[str], message: str) -> None:
        super().__init__(
            f"{'.'.join(path)}: {message}",
            details={"errors": [{"loc": ["manifest", *path], "msg": message, "type": "value_error"}]},
        )


def check_manifest(study: LabStudy, m: Manifest) -> None:
    if m.study != study.key:
        raise ManifestRefused(["study"], f"this study is {study.key!r}")
    if m.pack.name != study.pack:
        raise ManifestRefused(["pack", "name"], f"this study uses the pack {study.pack!r}")


async def gate_view(
    db: AsyncSession,
    study: LabStudy,
    stage: Stage,
    units: int | None,
    repeat: int,
    max_usd: float | None,
) -> GateOut:
    """``stages.gate`` before the caller has named a cap. That the cap is missing is then no reason to
    refuse: it is given with the start, which does refuse without one."""
    gate = await stages.gate(db, study, stage, units=units, repeat=repeat, max_usd=max_usd)
    reasons = [r for r in gate.reasons if max_usd is not None or r.code != "cap_missing"]
    return GateOut(
        can_start=not reasons,
        reasons=[ReasonOut(code=r.code, text=r.text, check_id=r.check_id) for r in reasons],
        trials=gate.trials,
        estimate=EstimateOut(**gate.estimate),
        cap_usd=gate.cap_usd,
        data_class=gate.data_class,
    )


# ------------------------------------------------------------------ trials
def _row(t: LabTrial, scores: dict[str, float | None] | None) -> dict[str, Any]:
    ended = t.state in ("done", "void")
    return {
        "id": t.id,
        "unit": t.unit,
        "world": t.world,
        "dataset": t.dataset,
        "stratum": t.stratum,
        "arm": t.arm,
        "model_key": t.model_key,
        "replicate": t.replicate,
        "order_index": t.order_index,
        "state": t.state,
        "failure": t.failure,
        "attempts": t.attempts,
        "cost_usd": t.cost_usd if ended or t.cost_usd else None,
        "data_class": t.data_class,
        "run_id": t.run_id,
        "finished_at": utc(t.finished_at),
        "scores": scores,
    }


async def _scores(db: AsyncSession, trial_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
    """Each trial's scores from its last scored attempt, by metric."""
    query = (
        select(LabScore.trial_id, LabScore.metric, LabScore.value, LabAttempt.number)
        .join(LabAttempt, LabAttempt.id == LabScore.attempt_id)
        .where(LabScore.trial_id.in_(trial_ids))
        .order_by(LabAttempt.number, LabScore.created_at)
    )
    out: dict[uuid.UUID, dict[str, Any]] = {}
    last: dict[uuid.UUID, int] = {}
    for trial_id, metric, value, number in await db.execute(query) if trial_ids else ():
        if last.get(trial_id) != number:
            out[trial_id], last[trial_id] = {}, number
        out[trial_id][metric] = value
    return out


async def trials_view(
    db: AsyncSession,
    row: LabStage | None,
    *,
    arms: Sequence[str] = (),
    model: str | None = None,
    world: str | None = None,
    dataset: str | None = None,
    state: str | None = None,
    limit: int = 50,
    after: int = -1,
) -> TrialsOut:
    """A page of a stage's trials, in the order they run. ``after`` is the last place of the page
    before: rows never move, so nothing is skipped or shown twice while the stage goes on."""
    if row is None:
        return TrialsOut(trials=[], next_cursor=None, total=0)
    wanted = [LabTrial.stage_id == row.id]
    if arms:
        wanted.append(LabTrial.arm.in_(arms))
    same = {
        LabTrial.model_key: model,
        LabTrial.world: world,
        LabTrial.dataset: dataset,
        LabTrial.state: state,
    }
    for column, value in same.items():
        if value:
            wanted.append(column == value)
    total = (await db.execute(select(func.count()).select_from(LabTrial).where(*wanted))).scalar_one()
    query = select(LabTrial).where(*wanted, LabTrial.order_index > after).order_by(LabTrial.order_index)
    found = (await db.execute(query.limit(limit + 1))).scalars().all()
    page, more = found[:limit], len(found) > limit
    # Asked after the page was read: a stage that finishes in between is open, never the reverse.
    closed = (await stage_info(db, row)).blinded
    scores = {} if closed else await _scores(db, [t.id for t in page])
    return TrialsOut(
        trials=[TrialRow.model_validate(_row(t, None if closed else scores.get(t.id))) for t in page],
        next_cursor=str(page[-1].order_index) if more else None,
        total=total,
    )


async def trial_view(db: AsyncSession, t: LabTrial) -> TrialOut:
    closed = (await stage_info(db, await db.get_one(LabStage, t.stage_id))).blinded
    query = select(LabAttempt).where(LabAttempt.trial_id == t.id).order_by(LabAttempt.number)
    attempts = (await db.execute(query)).scalars().all()
    # The raw output gives the outcome away as well as the score does.
    output = await get_blob(db, t.output_sha256) if t.output_sha256 and not closed else None
    return TrialOut.model_validate(
        {
            **_row(t, None if closed else (await _scores(db, [t.id])).get(t.id)),
            "seed": str(t.seed),
            "data_seed": str(t.data_seed),
            "output": output.decode(errors="replace") if output is not None else None,
            "row_hash": t.row_hash,
            "attempts_log": [
                AttemptOut(
                    number=a.number,
                    outcome=a.outcome,
                    category=a.category,
                    error=a.error,
                    cost_usd=a.cost_usd if a.finished_at else None,
                    served_models=[str(x) for x in a.served_models],
                    started_at=_utc(a.started_at),
                    finished_at=utc(a.finished_at),
                )
                for a in attempts
            ],
        }
    )


async def matrix_view(
    db: AsyncSession, study: LabStudy, row: LabStage | None, world: str | None, model: str | None
) -> MatrixOut:
    """One world and one model, by default the first of each: a cell is one trial, and never says how
    it came out."""
    if row is None:
        return MatrixOut(worlds=[], models=[], arms=[], units=[], cells=[], world=None, model=None)
    there = select(LabTrial.world, LabTrial.model_key, LabTrial.arm).where(LabTrial.stage_id == row.id)
    found = (await db.execute(there.distinct())).all()
    m = Manifest.model_validate((await db.get_one(LabProtocol, row.protocol_id)).manifest)
    worlds = _in_order(m.worlds, {r.world for r in found})
    models = _in_order([p.key for p in m.models], {r.model_key for r in found})
    arms = _in_order(m.conditions, {r.arm for r in found})
    world, model = world or next(iter(worlds), None), model or next(iter(models), None)
    query = (
        select(LabTrial.id, LabTrial.arm, LabTrial.unit, LabTrial.state, LabTrial.replicate)
        .where(LabTrial.stage_id == row.id, LabTrial.world == world, LabTrial.model_key == model)
        .order_by(LabTrial.unit, LabTrial.arm, LabTrial.replicate)
    )
    cells = [MatrixCell.model_validate(r, from_attributes=True) for r in await db.execute(query)]
    return MatrixOut(
        worlds=worlds,
        models=models,
        arms=[ArmOut(id=a, label=str(m.conditions.get(a, {}).get("label") or a)) for a in arms],
        units=list(dict.fromkeys(c.unit for c in cells)),
        cells=cells,
        world=world,
        model=model,
    )


def _in_order(planned: Iterable[str], found: set[str]) -> list[str]:
    """What is there, in the protocol's order."""
    first = [x for x in planned if x in found]
    return first + sorted(found - set(first))


# ------------------------------------------------------------------ results
async def results_view(db: AsyncSession, study: LabStudy, row: LabStage) -> ResultsOut:
    info = await stage_info(db, row)
    rows: list[LabResult] = []
    stale = False
    if not info.blinded:
        results = part("results", "read results")
        rows = await results.latest_results(db, study, row.stage, row.repeat, protocol_id=row.protocol_id)
        stale = await results.any_stale(db, row, rows)
    return ResultsOut(
        stage=info.stage,
        repeat=info.repeat,
        data_class=info.data_class,
        state=info.state,
        blinded=info.blinded,
        complete=info.state == "complete",
        void_share=await _void_shares(db, row),
        results=[_result(study, r) for r in rows],
        trust=await _trust(db, study, row, info),
        stale=stale,
    )


def _result(study: LabStudy, r: LabResult) -> ResultRow:
    q = r.query
    names = {
        "stage": r.stage,
        "repeat": r.repeat,
        "arm": q.get("arms") or [],
        "model": r.model_key if r.model_key != "all" else None,
        "world": q.get("world"),
        "dataset": q.get("dataset"),
    }
    url = urlencode({k: v for k, v in names.items() if v is not None}, doseq=True)
    # "rate:any_false_finding:B" is the rate of one condition; the pages draw it from 0 to 1.
    kind = r.contrast.split(":")[0] if r.kind == "descriptive" else r.kind
    return ResultRow(
        id=r.id,
        kind=kind,
        contrast=r.contrast,
        label=r.label if r.kind == "descriptive" else f"{r.contrast}. {r.label}",
        model_key=r.model_key,
        estimate=r.estimate,
        ci_low=r.ci_low,
        ci_high=r.ci_high,
        p_value=r.p_value,
        p_adjusted=r.p_adjusted,
        n=r.n,
        data_class=r.data_class,  # type: ignore[arg-type]
        method=str(r.detail.get("method") or ""),
        detail=r.detail,
        trial_set_hash=r.trial_set_hash,
        trial_ids_url=f"{API}/studies/{study.id}/trials?{url}",
    )


async def _void_shares(db: AsyncSession, row: LabStage) -> list[VoidShare]:
    query = (
        select(LabTrial.arm, LabTrial.model_key, LabTrial.state, func.count())
        .where(LabTrial.stage_id == row.id)
        .group_by(LabTrial.arm, LabTrial.model_key, LabTrial.state)
    )
    all_, void = Counter[tuple[str, str]](), Counter[tuple[str, str]]()
    for arm, model, state, n in await db.execute(query):
        all_[arm, model] += n
        void[arm, model] += n if state == "void" else 0
    several = len({model for _, model in all_}) > 1
    return [
        VoidShare(condition=f"{arm}, {model}" if several else arm, share=void[arm, model] / n)
        for (arm, model), n in sorted(all_.items())
    ]


async def _trust(db: AsyncSession, study: LabStudy, row: LabStage, info: StageInfo) -> list[TrustItem]:
    """Why a number may be believed, or not: read from the record each time, never stored."""
    protocol = await db.get_one(LabProtocol, row.protocol_id)
    return [
        await _trust_frozen(db, protocol, row),
        await _trust_checks(db, study, protocol, row),
        await _trust_void(db, row, info),
        await _trust_model(db, row),
        await _trust_deviations(db, protocol),
        await _trust_anchor(db, study, protocol, row),
    ]


def _trust_item(key: str, label: str, state: Any, detail: str | None = None) -> TrustItem:
    return TrustItem(key=key, label=label, state=state, detail=detail)


async def _trust_frozen(db: AsyncSession, protocol: LabProtocol, row: LabStage) -> TrustItem:
    item = ("frozen", "Protocol frozen before the first trial")
    if row.stage not in stages.REGISTERED:
        return _trust_item(*item, "pending", "This stage comes before the freeze")
    first = (
        select(func.min(LabAttempt.started_at))
        .join(LabTrial, LabTrial.id == LabAttempt.trial_id)
        .where(LabTrial.stage_id == row.id)
    )
    began = utc((await db.execute(first)).scalar())
    frozen = utc(protocol.frozen_at)
    if frozen is None or (began is not None and began < frozen):
        return _trust_item(*item, "no", "The first trial ran before the freeze")
    return _trust_item(*item, "yes", f"Frozen {frozen:%Y-%m-%d %H:%M} UTC")


async def _trust_checks(db: AsyncSession, study: LabStudy, protocol: LabProtocol, row: LabStage) -> TrustItem:
    item = ("checks", "Checks passed on this commit")
    pack = _pack(study.pack)
    needed = seams.required_checks(pack, row.stage) if pack is not None else None
    if needed is None:
        return _trust_item(*item, "pending", "The instrument checks are not installed")
    query = (
        select(LabCheck.check_id, LabCheck.status)
        .where(
            (LabCheck.study_id == study.id) | LabCheck.study_id.is_(None),
            LabCheck.check_id.in_(needed),
            LabCheck.commit == row.commit,
            LabCheck.settings_hash == row.settings_hash,
        )
        .order_by(LabCheck.created_at)
    )
    newest = {check_id: status for check_id, status in await db.execute(query)}
    if failed := [i for i in needed if newest.get(i) == "fail"]:
        return _trust_item(*item, "no", f"Failed: {', '.join(failed)}")
    if missing := [i for i in needed if newest.get(i) not in ("pass", "measured")]:
        return _trust_item(*item, "pending", f"Not run for this stage: {', '.join(missing)}")
    return _trust_item(*item, "yes", f"{', '.join(needed) or 'None needed'} on {row.commit[:12]}")


async def _trust_void(db: AsyncSession, row: LabStage, info: StageInfo) -> TrustItem:
    item = ("void", "Void trials under 2%")
    over = [v for v in await _void_shares(db, row) if v.share > VOID_LIMIT]
    if over:
        text = "; ".join(f"{v.condition}: {100 * v.share:.1f}%" for v in over)
        return _trust_item(*item, "no", text)
    if info.state != "complete":
        return _trust_item(*item, "pending", "The stage is not complete")
    return _trust_item(*item, "yes", f"{info.void} of {info.planned}")


async def _trust_model(db: AsyncSession, row: LabStage) -> TrustItem:
    item = ("model", "Served model as planned")
    if row.data_class == "scripted":
        return _trust_item(*item, "yes", "Scripted: no language model was asked")
    query = (
        select(LabTrial.model, LabTrial.model_key, LabAttempt.served_models)
        .join(LabAttempt, (LabAttempt.trial_id == LabTrial.id) & (LabAttempt.number == LabTrial.attempts))
        .where(LabTrial.stage_id == row.id, LabTrial.state == "done")
    )
    other: Counter[str] = Counter()
    silent = seen = 0
    for model, key, served in await db.execute(query):
        seen += 1
        silent += not served
        other.update({str(s) for s in served} - {model, key})
    if other:
        text = ", ".join(f"{name} in {n} trials" for name, n in other.most_common(3))
        return _trust_item(*item, "no", f"Another model answered: {text}")
    if silent or not seen:
        text = f"{silent} of {seen} trials did not record who answered" if seen else "No trial has ended"
        return _trust_item(*item, "pending", text)
    return _trust_item(*item, "yes", f"{seen} trials")


async def _trust_deviations(db: AsyncSession, protocol: LabProtocol) -> TrustItem:
    item = ("deviations", "No deviations from the protocol")
    if protocol.frozen_at is None:
        return _trust_item(*item, "pending", "The protocol is a draft")
    query = select(LabDeviation.kind, func.count()).where(LabDeviation.protocol_id == protocol.id)
    kinds = {kind: n for kind, n in await db.execute(query.group_by(LabDeviation.kind))}
    if not kinds:
        return _trust_item(*item, "yes", "None recorded")
    text = f"{sum(kinds.values())} recorded"
    return _trust_item(*item, "no", text + (", results were opened early" if kinds.get("unblind") else ""))


async def _trust_anchor(db: AsyncSession, study: LabStudy, protocol: LabProtocol, row: LabStage) -> TrustItem:
    """The hash given when the stage ended must still be the hash of its trials, and be posted."""
    item = ("anchor", "Outside anchor")
    if row.data_class == "scripted":
        return _trust_item(*item, "pending", "Scripted stages are not anchored")
    if row.state != "complete":
        return _trust_item(*item, "pending", "The hash is made when the stage is complete")
    head = await head_hash(db, row.id)
    anchors = await _anchors(db, study.id)
    mine = next((a for a in anchors if (a.stage, a.head_hash) == (row.stage, head)), None)
    if mine is None:
        return _trust_item(*item, "no", "The trials no longer give the hash recorded when the stage ended")
    needed = [mine]
    if row.stage in stages.REGISTERED:
        needed += [a for a in anchors if (a.stage, a.head_hash) == ("freeze", protocol.sha256)]
    if any(a.location is None for a in needed):
        return _trust_item(*item, "pending", "The hash is not posted outside yet")
    return _trust_item(*item, "yes", mine.location)


# ------------------------------------------------------------------ checks and status
async def checks_view(sessionmaker: Any, study: LabStudy | None = None) -> ChecksOut:
    """All checks as they stand on the running code and the study's settings."""
    commit = await asyncio.to_thread(seams.code_commit)
    why = "The instrument checks are not installed"
    try:
        mod = seams.module("checks")
        found = await mod.stored_checks(sessionmaker, study) if mod is not None else None
    except ModuleNotFoundError as exc:
        if not _of_the_group(exc):
            raise
        found, why = None, "The dependency group 'lab' is not installed"
    key = None
    if study is not None:
        async with sessionmaker() as s:
            protocol = await the_protocol(s, study)
        key = seams.settings_hash(Manifest.model_validate(protocol.manifest))
    if found is None:
        rows = [_not_run(i, why) for i in CHECK_IDS]
    else:
        rows = [
            CheckOut(
                id=r.id,
                name=r.name,
                passes_when=r.passes_when,
                status=r.status,
                summary=r.summary,
                evidence=r.evidence or None,
                ran_at=utc(r.ran_at),
                commit=r.commit,
            )
            for r in found
        ]
    return ChecksOut(commit=commit, settings_hash=key, checks=rows)


def _not_run(check_id: str, why: str) -> CheckOut:
    return CheckOut(
        id=check_id,
        name=check_id,
        passes_when="",
        status="not_run",
        summary=why,
        evidence=None,
        ran_at=None,
        commit=None,
    )


async def worker_status(db: AsyncSession, now: datetime | None = None) -> WorkerOut:
    """All workers that reported lately, taken together; the last one seen when none did."""
    fresh = (now or datetime.now(UTC)) - timedelta(seconds=LAB_WORKER_FRESH_S)
    rows = list((await db.execute(select(LabWorker).order_by(LabWorker.seen_at.desc()).limit(100))).scalars())
    live = [w for w in rows if w.seen_at.replace(tzinfo=w.seen_at.tzinfo or UTC) > fresh]
    busy = sum(w.busy for w in live)
    return WorkerOut(
        state="offline" if not live else "busy" if busy else "idle",
        busy=busy,
        slots=sum(w.slots for w in live),
        seen_at=utc(rows[0].seen_at) if rows else None,
    )


async def month_spend(db: AsyncSession, owner_id: uuid.UUID, now: datetime | None = None) -> float:
    """What this account's trials cost since the first of the month (UTC), every attempt counted."""
    start = (now or datetime.now(UTC)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    query = (
        select(func.sum(LabAttempt.cost_usd))
        .join(LabTrial, LabTrial.id == LabAttempt.trial_id)
        .join(LabStudy, LabStudy.id == LabTrial.study_id)
        .where(LabStudy.owner_id == owner_id, LabAttempt.started_at >= start)
    )
    return float((await db.execute(query)).scalar() or 0.0)


async def status_view(db: AsyncSession, sessionmaker: Any, owner_id: uuid.UUID) -> LabStatusOut:
    checks = await checks_view(sessionmaker)
    by = {s: [c.id for c in checks.checks if c.status == s] for s in ("fail", "not_run", "stale")}
    unknown = by["not_run"] + by["stale"]
    return LabStatusOut(
        commit=checks.commit,
        dirty=await asyncio.to_thread(seams.tree_dirty),
        worker=await worker_status(db),
        # Caps belong to stages and studies. There is none for a month, so there is none to show.
        spend=SpendOut(month_usd=await month_spend(db, owner_id), cap_usd=None),
        checks=ChecksSummaryOut(
            passed=len(checks.checks) - len(by["fail"]) - len(unknown),
            total=len(checks.checks),
            failed=by["fail"],
            not_run=[c.id for c in checks.checks if c.id in unknown],
        ),
    )


# ------------------------------------------------------------------ what a coding agent may read
@dataclass(frozen=True)
class McpTool:
    name: str
    title: str
    description: str
    properties: dict[str, Any]
    required: tuple[str, ...] = ()

    def listed(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": {
                "type": "object",
                "properties": self.properties,
                "required": list(self.required),
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True},
        }


_STUDY = {"type": "string", "description": "The study's key or id"}
MCP_TOOLS = (
    McpTool(
        "lab_status",
        "Show Lab progress",
        "Read how far your Lab studies are: stages, trials, cost, what is blocked and the data class of "
        "every stage. It cannot start, stop or freeze anything.",
        {"study": {**_STUDY, "description": "Only this study (key or id)"}},
    ),
    McpTool(
        "lab_results",
        "Read Lab results",
        "Read the computed results of one stage of a study, with their data class and why they may be "
        "trusted. Scripted results come from code and not from a language model. Results of a "
        "confirmatory stage are closed until it is complete.",
        {
            "study": _STUDY,
            "stage": {"type": "string", "enum": list(STAGES), "description": "Default: the latest"},
            "repeat": {"type": "integer", "minimum": 0},
        },
        ("study",),
    ),
)
_CLASS = {
    "scripted": "scripted: known behaviour from code, no language model was asked",
    "pilot": "pilot: used to set up the study, never pooled with the main result",
    "confirmatory": "confirmatory: run under the frozen protocol",
    "replication": "replication: fresh units and seeds, or another model",
}
_ID = re.compile(r"[0-9a-fA-F-]{32,36}")


async def _study_named(db: AsyncSession, owner_id: uuid.UUID, name: Any) -> LabStudy:
    if isinstance(name, str) and name:
        if (study := await stages.find_study(db, name, owner_id)) is not None:
            return study
        if _ID.fullmatch(name):
            try:
                return await own_study(db, owner_id, uuid.UUID(name))
            except ValueError:
                pass
    raise NotFound("Study not found")


async def mcp_call(db: AsyncSession, owner_id: uuid.UUID, name: str, args: dict[str, Any]) -> dict[str, Any]:
    known = next(t for t in MCP_TOOLS if t.name == name)
    if extra := sorted(set(args) - set(known.properties)):
        raise ArgusError(f"Unknown arguments: {', '.join(extra)}")
    with lab_group():
        return await (_mcp_status if name == "lab_status" else _mcp_results)(db, owner_id, args)


async def _mcp_status(db: AsyncSession, owner_id: uuid.UUID, args: dict[str, Any]) -> dict[str, Any]:
    if args.get("study") is not None:
        wanted = [await _study_named(db, owner_id, args["study"])]
    else:
        query = select(LabStudy).where(LabStudy.owner_id == owner_id).order_by(LabStudy.created_at)
        wanted = list((await db.execute(query)).scalars())
    out = []
    for study in wanted:
        view = await study_view(db, study)
        now = next((i for i in view.stages if (i.stage, i.state) == (view.stage, view.stage_state)), None)
        body = view.model_dump(mode="json", exclude={"description", "arms", "status"})
        out.append({**body, "data_class": _CLASS[now.data_class] if now else "none: nothing has run yet"})
    worker = await worker_status(db)
    return {"worker": worker.model_dump(mode="json"), "studies": out}


async def _mcp_results(db: AsyncSession, owner_id: uuid.UUID, args: dict[str, Any]) -> dict[str, Any]:
    stage, repeat = args.get("stage"), args.get("repeat") or 0
    if stage is not None and stage not in STAGES:
        raise ArgusError(f"stage must be one of: {', '.join(STAGES)}")
    if isinstance(repeat, bool) or not isinstance(repeat, int) or not 0 <= repeat < 1000:
        raise ArgusError("repeat must be a whole number from 0")
    study = await _study_named(db, owner_id, args.get("study"))
    row = await need_stage(db, study, stage, repeat)
    view = await results_view(db, study, row)
    body = view.model_dump(mode="json", exclude={"results": {"__all__": {"detail", "trial_ids_url"}}})
    note = None
    if view.blinded:
        note = "Closed until every trial of this confirmatory stage has ended"
    elif not view.results:
        note = "No results have been computed for this stage"
    elif view.stale:
        note = "The trials changed after these results were computed"
    return {"study": study.key, **body, "data_class": _CLASS[view.data_class], "note": note}
