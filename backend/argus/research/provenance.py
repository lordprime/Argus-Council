"""Which code produced a number: commit, image, dependencies, and the settings of a trial.

A container has no git checkout, so its build writes the commit to a file next to ``uv.lock``
(backend/Dockerfile). Code with local changes never goes by its commit alone: ``code_commit`` says
``<commit>-dirty``, so a check or trial run on it can never count for the commit itself.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from functools import lru_cache
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from argus.research.manifest import Manifest

UNKNOWN = "unknown"
DIRTY = "-dirty"
_PACKAGE = Path(__file__).resolve().parents[1]  # argus/
_BAKED = Path("/app")  # COMMIT and uv.lock in the image


def _git(*args: str) -> str | None:
    """The output of a git command in this checkout; None outside of one."""
    # A git hook sets GIT_DIR and friends for its own repository.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        out = subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=_PACKAGE,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.rstrip()


def _tracked() -> bool:
    """Whether this very package is part of the checkout, not a copy installed somewhere below one."""
    return bool(_git("ls-files", "--", "__init__.py"))


@lru_cache(maxsize=1)
def _head() -> str | None:
    """HEAD when first asked. The code in memory is from then, whatever is checked out later."""
    return _git("rev-parse", "HEAD") if _tracked() else None


def _given() -> str | None:
    """The commit this code was built from, as the operator or the image says."""
    if given := os.environ.get("ARGUS_COMMIT", "").strip():
        return given
    try:
        return (_BAKED / "COMMIT").read_text().strip() or None
    except OSError:
        return None


def dirty_files() -> list[str]:
    """What differs from the commit: changed and unknown files, or a checkout that moved on."""
    if (head := _head()) is None:
        return []
    now = _git("rev-parse", "HEAD")
    moved = [] if now == head else [f"HEAD moved from {head[:12]} to {str(now)[:12]} since the start"]
    status = _git("status", "--porcelain", "--untracked-files=normal")
    if status is None:
        return [*moved, "git status failed"]
    return moved + [line[3:] for line in status.splitlines()]


def tree_dirty() -> bool:
    return bool(dirty_files()) or (_given() or "").endswith(DIRTY)


def code_commit() -> str:
    """The commit of the running code, with ``-dirty`` when files differ from it, or "unknown"."""
    commit = (_given() or _head() or UNKNOWN).removesuffix(DIRTY)
    return commit + DIRTY if commit != UNKNOWN and tree_dirty() else commit


def image_digest() -> str | None:
    """The digest of the container image. An image cannot know its own: the deployment passes it."""
    return os.environ.get("ARGUS_IMAGE_DIGEST", "").strip() or None


def deps_hash() -> str:
    """SHA-256 of ``uv.lock``, which pins every dependency by hash. Without the file, of the names
    and versions actually installed."""
    for path in (_PACKAGE.parent / "uv.lock", _BAKED / "uv.lock"):
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            continue
    installed = sorted({f"{d.name.lower()}=={d.version}" for d in metadata.distributions() if d.name})
    return hashlib.sha256("\n".join(installed).encode()).hexdigest()


# What a trial does follows from these. The rest of a manifest says how many trials there are, which
# seeds they get and how they are analysed; changing it does not make a check of the instrument stale.
_BEHAVIOUR = ("pack", "models", "worlds", "conditions", "clean_room", "prompts", "params")


def settings_hash(m: Manifest) -> str:
    """Identifies the settings an instrument check ran with. The profile that ``clean_room`` names is
    code, so the commit stored beside this hash covers it."""
    data = m.model_dump(mode="json", by_alias=True)
    settings = {name: data[name] for name in _BEHAVIOUR}
    settings["trial_usd"] = data["budget"]["trial_usd"]  # a trial that reaches it stops and fails
    text = json.dumps(settings, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()
