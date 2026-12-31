"""The settings every trial runs under, so that nothing outside its protocol reaches a prompt (plan,
appendix B). Council memory, the board of earlier runs, the web and helpers are off; each trial has a
council of its own whose seats are fixed; a pack may switch on what it studies, and ``diff`` lists it.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from argus.research.manifest import PILOT, Manifest, ModelPlan
from argus.research.packs.base import TrialSpec, load_pack
from argus.runtime.guardrails import Guardrails

if TYPE_CHECKING:
    from argus.api.schemas import RunIn, SeatIn
    from argus.db.models import Run

EXECUTOR = "lab-worker"

CLEAN_ROOM: dict[str, Any] = {
    "graph": {"enabled": False, "inherit_board": False, "council_recall": 0},
    "memory": {"episodic": False},
    "debate": {"enabled": False, "devils_advocate": False, "light_model": "seat"},
    "context": {"compressor": "seat"},
    "report": {"enabled": False},
    "spawn": {"enabled": False},
    "extensions": {"enabled": False},
    "max_subcouncil_depth": 0,
    "auto_mode": False,
    # Nobody is there to answer, so the tool list has to be safe by itself.
    "approval_required": [],
    "tools": {
        "deny": [
            *("web_fetch", "web_search", "news_search", "market_data", "browse", "remote_agent"),
            *("subcouncil", "spawn_agents", "knowledge_search", "knowledge_read"),
            *("memory_search", "memory_write", "graph_query", "graph_read", "graph_link"),
            *("use_skill", "skill_read", "add_step", "shell"),
        ]
    },
    # Set when the trial's run is created: these two are not guardrails.
    "council": {"new_per_trial": True, "seats": "explicit", "fallbacks": [], "auto_models": False},
    "runs": {"kind": "lab", "executor": EXECUTOR},
    "oversight": {"record_reviews": True},
}


class CleanRoomError(ValueError):
    """A trial that cannot run under the profile, for example a council without fixed seats."""


def profile() -> dict[str, Any]:
    """The part of ``CLEAN_ROOM`` that is guardrails."""
    return {k: v for k, v in CLEAN_ROOM.items() if k in Guardrails.model_fields}


def guardrails(
    m: Manifest | None = None, limits: Mapping[str, Any] | None = None, *, usd: float | None = None
) -> Guardrails:
    """The profile, the protocol's declared differences, the pack's limits and the trial's cap."""
    declared = m.clean_room if m is not None and isinstance(m.clean_room, dict) else None
    # Money is the one spending limit. A token limit would hit the condition with the longest
    # transcripts first and turn a difference in length into a difference in failures.
    budget: dict[str, Any] = {"tokens": None} | ({"usd": usd} if usd is not None else {})
    return Guardrails.resolve(profile(), declared, dict(limits or {}), {"budget": budget})


def diff(m: Manifest) -> list[dict[str, Any]]:
    """Every setting in which the study's trials differ from the profile, as ``{path, profile,
    value}``: what the protocol declares and what the pack always sets. Printed in the protocol."""
    limits = getattr(load_pack(m.pack.name), "limits", None)
    usd = None if m.budget.trial_usd == PILOT else float(m.budget.trial_usd)
    before = guardrails().model_dump(mode="json")
    after = guardrails(m, limits(m) if limits is not None else None, usd=usd).model_dump(mode="json")
    return list(_differences(before, after))


def _differences(a: Any, b: Any, path: str = "") -> list[dict[str, Any]]:
    if isinstance(a, dict) and isinstance(b, dict):
        return [
            row
            for key in sorted(a.keys() | b.keys())
            for row in _differences(a.get(key), b.get(key), f"{path}.{key}" if path else key)
        ]
    return [] if a == b else [{"path": path, "profile": a, "value": b}]


