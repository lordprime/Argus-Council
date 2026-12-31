"""Which benchmark item each unit is.

Every stage draws from a place of its own in one seeded order of the stratum's items, so no item of
the pilot comes back in the confirmatory stage. Repeats of one stage use the same items with other
seeds: they show the spread between runs, not between items.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from argus.research.datasets import DatasetError, Item, SizeRule, canonical_json, load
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

    order: tuple[Picked, ...]
    by_name: dict[tuple[str, str], Item]


def data_dir() -> Path:
    from argus.core.config import get_settings

    return Path(get_settings().data_dir)


def _stratum(m: Manifest, world: str, root: Path) -> Pool:
    plans = m.params.get("datasets") or {}
    wanted = []
    for name in m.worlds[world]["datasets"]:
        plan = plans.get(name) or {}
        sha256 = plan.get("sha256")
        rule = SizeRule.from_manifest(m, name)
        revision = plan.get("revision") or entry(name).revision or ""
        wanted.append((name, revision, None if sha256 == PILOT else sha256, rule.model_dump_json()))
    return _order(tuple(wanted), m.master_seed, world, str(root))


@lru_cache(maxsize=8)
def _order(wanted: tuple[tuple[str, str, str | None, str], ...], seed: int, world: str, root: str) -> Pool:
    groups: dict[tuple[str, str], list[Item]] = {}
    for name, revision, sha256, rule in wanted:
        path = cached_path(name, revision, root)
        if (sha256 or entry(name).sha256) and not path.exists():
            # Never downloaded from here: this runs while a stage is being planned.
            raise DatasetError(f"{name} is not on this machine yet. Run: argus-lab datasets pin {name}")
        dataset = load(name, revision, sha256=sha256, path=path)
        for item in dataset.apply(SizeRule.model_validate_json(rule)).items:
            groups.setdefault((name, item.stratum), []).append(item)

    def rank(*parts: str) -> str:
        return hashlib.sha256(canonical_json([seed, world, *parts]).encode()).hexdigest()

    # Each group spread evenly over the whole order: any run of places is a proportional sample.
    placed = []
    for (name, stratum), items in groups.items():
        items.sort(key=lambda i: rank("item", name, i.key))
        for k, item in enumerate(items):
            placed.append(((k + 0.5) / len(items), rank("tie", name, stratum), item.key, name, item))
    placed.sort(key=lambda p: p[:3])
    order = tuple((name, item) for *_, name, item in placed)
    return Pool(order, {(name, item.key): item for name, item in order})


def _places(m: Manifest, stage: Stage, total: int, world: str) -> range:
    """The places of a stage's units in the stratum's order."""
    if stage == "pilot":
        return range(min(m.stages.pilot, PILOT_PLACES))
    if stage == "smoke":
        if m.stages.smoke > SMOKE_PLACES:
            raise DatasetError(f"The smoke stage has at most {SMOKE_PLACES} units per world")
        return range(PILOT_PLACES, PILOT_PLACES + m.stages.smoke)
    confirm = range(DEV_PLACES, DEV_PLACES + m.units.per_world)
    if stage == "confirm":
        needed, places = confirm.stop, confirm
    else:
        needed = confirm.stop + m.stages.replicate
        places = range(confirm.stop, needed)
    if needed > total:
        raise DatasetError(
            f"The {world} stratum has {total} items. The {stage} stage needs {needed}: {DEV_PLACES} are kept "
            "for the smoke and pilot stages, and no item is used by two stages"
        )
    return places


def units(m: Manifest, stage: Stage, world: str) -> list[Picked]:
    order = _stratum(m, world, data_dir()).order
    places = _places(m, stage, len(order), world)
    if places.stop > len(order):
        raise DatasetError(
            f"The {world} stratum has {len(order)} items and the {stage} stage needs {places.stop}"
        )
    return [order[i] for i in places]


def item(m: Manifest, params: dict[str, Any], world: str) -> Picked:
    """The item a trial's parameters name."""
    pool = _stratum(m, world, data_dir())
    return params["dataset"], pool.by_name[params["dataset"], params["item"]]
