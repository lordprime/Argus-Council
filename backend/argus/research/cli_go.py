"""``argus-lab go FILE``: one plan file from start to finish. Every step is the one its own command takes,
and a step that is done is not done again, so the same command goes on after an interruption."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from argus.core.errors import ArgusError
from argus.research import cli, cli_datasets, cli_plan, cli_rounds, plan_report, planfile, rounds, stages
from argus.research.datasets import registry
from argus.research.manifest import PILOT, Manifest, digest, save_draft
from argus.research.packs.base import STAGES
from argus.research.runtime_env import LabRuntime
from argus.research.tables import LabProtocol, LabSeries, LabStudy

SHOWN = 12  # correlations printed; the export and the page have all of them


def register(command: Callable[..., Any], which: Callable[..., Any]) -> None:
    """Add this part's command (``cli.parser``)."""
    text = "Run a plan file from start to finish. The same command goes on after an interruption."
    p = command("go", cmd_go, text, None)
    p.add_argument("file", metavar="FILE", help="the plan, a YAML file")
    p.add_argument("--stage", choices=STAGES, help="another stage than the plan's, in one round")
    p.add_argument("--fetch", action="store_true", help="get the benchmarks for a scripted stage too")
    p.add_argument("--concurrency", type=cli._count, metavar="N", help="trials at a time")
    p.add_argument("--out", metavar="FILE", help="the export (default: STUDY-rounds-STAGE.zip)")
    p.add_argument("--owner", metavar="EMAIL", help="account that owns the study")


async def cmd_go(rt: LabRuntime, args: argparse.Namespace) -> int:
    text = cli_plan._read(Path(args.file))
    try:
        m = planfile.parse(text).manifest
    except planfile.PlanProblems as exc:
        for line in cli_plan.problem_lines(args.file, exc.problems):
            cli.say(line)
        return cli.REFUSED
    planned = m.rounds.stage if m.rounds is not None else "confirm"
    stage = args.stage or planned
    study = await cli_plan.planned_study(rt, args.owner, m)

    _step(1, "The plan")
    await _store(rt, study, m, text, stage)
    async with rt.sessionmaker() as s:
        report = await plan_report.report(s, study, m, stage)
    for line in cli_plan.lines(m, report):
        cli.say(f"  {line}" if line else "")

    _step(2, "The benchmarks")
    await _benchmarks(rt, m, needed=stage != "scripted", fetch=args.fetch)

    _step(3, "The checks")
    await _checks(rt, study, stage)

    _step(4, "The rounds")
    code = await cli_rounds.cmd_run(rt, _rounds_args(args, m, stage))
    if code != cli.OK:
        cli.say(f"Go on with the same command: argus-lab {' '.join(args.argv)}")
        return code

    async with rt.sessionmaker() as s:
        study = await s.get_one(LabStudy, study.id)
        series = next(r for r in await rounds.of_study(s, study.id) if r.stage == stage)
    _step(5, "The results of each round, and how far they move")
    await _results(rt, study, series)
    _step(6, "The correlations")
    await _correlations(rt, study, series)
    _step(7, "The export")
    return await cli_rounds.cmd_export(rt, argparse.Namespace(study=m.study, owner=args.owner, out=args.out))


def _step(number: int, name: str) -> None:
    cli.say(f"\n{number} of 7. {name}")


# ------------------------------------------------------------------ the steps
async def _store(rt: LabRuntime, study: LabStudy, m: Manifest, text: str, stage: str) -> LabProtocol:
    """Make the plan the study's protocol. A stage whose results count runs under a frozen one only, and
    freezing is for a person to decide."""
    async with rt.sessionmaker() as s:
        protocol = await stages.current_protocol(s, study.id)
        same = protocol is not None and protocol.sha256 == digest(m)
        frozen = protocol is not None and protocol.frozen_at is not None
        if stage in stages.REGISTERED and not (same and frozen):
            if not frozen:
                await save_draft(s, study.id, m, text)
                await s.commit()
                raise ArgusError(
                    f"The plan is stored as the draft of {m.study}, and the {stage} stage needs it frozen. "
                    f"Read it once more, then: argus-lab freeze {m.study}. Post the hash that it prints, and "
                    "run this command again"
                )
            raise ArgusError(
                f"The frozen protocol of {m.study} is not this file. Go on with the plan that was frozen "
                f"(argus-lab plan --export {m.study}), or make this one the next version first: "
                f"argus-lab plan FILE --save"
            )
        if protocol is None or not same:
            protocol = await save_draft(s, study.id, m, text)
            await s.commit()
        return protocol


