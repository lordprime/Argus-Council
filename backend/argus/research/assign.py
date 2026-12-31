"""From a protocol to its trial list: fixed seeds, and an order that hides nothing.

The list depends on the manifest, the stage and the repeat alone. Every choice comes from SHA-256 of
the master seed and a name, never from ``random`` or ``hash()``, so any interpreter on any machine
gives the same list, byte for byte (check C12).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import asdict
from itertools import product
from typing import Any

from argus.research.manifest import Manifest
from argus.research.packs.base import (
    SCRIPTED_MODEL,
    SCRIPTED_PROVIDER,
    STAGE_CLASS,
    STAGES,
    DataClass,
    Stage,
    StudyPack,
    TrialSpec,
    load_pack,
)

# The providers the database takes for scripted ones (tables.SCRIPTED_PROVIDERS).
_NO_MODEL = (SCRIPTED_PROVIDER, "mock")


def derive_seed(master: int, *parts: str) -> int:
    """A 63-bit seed (it fits a signed BIGINT) for the thing ``parts`` names."""
    # JSON keeps the parts apart: ("a", "bc") and ("ab", "c") are different names.
    text = json.dumps([str(master), *parts], ensure_ascii=False, separators=(",", ":"))
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big") >> 1


def unit_key(stage: Stage, repeat: int, unit_id: str) -> str:
    """The full name of a unit. It holds the stage and repeat, so two of them never share a unit."""
    return f"{stage}/r{repeat}/{unit_id}"


def data_class(stage: Stage, provider: str) -> DataClass:
    """What a trial's data may be used for, from the provider in use. Nobody passes this in."""
    scripted = provider in _NO_MODEL
    if scripted != (stage == "scripted"):
        raise ValueError(
            f"provider {provider!r} is scripted and can only run in the scripted stage, not {stage!r}"
            if scripted
            else f"the scripted stage runs without a model, not with provider {provider!r}"
        )
    return STAGE_CLASS[stage]


def units_per_world(m: Manifest, stage: Stage) -> int:
    """How many units of each world the protocol plans for ``stage``."""
    return m.units.per_world if stage == "confirm" else int(getattr(m.stages, stage))


def with_units(m: Manifest, stage: Stage, units: int | None) -> Manifest:
    """``m`` with another number of units per world for ``stage``, held to the manifest's own limits."""
    if units is None or units == units_per_world(m, stage):
        return m
    data = m.model_dump(mode="json", by_alias=True)
    if stage == "confirm":
        data["units"]["per_world"] = units
    else:
        data["stages"][stage] = units
    return Manifest.model_validate(data)


def _models(m: Manifest, stage: Stage) -> list[tuple[str, str]]:
    if stage == "scripted":
        return [(SCRIPTED_PROVIDER, SCRIPTED_MODEL)]
    models = [(p.provider, p.model) for p in m.models]
    if len(set(models)) != len(models):
        raise ValueError("the protocol lists the same model twice")
    return models


def expand(
    m: Manifest,
    stage: Stage,
    repeat: int = 0,
    units: int | None = None,
    *,
    pack: StudyPack | None = None,
) -> list[TrialSpec]:
    """Every trial of one stage and repeat, in the order they run.

    ``units`` replaces the protocol's number of units per world. The order is shuffled in blocks: one
    unit at a time, all its arms, models and replicates mixed. A provider that drifts during the
    stage then changes every arm and model alike, and no arm is systematically early.
    """
    if stage not in STAGES:
        raise ValueError(f"unknown stage {stage!r}")
    if repeat < 0:
        raise ValueError("a repeat is numbered from 0")
    m = with_units(m, stage, units)
    pack = pack or load_pack(m.pack.name)
    models = _models(m, stage)
    classes = {provider: data_class(stage, provider) for provider, _ in models}
    planned = [(unit_key(stage, repeat, u.id), u) for u in pack.units(stage, m)]
    if len({key for key, _ in planned}) != len(planned):
        raise ValueError(f"pack {m.pack.name!r} gave the same unit id twice for the {stage} stage")

    subset = m.replicates.variance_subset if stage == "confirm" else None
    seen: dict[str, int] = {}  # world -> its units so far
    applies = getattr(pack, "applies", None)  # packs.base.PackHooks
    cells: list[tuple[tuple[int, str, int], dict[str, Any]]] = []
    for key, unit in planned:
        place = seen.get(unit.world, 0)
        seen[unit.world] = place + 1
        times = m.replicates.default
        if subset is not None and place < subset.units:
            times = max(times, subset.times)
        unit_rank = derive_seed(m.master_seed, "order", key)
        data_seed = derive_seed(m.master_seed, "data", key)
        for arm, (provider, model), replicate in product(m.conditions, models, range(times)):
            if applies is not None and not applies(unit, arm):
                continue
            name = (key, arm, f"{provider}/{model}", str(replicate))
            seed = derive_seed(m.master_seed, "trial", *name)
            fields = {
                "study": m.study,
                "stage": stage,
                "repeat": repeat,
                "unit": key,
                "world": unit.world,
                "arm": arm,
                "provider": provider,
                "model": model,
                "replicate": replicate,
                "seed": seed,
                "data_seed": data_seed,
                "data_class": classes[provider],
                "params": {**unit.params, **pack.spec(unit, arm, seed)},
            }
            cells.append(((unit_rank, key, derive_seed(m.master_seed, "order", *name)), fields))
    cells.sort(key=lambda c: c[0])
    return [TrialSpec(order_index=i, **fields) for i, (_, fields) in enumerate(cells)]


def canonical_trials(trials: Iterable[TrialSpec]) -> bytes:
    """The one text a trial list has, for comparing two of them byte for byte."""
    rows = [asdict(t) for t in trials]
    return json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
