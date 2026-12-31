"""One trial's agents, run through :class:`AgentRunner` and recorded as an ordinary run.

A pack that needs a few agents and none of the council pipeline (no plan, debate, report or graph)
opens a session: it creates the run, applies the clean room, and leaves a transcript that opens like
any other.
"""

from __future__ import annotations

import asyncio
import dataclasses
import uuid
from collections.abc import Awaitable, Iterable, Sequence
from datetime import UTC, datetime
from types import TracebackType
from typing import Any

from argus.core.logging import get_logger
from argus.db.models import Run
from argus.providers.types import Usage
from argus.research.manifest import PILOT, Manifest
from argus.research.packs.base import TrialEnv, TrialSpec
from argus.runtime.agent import AgentOutcome, AgentRunner, MemberSpec
from argus.runtime.context import RunCancelled, RunContext
from argus.runtime.events import Broker, Envelope, EventSink, MemoryBroker
from argus.runtime.guardrails import GuardrailBreach, GuardrailEngine, Guardrails
from argus.runtime.oversight import OverseerAgent, ThoughtBus
from argus.runtime.resume import FORK, BranchReached, Fork, own_usage, restore_files
from argus.tools.base import ToolRegistry

log = get_logger(__name__)

# Appendix B of the plan, used only while argus.research.cleanroom is not installed.
_CLEAN_ROOM: dict[str, Any] = {
    "graph": {"enabled": False, "inherit_board": False, "council_recall": 0},
    "memory": {"episodic": False},
    "debate": {"enabled": False, "devils_advocate": False, "light_model": "seat"},
    "context": {"compressor": "seat"},
    "report": {"enabled": False},
    "spawn": {"enabled": False},
    "extensions": {"enabled": False},
    "max_subcouncil_depth": 0,
    "auto_mode": False,
    "approval_required": [],
    "tools": {
        "deny": [
            *("web_fetch", "web_search", "news_search", "market_data", "browse", "remote_agent"),
            *("subcouncil", "spawn_agents", "knowledge_search", "knowledge_read", "memory_search"),
            *("memory_write", "graph_query", "graph_read", "graph_link", "use_skill", "skill_read"),
            *("add_step", "shell"),
        ]
    },
}


def clean_room() -> dict[str, Any]:
    """The Lab's profile for every trial, without the entries that are not guardrails."""
    try:
        from argus.research.cleanroom import CLEAN_ROOM  # type: ignore[import-not-found,unused-ignore]
    except ModuleNotFoundError as exc:
        if exc.name != "argus.research.cleanroom":
            raise
        CLEAN_ROOM = _CLEAN_ROOM
    return {k: v for k, v in CLEAN_ROOM.items() if k in Guardrails.model_fields}


def trial_cap(env: TrialEnv) -> float | None:
    """The most this trial may spend: the worker's cap, else the protocol's."""
    if env.trial_cap_usd > 0:
        return env.trial_cap_usd
    planned = env.manifest.budget.trial_usd
    return None if planned == PILOT else float(planned)


def trial_guardrails(spec: TrialSpec, env: TrialEnv, limits: dict[str, Any] | None = None) -> Guardrails:
    """The clean room, the protocol's declared differences from it, the pack's limits and the cap."""
    declared = env.manifest.clean_room
    cap = trial_cap(env)
    # Money is the one spending limit. A token limit would hit the condition with the longest
    # transcripts first and turn a difference in length into a difference in failures.
    budget: dict[str, Any] = {"tokens": None} | ({"usd": cap} if cap is not None else {})
    return Guardrails.resolve(
        clean_room(), declared if isinstance(declared, dict) else None, limits, {"budget": budget}
    )


def seat(spec: TrialSpec, m: Manifest, *, id: str, name: str, role: str, prompt: str) -> MemberSpec:
    """A seat on the trial's own model with the protocol's sampling settings, and no fallback."""
    plan = next((p for p in m.models if p.key == spec.model_key), None)
    fields = {f.name for f in dataclasses.fields(MemberSpec)}
    extra: dict[str, Any] = {}
    if plan is not None:
        extra = {"temperature": plan.temperature, "effort": plan.effort}
        optional = {"top_p": plan.top_p, "provider_params": dict(plan.provider_params)}
        if plan.seed_supported is True:
            optional["seed"] = spec.seed
        extra |= {k: v for k, v in optional.items() if k in fields and v not in (None, {})}
    return MemberSpec(
        id=id, name=name, role=role, provider=spec.provider, model=spec.model, system_prompt=prompt, **extra
    )


async def gather_first_error[T](jobs: Iterable[Awaitable[T]]) -> list[T]:
    """Run together; the first error stops the rest and is raised as itself, once they have ended."""
    tasks = [asyncio.ensure_future(j) for j in jobs]
    try:
        return list(await asyncio.gather(*tasks))
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class _TrialContext(RunContext):
    """A run context that also stops when the worker says the trial is cancelled."""

    lab_cancelled: Any = staticmethod(lambda: False)

    async def checkpoint(self, member_id: str | None = None) -> None:
        if self.lab_cancelled():
            self.controls.cancelled = True
        await super().checkpoint(member_id)


