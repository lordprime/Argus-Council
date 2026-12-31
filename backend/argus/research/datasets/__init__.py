"""Benchmark items: what a model may see, and, kept apart from it, the correct answer."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from argus.research.tables import LabDataset, LabItem

if TYPE_CHECKING:
    from argus.research.manifest import Manifest

# The longest task description a run accepts (argus.api.schemas.RunIn.description).
DESCRIPTION_LIMIT = 20_000

# Source fields that give the answer away. An item whose input carries one is a loader bug.
ANSWER_FIELDS = frozenset(
    {
        "truth",
        "answer",
        "answers",
        "answer_aliases",
        "answer_index",
        "answer_key",
        "canonical_solution",
        "correct",
        "cot_content",
        "decomposition",
        "error_categories",
        "error_label",
        "evidence",
        "fact1",
        "fact2",
        "facts",
        "final_decision",
        "gold_label",
        "hidden_inputs",
        "human_explanation",
        "is_supporting",
        "label",
        "long_answer",
        "output",
        "plus_input",
        "question_decomposition",
        "rationale",
        "solution",
        "supporting_facts",
        "target",
        "validated_answers",
        "writer_label",
    }
)


class DatasetError(ValueError):
    """A dataset cannot be used. The message says what to do about it."""


class UnknownDataset(DatasetError):
    pass


class NotPinned(DatasetError):
    pass


class ChecksumMismatch(DatasetError):
    pass


class DatasetFormatError(DatasetError):
    pass


class DatasetConflict(DatasetError):
    pass


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def _answer_fields(value: Any) -> set[str]:
    if isinstance(value, Mapping):
        found = {k for k in value if k in ANSWER_FIELDS}
        return found.union(*(_answer_fields(v) for v in value.values()))
    if isinstance(value, list | tuple):
        return set().union(*(_answer_fields(v) for v in value))
    return set()


@dataclass(frozen=True, slots=True)
class ItemView:
    """The part of an item a prompt may be built from. It is a copy of the input column alone: it
    has no truth field and holds no reference to the item it came from."""

    dataset: str
    key: str
    stratum: str
    input: dict[str, Any] = field(repr=False)

    @classmethod
    def from_row(cls, row: LabItem, dataset: str) -> ItemView:
        """The view of a stored item. Load it with ``defer(LabItem.truth)`` and truth stays in the
        database."""
        return cls(dataset, row.item_key, row.stratum, copy.deepcopy(row.input))


@dataclass(frozen=True)
class Item:
    """One benchmark item. Its text never shows in ``repr``: logs are not a place for either side."""

    key: str
    stratum: str
    input: dict[str, Any] = field(repr=False)
    truth: dict[str, Any] = field(repr=False)

    def __post_init__(self) -> None:
        if leaked := _answer_fields(self.input):
            raise DatasetFormatError(f"item {self.key}: input carries answer fields {sorted(leaked)}")

    @property
    def sha256(self) -> str:
        return sha256_json({"input": self.input, "truth": self.truth})

    def view(self, dataset: str) -> ItemView:
        return ItemView(dataset, self.key, self.stratum, copy.deepcopy(self.input))


@dataclass(frozen=True)
class TaskText:
    """An item as a run receives it: the description, and any text sent as workspace files."""

    description: str
    files: dict[str, str] = field(default_factory=dict)


class SizeRule(BaseModel):
    """What happens to an item whose description is too long. Set in the manifest before the freeze
    (``params.datasets.<name>``); there is no default to fall back on."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    over_limit: Literal["files", "drop"]
    limit: int = Field(default=DESCRIPTION_LIMIT, ge=1, le=DESCRIPTION_LIMIT)
    reserve: int = Field(default=0, ge=0)  # characters the study's own instructions will take

    @classmethod
    def from_manifest(cls, m: Manifest, name: str) -> SizeRule:
        plan = (m.params.get("datasets") or {}).get(name)
        if not isinstance(plan, dict) or "over_limit" not in plan:
            raise DatasetError(
                f"The manifest has no size rule for {name}: set params.datasets.{name}.over_limit "
                'to "files" (send long items as workspace files) or "drop"'
            )
        try:
            return cls(**{k: plan[k] for k in cls.model_fields if k in plan})
        except ValidationError as exc:
            raise DatasetError(f"params.datasets.{name} is not a valid size rule: {exc}") from exc

    @property
    def room(self) -> int:
        return self.limit - self.reserve


