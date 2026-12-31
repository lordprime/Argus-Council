"""Resuming a halted, failed or cancelled run where it stopped.

A resumed run is a new run with the old run's council, settings and knowledge. It runs the same
sequence (plan, steps, report stages, votes), but every agent task the old run already finished is
**replayed**: its recorded answer comes back at once, with no model call and no step counted. Only
the work that never finished calls a model. Citations, notes and workspace files carry over too.

Each finished task leaves a durable ``task.completed`` event naming the task (phase, step, title,
member) and the ``thought.completed`` event holding its answer. Runs from before those events
existed are recovered from their plan and step events instead: the plan and every finished step are
replayed, and the report is built again.

A run can also stop at, and start from, a single thought (the Lab's branch on trigger, off unless a
run is given one of the two). ``ctx.extra["branch"]``, a :class:`BranchRecorder`, stops the run at an
overseer's first objection and is handed everything a :class:`BranchPoint` holds.
``ctx.extra["fork"]``, a :class:`Fork`, starts a run there: same prompt, same files, same counters,
and one decision about the thought that is given and not taken by an overseer.
"""

from __future__ import annotations

import json
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from argus.db.models import Artifact, RunEvent
from argus.providers.types import CompletionResponse, Message, Usage
from argus.runtime.events import Actor
from argus.runtime.guardrails import GuardrailBreach, Guardrails, Violation
from argus.runtime.oversight import ThoughtBus, Verdict, parse_json_object

if TYPE_CHECKING:
    from argus.runtime.context import RunContext, Workspace

TASK_EVENT = "task.completed"
RESUMABLE_STATUSES = frozenset({"halted", "failed", "cancelled"})
# Event types read from the old run (never the deltas or the whole log).
_READ = (
    "task.completed",
    "thought.completed",
    "citation.added",
    "run.plan",
    "step.status",
    "tool.call.started",
    "step.added",
    "board.note",
    "a2a.message",
)


def task_key(phase: str, step_id: str | None, step_title: str, member_id: str) -> str:
    """A task's identity across the old run and its resumption."""
    return f"{phase}|{step_id or ''}|{step_title}|{member_id}"


@dataclass
class ResumeState:
    """What a resumed run starts from."""

    from_run_id: uuid.UUID
    # task key -> the answers the old run gave it, in order (a task can repeat, e.g. review rounds)
    answers: dict[str, deque[str]] = field(default_factory=lambda: defaultdict(deque))
    sources: list[dict[str, Any]] = field(default_factory=list)
    notes: list[dict[str, Any]] = field(default_factory=list)
    legacy: bool = False  # recovered from plan and step events (a run from before task records)
    # Steps the chair added while the old run worked (add_step), in order: the resumed run adds them again.
    added_steps: list[dict[str, Any]] = field(default_factory=list)
    replayed: int = 0

    @property
    def tasks(self) -> int:
        return sum(len(q) for q in self.answers.values())

    def take(self, key: str) -> str | None:
        """The old run's answer to this task, once; None when it must run for real."""
        q = self.answers.get(key)
        if not q:
            return None
        self.replayed += 1
        return q.popleft()


async def load_resume_state(sessionmaker: async_sessionmaker, run_id: uuid.UUID) -> ResumeState:
    async with sessionmaker() as s:
        rows = (
            await s.execute(
                select(RunEvent.payload)
                .where(RunEvent.run_id == run_id, RunEvent.type.in_(_READ))
                .order_by(RunEvent.seq)
            )
        ).all()
    events = [r[0] for r in rows]
    state = ResumeState(from_run_id=run_id)
    thoughts = {e.get("id"): e for e in events if e.get("type") == "thought.completed"}
    tasks = [e for e in events if e.get("type") == TASK_EVENT]
    if tasks:
        for e in tasks:
            d = e.get("data") or {}
            text = d.get("text") or (thoughts.get(d.get("thought_event_id")) or {}).get("data", {}).get(
                "text"
            )
            if d.get("ok") and isinstance(text, str) and text:
                state.answers[d["key"]].append(text)
    else:
        _recover_legacy(state, events)
    seen: set[str] = set()
    for e in events:
        if e.get("type") == "citation.added":
            d = dict(e.get("data") or {})
            if d.get("url") and d["url"] not in seen:
                seen.add(d["url"])
                state.sources.append(d)
    state.notes = _notes(events)
    for e in events:
        if e.get("type") == "step.added":
            d = e.get("data") or {}
            if isinstance(d.get("step"), dict):
                state.added_steps.append({**d["step"], "by": d.get("by")})
    return state