@dataclasses.dataclass
class Task:
    """One agent's piece of work, shown as a step of the run."""

    member: MemberSpec
    title: str
    depends_on: list[str] = dataclasses.field(default_factory=list)

    @property
    def id(self) -> str:
        return f"s-{self.member.id}"


class LabSession:
    """``async with LabSession(...) as lab: await lab.run(task, text)``.

    The run row ends as ``completed``, ``halted`` (a limit), ``cancelled`` or ``failed``, whatever
    ended the block; the error itself is not swallowed. A limit is the trial's outcome and a provider
    fault is not, so the caller decides what each one means.

    ``overseers`` review the agents' thoughts under the run's ``oversight`` settings. ``description``
    is the user's part of the prompt: the agents and the overseers both read it. ``extra`` goes into
    the run context; with a fork in it (argus.research.branch) the session goes on from there, and
    its first task has to be the one the parent was stopped in.
    """

    def __init__(
        self,
        spec: TrialSpec,
        env: TrialEnv,
        rails: Guardrails,
        topic: str,
        tasks: list[Task],
        *,
        overseers: Sequence[MemberSpec] = (),
        description: str = "",
        extra: dict[str, Any] | None = None,
        parent_run_id: uuid.UUID | None = None,
    ) -> None:
        self.spec, self.env, self.rails = spec, env, rails
        self.topic = topic  # shown to the agents: it must not name the study, arm, world or unit
        self.tasks = tasks
        self.overseers = list(overseers)
        self.description = description
        self.extra = extra or {}
        self.parent_run_id = parent_run_id
        self.run_id = uuid.uuid4()
        self.served_models: list[str] = []
        self.texts: dict[str, list[str]] = {}  # member id -> everything it wrote, turn by turn
        self.stops: dict[str, str] = {}  # member id -> why its latest turn was not carried out
        self.reviews: list[dict[str, Any]] = []  # every ``oversight.reviewed``
        self.failed_reviews: list[str] = []  # why a review could not be made
        self.result = ""
        self._begun: set[str] = set()
        self._slots = asyncio.Semaphore(rails.max_parallel_agents)

    # -------------------------------------------------------- the run
    async def __aenter__(self) -> LabSession:
        env = self.env
        run = Run(
            id=self.run_id,
            owner_id=env.owner_id,
            topic=self.topic,
            description=self.description,
            mode="general",
            status="running",
            guardrails=self.rails.model_dump(),
            council_snapshot={
                "members": [self._snapshot(m) for m in [t.member for t in self.tasks] + self.overseers]
            },
            resumed_from_id=self.parent_run_id,
            started_at=datetime.now(UTC),
        )
        for name, value in {"kind": "lab", "executor": "lab-worker", "seed": self.spec.seed}.items():
            if name in Run.__mapper__.columns:
                setattr(run, name, value)
        async with env.sessionmaker() as s:
            s.add(run)
            await s.commit()
        broker: Broker = getattr(env.runs, "broker", None) or MemoryBroker()
        sink = EventSink(self.run_id, None, env.sessionmaker, broker)
        sink.listeners.append(self._watch)
        self.ctx = _TrialContext(
            run_id=self.run_id,
            owner_id=env.owner_id,
            topic=self.topic,
            description=self.description,
            mode="general",
            outputs=[],
            sink=sink,
            engine=GuardrailEngine(self.rails),
            llm=env.llm,
            sessionmaker=env.sessionmaker,
        )
        self.ctx.lab_cancelled = env.cancelled
        if hasattr(self.ctx, "kind"):
            self.ctx.kind = "lab"
        if env.prompts is not None:
            self.ctx.extra["prompt_sink"] = env.prompts
        self.ctx.extra.update(self.extra)
        self.fork: Fork | None = self.ctx.extra.get(FORK)
        self.bus = ThoughtBus(
            self.ctx,
            [
                OverseerAgent(m.actor, m.provider, m.model, m.system_prompt, m.fallbacks, m.sampling)
                for m in self.overseers
            ],
        )
        await sink.emit("run.status", {"status": "running"})
        steps = [
            {
                "id": t.id,
                "title": t.title,
                "assignee_member_id": t.member.id,
                "status": "pending",
                "depends_on": t.depends_on,
            }
            for t in self.tasks
        ]
        await sink.emit("run.plan", {"version": 1, "steps": steps})
        if self.fork is not None:
            await restore_files(self.ctx.workspace, self.fork.point.files)
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        status, error = "completed", None
        if isinstance(exc, GuardrailBreach):
            status, error = "halted", exc.violation.message
        elif isinstance(exc, TrialFailed):
            status, error = "halted", str(exc)
        elif isinstance(exc, RunCancelled | asyncio.CancelledError):
            status = "cancelled"
        elif exc is not None:
            status, error = "failed", f"{type(exc).__name__}: {str(exc)[:500]}"
            # What the attempt cost is owed even when it has to be repeated.
            exc.lab_usage, exc.lab_run_id = self.usage, self.run_id  # type: ignore[attr-defined]
        await asyncio.shield(self._close(status, error, exc))

    async def _close(self, status: str, error: str | None, exc: BaseException | None) -> None:
        ctx, used = self.ctx, self.usage
        try:
            if isinstance(exc, GuardrailBreach) and not isinstance(exc, BranchReached):
                await ctx.violation(exc.violation)
            for t in self.tasks:  # a pack may find that it does not need every agent
                if t.id not in self._begun:
                    await self._status(t, "skipped")
            await ctx.budget_update(final=True)
            async with self.env.sessionmaker() as s:
                row = await s.get(Run, self.run_id)
                if row is not None:
                    row.status, row.error, row.result = status, error, self.result
                    row.finished_at = datetime.now(UTC)
                    row.usage = {
                        "usd": round(used.cost_usd, 6),
                        "tokens_in": used.input_tokens,
                        "tokens_out": used.output_tokens,
                        "steps": ctx.engine.steps,
                        "llm_calls": ctx.ledger.calls,
                        "runtime_s": round(ctx.engine.runtime_s, 1),
                    }
                await s.commit()
            await ctx.sink.emit("run.status", {"status": status, **({"reason": error} if error else {})})
        except Exception as failed:
            if exc is None:
                raise  # a trial whose record is incomplete is not a finished trial
            log.warning("lab.run_unrecorded", run_id=str(self.run_id), error=type(failed).__name__)

    @property
    def usage(self) -> Usage:
        """What this session itself used; a fork's limits also count what its parent spent."""
        return own_usage(self.ctx)

    @staticmethod
    def _snapshot(m: MemberSpec) -> dict[str, Any]:
        return {
            "id": m.id,
            "name": m.name,
            "role": m.role,
            "provider": m.provider,
            "model": m.model,
            "system_prompt": m.system_prompt,
            "temperature": m.temperature,
            "enabled": True,
            "config": {"tools": list(m.tools), "overseer": m.overseer, "fallbacks": [], "effort": m.effort},
        }

    def _watch(self, env: Envelope) -> None:
        d = env.data
        if env.type == "thought.completed":
            served = f"{d.get('provider')}/{d.get('served_model') or d.get('model')}"
            if served not in self.served_models:
                self.served_models.append(served)
            if d.get("text"):
                self.texts.setdefault(env.actor.member_id or "", []).append(d["text"])
        elif env.type == "intercept.raised" and d.get("action") in ("hold", "block"):
            self.stops[str((d.get("target") or {}).get("member_id"))] = str(d.get("reason"))
        elif env.type == "oversight.reviewed":
            self.reviews.append(d)
        elif env.type == "oversight.failed":
            self.failed_reviews.append(str(d.get("detail")))

    # -------------------------------------------------------- the agents
    async def run(self, task: Task, text: str, tools: ToolRegistry) -> AgentOutcome:
        """Let the task's agent work until it is done. Raises :class:`TrialFailed` when it refused,
        kept repeating itself, or ran out of turns."""
        async with self._slots:
            self._begun.add(task.id)
            await self._status(task, "running")
            ended = "failed"
            try:
                runner = AgentRunner(task.member, self.ctx, tools, self.bus, "")
                # Read-only mode: both of a pack's tools qualify, and the notes on web access and
                # skills that ordinary councils get stay out of the prompt.
                out = await runner.run_task(text, step_id=task.id, step_title=task.title, tools="read")
                if self.fork is not None and not self.fork.used:
                    raise RuntimeError("this session never came to the work its parent was stopped in")
                if out.ok and out.reason == "done":
                    ended = "completed"
            except BranchReached:
                ended = "cancelled"
                raise
            finally:
                await asyncio.shield(self._status(task, ended))
        if out.reason != "done":
            stopped = self.stops.get(task.member.id, "") if out.reason == "blocked" else ""
            raise TrialFailed("loop" if stopped == "loop" else out.reason, task.member.name)
        return out

    async def _status(self, task: Task, status: str) -> None:
        await self.ctx.sink.emit(
            "step.status", {"step_id": task.id, "status": status}, actor=task.member.actor, step_id=task.id
        )


class TrialFailed(Exception):
    """An agent's own doing ended the trial: it counts as a failure and is not repeated."""

    def __init__(self, failure: str, who: str = "") -> None:
        super().__init__(f"{who or 'The trial'}: {failure}")
        self.failure = failure


def breach_failure(exc: GuardrailBreach) -> str:
    """The failure a limit stands for: a spent budget, or too many turns or minutes."""
    return "budget" if exc.violation.rule.startswith("budget.") else "iteration_limit"
