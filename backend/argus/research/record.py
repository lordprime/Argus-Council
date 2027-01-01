"""The record's hashes. A trial's row hash covers what it was, every attempt and its scores; a
stage's head hash covers all its row hashes, so one value posted outside pins the whole stage."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from argus.research.tables import LabAttempt, LabScore, LabStage, LabTrial

_TRIAL = (
    "unit world arm provider model replicate seed data_seed order_index data_class state failure "
    "cost_usd usage output_sha256"
).split()
_LABELS = ("dataset", "stratum")  # covered where a trial has them; generated data has neither
_ATTEMPT = "number outcome category commit cost_usd usage served_models detail output_sha256".split()
_SCORE = "metric value oracle oracle_version detail".split()


def utc(value: datetime | None) -> datetime | None:
    """SQLite gives naive times back; every time in the database is UTC."""
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


def _plain(value: Any) -> Any:
    """One form per value: Postgres JSONB returns 1e3 as 1000, SQLite as it was written."""
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _pick(row: Any, fields: list[str]) -> dict[str, Any]:
    if isinstance(row, Mapping):
        return {f: _plain(row[f]) for f in fields}
    return {f: _plain(getattr(row, f)) for f in fields}


def _labels(trial: Any) -> dict[str, str]:
    given = trial.get if isinstance(trial, Mapping) else lambda f: getattr(trial, f, "")
    return {f: value for f in _LABELS if (value := given(f))}


def row_hash(trial: Any, attempts: Iterable[Any], scores: Iterable[Any]) -> str:
    """SHA-256 of an ended trial. Takes table rows or mappings with the same names.

    Database ids stay out, so an export can be checked without the database it came from.
    """
    ended = utc(trial["finished_at"] if isinstance(trial, Mapping) else trial.finished_at)
    body = {
        **_pick(trial, _TRIAL),
        **_labels(trial),
        "finished_at": ended.isoformat() if ended else None,
        "attempts": sorted((_pick(a, _ATTEMPT) for a in attempts), key=lambda a: a["number"]),
        "scores": sorted(
            (_pick(s, _SCORE) for s in scores),
            key=lambda s: (s["metric"], s["oracle"], s["oracle_version"]),
        ),
    }
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


async def altered_trials(db: AsyncSession, stage_id: uuid.UUID) -> list[uuid.UUID]:
    """Ended trials of a stage whose stored hash no longer matches their rows (check C11)."""
    trials = (
        await db.execute(
            select(LabTrial).where(LabTrial.stage_id == stage_id, LabTrial.state.in_(("done", "void")))
        )
    ).scalars()
    mine = select(LabTrial.id).where(LabTrial.stage_id == stage_id)
    attempts: dict[uuid.UUID, list[LabAttempt]] = {}
    for a in (await db.execute(select(LabAttempt).where(LabAttempt.trial_id.in_(mine)))).scalars():
        attempts.setdefault(a.trial_id, []).append(a)
    scores: dict[uuid.UUID, list[LabScore]] = {}
    for s in (await db.execute(select(LabScore).where(LabScore.trial_id.in_(mine)))).scalars():
        scores.setdefault(s.trial_id, []).append(s)
    bad = []
    for t in trials:
        # A later re-scoring adds rows of its own; the hash covers the scores the trial ended with.
        ended = utc(t.finished_at)
        own = [s for s in scores.get(t.id, []) if ended is not None and utc(s.created_at) <= ended]  # type: ignore[operator]
        if t.row_hash != row_hash(t, attempts.get(t.id, []), own):
            bad.append(t.id)
    return bad


async def head_hash(db: AsyncSession, stage_id: uuid.UUID) -> str:
    """The chain over the stage's ended trials, in the order they were planned."""
    stage = await db.get_one(LabStage, stage_id)
    start = f"argus-lab|{stage.stage}|r{stage.repeat}|{stage.planned}|{stage.settings_hash}"
    head = hashlib.sha256(start.encode()).hexdigest()
    rows = await db.execute(
        select(LabTrial.order_index, LabTrial.row_hash)
        .where(LabTrial.stage_id == stage_id, LabTrial.row_hash.is_not(None))
        .order_by(LabTrial.order_index)
    )
    for order_index, value in rows:
        head = hashlib.sha256(f"{head}|{order_index}|{value}".encode()).hexdigest()
    return head