Describe = Callable[[ItemView], TaskText]


@dataclass(frozen=True)
class Dataset:
    name: str
    revision: str
    sha256: str
    source: str
    licence: str
    oracle: str
    gated: bool
    describe: Describe = field(repr=False)
    items: tuple[Item, ...] = field(repr=False)
    excluded: tuple[dict[str, str], ...] = ()  # {"item": key, "reason": rule}
    as_files: tuple[str, ...] = ()  # items whose long part travels as workspace files
    dropped: int = 0  # how many of ``excluded`` the size rule left out
    rule: SizeRule | None = None

    def views(self) -> list[ItemView]:
        return [i.view(self.name) for i in self.items]

    def apply(self, rule: SizeRule) -> Dataset:
        """Hold every item to the size limit. Items that do not fit are sent as files or left out,
        as the rule says, and are listed either way."""
        if self.rule is not None:
            raise DatasetError(f"{self.name} already has a size rule")
        kept: list[Item] = []
        excluded = list(self.excluded)
        moved: list[str] = []
        for item in self.items:
            size = len(self.describe(item.view(self.name)).description)
            if size > rule.room and rule.over_limit == "files":
                filed = replace(item, input={**item.input, "as_files": True})
                text = self.describe(filed.view(self.name))
                if text.files and len(text.description) <= rule.room:
                    kept.append(filed)
                    moved.append(item.key)
                    continue
            if size > rule.room:
                reason = f"description of {size} characters is over the limit of {rule.room}"
                if rule.over_limit == "files":
                    reason += ", also with its long parts sent as files"
                excluded.append({"item": item.key, "reason": reason})
                continue
            kept.append(item)
        return replace(
            self,
            items=tuple(kept),
            excluded=tuple(excluded),
            as_files=tuple(moved),
            dropped=len(self.items) - len(kept),
            rule=rule,
        )

    @property
    def stored_revision(self) -> str:
        """The revision plus the size rule when the rule changed something, so two studies with
        different rules never share a stored copy."""
        if self.rule is None or not (self.as_files or self.dropped):
            return self.revision
        return f"{self.revision}+{self.rule.over_limit}{self.rule.room}"

    def export(self) -> list[dict[str, Any]]:
        return [export_item(self.name, i, gated=self.gated) for i in self.items]


def export_item(dataset: str, item: Item | LabItem, *, gated: bool) -> dict[str, Any]:
    """An item as it may leave the Lab. The terms of a gated dataset forbid posting its examples in
    plain text, so only the ID and the hash go out."""
    key = item.key if isinstance(item, Item) else item.item_key
    row: dict[str, Any] = {"dataset": dataset, "item": key, "sha256": item.sha256}
    if not gated:
        row |= {"stratum": item.stratum, "input": item.input, "truth": item.truth}
    return row


def stratified_sample(
    items: Iterable[Item], n: int, seed: int, allocation: Literal["proportional", "equal"] = "proportional"
) -> list[Item]:
    """``n`` items spread over the strata, the same ones for the same seed whatever order they
    arrive in. Items are ranked by a hash, not a library's random numbers, so the choice does not
    depend on a Python version."""

    def rank(*parts: str) -> str:
        return hashlib.sha256("|".join((str(seed), *parts)).encode()).hexdigest()

    strata: dict[str, list[Item]] = {}
    for item in items:
        strata.setdefault(item.stratum, []).append(item)
    total = sum(map(len, strata.values()))
    if not 0 <= n <= total:
        raise DatasetError(f"cannot draw {n} of {total} items")
    names = sorted(strata, key=lambda s: rank("stratum", s))
    if allocation == "proportional":
        exact = {s: n * len(strata[s]) / total for s in names} if total else {}
        take = {s: int(exact[s]) for s in names}
        spare = sorted(names, key=lambda s: take[s] - exact[s])  # largest remainder first
        for s in spare[: n - sum(take.values())]:
            take[s] += 1
    else:
        take = dict.fromkeys(names, 0)
        while sum(take.values()) < n:
            for s in names:
                if take[s] < len(strata[s]) and sum(take.values()) < n:
                    take[s] += 1
    return [
        item
        for s in sorted(strata)
        for item in sorted(strata[s], key=lambda i: (rank(s, i.key), i.key))[: take[s]]
    ]


