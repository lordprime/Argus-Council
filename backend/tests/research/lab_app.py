"""The whole application with the Lab switched on, a scripted study in it and no worker process: tests
drive one themselves. Every trial is scripted."""

from __future__ import annotations

import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from argus.db.models import User
from argus.main import create_app
from argus.research import seams
from argus.research.manifest import digest
from argus.research.tables import LabStage, LabStudy
from tests.conftest import _reset_state, register_and_login
from tests.research import scripted_pack
from tests.research.lab_env import COMMIT, Lab

API = "/api/v1/research"


@dataclass
class Site:
    app: Any
    client: AsyncClient
    auth: dict[str, str]
    other: dict[str, str]  # another account
    lab: Lab  # the first account's Lab, straight on the database
    keys: int = field(default=0)

    async def call(self, method: str, path: str, *, status: int = 200, auth: Any = None, **kw: Any) -> Any:
        headers = {**(self.auth if auth is None else auth), **kw.pop("headers", {})}
        r = await self.client.request(method, API + path, headers=headers, **kw)
        assert r.status_code == status, f"{method} {path}: {r.status_code} {r.text}"
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r

    async def get(self, path: str, **kw: Any) -> Any:
        return await self.call("GET", path, **kw)

    async def post(self, path: str, json: Any = None, **kw: Any) -> Any:
        return await self.call("POST", path, json=json or {}, **kw)

    async def start(self, study_id: Any, stage: str, *, key: str | None = None, **kw: Any) -> Any:
        self.keys += 1
        headers = {"Idempotency-Key": key or f"scripted-key-{self.keys}"}
        body = kw.pop("body", {})
        return await self.post(
            f"/studies/{study_id}/stages/{stage}/start", body, headers=headers, status=kw.pop("status", 201)
        )

    async def row(self, study_id: Any, stage: str) -> LabStage:
        where = (LabStage.study_id == uuid.UUID(str(study_id)), LabStage.stage == stage)
        return (await self.lab.rows(LabStage, *where, order=LabStage.created_at))[-1]

    async def drive(self, study_id: Any, stage: str, *, trials: int | None = None, **kw: Any) -> LabStage:
        """Run a stage's trials here, all of them or the first few."""
        done = 0

        def count() -> None:
            nonlocal done
            done += 1
            if trials is not None and done >= trials:
                worker.stop()

        worker = self.lab.worker(on_progress=count, **kw)
        return await worker.run_stage((await self.row(study_id, stage)).id)

    async def half_done_confirm(self) -> LabStudy:
        """A frozen study whose confirmatory stage has scored some of its trials and not all."""
        study = await self.lab.study()
        await self.lab.freeze(study)
        await self.start(study.id, "confirm")
        await self.drive(study.id, "confirm", trials=9)
        scored = [t for t in await self.lab.trials(await self.row(study.id, "confirm")) if t.state == "done"]
        assert scored and await self.lab.scores(scored[0])  # there is something to hide
        return study


@asynccontextmanager
async def open_site(settings: Any, monkeypatch: Any) -> AsyncIterator[Site]:
    scripted_pack.install()
    monkeypatch.setattr(seams, "code_commit", lambda: COMMIT)
    monkeypatch.setattr(seams, "tree_dirty", lambda: False)
    monkeypatch.setattr(seams, "settings_hash", digest)
    monkeypatch.setattr(seams, "required_checks", lambda pack, stage: [])
    monkeypatch.setattr(seams, "prompt_sink", lambda sessionmaker: None)
    app = create_app(settings.model_copy(update={"lab_enabled": True}))
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = await register_and_login(client, "owner@example.com")
            other = await register_and_login(client, "other@example.com")
            async with app.state.db.sessionmaker() as s:
                query = select(User.id).where(User.email == "owner@example.com")
                owner = (await s.execute(query)).scalar_one()
            lab = Lab(app.state.settings, app.state.db, owner, llm=app.state.llm, runs=app.state.runs)
            yield Site(app, client, auth, other, lab)
        await _reset_state(app)


# ------------------------------------------------------------------ parts that other tasks build
def scripted_checks(
    monkeypatch: Any, results: dict[str, str] | None = None, *, hold: Any = None
) -> list[Any]:
    """Stand in for ``argus.research.checks``: thirteen checks, whose outcomes the test gives. Returns the
    calls. ``hold`` is waited for before they answer."""
    calls: list[Any] = []
    known = {
        f"C{i}": SimpleNamespace(id=f"C{i}", name=f"Scripted check {i}", passes_when="Scripted")
        for i in range(1, 14)
    }
    stored: dict[str, Any] = {}

    def result(check_id: str, status: str) -> Any:
        ran = status != "not_run"
        return SimpleNamespace(
            **vars(known[check_id]),
            status=status,
            summary=f"Scripted: {status}",
            evidence={"scripted": True} if ran else {},
            commit=COMMIT if ran else None,
            ran_at=datetime(2027, 1, 4, tzinfo=UTC) if ran else None,
        )

    async def run_checks(ids: Any = None, study: Any = None, *, sessionmaker: Any, settings: Any) -> Any:
        calls.append((ids, study.key if study is not None else None))
        if hold is not None:
            hold.wait(10)
        found = [result(i, (results or {}).get(i, "pass")) for i in ids or known]
        stored.update({r.id: r for r in found})
        return found

    async def stored_checks(sessionmaker: Any, study: Any = None) -> Any:
        return [stored.get(i) or result(i, "not_run") for i in known]

    module = SimpleNamespace(
        CHECKS=known,
        run_checks=run_checks,
        stored_checks=stored_checks,
        required_checks=lambda pack, stage: ["C12"],
    )
    monkeypatch.setitem(sys.modules, "argus.research.checks", module)
    return calls


def without(monkeypatch: Any, *names: str) -> None:
    """These modules of the Lab are not installed."""
    there = seams.module
    monkeypatch.setattr(seams, "module", lambda name: None if name in names else there(name))
