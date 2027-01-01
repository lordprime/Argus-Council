"""``argus-lab``: a study's plan as one YAML file."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from argus.core.errors import ArgusError
from argus.research import plan_report, planfile
from argus.research.manifest import Manifest, digest, save_draft
from argus.research.packs.base import STAGES
from argus.research.plan_report import PlanReport
from argus.research.plan_yaml import MAX_BYTES
from argus.research.stages import create_study, current_protocol, find_study


def register(command: Callable[..., Any], which: Callable[..., Any]) -> None:
    """Add this part's commands (``cli.parser``)."""
    text = "Check a plan file and show what it comes to, before anything runs."
    p = command("plan", cmd_plan, text, None)
    p.add_argument("file", nargs="?", metavar="FILE", help="the plan, a YAML file")
    p.add_argument("--stage", choices=STAGES, help="the stage to look at (default: the plan's rounds)")
    p.add_argument("--json", action="store_true", help="print the answer as JSON")
    p.add_argument("--save", action="store_true", help="make it the draft protocol of its study")
    p.add_argument("--examples", action="store_true", help="list the plans that come with the Lab")
    p.add_argument("--example", metavar="NAME", help="print one of them")
    p.add_argument("--export", metavar="STUDY", help="print the plan of a study that is stored here")
    p.add_argument("--out", metavar="FILE", help="with --export or --example: write a new file")
    p.add_argument("--owner", metavar="EMAIL", help="account that owns the study")


async def cmd_plan(rt: Any, args: argparse.Namespace) -> int:
    from argus.research.cli import OK, REFUSED, say

    if args.examples:
        for e in planfile.examples():
            say(f"{e.name}\n    {e.title} ({e.study_key})")
        say("\nPrint one: argus-lab plan --example NAME --out my-plan.yaml")
        return OK
    if args.example or args.export:
        _write(await _exported(rt, args) if args.export else _example(args.example), args.out)
        return OK
    if not args.file:
        raise ArgusError("Name a plan file. `argus-lab plan --examples` lists some to start from")
    text = _read(Path(args.file))
    try:
        m = planfile.parse(text).manifest
    except planfile.PlanProblems as exc:
        if args.json:
            say(json.dumps({"ok": False, "problems": exc.problems, "sha256": None, "report": None}, indent=2))
            return REFUSED
        for line in problem_lines(args.file, exc.problems):
            say(line)
        return REFUSED
    async with rt.sessionmaker() as s:
        report = await plan_report.report(s, await find_study(s, m.study), m, args.stage)
    if args.json:
        found = {"ok": True, "problems": [], "sha256": digest(m), "report": report.model_dump(mode="json")}
        say(json.dumps(found, indent=2))
    else:
        for line in lines(m, report):
            say(line)
    if args.save:
        note = await _save(rt, args, m, text)
        if not args.json:
            say(note)
    elif not args.json:
        say(f"Nothing has run and nothing is stored. Store it: argus-lab plan {args.file} --save")
    return OK


def problem_lines(file: str, problems: list[Any]) -> list[str]:
    """What is wrong with a plan file, each with its line."""
    n = len(problems)
    out = [f"{n} problem{'s' if n != 1 else ''} in {file}:"]
    for p in problems:
        where = ":".join(str(v) for v in (file, p["line"], p["column"]) if v is not None)
        out.append(f"  {where}  {p['text']}")
    return out


def _read(path: Path) -> str:
    try:
        with path.open("rb") as f:
            return f.read(MAX_BYTES + 1).decode(
                "utf-8-sig"
            )  # one byte more, so that parse sees it is too long
    except OSError as exc:
        raise ArgusError(f"{path} cannot be read: {exc.strerror}") from exc
    except UnicodeDecodeError as exc:
        raise ArgusError(f"{path} is not a text in UTF-8 (byte {exc.start + 1})") from exc


def _write(text: str, out: str | None) -> None:
    from argus.research.cli import say

    if out is None:
        say(text.removesuffix("\n"))
        return
    try:
        with open(out, "x", encoding="utf-8") as f:
            f.write(text)
    except FileExistsError as exc:
        raise ArgusError(f"{out} is there already. Name another file") from exc
    except OSError as exc:
        raise ArgusError(f"{out} cannot be written: {exc.strerror}") from exc
    say(f"Written: {out}")


def _example(name: str) -> str:
    known = {e.name: e.text for e in planfile.examples()}
    if name not in known:
        raise ArgusError(f"There is no example {name}. There are: {', '.join(known)}")
    return known[name]


