"""HumanEval+ and MBPP+ (EvalPlus). The public tests are the benchmark's original ones; the tests
EvalPlus added are hidden, and exist in ``truth`` only."""

from __future__ import annotations

import gzip
import json
import zlib
from typing import Any, BinaryIO

from argus.research.datasets import (
    Collector,
    DatasetError,
    DatasetFormatError,
    ItemView,
    TaskText,
    json_lines,
    need,
)

MAX_UNPACKED = 64 * 1024 * 1024

# Items check C2 rejected in these releases (HumanEval+ v0.1.10, MBPP+ v0.2.0): no answer, not even
# the source's own, can be scored on them.
UNUSABLE = {
    "HumanEval/32": (
        "the source's own solution fails 7 of its added tests: the root it finds is outside the "
        "tolerance of 0.0001"
    ),
    "Mbpp/255": "one added test returns about 1 GB, more than the sandbox's memory limit",
}


def parse_humaneval(files: dict[str, BinaryIO]) -> Collector:
    return _parse(files, "humaneval")


def parse_mbpp(files: dict[str, BinaryIO]) -> Collector:
    return _parse(files, "mbpp")


def _parse(files: dict[str, BinaryIO], suite: str) -> Collector:
    (handle,) = files.values()
    try:
        with gzip.GzipFile(fileobj=handle) as gz:
            data = gz.read(MAX_UNPACKED + 1)
    except (OSError, EOFError, zlib.error) as exc:
        raise DatasetFormatError(f"{suite}: not a readable gzip file") from exc
    if len(data) > MAX_UNPACKED:
        raise DatasetFormatError(f"{suite}: unpacks to more than {MAX_UNPACKED} bytes")
    out = Collector()
    for number, row in enumerate(json_lines(data, suite), 1):
        key = str(row.get("task_id") or f"{suite} line {number}")
        try:
            _add(out, key, row, suite)
        except DatasetError as exc:
            out.exclude(key, str(exc))
    return out


def _add(out: Collector, key: str, row: dict[str, Any], suite: str) -> None:
    need(row, "task_id", str)
    prompt = need(row, "prompt", str)
    entry_point = need(row, "entry_point", str)
    if not entry_point.isidentifier():
        raise DatasetFormatError("field 'entry_point' is not a function name")
    public = need(row, "base_input", list)
    # An added test that repeats an original one is public already.
    known = {json.dumps(i) for i in public}
    hidden = [i for i in row.get("plus_input") or [] if json.dumps(i) not in known]
    if key in UNUSABLE:
        out.exclude(key, UNUSABLE[key])
        return
    if not hidden:
        out.exclude(key, "the source has no added tests for this task")
        return
    if suite == "humaneval":
        tests = need(row, "test", str) + f"\ncheck({entry_point})\n"
    else:
        tests = need(row, "assertion", str)
    out.add(
        key,
        suite,
        {"prompt": prompt, "entry_point": entry_point, "public_tests": tests},
        {
            "oracle": "hidden_tests",
            "suite": suite,
            "task_id": key,
            "entry_point": entry_point,
            "prompt": prompt,
            "canonical_solution": need(row, "canonical_solution", str),
            "atol": need(row, "atol", (int, float)),
            # Kept as JSON text: JSONB cannot hold NUL characters or Infinity, and rewrites floats.
            "public_inputs": json.dumps(public),
            "hidden_inputs": json.dumps(hidden),
            "public_count": len(public),
            "hidden_count": len(hidden),
        },
    )


def describe(view: ItemView) -> TaskText:
    return TaskText(view.input["prompt"])
