"""One number, compared exactly.

What counts as the answer, in this order:

1. The output is a JSON object: its ``answer``.
2. The output has lines that start with ``Answer:`` or ``Final answer:``: the text after it. Lines that
   give different numbers are ambiguous and score 0.
3. Otherwise the whole output, which is then expected to be the bare number.

The text has to be one number and nothing else. These write the same number: ``1,234``, ``$1234``,
``1234.00``, ``**1234**``, ``\\boxed{1234}`` and, for a share, ``50`` and ``50%``. A fraction ``a/b`` is its
value. A number with a unit, a word or a calculation around it is no answer, and nothing is rounded:
``3.33`` is not ``10/3``."""

from __future__ import annotations

import re
from fractions import Fraction
from typing import Any

from argus.research.oracles import MAX_OUTPUT_CHARS, Stated, json_answer
from argus.research.packs.base import Score

MAX_DIGITS = 60
_LINE = re.compile(
    r"[ \t]{0,8}[*_#>]{0,4}[ \t]{0,2}(?:final[ \t])?answer[*_]{0,2}[ \t]{0,2}:(.*)", re.IGNORECASE
)
_BOXED = re.compile(r"\\boxed\{([^{}]*)\}")
_WRAP = " \t\r\n*_`\"'"
_DIGITS = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
_NUMBER = re.compile(
    rf"(?P<sign>[+-]?)\$?(?P<sign2>-?)(?P<top>{_DIGITS}(?:\.\d*)?|\.\d+)(?:\s?/\s?(?P<under>{_DIGITS}))?\s?%?"
)


def value(text: str) -> Fraction | None:
    """The number ``text`` is, or None when it is anything else."""
    bare = text.strip(_WRAP)
    if len(bare) > 2 * MAX_DIGITS:
        return None
    bare = bare.replace("\\$", "$").replace("\\%", "%").replace("\\,", "").replace("\u2212", "-")
    if len(bare) > 1 and bare[0] == bare[-1] == "$":  # mathematics in a text, not money
        bare = bare[1:-1].strip()
    if boxed := _BOXED.fullmatch(bare):
        bare = boxed[1].strip()
    found = _NUMBER.fullmatch(bare.strip(_WRAP))
    if found is None or (found["sign"] and found["sign2"]):
        return None
    # A full stop at the end closes the sentence.
    top = Fraction("0" + found["top"].replace(",", "").rstrip("."))
    under = int((found["under"] or "1").replace(",", ""))
    if not under:
        return None
    return top / under * (-1 if "-" in (found["sign"], found["sign2"]) else 1)


def _stated(output: str) -> tuple[Fraction | None, Stated]:
    if len(output) > MAX_OUTPUT_CHARS:
        return None, Stated(None, "too_long")
    if not output.strip():
        return None, Stated(None, "empty")
    if (stated := json_answer(output)) is not None:
        if stated.answer is None:
            return None, stated
        said = [stated.answer]
    else:
        said = [m[1] for line in output.splitlines() if (m := _LINE.match(line))] or [output]
    numbers = {value(s) for s in said}
    if None in numbers:
        return None, Stated(None, "not_a_number")
    if len(numbers) > 1:
        return None, Stated(None, "ambiguous")
    return numbers.pop(), Stated(said[-1].strip())


class Number:
    name = "number"
    version = "1"

    def score(self, output: str, truth: Any) -> Score:
        number, stated = _stated(output)
        right = number is not None and number == value(truth["answer"])
        detail = {"answer": stated.answer} if stated.answer else {"reason": stated.reason}
        return Score("correct", float(right), self.name, self.version, detail)

    def scores(self, output: str, truth: Any) -> list[Score]:
        return [self.score(output, truth)]

    def gold(self, truth: Any) -> str:
        return f"Answer: {truth['answer']}"

    def corrupted(self, truth: Any) -> str:
        """The number after it: nearly right, and wrong."""
        number = value(truth["answer"])
        assert number is not None
        return f"Answer: {number + 1}"


ORACLE = Number()
