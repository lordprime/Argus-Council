"""Which benchmark item each unit is.

Every stage draws from a place of its own in one seeded order of the stratum's items, so no item of
the pilot comes back in the confirmatory stage. Repeats of one stage use the same items with other
seeds: they show the spread between runs, not between items.

A stratum with several benchmarks mixes them by their sizes, or, where the protocol says how many
``items`` each one gives, in exactly those proportions: any ``sum(items)`` places in a row then hold
``items[d]`` items of benchmark ``d``.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from argus.research.datasets import Dataset, DatasetError, Item, SizeRule, canonical_json, load
from argus.research.datasets.registry import cached_path, entry
from argus.research.manifest import PILOT, Manifest
from argus.research.packs.base import Stage

PILOT_PLACES = 60  # the most units per world a pilot may have (manifest.StageUnits)
SMOKE_PLACES = 20
DEV_PLACES = PILOT_PLACES + SMOKE_PLACES

Picked = tuple[str, Item]  # the dataset's name and the item


@dataclass(frozen=True)
class Pool:
    """A stratum's items in the study's order."""

    order: tuple[Picked, ...]  # with ``items``: up to the first benchmark that runs out
    by_name: dict[tuple[str, str], Item]
    sizes: dict[str, int]


def data_dir() -> Path:
    from argus.core.config import get_settings

    return Path(get_settings().data_dir)


Wanted = tuple[str, str, str | None, str]  # name, revision, SHA-256, size rule


def _wanted(m: Manifest, name: str) -> Wanted:
    plan = (m.params.get("datasets") or {}).get(name) or {}
    sha256 = plan.get("sha256")
    rule = SizeRule.from_manifest(m, name)
    revision = plan.get("revision") or entry(name).revision or ""
    return name, revision, None if sha256 == PILOT else sha256, rule.model_dump_json()


def _stratum(m: Manifest, world: str, root: Path) -> Pool:
    mix = m.worlds[world].get("items")
    wanted = tuple(_wanted(m, name) for name in m.worlds[world]["datasets"])
    return _order(wanted, tuple(sorted(mix.items())) if mix else None, m.master_seed, world, str(root))


@lru_cache(maxsize=32)
def _usable(wanted: Wanted, root: str) -> Dataset:
    """A benchmark as the protocol pins it, held to its size rule."""
    name, revision, sha256, rule = wanted
    path = cached_path(name, revision, root)
    if (sha256 or entry(name).sha256) and not path.exists():
        # Never downloaded from here: this runs while a stage is being planned.
        raise DatasetError(f"{name} is not on this machine yet. Run: argus-lab datasets fetch {name}")
    return load(name, revision, sha256=sha256, path=path).apply(SizeRule.model_validate_json(rule))


@lru_cache(maxsize=16)
def _order(
    wanted: tuple[Wanted, ...], mix: tuple[tuple[str, int], ...] | None, seed: int, world: str, root: str
) -> Pool:
    datasets = [_usable(one, root) for one in wanted]

    def rank(*parts: str) -> str:
        return hashlib.sha256(canonical_json([seed, world, *parts]).encode()).hexdigest()

    def spread(some: Iterable[Dataset]) -> list[Picked]:
        """Each group spread evenly over the whole order: any run of places is a proportional sample."""
        groups: dict[tuple[str, str], list[Item]] = {}
        for dataset in some:
            for item in dataset.items:
                groups.setdefault((dataset.name, item.stratum), []).append(item)
        placed = []
        for (name, stratum), items in groups.items():
            items.sort(key=lambda i: rank("item", name, i.key))
            for k, item in enumerate(items):
                placed.append(((k + 0.5) / len(items), rank("tie", name, stratum), item.key, name, item))
        placed.sort(key=lambda p: p[:3])
        return [(name, item) for *_, name, item in placed]

    if mix is None:
        order = spread(datasets)
    else:
        own = {d.name: iter(spread([d])) for d in datasets}
        turns, order = pattern(dict(mix)), []
        while (one := next(own[turns[len(order) % len(turns)]], None)) is not None:
            order.append(one)
    everything = {(d.name, item.key): item for d in datasets for item in d.items}
    return Pool(tuple(order), everything, {d.name: len(d.items) for d in datasets})


def pattern(mix: dict[str, int]) -> list[str]:
    """One round of the mix, each benchmark spread evenly over it. Repeated without end, every stretch as
    long as the round holds the same numbers, wherever it starts. The order ``mix`` was written in makes
    no difference: the stored text of a protocol does not keep it."""
    return [name for _, name in sorted(((k + 0.5) / n, name) for name, n in mix.items() for k in range(n))]


def count(m: Manifest, stage: Stage, world: str) -> int:
    """How many units one round of the stage has in this world. A world with ``items`` never has more
    than they add up to, except while the instruments are tried out."""
    n = m.units.per_world if stage == "confirm" else int(getattr(m.stages, stage))
    mix = m.worlds[world].get("items")
    return min(n, sum(mix.values())) if mix and stage in ("scripted", "confirm", "replicate") else n


def places(m: Manifest, stage: Stage, world: str) -> range:
    """The places of a stage's units in the stratum's order."""
    n = count(m, stage, world)
    if stage == "scripted":
        return range(n)
    if stage == "pilot":
        return range(min(n, PILOT_PLACES))
    if stage == "smoke":
        if n > SMOKE_PLACES:
            raise DatasetError(f"The smoke stage has at most {SMOKE_PLACES} units per world")
        return range(PILOT_PLACES, PILOT_PLACES + n)
    end = DEV_PLACES + count(m, "confirm", world)
    return range(DEV_PLACES, end) if stage == "confirm" else range(end, end + n)


def named(m: Manifest, stage: Stage, world: str) -> list[str] | None:
    """The benchmark of each unit, as far as it follows from the protocol alone. None: it depends on how
    many items the files hold."""
    datasets, mix = m.worlds[world]["datasets"], m.worlds[world].get("items")
    if not mix and len(datasets) > 1 and stage != "scripted":
        return None
    # Without files nobody knows the proportions, so scripted units take turns.
    turns = pattern(mix or dict.fromkeys(datasets, 1))
    return [turns[i % len(turns)] for i in places(m, stage, world)]


def available(m: Manifest) -> dict[str, int | None]:
    """How many items of each benchmark this machine can use; None: it is not here, not pinned, or not the
    file the protocol names."""
    out: dict[str, int | None] = {}
    for name in m.params.get("datasets") or {}:
        try:
            out[name] = len(_usable(_wanted(m, name), str(data_dir())).items)
        except DatasetError:
            out[name] = None
    return out


def units(m: Manifest, stage: Stage, world: str) -> list[Picked]:
    pool = _stratum(m, world, data_dir())
    order, wanted = pool.order, places(m, stage, world)
    if wanted.stop <= len(order):
        return [order[i] for i in wanted]
    kept = f"{DEV_PLACES} are kept for the smoke and pilot stages, and no item is used by two stages"
    if mix := m.worlds[world].get("items"):
        turns = pattern(mix)
        needed = Counter(turns[i % len(turns)] for i in range(wanted.stop))
        name = next(n for n in mix if needed[n] > pool.sizes[n])
        why = f": {kept}" if stage in ("confirm", "replicate") else ""
        raise DatasetError(
            f"{name} has {pool.sizes[name]} usable items. With {mix[name]} of it in each round, the {stage} "
            f"stage of the {world} stratum needs {needed[name]}{why}"
        )
    if stage in ("confirm", "replicate"):
        raise DatasetError(
            f"The {world} stratum has {len(order)} items. The {stage} stage needs {wanted.stop}: {kept}"
        )
    raise DatasetError(
        f"The {world} stratum has {len(order)} items and the {stage} stage needs {wanted.stop}"
    )


def item(m: Manifest, params: dict[str, Any], world: str) -> Picked:
    """The item a trial's parameters name."""
    pool = _stratum(m, world, data_dir())
    return params["dataset"], pool.by_name[params["dataset"], params["item"]]
