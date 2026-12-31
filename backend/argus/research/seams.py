"""The places where the queue and worker meet modules that are built in other tasks.

Each function calls the real one when it is there. The fallbacks refuse or report "not available";
none of them lets a confirmatory stage start.
"""

from __future__ import annotations

import importlib
import inspect
import os
import subprocess
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from typing import Any

from argus.research.manifest import Manifest, digest
from argus.research.packs.base import Raw, Score

EXECUTOR = "lab-worker"  # Run.executor of every run a worker starts


def module(name: str) -> ModuleType | None:
    """``argus.research.<name>``, or None while that part of the Lab is not installed."""
    full = f"argus.research.{name}"
    try:
        return importlib.import_module(full)
    except ModuleNotFoundError as exc:
        if exc.name == full:
            return None
        raise  # the module is there but something it needs is not: say so


@lru_cache(maxsize=4)
def _git(*args: str) -> str | None:
    try:
        out = subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=Path(__file__).parent,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip()


def code_commit() -> str:
    """The commit of the running code ("unknown" when nothing says)."""
    if (mod := module("provenance")) is not None:
        return str(mod.code_commit())
    return os.environ.get("ARGUS_COMMIT") or _git("rev-parse", "HEAD") or "unknown"


def tree_dirty() -> bool:
    if (mod := module("provenance")) is not None:
        return bool(mod.tree_dirty())
    return bool(_git("status", "--porcelain"))


def settings_hash(m: Manifest) -> str:
    if (mod := module("provenance")) is not None:
        return str(mod.settings_hash(m))
    return digest(m)


def required_checks(pack: Any, stage: str) -> list[str] | None:
    """The instrument checks ``stage`` needs; None when there is no checks module to ask."""
    if (mod := module("checks")) is not None:
        return list(mod.required_checks(pack, stage))
    return None


def prompt_sink(sessionmaker: Any) -> Any:
    """A fresh exposure log for one attempt; None when exposure capture is not installed."""
    if (mod := module("exposure")) is not None:
        return mod.PromptSink(sessionmaker)
    return None


async def score(pack: Any, raw: Raw, truth: Any, sandbox: Any) -> tuple[list[Score], dict[str, Any]]:
    """Ask the oracle about one stored output. It gets the text and the failure, never the arm.

    Also returns what scoring adds to the attempt's record (the outcome of hidden tests), without
    which the same output could not be scored again.
    """
    if (mod := module("scoring")) is not None:
        work = Raw(output=raw.output, failure=raw.failure, detail=dict(raw.detail))
        scores = await mod.score_attempt(pack, work, truth, sandbox=sandbox)
        return scores, {k: v for k, v in work.detail.items() if k not in raw.detail}
    return pack.score(Raw(output=raw.output, failure=raw.failure), truth), {}


def run_manager(*args: Any, **kwargs: Any) -> Any:
    """A ``RunManager`` that owns only the Lab's runs."""
    from argus.runtime.manager import RunManager

    if "executor" in inspect.signature(RunManager.__init__).parameters:
        kwargs["executor"] = EXECUTOR
    return RunManager(*args, **kwargs)


def concurrency(settings: Any) -> int:
    """``ARGUS_LAB_CONCURRENCY``: trials one worker runs at a time."""
    value = getattr(settings, "lab_concurrency", None) or os.environ.get("ARGUS_LAB_CONCURRENCY") or 1
    return max(1, int(value))
