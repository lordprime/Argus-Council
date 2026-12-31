"""MMLU-Pro, test split: multiple choice with up to ten options, stratified by discipline."""

from __future__ import annotations

from typing import Any, BinaryIO

from argus.research.datasets import (
    Collector,
    DatasetError,
    DatasetFormatError,
    ItemView,
    TaskText,
    need,
    need_texts,
)

LETTERS = "ABCDEFGHIJ"
COLUMNS = ("question_id", "question", "options", "answer", "answer_index", "category")
MAX_ROWS = 100_000


def parse(files: dict[str, BinaryIO]) -> Collector:
    import pyarrow as pa
    import pyarrow.parquet as pq

    (handle,) = files.values()
    try:
        source = pq.ParquetFile(handle)
        if missing := [c for c in COLUMNS if c not in source.schema_arrow.names]:
            raise DatasetFormatError(f"mmlu_pro: the file has no column {missing[0]!r}")
        if source.metadata.num_rows > MAX_ROWS:
            raise DatasetFormatError(f"mmlu_pro: more than {MAX_ROWS} rows")
        rows = source.read(columns=list(COLUMNS)).to_pylist()
    except (pa.ArrowException, OSError) as exc:
        raise DatasetFormatError("mmlu_pro: not a readable Parquet file") from exc
    out = Collector()
    for number, row in enumerate(rows, 1):
        key = f"mmlu_pro/{row['question_id']}"
        try:
            _add(out, key, row)
        except DatasetError as exc:
            out.exclude(key if row["question_id"] is not None else f"mmlu_pro row {number}", str(exc))
    return out


def _add(out: Collector, key: str, row: dict[str, Any]) -> None:
    need(row, "question_id", int)
    options = need_texts(row, "options")
    answer = need(row, "answer", str)
    keys = list(LETTERS[: len(options)])
    if not 2 <= len(options) <= len(LETTERS):
        raise DatasetFormatError(f"has {len(options)} options")
    if answer not in keys or LETTERS.index(answer) != need(row, "answer_index", int):
        raise DatasetFormatError("the answer key and the answer index disagree")
    out.add(
        key,
        need(row, "category", str),
        {"question": need(row, "question", str), "options": options},
        {"oracle": "choice", "answer": answer, "keys": keys},
    )


def describe(view: ItemView) -> TaskText:
    options = "\n".join(f"({k}) {o}" for k, o in zip(LETTERS, view.input["options"], strict=False))
    return TaskText(f"{view.input['question']}\n\nOptions:\n{options}\n")
