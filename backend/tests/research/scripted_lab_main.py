"""``argus-lab`` with the scripted test pack registered, for tests that need a real process."""

from __future__ import annotations

import os

from argus.research import cli
from tests.research import scripted_pack

if __name__ == "__main__":
    arm = os.environ.get("SCRIPTED_PACK_DOES", "ok")
    conditions = {"A": {"does": arm}, "B": {"does": arm}}
    changes = {
        "conditions": conditions,
        "stages": {"scripted": int(os.environ.get("SCRIPTED_PACK_UNITS", "3"))},
    }
    scripted_pack.install().default_manifest = lambda: scripted_pack.manifest_dict(**changes)  # type: ignore[method-assign]
    raise SystemExit(cli.main())
