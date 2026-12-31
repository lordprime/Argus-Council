"""``argus-lab rounds``: several rounds with one start. ``run_series`` is also what other commands use to
work on a series here, in this process."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from argus.core.errors import ArgusError, Conflict
from argus.research import cli, notify, rounds, seams, stages
from argus.research.manifest import Manifest
from argus.research.packs.base import STAGES, STUDIES
from argus.research.runtime_env import LabRuntime
from argus.research.tables import LabSeries, LabStudy
from argus.research.worker import Worker


# ------------------------------------------------------------------ running here
async def run_series(
    rt: LabRuntime,
    study: LabStudy,
    series: LabSeries,
    *,
    concurrency: int | None = None,
    say: Callable[[str], Any] = cli.say,
) -> int:
    """Work on a series until it is complete or stopped. Ctrl-C finishes the current trials, and the
    series can go on later. Returns an exit code of ``argus-lab``."""
    hook = notify.sender(rt.settings, rt.sessionmaker)
    worker = Worker(rt, concurrency=concurrency, hook=hook)
    with worker.signals(say=say):
        while True:
            async with rt.sessionmaker() as s:
                series = await rounds.fresh(s, series.id)
                rows = await rounds.members(s, series)
            last = rows[-1]
            if last.state == "running" and series.state in stages.SERIES_OPEN:
                name = f"{last.stage} repeat {last.repeat}, {last.data_class}"
                say(f"{study.key}: round {last.round_no} of {series.rounds} ({name}), {last.planned} trials")
                worker.on_progress = cli._Progress(rt, last.id, say=say)
                last = await worker.run_stage(last.id)
                worker.on_progress = None
                async with rt.sessionmaker() as s:
                    say(cli._line(last, await stages.counts(s, last.id)))
                for note in worker.notes:
                    say(note)
                worker.notes.clear()
                if last.state == "running":  # told to stop, or started on other code
                    say("Not finished. The same command goes on with it")
                    return cli.INTERRUPTED if worker.stopping else cli.UNFINISHED
            if series.state in stages.SERIES_OPEN:
                if worker.stopping and last.state == "complete" and len(rows) < series.rounds:
                    say(f"{len(rows)} of {series.rounds} rounds are done. The same command goes on")
                    return cli.INTERRUPTED
                await rounds.go_on(rt, series.id, hook=hook, told=lambda r: say(cli._check_line(r)))
                continue
            break
    say(await _state_line(rt, series))
    return cli.OK if series.state == "complete" else cli.UNFINISHED


async def _state_line(rt: LabRuntime, series: LabSeries) -> str:
    async with rt.sessionmaker() as s:
        rows = await rounds.members(s, series)
    done = sum(r.state == "complete" for r in rows)
    parts = [f"Rounds of {series.stage}: {series.state}, {done} of {series.rounds} done"]
    if series.stage != "scripted":
        spent = sum(r.spent_usd for r in rows)
        whole = f" of {cli._money(series.cap_usd)}" if series.cap_usd is not None else ""
        parts.append(f"{cli._money(spent)}{whole} spent")
    return ", ".join(parts) + (f". {series.note}" if series.note else "")


# ------------------------------------------------------------------ the commands
async def _newest(rt: LabRuntime, study: LabStudy) -> LabSeries:
    async with rt.sessionmaker() as s:
        found = await rounds.of_study(s, study.id)
    if not found:
        raise ArgusError(f"No rounds of {study.key} have been started. argus-lab rounds run {study.key}")
    return found[0]


async def cmd_run(rt: LabRuntime, args: argparse.Namespace) -> int:
    """Start rounds and run them here, or go on with the ones this command started before."""
    study = await cli._study(rt, args, create=True)
    async with rt.sessionmaker() as s:
        protocol = await stages.current_protocol(s, study.id)
        if protocol is None:
            raise ArgusError("The study has no protocol yet")
        m = Manifest.model_validate(protocol.manifest)
        now = seams.settings_hash(m)
        mine = [
            r
            for r in await rounds.of_study(s, study.id)
            if (r.stage, r.protocol_id, r.settings_hash) == (args.stage, protocol.id, now)
        ]
    count = args.rounds or (m.rounds.count if m.rounds is not None and m.rounds.stage == args.stage else None)
    known = mine[0] if mine and not args.new else None
    if known is None and count is None:
        raise ArgusError(
            "Say how many rounds to run: --rounds N. The protocol names no number for this stage"
        )
    if known is not None and args.rounds not in (None, known.rounds):
        raise ArgusError(
            f"{known.rounds} rounds of this stage were started before, not {args.rounds}. "
            f"More of them: argus-lab rounds add {study.key} N. Rounds apart from them: --new"
        )
    if known is not None and args.units not in (None, known.units):
        raise ArgusError(f"These rounds have {known.units} units per world. Rounds apart from them: --new")
    if known is not None and known.state == "complete":
        cli.say(await _state_line(rt, known))
        cli.say(f"More rounds: argus-lab rounds add {study.key} N. Rounds apart from them: --new")
        return cli.OK
    await cli._first_checks(rt, study, args.stage)
    async with rt.sessionmaker() as s:
        study = await s.get_one(LabStudy, study.id)
        if known is None:
            series = await rounds.start(
                s,
                study,
                args.stage,
                count or 1,
                units=args.units,
                max_usd=args.max_usd,
                round_usd=args.round_usd,
                trial_usd=args.trial_usd,
                reason=args.reason,
            )
        elif known.state != "running" or args.max_usd or args.round_usd:
            series = await rounds.resume(s, known, args.max_usd, round_usd=args.round_usd)
        else:
            series = known
    code = await run_series(rt, study, series, concurrency=args.concurrency)
    if code == cli.OK:
        cli.say(f"Compare them: argus-lab rounds results {study.key}")
    return code


async def cmd_stop(rt: LabRuntime, args: argparse.Namespace) -> int:
    series = await _newest(rt, await cli._study(rt, args))
    async with rt.sessionmaker() as s:
        series = await rounds.stop(s, series, after_round=not args.now)
    if series.state == "stopping":
        cli.say("The current round finishes, and no other starts")
    else:
        cli.say(await _state_line(rt, series))
    return cli.OK


async def cmd_status(rt: LabRuntime, args: argparse.Namespace) -> int:
    study = await cli._study(rt, args)
    await _newest(rt, study)
    async with rt.sessionmaker() as s:
        for series in await rounds.of_study(s, study.id):
            cli.say(await _state_line(rt, series))
            for row in await rounds.members(s, series):
                cli.say(f"  round {row.round_no}: {cli._line(row, await stages.counts(s, row.id))}")
    return cli.OK


async def cmd_add(rt: LabRuntime, args: argparse.Namespace) -> int:
    study = await cli._study(rt, args)
    series = await _newest(rt, study)
    async with rt.sessionmaker() as s:
        series = await rounds.add(s, series, args.count, args.max_usd, args.reason)
    cli.say(await _state_line(rt, series))
    if series.state != "complete":
        cli.say(f"Run them here: argus-lab rounds run {study.key} --stage {series.stage}")
    return cli.OK


async def cmd_results(rt: LabRuntime, args: argparse.Namespace) -> int:
    summary = cli._part("round_summary", "compare rounds")
    study = await cli._study(rt, args)
    series = await _newest(rt, study)
    async with rt.sessionmaker() as s:
        await cli._of_stage(summary.compute(s, study, series))
        await s.commit()
        view = await summary.read(s, series)
    print_summary(view)
    return cli.OK


def print_summary(view: dict[str, Any], say: Callable[[str], Any] = cli.say) -> None:
    """Each number in every round, then how far it moves. The rounds are never added up."""
    number = cli._number
    for c in view["contrasts"]:
        say(f"{c['contrast']}  {c['model_key']}  {c['label']}")
        for r in c["rounds"]:
            interval = f"[{number(r['ci_low'])}, {number(r['ci_high'])}]"
            where = f"round {r['round']} ({r['stage']} repeat {r['repeat']}, {r['data_class']})"
            say(f"  {where}  {number(r['estimate'])} {interval}  n {r['n']}")
        spread = f"  mean {number(c['mean'])}, from {number(c['low'])} to {number(c['high'])}"
        say(f"{spread}, standard deviation between rounds {number(c['sd'])}")
    if view["agreement"]:
        say("Agreement between rounds on the same items (ICC, absolute)")
    if len(notes := {a["note"] for a in view["agreement"]}) == 1 and None not in notes:
        say(f"  {notes.pop()}")
        return
    for a in view["agreement"]:
        name = f"  {a['outcome']}  {a['condition']}  {a['model_key']}  "
        if a["icc"] is None:
            say(f"{name}- {a['note']}")
        else:
            interval = f"[{number(a['ci_low'])}, {number(a['ci_high'])}]"
            say(f"{name}{number(a['icc'])} {interval}  n {a['units']}, {a['rounds']} rounds")


async def cmd_export(rt: LabRuntime, args: argparse.Namespace) -> int:
    bundle = cli._part("bundle_rounds", "export rounds")
    summary = cli._part("round_summary", "compare rounds")
    study = await cli._study(rt, args)
    series = await _newest(rt, study)
    out = Path(args.out or f"{study.key}-rounds-{series.stage}.zip")
    async with rt.sessionmaker() as s:
        view = await summary.read(s, series)
        if not view["blinded"] and (view["stale"] or view["computed_at"] is None):
            try:
                await summary.compute(s, study, series)
                await s.commit()
            except Conflict:  # no round is complete: the bundle says that it has no summary
                await s.rollback()
        study = await s.get_one(LabStudy, study.id, populate_existing=True)
        path = await bundle.build(s, study, await rounds.fresh(s, series.id), out, settings=rt.settings)
    cli.say(f"Written: {path}")
    cli.say("Check it: unzip it and run python3 -I rounds/verify_rounds.py in its folder")
    return cli.OK


# ------------------------------------------------------------------ arguments
def register(command: Callable[..., Any], which: Callable[..., Any]) -> None:
    """Add this part's commands (``cli.parser``)."""
    text = "Run the whole design several times with one start, and compare the rounds."
    top = command("rounds", cmd_status, text, None)
    sub = top.add_subparsers(dest="action", required=True, metavar="ACTION")

    def action(name: str, fn: Any, text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=text, description=text)
        p.set_defaults(fn=fn)
        p.add_argument("study", help=f"study key: {', '.join(sorted(STUDIES))}")
        p.add_argument("--owner", metavar="EMAIL", help="account that owns the study")
        return p

    text = "Start rounds and run them here. The same command goes on with interrupted ones."
    p = action("run", cmd_run, text)
    text = "of the first round; after a confirmatory one the others are replications"
    p.add_argument("--stage", choices=STAGES, required=True, help=text)
    text = "how many (default: the protocol's); each has seeds of its own and they are never merged"
    p.add_argument("--rounds", type=_rounds, metavar="N", help=text)
    p.add_argument("--units", type=cli._count, metavar="N", help="units per world of the first stage")
    usd: dict[str, Any] = {"type": cli._usd, "metavar": "USD"}
    p.add_argument("--max-usd", **usd, help="spending cap for all rounds together")
    p.add_argument("--round-usd", **usd, help="spending cap for each round")
    p.add_argument("--trial-usd", **usd, help="most one trial may cost, until the protocol sets it")
    p.add_argument("--concurrency", type=cli._count, metavar="N", help="trials at a time")
    p.add_argument("--reason", default="", help="why there are more rounds than the frozen protocol plans")
    p.add_argument("--new", action="store_true", help="start new rounds although there are some already")

    p = action("stop", cmd_stop, "Let the current round finish and start no other.")
    p.add_argument("--now", action="store_true", help="stop the current round too; trials under way finish")
    action("status", cmd_status, "Show every start of rounds and how far each round is.")
    p = action("add", cmd_add, "Add rounds to the ones started last.")
    p.add_argument("count", type=_rounds, metavar="N", help="how many more")
    p.add_argument("--reason", default="", help="why; needed when the frozen protocol plans fewer")
    p.add_argument("--max-usd", **usd, help="new spending cap for all rounds together")
    text = "Compute and print each number in every round, and how far it moves between them."
    action("results", cmd_results, text)
    p = action("export", cmd_export, "Write one zip with the bundle of every round and their summary.")
    p.add_argument("--out", metavar="FILE", help="file to write (default: STUDY-rounds-STAGE.zip)")


def _rounds(text: str) -> int:
    value = cli._count(text)
    if value > rounds.MAX_ROUNDS:
        raise argparse.ArgumentTypeError(f"must be {rounds.MAX_ROUNDS} or less")
    return value


__all__ = ["print_summary", "register", "run_series"]
