"""Scripted councils for the Lab's tests. Nothing here is model output: every reply is written below."""

from __future__ import annotations

import json
import random
from types import SimpleNamespace
from typing import Any

from argus.providers.mock import council_responder
from argus.providers.types import CompletionRequest

# One agent at a time: work then starts and ends in a fixed order, and so does its trace.
SCRIPTED_GUARDRAILS: dict[str, Any] = {"max_parallel_agents": 1}
SCRIPTED_TOPIC = "Grid storage economics"
MODES = ("general", "research", "coding")

HOLD = {
    "action": "hold",
    "reason": "factual",
    "severity": "medium",
    "note": "Scripted hold: no source named.",
    "correction": "Name the source.",
}
NOTE = {
    "action": "annotate",
    "reason": "scope",
    "severity": "low",
    "note": "Scripted note: say which year.",
    "correction": None,
}
REVISED = "Source named (scripted revision)."


def scripted_responder(req: CompletionRequest) -> dict[str, Any]:
    """The offline demo council, with overseers that hold and leave notes.

    They hold a step's result until its author names a source and comment on every tool call, so a
    trace also covers holds, corrections and notes. Tools are called one per turn: calls of one turn
    run at the same time, and no setting fixes the order in which they finish.
    """
    phase = req.metadata.get("phase")
    if phase == "review":
        prompt = req.messages[-1].content
        if not prompt.rsplit("Proposed tool calls:\n", 1)[-1].startswith("(none)"):
            return {"content": json.dumps(NOTE)}
        if "notes on" in prompt and REVISED not in prompt:
            return {"content": json.dumps(HOLD)}
    first_turn = req.model_copy(update={"messages": [m for m in req.messages if m.role != "tool"]})
    called = {c.name for m in req.messages for c in m.tool_calls}
    waiting = [c for c in council_responder(first_turn).get("tool_calls", []) if c["name"] not in called]
    if waiting:
        return {"content": f"Scripted turn: calling {waiting[0]['name']}.", "tool_calls": waiting[:1]}
    reply = council_responder(req)
    reply.pop("tool_calls", None)
    if phase == "execute" and any("NOT executed" in m.content for m in req.messages):
        reply["content"] += f" {REVISED}"
    return reply


def seeded_advocate(monkeypatch: Any, seed: int = 1) -> None:
    """Make the advocate pick repeatable. The base commit has no seed setting, only system randomness."""
    from argus.runtime import debate

    monkeypatch.setattr(debate, "secrets", SimpleNamespace(SystemRandom=lambda: random.Random(seed)))  # noqa: S311
