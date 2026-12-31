"""``argus-lab``: run studies from a shell. It needs a database URL and nothing else: with SQLite
there is no server to start, and a scripted stage calls no model."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import inspect
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import select

from argus.core.config import Settings, get_settings
from argus.core.errors import ArgusError
from argus.core.logging import configure_logging
from argus.research import notify, seams, stages
from argus.research.datasets import DatasetError, registry
from argus.research.manifest import Manifest
from argus.research.packs.base import STAGES, STUDIES, UnknownPack
from argus.research.runtime_env import LabRuntime, lab_runtime, pick_owner
from argus.research.tables import LabStage, LabStudy
from argus.research.worker import Worker

# Commands with files of their own. They use the helpers of this one.
PARTS = ("cli_datasets", "cli_rounds", "cli_correlate", "cli_plan")
OK, REFUSED, USAGE, UNFINISHED, INTERRUPTED = 0, 1, 2, 3, 130


class Missing(ArgusError):
    """A command whose part of the Lab is not in this installation."""


def say(text: str = "") -> None:
    print(text, flush=True)


# ------------------------------------------------------------------ shared
def _part(name: str, what: str) -> Any:
    mod = seams.module(name)
    if mod is None:
        raise Missing(f"This installation cannot {what}: argus.research.{name} is not there")
    return mod


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    result = fn(*args, **kwargs)
    return await result if inspect.isawaitable(result) else result


async def _of_stage(work: Any) -> Any:
    """What ``work`` gives for a stage. One that was not started, or is still closed, is an answer for
    the person at the shell and not a crash."""
    results = _part("results", "read results")
    try:
        return await work
    except (results.NoSuchStage, results.StageBlinded) as exc:
        raise ArgusError(str(exc)) from exc


async def _study(rt: LabRuntime, args: argparse.Namespace, *, create: bool = False) -> LabStudy:
    async with rt.sessionmaker() as s:
        if not args.owner:
            found = await stages.find_study(s, args.study)
            if found is not None:
                return found
    owner = await pick_owner(rt.sessionmaker, args.owner)
    async with rt.sessionmaker() as s:
        if create:
            return await stages.create_study(s, owner, args.study)
        found = await stages.find_study(s, args.study, owner)
    if found is None:
        raise ArgusError(f"There is no study {args.study!r} yet. Start one with: argus-lab run {args.study}")
    return found


def _money(usd: float | None) -> str:
    return "-" if usd is None else f"${usd:.2f}"


def _line(row: LabStage, n: dict[str, int]) -> str:
    """One stage's progress. It never says how the trials came out."""
    parts = [
        f"{row.stage} repeat {row.repeat} ({row.data_class}): {row.state}",
        f"{n['done']} of {row.planned} trials done",
        f"{n['failed']} failed",
        f"{n['void']} void",
    ]
    if row.data_class != "scripted":
        parts.append(f"{_money(row.spent_usd)} of {_money(row.cap_usd)} spent")
    return ", ".join(parts)


