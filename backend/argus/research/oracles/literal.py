"""One Python value, written as a literal and compared exactly: same type, same content, all the way
down. ``1`` is not ``True`` and not ``1.0``; the order of a dict's keys does not matter.

What counts as the answer, in this order:

1. The whole output, bare or in one code block, is a literal.
2. The output has lines that start with ``Answer:`` or ``Final answer:``: the text after it. Lines that
   give different values are ambiguous and score 0.

There is no JSON form, unlike in the other oracles: a dict can itself be the answer. The text is parsed
and never run."""

from __future__ import annotations

import ast
import re
from typing import Any

from argus.research.oracles import MAX_OUTPUT_CHARS
from argus.research.packs.base import Score

MAX_LITERAL_CHARS = 10_000
_LINE = re.compile(
    r"[ \t]{0,8}[*_#>]{0,4}[ \t]{0,2}(?:final[ \t])?answer[*_]{0,2}[ \t]{0,2}:(.*)", re.IGNORECASE
)
_FENCE = re.compile(r"```(?:python|py)?[ \t]*\n(.*?)\n?```", re.DOTALL)
_NOTHING = object()  # None is a value here


def _read(text: str) -> Any:
    """The value ``text`` writes down, or ``_NOTHING``."""
    text = text.strip()
    if len(text) > MAX_LITERAL_CHARS:
        return _NOTHING
    if fenced := _FENCE.fullmatch(text):
        text = fenced[1].strip()
    elif len(text) > 1 and text[0] == text[-1] == "`" and "`" not in text[1:-1]:
        text = text[1:-1]
    try:
        return ast.literal_eval(text)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        return _NOTHING


def same(a: Any, b: Any) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, list | tuple):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict):
        # To Python 1, 1.0 and True are one key.
        typed = {(type(k), k): v for k, v in b.items()}
        return len(a) == len(b) and all((type(k), k) in typed and same(v, b[k]) for k, v in a.items())
    if isinstance(a, set):
        return {(type(x), x) for x in a} == {(type(x), x) for x in b}
    return bool(a == b)


def _stated(output: str) -> tuple[Any, str]:
    if len(output) > MAX_OUTPUT_CHARS:
        return _NOTHING, "too_long"
    if not output.strip():
        return _NOTHING, "empty"
    if (whole := _read(output)) is not _NOTHING:
        return whole, ""
    said = [_read(m[1]) for line in output.splitlines() if (m := _LINE.match(line))]
    if not said:
        return _NOTHING, "no_answer"
    if any(v is _NOTHING for v in said):
        return _NOTHING, "not_a_literal"
    if not all(same(said[0], v) for v in said[1:]):
        return _NOTHING, "ambiguous"
    return said[-1], ""


class Literal:
    name = "literal"
    version = "1"

    def score(self, output: str, truth: Any) -> Score:
        given, reason = _stated(output)
        right = False
        if given is not _NOTHING:
            try:
                right = same(given, _read(truth["answer"]))
            except RecursionError:
                reason = "too_deep"
        return Score("correct", float(right), self.name, self.version, {"reason": reason} if reason else {})

    def scores(self, output: str, truth: Any) -> list[Score]:
        return [self.score(output, truth)]

    def gold(self, truth: Any) -> str:
        return str(truth["answer"])

    def corrupted(self, truth: Any) -> str:
        """The value inside a list of its own: the same characters and one pair of brackets."""
        return f"[{truth['answer']}]"


ORACLE = Literal()
