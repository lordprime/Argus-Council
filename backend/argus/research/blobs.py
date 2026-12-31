"""Prompts and raw outputs, stored once per content hash and compressed."""

from __future__ import annotations

import hashlib
import zlib
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from argus.research.tables import LabBlob


def sha256_text(text: str | bytes) -> str:
    return hashlib.sha256(text if isinstance(text, bytes) else text.encode()).hexdigest()


async def put_blob(s: AsyncSession, content: str | bytes, kind: str) -> str:
    """Store ``content`` (in the caller's transaction) and return its hash."""
    raw = content if isinstance(content, bytes) else content.encode()
    key = sha256_text(raw)
    if await s.get(LabBlob, key) is not None:
        return key
    try:
        async with s.begin_nested():
            s.add(LabBlob(sha256=key, kind=kind, size=len(raw), data=zlib.compress(raw, 6)))
    except IntegrityError:  # another worker stored the same content first
        pass
    return key


async def get_blob(s: AsyncSession, key: str) -> bytes | None:
    row: Any = await s.get(LabBlob, key)
    return None if row is None else zlib.decompress(row.data)
