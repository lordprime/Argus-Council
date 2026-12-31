"""The worker: leases trials, runs them, stores what came out and only then scores it.

One trial, in order: open the attempt, run it while the lease is renewed, store the raw output with
its usage and exposure log, call the oracle, write scores and the row hash. Scripted trials take the
same steps in batches, since there may be tens of thousands and none of them waits for a model.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import os
import signal
import socket
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select

from argus.core.logging import get_logger
from argus.db.base import utcnow
from argus.providers.types import Usage
from argus.research import queue, rounds, seams, stages
from argus.research.assign import expand, with_units
from argus.research.faults import classify
from argus.research.manifest import Manifest
from argus.research.packs.base import Raw, Score, StudyPack, TrialEnv, TrialSpec, UnknownPack, load_pack
from argus.research.queue import End, LeaseLost, Output
from argus.research.record import utc
from argus.research.runtime_env import METER, Meter, MeteredRouter
from argus.research.tables import LabProtocol, LabSeries, LabStage, LabStudy, LabTrial, LabWorker

log = get_logger(__name__)

# (owner_id, event, data): the signature of ``WebhookDispatcher.emit``. May be async.
Hook = Callable[[uuid.UUID, str, dict[str, Any]], Any]

BATCH = 200  # scripted trials per transaction
VOIDS_IN_A_ROW = 3  # then the stage stops: a broken worker must not use up the design
BEAT_EVERY_S = 10.0
# How long the worker that finished a round has to start the next one before another worker does it. Both
# may try: the database lets one through. This only spares the machine a second run of the checks.
TAKE_OVER_S = 60.0


class DesignChanged(RuntimeError):
    """The stage's stored trials are not the ones its protocol gives now."""


@dataclass
class _Stage:
    """A stage as one worker sees it: loaded once, when it first leases a trial from it."""

    row: LabStage
    owner_id: uuid.UUID
    key: str
    manifest: Manifest
    pack: StudyPack
    specs: dict[tuple[str, str, str, int], TrialSpec]

    def plans(self, trial: LabTrial) -> bool:
        return (trial.unit, trial.arm, trial.model_key, trial.replicate) in self.specs

    def spec(self, trial: LabTrial) -> TrialSpec:
        spec = self.specs.get((trial.unit, trial.arm, trial.model_key, trial.replicate))
        if spec is None or (spec.seed, spec.data_seed) != (trial.seed, trial.data_seed):
            raise DesignChanged(f"{trial.unit} {trial.arm} is not in the protocol's trial list any more")
        return spec


