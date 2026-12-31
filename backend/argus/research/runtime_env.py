"""What a worker needs outside the API: database, model router and run manager, built from the same
settings the API reads."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import inspect, select

from argus.cache.store import RedisBackend, build_cache, redis_client
from argus.core.config import Settings
from argus.core.errors import ArgusError
from argus.db.models import User
from argus.db.session import Database
from argus.providers.types import CompletionRequest, Usage
from argus.research import (
    seams,
    tables,  # noqa: F401  (registers the Lab's tables, so SQLite gets them)
)
from argus.runtime.events import build_broker
from argus.services.features import FeatureSwitches
from argus.services.llm import LLMRouter

LOCAL_USER = "lab@localhost"


@dataclass
class Meter:
    """What the model calls of one attempt have cost so far, also when the attempt then fails."""

    usage: Usage = field(default_factory=Usage)
    open_calls: int = 0  # sent and not answered: what they cost is not known


METER: ContextVar[Meter | None] = ContextVar("lab_meter", default=None)


class MeteredRouter(LLMRouter):
    """The model router, with two differences for the Lab.

    It adds each response to the current attempt's :class:`Meter` (a context variable, so tasks the
    attempt starts are counted too). And it never answers from the response cache, which would copy
    one answer into several trials.
    """

    def _cacheable(self, req: CompletionRequest) -> bool:
        return False

    async def complete(self, *args: Any, **kwargs: Any) -> Any:
        meter = METER.get()
        if meter is None:
            return await super().complete(*args, **kwargs)
        meter.open_calls += 1
        try:
            response = await super().complete(*args, **kwargs)
        except Exception:
            meter.open_calls -= 1
            raise
        meter.open_calls -= 1
        meter.usage += response.usage
        return response

    async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        meter = METER.get()
        if meter is None:
            async for event in super().stream(*args, **kwargs):
                yield event
            return
        meter.open_calls += 1
        try:
            async for event in super().stream(*args, **kwargs):
                if event.type == "done" and event.response:
                    meter.open_calls -= 1
                    meter.usage += event.response.usage
                yield event
        except Exception:
            meter.open_calls = max(0, meter.open_calls - 1)
            raise


@dataclass
class LabRuntime:
    """The parts of the application a :class:`argus.research.worker.Worker` uses."""

    settings: Settings
    db: Database
    llm: LLMRouter
    runs: Any

    @property
    def sessionmaker(self) -> Any:
        return self.db.sessionmaker


class SchemaMissing(ArgusError):
    code = "lab_schema_missing"


async def prepare_schema(db: Database) -> None:
    """SQLite gets its tables here. Postgres is migrated by Alembic, so there a gap is an error."""
    if db.engine.dialect.name == "sqlite":
        await db.create_all()
        return
    async with db.engine.connect() as conn:
        there = await conn.run_sync(lambda c: inspect(c).has_table("lab_trials"))
    if not there:
        raise SchemaMissing("The database has no Lab tables yet. Run: alembic upgrade head")


@asynccontextmanager
async def lab_runtime(settings: Settings) -> AsyncIterator[LabRuntime]:
    """Build everything, hand it over, and close it again."""
    db = Database(settings)
    try:
        await prepare_schema(db)
        cache = await build_cache(
            settings.redis_url,
            settings.cache_default_ttl,
            socket_timeout=settings.redis_socket_timeout_s,
            connect_timeout=settings.redis_connect_timeout_s,
        )
        llm = MeteredRouter(settings, cache, sessionmaker=db.sessionmaker)
        features = FeatureSwitches(settings, db.sessionmaker)
        await features.refresh()
        # With Redis the web interface can follow a lab run live, as it does its own runs.
        pubsub = (
            redis_client(settings.redis_url, connect_timeout=settings.redis_connect_timeout_s)
            if isinstance(cache.backend, RedisBackend) and settings.redis_url
            else None
        )
        broker = build_broker(pubsub)
        # No CLI agents on this router: their hidden prompts and versions cannot be pinned.
        runs = seams.run_manager(settings, db.sessionmaker, broker, llm, features=features)
        try:
            yield LabRuntime(settings, db, llm, runs)
        finally:
            await runs.shutdown()
            await broker.close()
            await llm.aclose()
            await cache.close()
            if pubsub is not None:
                await pubsub.aclose()
    finally:
        await db.dispose()


async def pick_owner(sessionmaker: Any, email: str | None = None) -> uuid.UUID:
    """Who owns the study: the account given, else the only administrator, else a local account.

    The local account exists so that a plain SQLite file works at once. It has no password and is
    inactive, so nobody can sign in with it.
    """
    async with sessionmaker() as s:
        if email:
            found = (await s.execute(select(User.id).where(User.email == email.lower()))).scalar()
            if found is None:
                raise ArgusError(f"No account has the email {email}")
            return found
        admins = (await s.execute(select(User.id).where(User.role == "admin").limit(2))).scalars().all()
        if len(admins) == 1:
            return admins[0]
        if admins:
            raise ArgusError("There are several administrators. Say who owns the study with --owner EMAIL")
        local = (await s.execute(select(User.id).where(User.email == LOCAL_USER))).scalar()
        if local is not None:
            return local
        user = User(
            email=LOCAL_USER,
            display_name="Local lab",
            password_hash="!",  # noqa: S106 - not a hash, so no password matches it
            role="member",
            is_active=False,
        )
        s.add(user)
        await s.commit()
        return user.id
