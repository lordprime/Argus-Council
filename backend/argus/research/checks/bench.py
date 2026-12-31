"""A small Argus for the checks: its own database in a temporary folder, the product's default
settings whatever this installation sets, and scripted models only. Nothing here is model output."""

from __future__ import annotations

import tempfile
import uuid
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import SecretStr
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource
from sqlalchemy import select

from argus.core.config import Settings
from argus.db.models import Council, Run, RunEvent, User
from argus.providers.mock import MockProvider
from argus.providers.types import CompletionRequest
from argus.research import cleanroom
from argus.research.exposure import PromptSink
from argus.research.packs.base import TrialSpec
from argus.research.runtime_env import LabRuntime, lab_runtime

PROVIDER, MODEL = "scripted", "scripted-model"
Responder = Callable[[CompletionRequest], Any]
RUN_LIMIT_S = 120.0
COUNCIL = [{"role": r} for r in ("chair", "researcher", "analyst", "writer", "monitor")]


class _Defaults(Settings):
    """The settings as shipped: no environment variable, no ``.env`` file."""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)


@dataclass
class Bench:
    rt: LabRuntime
    owner_id: uuid.UUID
    sent: list[CompletionRequest] = field(default_factory=list)  # every request, as the model got it

    @property
    def sessionmaker(self) -> Any:
        return self.rt.sessionmaker

    def script(self, responder: Responder, provider: str = PROVIDER) -> None:
        """Answer every call to ``provider`` with ``responder``."""

        def respond(req: CompletionRequest) -> Any:
            # An agent goes on appending to its message list: keep what this request really held.
            self.sent.append(req.model_copy(update={"messages": list(req.messages)}))
            return responder(req)

        self.rt.llm.system[provider] = MockProvider(provider, responder=respond)

    async def council(self) -> uuid.UUID:
        async with self.sessionmaker() as s:
            row = Council(owner_id=self.owner_id, name=f"bench {uuid.uuid4().hex[:8]}")
            s.add(row)
            await s.commit()
            return row.id

    async def trial(self, spec: TrialSpec, m: Any, *, council_id: uuid.UUID | None = None, **how: Any) -> Run:
        """One council trial the way the Lab runs it: clean room, exposure log, the worker's manager."""
        data = cleanroom.apply(spec, m, **how)
        run = await cleanroom.create_run(
            self.sessionmaker, self.owner_id, spec, data, m, council_id=council_id
        )
        await self.rt.runs.start(run.id, extra={"prompt_sink": PromptSink(self.sessionmaker)})
        return await self.finished(self.rt.runs, run.id)

    async def finished(self, runs: Any, run_id: uuid.UUID) -> Run:
        await runs.wait(run_id, RUN_LIMIT_S)
        async with self.sessionmaker() as s:
            row = await s.get_one(Run, run_id)
        if row.status != "completed":
            raise RuntimeError(f"the scripted run ended {row.status}: {row.error}")
        return row

    async def events(self, run_id: uuid.UUID, types: Iterable[str] = ()) -> list[dict[str, Any]]:
        return await run_events(self.sessionmaker, [run_id], types)


async def run_events(
    sessionmaker: Any, run_ids: Iterable[uuid.UUID], types: Iterable[str] = ()
) -> list[dict[str, Any]]:
    """The stored events of some runs, as they were sent, in order."""
    query = select(RunEvent.payload).where(RunEvent.run_id.in_(list(run_ids)))
    if wanted := list(types):
        query = query.where(RunEvent.type.in_(wanted))
    async with sessionmaker() as s:
        return list((await s.execute(query.order_by(RunEvent.run_id, RunEvent.seq))).scalars())


@asynccontextmanager
async def bench() -> AsyncIterator[Bench]:
    with tempfile.TemporaryDirectory(prefix="argus-check-", ignore_cleanup_errors=True) as folder:
        settings = _Defaults(
            env="test",
            database_url=f"sqlite+aiosqlite:///{Path(folder) / 'check.db'}",
            data_dir=str(Path(folder) / "data"),
            secret_key=SecretStr("scripted-checks-only-0123456789abcdef"),  # guards a throwaway database
            model_price_feed_url="",
        )
        async with lab_runtime(settings) as rt:
            rt.llm.system.clear()  # no provider this installation has a key for
            async with rt.sessionmaker() as s:
                owner = User(email="checks@localhost", password_hash="!", role="admin")  # noqa: S106
                s.add(owner)
                await s.commit()
            yield Bench(rt, owner.id)


def spec(seats: list[dict[str, Any]], *, seed: int = 1, **params: Any) -> TrialSpec:
    """A trial of the bench's own scripted model."""
    return TrialSpec(
        study="checks",
        stage="scripted",
        repeat=0,
        unit=f"scripted/r0/check/{seed}",
        world="check",
        arm="check",
        provider=PROVIDER,
        model=MODEL,
        replicate=0,
        seed=seed,
        data_seed=seed,
        order_index=0,
        data_class="scripted",
        params={"seats": seats, **params},
    )
