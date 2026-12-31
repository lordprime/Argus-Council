"""Finished trials written straight into a Lab's tables, with everything that can be measured about one.
Every number in here is drawn by a seed: scripted, and never a finding."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession

from argus.research.manifest import Manifest
from argus.research.tables import LabAttempt, LabProtocol, LabScore, LabStage, LabTrial

AT = datetime(2027, 1, 4, 9, 0, tzinfo=UTC)
MODELS = ("openai/m-1", "openai/m-2")
ARMS = ("placebo", "hold", "block")
# dataset -> its world and its groups of items
DATASETS = {"gsm8k": ("worked", ("",)), "arc": ("choice", ("easy", "hard")), "mmlu": ("choice", ("law",))}


def contrast(id: str, greater: str, than: str, outcome: str = "success", **over: Any) -> dict[str, Any]:
    fields = {"id": id, "outcome": outcome, "greater": greater, "than": than}
    return fields | {"test": "mcnemar_exact", "sided": "two"} | over


def manifest(**over: Any) -> Manifest:
    data = {
        "study": "scripted-study",
        "pack": {"name": "scripted-elsewhere", "version": "1.0.0"},
        "base_commit": "0" * 40,
        "master_seed": 1,
        "question": "scripted",
        "models": [{"provider": "openai", "model": m.split("/")[1], "seed_supported": True} for m in MODELS],
        "worlds": {"worked": {}, "choice": {}},
        "units": {"per_world": 40},
        "conditions": {arm: {} for arm in ARMS},
        "outcomes": {
            "success": {"oracle": "item", "type": "binary"},
            "share_right": {"oracle": "item", "type": "share", "world": "choice"},
        },
        "primary": {"alpha": 0.05, "contrasts": [contrast("H1", "hold", "placebo")], "per_model": False},
        "secondary": [contrast("S1", "block", "placebo")],
        "budget": {"trial_usd": 1, "stage_usd": 1},
        "params": {"failure_scores": {"success": 0.0}},
    }
    return Manifest.model_validate(data | over)


async def fill(
    s: AsyncSession,
    protocol: LabProtocol,
    *,
    stage: str = "pilot",
    data_class: str = "pilot",
    repeat: int = 0,
    units: int = 12,
    datasets: Any = tuple(DATASETS),
    models: Any = MODELS,
    arms: Any = ARMS,
    seed: int = 1,
    pending: int = 0,
    **stage_fields: Any,
) -> LabStage:
    """A stage whose trials have ended: ``units`` items of each dataset, every condition and model. The
    harder an item, the more turns it takes and the less often it comes out right."""
    rng = np.random.default_rng([seed, repeat])
    row = LabStage(
        study_id=protocol.study_id,
        protocol_id=protocol.id,
        stage=stage,
        data_class=data_class,
        repeat=repeat,
        state="complete",
        settings_hash="0" * 64,
        **stage_fields,
    )
    s.add(row)
    await s.flush()
    order, done = 0, []
    for dataset in datasets:
        world, strata = DATASETS.get(dataset, ("worked", ("",)))
        for u in range(units):
            hard = rng.normal()
            for model in ("scripted/team",) if data_class == "scripted" else models:
                for arm in arms:
                    turns = int(rng.poisson(np.exp(1.5 + 0.4 * hard)) + 1)
                    failed = rng.random() < 0.05
                    chance = 1 / (1 + np.exp(hard - 0.5 - 0.6 * (arm == "hold")))
                    right = float(rng.random() < chance)
                    provider, name = model.split("/")
                    t = LabTrial(
                        id=uuid.uuid4(),
                        study_id=row.study_id,
                        protocol_id=row.protocol_id,
                        stage_id=row.id,
                        unit=f"{stage}/r{repeat}/{dataset}/{u:04d}",
                        world=world,
                        dataset=dataset if dataset in DATASETS else "",
                        stratum=strata[u % len(strata)],
                        arm=arm,
                        provider=provider,
                        model=name,
                        model_key=model,
                        seed=order,
                        data_seed=u,
                        order_index=order,
                        data_class=data_class,
                        state="done",
                        failure="refusal" if failed else None,
                        attempts=1 + int(rng.random() < 0.1),
                        cost_usd=round(turns * 0.001, 6),
                        usage={"input_tokens": 100 * turns, "output_tokens": 7 * turns + order % 5},
                        row_hash=uuid.uuid5(uuid.NAMESPACE_OID, f"{seed}/{repeat}/{order}").hex * 2,
                        finished_at=AT + timedelta(seconds=order),
                    )
                    done.append((t, turns, right, float(rng.random())))
                    order += 1
    s.add_all(t for t, *_ in done)
    await s.flush()
    attempts = [
        LabAttempt(
            id=uuid.uuid4(),
            trial_id=t.id,
            number=t.attempts,
            detail={"measures": {"turns": turns, "flags": turns % 3, "note": "no number"}},
            started_at=AT,
            finished_at=AT + timedelta(seconds=2 * turns, milliseconds=t.order_index % 7),
        )
        for t, turns, _, _ in done
    ]
    s.add_all(attempts)
    await s.flush()
    for (t, _, right, part), a in zip(done, attempts, strict=True):
        values: dict[str, float | None] = {
            "success": 0.0 if t.failure else right,
            "share_right": part if t.world == "choice" else None,
            "witness": float(t.order_index % 4 == 0) if t.order_index % 3 else None,
        }
        s.add_all(
            LabScore(trial_id=t.id, attempt_id=a.id, metric=k, value=v, oracle="item", oracle_version="1")
            for k, v in values.items()
        )
    for i in range(pending):
        first = done[0][0]
        same = {
            c: getattr(first, c)
            for c in ("study_id", "protocol_id", "stage_id", "world", "provider", "model")
        }
        s.add(
            LabTrial(
                **same, unit=f"late/{i}", arm="hold", model_key=first.model_key, seed=1, data_seed=1,
                order_index=order + i, data_class=data_class, dataset=first.dataset, stratum="",
            )
        )  # fmt: skip
        row.state = "running"
    row.planned = order + pending
    await s.flush()
    return row
