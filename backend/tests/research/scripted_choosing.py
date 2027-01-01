"""Study 2's pack with a scripted choice of benchmarks, for testing the plan file by itself. The pack's
own hook has tests of its own (test_oversight_pack.py)."""

from __future__ import annotations

import copy
from typing import Any

from argus.research.datasets import DatasetError
from argus.research.manifest import Manifest
from argus.research.packs.base import Stage
from argus.research.packs.oversight_authority.pack import OversightAuthority

WORLDS = {
    "humaneval_plus": "executable",
    "mbpp_plus": "executable",
    "musique_ans": "grounded",
    "mmlu_pro": "no_witness",
}


class ScriptedBenchmarks(OversightAuthority):
    def with_datasets(self, data: dict[str, Any], chosen: dict[str, dict[str, Any]]) -> dict[str, Any]:
        out = copy.deepcopy(data)
        for name in chosen:
            if name not in WORLDS:
                raise DatasetError(f"{name} does not suit this study")
        used = {WORLDS[n] for n in chosen}
        out["worlds"] = {
            w: {**v, "datasets": [n for n in chosen if WORLDS[n] == w]}
            for w, v in out["worlds"].items()
            if w in used
        }
        plans = out["params"]["datasets"]
        out["params"]["datasets"] = {
            n: plans[n] | {k: v for k, v in options.items() if k != "items"} for n, options in chosen.items()
        }
        most = max(sum(o.get("items", 40) for n, o in chosen.items() if WORLDS[n] == w) for w in used)
        out["units"] = {"per_world": most}
        out["stages"] = {"scripted": most, "smoke": 5, "pilot": 20, "replicate": most}
        return out

    def dataset_plan(self, m: Manifest, stage: Stage) -> list[dict[str, Any]]:
        n = m.units.per_world if stage == "confirm" else getattr(m.stages, stage)
        out = []
        for world, params in m.worlds.items():
            names = params["datasets"]
            share = [n // len(names) + (i < n % len(names)) for i in range(len(names))]
            out += [{"name": name, "world": world, "units": k} for name, k in zip(names, share, strict=True)]
        return out

    def available(self, m: Manifest) -> dict[str, int | None]:
        return dict.fromkeys(m.params["datasets"])
