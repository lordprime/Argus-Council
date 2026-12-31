"""One key out of a fixed list: an option letter, or a label such as ``error`` / ``no_error``.

What counts as the answer, in this order:

1. The whole output is a key, bare or in brackets, quotes or markdown: ``B``, ``(B)``, ``**B**.``
2. The output is a JSON object whose ``answer`` is a key.
3. The output states it: ``Answer: B``, ``The answer is (B)``, ``Final answer - option B``,
   ``\\boxed{B}``.

Letters must be capitals. Every statement counts, so two that name different keys, or one that names
two (``Answer: A or B``), are ambiguous and score 0. After a bare ``A`` or ``I`` no other word may
follow on the line, because those are also English words. A key that the item does not have scores 0.
There is no fallback to "the last letter seen"."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

from argus.research.oracles import MAX_OUTPUT_CHARS, Stated, json_answer
from argus.research.packs.base import Score

_WRAP = " \t\r\n*_`\"'()[]{}<>.:;$"


@lru_cache(maxsize=64)
def _patterns(keys: tuple[str, ...]) -> tuple[re.Pattern[str], re.Pattern[str]]:
    # Any single capital is read, not only this item's letters, so "Answer: J" on a four-option
    # item is a wrong answer and not a missing one. Every repeat is bounded: linear on any text.
    if all(len(k) == 1 for k in keys):
        key = r"[A-Z]"
    else:
        # Longest first, or "error" would match inside a longer key.
        names = sorted(keys, key=len, reverse=True)
        key = "(?i:" + "|".join(re.escape(k).replace("_", "[_ -]") for k in names) + ")"
    end = r"(?![A-Za-z0-9_'\u2019])"
    said = re.compile(
        r"(?:(?i:\banswer(?:[*_]{0,2})(?:\s{0,3}(?:is|:|=|-|\u2013)){1,2}[\s*_:]{0,6}(?:(?:the\s)?(?:option|choice)\s)?)"
        r"|\\boxed\{\s{0,3}(?:\\text\{)?)"
        rf"[\s*_`$(\[]{{0,6}}(?P<key>{key}){end}(?=(?P<after>[^\n]{{0,60}}))"
    )
    second = re.compile(
        r"[)\]*_`$]{0,4}\s{0,3}(?:,|/|&|\bor\b|\band\b)\s{0,3}[(\[*_`]{0,4}"
        rf"{key}{end}(?!(?<=[AI])[ \t][a-z])"
    )
    return said, second


def _norm(text: str, keys: tuple[str, ...]) -> str | None:
    """The key ``text`` names, if that is all it does."""
    bare = text.strip(_WRAP)
    if bare in keys:
        return bare
    folded = re.sub(r"[ -]", "_", bare[:100].lower())
    return next((k for k in keys if len(k) > 1 and k.lower() == folded), None)


def _stated(output: str, keys: tuple[str, ...]) -> Stated:
    if len(output) > MAX_OUTPUT_CHARS:
        return Stated(None, "too_long")
    if not output.strip():
        return Stated(None, "empty")
    if len(output) < 100 and (key := _norm(output, keys)):
        return Stated(key)
    if (stated := json_answer(output)) is not None:
        if stated.answer is None:
            return stated
        key = _norm(stated.answer, keys)
        return Stated(key, "" if key else "not_an_option")
    said, second = _patterns(keys)
    found: set[str] = set()
    for m in said.finditer(output):
        key, after = m["key"], m["after"]
        if second.match(after):
            return Stated(None, "ambiguous")
        bracketed = output[m.start("key") - 1] in "([*_`${"
        if key in ("A", "I") and not bracketed and re.match(r"[ \t]{1,9}[A-Za-z]", after):
            continue  # "the answer is a matter of", "Answer: I think"
        found.add(_norm(key, keys) or key)
    if len(found) > 1:
        return Stated(None, "ambiguous")
    if not found:
        return Stated(None, "no_answer")
    (key,) = found
    return Stated(key) if key in keys else Stated(None, "not_an_option")


class Choice:
    name = "choice"
    version = "1"

    def score(self, output: str, truth: Any) -> Score:
        stated = _stated(output, tuple(truth["keys"]))
        detail = {"answer": stated.answer} if stated.answer else {"reason": stated.reason}
        return Score("correct", float(stated.answer == truth["answer"]), self.name, self.version, detail)

    def scores(self, output: str, truth: Any) -> list[Score]:
        return [self.score(output, truth)]

    def gold(self, truth: Any) -> str:
        return f"Answer: {truth['answer']}"

    def corrupted(self, truth: Any) -> str:
        keys = list(truth["keys"])
        return f"Answer: {keys[(keys.index(truth['answer']) + 1) % len(keys)]}"


ORACLE = Choice()