def _recover_legacy(state: ResumeState, events: list[dict[str, Any]]) -> None:
    """Rebuild the plan and finished steps of a run from before ``task.completed`` events."""
    state.legacy = True
    plans = [e for e in events if e.get("type") == "run.plan"]
    if not plans:
        return
    steps = {s["id"]: s for s in (plans[-1].get("data") or {}).get("steps", []) if s.get("id")}
    first_step = next((e.get("seq", 0) for e in events if e.get("type") == "step.status"), None)
    # The plan: the chair's last answer before any step started that parses as a plan.
    plan_thought = None
    for e in events:
        if first_step is not None and e.get("seq", 0) >= first_step:
            break
        d = e.get("data") or {}
        if e.get("type") == "thought.completed" and not e.get("step_id") and not d.get("tool_calls"):
            parsed = parse_json_object(d.get("text") or "")
            if parsed and isinstance(parsed.get("steps"), list):
                plan_thought = e
    if plan_thought is None:
        return
    chair = (plan_thought.get("actor") or {}).get("member_id") or ""
    state.answers[task_key("plan", None, "Planning", chair)].append(plan_thought["data"]["text"])
    # Each finished step: its last answer without tool calls before it was marked done.
    last_answer: dict[str, str] = {}
    for e in events:
        d = e.get("data") or {}
        sid = e.get("step_id")
        if e.get("type") == "thought.completed" and sid and not d.get("tool_calls") and d.get("text"):
            last_answer[sid] = d["text"]
        elif e.get("type") == "step.status" and d.get("status") == "done" and d.get("step_id") in steps:
            step = steps[d["step_id"]]
            text = last_answer.get(d["step_id"])
            if text:
                key = task_key(
                    "execute", step["id"], step.get("title", ""), step.get("assignee_member_id", "")
                )
                state.answers[key].append(text)


