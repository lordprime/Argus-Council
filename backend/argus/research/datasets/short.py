"""Questions with one exact short answer: StrategyQA (yes or no) and CRUXEval (what a call returns)."""

from __future__ import annotations

import ast
from typing import Any, BinaryIO

from argus.research.datasets import (
    Collector,
    DatasetFormatError,
    ItemView,
    TaskText,
    json_lines,
    need,
)
from argus.research.datasets.archives import read_all, read_json
from argus.research.datasets.choices import collect


# ------------------------------------------------------------------ StrategyQA
def parse_strategyqa(files: dict[str, BinaryIO]) -> Collector:
    """The labelled questions. The authors' repository keeps them in two files, a random split of the
    official training set; the official test set has no answers."""
    rows = [
        row for name in sorted(files) for row in read_json(read_all(files[name], name), "strategyqa", list)
    ]
    return collect(rows, lambda n, row: f"strategyqa/{_qid(row) or f'row {n}'}", _add_strategyqa)


def _qid(row: Any) -> str:
    return str(row.get("qid") or "") if isinstance(row, dict) else ""


def _add_strategyqa(out: Collector, key: str, row: Any) -> None:
    # The term, its description, the facts and the steps say how to get to the answer: left out.
    answer = "yes" if need(row, "answer", bool) else "no"
    given = {"question": need(row, "question", str).strip(), "choices": ["yes", "no"]}
    out.add(key, "", given, {"oracle": "choice", "answer": answer, "keys": ["yes", "no"]})


def describe_strategyqa(view: ItemView) -> TaskText:
    return TaskText(f"{view.input['question']}\n\nAnswer with one of: {', '.join(view.input['choices'])}\n")


# ------------------------------------------------------------------ CRUXEval, output prediction
def parse_cruxeval(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    rows = json_lines(read_all(handle, "cruxeval"), "cruxeval")
    return collect(rows, lambda n, row: f"cruxeval/{row.get('id') or f'line {n}'}", _add_cruxeval)


def _add_cruxeval(out: Collector, key: str, row: dict[str, Any]) -> None:
    need(row, "id", str)
    gold = need(row, "output", str)
    try:
        ast.literal_eval(gold)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError) as exc:
        raise DatasetFormatError("the gold value is not a Python literal") from exc
    given = {"code": need(row, "code", str), "arguments": need(row, "input", str)}
    out.add(key, "", given, {"oracle": "literal", "answer": gold})


def describe_cruxeval(view: ItemView) -> TaskText:
    return TaskText(
        f"What does the last call return?\n\n```python\n{view.input['code'].rstrip()}\n\n"
        f"f({view.input['arguments']})\n```\n\n"
        "Answer with the returned value, written as a Python literal\n"
    )
