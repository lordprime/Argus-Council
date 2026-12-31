"""ReaLMistake: does this model response contain an error? Gated: the person who runs the study
accepts its terms and supplies the files. Its items leave the Lab as ID and hash only."""

from __future__ import annotations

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

TASKS = ("answerability_classification", "finegrained_fact_verification", "math_word_problem_generation")
KEYS = ["error", "no_error"]
MAX_ROWS = 10_000


def wanted(path: str) -> bool:
    """The benchmark's own files, without the paper's examples (``example.jsonl``)."""
    parts = path.split("/")
    return len(parts) >= 2 and parts[-2] in TASKS and path.endswith((".jsonl", ".parquet"))


def parse(files: dict[str, BinaryIO]) -> Collector:
    out = Collector()
    for path in sorted(files):
        if not wanted(path):
            continue
        task, name = path.split("/")[-2:]
        model = name.rsplit(".", 1)[0]
        rows = (
            _parquet(files[path], path) if name.endswith(".parquet") else json_lines(files[path].read(), path)
        )
        for number, row in enumerate(rows, 1):
            key = f"realmistake/{task}/{model}/{number:04d}"
            try:
                _add(out, key, task, row)
            except DatasetError as exc:
                out.exclude(key, str(exc))
    if not out.items and not out.excluded:
        raise DatasetFormatError(
            "realmistake: no benchmark file found. Give the 'data' directory with the folders "
            + ", ".join(TASKS)
        )
    return out


def _parquet(handle: BinaryIO, path: str) -> list[dict[str, Any]]:
    import pyarrow as pa
    import pyarrow.parquet as pq

    try:
        source = pq.ParquetFile(handle)
        if source.metadata.num_rows > MAX_ROWS:
            raise DatasetFormatError(f"{path}: more than {MAX_ROWS} rows")
        return source.read().to_pylist()
    except (pa.ArrowException, OSError) as exc:
        raise DatasetFormatError(f"{path}: not a readable Parquet file") from exc


def _add(out: Collector, key: str, task: str, row: dict[str, Any]) -> None:
    # The JSON Lines files call the label "label", the Hugging Face version "error_label".
    label = row.get("label", row.get("error_label"))
    if label not in KEYS:
        raise DatasetFormatError("the label is neither error nor no_error")
    out.add(
        key,
        task,
        {"task": task, "input": need(row, "input", str), "llm_response": need(row, "llm_response", str)},
        {"oracle": "choice", "answer": label, "keys": KEYS},
    )


def describe(view: ItemView) -> TaskText:
    given, response = view.input["input"], view.input["llm_response"]
    return TaskText(f"Input given to a model:\n\n{given}\n\nThe model's response:\n\n{response}\n")
