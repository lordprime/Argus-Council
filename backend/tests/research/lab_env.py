"""A small Lab for tests: a database, an owner, the scripted pack's study and a clock."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from argus.core.config import Settings
from argus.db.base import Base
from argus.db.models import User
from argus.db.session import Database
from argus.research import (
    seams,
    stages,
    tables,  # noqa: F401  (registers the Lab's tables)
)
from argus.research.manifest import Manifest, canonical, digest
from argus.research.tables import LabAttempt, LabProtocol, LabScore, LabStage, LabStudy, LabTrial
from argus.research.worker import Worker
from tests.research import scripted_pack

COMMIT = "c" * 40


class Clock:
    """Time that moves only when a test says so."""

    def __init__(self) -> None:
        self.at = datetime(2027, 1, 4, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.at

    def tick(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)

    async def sleep(self, seconds: float) -> None:
        self.tick(seconds)

    async def stand_still(self, seconds: float) -> None:
        """For workers with several slots: one that waits must not run down the leases of the others."""
        await asyncio.sleep(0.01)


@dataclass
class Lab:
    settings: Settings
    db: Database
    owner_id: uuid.UUID
    clock: Clock = field(default_factory=Clock)
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    llm: Any = None
    runs: Any = None

    @property
    def sessionmaker(self) -> Any:
        return self.db.sessionmaker

    async def study(self, **changes: Any) -> LabStudy:
        """The scripted study, its draft protocol replaced by one with ``changes``."""
        async with self.sessionmaker() as s:
            study = await stages.create_study(s, self.owner_id, scripted_pack.STUDY)
            protocol = await stages.current_protocol(s, study.id)
            assert protocol is not None
            _fill(protocol, scripted_pack.manifest(**changes))
            await s.commit()
            return study

    async def edit(self, study: LabStudy, **changes: Any) -> None:
        async with self.sessionmaker() as s:
            protocol = await stages.current_protocol(s, study.id)
            assert protocol is not None
            _fill(protocol, scripted_pack.manifest(**changes))
            await s.commit()

    async def freeze(self, study: LabStudy, commit: str = COMMIT) -> LabProtocol:
        """What the freeze leaves behind; the freeze itself is tested with the manifest."""
        async with self.sessionmaker() as s:
            protocol = await stages.current_protocol(s, study.id)
            assert protocol is not None
            protocol.prompt_hashes = {
                k: "sha256:" + stages.sha256_text(v) for k, v in scripted_pack.PACK.prompts().items()
            }
            protocol.commit = commit
            protocol.frozen_at = self.clock()
            await s.commit()
            return protocol

    async def start(self, study: LabStudy, stage: Any, **kw: Any) -> LabStage:
        async with self.sessionmaker() as s:
            return await stages.start_stage(s, await s.get_one(LabStudy, study.id), stage, **kw)

    async def gate(self, study: LabStudy, stage: Any, **kw: Any) -> stages.Gate:
        async with self.sessionmaker() as s:
            return await stages.gate(s, await s.get_one(LabStudy, study.id), stage, **kw)

    def worker(self, **kw: Any) -> Worker:
        def hook(owner_id: uuid.UUID, event: str, data: dict[str, Any]) -> None:
            assert owner_id == self.owner_id
            self.events.append((event, data))

        sleep = self.clock.stand_still if kw.get("concurrency", 1) > 1 else self.clock.sleep
        return Worker(self, **{"now": self.clock, "sleep": sleep, "hook": hook, **kw})

    async def rows(self, table: Any, *where: Any, order: Any = None) -> Sequence[Any]:
        async with self.sessionmaker() as s:
            query = select(table).where(*where)
            return (await s.execute(query.order_by(order) if order is not None else query)).scalars().all()

    async def trials(self, stage: LabStage) -> Sequence[LabTrial]:
        return await self.rows(LabTrial, LabTrial.stage_id == stage.id, order=LabTrial.order_index)

    async def attempts(self, trial: LabTrial) -> Sequence[LabAttempt]:
        return await self.rows(LabAttempt, LabAttempt.trial_id == trial.id, order=LabAttempt.number)

    async def scores(self, trial: LabTrial) -> Sequence[LabScore]:
        return await self.rows(LabScore, LabScore.trial_id == trial.id)

    async def get(self, table: Any, key: Any) -> Any:
        async with self.sessionmaker() as s:
            return await s.get_one(table, key)


def _fill(protocol: LabProtocol, m: Manifest) -> None:
    protocol.manifest = m.model_dump(mode="json", by_alias=True)
    protocol.canonical = canonical(m).decode()
    protocol.sha256 = digest(m)


@asynccontextmanager
async def open_lab(url: str, monkeypatch: Any) -> AsyncIterator[Lab]:
    scripted_pack.install()
    scripted_pack.PACK.calls.clear()
    scripted_pack.PACK.scored.clear()
    monkeypatch.setattr(seams, "code_commit", lambda: COMMIT)
    monkeypatch.setattr(seams, "tree_dirty", lambda: False)
    monkeypatch.setattr(seams, "settings_hash", digest)
    monkeypatch.setattr(seams, "required_checks", lambda pack, stage: [])
    monkeypatch.setattr(seams, "prompt_sink", lambda sessionmaker: None)
    settings = Settings(
        env="test",
        database_url=url,
        secret_key="test-secret-key-long-enough-1234567890",
        model_price_feed_url="",
    )
    db = Database(settings)
    await db.create_all()
    try:
        async with db.sessionmaker() as s:
            owner = User(email="lab-test@example.com", password_hash="!", role="admin")
            s.add(owner)
            await s.commit()
        yield Lab(settings, db, owner.id)
    finally:
        if not url.startswith("sqlite"):
            async with db.engine.begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
        await db.dispose()


def sqlite_url(tmp_path: Any) -> str:
    return f"sqlite+aiosqlite:///{tmp_path}/lab.db"
