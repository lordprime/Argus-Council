"""Downloads that the web pages start: in this process, a few at a time, forgotten when it restarts.

A file is either whole or not there, so a download that a restart cuts short is simply asked for again."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from argus.core.logging import get_logger
from argus.db.base import utcnow
from argus.research.datasets import DatasetError
from argus.research.datasets.registry import by_hand, entry, fetch, not_the_file
from argus.research.offload import Offload

log = get_logger(__name__)
SLOTS = 2  # downloads at once


class FetchJob(BaseModel):
    name: str
    state: Literal["waiting", "running", "done", "failed", "by_hand"]
    bytes: int = 0
    total: int | None = None
    sha256: str | None = None
    known: bool | None = None  # None: no checksum is known, so the protocol has to name this one
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class Fetches:
    """The newest download of each benchmark. One name is never downloaded twice at once."""

    def __init__(self, slots: int = SLOTS) -> None:
        self.jobs: dict[str, FetchJob] = {}
        self._offload = Offload(slots)

    def start(self, names: Iterable[str], data_dir: str) -> list[FetchJob]:
        return [self._start(name, data_dir) for name in names]

    def _start(self, name: str, data_dir: str) -> FetchJob:
        e = entry(name)
        job = self.jobs.get(name)
        if job is not None and job.state in ("waiting", "running"):
            return job
        if not e.fetchable:
            job = self.jobs[name] = FetchJob(name=name, state="by_hand", error=by_hand(e))
            return job
        job = self.jobs[name] = FetchJob(name=name, state="waiting")
        self._offload.start(name, 1, f"{name} is being downloaded already", lambda: _run(job, data_dir))
        return job

    async def settled(self) -> None:
        """Wait until no download is under way."""
        await self._offload.settled()


def _run(job: FetchJob, data_dir: str) -> None:
    """In a thread. The fields that a reader waits for are written last."""

    def progress(done: int, total: int | None) -> None:
        job.bytes, job.total = done, total

    job.started_at, job.state = utcnow(), "running"
    error = None
    try:
        found = fetch(job.name, data_dir=data_dir, progress=progress)
        job.bytes, job.sha256, job.known = found.size, found.sha256, found.known
        if found.known is False:
            error = not_the_file(found)
    except DatasetError as exc:
        error = str(exc)
    except OSError as exc:
        error = f"{job.name}: the file could not be written ({exc.strerror or type(exc).__name__})"
    except Exception as exc:
        log.warning("lab.fetch_failed", dataset=job.name, error=f"{type(exc).__name__}: {exc}"[:300])
        error = f"{job.name}: the download failed ({type(exc).__name__})"
    job.error, job.finished_at = error, utcnow()
    job.state = "done" if error is None else "failed"
