"""``argus-lab`` with the scripted test pack registered, for tests that need a real process."""

from __future__ import annotations

import os

from argus.research import cli, seams
from tests.research import scripted_pack

if __name__ == "__main__":
    arm = os.environ.get("SCRIPTED_PACK_DOES", "ok")
    conditions = {"A": {"does": arm}, "B": {"does": arm}}
    changes = {
        "conditions": conditions,
        "stages": {"scripted": int(os.environ.get("SCRIPTED_PACK_UNITS", "3"))},
    }
    scripted_pack.install().default_manifest = lambda: scripted_pack.manifest_dict(**changes)  # type: ignore[method-assign]
    # As in lab_env: these tests are about the worker. test_checks.py is about what opens a stage.
    seams.required_checks = lambda pack, stage: []  # type: ignore[assignment]
    raise SystemExit(cli.main())