# ------------------------------------------------------------------ run
async def cmd_run(rt: LabRuntime, args: argparse.Namespace) -> int:
    if args.stage == "confirm" and args.repeat > 1:
        raise ArgusError("The confirmatory stage runs once. A further batch is --stage replicate")
    study = await _study(rt, args, create=True)
    async with rt.sessionmaker() as s:
        protocol = await stages.current_protocol(s, study.id)
        if protocol is None:
            raise ArgusError("The study has no protocol yet")
        settings_hash = seams.settings_hash(Manifest.model_validate(protocol.manifest))
        repeats = await stages.pick_repeats(s, protocol, args.stage, args.repeat, settings_hash)
    await _first_checks(rt, study, args.stage)
    hook = notify.sender(rt.settings, rt.sessionmaker)
    worker = Worker(rt, on_progress=None, concurrency=args.concurrency, hook=hook)
    done: list[Any] = []
    with worker.signals(say=say):
        for repeat in repeats:
            async with rt.sessionmaker() as s:
                study = await s.get_one(LabStudy, study.id)
                row = await stages.start_stage(
                    s,
                    study,
                    args.stage,
                    units=args.units,
                    repeat=repeat,
                    max_usd=args.max_usd,
                    trial_usd=args.trial_usd,
                )
            if row.state == "running":
                say(f"{args.study}: {args.stage} repeat {repeat}, {row.planned} trials")
                worker.on_progress = _Progress(rt, row.id)
                row = await worker.run_stage(row.id)
            async with rt.sessionmaker() as s:
                say(_line(row, await stages.counts(s, row.id)))
            for note in worker.notes:
                say(note)
            worker.notes.clear()
            if row.state != "complete":
                again = " ".join(["argus-lab", *args.argv])
                say(f"Not finished. Go on with the same command: {again}")
                return INTERRUPTED if worker.stopping else UNFINISHED
            done.append(row.id)
            if worker.stopping:
                return OK if repeat == repeats[-1] else INTERRUPTED
    if args.stage not in stages.REGISTERED:
        await _print_spread(rt, done)
    return OK


async def _first_checks(rt: LabRuntime, study: LabStudy, stage: str) -> None:
    """The scripted stage costs nothing, so it brings its own checks: one command on a new database is
    enough. A stage that spends money waits for somebody to read the table of ``argus-lab check``."""
    checks = seams.module("checks") if stage == "scripted" else None
    if checks is not None:
        for r in await checks.ensure(study, stage, sessionmaker=rt.sessionmaker, settings=rt.settings):
            say(_check_line(r))


class _Progress:
    """A progress line every few seconds."""

    def __init__(self, rt: LabRuntime, stage_id: Any, every_s: float = 5.0, say: Any = say) -> None:
        self.rt, self.stage_id, self.every_s, self.say = rt, stage_id, every_s, say
        self.last = asyncio.get_running_loop().time()

    async def __call__(self) -> None:
        now = asyncio.get_running_loop().time()
        if now - self.last < self.every_s:
            return
        self.last = now
        async with self.rt.sessionmaker() as s:
            row = await s.get_one(LabStage, self.stage_id)
            self.say("  " + _line(row, await stages.counts(s, self.stage_id)))


async def _print_spread(rt: LabRuntime, stage_ids: list[Any]) -> None:
    async with rt.sessionmaker() as s:
        rows = await stages.repeat_spread(s, stage_ids)
        kind = (await s.get_one(LabStage, stage_ids[0])).data_class
    if not rows:
        return
    n = len(stage_ids)
    say()
    if n > 1:
        say(f"Mean per repeat over {n} separate repeats, lowest to highest. Data class: {kind}")
    else:
        say(f"Mean of one repeat. Data class: {kind}")
    for r in rows:
        value = f"{r.low:.4f}" if len(r.means) == 1 else f"{r.low:.4f} to {r.high:.4f}"
        short = "" if len(r.means) == n else f"  (defined in {len(r.means)} of {n} repeats)"
        say(f"  {r.metric}  {r.world}  {r.arm}  {r.model_key}  {value}{short}")


# ------------------------------------------------------------------ the other commands
async def cmd_status(rt: LabRuntime, args: argparse.Namespace) -> int:
    async with rt.sessionmaker() as s:
        query = select(LabStudy).order_by(LabStudy.created_at)
        if args.study:
            query = query.where(LabStudy.key == args.study)
        studies = (await s.execute(query)).scalars().all()
        if not studies:
            say("No study yet. Known studies: " + ", ".join(sorted(STUDIES)))
            return OK if not args.study else REFUSED
        for study in studies:
            protocol = await stages.current_protocol(s, study.id)
            frozen = "no protocol"
            if protocol is not None:
                frozen = f"protocol v{protocol.version}, " + (
                    f"frozen, {protocol.sha256}" if protocol.frozen_at else "draft"
                )
            say(f"{study.key}: {study.name} ({frozen})")
            rows = select(LabStage).where(LabStage.study_id == study.id).order_by(LabStage.created_at)
            for row in (await s.execute(rows)).scalars():
                note = ", spending cap reached" if await _capped(s, row) else ""
                say("  " + _line(row, await stages.counts(s, row.id)) + note)
    return OK


