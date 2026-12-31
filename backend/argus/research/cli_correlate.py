"""``argus-lab correlate``: correlations between recorded measures."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import select

from argus.core.errors import ArgusError
from argus.research import cli
from argus.research.runtime_env import LabRuntime
from argus.research.tables import LabSeries, LabStudy

BASES = ("item", "dataset", "round", "model", "condition")


def register(command: Callable[..., Any], which: Callable[..., Any]) -> None:
    """Add this part's commands (``cli.parser``)."""
    p = command(
        "correlate",
        cmd_correlate,
        "Correlate what was measured in a stage. What the frozen protocol names is registered; anything "
        "else is exploratory and corrected as one family. A correlation does not show cause.",
    )
    which(p)
    p.add_argument("--rounds", action="store_true", help="every finished round of the stage's last series")
    what = p.add_mutually_exclusive_group()
    what.add_argument("--planned", action="store_true", help="what the protocol names (the default)")
    what.add_argument("--all", action="store_true", help="every pair that can say something")
    what.add_argument(
        "--pair", action="append", metavar="X:Y", help="two measures, for example cost:success; repeatable"
    )
    what.add_argument("--list", action="store_true", help="list what was measured, and compute nothing")
    p.add_argument("--by", nargs="+", choices=BASES[1:], default=[], help="the same again inside each level")
    p.add_argument("--points", choices=BASES, default="item", help="what one point is (default: item)")
    p.add_argument("--within", action="store_true", help="among the trials of an item (repeated measures)")
    p.add_argument("--conditions", nargs="+", metavar="C", help="only these conditions (default: all)")
    p.add_argument("--method", nargs="+", choices=("pearson", "spearman"), help="default: both")
    p.add_argument("--correction", choices=("holm", "benjamini_hochberg"), help="default: benjamini_hochberg")
    p.add_argument("--out", metavar="DIR", help="also write the data, the correlations and an R script here")


def _pairs(args: argparse.Namespace) -> Any:
    if args.all:
        return "all"
    if not args.pair:
        return "planned"
    pairs = []
    for text in args.pair:
        # A recorded measure whose name was taken is called "recorded:NAME".
        x, colon, y = text.replace("recorded:", "recorded\0").partition(":")
        if not colon or not x or not y:
            raise ArgusError(
                f"A pair is two measures with a colon between them, like cost:success, not {text}"
            )
        pairs.append((x.replace("\0", ":"), y.replace("\0", ":")))
    return tuple(pairs)


async def cmd_correlate(rt: LabRuntime, args: argparse.Namespace) -> int:
    mod = cli._part("correlations", "correlate measures")
    study = await cli._study(rt, args)
    async with rt.sessionmaker() as s:
        if args.list:
            _print_measures(await cli._of_stage(mod.measures_view(s, study, args.stage, args.repeat)))
            return cli.OK
        series = await _last_series(s, study, args.stage) if args.rounds else None
        request = mod.Request(
            pairs=_pairs(args),
            by=tuple(args.by),
            points=args.points,
            within=args.within,
            conditions=tuple(args.conditions) if args.conditions else None,
            method=tuple(args.method) if args.method else None,
            correction=args.correction,
        )
        if series is not None:
            stored = await cli._of_stage(mod.compute_series(s, study, series, request))
        else:
            stored = await cli._of_stage(mod.compute(s, study, args.stage, args.repeat, request))
        await s.commit()
        _print_rows(stored)
        if args.out:
            files = await cli._of_stage(mod.export_files(s, study, args.stage, args.repeat, series=series))
            await asyncio.to_thread(_write, Path(args.out), files)
            cli.say(f"Written: {', '.join(files)} in {args.out}")
    return cli.OK


async def _last_series(s: Any, study: LabStudy, stage: str) -> LabSeries:
    query = select(LabSeries).where(LabSeries.study_id == study.id, LabSeries.stage == stage)
    found = (await s.execute(query.order_by(LabSeries.created_at.desc()).limit(1))).scalar_one_or_none()
    if found is None:
        raise ArgusError(f"No rounds were started together for the {stage} stage of {study.key}")
    return found


def _write(folder: Path, files: dict[str, str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")


def _print_measures(view: Any) -> None:
    for m in view.measures:
        note = f"  levels: {', '.join(m.levels)}" if m.levels else ""
        note += "  the same everywhere" if m.constant else ""
        cli.say(f"{m.name:<24}{m.kind:<10}{m.units:>6} items  {m.label}{note}")
    cli.say()
    for p in view.points:
        cli.say(f"{p.label}: {p.n}" + ("" if p.available else f"  (not enough: {p.why})"))


def _print_rows(rows: list[Any]) -> None:
    """One family after the other, under what it is."""
    from argus.research.correlation_text import family_text, round_name

    family = None
    for r in rows:
        d = r.detail
        if d["family_id"] != family:
            family = d["family_id"]
            where = "over the rounds" if r.series_id is not None else round_name(r.stage, r.repeat)
            cli.say()
            cli.say(f"{where}. Data class: {r.data_class}. {family_text(d, r.data_class)}")
            cli.say(
                f"{'x ~ y':<44}{'method':<19}{'r':>8}  {'95% interval':<18}{'p':>8}{'corrected':>11}{'n':>7}"
            )
        name = f"{d['x']} ~ {d['y']}" + (f" [{d['split']['level']}]" if d["split"] else "")
        if d["refused"]:
            cli.say(f"{name:<44}not computed: {d['refused']}")
            continue
        interval = "-" if r.ci_low is None else f"[{r.ci_low:.3f}, {r.ci_high:.3f}]"
        kind = "registered" if d["registered"] else "exploratory"
        cli.say(
            f"{name:<44}{d['method']:<19}{r.estimate:>8.3f}  {interval:<18}{r.p_value:>8.4f}"
            f"{r.p_adjusted:>11.4f}{r.n:>7}  {kind}"
        )
