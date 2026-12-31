"""``python -m argus.research.alive``: the health check of the lab-worker container.

The worker listens on no port, so its heartbeat row is the only sign of life. This runs every few
seconds beside a trial, so it imports nothing but SQLAlchemy.
"""

from __future__ import annotations

import asyncio
import os
import socket
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import DateTime, String, column, select, table
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

FRESH_S = 60  # as on the Features page: the worker reports every ten seconds
_WORKERS = table("lab_workers", column("worker_id", String), column("seen_at", DateTime(timezone=True)))


async def reporting(url: str, host: str | None = None) -> bool:
    """Whether a worker of this host (its container) reported within the last minute."""
    name = (host or socket.gethostname())[:60] + "-"
    fresh = datetime.now(UTC) - timedelta(seconds=FRESH_S)
    query = select(_WORKERS.c.worker_id).where(
        _WORKERS.c.seen_at > fresh, _WORKERS.c.worker_id.startswith(name, autoescape=True)
    )
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            return (await conn.execute(query.limit(1))).first() is not None
    finally:
        await engine.dispose()


async def check() -> int:
    try:
        ok = await reporting(os.environ["ARGUS_DATABASE_URL"])
    except Exception as exc:
        # The type only: a driver's message may quote the connection it was given.
        print(f"lab-worker: the database cannot be asked ({type(exc).__name__})", file=sys.stderr)
        return 1
    if not ok:
        print(f"lab-worker: no heartbeat within {FRESH_S} s", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(check()))
