"""Golden traces: a run's event log with everything that changes from run to run taken out.

Pure standard library on purpose, so the Lab's own checks can use the same function.
"""

from __future__ import annotations

import json
import re
from typing import Any

# Envelope fields that name or date an event. Order is the list itself.
_ENVELOPE = frozenset({"id", "run_id", "council_id", "seq", "ts", "causation_id", "v"})
# Payload fields that hold a clock reading or a hash. ``ledger_id`` is a database counter.
_VOLATILE = frozenset(
    {
        "ts",
        "timestamp",
        "created_at",
        "started_at",
        "finished_at",
        "expires_at",
        "retrieved_at",
        "latency_ms",
        "duration_ms",
        "elapsed_ms",
        "hash",
        "prev_hash",
        "sha256",
        "ledger_id",
    }
)
_ID = re.compile(
    r"(?<![0-9A-Za-z])(?:"
    r"(?P<uuid>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"|(?P<prefix>[a-z]{2,12})_[0-9a-f]{8,32}"  # evt_, th_, clm_, msg_, task_, res_<run>_<step> ...
    r")(?![0-9A-Za-z])"
)
_SHA256 = re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{64}(?![0-9A-Za-z])")
_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)?")


class _Names:
    """Random ids -> ``<clm:1>``, ``<clm:2>``, numbered per kind by first appearance."""

    def __init__(self) -> None:
        self.known: dict[str, str] = {}
        self.count: dict[str, int] = {}

    def _one(self, m: re.Match[str]) -> str:
        raw = m.group(0)
        if raw not in self.known:
            kind = m.group("prefix") or "id"
            self.count[kind] = self.count.get(kind, 0) + 1
            self.known[raw] = f"<{kind}:{self.count[kind]}>"
        return self.known[raw]

    def text(self, value: str) -> str:
        return _TIME.sub("<time>", _ID.sub(self._one, _SHA256.sub("<sha256>", value)))


def _dropped(key: str, parent: str) -> bool:
    # ``runtime_s`` is a clock reading under ``used`` and a setting under ``limits``.
    return key in _VOLATILE or key.endswith("_sha256") or (key == "runtime_s" and parent == "used")


def _clean(value: Any, names: _Names, parent: str = "") -> Any:
    if isinstance(value, str):
        return names.text(value)
    if isinstance(value, list):
        return [_clean(v, names, parent) for v in value]
    if not isinstance(value, dict):
        return value
    # Databases may reorder an object's keys, so number ids in a fixed order: plain keys by name,
    # then keys that are ids themselves, those already seen first and the rest by what they hold.
    plain = sorted(k for k in value if not _ID.search(k) and not _dropped(k, parent))
    ids = [k for k in value if _ID.search(k)]
    ids.sort(
        key=lambda k: (
            _ID.search(k).group(0) not in names.known,  # type: ignore[union-attr]
            names.text(k) if _ID.search(k).group(0) in names.known else "",  # type: ignore[union-attr]
            json.dumps(_clean(value[k], _Names(), k), sort_keys=True, default=str),
        )
    )
    return {names.text(k): _clean(value[k], names, k) for k in [*plain, *ids]}


def normalise(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``events`` without ids, times, hashes and latency; order, type and content stay.

    An id that also appears inside content (a claim id in an answer, say) becomes a placeholder
    that is the same wherever that id occurs, so who refers to what is still compared.
    """
    names = _Names()
    return [_clean({k: v for k, v in e.items() if k not in _ENVELOPE}, names) for e in events]


def first_difference(got: list[dict[str, Any]], want: list[dict[str, Any]]) -> str:
    """Where two normalised traces part, in one readable line; empty when they are equal."""
    for i, (a, b) in enumerate(zip(got, want, strict=False)):
        if a != b:
            return (
                f"event {i}:\n  got  {json.dumps(a, sort_keys=True)}\n  want {json.dumps(b, sort_keys=True)}"
            )
    if len(got) != len(want):
        longer, side = (got, "extra") if len(got) > len(want) else (want, "missing")
        return f"{abs(len(got) - len(want))} {side} event(s) from {min(len(got), len(want))}: {longer[min(len(got), len(want))]['type']}"
    return ""
