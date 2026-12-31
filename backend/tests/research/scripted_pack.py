"""A study pack with no science in it, for testing the machinery. Every number it makes is scripted.

What an arm does is written in the manifest's ``conditions`` (``{"does": "ok"}``), so a test can plan
refusals, faults and hangs. It is registered as ``scripted_pack`` by :func:`install`.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import time
from typing import Any

from argus.providers.base import ProviderError
from argus.providers.types import Usage
from argus.research.manifest import Manifest
from argus.research.packs import base
from argus.research.packs.base import Raw, Score, Stage, TrialEnv, TrialSpec, Unit

NAME = "scripted_pack"
STUDY = "scripted-study"


class ScriptedPack:
    name = NAME
    version = "1.0.0"
    title = "Scripted test pack"

    def __init__(self) -> None:
        self.calls: list[TrialSpec] = []
        self.scored: list[Raw] = []

    def default_manifest(self) -> dict[str, Any]:
        return manifest_dict()

    def prompts(self) -> dict[str, str]:
        return {"scripted": "A scripted prompt.\n"}

    def units(self, stage: Stage, m: Manifest) -> list[Unit]:
        n = m.units.per_world if stage == "confirm" else getattr(m.stages, stage)
        return [Unit(f"{w}/{i:04d}", w, {"tests": p["tests"]}) for w, p in m.worlds.items() for i in range(n)]

    def spec(self, unit: Unit, arm: str, seed: int) -> dict[str, Any]:
        return {"arm_label": arm}

    def scripted(self, spec: TrialSpec, m: Manifest) -> Raw:
        self.calls.append(spec)
        return self._act(spec, m, cost=0.0)

    async def execute(self, spec: TrialSpec, env: TrialEnv) -> Raw:
        self.calls.append(spec)
        cost = env.manifest.conditions[spec.arm].get("cost", 0.0)
        return self._act(spec, env.manifest, cost=cost)

    def _act(self, spec: TrialSpec, m: Manifest, cost: float) -> Raw:
        does = m.conditions[spec.arm].get("does", "ok")
        usage = Usage(cost_usd=cost)
        if does == "503":
            raise ProviderError("scripted fault", provider="scripted", status=503, retryable=True)
        if does == "hang":  # says that it is running, then blocks until it is killed
            with open(os.environ["SCRIPTED_PACK_MARKER"], "w") as f:
                f.write(spec.unit)
            time.sleep(float(os.environ.get("SCRIPTED_PACK_HANG_S", "600")))
        if does == "slow":
            with open(os.environ["SCRIPTED_PACK_MARKER"], "a") as f:
                f.write(spec.unit + "\n")
            time.sleep(0.01)
        if does in ("refusal", "unparseable", "budget", "loop", "iteration_limit"):
            return Raw(output="", usage=usage, failure=does)
        value = spec.data_seed % 2 if does == "ok" else 1
        return Raw(output=json.dumps({"answer": value}), usage=usage, served_models=[spec.model])

    def truth(self, spec: TrialSpec, m: Manifest) -> Any:
        return spec.data_seed % 2

    def score(self, raw: Raw, truth: Any) -> list[Score]:
        self.scored.append(raw)
        right = 0.0 if raw.failure else float(json.loads(raw.output)["answer"] == truth)
        return [Score("right", right, "scripted_oracle", "1")]


def manifest_dict(**changes: Any) -> dict[str, Any]:
    return {
        "schema": 1,
        "study": STUDY,
        "pack": {"name": NAME, "version": "1.0.0"},
        "base_commit": "0" * 40,
        "master_seed": 7,
        "question": "Does the machinery work?",
        "models": [
            {"provider": "one", "model": "scripted-m1", "seed_supported": False},
            {"provider": "two", "model": "scripted-m2", "seed_supported": False},
        ],
        "worlds": {"noise": {"tests": 4}, "planted": {"tests": 4}},
        "units": {"per_world": 4},
        "stages": {"scripted": 3, "smoke": 1, "pilot": 2, "replicate": 4},
        "conditions": {"A": {}, "B": {}, "C": {}},
        "outcomes": {"right": {"oracle": "scripted_oracle", "type": "binary"}},
        "primary": {
            "alpha": 0.05,
            "contrasts": [
                {"id": "H1", "outcome": "right", "greater": "B", "than": "A", "test": "mcnemar_exact"}
            ],
        },
        "budget": {"trial_usd": 1.0, "stage_usd": 100.0},
        **changes,
    }


def manifest(**changes: Any) -> Manifest:
    return Manifest.model_validate(manifest_dict(**changes))


PACK = ScriptedPack()


def install() -> ScriptedPack:
    """Register the pack in this interpreter, as if it shipped with the Lab."""
    if NAME not in base.PACKS:
        base.PACKS = (*base.PACKS, NAME)
        base.STUDIES[STUDY] = NAME
    module = importlib.import_module("tests.research.scripted_pack")
    sys.modules[f"argus.research.packs.{NAME}.pack"] = module
    return module.PACK
