"""Several rounds of a study with one start.

A round is an ordinary stage: ``stages.start_stage`` plans it, refuses it and starts it, with seeds of its
own. What is added here is the order of the rounds, one cap over all of them, and going on by itself. A
round starts when the one before it is complete, so two rounds never spend at the same time and the cap
of the next one is what the others have really left.

Rounds show how much a result moves between runs. They are never added up into a larger sample, and
rounds after a confirmatory one are replications. Functions that write commit their own transaction.
"""

from __future__ import annotations

import asyncio
import inspect
import math
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from argus.core.errors import ArgusError, Conflict, NotFound
from argus.core.logging import get_logger
from argus.db.base import utcnow
from argus.db.session import Database
from argus.research import budget, manifest, notify, queue, seams, stages
from argus.research.assign import units_per_world
from argus.research.manifest import Manifest
from argus.research.offload import in_thread
from argus.research.packs.base import STAGE_CLASS, STAGES, DataClass, Stage, load_pack, same_items
from argus.research.stages import NO_BASIS, REGISTERED, SERIES_OPEN, Reason, RoundTaken, StageRefused
from argus.research.tables import LabProtocol, LabSeries, LabStage, LabStudy

log = get_logger(__name__)

MAX_ROUNDS = 100
_QUIET = {"synchronize_session": False}
# Reasons against a later round that the rounds before it take away.
_PASSING = ("confirm_first", "stage_running", "stage_behind", "rounds_running", *stages.RERUN)


@dataclass(frozen=True)
class PlannedRound:
    number: int
    stage: Stage
    repeat: int
    data_class: DataClass
    trials: int


@dataclass
class Preview:
    """What a start would do, and everything in its way."""

    can_start: bool
    reasons: list[Reason]
    rounds: list[PlannedRound]
    trials_total: int
    estimate: dict[str, Any]  # {"usd": float | None, "basis": str}, for all rounds
    cap_usd: float | None  # all rounds together; None: only each round has a cap, or none is needed
    round_usd: float | None
    units: int  # per world, in the first round
    departs: dict[str, Any] = field(default_factory=dict)  # from a frozen protocol, with a reason


@dataclass
class Step:
    """What one look at a series did."""

    stage: LabStage | None = None  # the round this call started
    ended: LabSeries | None = None  # the series, when this call finished or stopped it


def stage_of(first: Stage, number: int) -> Stage:
    """The stage of round ``number``: the confirmatory stage runs once, further rounds replicate it."""
    return "replicate" if first == "confirm" and number > 1 else first


# ------------------------------------------------------------------ finding them
async def members(db: AsyncSession, series: LabSeries) -> list[LabStage]:
    """The rounds that have started, in their order."""
    query = select(LabStage).where(LabStage.series_id == series.id).order_by(LabStage.round_no)
    return list((await db.execute(query.execution_options(populate_existing=True))).scalars())


async def of_study(db: AsyncSession, study_id: uuid.UUID) -> list[LabSeries]:
    """The study's series, the newest first."""
    query = select(LabSeries).where(LabSeries.study_id == study_id)
    query = query.order_by(LabSeries.created_at.desc(), LabSeries.id)
    return list((await db.execute(query.execution_options(populate_existing=True))).scalars())


async def waiting(db: AsyncSession) -> list[tuple[uuid.UUID, datetime | None]]:
    """Open series in which no round is running, and when the last round ended: somebody has to go on."""
    running = select(LabStage.series_id).where(LabStage.state == "running", LabStage.series_id.is_not(None))
    query = (
        select(LabSeries.id, func.max(LabStage.finished_at))
        .outerjoin(LabStage, LabStage.series_id == LabSeries.id)
        .where(LabSeries.state.in_(SERIES_OPEN), LabSeries.id.not_in(running))
        .group_by(LabSeries.id, LabSeries.created_at)
        .order_by(LabSeries.created_at)
    )
    return [(row[0], row[1]) for row in await db.execute(query)]


async def fresh(db: AsyncSession, series_id: uuid.UUID) -> LabSeries:
    row = await db.get(LabSeries, series_id, populate_existing=True)
    if row is None:
        raise NotFound("Rounds not found")
    return row


def shares_items(series: LabSeries, pack: Any) -> bool:
    """Whether at least the rounds of one stage put the same items to the test."""
    return same_items(pack, stage_of(series.stage, 2))  # type: ignore[arg-type]


