"""Scoring, blind and repeatable. An oracle receives the output and the truth. It is never told the
arm, the model or the unit, and scoring a stored output again gives the same scores (check C13)."""

from __future__ import annotations

import json
import math
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from argus.research.blobs import get_blob, sha256_text
from argus.research.manifest import Manifest
from argus.research.oracles import get_oracle
from argus.research.packs.base import Raw, Score, StudyPack, TrialSpec, load_pack
from argus.research.tables import LabAttempt, LabProtocol, LabScore, LabStage, LabStudy, LabTrial

if TYPE_CHECKING:
    from argus.sandbox.client import Sandbox

# The key of ``Raw.detail`` and ``LabAttempt.detail`` that holds a hidden-test execution record.
EXECUTION = "execution"


def score_output(output: str, truth: dict[str, Any], execution: dict[str, Any] | None = None) -> list[Score]:
    """Score an answer to a benchmark item. The truth names its oracle."""
    oracle = get_oracle(truth["oracle"])
    if truth["oracle"] == "hidden_tests":
        return oracle.scores(output, truth, execution)
    return oracle.scores(output, truth)


def blind(raw: Raw) -> Raw:
    """What a pack's ``score`` may see of a trial: its output, how it failed, and the record of its
    hidden tests. The run, the cost and the model that answered would give the arm away."""
    kept = {EXECUTION: raw.detail[EXECUTION]} if raw.detail.get(EXECUTION) else {}
    return Raw(output=raw.output, failure=raw.failure, detail=kept)


_RECORDS_KEPT = 256
_records: OrderedDict[str, dict[str, Any]] = OrderedDict()


async def _execute(text: str, truth: dict[str, Any], sandbox: Sandbox | None) -> dict[str, Any] | None:
    """Run the hidden tests, once for each program: arms that share an outcome hand in the very same
    text, and a solution at the edge of the time limit must not pass in one of them and fail in the
    next."""
    key = sha256_text(json.dumps([text, truth], sort_keys=True))
    record = _records.get(key)
    if record is None:
        record = await get_oracle("hidden_tests").execute(text, truth, sandbox)
        if record is None:
            return None
        _records[key] = record
        while len(_records) > _RECORDS_KEPT:
            _records.popitem(last=False)
    return dict(record)


async def score_attempt(
    pack: StudyPack, raw: Raw, truth: Any, *, sandbox: Sandbox | None = None
) -> list[Score]:
    """Score one attempt, after its raw output is stored. Hidden tests run here first; their record
    goes into ``raw.detail`` and must be saved with the attempt, or it cannot be scored again."""
    if isinstance(truth, dict) and truth.get("oracle") == "hidden_tests" and not raw.detail.get(EXECUTION):
        read = getattr(pack, "answer", None)  # packs.base.PackHooks
        text = read(raw.output) if read is not None else raw.output
        if record := await _execute(text, truth, sandbox):
            raw.detail[EXECUTION] = record
    return pack.score(blind(raw), truth)


def score_rows(trial: LabTrial, attempt: LabAttempt, scores: Iterable[Score]) -> list[LabScore]:
    return [
        LabScore(
            trial_id=trial.id,
            attempt_id=attempt.id,
            metric=s.metric,
            value=s.value,
            oracle=s.oracle,
            oracle_version=s.oracle_version,
            detail=s.detail,
        )
        for s in scores
    ]


# ------------------------------------------------------------------ check C13
@dataclass
class Rescore:
    """Every stored score against the same output scored again."""

    checked: int = 0
    changed: list[dict[str, Any]] = field(default_factory=list)  # {trial, metric, stored, again}
    unreadable: list[dict[str, str]] = field(default_factory=list)  # {trial, reason}

    @property
    def identical(self) -> bool:
        return self.checked > 0 and not self.changed and not self.unreadable

    def __str__(self) -> str:
        if self.identical:
            return f"{self.checked} scores, all identical"
        return f"{self.checked} scores, {len(self.changed)} changed, {len(self.unreadable)} trials unreadable"

    def as_dict(self) -> dict[str, Any]:
        return {
            "identical": self.identical,
            "checked": self.checked,
            "changed": self.changed,
            "unreadable": self.unreadable,
        }