async def _capped(s: Any, row: LabStage) -> bool:
    return row.state == "stopped" and await stages.cap_reached(s, row.id)


async def cmd_freeze(rt: LabRuntime, args: argparse.Namespace) -> int:
    freeze = getattr(_part("manifest", "freeze a protocol"), "freeze", None)
    if freeze is None:
        raise Missing("This installation cannot freeze a protocol: manifest.freeze is not there")
    study = await _study(rt, args)
    async with rt.sessionmaker() as s:
        protocol = await freeze(s, study.id, anchor=args.anchor)
        await s.commit()
    say(f"Frozen: {study.key} protocol v{protocol.version}. Post this hash outside before you confirm:")
    say(protocol.sha256)
    return OK


async def cmd_check(rt: LabRuntime, args: argparse.Namespace) -> int:
    checks = _part("checks", "run the instrument checks")
    args.study, ids = _check_targets(args)
    if args.study:
        studies: list[LabStudy | None] = [await _study(rt, args, create=True)]
    else:
        async with rt.sessionmaker() as s:
            studies = list((await s.execute(select(LabStudy).order_by(LabStudy.created_at))).scalars())
    failed = False
    send = notify.sender(rt.settings, rt.sessionmaker)
    for study in studies or [None]:
        say(f"Checks for {study.key if study is not None else 'the draft protocol of Study 1'}")
        started = asyncio.get_running_loop().time()
        found: list[Any] = []
        for check_id in ids or list(checks.CHECKS):
            # One at a time, so that the table grows while the slower ones run.
            for r in await _call(
                checks.run_checks,
                [check_id],
                study,
                sessionmaker=rt.sessionmaker,
                settings=rt.settings,
            ):
                found.append(r)
                say(_check_line(r))
        counts = {s: sum(r.status == s for r in found) for s in ("pass", "measured", "fail", "not_run")}
        took = asyncio.get_running_loop().time() - started
        parts = [f"{n} {s.replace('_', ' ')}" for s, n in counts.items() if n]
        say(f"{', '.join(parts)}, in {took:.0f} s")
        failed |= bool(counts["fail"])
        if study is not None:
            await notify.report_failed_checks(send, study.owner_id, study, found)
    return REFUSED if failed else OK


def _check_targets(args: argparse.Namespace) -> tuple[str | None, list[str]]:
    """``check C1 C3``, ``check STUDY C1`` and ``check STUDY --ids C1`` all name what they look like."""
    words = list(args.targets)
    ids = [w.upper() for w in words if re.fullmatch(r"[Cc]\d+", w)]
    keys = [w for w in words if not re.fullmatch(r"[Cc]\d+", w)]
    if len(keys) > 1:
        raise ArgusError(f"One study at a time, not {', '.join(keys)}")
    return (keys[0] if keys else None), ids + [i.upper() for i in args.ids or []]


def _check_line(r: Any) -> str:
    """One row of the table. Long sentences run on: they are the reason somebody reads it."""
    seconds = "" if getattr(r, "seconds", None) is None else f"{r.seconds:.1f} s"
    return f"  {r.id:<4}{r.status.replace('_', ' '):<9}{getattr(r, 'name', ''):<23}{seconds:>7}  {r.summary}"


async def cmd_score(rt: LabRuntime, args: argparse.Namespace) -> int:
    scoring = _part("scoring", "score stored outputs again")
    study = await _study(rt, args)
    async with rt.sessionmaker() as s:
        report = await _call(scoring.rescore, s, study, args.stage, args.repeat)
    say(f"{report.checked} scores worked out again from the stored outputs, {len(report.changed)} differ")
    for row in report.changed:
        say(f"  trial {row['trial']}  {row['metric']}: {row['stored']}, now {row['again']}")
    for row in report.unreadable:
        say(f"  trial {row['trial']}: {row['reason']}")
    return REFUSED if report.changed or report.unreadable else OK