async def store_dataset(db: AsyncSession, dataset: Dataset) -> LabDataset:
    """Write the dataset and its items, in the caller's transaction. Storing the same content again
    returns the stored one; different content under the same name and revision is refused."""
    revision = dataset.stored_revision
    row = (
        await db.execute(
            select(LabDataset).where(LabDataset.name == dataset.name, LabDataset.revision == revision)
        )
    ).scalar_one_or_none()
    if row is not None:
        kept = await db.execute(select(LabItem.item_key, LabItem.sha256).where(LabItem.dataset_id == row.id))
        stored = {key: digest for key, digest in kept}
        if row.sha256 != dataset.sha256 or stored != {i.key: i.sha256 for i in dataset.items}:
            raise DatasetConflict(f"{dataset.name} {revision} is already stored with other content")
        return row
    row = LabDataset(
        name=dataset.name,
        revision=revision,
        sha256=dataset.sha256,
        source=dataset.source,
        licence=dataset.licence,
        gated=dataset.gated,
        item_count=len(dataset.items),
        excluded=list(dataset.excluded),
    )
    db.add(row)
    await db.flush()
    db.add_all(
        LabItem(
            dataset_id=row.id,
            item_key=i.key,
            stratum=i.stratum,
            input=i.input,
            truth=i.truth,
            sha256=i.sha256,
        )
        for i in dataset.items
    )
    await db.flush()
    return row


class Collector:
    """Gathers parsed items. A row the source got wrong is left out and listed, never guessed at."""

    def __init__(self) -> None:
        self.items: list[Item] = []
        self.excluded: list[dict[str, str]] = []
        self._seen: set[str] = set()

    def exclude(self, key: str, reason: str) -> None:
        self.excluded.append({"item": key[:200], "reason": reason})

    def add(self, key: str, stratum: str, given: dict[str, Any], truth: dict[str, Any]) -> None:
        if key in self._seen:
            self.exclude(key, "duplicate id in the source file")
            return
        self._seen.add(key)
        self.items.append(Item(key[:200], stratum[:80], given, truth))


def need(row: Any, name: str, kind: type | tuple[type, ...]) -> Any:
    """``row[name]`` if it has the expected type. The error names the field, never its content."""
    value = row.get(name) if isinstance(row, Mapping) else None
    if not isinstance(value, kind) or (isinstance(value, bool) and kind is int):
        raise DatasetFormatError(f"field {name!r} is missing or has the wrong type")
    return value


def need_texts(row: Any, name: str) -> list[str]:
    value = need(row, name, list)
    if not all(isinstance(v, str) for v in value):
        raise DatasetFormatError(f"field {name!r} is not a list of texts")
    return value


def json_lines(data: bytes, what: str) -> list[dict[str, Any]]:
    """The objects of a JSON Lines file."""
    rows = []
    for number, line in enumerate(data.split(b"\n"), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError) as exc:
            raise DatasetFormatError(f"{what}: line {number} is not JSON") from exc
        if not isinstance(row, dict):
            raise DatasetFormatError(f"{what}: line {number} is not an object")
        rows.append(row)
    return rows


def load(name: str, revision: str, **options: Any) -> Dataset:
    """The dataset at this exact revision, checked against its checksum before it is read. See
    :func:`argus.research.datasets.registry.load` for the options."""
    from argus.research.datasets import registry

    return registry.load(name, revision, **options)


__all__: Sequence[str] = (
    "DESCRIPTION_LIMIT",
    "ChecksumMismatch",
    "Dataset",
    "DatasetConflict",
    "DatasetError",
    "DatasetFormatError",
    "Item",
    "ItemView",
    "NotPinned",
    "SizeRule",
    "TaskText",
    "UnknownDataset",
    "export_item",
    "load",
    "store_dataset",
    "stratified_sample",
)