# ------------------------------------------------------------------ caps
def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def _caps(
    m: Manifest, stage: Stage, max_usd: float | None, round_usd: float | None
) -> tuple[float | None, float | None]:
    """The cap of all rounds together and of one, from the start or else from the protocol."""
    if stage == "scripted":
        return None, None
    total = max_usd if max_usd is not None else _number(m.budget.total_usd)
    return total, round_usd if round_usd is not None else _number(m.budget.stage_usd)


def _least(*caps: float | None) -> float | None:
    return min((c for c in caps if c is not None), default=None)


async def _round_cap(db: AsyncSession, series: LabSeries, stage: LabStage | None) -> float | None:
    """What one round may cost: its own cap, and no more than the other rounds leave of the whole."""
    left = None
    if series.cap_usd is not None:
        left = series.cap_usd - await stages.spent_elsewhere(db, series.id, stage)
    return _least(series.round_usd, left)


async def _next_cap(db: AsyncSession, series: LabSeries) -> float | None:
    """The cap of a round that has not started, or a refusal when the others left too little."""
    if series.stage == "scripted":
        return None
    cap = await _round_cap(db, series, None)
    m = Manifest.model_validate((await db.get_one(LabProtocol, series.protocol_id)).manifest)
    worst = series.trial_usd or _number(m.budget.trial_usd) or stages.DEFAULT_TRIAL_USD
    if series.cap_usd is not None and cap is not None and cap + budget.EPSILON < worst:
        spent = await stages.spent_elsewhere(db, series.id, None)
        text = (
            f"The rounds so far cost ${spent:.2f} of the ${series.cap_usd:.2f} for all of them. "
            f"What is left has no room for one trial of up to ${worst:.2f}"
        )
        raise StageRefused([Reason("series_cap", text)])
    return cap


def _money_reasons(m: Manifest, registered: bool, total: float | None, asked: float | None) -> list[Reason]:
    """What is wrong with the cap of all rounds. The cap of one round is judged with its stage."""
    planned = _number(m.budget.total_usd)
    if registered and asked is not None and planned is not None and asked > planned:
        return [Reason("cap_above_protocol", f"The protocol caps all rounds together at ${planned:.2f}")]
    if total is not None and (not math.isfinite(total) or total <= 0):
        return [Reason("cap_missing", "Set a spending cap for these rounds (--max-usd)")]
    return []


# ------------------------------------------------------------------ before the start
async def _next_repeat(db: AsyncSession, protocol_id: uuid.UUID, stage: Stage) -> int:
    """A number nobody has used. A round never takes over a stage that was started without it."""
    query = select(func.max(LabStage.repeat))
    query = query.where(LabStage.protocol_id == protocol_id, LabStage.stage == stage)
    last = (await db.execute(query)).scalar()
    return 0 if last is None else last + 1


async def _registered_rounds(db: AsyncSession, protocol_id: uuid.UUID, but: uuid.UUID | None = None) -> int:
    query = select(func.count()).where(LabStage.protocol_id == protocol_id, LabStage.stage.in_(REGISTERED))
    if but is not None:
        query = query.where(LabStage.series_id.is_(None) | (LabStage.series_id != but))
    return int((await db.execute(query)).scalar() or 0)


def _planned_count(protocol: LabProtocol, m: Manifest, stage: str) -> int | None:
    """The number of rounds a frozen protocol fixes, or None where it fixes none."""
    if protocol.frozen_at is None or m.rounds is None or stage not in REGISTERED:
        return None
    return m.rounds.count if m.rounds.stage in REGISTERED else None


def _beyond(fixed: int | None, after: int) -> str:
    return (
        f"The protocol plans {fixed} rounds and this would make {after}. "
        "That is a deviation from it, which needs a reason"
    )


def _whole(count: int) -> int:
    if not 1 <= count <= MAX_ROUNDS:
        raise ArgusError(f"Ask for 1 to {MAX_ROUNDS} rounds")
    return count


