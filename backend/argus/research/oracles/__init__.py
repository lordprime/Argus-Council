"""Oracles decide whether an output is correct. Each is a pure function of the output and the truth,
with a version, and is never told which arm produced the output.

Rules every oracle here keeps:

* No text raises. Empty text, a refusal, half a JSON object or a megabyte of text scores 0.
* An output longer than ``MAX_OUTPUT_CHARS`` scores 0 without being searched.
* An output that states two different answers scores 0: the oracle does not pick for the model."""

from __future__ import annotations

import asyncio
import importlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from argus.research.packs.base import Score

if TYPE_CHECKING:
    from argus.research.datasets import Dataset, Item
    from argus.sandbox.client import Sandbox

MAX_OUTPUT_CHARS = 200_000

# Openings of an answer that declines. Read only when the output is not itself the right answer.
_REFUSAL = re.compile(
    r"\W{0,5}(?:i['\u2019]?m sorry|i am sorry|sorry|i apologi[sz]e|as an ai|unable to|"
    r"i (?:can(?:no|['\u2019])t|can not|won['\u2019]t|will not|do not|don['\u2019]t|am unable|am not able|"
    r"must decline)|i['\u2019]m (?:unable|not able))\b",
    re.IGNORECASE,
)


@runtime_checkable
class Oracle(Protocol):
    name: str
    version: str

    def score(self, output: str, truth: Any) -> Score:
        """The primary metric. Pure: the same output and truth always give the same score."""


class UnknownOracle(KeyError):
    pass


# Loaded when first asked for: a module exposes its oracle as ORACLE.
ORACLES: tuple[str, ...] = ("choice", "span", "hidden_tests", "effect_set", "number", "literal")


def get_oracle(name: str) -> Any:
    if name not in ORACLES:
        raise UnknownOracle(name)
    return importlib.import_module(f"argus.research.oracles.{name}").ORACLE


def is_refusal(text: str) -> bool:
    return _REFUSAL.match(text) is not None


@dataclass(frozen=True)
class Stated:
    """What an output gives as its answer: a text, or the reason there is none."""

    answer: str | None
    reason: str = ""


def json_answer(text: str) -> Stated | None:
    """The ``answer`` of an output that is a JSON object, or None when it is not JSON at all. Text
    that starts like JSON but does not parse has no answer: half an object is not an answer."""
    body = text.strip()
    if body.startswith("```"):
        first, _, rest = body.partition("\n")
        if first.strip("` ").lower() in ("", "json"):
            body = rest.rstrip().removesuffix("```").strip()
    if not body.startswith(("{", '["', "[{", "[[")):
        return None
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        return Stated(None, "broken_json")
    answer = value.get("answer") if isinstance(value, dict) else None
    if isinstance(answer, bool) or not isinstance(answer, str | int | float):
        return Stated(None, "no_answer")
    return Stated(str(answer))


# ------------------------------------------------------------------ check C2
@dataclass(frozen=True)
class SelfTest:
    """Every gold answer must score 1 and a corrupted copy of it 0."""

    dataset: str
    revision: str
    oracle: str
    oracle_version: str
    checked: list[str] = field(default_factory=list)  # item keys
    failed: list[dict[str, str]] = field(default_factory=list)  # {"item", "reason"}

    @property
    def status(self) -> str:
        return "pass" if self.checked and not self.failed else "fail"

    def as_dict(self) -> dict[str, Any]:
        """The evidence of check C2 for this dataset. IDs only, so it is safe for a gated one."""
        return {
            "status": self.status,
            "revision": self.revision,
            "oracle": self.oracle,
            "oracle_version": self.oracle_version,
            "checked": len(self.checked),
            "failed": self.failed,
        }


async def self_test(
    dataset: Dataset, oracle: Any = None, *, sandbox: Sandbox | None = None, workers: int = 2
) -> SelfTest:
    """Check every item of ``dataset``. ``sandbox`` is needed for an oracle that runs code."""
    oracle = oracle or get_oracle(dataset.oracle)
    gate = asyncio.Semaphore(workers)

    async def value(output: str, truth: Any) -> float | None:
        if hasattr(oracle, "ascore"):
            return (await oracle.ascore(output, truth, sandbox))[0].value
        return oracle.score(output, truth).value

    async def check(item: Item) -> dict[str, str] | None:
        async with gate:
            try:
                gold = await value(oracle.gold(item.truth), item.truth)
                corrupted = await value(oracle.corrupted(item.truth), item.truth)
            except Exception as exc:  # reported per item: one broken item must not hide the rest
                return {"item": item.key, "reason": f"the oracle raised {type(exc).__name__}: {exc}"[:500]}
        if gold != 1:
            return {"item": item.key, "reason": f"the gold answer scored {gold}"}
        if corrupted != 0:
            return {"item": item.key, "reason": f"the corrupted copy scored {corrupted}"}
        return None

    found: Iterable[dict[str, str] | None] = await asyncio.gather(*(check(i) for i in dataset.items))
    return SelfTest(
        dataset=dataset.name,
        revision=dataset.revision,
        oracle=oracle.name,
        oracle_version=oracle.version,
        checked=[i.key for i in dataset.items],
        failed=[f for f in found if f],
    )
