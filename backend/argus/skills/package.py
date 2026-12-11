"""Skill packages: a ``SKILL.md`` (YAML frontmatter + instructions) plus bundled text resources.

Follows the open Agent Skills layout. Agents always see each skill's *name and
description*; the full instructions and resources load only when an agent
calls ``use_skill`` (progressive disclosure keeps context small).
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9\-]{0,63}$")
MAX_DESCRIPTION_WORDS = 20_000
MAX_DESCRIPTION = 200_000  # characters; generous so the word limit is what applies
MAX_BODY = 400_000  # characters of SKILL.md, room for a full-length description plus instructions
MAX_FILE = 512 * 1024
MAX_FILES = 64
MAX_TOTAL = 4 * 1024 * 1024
_TEXT_SUFFIXES = {
    ".md",
    ".txt",
    ".py",
    ".js",
    ".ts",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".tex",
    ".bib",
    ".csv",
    ".html",
    ".css",
    ".sh",
    ".sql",
    ".cfg",
    ".ini",
    ".rst",
    ".jinja",
    ".j2",
    ".xml",
    ".svg",
}


class SkillError(ValueError):
    """A problem with a skill the author can fix. ``message`` is written for them and safe to return."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass
class SkillPackage:
    name: str
    description: str
    body: str
    version: str = "1.0.0"
    allowed_tools: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)  # relative path -> text content

    @property
    def frontmatter(self) -> dict[str, Any]:
        fm: dict[str, Any] = {"name": self.name, "description": self.description}
        if self.version:
            fm["version"] = self.version
        if self.allowed_tools:
            fm["allowed-tools"] = self.allowed_tools
        if self.metadata:
            fm["metadata"] = self.metadata
        return fm

    def render(self) -> str:
        head = yaml.safe_dump(self.frontmatter, sort_keys=False, allow_unicode=True).strip()
        return f"---\n{head}\n---\n\n{self.body.strip()}\n"


def split_frontmatter(text: str) -> tuple[str, str] | None:
    """``(frontmatter, body)`` of a document opening with a ``---`` line and closing with another.

    A line scan rather than a regex: a lazy ``(.*?)`` with ``\\s*`` around the fences backtracks
    quadratically on input such as ``---`` followed by many ``\\n `` pairs."""
    lines = text.removeprefix("﻿").split("\n")
    if lines[0].rstrip() != "---":
        return None
    for i in range(2, len(lines)):
        if lines[i].rstrip() == "---":
            return "\n".join(lines[1:i]), "\n".join(lines[i + 1 :])
    return None


class _NoAliasLoader(yaml.SafeLoader):
    """A safe loader that refuses YAML anchors and aliases.

    ``safe_load`` still expands aliases, so a few hundred bytes of nested ``&a``/``*a`` references
    (a "billion laughs" document) grow into gigabytes once the value is stringified. Frontmatter
    never needs them, so they are rejected outright.
    """

    def compose_node(self, parent, index):  # type: ignore[no-untyped-def]
        if self.check_event(yaml.AliasEvent):
            event = self.peek_event()
            raise yaml.composer.ComposerError(
                None, None, "anchors and aliases are not allowed in frontmatter", event.start_mark
            )
        event = self.peek_event()
        if getattr(event, "anchor", None):
            raise yaml.composer.ComposerError(
                None, None, "anchors and aliases are not allowed in frontmatter", event.start_mark
            )
        return super().compose_node(parent, index)


# Upper bound on the serialised size of ``metadata`` kept with a skill.
MAX_METADATA = 16_000


def _scalar(fm: dict[str, Any], key: str, default: str = "") -> str:
    value = fm.get(key)
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        raise SkillError(f"{key} must be text, not a {'mapping' if isinstance(value, dict) else 'list'}")
    return str(value)


