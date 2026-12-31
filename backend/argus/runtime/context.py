"""Per-run shared state: workspace, notes, approvals, controls and interventions."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import mimetypes
import time
import uuid
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from argus.core.metrics import APPROVALS, VIOLATIONS
from argus.db.models import Artifact
from argus.runtime.events import Actor, EventSink
from argus.runtime.guardrails import LIMIT_LABELS, GuardrailBreach, GuardrailEngine, Violation
from argus.services.llm import LLMRouter, UsageLedger

# Thoughts whose producing piece of work is remembered for corrections (RunContext.note_thought).
THOUGHT_SEATS_KEPT = 4_096


class RunCancelled(Exception):
    pass


class Workspace:
    """Versioned text artifacts for a run, persisted in the database."""

    def __init__(
        self,
        run_id: uuid.UUID,
        sessionmaker: async_sessionmaker,
        sink: EventSink,
        engine: GuardrailEngine,
        blob_root: Path | None = None,
    ) -> None:
        self.blob_root = blob_root or Path("./data/artifacts")
        self.run_id = run_id
        self.sessionmaker = sessionmaker
        self.sink = sink
        self.engine = engine
        # One lock per path: a write reads the newest version and inserts the next, so two parallel
        # writers of one path (parallel steps, helpers, a live export beside the auto-export) both
        # inserted N+1 and one failed on the (run, path, version) unique constraint.
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock(self, rel: str) -> asyncio.Lock:
        lock = self._locks.get(rel)
        if lock is None:
            lock = self._locks[rel] = asyncio.Lock()
        return lock

    async def write(
        self, path: str, content: str, *, by: str, kind: str = "file", mime: str | None = None
    ) -> Artifact:
        rel = self.engine.normalize_path(path, write=True)
        data = content.encode()
        v = self.engine.check_file_size(len(data))
        if v:
            raise GuardrailBreach(v)
        async with self._lock(rel), self.sessionmaker() as s:
            prev = (
                await s.execute(
                    select(Artifact)
                    .where(Artifact.run_id == self.run_id, Artifact.path == rel)
                    .order_by(Artifact.version.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            art = Artifact(
                run_id=self.run_id,
                path=rel,
                version=(prev.version + 1) if prev else 1,
                kind=kind,
                mime=mime or mimetypes.guess_type(rel)[0] or "text/plain",
                size=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                content=content,
                created_by=by,
            )
            s.add(art)
            await s.commit()
        added, removed = _diff_stats(prev.content if prev and not prev.deleted else "", content)
        await self.sink.emit(
            "artifact.upserted",
            {
                "artifact_id": str(art.id),
                "kind": kind,
                "path": rel,
                "mime": art.mime,
                "version": art.version,
                "size": art.size,
                "diff_stats": {"added": added, "removed": removed},
            },
        )
        return art

    async def write_binary(
        self, path: str, data: bytes, *, by: str, mime: str, kind: str = "export"
    ) -> Artifact:
        rel = self.engine.normalize_path(path, write=True)
        digest = hashlib.sha256(data).hexdigest()
        blob_rel = f"{self.run_id}/{digest}"
        target = self.blob_root / blob_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        async with self._lock(rel), self.sessionmaker() as s:
            prev = (
                await s.execute(
                    select(Artifact.version)
                    .where(Artifact.run_id == self.run_id, Artifact.path == rel)
                    .order_by(Artifact.version.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            art = Artifact(
                run_id=self.run_id,
                path=rel,
                version=(prev or 0) + 1,
                kind=kind,
                mime=mime,
                size=len(data),
                sha256=digest,
                content=None,
                blob_path=blob_rel,
                created_by=by,
            )
            s.add(art)
            await s.commit()
        await self.sink.emit(
            "artifact.upserted",
            {
                "artifact_id": str(art.id),
                "kind": kind,
                "path": rel,
                "mime": mime,
                "version": art.version,
                "size": art.size,
            },
        )
        return art

    async def read(self, path: str, version: int | None = None) -> Artifact | None:
        rel = self.engine.normalize_path(path, write=False)
        async with self.sessionmaker() as s:
            q = select(Artifact).where(Artifact.run_id == self.run_id, Artifact.path == rel)
            q = (
                q.where(Artifact.version == version)
                if version
                else q.order_by(Artifact.version.desc()).limit(1)
            )
            art = (await s.execute(q)).scalar_one_or_none()
        return None if art is None or art.deleted else art

    async def delete(self, path: str, *, by: str) -> bool:
        rel = self.engine.normalize_path(path, write=True)
        async with self._lock(rel):
            art = await self.read(rel)
            if art is None:
                return False
            await self._tombstone(rel, art, by)
        await self.sink.emit("artifact.deleted", {"artifact_id": str(art.id), "path": rel})
        return True

    async def _tombstone(self, rel: str, art: Artifact, by: str) -> None:
        async with self.sessionmaker() as s:
            s.add(
                Artifact(
                    run_id=self.run_id,
                    path=rel,
                    version=art.version + 1,
                    kind=art.kind,
                    mime=art.mime,
                    size=0,
                    sha256=hashlib.sha256(b"").hexdigest(),
                    content="",
                    created_by=by,
                    deleted=True,
                )
            )
            await s.commit()

    def _latest(self, *columns: Any) -> Any:
        """SELECT ``columns`` of the newest version of every live path in this run, by path."""
        latest = (
            select(Artifact.path, func.max(Artifact.version).label("v"))
            .where(Artifact.run_id == self.run_id)
            .group_by(Artifact.path)
            .subquery()
        )
        return (
            select(*columns)
            .join(latest, (Artifact.path == latest.c.path) & (Artifact.version == latest.c.v))
            .where(Artifact.run_id == self.run_id, Artifact.deleted.is_(False))
            .order_by(Artifact.path)
        )

    async def text_files(self, limit_bytes: int = 32 * 1024 * 1024) -> dict[str, str]:
        """Latest content of every live text file (used to materialise the workspace in the sandbox).

        One query: called before every ``run_command`` and ``grep``.
        """
        out: dict[str, str] = {}
        total = 0
        q = self._latest(Artifact.path, Artifact.content).where(
            Artifact.kind != "export", Artifact.content.is_not(None)
        )
        async with self.sessionmaker() as s:
            rows = (await s.execute(q)).all()
        for path, content in rows:
            total += len(content.encode())
            if total > limit_bytes:
                break
            out[path] = content
        return out

    async def list(self) -> list[dict[str, Any]]:
        """Metadata of the latest version of every live file (content is not loaded)."""
        q = self._latest(Artifact.path, Artifact.version, Artifact.size, Artifact.kind, Artifact.mime)
        async with self.sessionmaker() as s:
            rows = (await s.execute(q)).all()
        return [
            {"path": path, "version": version, "size": size, "kind": kind, "mime": mime}
            for path, version, size, kind, mime in rows
        ]


def _diff_stats(old: str | None, new: str) -> tuple[int, int]:
    import difflib

    added = removed = 0
    for line in difflib.ndiff((old or "").splitlines(), new.splitlines()):
        if line.startswith("+ "):
            added += 1
        elif line.startswith("- "):
            removed += 1
    return added, removed


def _fmt(value: float | None) -> str:
    if value is None:
        return "unlimited"
    return f"{value:,.2f}".rstrip("0").rstrip(".") if value % 1 else f"{int(value):,}"


# The decision auto mode records: ``by`` tells it apart from the user's own answers.
AUTO_APPROVED: dict[str, Any] = {"decision": "approved", "by": "auto"}


@dataclass
class Approval:
    id: str
    member_id: str
    summary: str
    risk: list[str]
    future: asyncio.Future[dict[str, Any]]


@dataclass
class Correction:
    id: str
    text: str
    scope: str  # thought | member | council
    by: str  # user | overseer role
    target_member_id: str | None = None
    intercept_id: str | None = None
    # The piece of the member's work it is for (``AgentRunner.delivery``): set when it answers one
    # thought (an overseer's annotation, the user's correction of a thought). None: the member's
    # own work takes it at its next turn. A member may work several tasks at once (parallel steps,
    # answers to teammates), and each correction reaches exactly one of them.
    seat: str | None = None
    # The overseers' corrections it passes on, by the ids they were issued under.
    issued: tuple[str, ...] = ()


class PauseGate(asyncio.Event):
    """The run's resume event (set = running, cleared = paused) that also times the pauses."""

    def __init__(self, clock: Any = time.monotonic) -> None:
        super().__init__()
        self._clock = clock
        self._paused_at: float | None = None
        self._paused_total = 0.0

    def clear(self) -> None:
        if self.is_set() and self._paused_at is None:
            self._paused_at = self._clock()
        super().clear()

    def set(self) -> None:
        if self._paused_at is not None:
            self._paused_total += self._clock() - self._paused_at
            self._paused_at = None
        super().set()

    def paused_s(self) -> float:
        ongoing = self._clock() - self._paused_at if self._paused_at is not None else 0.0
        return self._paused_total + ongoing


