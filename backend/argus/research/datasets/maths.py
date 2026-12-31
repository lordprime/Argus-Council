"""Word problems with one number as the answer: GSM8K, SVAMP and GSM-Hard. The worked solutions the
sources give are dropped."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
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
from argus.research.datasets.choices import collect, numbered

DECIMALS = 4  # the longest a gold value may be: nobody can be expected to hand in 10.6666666667


def exact(value: str | int | float) -> str:
    """A gold value as plain digits. What a computer's rounding left behind is taken off again
    (3244047.0999999996); a value that has no short exact form is refused."""
    try:
        given = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation as exc:
        raise DatasetFormatError("the gold value is not a number") from exc
    if not given.is_finite():
        raise DatasetFormatError("the gold value is not a number")
    short = round(given, DECIMALS)
    if abs(given - short) > Decimal("1e-9") * max(Decimal(1), abs(given)):
        raise DatasetFormatError(
            f"the gold value has more than {DECIMALS} decimals, so no answer can equal it exactly"
        )
    return format(short.normalize() + 0, "f")


def add_number(out: Collector, key: str, stratum: str, question: str, gold: str | int | float) -> None:
    if not question.strip():
        raise DatasetFormatError("the question is empty")
    out.add(key, stratum, {"question": question.strip()}, {"oracle": "number", "answer": exact(gold)})


def describe(view: ItemView) -> TaskText:
    return TaskText(f"{view.input['question']}\n")


def parse_gsm8k(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    return collect(json_lines(read_all(handle, "gsm8k"), "gsm8k"), numbered("gsm8k"), _add_gsm8k)


def _add_gsm8k(out: Collector, key: str, row: dict[str, Any]) -> None:
    _, mark, gold = need(row, "answer", str).rpartition("####")
    if not mark:
        raise DatasetFormatError("the solution has no final answer")
    add_number(out, key, "", need(row, "question", str), gold)


# The source has one row with the misspelt name.
_TYPES = {"Common-Divison": "Common-Division"}


def parse_svamp(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    rows = read_json(read_all(handle, "svamp"), "svamp", list)
    return collect(rows, lambda n, row: f"svamp/{_id(row) or f'row {n}'}", _add_svamp)


def _id(row: Any) -> str:
    return str(row.get("ID") or "") if isinstance(row, dict) else ""


def _add_svamp(out: Collector, key: str, row: Any) -> None:
    body = need(row, "Body", str).strip()
    if body and body[-1] not in ".?!,":  # the source leaves the full stop out
        body += "."
    kind = need(row, "Type", str)
    question = f"{body} {need(row, 'Question', str).strip()}"
    add_number(out, key, _TYPES.get(kind, kind), question, need(row, "Answer", (int, float)))


def parse_gsm_hard(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    return collect(json_lines(read_all(handle, "gsm_hard"), "gsm_hard"), numbered("gsm_hard"), _add_hard)


def _add_hard(out: Collector, key: str, row: dict[str, Any]) -> None:
    add_number(out, key, "", need(row, "input", str), need(row, "target", (int, float)))