class Worker:
    """Runs trials for one process. ``env`` offers ``settings``, ``sessionmaker``, ``llm`` and ``runs``."""

    def __init__(
        self,
        env: Any,
        *,
        worker_id: str | None = None,
        concurrency: int | None = None,
        ttl_s: float = queue.TTL_S,
        renew_every_s: float = queue.RENEW_EVERY_S,
        poll_s: float = 2.0,
        retry_delay_s: float = 15.0,
        batch: int = BATCH,
        now: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        hook: Hook | None = None,
        on_progress: Callable[[], Any] | None = None,
    ) -> None:
        self.env = env
        self.worker_id = worker_id or f"{socket.gethostname()[:60]}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.slots = concurrency or seams.concurrency(env.settings)
        self.ttl_s = ttl_s
        self.renew_every_s = renew_every_s
        self.poll_s = poll_s
        self.retry_delay_s = retry_delay_s
        self.batch = batch
        self.now = now
        self.hook = hook
        self.on_progress = on_progress
        self.commit = seams.code_commit()
        self.busy = 0
        # Why stages stopped, in plain words, for whoever started the worker.
        self.notes: list[str] = []
        self._sleep = sleep
        self._stop = asyncio.Event()
        self._abort = False
        self._running: set[asyncio.Task[Any]] = set()
        self._stages: dict[uuid.UUID, _Stage] = {}
        self._voids: Counter[uuid.UUID] = Counter()
        self._series: dict[uuid.UUID, asyncio.Task[Any]] = {}  # going on with a series of rounds
        self._series_wait: dict[uuid.UUID, datetime] = {}  # after an error: not before this time
        self._started_at = now()

    # -------------------------------------------------------------- control
    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def stop(self) -> None:
        """Finish the trials under way and lease no more."""
        self._stop.set()

    def abort(self) -> None:
        """Hand the trials under way back to the queue, now."""
        self._abort = True
        self._stop.set()
        for task in self._running:
            task.cancel()

    @contextlib.contextmanager
    def signals(self, grace_s: float = 5.0, say: Callable[[str], Any] = lambda _: None):  # type: ignore[no-untyped-def]
        """Ctrl-C finishes the current trial, a second one hands it back. SIGTERM (a service being
        stopped) waits ``grace_s`` before it does the same, well inside the ten seconds Docker gives."""
        loop = asyncio.get_running_loop()

        def interrupt() -> None:
            if self.stopping:
                self.abort()
                return
            self.stop()
            say("Finishing the current trial. Press Ctrl-C again to hand it back unfinished.")

        def terminate() -> None:
            self.stop()
            loop.call_later(grace_s, self.abort)

        loop.add_signal_handler(signal.SIGINT, interrupt)
        loop.add_signal_handler(signal.SIGTERM, terminate)
        try:
            yield
        finally:
            loop.remove_signal_handler(signal.SIGINT)
            loop.remove_signal_handler(signal.SIGTERM)

    # -------------------------------------------------------------- running
    async def run_stage(self, stage_id: uuid.UUID) -> LabStage:
        """Work on one stage until it is complete or stopped, or this worker is told to stop."""
        async with self.env.sessionmaker() as s:
            row = await s.get_one(LabStage, stage_id)
        if row.data_class in queue.PINNED and row.commit != self.commit:
            self.notes.append(
                f"The stage was started on commit {row.commit[:12]}. Start it again on this one"
            )
            return row
        async with self._alive(), asyncio.TaskGroup() as group:
            for _ in range(self.slots):
                group.create_task(self._slot(stage_id))
        async with self.env.sessionmaker() as s:
            return await s.get_one(LabStage, stage_id)

    async def run_forever(self) -> None:
        """The service: take trials from every running stage until told to stop."""
        await self._clear_up()
        try:
            async with self._alive(), asyncio.TaskGroup() as group:
                for _ in range(self.slots):
                    group.create_task(self._slot(None))
        finally:
            for task in self._series.values():
                task.cancel()
            await asyncio.gather(*self._series.values(), return_exceptions=True)

    async def _clear_up(self) -> None:
        """Before the service starts: forget workers that died, and fail the runs they left open.

        Runs carry the name of their executor and not of their worker, so with another worker alive
        they are left alone.
        """
        async with self.env.sessionmaker() as s:
            await s.execute(delete(LabWorker).where(LabWorker.seen_at < self.now() - timedelta(minutes=5)))
            others = (await s.execute(select(LabWorker.worker_id).limit(1))).first()
            await s.commit()
        if others is None and getattr(self.env.runs, "executor", None) == seams.EXECUTOR:
            await self.env.runs.recover()
        await self._look_after_series()  # rounds that ended while no worker was there to go on

    async def _slot(self, stage_id: uuid.UUID | None) -> None:
        while not self.stopping:
            try:
                if await self._step(stage_id):
                    continue
                if stage_id is not None and await self._state(stage_id) != "running":
                    return
            except Exception:
                if stage_id is not None:
                    raise
                log.exception("lab.worker.step_failed")  # a service outlives a database restart
            await self._pause(self.poll_s)

    async def _step(self, stage_id: uuid.UUID | None) -> bool:
        """Lease and run one trial, or one batch of scripted ones. False when there was nothing."""
        async with self.env.sessionmaker() as s:
            trials = await queue.lease_many(
                s,
                self.worker_id,
                self.batch,
                self.ttl_s,
                stage_id=stage_id,
                commit=self.commit,
                now=self.now,
            )
        if not trials:
            await self._look_after(stage_id)
            return False
        self.busy += 1
        try:
            await self._work(trials)
        finally:
            self.busy -= 1
        ended = await self._after(trials[0].stage_id)
        if stage_id is None and ended is not None:
            self._go_on(ended)
        return True

    async def _work(self, trials: list[LabTrial]) -> None:
        try:
            ctx = await self._load(trials[0].stage_id)
            if any(not ctx.plans(t) for t in trials):  # units were added while this worker ran
                del self._stages[ctx.row.id]
                ctx = await self._load(ctx.row.id)
            specs = [ctx.spec(t) for t in trials]
        except (DesignChanged, UnknownPack, ImportError, ValueError) as exc:
            # Nothing ran. The trials go back untouched, and the stage waits for a person.
            for trial in trials:
                await self._end(End(trial, "released", category="design", error=str(exc), cost_usd=0.0))
            await self._halt(trials[0].stage_id, f"The stage stopped: {exc}")
            return
        if ctx.row.data_class == "scripted":
            await self._run_batch(ctx, trials, specs)
        else:
            await self._run_one(ctx, trials[0], specs[0])

    async def _load(self, stage_id: uuid.UUID) -> _Stage:
        if (known := self._stages.get(stage_id)) is not None:
            return known
        async with self.env.sessionmaker() as s:
            row = await s.get_one(LabStage, stage_id)
            study = await s.get_one(LabStudy, row.study_id)
            protocol = await s.get_one(LabProtocol, row.protocol_id)
        m = Manifest.model_validate(protocol.manifest)
        if protocol.frozen_at is None and seams.settings_hash(m) != row.settings_hash:
            raise DesignChanged("the protocol was edited after the stage started")
        pack = load_pack(m.pack.name)
        planned = expand(with_units(m, row.stage, row.units), row.stage, row.repeat, pack=pack)  # type: ignore[arg-type]
        specs = {(t.unit, t.arm, t.model_key, t.replicate): t for t in planned}
        self._stages[stage_id] = _Stage(row, study.owner_id, study.key, m, pack, specs)
        return self._stages[stage_id]

    # -------------------------------------------------------------- scripted trials
    async def _run_batch(self, ctx: _Stage, trials: list[LabTrial], specs: list[TrialSpec]) -> None:
        ends: list[End] = []
        outputs: list[Output] = []
        planned = {t.id: spec for t, spec in zip(trials, specs, strict=True)}
        renewed = self.now()
        for trial, spec in zip(trials, specs, strict=True):
            if self.stopping or self._stages.get(ctx.row.id) is not ctx:  # told to stop, or halted
                ends.append(End(trial, "released", cost_usd=0.0))
                continue
            try:
                raw = ctx.pack.scripted(spec, ctx.manifest)
            except Exception as exc:
                with contextlib.suppress(LeaseLost):
                    await self._faulted(ctx, trial, exc, cost_usd=0.0)
            else:
                self._voids[ctx.row.id] = 0
                # Whatever a pack says, a trial without a model costs nothing.
                raw.usage = raw.usage.model_copy(update={"cost_usd": 0.0})
                outputs.append(self._output(ctx, trial, raw, 0.0))
            await asyncio.sleep(0)  # signals and the heartbeat get their turn
            if self.now() - renewed >= timedelta(seconds=self.renew_every_s):
                renewed = self.now()
                async with self.env.sessionmaker() as s:
                    await queue.renew_many(s, trials, self.ttl_s, now=self.now)
        async with self.env.sessionmaker() as s:
            held = await queue.store_outputs(s, outputs)
        broken: str | None = None
        for out in outputs:
            if out.trial.id not in held:
                log.warning("lab.lease_lost", trial=str(out.trial.id), attempt=out.trial.attempts)
                continue
            scored = await self._score(ctx, planned[out.trial.id], out.raw)
            broken = broken or scored.error
            ends.append(_done(out, scored))
        async with self.env.sessionmaker() as s:
            await queue.end_many(s, ends, now=self.now)
        if broken:
            await self._halt(ctx.row.id, f"The stage stopped because the oracle failed: {broken}")

    # -------------------------------------------------------------- one trial with a model
    async def _run_one(self, ctx: _Stage, trial: LabTrial, spec: TrialSpec) -> None:
        meter = Meter()
        sink = _Exposure(seams.prompt_sink(self.env.sessionmaker))
        lost = asyncio.Event()
        async with self.env.sessionmaker() as s:
            attempt = await queue.attempt_id(s, trial)
        env = TrialEnv(
            settings=self.env.settings,
            sessionmaker=self.env.sessionmaker,
            llm=self.env.llm,
            runs=self.env.runs,
            owner_id=ctx.owner_id,
            manifest=ctx.manifest,
            trial_id=trial.id,
            attempt_id=attempt,
            trial_cap_usd=trial.reserved_usd,
            prompts=sink if sink.inner is not None else None,
            cancelled=lambda: self._abort or lost.is_set(),
            now=self.now,
        )
        token = METER.set(meter)  # the task below copies the context, and its own tasks copy that
        try:
            task = asyncio.create_task(ctx.pack.execute(spec, env))
        finally:
            METER.reset(token)
        self._running.add(task)
        if self._abort:
            task.cancel()
        keeper = asyncio.create_task(self._keep(trial, task, lost))
        metered = isinstance(self.env.llm, MeteredRouter)
        try:
            try:
                raw = await task
            except asyncio.CancelledError as exc:
                me = asyncio.current_task()
                told = me is not None and me.cancelling() > 0
                known = metered and meter.open_calls == 0
                spent: dict[str, Any] = {"cost_usd": meter.usage.cost_usd, "usage": meter.usage}
                if lost.is_set():
                    pass  # its attempt is already in the record as lost
                elif told or self._abort:
                    back = End(trial, "released", cost_known=known, detail=sink.detail(), **spent)
                    await asyncio.shield(self._end(back))
                else:  # nobody asked for it: the pack cancelled itself
                    fault = RuntimeError(f"the trial cancelled itself {exc}".strip())
                    await self._faulted(ctx, trial, fault, cost_known=known, detail=sink.detail(), **spent)
                if told:
                    raise
                return
            except Exception as exc:
                await self._faulted(
                    ctx,
                    trial,
                    exc,
                    cost_usd=meter.usage.cost_usd,
                    usage=meter.usage,
                    cost_known=metered and meter.open_calls == 0,
                    detail=sink.detail(),
                )
                return
            cost = max(raw.usage.cost_usd, meter.usage.cost_usd)
            await self._keep_result(ctx, trial, spec, raw, cost, sink)
        except LeaseLost:
            log.warning("lab.lease_lost", trial=str(trial.id), attempt=trial.attempts)
        finally:
            self._running.discard(task)
            keeper.cancel()
            await asyncio.gather(keeper, return_exceptions=True)

    async def _keep_result(
        self, ctx: _Stage, trial: LabTrial, spec: TrialSpec, raw: Raw, cost: float, sink: _Exposure
    ) -> None:
        out = self._output(ctx, trial, raw, cost, sink.detail())
        async with self.env.sessionmaker() as s:
            if trial.id not in await queue.store_outputs(s, [out]):
                raise LeaseLost(str(trial.id))
        await self._score_and_end(ctx, spec, out)

    async def _score_and_end(self, ctx: _Stage, spec: TrialSpec, out: Output, **known: Any) -> None:
        scored = await self._score(ctx, spec, out.raw)
        await self._end(replace(_done(out, scored), **known))
        self._voids[ctx.row.id] = 0
        if scored.error:
            await self._halt(ctx.row.id, f"The stage stopped because the oracle failed: {scored.error}")

    async def _score(self, ctx: _Stage, spec: TrialSpec, raw: Raw) -> _Scored:
        """An oracle that breaks is no reason to run a trial again: its output is stored and kept."""
        sandbox = getattr(self.env.runs, "sandbox", None)
        try:
            truth = ctx.pack.truth(spec, ctx.manifest)
            scores, detail = await seams.score(ctx.pack, raw, truth, sandbox)
        except Exception as exc:
            log.exception("lab.oracle_failed", pack=ctx.pack.name)
            return _Scored(error=_storable(f"{type(exc).__name__}: {exc}"))
        return _Scored(scores, _storable(detail))

    async def _keep(self, trial: LabTrial, task: asyncio.Task[Any], lost: asyncio.Event) -> None:
        """Renew the lease until cancelled. When it is gone, stop the work: another worker has it."""
        while True:
            await asyncio.sleep(self.renew_every_s)
            try:
                async with self.env.sessionmaker() as s:
                    if await queue.renew(s, trial, self.ttl_s, now=self.now):
                        continue
            except Exception:
                log.exception("lab.renew_failed", trial=str(trial.id))
                continue
            lost.set()
            task.cancel()
            return

    # -------------------------------------------------------------- endings
    def _output(
        self, ctx: _Stage, trial: LabTrial, raw: Raw, cost: float, more: dict[str, Any] | None = None
    ) -> Output:
        detail = _storable({**raw.detail, **(more or {}), "pack_version": ctx.pack.version})
        try:
            raw.output.encode()
        except UnicodeEncodeError:  # half a surrogate pair from a model: no database takes it
            raw.output = _storable(raw.output)
            detail["output_repaired"] = True
        return Output(trial, raw, cost, detail)

    async def _faulted(
        self,
        ctx: _Stage,
        trial: LabTrial,
        exc: Exception,
        *,
        cost_usd: float,
        usage: Usage | None = None,
        cost_known: bool = True,
        detail: dict[str, Any] | None = None,
    ) -> None:
        """An exception instead of a result: a failure, a fault or a setup error, by its category."""
        verdict = classify(exc, trial.model)
        error = _storable(f"{type(exc).__name__}: {exc}")
        log.warning("lab.trial_raised", trial=str(trial.id), kind=verdict.kind, category=verdict.category)
        if verdict.kind == "failure":
            # It ran and it failed. It is scored like any other output, which here is empty.
            raw = Raw(output="", failure=verdict.category, usage=usage or Usage())
            out = self._output(ctx, trial, raw, cost_usd, {**(detail or {}), "error": error})
            async with self.env.sessionmaker() as s:
                if trial.id not in await queue.store_outputs(s, [out]):
                    raise LeaseLost(str(trial.id))
            await self._score_and_end(ctx, ctx.spec(trial), out, cost_known=cost_known)
            return
        common: dict[str, Any] = {
            "category": verdict.category,
            "error": error,
            "cost_usd": cost_usd,
            "cost_known": cost_known,
        }
        async with self.env.sessionmaker() as s:
            if verdict.kind == "setup":
                await queue.release(s, trial, now=self.now, usage=usage, detail=detail, **common)
                await self._halt(ctx.row.id, f"The stage stopped before using up trials: {exc}")
                return
            # Longer waits as the trial keeps failing: a provider that is down stays down a while.
            delay = self.retry_delay_s * 2 ** (trial.attempts - 1)
            fate = await queue.fault(
                s, trial, now=self.now, delay_s=delay, usage=usage, detail=detail, **common
            )
        if fate == "void":
            self._voids[ctx.row.id] += 1
            if self._voids[ctx.row.id] >= VOIDS_IN_A_ROW:
                text = f"{VOIDS_IN_A_ROW} trials in a row were void ({verdict.category}): {exc}"
                await self._halt(ctx.row.id, f"The stage stopped after {text}")

    async def _end(self, end: End) -> None:
        async with self.env.sessionmaker() as s:
            await queue.end_one(s, end, now=self.now)

    # -------------------------------------------------------------- stages
    async def _look_after(self, stage_id: uuid.UUID | None) -> None:
        """Nothing to lease: close the stages that are done and stop those that hit their cap."""
        async with self.env.sessionmaker() as s:
            ids = [stage_id] if stage_id is not None else await stages.running_ids(s)
        for sid in ids:
            await self._after(sid)
            async with self.env.sessionmaker() as s:
                broke = await stages.cap_reached(s, sid) and await stages.halt(
                    s, sid, "reached its spending cap. Raise it to go on"
                )
            if broke:
                self.notes.append("The spending cap is reached. Raise it to go on")
                await self._tell(sid, "lab.budget.reached")
                await self._tell_rounds(sid)
        if stage_id is None:
            await self._look_after_series()

    async def _after(self, stage_id: uuid.UUID) -> uuid.UUID | None:
        """Close the stage if it is done. The series it is a round of, when this call closed it."""
        async with self.env.sessionmaker() as s:
            head = await stages.close_stage(s, stage_id, now=self.now)
            series_id = (await s.get_one(LabStage, stage_id)).series_id if head is not None else None
        if head is not None:
            await self._tell(stage_id, "lab.stage.finished", head_hash=head)
            self._stages.pop(stage_id, None)
        if self.on_progress is not None:
            await _maybe(self.on_progress())
        return series_id

    async def _halt(self, stage_id: uuid.UUID, why: str) -> None:
        async with self.env.sessionmaker() as s:
            stopped = await stages.halt(s, stage_id, f"was stopped. {why}")
        if stopped:
            await self._tell_rounds(stage_id)
        self._stages.pop(stage_id, None)
        self._voids[stage_id] = 0
        self.notes.append(why)
        log.error("lab.stage_halted", stage=str(stage_id), reason=why)

    # -------------------------------------------------------------- rounds
    async def _look_after_series(self) -> None:
        """Series whose last round has ended and that nobody goes on with: this worker's own at once, and
        another worker's when it had its time."""
        async with self.env.sessionmaker() as s:
            found = await rounds.waiting(s)
            if not found:
                return
            fresh = LabWorker.seen_at > self.now() - timedelta(seconds=TAKE_OVER_S)
            others = select(func.count()).where(LabWorker.worker_id != self.worker_id, fresh)
            alone = not (await s.execute(others)).scalar()
        for series_id, ended_at in found:
            at = utc(ended_at)
            if alone or at is None or at <= self.now() - timedelta(seconds=TAKE_OVER_S):
                self._go_on(series_id)

    def _go_on(self, series_id: uuid.UUID) -> None:
        """Checks and the next round, beside the trials: other stages must not wait for them."""
        if series_id in self._series or self.stopping:
            return
        if (wait := self._series_wait.get(series_id)) is not None and self.now() < wait:
            return

        async def work() -> None:
            try:
                await rounds.go_on(self.env, series_id, now=self.now, hook=self.hook, apart=True)
                self._series_wait.pop(series_id, None)
            except Exception:  # a database that restarts, say: try again, but not at once
                log.exception("lab.rounds.go_on_failed", series=str(series_id))
                self._series_wait[series_id] = self.now() + timedelta(seconds=TAKE_OVER_S)
            finally:
                self._series.pop(series_id, None)

        self._series[series_id] = asyncio.create_task(work())

    async def _tell_rounds(self, stage_id: uuid.UUID) -> None:
        """A round this worker stopped has stopped its series."""
        async with self.env.sessionmaker() as s:
            row = await s.get_one(LabStage, stage_id)
            if row.series_id is not None:
                series = await s.get_one(LabSeries, row.series_id)
                await rounds.tell(s, self.hook, await s.get_one(LabStudy, row.study_id), series)

    async def _state(self, stage_id: uuid.UUID) -> str:
        async with self.env.sessionmaker() as s:
            return (await s.get_one(LabStage, stage_id)).state

    async def _tell(self, stage_id: uuid.UUID, event: str, **more: Any) -> None:
        """Pass an event on. It carries progress and cost, never an outcome."""
        if self.hook is None:
            return
        async with self.env.sessionmaker() as s:
            row = await s.get_one(LabStage, stage_id)
            study = await s.get_one(LabStudy, row.study_id)
            trials = await stages.counts(s, stage_id)
        data = {
            "study_id": str(study.id),
            "study": study.key,
            "stage": row.stage,
            "repeat": row.repeat,
            "state": row.state,
            "data_class": row.data_class,
            "planned": row.planned,
            "trials": trials,
            "cost_usd": row.spent_usd,
            "cap_usd": row.cap_usd,
            **more,
        }
        try:
            await _maybe(self.hook(study.owner_id, event, data))
        except Exception:
            log.exception("lab.hook_failed", lab_event=event)

    # -------------------------------------------------------------- heartbeat
    @contextlib.asynccontextmanager
    async def _alive(self):  # type: ignore[no-untyped-def]
        """Keep this worker's row fresh while it works; remove it when it leaves in good order."""
        await self._beat()
        task = asyncio.create_task(self._beat_forever())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            async with self.env.sessionmaker() as s:
                if (row := await s.get(LabWorker, self.worker_id)) is not None:
                    await s.delete(row)
                    await s.commit()

    async def _beat(self) -> None:
        async with self.env.sessionmaker() as s:
            await s.merge(
                LabWorker(
                    worker_id=self.worker_id,
                    slots=self.slots,
                    busy=self.busy,
                    commit=self.commit,
                    started_at=self._started_at,
                    seen_at=self.now(),
                )
            )
            await s.commit()

    async def _beat_forever(self) -> None:
        while True:
            await asyncio.sleep(BEAT_EVERY_S)
            try:
                await self._beat()
            except Exception:
                log.exception("lab.heartbeat_failed")

    async def _pause(self, seconds: float) -> None:
        if self._sleep is not None:
            await self._sleep(seconds)
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop.wait(), seconds)


