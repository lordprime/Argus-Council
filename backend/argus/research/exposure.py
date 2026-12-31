"""Keeps the prompt of every model call of a lab run (plan, hook H5).

Give a run ``PromptSink(sessionmaker)`` as ``ctx.extra["prompt_sink"]``; ``argus.runtime.exposure``
calls it right before each model call and writes the events that say what was in the prompt.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from argus.providers.types import Message, ToolSpec
from argus.research.blobs import get_blob, put_blob

PROMPT = "prompt"  # LabBlob.kind


class PromptSink:
    """Stores prompts as blobs, each text once however many calls sent it."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self.sessionmaker = sessionmaker

    async def record(self, call_id: str, messages: bytes, sources: dict[str, list[str]]) -> str:
        """Store the prompt of ``call_id`` (messages and tools, as one canonical text) and return its
        SHA-256. Committed at once: a call is never made on the strength of a rolled-back record."""
        async with self.sessionmaker() as s:
            key = await put_blob(s, messages, PROMPT)
            await s.commit()
        return key


async def read_prompt(s: AsyncSession, sha256: str) -> tuple[list[Message], list[ToolSpec]] | None:
    """The messages and tools stored under ``sha256``, ready to be sent again."""
    raw = await get_blob(s, sha256)
    if raw is None:
        return None
    prompt: dict[str, Any] = json.loads(raw)
    return (
        [Message.model_validate(m) for m in prompt["messages"]],
        [ToolSpec.model_validate(t) for t in prompt["tools"]],
    )