async def _exported(rt: Any, args: argparse.Namespace) -> str:
    from argus.research import cli

    args.study = args.export
    study = await cli._study(rt, args)
    async with rt.sessionmaker() as s:
        protocol = await current_protocol(s, study.id)
        if protocol is None:
            raise ArgusError("The study has no protocol yet")
        return await planfile.text_of(protocol)


async def _save(rt: Any, args: argparse.Namespace, m: Manifest, text: str) -> str:
    """Store the plan as its study's draft; what was done, in a line."""
    study = await planned_study(rt, args.owner, m)
    async with rt.sessionmaker() as s:
        before = await current_protocol(s, study.id)
        was = before.version if before is not None and before.frozen_at is not None else None
        protocol = await save_draft(s, study.id, m, text)
        version, frozen = protocol.version, protocol.frozen_at is not None
        await s.commit()
    if frozen:
        return f"This is the study's version {version}, which is frozen. Nothing was changed"
    note = f"Stored as the draft protocol of {m.study}, version {version}."
    return note + (f" Version {was} is frozen and stays as it is" if was is not None else "")


async def planned_study(rt: Any, owner: str | None, m: Manifest) -> Any:
    """The study a plan is for, made if it is not there yet."""
    from argus.research.runtime_env import pick_owner

    async with rt.sessionmaker() as s:
        if not owner and (found := await find_study(s, m.study)) is not None:
            return found
    who = await pick_owner(rt.sessionmaker, owner)
    async with rt.sessionmaker() as s:
        return await create_study(s, who, m.study)


# ------------------------------------------------------------------ the report as text
def _count(n: int, one: str) -> str:
    return f"{n:,} {one}{'' if n == 1 else 's'}"


def _usd(value: float | None) -> str:
    return "not set" if value is None else f"${value:.2f}"


def lines(m: Manifest, r: PlanReport) -> list[str]:
    """What a plan comes to, for a person at a shell."""
    models = "a scripted team and no model" if r.stage == "scripted" else _count(r.models, "model")
    out = [
        f"{r.study}: {_count(r.rounds, 'round')} of the {r.stage} stage",
        f"  {m.question}",
    ]
    if r.stage == "confirm" and r.rounds > 1:
        out.append(f"  Round 1 is confirmatory. The other {r.rounds - 1} are replications of it")
    out += [
        f"  {_count(r.conditions, 'condition')}, {models}",
        f"  {_count(r.trials_per_round, 'trial')} in a round, {r.trials_total:,} in all",
        f"  Model calls: {_calls(r)}",
        f"  Estimated cost: {_usd(r.estimate.usd) if r.estimate.usd is not None else r.estimate.basis}"
        + (f" ({r.estimate.basis})" if r.estimate.usd is not None else ""),
        f"  Caps: trial {_usd(r.caps.trial_usd)}, round {_usd(r.caps.round_usd)}, "
        f"all rounds {_usd(r.caps.total_usd)}",
        "",
        "Items in one round",
    ]
    for d in r.datasets:
        units = "?" if d.units is None else f"{d.units:,}"
        out.append(f"  {d.name:<18}{d.world:<14}{units:>7} items  {d.problem or 'ready'}")
    out += ["", "Smallest difference that would be found four times out of five"]
    sizes: dict[tuple[str, str], list[str]] = {}
    for f in r.detectable:
        size = "none"
        if f.difference is not None:
            size = f"{100 * f.difference:.1f} points" if f.measure == "share" else f"{f.difference:.2f} SD"
        sizes.setdefault((size, f.basis), []).append(f.contrast)
    for (size, basis), names in sizes.items():
        out += [f"  {', '.join(names)}: {size}", f"      {basis}"]
    out += ["", f"Recorded for every trial: {', '.join(r.record)}"]
    c = r.correlations
    if c.registered or c.exploratory or c.refused:
        times = f", each over everything and in {c.looks - 1} parts" if c.looks > 1 else ""
        out.append(
            f"Correlations: {_count(c.registered, 'registered pair')}, {c.exploratory} explored{times}"
        )
        whys: dict[str, list[str]] = {}
        for p in c.refused:
            whys.setdefault(p.why, []).append(p.pair)
        out += [f"  not possible: {', '.join(pairs)}: {why}" for why, pairs in whys.items()]
    if r.warnings:
        out += ["", "Look at this first", *(f"  - {w}" for w in r.warnings)]
    return [*out, "", f"SHA-256 of the protocol: {digest(m)}"]


def _calls(r: PlanReport) -> str:
    if r.calls.at_least is None or r.stage == "scripted":
        return "none" if r.stage == "scripted" else r.calls.basis
    return f"{r.calls.at_least:,} or more ({r.calls.basis})"