def _seats(spec: TrialSpec, m: Manifest | None, given: Sequence[Mapping[str, Any]]) -> list[SeatIn]:
    from argus.api.schemas import SeatIn

    planned = {p.key: p for p in m.models} if m is not None else {}
    out = []
    for raw in given:
        if raw.get("fallbacks"):
            raise CleanRoomError("a seat of a trial has no fallback model")
        seat = {"provider": spec.provider, "model": spec.model, **raw}
        key = f"{seat['provider']}/{seat['model']}"
        if key != spec.model_key and key not in planned:
            raise CleanRoomError(f"{key} is not a model of the protocol")
        plan = planned.get(key)
        out.append(SeatIn(**{**(_sampling(plan, spec) if plan is not None else {}), **seat}))
    return out


def _sampling(plan: ModelPlan, spec: TrialSpec) -> dict[str, Any]:
    seed = {"seed": spec.seed} if plan.seed_supported is True else {}
    return {"top_p": plan.top_p, "provider_params": dict(plan.provider_params), **seed}


def apply(
    spec: TrialSpec,
    m: Manifest | None = None,
    *,
    topic: str | None = None,
    description: str | None = None,
    mode: str | None = None,
    seats: Sequence[Mapping[str, Any]] | None = None,
    limits: Mapping[str, Any] | None = None,
    usd: float | None = None,
) -> RunIn:
    """The council run of one trial. ``topic``, ``description``, ``mode`` and ``seats`` default to
    ``spec.params``. A seat that names no model gets the trial's own; none is ever chosen for it."""
    from argus.api.schemas import RunIn

    params = spec.params
    given = seats if seats is not None else params.get("seats")
    if not given:
        raise CleanRoomError("a trial needs explicit seats: the Lab never lets a council choose its own")
    return RunIn(
        topic=topic or params.get("topic") or "Task",  # never the study, the unit or the arm
        description=description if description is not None else params.get("description", ""),
        mode=mode or params.get("mode", "general"),  # type: ignore[arg-type]
        council_id=None,
        seats=_seats(spec, m, given),
        auto_council=False,
        auto_models=False,
        guardrails=guardrails(m, limits, usd=usd).model_dump(mode="json", exclude_unset=True),
    )


async def create_run(
    sessionmaker: Any,
    owner_id: uuid.UUID,
    spec: TrialSpec,
    data: RunIn,
    m: Manifest | None = None,
    *,
    council_id: uuid.UUID | None = None,
) -> Run:
    """Store the trial's run, queued. Start it with ``runs.start(run.id, extra={"prompt_sink": ...})``.

    ``council_id`` is for the leak check alone, which seats two trials in one council on purpose.
    """
    from argus.agents.roles import ROLES
    from argus.db.models import Run
    from argus.services.autocouncil import PlannedSeat, snapshot_members

    if not data.seats or data.council_id is not None or data.auto_council or data.auto_models:
        raise CleanRoomError("only a run made by cleanroom.apply can be a trial")
    planned = {p.key: p for p in m.models} if m is not None else {}
    taken: dict[str, int] = {}
    seats = []
    for s in data.seats:
        taken[s.role] = taken.get(s.role, 0) + 1
        title = ROLES[s.role].title + (f" {taken[s.role]}" if taken[s.role] > 1 else "")
        seats.append(
            PlannedSeat(role=s.role, name=s.name or title, focus=s.focus, provider=s.provider, model=s.model)
        )
    members = snapshot_members(seats)
    for member, s in zip(members, data.seats, strict=True):
        plan = planned.get(f"{s.provider}/{s.model}")
        member["config"] |= {**s.seat_config(), "fallbacks": []}
        if plan is not None:
            member["temperature"] = plan.temperature
            member["config"] |= {"effort": plan.effort} if plan.effort else {}
    run = Run(
        owner_id=owner_id,
        council_id=council_id,
        topic=data.topic,
        description=data.description,
        mode=data.mode,
        outputs=list(data.outputs),
        guardrails=Guardrails.resolve(data.guardrails).model_dump(),
        council_snapshot={"council_id": None, "name": "Trial", "members": members},
        seed=spec.seed,
        **CLEAN_ROOM["runs"],
    )
    async with sessionmaker() as s:
        s.add(run)
        await s.commit()
    return run
