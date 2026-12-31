"""C2, C6 and C13: the oracles, what two placebos of one unit disagree on, and scoring twice."""

from __future__ import annotations

import asyncio
import uuid
from collections import defaultdict
from typing import Any

from sqlalchemy import select

from argus.research.assign import expand
from argus.research.checks.base import Context, Found, plural, some
from argus.research.datasets import Dataset, Item, SizeRule, load, store_dataset
from argus.research.datasets.registry import ENTRIES, cached_path
from argus.research.manifest import PILOT
from argus.research.oracles import SelfTest, self_test
from argus.research.packs.base import STAGES, Raw, TrialSpec
from argus.research.tables import LabAttempt, LabDataset, LabItem, LabScore, LabStage, LabTrial

GENERATED = "generated"


# ---------------------------------------------------------------- C2
async def oracle_self_test(ctx: Context) -> Found:
    """Every item of every dataset the study uses: the stored items of a benchmark, or each generated
    unit of the protocol's stages."""
    tests: list[SelfTest] = []
    absent: list[str] = []
    if hasattr(ctx.pack, "self_test"):
        tests.append(_generated(ctx))
    else:
        for name in _dataset_names(ctx):
            dataset = await _from_file(ctx, name) or await _stored(ctx, name)
            if dataset is None:
                absent.append(name)
                continue
            sandbox = _sandbox(ctx) if dataset.oracle == "hidden_tests" else None
            if dataset.oracle == "hidden_tests" and sandbox is None:
                return Found("not_run", f"{name} is scored by running code, and no sandbox is configured")
            tests.append(await self_test(dataset, sandbox=sandbox))
        if not tests and not absent:
            return Found("not_run", "The pack has no gold answers to test its oracle with")
    evidence: dict[str, Any] = {
        "datasets": {t.dataset: {**t.as_dict(), "failed": some(t.failed)} for t in tests}
    }
    checked, failed = sum(len(t.checked) for t in tests), [t for t in tests if t.status != "pass"]
    if failed:
        first = failed[0].failed[0] if failed[0].failed else {"item": "-", "reason": "no item was checked"}
        text = f"{failed[0].dataset}, item {first['item']}: {first['reason']}"
        return Found(
            "fail", f"{sum(len(t.failed) for t in failed)} of {checked} items wrong. {text}", evidence
        )
    if absent:
        text = f"Not on this machine, or not pinned by the protocol: {', '.join(absent)}"
        return Found("not_run", text, evidence | {"absent": absent})
    return Found("pass", f"{plural(checked, 'item')}: gold answers right, corrupted copies wrong", evidence)


def _generated(ctx: Context) -> SelfTest:
    units: dict[str, TrialSpec] = {}
    for stage in STAGES:
        for spec in expand(ctx.manifest, stage, pack=ctx.pack):
            units.setdefault(spec.unit, spec)
    failed, oracle, version = [], "", ""
    for unit, spec in units.items():
        truth = ctx.pack.truth(spec, ctx.manifest)
        answers = ctx.pack.self_test(spec, ctx.manifest)  # type: ignore[attr-defined]
        for what, (output, expected) in zip(("gold answer", "corrupted copy"), answers, strict=True):
            scores = ctx.pack.score(Raw(output=output), truth)
            oracle, version = scores[0].oracle, scores[0].oracle_version
            got = {s.metric: s.value for s in scores}
            if got != expected:
                failed.append({"item": unit, "reason": f"the {what} scored {got}, not {expected}"})
                break
    names = [e.name for e in ENTRIES.values() if e.parse is None and ctx.manifest.study in e.studies]
    return SelfTest(names[0] if names else GENERATED, GENERATED, oracle, version, list(units), failed)


def _dataset_names(ctx: Context) -> list[str]:
    named = ctx.manifest.params.get("datasets") or {}
    return sorted(named) or [e.name for e in ENTRIES.values() if ctx.manifest.study in e.studies]


async def _from_file(ctx: Context, name: str) -> Dataset | None:
    """The benchmark as the protocol pins it, read from the file on this machine and stored, so that
    what is tested here is what the study draws from. None: no file, or no checksum to hold it to."""
    from argus.core.config import get_settings

    if (entry := ENTRIES.get(name)) is None or entry.parse is None:
        return None
    plan = (ctx.manifest.params.get("datasets") or {}).get(name) or {}
    revision, sha256 = plan.get("revision") or entry.revision, plan.get("sha256")
    sha256 = None if sha256 == PILOT else sha256
    if not revision or not (sha256 or entry.sha256):
        return None
    path = cached_path(name, revision, (ctx.settings or get_settings()).data_dir)
    if not path.exists():
        return None
    dataset = await asyncio.to_thread(load, name, revision, sha256=sha256, path=path)
    if "over_limit" in plan:
        dataset = dataset.apply(SizeRule.from_manifest(ctx.manifest, name))
    async with ctx.sessionmaker() as s:
        await store_dataset(s, dataset)
        await s.commit()
    return dataset


