"""``argus-lab``: correlations between recorded measures."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def register(command: Callable[..., Any], which: Callable[..., Any]) -> None:
    """Add this part's commands (``cli.parser``)."""
