from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from argus.core.config import Settings
from argus.main import create_app


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        env="test",
        # CI sets these to run the same suite against real Postgres and Redis.
        database_url=os.environ.get("ARGUS_TEST_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/argus.db"),
        redis_url=os.environ.get("ARGUS_TEST_REDIS_URL"),
        secret_key="test-secret-key-that-is-long-enough-1234567890",
        rate_limit_per_minute=10_000,
        data_dir=str(tmp_path / "data"),
        # Tests never reach the real price feed; they opt in with a stub transport.
        model_price_feed_url="",
    )


async def drop_tables(database) -> None:
    """On the shared Postgres database, leave nothing behind for the module that runs next."""
    from argus.db.base import Base

    if database.engine.dialect.name != "sqlite":
        async with database.engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)


@pytest.fixture
async def app(settings: Settings):
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app
        await _reset_state(app)


async def _reset_state(app) -> None:
    import asyncio

    from argus.cache.store import RedisBackend
    from argus.db.base import Base

    # Quiesce every writer first: on Postgres, DROP TABLE racing a live run or audit write deadlocks.
    await app.state.runs.shutdown()
    await app.state.webhooks.drain()
    await app.state.webhooks.shutdown(5)
    while pending := [t for t in app.state.background if not t.done()]:
        await asyncio.gather(*pending, return_exceptions=True)
    await app.state.db.engine.dispose()
    async with app.state.db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    if isinstance(app.state.cache.backend, RedisBackend):
        await app.state.cache.backend.client.flushdb()


@pytest.fixture
async def client(app) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def register_and_login(client: AsyncClient, email: str = "admin@example.com") -> dict[str, str]:
    pw = "correct horse battery staple"
    r = await client.post("/api/v1/auth/register", json={"email": email, "password": pw})
    assert r.status_code == 201, r.text
    r = await client.post("/api/v1/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
async def auth(client: AsyncClient) -> dict[str, str]:
    return await register_and_login(client)