async def preview(
    db: AsyncSession,
    study: LabStudy,
    stage: Stage,
    count: int,
    *,
    units: int | None = None,
    max_usd: float | None = None,
    round_usd: float | None = None,
    trial_usd: float | None = None,
    reason: str = "",
) -> Preview:
    """What ``count`` rounds would be and cost, and every reason why the first cannot start or a later one
    never could."""
    _whole(count)
    if stage not in STAGES:
        raise NotFound(f"No stage is called {stage!r}. Stages: {', '.join(STAGES)}")
    protocol = await stages.current_protocol(db, study.id)
    if protocol is None:
        gate = await stages.gate(db, study, stage)
        return Preview(False, gate.reasons, [], 0, gate.estimate, None, None, units or 0)
    m = Manifest.model_validate(protocol.manifest)
    total, each = _caps(m, stage, max_usd, round_usd)
    first = await _next_repeat(db, protocol.id, stage)
    reasons = _money_reasons(m, stage in REGISTERED, total, max_usd)
    if stage == "confirm" and first:
        first = 0
        text = (
            "The confirmatory stage has started already and runs once. Further rounds are --stage replicate"
        )
        reasons.append(Reason("confirm_started", text))
    fixed = _planned_count(protocol, m, stage)
    after = await _registered_rounds(db, protocol.id) + count
    if fixed is not None and after > fixed and not reason.strip():
        reasons.append(Reason("rounds_above_protocol", _beyond(fixed, after)))

    kw: dict[str, Any] = {"max_usd": _least(total, each), "trial_usd": trial_usd}
    gate = await stages.gate(db, study, stage, units=units, repeat=first, **kw)
    reasons += [r for r in gate.reasons if r.code not in {k.code for k in reasons}]
    rounds = [PlannedRound(1, stage, first, gate.data_class, gate.trials)]
    estimates = [gate.estimate]
    if count > 1 and stage_of(stage, 2) == stage:
        rounds += [replace(rounds[0], number=i + 1, repeat=first + i) for i in range(1, count)]
        estimates *= count
    elif count > 1:
        later = await _next_repeat(db, protocol.id, "replicate")
        follow = await stages.gate(db, study, "replicate", repeat=later, **kw)
        known = {(r.code, r.text) for r in reasons}
        reasons += [
            Reason(r.code, f"Rounds after the first: {r.text}", r.check_id)
            for r in follow.reasons
            if r.code not in _PASSING and (r.code, r.text) not in known
        ]
        rounds += [
            PlannedRound(i + 1, "replicate", later + i - 1, follow.data_class, follow.trials)
            for i in range(1, count)
        ]
        estimates += [follow.estimate] * (count - 1)
    costs = [e["usd"] for e in estimates]
    usd = None if None in costs else sum(costs)
    return Preview(
        can_start=not reasons,
        reasons=reasons,
        rounds=rounds,
        trials_total=sum(r.trials for r in rounds),
        estimate={"usd": usd, "basis": gate.estimate["basis"] if usd is not None else NO_BASIS},
        departs={"rounds.count": {"protocol": fixed, "now": after}} if fixed and after > fixed else {},
        cap_usd=total,
        round_usd=each,
        units=units if units is not None else units_per_world(m, stage),
    )


# ------------------------------------------------------------------ starting
async def start(
    db: AsyncSession,
    study: LabStudy,
    stage: Stage,
    count: int,
    *,
    units: int | None = None,
    max_usd: float | None = None,
    round_usd: float | None = None,
    trial_usd: float | None = None,
    idempotency_key: str | None = None,
    reason: str = "",
) -> LabSeries:
    """Start ``count`` rounds: the series and its first round are stored together, or neither is.

    Raises :class:`argus.research.stages.StageRefused`. The same ``idempotency_key`` gives back the
    series it started. ``reason`` is needed, and recorded, where a frozen protocol plans fewer rounds.
    """
    caps = {"max_usd": max_usd, "round_usd": round_usd, "trial_usd": trial_usd}
    study_id = study.id
    for _ in range(5):
        if idempotency_key is not None:
            key = (LabSeries.study_id == study_id, LabSeries.idempotency_key == idempotency_key)
            known = (await db.execute(select(LabSeries).where(*key))).scalar_one_or_none()
            if known is not None:
                if (known.stage, known.rounds - known.added_rounds) != (stage, count):
                    raise Conflict("This Idempotency-Key was already used to start other rounds")
                return known
        study = await db.get_one(LabStudy, study_id, populate_existing=True)
        found = await preview(db, study, stage, count, units=units, reason=reason, **caps)
        if found.reasons:
            raise StageRefused(found.reasons)
        protocol = await stages.current_protocol(db, study_id)
        assert protocol is not None  # the preview would have refused
        series = LabSeries(
            id=uuid.uuid4(),
            study_id=study_id,
            protocol_id=protocol.id,
            stage=stage,
            rounds=count,
            added_rounds=0,
            state="running",
            units=found.units,
            cap_usd=found.cap_usd,
            round_usd=found.round_usd,
            trial_usd=trial_usd if stage != "scripted" else None,
            settings_hash=seams.settings_hash(Manifest.model_validate(protocol.manifest)),
            idempotency_key=idempotency_key,
        )
        try:
            if found.departs:
                change = {"series": str(series.id), **found.departs}
                await manifest.deviate(db, protocol.id, reason, change)
            await stages.start_stage(
                db,
                study,
                stage,
                units=units,
                repeat=found.rounds[0].repeat,
                max_usd=_least(found.cap_usd, found.round_usd),
                trial_usd=trial_usd,
                series=series,
                round_no=1,
            )
        except RoundTaken:  # another start at the same moment: look again, and say what is in the way
            await db.rollback()
            continue
        except ArgusError:
            await db.rollback()
            raise
        return series
    raise Conflict("Other stages of this study were started at the same moment. Try again")


