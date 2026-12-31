"""A scratch Postgres database per migration test, so a test never touches the suite's own schema."""

from __future__ import annotations

import asyncio
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command

URL = os.environ.get("ARGUS_TEST_DATABASE_URL", "")
needs_postgres = pytest.mark.skipif(
    not URL.startswith("postgresql"), reason="needs Postgres: set ARGUS_TEST_DATABASE_URL"
)
_SCRIPTS = Path(__file__).resolve().parents[2] / "alembic"


class ScratchDb:
    """A new, empty database on the test server. Sync on purpose: Alembic runs its own event loop."""

    def __init__(self) -> None:
        self.name = f"argus_mig_{uuid.uuid4().hex[:12]}"
        self.url = make_url(URL).set(database=self.name).render_as_string(hide_password=False)
        # No ini file: reading one would reconfigure logging for every test after this one.
        self.config = Config()
        self.config.set_main_option("script_location", str(_SCRIPTS))
        self.config.set_main_option("sqlalchemy.url", self.url.replace("%", "%%"))

    def _admin(self, sql: str) -> None:
        async def go() -> None:
            engine = create_async_engine(URL, isolation_level="AUTOCOMMIT")
            async with engine.connect() as conn:
                await conn.execute(text(sql))
            await engine.dispose()

        asyncio.run(go())

    def create(self) -> None:
        self._admin(f'CREATE DATABASE "{self.name}"')

    def drop(self) -> None:
        self._admin(f'DROP DATABASE IF EXISTS "{self.name}" WITH (FORCE)')

    def upgrade(self, rev: str = "head") -> None:
        command.upgrade(self.config, rev)

    def downgrade(self, rev: str) -> None:
        command.downgrade(self.config, rev)

    def check(self) -> None:
        command.check(self.config)

    def execute(self, sql: str, **params: Any) -> list[Any]:
        """Run one statement in its own transaction; the rows, if it returns any."""

        async def go() -> list[Any]:
            engine = create_async_engine(self.url)
            try:
                async with engine.begin() as conn:
                    res = await conn.execute(text(sql), params)
                    return list(res.mappings()) if res.returns_rows else []
            finally:
                await engine.dispose()

        return asyncio.run(go())
