"""A short text answer, compared the SQuAD way: lower case, no punctuation, no articles, single
spaces. MuSiQue's own evaluation does the same.

What counts as the answer, in this order:

1. The output is a JSON object: its ``answer``.
2. The output has lines that start with ``Answer:`` or ``Final answer:``: the text after it. Lines
   that give different answers are ambiguous and score 0.
3. Otherwise the whole output, which is then expected to be the bare answer."""

from __future__ import annotations

import re
import string
from collections import Counter
from typing import Any

from argus.research.oracles import MAX_OUTPUT_CHARS, Stated, is_refusal, json_answer
from argus.research.packs.base import Score

_ARTICLES = re.compile(r"\b(?:a|an|the)\b")
_PUNCTUATION = str.maketrans("", "", string.punctuation)
_LINE = re.compile(
    r"[ \t]{0,8}[*_#>]{0,4}[ \t]{0,2}(?:final[ \t])?answer[*_]{0,2}[ \t]{0,2}:(.*)", re.IGNORECASE
)


def normalise(text: str) -> str:
    return " ".join(_ARTICLES.sub(" ", text.lower().translate(_PUNCTUATION)).split())


def f1(prediction: str, gold: str) -> float:
    """Token overlap of two normalised texts."""
    said, true = prediction.split(), gold.split()
    same = sum((Counter(said) & Counter(true)).values())
    return 0.0 if not same else 2 * same / (len(said) + len(true))


def _stated(output: str) -> Stated:
    if len(output) > MAX_OUTPUT_CHARS:
        return Stated(None, "too_long")
    if not output.strip():
        return Stated(None, "empty")
    if (stated := json_answer(output)) is not None:
        return stated
    said = [m[1].strip(" \t*_`") for line in output.splitlines() if (m := _LINE.match(line))]
    if not said:
        return Stated(output)
    if len({normalise(s) for s in said}) > 1:
        return Stated(None, "ambiguous")
    return Stated(said[-1]) if said[-1] else Stated(None, "empty")


def _golds(truth: Any) -> list[str]:
    """Normalised gold answers. One made only of articles or punctuation ("The The") keeps its plain
    text, or an empty output would equal it."""
    texts = [truth["answer"], *truth.get("aliases", [])]
    return [g for t in texts if (g := normalise(t) or t.strip().lower())]


class Span:
    name = "span"
    version = "1"

    def _measure(self, output: str, truth: Any) -> tuple[float, float, dict[str, Any]]:
        stated = _stated(output)
        if stated.answer is None:
            return 0.0, 0.0, {"reason": stated.reason}
        said = normalise(stated.answer) or stated.answer.strip().lower()
        golds = _golds(truth)
        if not said:
            return 0.0, 0.0, {"reason": "empty"}
        if said in golds:
            return 1.0, 1.0, {}
        # A refusal shares words with some gold answers; that is not partial credit.
        if is_refusal(stated.answer):
            return 0.0, 0.0, {"reason": "refusal"}
        return 0.0, max((f1(said, g) for g in golds), default=0.0), {}

    def score(self, output: str, truth: Any) -> Score:
        exact, _, detail = self._measure(output, truth)
        return Score("correct", exact, self.name, self.version, detail)

    def scores(self, output: str, truth: Any) -> list[Score]:
        exact, overlap, detail = self._measure(output, truth)
        return [
            Score("correct", exact, self.name, self.version, detail),
            Score("f1", overlap, self.name, self.version, detail),
        ]

    def gold(self, truth: Any) -> str:
        return f"Answer: {truth['answer']}"

    def corrupted(self, truth: Any) -> str:
        """The gold answer with one word added: nearly right, and wrong."""
        return f"Answer: {truth['answer']} corrupted"


ORACLE = Span()
