"""Random choices that follow from a seed. SHA-256 rather than ``random.Random``: the same seed must
give the same choice under any Python version, years after the run was recorded."""

from __future__ import annotations

import hashlib


def derived_seed(seed: int, *parts: str) -> int:
    """A 63-bit seed of its own for one named part of a seeded run."""
    text = "\x1f".join((str(seed), *parts))
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big") >> 1


def seeded_index(seed: int, what: str, n: int) -> int:
    """The position chosen out of ``n`` for the choice called ``what``."""
    return derived_seed(seed, what) % n