async def _start_round(db: AsyncSession, series: LabSeries, number: int) -> LabStage:
    """Start round ``number``. Raises ``StageRefused``, or ``SeriesClosed`` when it was stopped."""
    series_id = series.id
    for _ in range(5):
        series = await fresh(db, series_id)
        study = await db.get_one(LabStudy, series.study_id, populate_existing=True)
        await _unchanged(db, series)
        stage = stage_of(series.stage, number)  # type: ignore[arg-type]
        cap = await _next_cap(db, series)
        try:
            return await stages.start_stage(
                db,
                study,
                stage,
                units=None if stage != series.stage else series.units,
                repeat=await _next_repeat(db, series.protocol_id, stage),
                max_usd=cap,
                trial_usd=series.trial_usd,
                series=series,
                round_no=number,
            )
        except RoundTaken:
            await db.rollback()
            query = select(LabStage).where(LabStage.series_id == series_id, LabStage.round_no == number)
            if (row := (await db.execute(query)).scalar_one_or_none()) is not None:
                return row  # another worker started it
    raise Conflict("Other stages of this study were started at the same moment")


async def _unchanged(db: AsyncSession, series: LabSeries) -> None:
    """Rounds of one series run the same design. An edited draft is another one."""
    protocol = await stages.current_protocol(db, series.study_id)
    same = protocol is not None and protocol.id == series.protocol_id
    if same and protocol is not None and protocol.frozen_at is None:
        now = seams.settings_hash(Manifest.model_validate(protocol.manifest))
        same = now == series.settings_hash
    if not same:
        text = "The protocol was edited after these rounds started. Start new rounds instead"
        raise StageRefused([Reason("settings_changed", text)])


# ------------------------------------------------------------------ going on
async def advance(
    db: AsyncSession, series_id: uuid.UUID, *, now: Callable[[], datetime] = utcnow
) -> LabStage | None:
    """Take a series one step further: the round it started, or None. Safe to call at any time and by
    several workers at once."""
    return (await step(db, series_id, now=now)).stage


async def step(db: AsyncSession, series_id: uuid.UUID, *, now: Callable[[], datetime] = utcnow) -> Step:
    """:func:`advance`, and whether this very call finished or stopped the series."""
    for _ in range(5):  # again when a stop or an added round came between
        series = await fresh(db, series_id)
        rows = await members(db, series)
        if series.state not in SERIES_OPEN or not rows or rows[-1].state == "running":
            return Step()
        last = rows[-1]
        number, seen = last.round_no or len(rows), (series.state, series.rounds)
        if last.state == "stopped":
            ended = await _close(db, series_id, seen, "stopped", f"Round {number} was stopped", None)
        elif number >= series.rounds:
            ended = await _close(db, series_id, seen, "complete", "", now())
        elif series.state == "stopping":
            text = f"Stopped after round {number} of {series.rounds}, as asked"
            ended = await _close(db, series_id, seen, "stopped", text, None)
        else:
            try:
                return Step(stage=await _start_round(db, series, number + 1))
            except stages.SeriesClosed:
                continue
            except (StageRefused, Conflict) as exc:
                await db.rollback()
                text = f"Round {number + 1} could not start. {exc.message}"
                ended = await _close(db, series_id, seen, "stopped", text, None)
        if ended:
            return Step(ended=await fresh(db, series_id))
    return Step()