async def cmd_results(rt: LabRuntime, args: argparse.Namespace) -> int:
    results = _part("results", "compute results")
    study = await _study(rt, args)
    async with rt.sessionmaker() as s:
        rows = await _of_stage(_call(results.compute, s, study, args.stage, args.repeat))
        await s.commit()
    for r in rows:
        interval = f"[{_number(r.ci_low)}, {_number(r.ci_high)}]"
        p = _number(r.p_adjusted if r.p_adjusted is not None else r.p_value)
        say(f"{r.contrast}  {r.model_key}  {_number(r.estimate)} {interval}  p {p}  n {r.n}  {r.data_class}")
    return OK


def _number(value: float | None) -> str:
    return "-" if value is None else f"{value:.4g}"


async def cmd_export(rt: LabRuntime, args: argparse.Namespace) -> int:
    bundle = _part("bundle", "export a bundle")
    study = await _study(rt, args)
    out = Path(args.out or f"{study.key}-{args.stage}-r{args.repeat}.zip")
    async with rt.sessionmaker() as s:
        path = await _of_stage(bundle.build(s, study, args.stage, out, args.repeat, settings=rt.settings))
    say(f"Written: {path}")
    say("Check it: unzip it and run python3 -I verify.py in its folder")
    return OK


async def cmd_datasets(rt: LabRuntime, args: argparse.Namespace) -> int:
    if args.action == "list":
        for e in registry.ENTRIES.values():
            if e.parse is None:
                state = "made for every trial"
            else:
                path = registry.cached_path(e.name, e.revision, rt.settings.data_dir) if e.revision else None
                state = "on this machine" if path is not None and path.exists() else "not on this machine"
            say(f"{e.name}  {e.revision or registry.NOT_PINNED}  {e.licence}  {state}")
        return OK
    if not args.name:
        raise ArgusError("Say which dataset to pin. `argus-lab datasets list` shows them")
    # Reads and hashes the whole file, perhaps after a download.
    found = await asyncio.to_thread(
        registry.fetch,
        args.name,
        revision=args.revision,
        path=args.file,
        data_dir=rt.settings.data_dir,
        token=os.environ.get("HF_TOKEN") or None,
    )
    say(str(found))
    return REFUSED if found.known is False else OK


async def cmd_worker(rt: LabRuntime, args: argparse.Namespace) -> int:
    if getattr(rt.settings, "lab_enabled", True) is False:
        raise ArgusError("The Lab is off. Set ARGUS_LAB_ENABLED=true to run its worker")
    hook = notify.sender(rt.settings, rt.sessionmaker)
    worker = Worker(rt, concurrency=args.concurrency, hook=hook)
    say(f"Worker {worker.worker_id} on commit {worker.commit[:12]}, {worker.slots} trials at a time")
    with worker.signals(say=say):
        await worker.run_forever()
    return OK


