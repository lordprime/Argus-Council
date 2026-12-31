"""Rows of a small study for table tests. Nothing here came from a model: scripted labels only."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from argus.db.models import Run
from argus.research.blobs import put_blob
from argus.research.tables import (
    LabAnchor,
    LabAttempt,
    LabBranch,
    LabCheck,
    LabDeviation,
    LabProtocol,
    LabResult,
    LabScore,
    LabSeries,
    LabStage,
    LabStudy,
    LabTrial,
)

NOW = datetime(2027, 1, 1, tzinfo=UTC)


async def study_with_protocol(
    s: AsyncSession, owner: uuid.UUID, *, frozen: bool = False, key: str | None = None
) -> tuple[LabStudy, LabProtocol]:
    study = LabStudy(owner_id=owner, key=key or uuid.uuid4().hex, name="Scripted study", pack="scripted")
    s.add(study)
    await s.flush()
    protocol = LabProtocol(study_id=study.id, version=1, sha256="0" * 64, frozen_at=NOW if frozen else None)
    s.add(protocol)
    await s.flush()
    return study, protocol


def trial(stage: LabStage, **kw: Any) -> LabTrial:
    values: dict[str, Any] = {
        "study_id": stage.study_id,
        "protocol_id": stage.protocol_id,
        "stage_id": stage.id,
        "unit": f"{stage.stage}/r{stage.repeat}/noise/0001",
        "arm": "A",
        "provider": "scripted",
        "model": "team",
        "seed": 2**63 - 1,
        "data_seed": 1,
        "order_index": 0,
        "data_class": stage.data_class,
        **kw,
    }
    values.setdefault("model_key", f"{values['provider']}/{values['model']}")
    return LabTrial(**values)


async def add_stage(s: AsyncSession, protocol: LabProtocol, name: str, data_class: str) -> LabStage:
    stage = LabStage(study_id=protocol.study_id, protocol_id=protocol.id, stage=name, data_class=data_class)
    s.add(stage)
    await s.flush()
    return stage


async def full_record(s: AsyncSession, owner: uuid.UUID, *, note: str) -> dict[str, Any]:
    """One row in every table a study owns, under a frozen protocol, with stored prompts and output."""
    study, protocol = await study_with_protocol(s, owner, frozen=True)
    stage = await add_stage(s, protocol, "scripted", "scripted")
    series = LabSeries(study_id=study.id, protocol_id=protocol.id, stage="scripted", rounds=1, units=1)
    s.add(series)
    await s.flush()
    stage.series_id, stage.round_no = series.id, 1
    run = Run(owner_id=owner, topic="trial", status="completed", kind="lab", executor="lab-worker")
    s.add(run)
    await s.flush()
    blobs = {
        "output": await put_blob(s, f"scripted output {note}", "output"),
        "prompt": await put_blob(s, f"scripted prompt {note}", "prompt"),
        "branch": await put_blob(s, f"scripted branch prompt {note}", "prompt"),
        "shared": await put_blob(s, "scripted prompt every study uses", "prompt"),
    }
    row = trial(stage, state="done", run_id=run.id, output_sha256=blobs["output"], finished_at=NOW)
    s.add(row)
    await s.flush()
    attempt = LabAttempt(
        trial_id=row.id,
        number=1,
        outcome="done",
        output_sha256=blobs["output"],
        run_id=run.id,
        detail={"prompts": [blobs["prompt"], blobs["shared"]]},
    )
    s.add(attempt)
    await s.flush()
    branch = LabBranch(
        run_id=run.id, trial_id=row.id, member_id="m1", messages_sha256=blobs["branch"], thought={}
    )
    loose = LabBranch(run_id=run.id, member_id="m1", messages_sha256=blobs["branch"])
    s.add_all(
        [
            LabScore(trial_id=row.id, attempt_id=attempt.id, metric="m", oracle="o", oracle_version="1"),
            LabDeviation(protocol_id=protocol.id, reason="scripted reason"),
            LabAnchor(study_id=study.id, stage="freeze", head_hash="0" * 64),
            LabCheck(
                study_id=study.id, check_id="C1", commit="c", settings_hash="0" * 64, status="pass"
            ),
            LabResult(
                study_id=study.id,
                protocol_id=protocol.id,
                stage="scripted",
                data_class="scripted",
                kind="descriptive",
                contrast="rate:m:A",
                model_key=row.model_key,
                trial_set_hash="0" * 64,
                code_version="c",
            ),
            branch,
            loose,
        ]
    )  # fmt: skip
    await s.flush()
    return {
        "study": study.id,
        "protocol": protocol.id,
        "trial": row.id,
        "attempt": attempt.id,
        "branch": branch.id,
        "loose_branch": loose.id,
        "run": run.id,
        "blobs": blobs,
    }
