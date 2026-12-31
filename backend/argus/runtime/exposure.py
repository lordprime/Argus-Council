"""What each model call was shown and who answered it: an exposure log, off unless a run asks for one.

``ctx.extra["prompt_sink"]`` switches it on. Every model call of the run then leaves the exact prompt
in the sink and two durable events: ``prompt.assembled`` before the call (the prompt's hash and the
ids of what went into it) and ``prompt.served`` after it (the model planned and the model that
answered). Off, nothing here does anything.

The ids come from the code that puts the text together: while a prompt is being built inside
``collecting``, each builder names what it adds with ``include``. They travel on the ``Message``, so
a message that leaves the history takes its ids with it. The kinds, and the ids they hold:

* ``notes``        board notes, by their number
* ``messages``     A2A messages (``msg_``), and a member's thought shown to others, by the id of its
  ``thought.completed`` event (``evt_``): "Working now", step outputs, a thought under review
* ``claims``       claims (``clm_``) and the challenges to them (``chl_``)
* ``corrections``  corrections and standing orders (``cor_``), and an overseer's note that carries no
  correction, by its intercept (``int_``)
* ``graph``        nodes of the council's graph; one that stands for a note or a claim counts there too

An item counts even where a length limit cut it short.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from argus.providers.types import CompletionRequest, CompletionResponse, Message
from argus.runtime.events import Actor

if TYPE_CHECKING:
    from argus.runtime.context import RunContext
    from argus.services.llm import Route

SINK = "prompt_sink"
KINDS = ("notes", "messages", "claims", "corrections", "graph")
Sources = dict[str, list[str]]


class PromptRecorder(Protocol):
    """Where prompts are kept (``argus.research.exposure.PromptSink``)."""

    async def record(self, call_id: str, messages: bytes, sources: Sources) -> str:
        """Store ``messages`` (see ``prompt_bytes``) and return its SHA-256."""
        ...


class CaptureError(BaseException):
    """A model call could not be recorded, so the run must stop.

    Not an ``Exception``: the runtime goes on without a review, a summary or a teammate's answer
    that failed, and none of those handlers may turn a hole in the record into a finished run.
    """


# ---------------------------------------------------------------- what a prompt is built from
_building: ContextVar[Sources | None] = ContextVar("prompt_sources", default=None)


@contextmanager
def collecting(ctx: RunContext) -> Iterator[Sources | None]:
    """The ids ``include`` is given inside the block; None (and no cost) with capture off."""
    if ctx.extra.get(SINK) is None:
        yield None
        return
    sources: Sources = {}
    token = _building.set(sources)
    try:
        yield sources
    finally:
        _building.reset(token)


def include(kind: str, *ids: Any) -> None:
    """The prompt being built, if one is recorded, contains these items."""
    sources = _building.get()
    if sources is None:
        return
    known = sources.setdefault(kind, [])
    for i in ids:
        if i is not None and str(i) not in known:
            known.append(str(i))


def merged(parts: Iterable[Sources | None]) -> Sources:
    """Every kind with its ids, first seen first."""
    out: Sources = {k: [] for k in KINDS}
    for part in parts:
        for kind, ids in (part or {}).items():
            out[kind] += [i for i in ids if i not in out[kind]]
    return out


def sources_of(messages: Iterable[Message]) -> Sources:
    return merged(m.sources for m in messages)


# ---------------------------------------------------------------- the record of a call
def prompt_bytes(req: CompletionRequest) -> bytes:
    """The messages and tools of a request as one canonical text: what is hashed and stored.

    Fields at their default are left out, so the text reads back into the same objects.
    """
    prompt = {
        "messages": [m.model_dump(mode="json", exclude_defaults=True) for m in req.messages],
        "tools": [t.model_dump(mode="json", exclude_defaults=True) for t in req.tools],
    }
    return json.dumps(prompt, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


@dataclass
class Call:
    """One recorded model call, from ``record_prompt`` to ``record_served``."""

    ctx: RunContext
    id: str
    planned: Route  # the seat's own model
    requested: Route  # where this call was sent (a light seat, a compressor, a fallback)
    actor: Actor
    step_id: str | None

    async def emit(self, type_: str, data: dict[str, Any], causation_id: str | None = None) -> None:
        await self.ctx.sink.emit(
            type_, data, actor=self.actor, step_id=self.step_id, causation_id=causation_id
        )


def _failed(ctx: RunContext, exc: Exception) -> CaptureError:
    error = CaptureError(f"model call not recorded: {type(exc).__name__}: {str(exc)[:300]}")
    # Kept: a helper working on its own can fail without anyone waiting for it.
    ctx.extra["capture_failed"] = str(error)
    return error


async def record_prompt(
    ctx: RunContext,
    req: CompletionRequest,
    route: Route,
    *,
    actor: Actor,
    phase: str,
    planned: Route | None = None,
    step_id: str | None = None,
    causation_id: str | None = None,
) -> Call | None:
    """Store the prompt of a call about to be made; None with capture off.

    Called right before the request goes to the router, so nothing changes it afterwards. The
    router's own retries send the same prompt and are part of the same call.
    """
    sink: PromptRecorder | None = ctx.extra.get(SINK)
    if sink is None:
        return None
    if ctx.extra.get("capture_failed"):
        raise CaptureError(ctx.extra["capture_failed"])
    call = Call(ctx, f"call_{uuid.uuid4().hex[:16]}", planned or route, route, actor, step_id)
    try:
        prompt = prompt_bytes(req)
        sources = sources_of(req.messages)
        sha256 = await sink.record(call.id, prompt, sources)
        if sha256 != hashlib.sha256(prompt).hexdigest():
            raise ValueError("the sink stored something other than the prompt")
        await call.emit(
            "prompt.assembled",
            {
                "call_id": call.id,
                "sha256": sha256,
                "chars": len(prompt.decode()),
                "member_id": actor.member_id,
                "phase": phase,
                "sources": sources,
            },
            causation_id,
        )
    except Exception as exc:
        raise _failed(ctx, exc) from exc
    return call


async def record_served(call: Call | None, response: CompletionResponse) -> None:
    """Who answered ``call``, beside who should have."""
    if call is None:
        return
    try:
        await call.emit(
            "prompt.served",
            {
                "call_id": call.id,
                "planned": {"provider": call.planned.provider, "model": call.planned.model},
                "requested": {"provider": call.requested.provider, "model": call.requested.model},
                "provider": response.provider,
                "finish_reason": response.finish_reason,
                "cached": response.cached,
                **served_identity(response),
            },
        )
    except Exception as exc:
        raise _failed(call.ctx, exc) from exc


def served_identity(response: CompletionResponse) -> dict[str, Any]:
    """The model that answered, and what became of the request's sampling settings (for events)."""
    return {
        "served_model": response.served_model,
        "fingerprint": response.fingerprint,
        "seed_applied": response.seed_applied,
        "unsupported": response.unsupported,
    }


async def complete(
    ctx: RunContext,
    req: CompletionRequest,
    route: Route,
    *,
    actor: Actor,
    phase: str,
    planned: Route | None = None,
    step_id: str | None = None,
    causation_id: str | None = None,
    **options: Any,
) -> CompletionResponse:
    """``ctx.llm.complete`` on the record (when the run keeps one)."""
    call = await record_prompt(
        ctx,
        req,
        route,
        actor=actor,
        phase=phase,
        planned=planned,
        step_id=step_id,
        causation_id=causation_id,
    )
    response = await ctx.llm.complete(req, route, **options)
    await record_served(call, response)
    return response
