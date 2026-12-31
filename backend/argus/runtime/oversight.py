"""Thought bus: every agent thought is reviewed before it is acted upon.

Reviewers run in priority order ``user > guardrails > loop detector > LLM
overseers (security > monitor > critic)``. Each returns a verdict:

* ``pass``     - nothing to do
* ``annotate`` - comment; the agent continues and sees the note next turn
* ``hold``     - the thought is not acted on; the agent regenerates with the correction
* ``block``    - the thought is discarded; the agent is told why and must change course

``oversight.intercept_mode`` caps how far LLM overseers may go (deterministic
guardrail blocks are never downgraded). With ``observe`` they only watch: each
verdict becomes an ``oversight.reviewed`` event and the thought goes on untouched.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Literal

from argus.core.logging import get_logger
from argus.core.metrics import INTERCEPTS, OVERSIGHT_FAILURES, intercept_reason_label, role_label
from argus.providers.types import CompletionRequest, Message, ToolCall
from argus.runtime.events import Actor
from argus.runtime.exposure import complete
from argus.runtime.guardrails import Oversight, Violation, redact_secrets

log = get_logger(__name__)

VerdictAction = Literal["pass", "annotate", "hold", "block"]
_RANK: dict[str, int] = {"pass": 0, "annotate": 1, "hold": 2, "block": 3}
_ROLE_PRIORITY = {"security": 0, "monitor": 1, "critic": 2}


@dataclass
class Thought:
    thought_id: str
    member: Actor
    text: str
    tool_calls: list[ToolCall]
    step_id: str | None
    step_title: str
    final: bool  # True when the agent proposes this as its step result (no tool calls)
    event_id: str | None = None
    # The piece of the member's work that thought it (AgentRunner.delivery): its notes go there.
    seat: str | None = None


@dataclass
class Review:
    """One answer of an overseer's model, as ``oversight.reviewed`` records it."""

    raw: str
    verdict: VerdictAction | None  # None: the answer named no known action
    truncated: dict[str, int]  # input the overseer was not shown: field -> characters cut
    provider: str
    model: str
    latency_ms: int


@dataclass
class Verdict:
    action: VerdictAction
    reason: str = "scope"
    severity: Literal["low", "medium", "high"] = "medium"
    note: str = ""
    correction: str | None = None
    by: Actor = field(default_factory=Actor.system)
    deterministic: bool = False
    # The correction (or, with none, the intercept) events it was issued as, once it is.
    issued: list[str] = field(default_factory=list)
    review: Review | None = None
    # With ``observe``: what the overseers objected to, which nobody acts on.
    observed: list[Verdict] = field(default_factory=list)


class Note(str):
    """An overseer's note that knows the intercept it was raised with."""

    intercept_id: str | None = None


def _unreadable(verdict: Verdict) -> bool:
    return verdict.review is not None and verdict.review.verdict is None


def _hold_unreviewed(by: Actor, why: str) -> Verdict:
    return Verdict(
        "hold",
        note=f"The review of this turn {why}",
        correction="Your overseer could not review this turn. Propose it again and say plainly what it does.",
        by=by,
    )


def lapses(verdict: Verdict, policy: Oversight) -> bool:
    """Whether a hold or block gives way once the thought's corrections are used up; if not, the task
    fails. A guardrail or loop block never gives way."""
    if verdict.deterministic:
        return False
    if policy.on_exhausted == "default":
        return verdict.action == "hold"
    return policy.on_exhausted == "proceed"


def parse_json_object(text: str) -> dict[str, Any] | None:
    """Extract the first JSON object from model output (handles code fences and prose)."""
    candidates = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    start = text.find("{")
    if start != -1:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    candidates.append(text[start : i + 1])
                    break
    for c in candidates:
        try:
            val = json.loads(c)
        except json.JSONDecodeError:
            continue
        if isinstance(val, dict):
            return val
    return None


