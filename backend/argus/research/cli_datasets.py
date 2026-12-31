"""``argus-lab``: listing and fetching the benchmarks of a study."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import textwrap
from collections.abc import Callable
from typing import Any

from argus.core.errors import ArgusError
from argus.research.datasets import DatasetError, registry
from argus.research.packs.base import STUDIES
from argus.research.runtime_env import LabRuntime

OK, REFUSED = 0, 1


def _say(text: str = "") -> None:
    print(text, flush=True)


async def cmd_datasets(rt: LabRuntime, args: argparse.Namespace) -> int:
    if args.action == "list":
        return _list(rt.settings.data_dir, args.all)
    if args.action == "pin":
        return await _pin(rt, args)
    return await _fetch(rt, args)


def _list(data_dir: str, everything: bool) -> int:
    for e in registry.ENTRIES.values():
        if e.parse is None:
            state = "made for every trial"
        elif registry.on_machine(e, data_dir) is not None:
            state = "on this machine"
        else:
            state = "not on this machine" if e.fetchable else "not on this machine, by hand only"
        kind = f"  {e.world}, witness {e.witness}" if e.world else ""
        _say(f"{e.name}  {e.revision or registry.NOT_PINNED}  {e.licence}{kind}  {state}")
    if not everything:
        return OK
    _say()
    _say("Left out, and why:")
    for name, why in registry.LEFT_OUT.items():
        _say(textwrap.fill(f"{name}: {why}", 100, initial_indent="  ", subsequent_indent="    "))
    return OK


async def _pin(rt: LabRuntime, args: argparse.Namespace) -> int:
    if len(args.names) != 1:
        raise ArgusError("Say which dataset to pin, one at a time. `argus-lab datasets list` shows them")
    # Reads and hashes the whole file, perhaps after a download.
    found = await asyncio.to_thread(
        registry.fetch,
        args.names[0],
        revision=args.revision,
        path=args.file,
        data_dir=rt.settings.data_dir,
        token=os.environ.get("HF_TOKEN") or None,
    )
    _say(str(found))
    return REFUSED if found.known is False else OK


# ------------------------------------------------------------------ fetch
def _wanted(args: argparse.Namespace) -> list[registry.Entry]:
    """The benchmarks a fetch is about: named ones, those of a study, or all of them."""
    if args.file or args.revision:
        raise ArgusError("--file and --revision go with `datasets pin`, one dataset at a time")
    picked = {name: registry.entry(name) for name in args.names}
    if args.study:
        picked |= {e.name: e for e in registry.for_study(args.study)}
    if args.all:
        picked |= {e.name: e for e in registry.ENTRIES.values() if e.parse is not None}
    if not picked:
        raise ArgusError("Say what to fetch: names, --study KEY, or --all. `datasets list` shows them")
    return list(picked.values())


async def _fetch(rt: LabRuntime, args: argparse.Namespace) -> int:
    """One after the other. One that fails is reported and does not stop the next."""
    failed, data_dir = [], rt.settings.data_dir
    for e in _wanted(args):
        here = registry.on_machine(e, data_dir) is not None
        if e.parse is None:
            _say(f"{e.name}: made for every trial, nothing to fetch")
        elif not e.fetchable:
            _say(f"{e.name}: already here" if here else f"{e.name}: by hand. {registry.by_hand(e)}")
        elif (why := await _one(e, data_dir, here)) is not None:
            _say(f"{e.name}: failed. {why}")
            failed.append(e.name)
    if failed:
        _say(f"Not fetched: {', '.join(failed)}. The others are in place")
    return REFUSED if failed else OK


async def _one(e: registry.Entry, data_dir: str, here: bool) -> str | None:
    """Fetch or check one benchmark; why it failed, or None."""
    show = _progress(e.name) if sys.stderr.isatty() else None
    try:
        found = await asyncio.to_thread(registry.fetch, e.name, data_dir=data_dir, progress=show)
    except DatasetError as exc:
        return str(exc).removeprefix(f"{e.name}: ")
    except OSError as exc:
        return f"The file could not be written ({exc.strerror or type(exc).__name__})"
    if found.known is False:
        return registry.not_the_file(found)
    check = "matches the known checksum" if found.known else "no checksum is known for it yet"
    _say(f"{e.name}: {'already here' if here else 'done'}, {found.size:,} bytes, {found.sha256}, {check}")
    if found.known is None:
        _say(f'  Put this in the protocol: params.datasets.{e.name}.sha256 = "{found.sha256}"')
    return None


def _progress(name: str) -> registry.Progress:
    """A line for a person who waits; it is written over by the next one."""

    def show(done: int, total: int | None) -> None:
        of = f" of {total / 1e6:.1f}" if total else ""
        print(f"\r  {name}: {done / 1e6:.1f}{of} MB", end="\r", file=sys.stderr, flush=True)

    return show


def register(command: Callable[..., Any], which: Callable[..., Any]) -> None:
    """Add this part's commands (``cli.parser``)."""
    text = "List the benchmarks, download them, or compute the checksum of one."
    p = command("datasets", cmd_datasets, text, None)
    p.add_argument(
        "action",
        choices=("list", "fetch", "pin"),
        help="fetch: download from the sources; pin: one dataset, also from a file of yours",
    )
    p.add_argument("names", nargs="*", metavar="DATASET", help="names in the list")
    p.add_argument("--study", choices=sorted(STUDIES), metavar="KEY", help="fetch: every open one it can use")
    p.add_argument("--all", action="store_true", help="fetch: every open one; list: also what is left out")
    p.add_argument("--file", metavar="PATH", help="pin: a copy you downloaded; it is copied to the Lab")
    p.add_argument("--revision", metavar="R", help="pin: tag or commit hash (default: the one in the list)")