@dataclass
class _Scored:
    """What the oracle said, or how it broke, and what it adds to the attempt's record."""

    scores: Sequence[Score] = ()
    detail: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


class _Exposure:
    """Passes prompts on to the exposure log and remembers their hashes for the attempt."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.hashes: list[str] = []

    def record(self, *args: Any, **kwargs: Any) -> Any:
        result = self.inner.record(*args, **kwargs)
        if inspect.isawaitable(result):
            return self._later(result)
        self.hashes.append(str(result))
        return result

    async def _later(self, result: Awaitable[Any]) -> Any:
        value = await result
        self.hashes.append(str(value))
        return value

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def detail(self) -> dict[str, Any]:
        return {"prompts": list(self.hashes)} if self.inner is not None else {}


def _done(out: Output, scored: _Scored) -> End:
    detail = dict(scored.detail)
    if scored.error:
        detail["score_error"] = scored.error
    return End(out.trial, "done", failure=out.raw.failure, scores=scored.scores, detail=detail)


def _storable(value: Any) -> Any:
    """Text both databases take: no NUL, no half surrogate pair, wherever it sits."""
    if isinstance(value, str):
        return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace").replace("\0", "")
    if isinstance(value, dict):
        return {str(k): _storable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_storable(v) for v in value]
    return value


async def _maybe(result: Any) -> None:
    if inspect.isawaitable(result):
        await result