async def _close(
    db: AsyncSession, series_id: uuid.UUID, seen: tuple[str, int], state: str, note: str, at: datetime | None
) -> bool:
    """Finish or stop the series if it still is what was ``seen``. True for the one caller that did."""
    res = await db.execute(
        update(LabSeries)
        .where(LabSeries.id == series_id, LabSeries.state == seen[0], LabSeries.rounds == seen[1])
        .values(state=state, note=note[:2000], finished_at=at)
        .execution_options(**_QUIET)
    )
    await db.commit()
    return bool(res.rowcount)  # type: ignore[attr-defined]


async def checks_due(db: AsyncSession, series_id: uuid.UUID) -> list[str]:
    """The checks to run again before the next round: a check that reads trials says nothing about a
    round that ended after it."""
    series = await fresh(db, series_id)
    rows = await members(db, series)
    if series.state != "running" or not rows or rows[-1].state != "complete" or len(rows) >= series.rounds:
        return []
    study = await db.get_one(LabStudy, series.study_id)
    return await stages.checks_to_rerun(db, study, stage_of(series.stage, len(rows) + 1))  # type: ignore[arg-type]


async def go_on(
    env: Any,
    series_id: uuid.UUID,
    *,
    now: Callable[[], datetime] = utcnow,
    hook: Any = None,
    apart: bool = False,
    told: Callable[[Any], Any] | None = None,
) -> Step:
    """What the worker and the command do when a round has ended: run the checks that are out of date, with
    scripted models and at no cost, then :func:`step`. A check that fails stops the series.

    ``apart`` runs the checks on a thread with a database connection of its own, so that they do not
    hold up trials. ``told`` gets each check's result.
    """
    async with env.sessionmaker() as s:
        due = await checks_due(s, series_id)
        study = await s.get_one(LabStudy, (await fresh(s, series_id)).study_id)
    if due and (checks := seams.module("checks")) is not None:

        async def run(sessionmaker: Any) -> Any:
            return await checks.run_checks(due, study, sessionmaker=sessionmaker, settings=env.settings)

        async def alone() -> Any:
            own = Database(env.settings)  # a connection belongs to the loop that opened it
            try:
                return await run(own.sessionmaker)
            finally:
                await own.dispose()

        found = await (in_thread(lambda: asyncio.run(alone())) if apart else run(env.sessionmaker))
        for r in found if told is not None else ():
            told(r)  # type: ignore[misc]
        if hook is not None:
            await notify.report_failed_checks(_sender(hook), study.owner_id, study, found)
    async with env.sessionmaker() as s:
        done = await step(s, series_id, now=now)
        if done.ended is not None:
            await tell(s, hook, study, done.ended)
    return done


async def tell(db: AsyncSession, hook: Any, study: LabStudy, series: LabSeries) -> None:
    """``lab.rounds.finished``: how far the series came and what it cost, never an outcome."""
    if hook is None:
        return
    rows = await members(db, series)
    data = {
        "study_id": str(study.id),
        "study": study.key,
        "series_id": str(series.id),
        "stage": series.stage,
        "state": series.state,
        "note": series.note or None,
        "data_class": STAGE_CLASS[series.stage],  # type: ignore[index]
        "rounds": series.rounds,
        "rounds_done": sum(r.state == "complete" for r in rows),
        "cost_usd": sum(r.spent_usd for r in rows),
        "cap_usd": series.cap_usd,
    }
    await _sender(hook)(study.owner_id, "lab.rounds.finished", data)


def _sender(hook: Any) -> notify.Send:
    """``hook`` may be a plain function, and a message that cannot be stored must not stop the rounds."""

    async def send(owner_id: uuid.UUID, event: str, data: dict[str, Any]) -> None:
        try:
            sent = hook(owner_id, event, data)
            if inspect.isawaitable(sent):
                await sent
        except Exception:
            log.exception("lab.hook_failed", lab_event=event)

    return send