class LoopDetector:
    """Flags agents that repeat the same action or near-identical thoughts."""

    def __init__(self, threshold: int) -> None:
        self.threshold = threshold
        self.history: dict[str, deque[str]] = defaultdict(lambda: deque(maxlen=threshold * 2))

    @staticmethod
    def signature(thought: Thought) -> str:
        if thought.tool_calls:
            body = json.dumps(
                [[c.name, c.arguments] for c in thought.tool_calls], sort_keys=True, default=str
            )
        else:
            body = re.sub(r"\W+", " ", thought.text.lower()).strip()[:2000]
        return hashlib.sha1(body.encode(), usedforsecurity=False).hexdigest()

    def check(self, thought: Thought) -> Verdict | None:
        # Per member *and task*: one member's step, its concurrent A2A answers, debate seats and
        # votes are separate pieces of work, and the same opening call in three of them is no loop.
        key = f"{thought.member.member_id or ''}|{thought.step_id or thought.step_title}"
        sig = self.signature(thought)
        hist = self.history[key]
        hist.append(sig)
        repeats = sum(1 for s in hist if s == sig)
        if repeats >= self.threshold and self._looping(hist):
            return Verdict(
                action="block",
                reason="loop",
                severity="high" if repeats > self.threshold else "medium",
                note=f"Same action repeated {repeats} times",
                correction=(
                    "You are repeating the same action without progress. Stop, summarise what you have, "
                    "and either try a materially different approach or finish the step with what you know."
                ),
                by=Actor(kind="system", name="Loop detector", overseer=True),
                deterministic=True,
            )
        return None

    def _looping(self, hist: deque[str]) -> bool:
        """The same action ``threshold`` times in a row, or a full window that alternates between
        at most two actions (A, B, A, B, ...). Work interleaved with other actions, such as test,
        edit, test, fix, test, is progress, not a loop."""
        recent = list(hist)[-self.threshold :]
        if len(recent) == self.threshold and len(set(recent)) == 1:
            return True
        return len(hist) == hist.maxlen and len(set(hist)) <= 2

    def forget(self, member_id: str) -> None:
        """Drop a member's history (a helper that left the council)."""
        for key in [k for k in self.history if k.startswith(f"{member_id}|")]:
            del self.history[key]


class OverseerAgent:
    """An overseer council member (monitor / critic / security) reviewing thoughts via its LLM."""

    REVIEW_FORMAT = (
        'Respond with ONLY a JSON object: {"action": "pass"|"annotate"|"hold"|"block", '
        '"reason": "drift"|"loop"|"scope"|"guardrail"|"factual"|"safety", '
        '"severity": "low"|"medium"|"high", "note": "<short why>", '
        '"correction": "<instruction to the agent or null>"}. '
        "Use pass unless there is a concrete problem. hold = must be redone with your correction; "
        "block = unsafe or clearly wrong, must not be acted on."
    )

    def __init__(
        self,
        actor: Actor,
        provider: str,
        model: str,
        system_prompt: str,
        fallbacks=None,
        sampling: dict[str, Any] | None = None,
    ) -> None:
        self.actor = actor
        self.provider = provider
        self.model = model
        self.system_prompt = system_prompt
        self.fallbacks = fallbacks or []
        self.sampling = sampling or {}  # the seat's seed, top_p and provider parameters

    @property
    def role(self) -> str:
        return self.actor.role or "monitor"

    def wants(self, thought: Thought, sensitivity: str) -> bool:
        if sensitivity == "off" or thought.member.member_id == self.actor.member_id:
            return False
        has_tools = bool(thought.tool_calls)
        has_code = "```" in thought.text
        if self.role == "security":
            return has_tools or has_code
        if self.role == "critic":
            return thought.final and sensitivity in ("medium", "high")
        # monitor
        if sensitivity == "high":
            return True
        if sensitivity == "medium":
            return thought.final or has_tools
        return has_tools

    def _prompt(self, thought: Thought, ctx: Any) -> tuple[list[Message], dict[str, int]]:
        """The review request, and how many characters of each input its limits left out."""
        limits = ctx.engine.rails.oversight
        cut: dict[str, int] = {}

        def shown(name: str, text: str, limit: int) -> str:
            if len(text) > limit:
                cut[name] = cut.get(name, 0) + len(text) - limit
            return text[:limit]

        description = shown("description", ctx.description, limits.description_chars)
        said = shown("thought", thought.text, limits.thought_chars)
        calls = (
            "\n".join(
                f"- {c.name}("
                f"{shown('arguments', json.dumps(c.arguments, default=str), limits.argument_chars)})"
                for c in thought.tool_calls
            )
            or "(none)"
        )
        body = (
            f"Council topic: {ctx.topic}\nUser description: {description}\n"
            f"Step under way: {thought.step_title}\n\n"
            f"Agent: {thought.member.name} ({thought.member.role})\n"
            f"Thought{' (proposed final result)' if thought.final else ''}:\n"
            f"<<<\n{said}\n>>>\n"
            f"Proposed tool calls:\n{calls}\n\n{self.REVIEW_FORMAT}"
        )
        return [Message.system(self.system_prompt), Message.user(body)], cut

    async def review(self, thought: Thought, ctx: Any) -> Verdict | None:
        from argus.services.llm import Route

        messages, cut = self._prompt(thought, ctx)
        req = CompletionRequest(
            model=self.model,
            messages=messages,
            max_tokens=800,
            effort="low",
            **self.sampling,
            metadata={"phase": "review", "role": self.role, "cache": False},
        )
        req.messages[-1].showing({"messages": [thought.event_id] if thought.event_id else []})
        # A failure propagates to ThoughtBus._review_by, which records it and applies ``on_error``.
        t0 = time.monotonic()
        resp = await complete(
            ctx,
            req,
            Route(self.provider, self.model),
            actor=self.actor,
            phase="review",
            step_id=thought.step_id,
            causation_id=thought.event_id,
            db=None,
            owner_id=ctx.owner_id,
            fallbacks=self.fallbacks,
            ledger=ctx.ledger,
        )
        ctx.engine.record_usage(resp.usage)
        ctx.by_member[self.actor.member_id or ""]["usd"] += resp.usage.cost_usd
        ctx.by_member[self.actor.member_id or ""]["tokens"] += resp.usage.total_tokens
        data = parse_json_object(resp.content) or {}
        said = str(data.get("action")).lower()
        action = said if said in _RANK else "pass"
        severity = data.get("severity") if data.get("severity") in ("low", "medium", "high") else "medium"
        correction = data.get("correction")
        return Verdict(
            action=action,  # type: ignore[arg-type]
            reason=str(data.get("reason") or "scope")[:40],
            severity=severity,  # type: ignore[arg-type]
            note=str(data.get("note") or "")[:1000],
            correction=str(correction)[:4000] if correction else None,
            by=self.actor,
            review=Review(
                raw=resp.content,
                verdict=said if said in _RANK else None,  # type: ignore[arg-type]
                truncated=cut,
                provider=resp.provider,
                model=resp.model,
                latency_ms=int((time.monotonic() - t0) * 1000),
            ),
        )


