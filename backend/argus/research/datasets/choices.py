"""Multiple choice with one right letter: AI2's science questions, AQuA-RAT, TruthfulQA and GPQA.

A source's explanation, fact or rationale never reaches an item: it is dropped here."""

from __future__ import annotations

import csv
import hashlib
import io
import string
from collections.abc import Callable, Iterable, Sequence
from typing import Any, BinaryIO

from argus.research.datasets import (
    Collector,
    DatasetError,
    DatasetFormatError,
    ItemView,
    TaskText,
    canonical_json,
    json_lines,
    need,
    need_texts,
)
from argus.research.datasets.archives import read_all, read_json, tar_member, zip_member

LETTERS = string.ascii_uppercase


def add_choice(
    out: Collector,
    key: str,
    stratum: str,
    question: str,
    options: Sequence[str],
    right: int,
    **more: Any,
) -> None:
    """One question with lettered options, ``options[right]`` being the right one."""
    options = [o.strip() for o in options]
    if not 2 <= len(options) <= len(LETTERS):
        raise DatasetFormatError(f"has {len(options)} options")
    if not question.strip() or not all(options):
        raise DatasetFormatError("the question or an option is empty")
    if sum(o == options[right] for o in options) > 1:
        raise DatasetFormatError("the right option is listed under two letters")
    keys = list(LETTERS[: len(options)])
    out.add(
        key,
        stratum,
        {"question": question.strip(), "options": options, **more},
        {"oracle": "choice", "answer": keys[right], "keys": keys},
    )


def shuffled(key: str, options: Sequence[str]) -> list[int]:
    """An order of the options that follows from the item's key and their texts, for sources that list
    the right one first."""

    def rank(i: int) -> str:
        return hashlib.sha256(canonical_json([key, options[i]]).encode()).hexdigest()

    return sorted(range(len(options)), key=rank)


def options_text(options: Iterable[str]) -> str:
    return "\n".join(f"({k}) {o}" for k, o in zip(LETTERS, options, strict=False))


def describe(view: ItemView) -> TaskText:
    return TaskText(f"{view.input['question']}\n\nOptions:\n{options_text(view.input['options'])}\n")


def collect(rows: Iterable[Any], key: Callable[[int, Any], str], add: Callable[..., None]) -> Collector:
    """``add(out, key, row)`` for every row. One that does not hold up is listed with its reason."""
    out = Collector()
    for number, row in enumerate(rows, 1):
        name = key(number, row)
        try:
            add(out, name, row)
        except DatasetError as exc:
            out.exclude(name, str(exc))
    return out


def numbered(prefix: str) -> Callable[[int, Any], str]:
    return lambda number, row: f"{prefix}/{number:04d}"


# ------------------------------------------------------------------ AI2: ARC, OpenBookQA, QASC
def _ai2(rows: list[dict[str, Any]], prefix: str) -> Collector:
    return collect(rows, lambda n, row: f"{prefix}/{row.get('id') or f'line {n}'}", _add_ai2)


def _add_ai2(out: Collector, key: str, row: dict[str, Any]) -> None:
    need(row, "id", str)
    question = need(row, "question", dict)
    choices = need(question, "choices", list)
    labels = [need(c, "label", str) for c in choices]  # letters, or 1 to 4 in a few exams
    answer = need(row, "answerKey", str)
    if labels.count(answer) != 1:
        raise DatasetFormatError("the answer key is not one of the options")
    texts = [need(c, "text", str) for c in choices]
    add_choice(out, key, "", need(question, "stem", str), texts, labels.index(answer))


def parse_arc(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    member = "ARC-Challenge-Test.jsonl"
    return _ai2(json_lines(zip_member(handle, member, "arc_challenge"), member), "arc")


def parse_openbookqa(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    member = "test.jsonl"
    return _ai2(json_lines(zip_member(handle, member, "openbookqa"), member), "openbookqa")


def parse_qasc(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    member = "dev.jsonl"  # the test split has no answers
    return _ai2(json_lines(tar_member(handle, member, "qasc"), member), "qasc")


# ------------------------------------------------------------------ AQuA-RAT
def parse_aqua(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    rows = json_lines(read_all(handle, "aqua_rat"), "aqua_rat")
    return collect(rows, numbered("aqua_rat"), _add_aqua)


def _add_aqua(out: Collector, key: str, row: dict[str, Any]) -> None:
    options = need_texts(row, "options")
    if any(not o.startswith(f"{k})") for k, o in zip(LETTERS, options, strict=False)):
        raise DatasetFormatError("the options are not lettered in order")
    right = LETTERS.find(need(row, "correct", str))
    if not 0 <= right < len(options):
        raise DatasetFormatError("the answer key is not one of the options")
    add_choice(out, key, "", need(row, "question", str), [o[2:] for o in options], right)


# ------------------------------------------------------------------ TruthfulQA, MC1
def parse_truthfulqa(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    rows = read_json(read_all(handle, "truthfulqa_mc"), "truthfulqa_mc", list)
    return collect(rows, numbered("truthfulqa"), _add_truthfulqa)


def _add_truthfulqa(out: Collector, key: str, row: Any) -> None:
    marks = need(row, "mc1_targets", dict)
    if sorted(marks.values()) != [0] * (len(marks) - 1) + [1]:
        raise DatasetFormatError("there is not exactly one right option")
    texts = list(marks)
    order = shuffled(key, texts)
    right = next(i for i, text in enumerate(texts) if marks[text] == 1)
    add_choice(out, key, "", need(row, "question", str), [texts[i] for i in order], order.index(right))


# ------------------------------------------------------------------ GPQA
_WRONG = ("Incorrect Answer 1", "Incorrect Answer 2", "Incorrect Answer 3")


def parse_gpqa(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    try:
        text = read_all(handle, "gpqa").decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text, newline=""))
        named = reader.fieldnames or []
        rows = list(reader)
    except (UnicodeDecodeError, csv.Error) as exc:
        raise DatasetFormatError("gpqa: not a readable CSV file") from exc
    for column in ("Record ID", "Question", "Correct Answer", *_WRONG):
        if column not in named:
            raise DatasetFormatError(f"gpqa: the file has no column {column!r}")
    return collect(rows, lambda n, row: f"gpqa/{row.get('Record ID') or f'line {n}'}", _add_gpqa)


def _add_gpqa(out: Collector, key: str, row: dict[str, Any]) -> None:
    texts = [need(row, c, str) for c in ("Correct Answer", *_WRONG)]
    order = shuffled(key, texts)
    domain = row.get("High-level domain") or ""
    add_choice(out, key, domain, need(row, "Question", str), [texts[i] for i in order], order.index(0))