# ------------------------------------------------------------------ stopping, resuming, adding
async def stop(db: AsyncSession, series: LabSeries, after_round: bool = True) -> LabSeries:
    """Start no more rounds: once the current one is done, or with ``after_round=False`` at once. Trials
    under way finish in either case."""
    series_id = series.id
    series = await fresh(db, series_id)
    if series.state not in SERIES_OPEN:
        raise Conflict("These rounds are not running")
    last = (await members(db, series))[-1]
    if after_round:
        done = await db.execute(
            update(LabSeries)
            .where(LabSeries.id == series_id, LabSeries.state == "running")
            .values(state="stopping")
            .execution_options(**_QUIET)
        )
        await db.commit()
        if done.rowcount:  # type: ignore[attr-defined]
            await step(db, series_id)  # between two rounds there is nothing to wait for
        return await fresh(db, series_id)
    await db.execute(  # first the series, so that nobody starts another round
        update(LabSeries)
        .where(LabSeries.id == series_id, LabSeries.state.in_(SERIES_OPEN))
        .values(state="stopped", note=f"Stopped by hand in round {last.round_no}")
        .execution_options(**_QUIET)
    )
    await db.execute(
        update(LabStage)
        .where(LabStage.series_id == series_id, LabStage.state == "running")
        .values(state="stopped")
        .execution_options(**_QUIET)
    )
    await db.commit()
    return await fresh(db, series_id)


def _new_caps(series: LabSeries, max_usd: float | None, round_usd: float | None = None) -> dict[str, Any]:
    given = {"cap_usd": max_usd, "round_usd": round_usd}
    return {k: v for k, v in given.items() if v is not None and series.stage != "scripted"}


async def resume(
    db: AsyncSession, series: LabSeries, max_usd: float | None = None, *, round_usd: float | None = None
) -> LabSeries:
    """Go on with stopped rounds: first the one that was interrupted, then the rest. ``max_usd`` is a new
    cap for all rounds together, ``round_usd`` for each. Takes back a stop that has not happened yet."""
    series_id = series.id
    series = await fresh(db, series_id)
    if series.state == "complete":
        raise Conflict("All of these rounds are done. Add rounds to go on")
    m = await _own_manifest(db, series)
    if why := _money_reasons(m, series.stage in REGISTERED, max_usd, max_usd):
        raise StageRefused(why)
    await _change(db, series, {"state": "running", "note": "", **_new_caps(series, max_usd, round_usd)})
    return await _go(db, series_id, new_caps=max_usd is not None or round_usd is not None)


async def add(
    db: AsyncSession, series: LabSeries, n: int, max_usd: float | None = None, reason: str = ""
) -> LabSeries:
    """``n`` more rounds. A complete series goes on; a stopped one stays stopped. More rounds than a frozen
    protocol plans are a deviation from it, which needs a ``reason``. After a confirmatory round they
    are replications."""
    series_id = series.id
    series = await fresh(db, series_id)
    _whole(n)
    if series.rounds + n > MAX_ROUNDS:
        raise ArgusError(f"One series holds up to {MAX_ROUNDS} rounds, and this one has {series.rounds}")
    m = await _own_manifest(db, series)
    protocol = await db.get_one(LabProtocol, series.protocol_id)
    fixed = _planned_count(protocol, m, series.stage)
    after = await _registered_rounds(db, protocol.id, but=series_id) + series.rounds + n
    departs: dict[str, Any] = {}
    if fixed is not None and after > fixed:
        departs["rounds.count"] = {"protocol": fixed, "now": after}
    if why := _money_reasons(m, series.stage in REGISTERED and not departs, max_usd, max_usd):
        raise StageRefused(why)
    planned = _number(m.budget.total_usd)
    if departs and max_usd is not None and planned is not None and max_usd > planned:
        departs["budget.total_usd"] = {"protocol": planned, "now": max_usd}
    if departs and not reason.strip():
        raise Conflict(_beyond(fixed, after))
    done = series.state == "complete"
    more: dict[str, Any] = {"rounds": LabSeries.rounds + n, "added_rounds": LabSeries.added_rounds + n}
    if done:
        more |= {"state": "running", "note": "", "finished_at": None}
    await _change(db, series, {**more, **_new_caps(series, max_usd)})
    if departs:
        await manifest.deviate(db, protocol.id, reason, {"series": str(series_id), **departs})
    if done or max_usd is not None:
        return await _go(db, series_id, new_caps=max_usd is not None, wake=done)
    await db.commit()
    return await fresh(db, series_id)


