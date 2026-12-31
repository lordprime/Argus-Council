"""C11 and C12: the record has not been changed since, and the trial list follows from the protocol."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select

from argus.research.assign import canonical_trials, expand, with_units
from argus.research.blobs import get_blob, sha256_text
from argus.research.checks.base import Context, Found, plural, some
from argus.research.datasets import DatasetError
from argus.research.manifest import Manifest, canonical
from argus.research.packs.base import STAGES, TrialSpec, load_pack
from argus.research.record import altered_trials, head_hash
from argus.research.tables import LabAnchor, LabProtocol, LabStage, LabTrial


# ---------------------------------------------------------------- C11
async def integrity(ctx: Context) -> Found:
    if ctx.study is None:
        return Found("not_run", "Name the study: this goes through its stored trials")
    problems: list[str] = []
    heads: list[dict[str, Any]] = []
    ended = 0
    async with ctx.sessionmaker() as s:
        protocols = await s.execute(select(LabProtocol).where(LabProtocol.study_id == ctx.study.id))
        frozen = {p.id: p for p in protocols.scalars() if p.frozen_at is not None}
        for p in frozen.values():
            if sha256_text(p.canonical) != p.sha256:
                problems.append(f"protocol v{p.version} does not match its hash")
        anchors: dict[tuple[Any, str], list[LabAnchor]] = {}
        rows = await s.execute(
            select(LabAnchor).where(LabAnchor.study_id == ctx.study.id).order_by(LabAnchor.created_at)
        )
        for a in rows.scalars():
            anchors.setdefault((a.protocol_id, a.stage), []).append(a)
        for p in frozen.values():
            if wrong := [a for a in anchors.get((p.id, "freeze"), []) if a.head_hash != p.sha256]:
                problems.append(f"protocol v{p.version} is not the one anchored at {wrong[0].location}")
        stages = await s.execute(
            select(LabStage).where(LabStage.study_id == ctx.study.id).order_by(LabStage.created_at)
        )
        for row in stages.scalars():
            name = f"{row.stage} r{row.repeat}"
            query = select(LabTrial).where(LabTrial.stage_id == row.id, LabTrial.state.in_(("done", "void")))
            trials = (await s.execute(query)).scalars().all()
            ended += len(trials)
            if bad := await altered_trials(s, row.id):
                problems.append(f"{plural(len(bad), 'trial')} of {name} changed after the end")
            if lost := await _outputs_lost(s, trials):
                problems.append(f"{plural(lost, 'output')} of {name} missing or changed")
            if row.state != "complete":
                continue
            head = await head_hash(s, row.id)
            posted = anchors.get((row.protocol_id, row.stage), [])
            # A repeat of a stage has an anchor of its own under the same name.
            if posted and all(a.head_hash != head for a in posted):
                problems.append(f"the head of {name} is not the anchored one")
            elif not posted and row.data_class != "scripted":
                problems.append(f"{name} is complete and has no anchor")
            places = [a.location for a in posted if a.head_hash == head and a.location]
            heads.append({"stage": name, "data_class": row.data_class, "head": head, "posted_at": places})
    evidence = {"trials": ended, "heads": some(heads, 50), "problems": some(problems)}
    if problems:
        return Found("fail", "; ".join(problems[:3]), evidence)
    if not ended:
        return Found("not_run", "No trial has ended yet, so there is no record to check")
    text = f"{plural(ended, 'trial')} of {plural(len(heads), 'complete stage')}: every hash recomputes"
    unposted = [h["stage"] for h in heads if h["data_class"] != "scripted" and not h["posted_at"]]
    if unposted:  # an anchor kept only here proves nothing to somebody else
        text += f". Not posted outside yet: {', '.join(unposted)}"
    return Found("pass", text, evidence)


async def _outputs_lost(s: Any, trials: Sequence[LabTrial]) -> int:
    lost = 0
    for sha256 in {t.output_sha256 for t in trials if t.output_sha256}:
        try:
            text = await get_blob(s, sha256)
        except Exception:  # damaged bytes do not decompress
            text = None
        lost += text is None or sha256_text(text) != sha256
    return lost


# ---------------------------------------------------------------- C12
# Run in an interpreter of its own, with another hash seed: a list that rests on ``hash()``, on the
# order of a set or on something this process did before comes out differently there.
_ELSEWHERE = """
import json, sys
from argus.research.checks.record import list_hash
from argus.research.manifest import Manifest
asked = json.load(sys.stdin)
m = Manifest.model_validate_json(asked["manifest"])
print(json.dumps([list_hash(m, stage, repeat, units) for stage, repeat, units in asked["lists"]]))
"""


def list_hash(m: Manifest, stage: Any, repeat: int = 0, units: int | None = None, pack: Any = None) -> str:
    """SHA-256 of the canonical trial list."""
    return sha256_text(canonical_trials(expand(m, stage, repeat, units, pack=pack or load_pack(m.pack.name))))


async def _elsewhere(m: Manifest, lists: list[tuple[str, int, int | None]]) -> list[str]:
    import json

    env = {**os.environ, "PYTHONHASHSEED": "7" if os.environ.get("PYTHONHASHSEED") != "7" else "8"}
    process = await asyncio.create_subprocess_exec(
        *(sys.executable, "-c", _ELSEWHERE),
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    asked = json.dumps({"manifest": canonical(m).decode(), "lists": lists}).encode()
    out, err = await process.communicate(asked)
    if process.returncode:
        raise RuntimeError(f"the second interpreter stopped: {err.decode()[-500:]}")
    return json.loads(out)


async def assignment(ctx: Context) -> Found:
    """A stage whose items are not on this machine has no list yet. It is named under ``waiting``, and
    the result does not count for it (``manifest.unseen``)."""
    m = ctx.manifest
    lists: list[tuple[str, int, int | None]] = []
    waiting: dict[str, str] = {}
    for stage in STAGES:
        try:
            expand(m, stage, 0, None, pack=ctx.pack)
        except DatasetError as exc:
            waiting[stage] = str(exc)
        else:
            lists.append((stage, 0, None))
    if not lists:
        return Found("not_run", next(iter(waiting.values())), {"waiting": waiting})
    first = [list_hash(m, *one, pack=ctx.pack) for one in lists]
    again = [list_hash(m, *one, pack=ctx.pack) for one in lists]
    other = await _elsewhere(m, lists)
    problems = [
        f"the {stage} list differs between two calls"
        for (stage, _, _), a, b, c in zip(lists, first, again, other, strict=True)
        if len({a, b, c}) != 1
    ]
    stored, compared = 0, 0
    if ctx.study is not None:
        async with ctx.sessionmaker() as s:
            rows = await s.execute(
                select(LabStage, LabProtocol)
                .join(LabProtocol, LabProtocol.id == LabStage.protocol_id)
                .where(LabStage.study_id == ctx.study.id)
                .order_by(LabStage.created_at)
            )
            for row, protocol in rows.all():
                query = select(LabTrial).where(LabTrial.stage_id == row.id).order_by(LabTrial.order_index)
                trials = (await s.execute(query)).scalars().all()
                stored += 1
                compared += len(trials)
                own = Manifest.model_validate_json(protocol.canonical)
                planned = expand(
                    with_units(own, row.stage, row.units),
                    row.stage,
                    row.repeat,
                    pack=load_pack(own.pack.name),
                )
                if wrong := _unplanned(trials, planned):
                    problems.append(f"{plural(wrong, 'trial')} of {row.stage} r{row.repeat} not as planned")
    evidence = {
        "lists": {stage: h for (stage, _, _), h in zip(lists, first, strict=True)},
        "stored_stages": stored,
        "stored_trials": compared,
        "problems": some(problems),
        "waiting": waiting,
    }
    if problems:
        return Found("fail", "; ".join(problems[:3]), evidence)
    text = f"{plural(len(lists), 'trial list')}, the same in two interpreters"
    if waiting:
        text += f"; waiting for a dataset: {', '.join(waiting)}"
    if stored:
        text += f"; {plural(compared, 'stored trial')} as planned"
    return Found("pass", text, evidence)


def _unplanned(trials: Sequence[LabTrial], planned: list[TrialSpec]) -> int:
    """Stored trials that are not in the plan with these seeds, plus planned ones that are not stored.
    The place in the order may differ: units that were added later run after those that were there."""

    def row(t: Any) -> tuple[Any, ...]:
        return t.unit, t.world, t.arm, t.provider, t.model, t.replicate, t.seed, t.data_seed, t.data_class

    return len({row(t) for t in trials} ^ {row(t) for t in planned})