def _same(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return a is b
    return a == b or (math.isnan(a) and math.isnan(b))


def _specs(m: Manifest, pack: StudyPack, stage: LabStage, trials: list[LabTrial]) -> list[TrialSpec]:
    from argus.research.assign import expand

    # The stage may have run with another number of units than the manifest's, so count them.
    worlds: dict[str, set[str]] = {}
    for t in trials:
        worlds.setdefault(t.world, set()).add(t.unit)
    units = max(map(len, worlds.values()), default=None)
    return expand(m, stage.stage, stage.repeat, units, pack=pack)  # type: ignore[arg-type]


async def rescore(
    db: AsyncSession,
    study: LabStudy,
    stage: str,
    repeat: int = 0,
    *,
    pack: StudyPack | None = None,
    specs: list[TrialSpec] | None = None,
) -> Rescore:
    """Score the stored outputs of a stage again and compare. Reads only: a difference is reported,
    never written over the first score. ``specs`` replaces the trial list worked out from the
    protocol."""
    report = Rescore()
    row = (
        await db.execute(
            select(LabStage)
            .where(LabStage.study_id == study.id, LabStage.stage == stage, LabStage.repeat == repeat)
            .order_by(LabStage.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return report
    protocol = await db.get_one(LabProtocol, row.protocol_id)
    m = Manifest.model_validate(protocol.manifest)
    pack = pack or load_pack(m.pack.name)
    trials = list((await db.execute(select(LabTrial).where(LabTrial.stage_id == row.id))).scalars())
    if specs is None:
        specs = _specs(m, pack, row, trials)
    planned = {(s.unit, s.arm, s.model_key, s.replicate): s for s in specs}

    for trial in (t for t in trials if t.state == "done"):
        stored = await db.execute(select(LabScore).where(LabScore.trial_id == trial.id))
        by_attempt: dict[Any, list[LabScore]] = {}
        for score in stored.scalars():
            by_attempt.setdefault(score.attempt_id, []).append(score)
        if not by_attempt:
            report.unreadable.append({"trial": str(trial.id), "reason": "the trial is done and has no score"})
        spec = planned.get((trial.unit, trial.arm, trial.model_key, trial.replicate))
        for attempt_id, scores in by_attempt.items():
            attempt = await db.get_one(LabAttempt, attempt_id)
            try:
                if spec is None:
                    raise ValueError("the protocol does not plan this trial")
                again = await _again(db, pack, m, spec, trial, attempt)
            except Exception as exc:  # reported per trial: one damaged row must not hide the others
                report.unreadable.append(
                    {"trial": str(trial.id), "reason": f"{type(exc).__name__}: {exc}"[:300]}
                )
                continue
            _compare(report, trial, scores, again)
    return report


async def _again(
    db: AsyncSession, pack: StudyPack, m: Manifest, spec: TrialSpec, trial: LabTrial, attempt: LabAttempt
) -> list[Score]:
    if not attempt.output_sha256:
        raise ValueError("the attempt has no stored output")
    data = await get_blob(db, attempt.output_sha256)
    if data is None:
        raise ValueError("the stored output is missing")
    if sha256_text(data) != attempt.output_sha256:
        raise ValueError("the stored output does not match its hash")
    raw = Raw(output=data.decode(), failure=trial.failure, detail=dict(attempt.detail))
    return pack.score(blind(raw), pack.truth(spec, m))


def _compare(report: Rescore, trial: LabTrial, stored: list[LabScore], again: list[Score]) -> None:
    def key(s: LabScore | Score) -> tuple[str, str, str]:
        return s.metric, s.oracle, s.oracle_version

    old, new = {key(s): s for s in stored}, {key(s): s for s in again}
    for k in sorted(old.keys() | new.keys()):
        report.checked += 1
        a, b = old.get(k), new.get(k)
        if a is not None and b is not None and _same(a.value, b.value):
            continue
        report.changed.append(
            {
                "trial": str(trial.id),
                "metric": k[0],
                "oracle": f"{k[1]} {k[2]}",
                "stored": a.value if a else "missing",
                "again": b.value if b else "missing",
            }
        )
