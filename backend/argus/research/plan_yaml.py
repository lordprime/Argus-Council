"""YAML read for a person: every value keeps its line and column, and a mistake is a plain sentence.

Built on PyYAML's events and not on its loader, for three reasons. Tags cannot make anything but plain
data. The size, the depth and the aliases of a file are limited while it is read. And words stay words:
the scalars follow YAML 1.2, where ``no`` is not false, ``1:30`` is not a number and a date is a text.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, NoReturn

import yaml
from yaml.events import (
    AliasEvent,
    DocumentStartEvent,
    MappingEndEvent,
    MappingStartEvent,
    ScalarEvent,
    SequenceEndEvent,
    SequenceStartEvent,
)

MAX_BYTES = 1_000_000
MAX_DEPTH = 30
MAX_NODES = 20_000  # values and names, with what every alias stands for counted again

Path = tuple[str | int, ...]
Place = tuple[int, int]  # line and column, from 1

_TAG = "tag:yaml.org,2002:"
_NULL = re.compile(r"~|null|Null|NULL|")
_BOOL = re.compile(r"true|True|TRUE|false|False|FALSE")
_INT = re.compile(r"[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+")
_FLOAT = re.compile(r"[-+]?(\.[0-9]+|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?")
_NOT_FINITE = re.compile(r"[-+]?\.(inf|Inf|INF)|\.(nan|NaN|NAN)")


@dataclass(frozen=True)
class Problem:
    text: str
    path: str | None = None
    line: int | None = None
    column: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"line": self.line, "column": self.column, "path": self.path, "text": self.text}


class Unreadable(Exception):
    """The text is not one YAML document of plain data."""

    def __init__(self, problems: list[Problem]) -> None:
        super().__init__("; ".join(p.text for p in problems))
        self.problems = problems


@dataclass
class Document:
    value: Any
    places: dict[Path, Place] = field(default_factory=dict)  # of a map entry: where its name is
    raw: dict[Path, str] = field(default_factory=dict)  # the text a number or a word was written as


def show(path: Path) -> str:
    """``correlate.registered[0].x``, as :func:`argus.research.manifest.pilot_values` writes them."""
    out = ""
    for part in path:
        out += f"[{part}]" if isinstance(part, int) else f".{part}" if out else part
    return out


def plain(text: str) -> Any:
    """What an unquoted word means: null, true, false, a number, or the word itself."""
    if _NULL.fullmatch(text):
        return None
    if _BOOL.fullmatch(text):
        return text.lower() == "true"
    if _INT.fullmatch(text):
        return int(text, 0) if text[:2] in ("0o", "0x") else int(text)
    if _FLOAT.fullmatch(text):
        return float(text)
    return text


def read(text: str) -> Document:
    """The one document in ``text``. Raises :class:`Unreadable`."""
    if len(text.encode(errors="surrogatepass")) > MAX_BYTES:
        raise Unreadable([Problem(f"The file is larger than {MAX_BYTES:,} bytes")])
    reader = _Reader()
    try:
        return reader.document(yaml.parse(text, Loader=yaml.SafeLoader))
    except yaml.reader.ReaderError as exc:
        line, column = _at(text, exc.position)
        raise Unreadable([Problem("This character cannot be in a plan file", None, line, column)]) from exc
    except yaml.MarkedYAMLError as exc:
        raise Unreadable(_syntax(text, exc)) from exc


class _Reader:
    def __init__(self) -> None:
        self.out = Document(None)
        self.problems: list[Problem] = []
        self.anchors: dict[str, tuple[Any, int]] = {}  # name -> its value and how many nodes that is
        self.nodes = 0

    def document(self, events: Iterator[Any]) -> Document:
        seen = False
        for event in events:
            if isinstance(event, DocumentStartEvent):
                if seen:
                    self._stop("A file holds one plan. This line starts a second one", event)
                seen = True
                self.out.value = self._value(next(events), events, ())
        if self.problems:
            raise Unreadable(self.problems)
        return self.out

    def _value(self, event: Any, events: Iterator[Any], path: Path) -> Any:
        before = self.nodes
        self._count(1, event)
        self.out.places.setdefault(path, _mark(event))
        if isinstance(event, AliasEvent):
            if event.anchor not in self.anchors:
                self._stop(
                    f"Nothing before this line is marked &{event.anchor}, so *{event.anchor} has no meaning",
                    event,
                )
            value, size = self.anchors[event.anchor]
            self._count(size, event)
            return value
        if isinstance(event, ScalarEvent):
            value = self._scalar(event, path)
        else:
            if len(path) >= MAX_DEPTH:
                self._stop(f"The file is nested more than {MAX_DEPTH} levels deep", event)
            kind = "map" if isinstance(event, MappingStartEvent) else "seq"
            if event.tag not in (None, "!", _TAG + kind):
                self._tag(event, path)
            value = (
                self._map(events, path) if isinstance(event, MappingStartEvent) else self._list(events, path)
            )
        if event.anchor:
            self.anchors[event.anchor] = (value, self.nodes - before)
        return value

    def _map(self, events: Iterator[Any], path: Path) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for event in events:
            if isinstance(event, MappingEndEvent):
                break
            if not isinstance(event, ScalarEvent):
                self._stop("The name of a setting has to be one word, not a list or a group", event)
            assert isinstance(event, ScalarEvent)
            self._count(1, event)
            # Always the text as written: a condition may be called 1 or yes.
            name = event.value
            here = (*path, name)
            if name in out:
                first = self.out.places[here][0]
                self._note(f"{show(here)}: is here twice. The first is on line {first}", event, here)
                here = (*path, name, "again")  # read on, without moving the first one's place
            elif self._storable(name, event, path):
                self.out.places[here] = _mark(event)
            value = self._value(next(events), events, here)
            out.setdefault(name, value)
        return out

    def _list(self, events: Iterator[Any], path: Path) -> list[Any]:
        out: list[Any] = []
        for event in events:
            if isinstance(event, SequenceEndEvent):
                break
            if not isinstance(event, SequenceStartEvent | MappingStartEvent | ScalarEvent | AliasEvent):
                break
            out.append(self._value(event, events, (*path, len(out))))
        return out

    def _scalar(self, event: ScalarEvent, path: Path) -> Any:
        text = event.value
        self._storable(text, event, path)
        self.out.raw[path] = text
        kind = "str"
        if event.tag not in (None, "!"):
            kind = event.tag.removeprefix(_TAG)
            if kind not in ("str", "int", "float", "bool", "null"):
                self._tag(event, path)
                return None
        elif event.implicit[0]:
            kind = ""
        if kind == "str":
            return text
        if _NOT_FINITE.fullmatch(text):
            self._note(f"{show(path)}: numbers must be finite", event, path)
            return None
        if len(text) > 100 and _INT.fullmatch(text):
            self._note(f"{show(path)}: this number is too long", event, path)
            return None
        value = plain(text)
        if kind == "float" and isinstance(value, int) and not isinstance(value, bool):
            return float(value)
        if kind and type(value).__name__.replace("NoneType", "null") != kind:
            self._note(f"{show(path)}: {text!r} is not what the tag !!{kind} says", event, path)
        return value

    def _storable(self, text: str, event: Any, path: Path) -> bool:
        """Postgres takes neither NUL nor half a surrogate pair."""
        if "\0" in text or any("\ud800" <= c <= "\udfff" for c in text):
            self._note(f"{show(path)}: holds a character that cannot be stored", event, path)
            return False
        return True

    def _count(self, n: int, event: Any) -> None:
        self.nodes += n
        if self.nodes > MAX_NODES:
            self._stop(
                f"The file has more than {MAX_NODES:,} values. A plan needs a few hundred at most", event
            )

    def _tag(self, event: Any, path: Path) -> None:
        self._note(
            f"{show(path)}: a plan file has no tags such as {event.tag[:40]}. Leave it out", event, path
        )

    def _note(self, text: str, event: Any, path: Path) -> None:
        line, column = _mark(event)
        self.problems.append(Problem(text, show(path) or None, line, column))

    def _stop(self, text: str, event: Any) -> NoReturn:
        line, column = _mark(event)
        raise Unreadable([*self.problems, Problem(text, None, line, column)])


def _mark(event: Any) -> Place:
    return event.start_mark.line + 1, event.start_mark.column + 1


def _at(text: str, position: int) -> Place:
    before = text[:position]
    return before.count("\n") + 1, position - (before.rfind("\n") + 1) + 1


def _syntax(text: str, exc: yaml.MarkedYAMLError) -> list[Problem]:
    """PyYAML's complaint in plain words. Reading stops at the first one, so there is only that."""
    mark = exc.problem_mark or exc.context_mark
    if mark is None:
        return [Problem(f"This is not YAML: {exc.problem}")]
    line, column = mark.line + 1, mark.column + 1
    said, context = exc.problem or "", exc.context or ""
    if "\\t" in said:
        lines = text.splitlines()
        tabs = [i for i, one in enumerate(lines, 1) if "\t" in one[: len(one) - len(one.lstrip())]]
        words = "This line is indented with a tab. YAML takes spaces only"
        return [Problem(words, None, i, 1) for i in tabs] or [Problem(words, None, line, column)]
    opened = f"opened on line {exc.context_mark.line + 1}" if exc.context_mark else ""
    if "quoted scalar" in context:
        words = (
            f"A quote {opened} is never closed" if "end of stream" in said else f"In the quoted text: {said}"
        )
    elif "flow sequence" in context:
        words = f"The list {opened} is not closed with ], or a comma is missing before this"
    elif "flow mapping" in context:
        words = f"The group {opened} is not closed with }}, or a comma is missing before this"
    elif "mapping values are not allowed" in said:
        words = (
            "There is a colon here that no name belongs to. Either the line is indented differently from "
            "the ones above it, or a text with a colon in it needs quotes"
        )
    elif "expected <block end>" in said or "document start" in said:
        words = (
            "This line does not line up with the ones above it. "
            "The lines of one group start in the same column"
        )
    elif "could not find expected ':'" in said:
        words = "A name needs a colon and a space after it, as in `rounds: 5`"
    elif "alias" in context or "anchor" in context:
        words = "A text that starts with & or * needs quotes"
    elif "cannot start any token" in said:
        words = f"A text cannot start with this character without quotes: {said}"
    else:
        words = f"This is not YAML: {said}"
    return [Problem(words, None, line, column)]