def parse_skill_md(text: str) -> SkillPackage:
    if len(text) > MAX_BODY:
        raise SkillError(f"SKILL.md is too large (at most {MAX_BODY:,} characters)")
    parts = split_frontmatter(text)
    if parts is None:
        raise SkillError("SKILL.md must start with YAML frontmatter delimited by '---'")
    head, body = parts
    try:
        fm = yaml.load(head, Loader=_NoAliasLoader) or {}  # noqa: S506 - a SafeLoader subclass
    except yaml.YAMLError as exc:
        # The parser's own text quotes the input back; keep only what it found and where.
        problem = getattr(exc, "problem", None)
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 2}, column {mark.column + 1}" if mark else ""
        raise SkillError(f"Invalid YAML frontmatter{where}" + (f": {problem}" if problem else "")) from exc
    if not isinstance(fm, dict):
        raise SkillError("Frontmatter must be a mapping")
    name = _scalar(fm, "name").strip()
    description = _scalar(fm, "description").strip()
    if not NAME_RE.match(name):
        raise SkillError("name must be 1-64 chars of lowercase letters, digits and hyphens")
    if not description:
        raise SkillError("description is required (it tells agents when to use the skill)")
    if len(description.split()) > MAX_DESCRIPTION_WORDS:
        raise SkillError(f"description must be at most {MAX_DESCRIPTION_WORDS:,} words")
    if len(description) > MAX_DESCRIPTION:
        raise SkillError(f"description must be at most {MAX_DESCRIPTION:,} characters")
    tools = fm.get("allowed-tools") or fm.get("allowed_tools") or []
    if isinstance(tools, str):
        tools = [t.strip() for t in tools.split(",") if t.strip()]
    if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
        raise SkillError("allowed-tools must be a list of tool names")
    body = body.strip()
    if not body:
        raise SkillError("SKILL.md needs instructions after the frontmatter")
    meta = fm.get("metadata") if isinstance(fm.get("metadata"), dict) else {}
    if len(repr(meta)) > MAX_METADATA:
        raise SkillError(f"metadata is too large (at most {MAX_METADATA:,} characters)")
    return SkillPackage(
        name=name,
        description=description,
        body=body,
        version=(_scalar(fm, "version").strip() or "1.0.0")[:40],
        allowed_tools=tools,
        metadata=meta,
    )


def _safe_relpath(path: str) -> str:
    p = PurePosixPath(path.replace("\\", "/"))
    if p.is_absolute() or ".." in p.parts or not p.parts or any(part.startswith(".") for part in p.parts):
        raise SkillError(f"Unsafe or hidden path in skill: {path}")
    return str(p)


def validate_files(files: dict[str, str]) -> dict[str, str]:
    if len(files) > MAX_FILES:
        raise SkillError(f"A skill may bundle at most {MAX_FILES} files")
    out: dict[str, str] = {}
    total = 0
    for path, content in files.items():
        rel = _safe_relpath(path)
        if rel == "SKILL.md":
            continue
        if PurePosixPath(rel).suffix.lower() not in _TEXT_SUFFIXES:
            raise SkillError(f"Unsupported file type in skill: {rel}")
        size = len(content.encode())
        if size > MAX_FILE:
            raise SkillError(f"{rel} exceeds {MAX_FILE // 1024} KiB")
        total += size
        out[rel] = content
    if total > MAX_TOTAL:
        raise SkillError("Skill bundle is too large")
    return out


def load_zip(data: bytes) -> SkillPackage:
    """Load a skill from a zip archive (SKILL.md at the root or inside one top-level folder)."""
    if len(data) > MAX_TOTAL * 2:
        raise SkillError("Archive is too large")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise SkillError("Not a valid zip archive") from exc
    infos = [i for i in zf.infolist() if not i.is_dir()]
    if len(infos) > MAX_FILES + 1:
        raise SkillError("Too many files in archive")
    if sum(i.file_size for i in infos) > MAX_TOTAL:  # guards against zip bombs before extraction
        raise SkillError("Archive expands beyond the size limit")
    names = [i.filename for i in infos]
    skill_md = next(
        (
            n
            for n in names
            if PurePosixPath(n).name == "SKILL.md"
            and len(PurePosixPath(n).parts) <= 2
            and not n.startswith("__MACOSX/")
        ),
        None,
    )
    if skill_md is None:
        raise SkillError("Archive must contain SKILL.md")
    prefix = str(PurePosixPath(skill_md).parent)
    prefix = "" if prefix == "." else prefix + "/"
    files: dict[str, str] = {}
    pkg: SkillPackage | None = None
    for info in infos:
        if info.filename.startswith("__MACOSX/") or PurePosixPath(info.filename).name.startswith("._"):
            continue
        if prefix and not info.filename.startswith(prefix):
            raise SkillError("All files must live under the skill folder")
        rel = info.filename[len(prefix) :]
        raw = zf.read(info)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SkillError(f"{rel} is not UTF-8 text") from exc
        if rel == "SKILL.md":
            pkg = parse_skill_md(text)
        else:
            files[rel] = text
    if pkg is None:  # e.g. the only SKILL.md was AppleDouble metadata
        raise SkillError("Archive must contain SKILL.md")
    pkg.files = validate_files(files)
    return pkg


def load_dir(root: Path) -> SkillPackage:
    pkg = parse_skill_md((root / "SKILL.md").read_text(encoding="utf-8"))
    files = {
        str(p.relative_to(root).as_posix()): p.read_text(encoding="utf-8")
        for p in sorted(root.rglob("*"))
        if p.is_file()
        and p.name != "SKILL.md"
        and not any(part.startswith(".") for part in p.relative_to(root).parts)
    }
    pkg.files = validate_files(files)
    return pkg