@dataclass
class Controls:
    """Mutable run controls driven by user commands."""

    clock: Any = time.monotonic
    resume: PauseGate = field(init=False)
    cancelled: bool = False
    held_members: set[str] = field(default_factory=set)
    # Corrections waiting to be applied to a member's next thought.
    pending: dict[str, list[Correction]] = field(default_factory=lambda: defaultdict(list))
    # Standing orders persist for the rest of the run.
    standing: dict[str, list[Correction]] = field(default_factory=lambda: defaultdict(list))
    user_messages: list[dict[str, Any]] = field(default_factory=list)
    # Auto mode, switchable while the run is live: approve requests without asking the user.
    auto_tools: bool = False  # every request except limit raises
    auto_extensions: bool = False  # limit raises (still within the extension policy)

    def __post_init__(self) -> None:
        self.resume = PauseGate(self.clock)
        self.resume.set()

    def paused_s(self) -> float:
        return self.resume.paused_s()


class RunContext:
    def __init__(
        self,
        *,
        run_id: uuid.UUID,
        owner_id: uuid.UUID,
        topic: str,
        description: str,
        mode: str,
        outputs: list[str],
        sink: EventSink,
        engine: GuardrailEngine,
        llm: LLMRouter,
        sessionmaker: async_sessionmaker,
        approval_timeout_s: float = 3600,
        depth: int = 0,
        blob_root: Path | None = None,
        kind: str = "user",
        seed: int | None = None,
    ) -> None:
        self.run_id = run_id
        self.owner_id = owner_id
        self.kind = kind  # "lab" runs neither read nor add to what the owner's other runs share
        self.seed = seed  # fixes the run's own random choices; None: system randomness
        self.topic = topic
        self.description = description
        self.mode = mode
        self.outputs = outputs
        self.sink = sink
        self.engine = engine
        self.llm = llm
        self.sessionmaker = sessionmaker
        self.ledger = UsageLedger()
        self.workspace = Workspace(run_id, sessionmaker, sink, engine, blob_root)
        self.notes: list[dict[str, Any]] = []
        self.sources: dict[str, dict[str, Any]] = {}
        self.controls = Controls(
            auto_tools=engine.rails.auto_mode, auto_extensions=engine.rails.extensions.auto_approve
        )
        # Paused time, and time spent waiting for the user to raise a limit, does not count
        # toward max_runtime_minutes.
        self._limit_wait_s = 0.0
        self._limit_wait_since: float | None = None
        engine.paused_s = lambda: self.controls.paused_s() + self._limit_waiting_s()
        self._extend_lock = asyncio.Lock()
        self.extensions: dict[str, int] = defaultdict(int)  # limit rule -> times raised
        self.extension_declined: set[str] = set()
        self.approvals: dict[str, Approval] = {}
        self.approval_timeout_s = approval_timeout_s
        self.depth = depth
        self.children: set[uuid.UUID] = set()  # running sub-council runs (cancelled with this run)
        self.by_member: dict[str, dict[str, float]] = defaultdict(lambda: {"usd": 0.0, "tokens": 0})
        self.extra: dict[str, Any] = {}
        self.skills: dict[str, Any] = {}  # name -> SkillPackage available to this run
        # member id -> that member's private working notes (argus.runtime.scratchpad), in-process only.
        self.scratchpads: dict[str, Any] = {}
        # thought id -> the piece of work that produced it (``note_thought``).
        self.thought_seats: OrderedDict[str, tuple[str, str]] = OrderedDict()
        self.active_seats: set[str] = set()
        # External notification hook (webhooks); set by the run manager.
        self.notify: Any = lambda event, data: None

    # -------------------------------------------------- control flow
    async def checkpoint(self, member_id: str | None = None) -> None:
        """Called between actions: honours cancel, pause, holds and limits."""
        while True:
            if self.controls.cancelled:
                raise RunCancelled()
            await self.controls.resume.wait()
            if self.controls.cancelled:
                raise RunCancelled()
            if member_id is None or member_id not in self.controls.held_members:
                break
            await asyncio.sleep(0.05)
        v = self.engine.check_limits()
        while v is not None:
            exceeded = functools.partial(self.engine.exceeded, v.rule)
            if not await self.extend_limit(v.rule, still_exceeded=exceeded):
                raise GuardrailBreach(v)
            v = self.engine.check_limits()

    def _limit_waiting_s(self) -> float:
        since = self._limit_wait_since
        return self._limit_wait_s + (self.engine.clock() - since if since is not None else 0.0)

    def token_ceiling(self) -> float | None:
        """The most tokens this run can spend: its limit now, the reserve not yet drawn, and the raises
        still allowed (none once the user declined one). ``None``: no token limit."""
        rule = "budget.tokens"
        limit = self.engine.limit(rule)
        if limit is None:
            return None
        ceiling = float(limit) + self.engine.buffer(rule)
        policy = self.engine.rails.extensions
        if self.engine.can_extend(rule) and rule not in self.extension_declined:
            left = max(policy.max_extensions - self.extensions[rule], 0)
            step = max(float(self.engine.proposed_limit(rule)) - float(limit), 0.0)
            ceiling += left * step
        return ceiling

    def token_pressure(self) -> float:
        """How much of the token ceiling the run has used (0 to 1; 0 with no token limit)."""
        ceiling = self.token_ceiling()
        if not ceiling:
            return 0.0
        used = self.engine.total_usage
        return min((used.input_tokens + used.output_tokens) / ceiling, 1.0)

    async def extend_limit(self, rule: str, actor: Actor | None = None, *, still_exceeded: Any) -> bool:
        """Ask the user to raise ``rule`` now that the run hit it. True when the run may go on.

        One request at a time: agents that hit the same limit wait for the first one's answer and
        re-check (``still_exceeded``) before asking again. A rejection, an expired request or the
        last allowed extension stops further asks for that limit; the run then halts as before.
        """
        if self.depth > 0:
            return False
        async with self._extend_lock:
            if not still_exceeded():
                return True  # raised while this agent waited for the lock
            # A budget reserve is drawn first, without asking (Budget.buffer_usd / buffer_tokens).
            drawn = self.engine.draw_buffer(rule)
            if drawn is not None:
                await self.sink.emit(
                    "guardrail.extended",
                    {"rule": rule, "from": drawn[0], "to": drawn[1], "buffer": True},
                    actor=Actor.system(),
                )
                await self.budget_update()
                if not still_exceeded():
                    return True
            if not self.engine.can_extend(rule):
                return False
            policy = self.engine.rails.extensions
            if rule in self.extension_declined or self.extensions[rule] >= policy.max_extensions:
                return False
            current = self.engine.limit(rule)
            proposed = self.engine.proposed_limit(rule)
            label, unit = LIMIT_LABELS[rule]
            summary = (
                f"The run reached its {label} ({_fmt(current)} {unit}). Raise it to "
                f"{_fmt(proposed)} {unit} so the council can finish? "
                f"(extension {self.extensions[rule] + 1} of {policy.max_extensions})"
            )
            self._limit_wait_since = self.engine.clock()
            try:
                decision = await self.request_approval(
                    actor or Actor.system(), summary, ["limit_extension"], max_wait_s=self.approval_timeout_s
                )
            finally:
                self._limit_wait_s += self.engine.clock() - self._limit_wait_since
                self._limit_wait_since = None
            if decision.get("decision") != "approved":
                self.extension_declined.add(rule)
                return False
            edited = (decision.get("edited_args") or {}).get("limit")
            if isinstance(edited, int | float) and not isinstance(edited, bool) and edited > (current or 0):
                proposed = float(edited)
            self.engine.set_limit(rule, proposed)
            self.extensions[rule] += 1
            await self.sink.emit(
                "guardrail.extended",
                {
                    "rule": rule,
                    "from": current,
                    "to": self.engine.limit(rule),
                    "extensions": self.extensions[rule],
                    "max_extensions": policy.max_extensions,
                    **({"auto": True} if decision.get("by") == "auto" else {}),
                },
                actor=Actor.system() if decision.get("by") == "auto" else Actor.user(),
            )
            await self.budget_update()
            return not still_exceeded()

    async def violation(self, v: Violation, target: dict[str, Any] | None = None, actor: Actor | None = None):
        VIOLATIONS.labels(v.rule, v.action).inc()
        await self.sink.emit("guardrail.violation", v.as_event(target), actor=actor)

    async def budget_update(self, *, final: bool = False) -> None:
        snap = self.engine.budget_snapshot()
        snap["by_member"] = {k: dict(v) for k, v in self.by_member.items()}
        if final:
            snap["final"] = True
        await self.sink.emit("budget.update", snap, durable=final)

    # -------------------------------------------------- approvals
    async def request_approval(
        self,
        member: Actor,
        summary: str,
        risk: list[str],
        tool_call_id: str | None = None,
        *,
        max_wait_s: float | None = None,
    ) -> dict[str, Any]:
        aid = f"apr_{uuid.uuid4().hex[:12]}"
        auto = self.auto_approves(risk)
        self.notify(
            "approval.requested",
            {
                "run_id": str(self.run_id),
                "approval_id": aid,
                "summary": summary,
                "risk": risk,
                **({"auto": True} if auto else {}),
            },
        )
        await self.sink.emit(
            "approval.requested",
            {
                "approval_id": aid,
                "tool_call_id": tool_call_id,
                "member_id": member.member_id,
                "action_summary": summary,
                "risk": risk,
                "rule": "approval_required",
                **({"auto": True} if auto else {}),
            },
            actor=member,
        )
        if auto:
            # Asked and answered at once, but on the record like any other decision.
            decision = dict(AUTO_APPROVED)
            APPROVALS.labels("approved").inc()
            await self.sink.emit("approval.resolved", {"approval_id": aid, **decision}, actor=Actor.system())
            return decision
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.approvals[aid] = Approval(aid, member.member_id or "", summary, risk, fut)
        # The run's runtime limit keeps running while it waits: never wait past it. A request to
        # raise a limit passes ``max_wait_s``: its wait is not counted toward the runtime.
        remaining = self.engine.rails.max_runtime_minutes * 60 - self.engine.runtime_s
        if max_wait_s is not None:
            remaining = max_wait_s
        wait_s = max(min(self.approval_timeout_s, remaining), 0.0)
        try:
            decision = await asyncio.wait_for(fut, timeout=wait_s)
        except TimeoutError:
            reason = "approval timed out" if self.approval_timeout_s <= remaining else "runtime limit reached"
            decision = {"decision": "expired", "reason": reason}
        finally:
            self.approvals.pop(aid, None)
        APPROVALS.labels(str(decision.get("decision", "unknown"))).inc()
        by = Actor.system() if decision.get("by") == "auto" else Actor.user()
        await self.sink.emit("approval.resolved", {"approval_id": aid, **decision}, actor=by)
        return decision

    async def adjust_budget(
        self,
        *,
        add_usd: float | None = None,
        add_tokens: int | None = None,
        buffer_usd: float | None = None,
        buffer_tokens: int | None = None,
    ) -> dict[str, Any]:
        """The user raises the budget now (``add_*``) or sets its reserve (``buffer_*``) on a live run."""
        rails = self.engine.rails
        changes: dict[str, Any] = {}
        for rule, add in (("budget.usd", add_usd), ("budget.tokens", add_tokens)):
            current = self.engine.limit(rule)
            if add and current is not None:
                self.engine.set_limit(rule, float(current) + add)
                changes[rule] = {"from": current, "to": self.engine.limit(rule)}
        if buffer_usd is not None:
            rails.budget.buffer_usd = round(float(buffer_usd), 4)
            changes["buffer_usd"] = rails.budget.buffer_usd
        if buffer_tokens is not None:
            rails.budget.buffer_tokens = int(buffer_tokens)
            changes["buffer_tokens"] = rails.budget.buffer_tokens
        if changes:
            await self.sink.emit("budget.adjusted", changes, actor=Actor.user())
            await self.budget_update()
        return self.engine.budget_snapshot()

    def auto_approves(self, risk: list[str]) -> bool:
        """Whether auto mode answers a request with these risk tags right now."""
        if "limit_extension" in risk:
            return self.controls.auto_extensions
        return self.controls.auto_tools

    def set_auto_mode(self, *, tools: bool | None = None, extensions: bool | None = None) -> dict[str, bool]:
        """Switch auto mode while the run is live; approves the open requests that now qualify.

        The run's guardrails follow, so sub-councils started from now on inherit the new setting.
        """
        if tools is not None:
            self.controls.auto_tools = self.engine.rails.auto_mode = tools
        if extensions is not None:
            self.controls.auto_extensions = self.engine.rails.extensions.auto_approve = extensions
        for approval in list(self.approvals.values()):
            if not approval.future.done() and self.auto_approves(approval.risk):
                approval.future.set_result(dict(AUTO_APPROVED))
        return self.auto_mode()

    def auto_mode(self) -> dict[str, bool]:
        return {"tools": self.controls.auto_tools, "extensions": self.controls.auto_extensions}

    def resolve_approval(self, approval_id: str, decision: dict[str, Any]) -> bool:
        approval = self.approvals.get(approval_id)
        if approval is None or approval.future.done():
            return False
        approval.future.set_result(decision)
        return True

    def expire_approvals(self, reason: str) -> None:
        """Resolve every open approval as expired (cancel, run end) so no agent stays parked."""
        for approval in list(self.approvals.values()):
            if not approval.future.done():
                approval.future.set_result({"decision": "expired", "reason": reason})

    # -------------------------------------------------- corrections
    def corrections_for(
        self, member_id: str, seat: str | None = None, *, shared: bool = True
    ) -> tuple[list[Correction], list[Correction]]:
        """Return ``(one_shot, standing)`` corrections that apply to a member, taking the one-shot
        ones off the queue.

        ``seat`` names the piece of work asking (``AgentRunner.delivery``): it takes the
        corrections addressed to it and, when ``shared``, the member's unaddressed ones. Without a
        seat every queued correction is taken. The queue is read and cut without an ``await``, so
        two tasks of one member never both take the same correction.
        """
        # Council-wide one-shot corrections are fanned out per member when issued.
        queue = self.controls.pending.get(member_id)
        one_shot: list[Correction] = []
        if queue:
            if seat is None and shared:
                one_shot = list(queue)
            else:
                one_shot = [c for c in queue if c.seat == seat or (shared and c.seat is None)]
            taken = {id(c) for c in one_shot}
            queue[:] = [c for c in queue if id(c) not in taken]
            if not queue:
                self.controls.pending.pop(member_id, None)
        standing = self.controls.standing.get(member_id, []) + self.controls.standing.get("council", [])
        return one_shot, standing

    def open_seat(self, seat: str) -> None:
        """A piece of work started: corrections of its thoughts are addressed to it."""
        self.active_seats.add(seat)

    def release_corrections(self, member_id: str, seat: str) -> None:
        """A piece of work ended: corrections still addressed to it go to the member's own work."""
        self.active_seats.discard(seat)
        for c in self.controls.pending.get(member_id, ()):
            if c.seat == seat:
                c.seat = None

    def seat_of(self, member_id: str, thought_id: str | None) -> str | None:
        """The piece of ``member_id``'s work, still under way, that produced ``thought_id`` (None
        when the thought is unknown, another member's, or its work is done)."""
        owner, seat = self.thought_seats.get(thought_id or "", ("", ""))
        return seat if owner == member_id and seat in self.active_seats else None

    def note_thought(self, thought_id: str, member_id: str, seat: str) -> None:
        """Remember which piece of work produced a thought, so a correction of that thought
        (``RunManager._correct``) reaches it. Only the newest thoughts are kept."""
        self.thought_seats[thought_id] = (member_id, seat)
        while len(self.thought_seats) > THOUGHT_SEATS_KEPT:
            self.thought_seats.popitem(last=False)

    def forget_member(self, member_id: str) -> None:
        """Drop what is queued for a member that left the council (a helper)."""
        self.controls.pending.pop(member_id, None)
        self.controls.standing.pop(member_id, None)

    def corrections_for_peek(self, member_id: str) -> tuple[list[Correction], list[Correction]]:
        """Like ``corrections_for`` but without consuming one-shot corrections."""
        return (
            list(self.controls.pending.get(member_id, [])),
            self.controls.standing.get(member_id, []) + self.controls.standing.get("council", []),
        )
