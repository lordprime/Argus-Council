"""Short-term working memory: a bounded, private scratchpad per agent per run.

An agent keeps notes for itself with ``scratchpad_write`` (``argus.tools.memory``); a compact view
is put into its system prompt on every turn (``AgentRunner._system_prompt``), so the notes survive
context condensing and stay in front of the agent without a tool call. It lives in the run's
``RunContext`` only: nothing is stored, and other members never see it.

This follows MemGPT's working context (Packer et al., 2023, arXiv:2310.08560): a fixed-size block
the agent edits through function calls, with evicted content folded into a recursive summary. Here
the fold is deterministic, without a model call: when the pad holds more than ``max_entries`` notes
or ``max_chars`` characters, the oldest notes are replaced by their headline (first line or first
sentence) in a rolling summary, itself bounded to ``summary_chars`` (oldest headlines first out).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from argus.knowledge.memory import headline

DEFAULT_ENTRIES = 24
DEFAULT_CHARS = 4_000
SUMMARY_CHARS = 800
ENTRY_CHARS = 1_000  # one note
VIEW_ENTRY_CHARS = 240  # one note as the prompt shows it; scratchpad_read gives the full text
HEADLINE_CHARS = 120


@dataclass
class Entry:
    id: int
    text: str
    key: str = ""


@dataclass
class Scratchpad:
    max_entries: int = DEFAULT_ENTRIES
    max_chars: int = DEFAULT_CHARS
    summary_chars: int = SUMMARY_CHARS
    entries: list[Entry] = field(default_factory=list)
    summary: list[str] = field(default_factory=list)  # headlines of folded notes, oldest first
    dropped: int = 0  # folded notes whose headline no longer fits the summary
    folded: int = 0  # notes folded in all
    _next: int = 1

    # ------------------------------------------------------------ edit
    def write(self, text: str, *, key: str = "", entry: int | None = None) -> Entry:
        """Add a note, or replace note ``entry`` (by number) or the note with ``key``. A replaced
        note moves to the newest place. Overflow folds the oldest notes into the summary."""
        text = text.strip()[:ENTRY_CHARS]
        if not text:
            raise ValueError("A scratchpad note needs text")
        key = key.strip()[:60]
        old = self.find(entry=entry, key=key) if entry is not None or key else None
        if entry is not None and old is None:
            raise KeyError(f"No scratchpad note #{entry}")
        if old is not None:
            self.entries.remove(old)
            new = Entry(old.id, text, key or old.key)
        else:
            new = Entry(self._next, text, key)
            self._next += 1
        self.entries.append(new)
        self._fold()
        return new

    def remove(self, *, key: str = "", entry: int | None = None) -> Entry:
        old = self.find(entry=entry, key=key.strip())
        if old is None:
            raise KeyError("No such scratchpad note")
        self.entries.remove(old)
        return old

    def clear(self) -> None:
        self.entries.clear()
        self.summary.clear()
        self.dropped = 0

    def find(self, *, entry: int | None = None, key: str = "") -> Entry | None:
        for e in self.entries:
            if (entry is not None and e.id == entry) or (key and e.key == key):
                return e
        return None

    def chars(self) -> int:
        return sum(len(e.text) for e in self.entries)

    def _fold(self) -> None:
        # Keep at least the newest note, whatever its size (it is already capped at ENTRY_CHARS).
        while len(self.entries) > 1 and (
            len(self.entries) > self.max_entries or self.chars() > self.max_chars
        ):
            gone = self.entries.pop(0)
            self.folded += 1
            line = headline(gone.text, HEADLINE_CHARS)
            self.summary.append(f"{gone.key}: {line}" if gone.key else line)
        while self.summary and sum(len(s) + 3 for s in self.summary) > self.summary_chars:
            self.summary.pop(0)
            self.dropped += 1

    # ------------------------------------------------------------ read
    def __bool__(self) -> bool:
        return bool(self.entries or self.summary)

    def _label(self, e: Entry) -> str:
        return f"#{e.id}" + (f" [{e.key}]" if e.key else "")

    def render(self, *, entry_chars: int | None = None) -> str:
        """The pad as text: the folded summary, then each note, oldest first. ``entry_chars`` clips
        each note (the prompt view); ``None`` gives the full text."""
        lines: list[str] = []
        if self.summary or self.dropped:
            older = f" (+{self.dropped} older not shown)" if self.dropped else ""
            lines.append(f"Earlier notes, folded{older}:")
            lines.extend(f"- {s}" for s in self.summary)
        for e in self.entries:
            text = e.text
            if entry_chars is not None and len(text) > entry_chars:
                text = text[: entry_chars - 1].rstrip() + "…"
            lines.append(f"{self._label(e)} {text}")
        return "\n".join(lines)

    def prompt_view(self) -> str:
        """The compact view put into the agent's prompt each turn ("" when the pad is empty)."""
        if not self:
            return ""
        return (
            "\nYour scratchpad (private working notes for this run; edit with scratchpad_write, "
            "full text with scratchpad_read):\n" + self.render(entry_chars=VIEW_ENTRY_CHARS)
        )

    def snapshot(self) -> dict[str, Any]:
        return {
            "entries": [{"id": e.id, "key": e.key, "text": e.text} for e in self.entries],
            "summary": list(self.summary),
            "folded": self.folded,
            "chars": self.chars(),
        }


def scratchpad_for(ctx: Any, member_id: str) -> Scratchpad:
    """The member's scratchpad in this run, created on first use with the run's limits
    (``Guardrails.memory``)."""
    pads: dict[str, Scratchpad] = ctx.scratchpads
    pad = pads.get(member_id)
    if pad is None:
        policy = getattr(ctx.engine.rails, "memory", None)
        pad = pads[member_id] = Scratchpad(
            max_entries=getattr(policy, "scratchpad_entries", DEFAULT_ENTRIES),
            max_chars=getattr(policy, "scratchpad_chars", DEFAULT_CHARS),
        )
    return pad