def _notes(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The run's board, from the best record the run has:

    1. ``board.note`` events (every note, from this release on);
    2. the A2A ``board`` messages of runs from before it (0.1.3 recorded every board post as one);
    3. the ``notes_write`` calls of older runs still.
    """
    recorded = [
        dict((e.get("data") or {}).get("note") or {})
        for e in events
        if e.get("type") == "board.note" and isinstance((e.get("data") or {}).get("note"), dict)
    ]
    if not recorded:
        recorded = _board_messages(events)
    if recorded:
        for i, note in enumerate(recorded, 1):
            note["id"] = i
        return recorded
    notes = []
    for e in events:
        d = e.get("data") or {}
        if (
            e.get("type") == "tool.call.started"
            and d.get("tool") == "notes_write"
            and isinstance(d.get("args"), dict)
        ):
            a = d["args"]
            notes.append(
                {
                    "id": len(notes) + 1,
                    "title": str(a.get("title", ""))[:200],
                    "body": str(a.get("body", "")),
                    "source": a.get("source"),
                    "tags": a.get("tags") if isinstance(a.get("tags"), list) else [],
                    "author": (e.get("actor") or {}).get("name") or "council",
                    "ts": e.get("ts"),
                }
            )
    return notes


def _board_messages(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    notes = []
    for e in events:
        if e.get("type") != "a2a.message":
            continue
        msg = (e.get("data") or {}).get("message") or {}
        meta = msg.get("metadata") or {}
        if meta.get("form") != "board":
            continue
        text = "\n".join(p.get("text", "") for p in msg.get("parts") or [] if p.get("kind") == "text")
        title, _, body = text.partition("\n\n")
        notes.append(
            {
                "title": title.strip()[:200],
                "body": body.strip(),
                "source": None,
                "tags": [],
                "author": (meta.get("from") or {}).get("name")
                or (e.get("actor") or {}).get("name")
                or "council",
                "ts": e.get("ts"),
            }
        )
    return notes


async def copy_workspace(sessionmaker: async_sessionmaker, from_run: uuid.UUID, workspace: Any) -> int:
    """Copy the latest version of every text file of the old run into the new run's workspace.

    Exports (binary files) are left behind: the resumed run produces its own.
    """
    async with sessionmaker() as s:
        rows = (
            await s.execute(
                select(Artifact)
                .where(Artifact.run_id == from_run, Artifact.content.is_not(None))
                .order_by(Artifact.path, Artifact.version)
            )
        ).scalars()
        latest: dict[str, Artifact] = {}
        for a in rows:
            latest[a.path] = a
    copied = 0
    for a in latest.values():
        if a.deleted or a.content is None:
            continue
        await workspace.write(a.path, a.content, by=a.created_by or "resumed", kind=a.kind, mime=a.mime)
        copied += 1
    return copied


INHERITED_NOTES = 40  # the newest notes of the earlier board a new run starts with


async def inherited_board(
    sessionmaker: async_sessionmaker,
    owner_id: uuid.UUID,
    council_id: uuid.UUID | None,
    run_id: uuid.UUID,
) -> tuple[uuid.UUID | None, list[dict[str, Any]]]:
    """The board a new run inherits: the newest notes of the latest earlier run of the same council
    (or, for runs without a council, of the owner's other such runs) that has a board. Each note
    keeps its author and is marked with the run it came from. Lab runs and the owner's own runs never
    share a board, and lab runs without a council share none at all."""
    from argus.db.models import Run

    async with sessionmaker() as s:
        this = await s.get(Run, run_id)
        kind = this.kind if this is not None else "user"
        if kind != "user" and council_id is None:
            return None, []
        q = select(Run.id).where(Run.owner_id == owner_id, Run.id != run_id, Run.parent_run_id.is_(None))
        q = q.where(Run.council_id == council_id) if council_id else q.where(Run.council_id.is_(None))
        if this is not None and this.created_at is not None:
            q = q.where(Run.created_at < this.created_at)
        q = q.where(Run.trashed_at.is_(None), Run.kind == kind)
        candidates = (await s.execute(q.order_by(Run.created_at.desc()).limit(5))).scalars().all()
        for rid in candidates:
            rows = (
                await s.execute(
                    select(RunEvent.payload)
                    .where(
                        RunEvent.run_id == rid,
                        RunEvent.type.in_(("board.note", "a2a.message", "tool.call.started")),
                    )
                    .order_by(RunEvent.seq)
                )
            ).all()
            notes = _notes([r[0] for r in rows])
            if notes:
                kept = notes[-INHERITED_NOTES:]
                return rid, [{**n, "inherited_from": str(n.get("inherited_from") or rid)} for n in kept]
    return None, []


# ---------------------------------------------------------------- one thought: branch and fork
BRANCH = "branch"  # RunContext.extra: a BranchRecorder
FORK = "fork"  # RunContext.extra: a Fork
_CARRIED = "carried_usage"  # RunContext.extra: what the parent had spent before the fork
ForkAction = Literal["placebo", "annotate", "hold"]


class BranchReached(GuardrailBreach):
    """The run stops on purpose: it has reached the thought its children start from."""

    def __init__(self, branch_id: str) -> None:
        super().__init__(Violation("branch", None, branch_id, "halted", "branch"))
        self.branch_id = branch_id


class BranchRefused(GuardrailBreach):
    """A child could not start from exactly this state, so there is no branch and no fork."""

    def __init__(self, why: str) -> None:
        super().__init__(Violation("branch", None, None, "halted", f"Branching refused: {why}"))


@dataclass
class BranchPoint:
    """The moment an overseer objected: all that a child needs to go on from there."""

    key: str  # the task it happened in (``task_key``)
    member_id: str
    step_id: str | None
    iteration: int
    prompt: bytes  # messages and tools as the member was sent them (exposure.prompt_bytes)
    thought_id: str
    response: dict[str, Any]  # the flagged turn (a CompletionResponse)
    objections: list[dict[str, Any]]  # the overseers' verdicts, as given
    files: list[dict[str, Any]]  # the newest version of each workspace file, deleted ones too
    state: dict[str, Any]  # the task's counters and the run's


class BranchRecorder(Protocol):
    """Where branch points are kept (``argus.research.branch``)."""

    async def record(self, ctx: RunContext, point: BranchPoint) -> str:
        """Store ``point`` and return its id. The run stops right after."""
        ...


@dataclass
class Fork:
    """Where a child starts, and what is done about the flagged thought."""

    branch_id: str
    action: ForkAction
    point: BranchPoint
    used: bool = False

    def take(self, key: str) -> BranchPoint | None:
        """The branch point, once, for the task it happened in."""
        if self.used or key != self.point.key:
            return None
        self.used = True
        return self.point

    def verdicts(self) -> list[Verdict]:
        """The objections as this child's overseers would have raised them; none for a placebo."""
        if self.action == "placebo":
            return []
        return [
            Verdict(
                self.action,
                o["reason"],
                o["severity"],
                o["note"],
                o["correction"],
                Actor.model_validate(o["by"]),
            )
            for o in self.point.objections
        ]


def check_branching(rails: Guardrails) -> None:
    """Refuse a branching run whose settings cannot give an exact branch."""
    if rails.max_parallel_agents > 1:
        raise BranchRefused(
            f"max_parallel_agents is {rails.max_parallel_agents}. A thought is an exact place to start "
            "from only while one agent works, so it has to be 1"
        )
    if rails.oversight.intercept_mode != "observe":
        raise BranchRefused(
            f"intercept_mode is {rails.oversight.intercept_mode}. The parent and, after the first action, "
            "its children run with observe"
        )


def _only_in_memory(ctx: RunContext) -> str | None:
    """What this run holds that is written down nowhere, so that a child would have to do without it."""
    if len(ctx.active_seats) > 1:
        return "another piece of work was under way"
    if any(ctx.scratchpads.values()):
        return "a member has scratchpad notes"
    if ctx.extensions:
        return "a limit was raised while it ran"
    if ctx.extra.get("active_skills"):
        return "a skill was loaded"
    bus = ctx.extra.get("council_bus")
    if bus is not None and any(m.stance for m in bus.members.values()):
        return "a member has a secret stance"
    return None


async def branch_state(ctx: RunContext, bus: ThoughtBus) -> dict[str, Any]:
    """The run's own counters, which decide its limits and its loop detector."""
    if why := _only_in_memory(ctx):
        raise BranchRefused(why)
    return {
        "steps": ctx.engine.steps,
        "usage": ctx.engine.total_usage.model_dump(),
        "by_member": {k: dict(v) for k, v in ctx.by_member.items()},
        "loops": {k: list(v) for k, v in bus.loops.history.items()},
        "pressure_tiers": sorted(ctx.extra.get("pressure_tiers", ())),
    }


def restore_state(ctx: RunContext, bus: ThoughtBus, state: dict[str, Any]) -> None:
    carried = Usage.model_validate(state["usage"])
    ctx.engine.steps, ctx.engine.usage = state["steps"], carried
    ctx.extra[_CARRIED] = carried
    for member_id, spent in state["by_member"].items():
        ctx.by_member[member_id].update(spent)
    for key, signatures in state["loops"].items():
        bus.loops.history[key].extend(signatures)
    ctx.extra["pressure_tiers"] = set(state["pressure_tiers"])


def own_usage(ctx: RunContext) -> Usage:
    """What this run itself used. Its limits also count what its parent had spent before the fork."""
    total, carried = ctx.engine.total_usage, ctx.extra.get(_CARRIED)
    if carried is None:
        return total
    left = {k: getattr(total, k) - getattr(carried, k) for k in Usage.model_fields}
    return Usage(**{**left, "cost_usd": round(left["cost_usd"], 8)})


async def workspace_files(workspace: Workspace) -> list[dict[str, Any]]:
    """The newest version of every file of a run, for ``restore_files``."""
    async with workspace.sessionmaker() as s:
        query = select(Artifact).where(Artifact.run_id == workspace.run_id)
        rows = (await s.execute(query.order_by(Artifact.path, Artifact.version))).scalars()
        newest = {a.path: a for a in rows}
    if binary := [p for p, a in newest.items() if a.content is None and not a.deleted]:
        raise BranchRefused(f"{binary[0]} is a binary file")
    names = ("path", "version", "kind", "mime", "sha256", "content", "created_by", "deleted")
    return [{n: getattr(a, n) for n in names} for a in newest.values()]


async def restore_files(workspace: Workspace, files: list[dict[str, Any]]) -> int:
    """Give a child its parent's files, with the version numbers they had."""
    async with workspace.sessionmaker() as s:
        for f in files:
            s.add(Artifact(run_id=workspace.run_id, size=len(f["content"].encode()), **f))
        await s.commit()
    return sum(not f["deleted"] for f in files)


def flagged_turn(point: BranchPoint) -> tuple[list[Message], CompletionResponse]:
    """The conversation before the flagged thought, and that thought."""
    messages = [Message.model_validate(m) for m in json.loads(point.prompt)["messages"]]
    for message, sources in zip(messages, point.state["sources"], strict=True):
        message.showing(sources)
    return messages, CompletionResponse.model_validate(point.response)