# ------------------------------------------------------------------ arguments
def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        prog="argus-lab",
        description="Run the Lab's studies: expand a protocol into trials, run them, score them.",
        epilog="The database comes from ARGUS_DATABASE_URL (default: argus.db in this folder).",
    )
    sub = top.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name: str, fn: Any, text: str, study: str | None = "study") -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=text, description=text)
        p.set_defaults(fn=fn, owner=None)
        if study is not None:
            keys = ", ".join(sorted(STUDIES))
            p.add_argument("study", nargs=None if study == "study" else "?", help=f"study key: {keys}")
            p.add_argument("--owner", metavar="EMAIL", help="account that owns the study")
        return p

    def which(p: argparse.ArgumentParser) -> None:
        p.add_argument("--stage", choices=STAGES, default="confirm", help="default: confirm")
        p.add_argument("--repeat", type=_whole, default=0, metavar="R", help="number of the repeat, from 0")

    p = command(
        "run",
        cmd_run,
        "Start a stage and run its trials here. The same command goes on with an interrupted stage.",
    )
    p.add_argument("--stage", choices=STAGES, required=True, help="stages only move forward, in this order")
    p.add_argument("--units", type=_count, metavar="N", help="units per world (default: the protocol's)")
    p.add_argument("--max-usd", type=_usd, metavar="USD", help="spending cap for the stage")
    p.add_argument(
        "--trial-usd", type=_usd, metavar="USD", help="most one trial may cost, until the protocol sets it"
    )
    p.add_argument(
        "--repeat",
        type=_count,
        default=1,
        metavar="N",
        help="run the stage N times, each with seeds of its own; reported as a spread, never merged",
    )
    p.add_argument(
        "--concurrency",
        type=_count,
        metavar="N",
        help="trials at a time (default: ARGUS_LAB_CONCURRENCY)",
    )

    command("status", cmd_status, "Show studies and stages: trials done, failed and void, and cost.", "any")

    p = command("freeze", cmd_freeze, "Freeze the protocol for good and print the hash to post outside.")
    p.add_argument("--anchor", metavar="URL", help="where the hash is posted, if you know it already")

    text = "Run the instrument checks on this commit and store the results."
    p = command("check", cmd_check, text, None)
    p.add_argument(
        "targets", nargs="*", metavar="STUDY or ID", help="a study key, and checks such as C3 (default: all)"
    )
    p.add_argument("--owner", metavar="EMAIL", help="account that owns the study")
    p.add_argument("--ids", nargs="+", metavar="ID", help="only these checks, for example C3 C12")

    which(command("score", cmd_score, "Score the stored outputs again and compare. No trial is run."))
    which(command("results", cmd_results, "Compute and print a stage's results from its stored trials."))
    p = command("export", cmd_export, "Write the bundle for a stage: protocol, trials, scores, results.")
    which(p)
    p.add_argument("--out", metavar="FILE", help="file to write (default: STUDY-STAGE-rR.zip)")

    text = "List the benchmarks, or fetch one and print its checksum."
    p = command("datasets", cmd_datasets, text, None)
    p.add_argument("action", choices=("list", "pin"), help="pin: get the file and compute its checksum")
    p.add_argument("name", nargs="?", metavar="DATASET", help="its name in the list")
    p.add_argument("--file", metavar="PATH", help="a copy you downloaded yourself; it is copied to the Lab")
    p.add_argument("--revision", metavar="R", help="tag or commit hash (default: the one in the list)")

    for part in PARTS:
        importlib.import_module(f"argus.research.{part}").register(command, which)

    p = command("worker", cmd_worker, "Run as a service: take trials from every running stage.", None)
    p.add_argument("--concurrency", type=_count, metavar="N", help="trials at a time")
    return top


def _count(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def _whole(text: str) -> int:
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return value


def _usd(text: str) -> float:
    value = float(text)
    if not 0 < value < float("inf"):
        raise argparse.ArgumentTypeError("must be more than 0")
    return value


async def _main(args: argparse.Namespace, settings: Settings) -> int:
    async with lab_runtime(settings) as rt:
        return await args.fn(rt, args)


def main(argv: Sequence[str] | None = None) -> int:
    """Exit codes: 0 done, 1 refused, 2 wrong arguments, 3 stopped before the end, 130 interrupted."""
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parser().parse_args(argv)
    args.argv = argv
    settings = get_settings()
    # The service logs as the API does; a person at a shell wants the answer.
    configure_logging(settings.log_level if args.command == "worker" else "ERROR", settings.log_json)
    try:
        return asyncio.run(_main(args, settings))
    except stages.StageRefused as exc:
        say("The stage cannot start:")
        for reason in exc.reasons:
            say(f"  {reason.text}")
        return REFUSED
    except (ArgusError, UnknownPack, DatasetError) as exc:
        print(f"argus-lab: {exc}", file=sys.stderr)
        return REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