async def _stored(ctx: Context, name: str) -> Dataset | None:
    """The newest stored copy of a benchmark, every item with its answer."""
    async with ctx.sessionmaker() as s:
        query = select(LabDataset).where(LabDataset.name == name).order_by(LabDataset.created_at.desc())
        row = (await s.execute(query.limit(1))).scalar_one_or_none()
        if row is None:
            return None
        items = (await s.execute(select(LabItem).where(LabItem.dataset_id == row.id))).scalars().all()
    entry = ENTRIES[name]
    return Dataset(
        name=name,
        revision=row.revision,
        sha256=row.sha256,
        source=row.source,
        licence=row.licence,
        oracle=entry.oracle,
        gated=row.gated,
        describe=entry.describe,  # type: ignore[arg-type]
        items=tuple(Item(i.item_key, i.stratum, i.input, i.truth) for i in items),
    )


def _sandbox(ctx: Context) -> Any:
    from argus.core.config import get_settings
    from argus.sandbox.client import build_sandbox

    return build_sandbox(ctx.settings or get_settings())


# ---------------------------------------------------------------- C6
def _placebo_arms(ctx: Context) -> tuple[str, str] | None:
    if arms := getattr(ctx.pack, "placebo_arms", None):
        return arms[0], arms[1]
    named = [a for a in ctx.manifest.conditions if a.lower().startswith("placebo")]
    return (named[0], named[1]) if len(named) == 2 else None


async def placebo_noise(ctx: Context) -> Found:
    """How often the two placebos of one unit come out differently: the floor under every claimed
    effect. Pilot trials only; confirmatory ones are blinded, and scripted ones are no model."""
    from argus.evaluation.stats import wilson_interval

    arms = _placebo_arms(ctx)
    if arms is None:
        return Found("not_run", "This study has no placebo arms")
    if ctx.study is None:
        return Found("not_run", "Name the study: the noise floor is measured on its pilot")
    outcome = ctx.manifest.primary.contrasts[0].outcome
    query = (
        select(LabTrial.unit, LabTrial.model_key, LabTrial.replicate, LabTrial.arm, LabScore.value)
        .join(LabAttempt, (LabAttempt.trial_id == LabTrial.id) & (LabAttempt.outcome == "done"))
        .join(LabScore, LabScore.attempt_id == LabAttempt.id)
        .where(
            LabTrial.study_id == ctx.study.id,
            LabTrial.data_class == "pilot",
            LabTrial.state == "done",
            LabTrial.arm.in_(arms),
            LabScore.metric == outcome,
            LabScore.value.is_not(None),
        )
    )
    pairs: dict[tuple[str, str, int], dict[str, float]] = defaultdict(dict)
    async with ctx.sessionmaker() as s:
        for unit, model, replicate, arm, value in await s.execute(query):
            pairs[unit, model, replicate][arm] = value
    by_model: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for (_, model, _), pair in sorted(pairs.items()):
        if len(pair) == 2:
            by_model[model].append((pair[arms[0]], pair[arms[1]]))
    if not by_model:
        return Found("not_run", "No pilot pair of placebos is stored yet: it needs trials with a model")
    rows = []
    for model, both in by_model.items():
        n = len(both)
        differ = sum(a != b for a, b in both)
        lost = sum(a > b for a, b in both)  # right once and wrong the second time, with nothing done
        rows.append(
            {
                "model_key": model,
                "outcome": outcome,
                "pairs": n,
                "disagree": differ,
                "share": differ / n,
                "interval_95": list(wilson_interval(differ, n) or (None, None)),
                "first_better": lost,
                "second_better": differ - lost,
            }
        )
    text = "; ".join(f"{r['model_key']} {r['share']:.1%} of {r['pairs']} pairs" for r in rows)
    return Found("measured", f"Two placebos disagree: {text}", {"arms": list(arms), "models": rows})


# ---------------------------------------------------------------- C13
async def rescoring(ctx: Context) -> Found:
    """Reads only. The evidence names trials and metrics, never a score: a stage may be blinded."""
    from argus.research.scoring import rescore

    if ctx.study is None:
        return Found("not_run", "Name the study: this scores its stored outputs again")
    checked, stages, wrong = 0, 0, []
    async with ctx.sessionmaker() as s:
        for row in await _current_stages(s, ctx.study.id):
            report = await rescore(s, ctx.study, row.stage, row.repeat, pack=ctx.pack)
            stages += bool(report.checked or report.unreadable)
            checked += report.checked
            where = f"{row.stage} r{row.repeat}"
            wrong += [{"stage": where, "trial": c["trial"], "metric": c["metric"]} for c in report.changed]
            wrong += [{"stage": where, "trial": u["trial"], "reason": u["reason"]} for u in report.unreadable]
    evidence = {"stages": stages, "scores": checked, "wrong": some(wrong)}
    if wrong:
        return Found("fail", f"{plural(len(wrong), 'stored score')} cannot be reproduced", evidence)
    if not checked:
        return Found("not_run", "No scored trial is stored yet")
    return Found("pass", f"{plural(checked, 'score')} of {plural(stages, 'stage')}, all identical", evidence)


async def _current_stages(s: Any, study_id: uuid.UUID) -> list[LabStage]:
    """The newest row for each stage and repeat, which is the one ``rescore`` and the results read."""
    query = select(LabStage).where(LabStage.study_id == study_id)
    newest: dict[tuple[str, int], LabStage] = {}
    for row in (await s.execute(query.order_by(LabStage.created_at))).scalars():
        newest[row.stage, row.repeat] = row
    return list(newest.values())