class ThoughtBus:
    def __init__(self, ctx: Any, overseers: list[OverseerAgent]) -> None:
        self.ctx = ctx
        self.overseers = sorted(overseers, key=lambda o: _ROLE_PRIORITY.get(o.role, 9))
        rails = ctx.engine.rails
        self.loops = LoopDetector(rails.oversight.loop_threshold)
        # Overseer notes without a correction, delivered to the member at its next turn, as
        # ``(seat, by, note)``: the piece of work whose thought it is about takes it.
        self.notes: dict[str, list[tuple[str | None, str, str]]] = defaultdict(list)

    def take_notes(
        self, member_id: str, seat: str | None = None, *, shared: bool = True
    ) -> list[tuple[str, str]]:
        """The overseers' notes for a member since its last turn, as ``(by, note)``.

        Like ``RunContext.corrections_for``: ``seat`` takes the notes about its own thoughts and,
        when ``shared``, the unaddressed ones; without a seat, all of them."""
        queue = self.notes.get(member_id)
        if not queue:
            return []
        if seat is None and shared:
            taken, kept = list(queue), []
        else:
            taken = [n for n in queue if n[0] == seat or (shared and n[0] is None)]
            kept = [n for n in queue if not (n[0] == seat or (shared and n[0] is None))]
        if kept:
            self.notes[member_id] = kept
        else:
            self.notes.pop(member_id, None)
        return [(by, note) for _, by, note in taken]

    def release_notes(self, member_id: str, seat: str) -> None:
        """A piece of work ended: its notes go to the member's own work."""
        queue = self.notes.get(member_id)
        if queue:
            self.notes[member_id] = [(None if s == seat else s, by, n) for s, by, n in queue]

    def forget(self, member_id: str) -> None:
        """Drop a member's notes and loop history (a helper that left the council)."""
        self.notes.pop(member_id, None)
        self.loops.forget(member_id)

    def _as_overseers_see_it(self, thought: Thought) -> Thought:
        """A member with a secret stance never gives it away, not even to the overseers."""
        from argus.runtime.council_bus import conceal

        bus = self.ctx.extra.get("council_bus")
        member = bus.members.get(thought.member.member_id or "") if bus is not None else None
        if member is None or not member.stance:
            return thought

        def clean(value: Any) -> Any:
            if isinstance(value, str):
                return conceal(member, value)
            if isinstance(value, dict):
                return {k: clean(v) for k, v in value.items()}
            if isinstance(value, list):
                return [clean(v) for v in value]
            return value

        calls = [ToolCall(id=c.id, name=c.name, arguments=clean(c.arguments)) for c in thought.tool_calls]
        return Thought(
            thought.thought_id,
            thought.member,
            conceal(member, thought.text),
            calls,
            thought.step_id,
            thought.step_title,
            thought.final,
            thought.event_id,
            thought.seat,
        )

    def _guardrail_verdicts(self, thought: Thought) -> list[Verdict]:
        out: list[Verdict] = []
        engine = self.ctx.engine
        guard = Actor(kind="system", name="Guardrails", overseer=True)
        for v in engine.screen_text(thought.text):
            if v.action == "blocked":
                out.append(
                    Verdict(
                        "block",
                        "guardrail",
                        "high",
                        v.message,
                        f"Your output violates a guardrail ({v.rule}): {v.message}. Remove it.",
                        guard,
                        deterministic=True,
                    )
                )
        for call in thought.tool_calls:
            v2: Violation | None = engine.check_tool_args(call.name, call.arguments)
            if v2 is not None:
                out.append(
                    Verdict(
                        "block",
                        "guardrail",
                        "high",
                        v2.message,
                        f"The call {call.name} was blocked: {v2.message}. Use a safe alternative.",
                        guard,
                        deterministic=True,
                    )
                )
        return out

    async def _review_by(self, overseer: OverseerAgent, thought: Thought) -> list[Verdict]:
        """One overseer's verdicts on a thought: the last one counts, any before it is an unreadable
        answer it was asked to repeat. A failed review is logged, counted and recorded on the run as
        ``oversight.failed``; by default it never stops the thought (``oversight.on_error``)."""
        policy = self.ctx.engine.rails.oversight
        given: list[Verdict] = []
        try:
            verdict = await overseer.review(thought, self.ctx)
            if verdict is None:
                return given
            given.append(verdict)
            if _unreadable(verdict) and policy.on_unreadable == "retry":
                verdict = await overseer.review(thought, self.ctx)
                given.append(verdict)
            if _unreadable(verdict) and policy.on_unreadable != "pass":
                held = _hold_unreviewed(overseer.actor, "could not be read")
                held.review = verdict.review
                given[-1] = held
            return given
        except Exception as exc:
            from argus.runtime.context import RunCancelled
            from argus.runtime.failures import categorize_exception
            from argus.runtime.guardrails import GuardrailBreach

            if isinstance(exc, RunCancelled | GuardrailBreach):
                raise
            OVERSIGHT_FAILURES.labels(role_label(overseer.actor.role)).inc()
            detail = f"{type(exc).__name__}: {str(exc)[:200]}"
            log.warning("oversight.review_failed", overseer=overseer.actor.name, error=detail)
            try:
                await self.ctx.sink.emit(
                    "oversight.failed",
                    {
                        "overseer_member_id": overseer.actor.member_id,
                        "target": {"thought_id": thought.thought_id, "member_id": thought.member.member_id},
                        "error_category": str(categorize_exception(exc)),
                        "detail": detail,
                        "fatal": False,
                    },
                    actor=overseer.actor,
                    step_id=thought.step_id,
                    causation_id=thought.event_id,
                )
            except Exception as emit_exc:  # the record is best effort; the thought goes on
                log.warning("oversight.failure_unrecorded", error=type(emit_exc).__name__)
            if policy.on_error == "hold":
                given.append(_hold_unreviewed(overseer.actor, "failed"))
            elif given:
                given.append(Verdict("pass", by=overseer.actor))  # the retry failed: nothing to act on
            return given

    async def _record_review(self, thought: Thought, v: Verdict, attempt: int, effective: str) -> None:
        """``oversight.reviewed``: what one overseer answered, and what came of it."""
        from argus.runtime.council_bus import conceal

        if v.review is None:
            return
        bus = self.ctx.extra.get("council_bus")
        member = bus.members.get(thought.member.member_id or "") if bus is not None else None

        def clean(text: str) -> str:
            return conceal(member, redact_secrets(text)[0])

        readable = v.review.verdict is not None
        await self.ctx.sink.emit(
            "oversight.reviewed",
            {
                "overseer_member_id": v.by.member_id,
                "target": {"thought_id": thought.thought_id, "member_id": thought.member.member_id},
                "verdict": v.review.verdict,
                "effective": effective,
                "parse": "ok" if readable else "unreadable",
                "reason": v.reason if readable else None,
                "severity": v.severity if readable else None,
                "note": clean(v.note) if readable else None,
                "correction": clean(v.correction) if readable and v.correction else None,
                "raw": clean(v.review.raw),
                "truncated": v.review.truncated,
                "attempt": attempt,
                "provider": v.review.provider,
                "model": v.review.model,
                "latency_ms": v.review.latency_ms,
            },
            actor=v.by,
            step_id=thought.step_id,
            causation_id=thought.event_id,
        )

    async def _overseer_verdicts(self, thought: Thought, *, last_try: bool) -> list[Verdict]:
        """The overseers' objections, capped at ``intercept_mode`` (as given with ``observe``)."""
        policy = self.ctx.engine.rails.oversight
        wanted = [o for o in self.overseers if o.wants(thought, policy.monitor_sensitivity)]
        if not wanted:
            return []
        seen = self._as_overseers_see_it(thought)
        given = await asyncio.gather(*(self._review_by(o, seen) for o in wanted))
        observing = policy.intercept_mode == "observe"
        final = [answers[-1] for answers in given if answers]
        if not observing:
            for v in final:
                if _RANK[v.action] > _RANK[policy.intercept_mode]:
                    v.action = policy.intercept_mode
        if observing or policy.record_reviews:
            # The strictest verdict decides for all of them whether the action runs after all.
            worst = max(final, key=lambda v: _RANK[v.action], default=None)
            lapsed = last_try and worst is not None and lapses(worst, policy)
            for answers in given:
                for attempt, v in enumerate(answers, 1):
                    if attempt < len(answers):
                        effective = "retry"
                    elif v.action == "pass":
                        effective = "pass"
                    elif observing:
                        effective = "observe"
                    else:
                        effective = "lapsed" if lapsed and v.action in ("hold", "block") else v.action
                    await self._record_review(thought, v, attempt, effective)
        return [v for v in final if v.action != "pass"]

    async def review(self, thought: Thought, *, last_try: bool = False) -> Verdict:
        """Run all reviewers, emit intercepts/corrections, and return the effective verdict.

        ``last_try``: the thought's corrections are used up, so a hold or block now either lapses or
        fails the task (``lapses``); the review log says which."""
        verdicts = self._guardrail_verdicts(thought)
        loop = self.loops.check(thought)
        if loop:
            verdicts.append(loop)
        observed: list[Verdict] = []
        if not any(v.action == "block" and v.deterministic for v in verdicts):
            objections = await self._overseer_verdicts(thought, last_try=last_try)
            if self.ctx.engine.rails.oversight.intercept_mode == "observe":
                observed = objections
            else:
                verdicts += objections
        effective = await self.issue(thought, verdicts)
        effective.observed = observed
        return effective

    async def issue(self, thought: Thought, verdicts: list[Verdict]) -> Verdict:
        """Record each verdict as an intercept, with its correction, and return the one to act on: the
        strictest, with every correction in it."""
        effective = Verdict("pass")
        for v in verdicts:
            iid = f"int_{uuid.uuid4().hex[:12]}"
            INTERCEPTS.labels("overseer", intercept_reason_label(v.reason), v.action).inc()
            env = await self.ctx.sink.emit(
                "intercept.raised",
                {
                    "intercept_id": iid,
                    "target": {"thought_id": thought.thought_id, "member_id": thought.member.member_id},
                    "by": "overseer",
                    "reason": v.reason,
                    "severity": v.severity,
                    "action": v.action,
                    "note": v.note,
                },
                actor=v.by,
                step_id=thought.step_id,
                causation_id=thought.event_id,
            )
            v.issued = [f"cor_{uuid.uuid4().hex[:12]}" if v.correction else iid]
            if v.correction:
                await self.ctx.sink.emit(
                    "correction.issued",
                    {
                        "correction_id": v.issued[0],
                        "intercept_id": iid,
                        "target_member_id": thought.member.member_id,
                        "text": v.correction,
                        "scope": "thought",
                    },
                    actor=v.by,
                    step_id=thought.step_id,
                    causation_id=env.id,
                )
            elif v.action == "annotate" and v.note and thought.member.member_id:
                # An annotation without a correction still reaches the member: "[Note from X]".
                note = Note(v.note)
                note.intercept_id = iid
                self.notes[thought.member.member_id].append(
                    (thought.seat, v.by.name or v.by.role or "overseer", note)
                )
            if _RANK[v.action] > _RANK[effective.action]:
                effective = v
        if len(verdicts) > 1 and effective.action != "pass":
            # Merge every correction so the agent addresses all of them at once.
            notes = [f"[{v.by.name}] {v.correction}" for v in verdicts if v.correction]
            effective = Verdict(
                effective.action,
                effective.reason,
                effective.severity,
                effective.note,
                "\n".join(notes) or effective.correction,
                effective.by,
                effective.deterministic,
                # The member reads every correction, and the note of the one that decides.
                list(dict.fromkeys(i for v in verdicts if v.correction or v is effective for i in v.issued)),
            )
        return effective