async def _own_manifest(db: AsyncSession, series: LabSeries) -> Manifest:
    await _unchanged(db, series)
    return Manifest.model_validate((await db.get_one(LabProtocol, series.protocol_id)).manifest)


async def _change(db: AsyncSession, series: LabSeries, values: dict[str, Any]) -> None:
    """Write into the series if nobody changed it since, in a transaction the caller ends."""
    seen, spent = (series.state, series.rounds), await stages.spent_elsewhere(db, series.id, None)
    if values.get("cap_usd") is not None and values["cap_usd"] + budget.EPSILON < spent:
        text = f"These rounds have cost ${spent:.2f} already, more than a cap of ${values['cap_usd']:.2f}"
        raise StageRefused([Reason("cap_below_spent", text)])
    try:
        res = await db.execute(
            update(LabSeries)
            .where(LabSeries.id == series.id, LabSeries.state == seen[0], LabSeries.rounds == seen[1])
            .values(**values)
            .execution_options(**_QUIET)
        )
    except IntegrityError:
        await db.rollback()
        text = "Other rounds of this study are running. Stop them or let them finish first"
        raise StageRefused([Reason("rounds_running", text)]) from None
    if not res.rowcount:  # type: ignore[attr-defined]
        await db.rollback()
        raise Conflict("These rounds changed at the same moment. Look again")


async def _go(db: AsyncSession, series_id: uuid.UUID, *, new_caps: bool, wake: bool = True) -> LabSeries:
    """Act on a change that is written and not yet committed. When nothing can come of it, a refusal says
    why, and the series is as it was before."""
    try:
        series = await fresh(db, series_id)
        rows = await members(db, series)
        last = rows[-1]
        study = await db.get_one(LabStudy, series.study_id, populate_existing=True)
        if (last.state == "running" and new_caps) or (last.state == "stopped" and wake):
            await _take_up(db, study, series, last)
        elif wake and last.state == "complete" and len(rows) < series.rounds:
            await _can_follow(db, study, series, len(rows) + 1)
    except ArgusError:
        await db.rollback()
        raise
    await db.commit()
    if wake and not await checks_due(db, series_id):  # otherwise the worker runs them and goes on
        await step(db, series_id)
    return await fresh(db, series_id)


async def _take_up(db: AsyncSession, study: LabStudy, series: LabSeries, last: LabStage) -> None:
    """Go on with the open round, under what the series may spend now."""
    cap = None
    if last.data_class != "scripted":
        cap = await _round_cap(db, series, last)
        room = math.inf if cap is None else cap - last.spent_usd - last.reserved_usd
        if room + budget.EPSILON < last.trial_cap_usd and (await queue.unfinished(db, last.id))[0]:
            text = f"Round {last.round_no} has spent ${last.spent_usd:.2f} of the ${cap or 0:.2f} it may cost"
            raise StageRefused([Reason("cap_reached", f"{text}. Give it a higher cap")])
    await stages.start_stage(
        db,
        study,
        last.stage,  # type: ignore[arg-type]
        units=last.units,
        repeat=last.repeat,
        max_usd=cap,
        trial_usd=series.trial_usd,
    )


async def _can_follow(db: AsyncSession, study: LabStudy, series: LabSeries, number: int) -> None:
    """Refuse now what the next round would be refused for in a moment, checks to run again aside."""
    stage = stage_of(series.stage, number)  # type: ignore[arg-type]
    cap = await _next_cap(db, series)
    gate = await stages.gate(
        db,
        study,
        stage,
        units=series.units if stage == series.stage else None,
        repeat=await _next_repeat(db, series.protocol_id, stage),
        max_usd=cap,
        trial_usd=series.trial_usd,
    )
    if why := [r for r in gate.reasons if r.code not in (*stages.RERUN, "rounds_running")]:
        raise StageRefused(why)


# ------------------------------------------------------------------ what the readers need
async def items_shared(db: AsyncSession, series: LabSeries) -> bool:
    protocol = await db.get_one(LabProtocol, series.protocol_id)
    return shares_items(series, load_pack(Manifest.model_validate(protocol.manifest).pack.name))
