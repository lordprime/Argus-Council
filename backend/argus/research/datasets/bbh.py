"""BIG-Bench Hard. Tasks with a closed list of answers are one dataset (``bbh``), tasks with a number as
the answer another (``bbh_numbers``). ``dyck_languages`` and ``word_sorting`` are in neither: their
answers are free text that can be written in more than one way."""

from __future__ import annotations

import re
from typing import Any, BinaryIO

from argus.research.datasets import Collector, DatasetError, DatasetFormatError, ItemView, TaskText, need
from argus.research.datasets.archives import read_all, read_json
from argus.research.datasets.maths import add_number

LETTERED = (
    "date_understanding",
    "disambiguation_qa",
    "geometric_shapes",
    "hyperbaton",
    "logical_deduction_five_objects",
    "logical_deduction_seven_objects",
    "logical_deduction_three_objects",
    "movie_recommendation",
    "penguins_in_a_table",
    "reasoning_about_colored_objects",
    "ruin_names",
    "salient_translation_error_detection",
    "snarks",
    "temporal_sequences",
    "tracking_shuffled_objects_five_objects",
    "tracking_shuffled_objects_seven_objects",
    "tracking_shuffled_objects_three_objects",
)
LABELLED = {
    "boolean_expressions": ("True", "False"),
    "causal_judgement": ("Yes", "No"),
    "formal_fallacies": ("valid", "invalid"),
    "navigate": ("Yes", "No"),
    "sports_understanding": ("yes", "no"),
    "web_of_lies": ("Yes", "No"),
}
NUMBERS = ("multistep_arithmetic_two", "object_counting")
_OPTION = re.compile(r"^\(([A-Z])\) ", re.MULTILINE)


def files_of(tasks: tuple[str, ...], base: str) -> tuple[tuple[str, str], ...]:
    """The file name and address of each task."""
    return tuple((f"{t}.json", f"{base}/{t}.json") for t in tasks)


def parse(files: dict[str, BinaryIO]) -> Collector:
    out = Collector()
    for path in sorted(files):
        task = path.removesuffix(".json")
        examples = need(read_json(read_all(files[path], task), task, dict), "examples", list)
        seen: set[str] = set()
        for number, row in enumerate(examples, 1):
            key = f"bbh/{task}/{number:03d}"
            try:
                text = need(row, "input", str).strip()
                if text in seen:
                    raise DatasetFormatError("the same question stands in the source twice")
                seen.add(text)
                _add(out, key, task, text, need(row, "target", str).strip())
            except DatasetError as exc:
                out.exclude(key, str(exc))
    return out


def _add(out: Collector, key: str, task: str, text: str, target: str) -> None:
    given: dict[str, Any] = {"question": text}
    if task in NUMBERS:
        add_number(out, key, task, text, target)
        return
    if task in LABELLED:
        keys = list(LABELLED[task])
        answer = target
        given["choices"] = keys
    elif task in LETTERED:
        keys = _OPTION.findall(text)
        answer = target.strip("()")
        if not re.fullmatch(r"\([A-Z]\)", target):
            answer = ""
        if keys != sorted(set(keys)) or len(keys) < 2:
            raise DatasetFormatError("the options are not lettered in order")
    else:
        raise DatasetFormatError(f"{task} is not a task the Lab reads")
    if answer not in keys:
        raise DatasetFormatError("the gold answer is not one of the options")
    out.add(key, task, given, {"oracle": "choice", "answer": answer, "keys": keys})


def describe(view: ItemView) -> TaskText:
    choices = view.input.get("choices")
    form = f"one of: {', '.join(choices)}" if choices else "the letter of the one right option"
    return TaskText(f"{view.input['question']}\n\nAnswer with {form}\n")
