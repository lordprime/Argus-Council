"""Work that takes a processor for seconds, kept away from the event loop and within limits.

Threads are daemons: a server that is told to stop does not wait for a simulation to end.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

from argus.core.errors import RateLimited
from argus.core.logging import get_logger

log = get_logger(__name__)

SLOTS = 2  # at once in this process, whoever asks


class Offload:
    """The heavy jobs of one process. ``turn`` limits one account, ``run`` limits all of them."""

    def __init__(self, slots: int = SLOTS) -> None:
        self._slots = asyncio.Semaphore(slots)
        self._taken: Counter[Any] = Counter()
        self._jobs: set[asyncio.Task[Any]] = set()

    @contextlib.contextmanager
    def turn(self, key: Any, limit: int, message: str) -> Iterator[None]:
        """Hold one of ``key``'s places, or raise :class:`RateLimited` when all are taken."""
        if self._taken[key] >= limit:
            raise RateLimited(message)
        self._taken[key] += 1
        try:
            yield
        finally:
            self._taken[key] -= 1
            if not self._taken[key]:
                del self._taken[key]

    def start[T](
        self,
        key: Any,
        limit: int,
        message: str,
        fn: Callable[[], T],
        then: Callable[[T], Awaitable[Any]] | None = None,
    ) -> asyncio.Task[T]:
        """``fn()`` in a thread, then ``then`` with what it gave, as a task that need not be awaited.

        The place stays taken until the thread is done, also when whoever asked is gone: a dropped
        request must not make room for the next one.
        """
        turn = self.turn(key, limit, message)
        turn.__enter__()  # here and not in the task, so that the refusal reaches the caller

        async def job() -> T:
            async with self._slots:
                result = await in_thread(fn)
            if then is not None:
                await then(result)
            return result

        task = asyncio.create_task(job())
        self._jobs.add(task)

        def ended(done: asyncio.Task[T]) -> None:
            self._jobs.discard(done)
            turn.__exit__(None, None, None)
            if not done.cancelled() and (exc := done.exception()) is not None:
                log.warning("lab.offload_failed", job=str(key), error=f"{type(exc).__name__}: {exc}"[:300])

        task.add_done_callback(ended)
        return task

    async def settled(self) -> None:
        """Wait until no job is left, whatever came of them."""
        while jobs := list(self._jobs):
            await asyncio.gather(*jobs, return_exceptions=True)

    async def run[T](self, key: Any, limit: int, message: str, fn: Callable[[], T]) -> T:
        return await asyncio.shield(self.start(key, limit, message, fn))


async def in_thread[T](fn: Callable[[], T]) -> T:
    """``fn()`` on a daemon thread of its own."""
    loop = asyncio.get_running_loop()
    done: asyncio.Future[T] = loop.create_future()

    def settle(result: Any, error: BaseException | None) -> None:
        if done.done():
            return
        if error is not None:
            done.set_exception(error)
        else:
            done.set_result(result)

    def work() -> None:
        result, error = None, None
        try:
            result = fn()
        except BaseException as exc:
            error = exc
        with contextlib.suppress(RuntimeError):  # the server stopped meanwhile and its loop is closed
            loop.call_soon_threadsafe(settle, result, error)

    threading.Thread(target=work, name="lab-offload", daemon=True).start()
    return await done
