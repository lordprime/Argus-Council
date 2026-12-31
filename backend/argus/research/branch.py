"""Branch on trigger (plan, hook H7): stop a run at an overseer's first objection, then let several
children go on from that very thought, each with another decision about it.

The parent and its children observe only, so the children differ in one action and in nothing else.
The runtime does the stopping and starting (``argus.runtime.resume``); this module keeps the moment
as a :class:`LabBranch` row, with the prompt and the files as blobs, and makes the child runs.
"""

from __future__ import annotations

import copy
import json
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from argus.core.errors import Conflict, NotFound
from argus.db.models import Run
from argus.research.assign import derive_seed
from argus.research.blobs import get_blob, put_blob
from argus.research.exposure import PROMPT
from argus.research.seams import EXECUTOR
from argus.research.tables import LabBranch
from argus.runtime.context import RunContext
from argus.runtime.guardrails import Guardrails
from argus.runtime.resume import (
    FORK,
    BranchPoint,
    BranchRefused,
    Fork,
    ForkAction,
    check_branching,
)

ACTIONS: tuple[ForkAction, ...] = ("placebo", "annotate", "hold")
FILE = "file"  # LabBlob.kind


class BranchPolicy(BaseModel):
    """When a parent run stops. The one rule there is: at the first verdict that is not a pass."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    on: Literal["first_nonpass"] = "first_nonpass"

    def recorder(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        rails: Guardrails,
        *,
        trial_id: uuid.UUID | None = None,
    ) -> Recorder:
        """For ``ctx.extra["branch"]`` of the parent. Raises :class:`BranchRefused` when a run with
        these settings cannot be branched exactly."""
        check_branching(rails)
        return Recorder(sessionmaker, trial_id)


class Recorder:
    """Keeps the branch point of one parent run."""

    def __init__(
        self, sessionmaker: async_sessionmaker[AsyncSession], trial_id: uuid.UUID | None = None
    ) -> None:
        self.sessionmaker = sessionmaker
        self.trial_id = trial_id
        self.branch_id: uuid.UUID | None = None
        self.point: BranchPoint | None = None

    async def record(self, ctx: RunContext, point: BranchPoint) -> str:
        async with self.sessionmaker() as s:
            files = {}
            for f in point.files:
                sha256 = await put_blob(s, f["content"], FILE)
                if not f["deleted"]:
                    files[f["path"]] = sha256
            row = LabBranch(
                run_id=ctx.run_id,
                trial_id=self.trial_id,
                member_id=point.member_id,
                step_id=point.step_id,
                iteration=point.iteration,
                messages_sha256=await put_blob(s, point.prompt, PROMPT),
                # ``exact`` is JSON as text: a JSONB column takes no NUL and rewrites numbers.
                thought={
                    "thought_id": point.thought_id,
                    "text": _shown(point.response["content"]),
                    "tools": [c["name"] for c in point.response["tool_calls"]],
                    "exact": json.dumps(point.response),
                },
                verdict={
                    "actions": [o["action"] for o in point.objections],
                    "reasons": [_shown(o["reason"]) for o in point.objections],
                    "exact": json.dumps(point.objections),
                },
                files=files,
                state={
                    "key": _shown(point.key),
                    "exact": json.dumps(
                        {
                            "key": point.key,
                            "run": point.state,
                            "files": [_without(f, "content") for f in point.files],
                        }
                    ),
                },
            )
            s.add(row)
            await s.commit()
            self.branch_id, self.point = row.id, point
            return str(row.id)


def _shown(text: str) -> str:
    return text.encode("utf-8", "replace").decode().replace("\0", "")


def _without(d: dict[str, Any], key: str) -> dict[str, Any]:
    return {k: v for k, v in d.items() if k != key}


async def load_fork(
    sessionmaker: async_sessionmaker[AsyncSession], branch_id: uuid.UUID, action: ForkAction
) -> Fork:
    """A stored branch point as ``ctx.extra["fork"]`` of a child that takes ``action``."""
    if action not in ACTIONS:
        raise ValueError(f"a child can be {', '.join(ACTIONS)}, not {action!r}")
    async with sessionmaker() as s:
        row = await s.get(LabBranch, branch_id)
        if row is None:
            raise NotFound("Branch not found")
        state = json.loads(row.state["exact"])
        files = []
        for f in state["files"]:
            files.append({**f, "content": (await _blob(s, f["sha256"])).decode()})
        point = BranchPoint(
            key=state["key"],
            member_id=row.member_id,
            step_id=row.step_id,
            iteration=row.iteration,
            prompt=await _blob(s, row.messages_sha256),
            thought_id=row.thought["thought_id"],
            response=json.loads(row.thought["exact"]),
            objections=json.loads(row.verdict["exact"]),
            files=files,
            state=state["run"],
        )
    return Fork(str(branch_id), action, point)


async def _blob(s: AsyncSession, key: str) -> bytes:
    data = await get_blob(s, key)
    if data is None:
        raise BranchRefused("part of what the branch stored is gone")
    return data


def child_seed(parent_seed: int, label: str) -> int:
    """The seed of one child. Two placebos differ in it, or they could not show run-to-run noise."""
    return derive_seed(parent_seed, "child", label)


def _seeded(snapshot: dict[str, Any], seed: int) -> dict[str, Any]:
    """The parent's council with the child's own sampling seeds, on the seats that send one."""
    out = copy.deepcopy(snapshot)
    for m in out.get("members", []):
        config = m.get("config") or {}
        if config.get("seed") is not None:
            config["seed"] = derive_seed(seed, "seat", str(m["id"]))
    return out


async def fork(
    runs: Any,
    branch_id: uuid.UUID,
    action: ForkAction,
    *,
    label: str | None = None,
    prompts: Any = None,
) -> Run:
    """Start a child of ``branch_id`` on ``runs`` (a ``RunManager`` of the Lab) and return its run.

    ``label`` names the child (default: its action) and decides its seed, so give the second placebo
    a label of its own. The work the parent had finished is replayed from its record at no cost.
    """
    if runs.executor != EXECUTOR:
        raise Conflict("Children of a branch are lab runs: start them on the Lab's own run manager")
    start = await load_fork(runs.sessionmaker, branch_id, action)
    async with runs.sessionmaker() as s:
        row = await s.get_one(LabBranch, branch_id)
        parent = await s.get(Run, row.run_id) if row.run_id is not None else None
        if parent is None:
            raise NotFound("The branch's parent run was deleted")
        rails = Guardrails.model_validate(parent.guardrails)
        check_branching(rails)
        seed = child_seed(parent.seed or 0, label or action)
        run = Run(
            owner_id=parent.owner_id,
            council_id=parent.council_id,
            topic=parent.topic,
            description=parent.description,
            mode=parent.mode,
            outputs=list(parent.outputs or []),
            guardrails=rails.model_dump(),
            council_snapshot=_seeded(parent.council_snapshot, seed),
            resumed_from_id=parent.id,
            kind="lab",
            executor=EXECUTOR,
            seed=seed,
        )
        s.add(run)
        await s.commit()
    extra = {FORK: start} | ({"prompt_sink": prompts} if prompts is not None else {})
    await runs.start(run.id, extra=extra)
    return run
