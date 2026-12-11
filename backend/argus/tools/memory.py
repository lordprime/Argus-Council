"""Agent tools for short-term working memory: each member's private scratchpad for the run.

The pad itself (bounds, folding, the view put into the prompt) is ``argus.runtime.scratchpad``.
Long-term memory tools (``memory_write``, ``memory_search``) are in ``argus.tools.knowledge``.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from argus.runtime.scratchpad import ENTRY_CHARS, scratchpad_for
from argus.tools.base import Tool, ToolCallContext, ToolResult


class ScratchpadWrite(Tool):
    name = "scratchpad_write"
    # Private to the member: changes nothing the council shares, so read-only tasks may keep notes.
    read_only = True
    description = (
        "Keep a short private working note for the rest of this run (plan, open questions, partial "
        "results, decisions). Your notes are shown to you every turn and survive context condensing; "
        "other members never see them, and they are gone when the run ends (use memory_write for "
        "what later runs should know). Give a `key` (e.g. 'plan') or an `entry` number to replace a "
        "note, and `delete` to remove one or `clear` to empty the pad. When the pad is full the "
        "oldest notes are folded into one-line summaries."
    )

    class Args(BaseModel):
        text: str = Field(default="", max_length=ENTRY_CHARS)
        key: str = Field(default="", max_length=60, description="Name of a note to add or replace")
        entry: int | None = Field(default=None, ge=1, description="Number of a note to replace or delete")
        delete: bool = False
        clear: bool = False

    async def run(self, args: Args, ctx: ToolCallContext) -> ToolResult:
        pad = scratchpad_for(ctx.run, ctx.member_id)
        if args.clear:
            pad.clear()
            return ToolResult("Scratchpad cleared.", data={"entries": 0})
        try:
            if args.delete:
                if args.entry is None and not args.key.strip():
                    return ToolResult.error("Give the `key` or `entry` of the note to delete")
                gone = pad.remove(key=args.key, entry=args.entry)
                return ToolResult(f"Deleted note #{gone.id}.", data={"entries": len(pad.entries)})
            if not args.text.strip():
                return ToolResult.error("Give the note's `text` (or `delete`/`clear`)")
            folded = pad.folded
            note = pad.write(args.text, key=args.key, entry=args.entry)
        except KeyError as exc:
            return ToolResult.error(
                f"{exc.args[0]}. Notes: " + (", ".join(f"#{e.id}" for e in pad.entries) or "none")
            )
        more = pad.folded - folded
        return ToolResult(
            f"Noted #{note.id}"
            + (f" [{note.key}]" if note.key else "")
            + f" ({len(pad.entries)} notes, {pad.chars()}/{pad.max_chars} characters)"
            + (f"; folded {more} oldest note(s) into the summary" if more else ""),
            data={"entry": note.id, "key": note.key, "entries": len(pad.entries), "folded": more},
        )


class ScratchpadRead(Tool):
    name = "scratchpad_read"
    parallel_safe = True
    description = "Read your private scratchpad for this run in full (the prompt shows each note shortened)."

    class Args(BaseModel):
        pass

    async def run(self, args: Args, ctx: ToolCallContext) -> ToolResult:
        pad = scratchpad_for(ctx.run, ctx.member_id)
        if not pad:
            return ToolResult("Your scratchpad is empty.", data=pad.snapshot())
        return ToolResult(pad.render(), data=pad.snapshot())


def scratchpad_tools() -> list[Tool]:
    return [ScratchpadWrite(), ScratchpadRead()]