async def _benchmarks(rt: LabRuntime, m: Manifest, *, needed: bool, fetch: bool) -> None:
    """Get what is missing. A paid stage cannot start without its files; the scripted one reads none."""
    plans: dict[str, Any] = m.params.get("datasets") or {}
    if not plans:
        cli.say("  This study makes its own data, so there is nothing to download")
        return
    if not needed and not fetch:
        cli.say("  The scripted team reads none, so nothing is downloaded. Get them now with --fetch")
        return
    problems = []
    for name, plan in plans.items():
        e = registry.entry(name)
        here = registry.on_machine(e, rt.settings.data_dir) is not None
        if not here and not e.fetchable:
            problems.append(f"{name}: {registry.by_hand(e)}")
        elif e.fetchable and (why := await cli_datasets._one(e, rt.settings.data_dir, here)) is not None:
            problems.append(f"{name}: {why}")
        elif not e.sha256 and plan.get("sha256") in (None, PILOT):
            problems.append(f"{name}: the plan has to name its checksum (datasets.{name}.sha256)")
    for text in problems:
        cli.say(f"  {text}")
    if problems and needed:
        raise ArgusError(f"{len(problems)} of {len(plans)} benchmarks are not ready")


async def _checks(rt: LabRuntime, study: LabStudy, stage: Any) -> None:
    checks = cli._part("checks", "run the instrument checks")
    found = await checks.ensure(study, stage, sessionmaker=rt.sessionmaker, settings=rt.settings)
    for r in found:
        cli.say(cli._check_line(r))
    if not found:
        cli.say("  All that this stage needs have passed on this code and these settings")
    if failed := [r.id for r in found if r.status == "fail"]:
        raise ArgusError(f"{', '.join(failed)} failed, so no trial was run")


def _rounds_args(args: argparse.Namespace, m: Manifest, stage: str) -> argparse.Namespace:
    """What ``argus-lab rounds run`` would be given. Caps and items are the plan's."""
    count = None if m.rounds is not None and m.rounds.stage == stage else 1
    asked = dict.fromkeys(("units", "max_usd", "round_usd", "trial_usd"))
    return argparse.Namespace(
        study=m.study,
        owner=args.owner,
        stage=stage,
        rounds=count,
        concurrency=args.concurrency,
        reason="",
        new=False,
        argv=args.argv,
        **asked,
    )


async def _results(rt: LabRuntime, study: LabStudy, series: LabSeries) -> None:
    summary = cli._part("round_summary", "compare rounds")
    async with rt.sessionmaker() as s:
        view = await summary.read(s, series)
        if view["computed_at"] is None or view["stale"]:
            await cli._of_stage(summary.compute(s, study, series))
            await s.commit()
            view = await summary.read(s, series)
    compared = [c for c in view["contrasts"] if c["kind"] in ("primary", "secondary")]
    cli_rounds.print_summary({**view, "contrasts": compared}, lambda text: cli.say(f"  {text}"))


async def _correlations(rt: LabRuntime, study: LabStudy, series: LabSeries) -> None:
    mod = cli._part("correlations", "correlate measures")
    async with rt.sessionmaker() as s:
        protocol = await s.get_one(LabProtocol, series.protocol_id)
        plan = Manifest.model_validate(protocol.manifest).correlate
        if plan is None or not (plan.registered or plan.explore):
            cli.say(f"  The plan names none. Any can be added later: argus-lab correlate {study.key} --list")
            return
        view = await mod.read_series(s, series)
        if not view.families or view.stale:
            await cli._of_stage(mod.compute_series(s, study, series))
            await s.commit()
            view = await mod.read_series(s, series)
    for f in view.families:
        cli.say(f"  {f.text}")
    said = [r for r in view.rows if r.estimate is not None and r.split is None]
    named = {frozenset((p.x, p.y)) for p in plan.registered}  # what the plan names comes first
    first = sorted(
        said,
        key=lambda r: (frozenset((r.x, r.y)) not in named, 1.0 if r.p_adjusted is None else r.p_adjusted),
    )
    for r in first[:SHOWN]:
        each = ", ".join("-" if v.estimate is None else f"{v.estimate:.3f}" for v in r.rounds)
        cli.say(
            f"  {f'{r.x} ~ {r.y}':<36}{r.method:<19}{r.estimate:>7.3f}  n {r.n}, corrected p "
            f"{cli._number(r.p_adjusted)}" + (f", by round {each}" if len(r.rounds) > 1 else "")
        )
    more, refused = len(said) - SHOWN, sum(r.refused is not None for r in view.rows)
    if more > 0:
        cli.say(f"  ... and {more} more over all items, in the export and on the Correlations page")
    if refused:
        cli.say(f"  {refused} were not computed, each with its reason in the export")


__all__ = ["cmd_go", "register"]
