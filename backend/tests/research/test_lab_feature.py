"""The Lab's feature switch: off by default, and then as good as absent."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from argus.core.config import Settings
from argus.db.base import Base, utcnow
from argus.main import create_app
from argus.research.tables import LabWorker
from argus.services.features import FeatureSwitches
from tests.conftest import _reset_state, register_and_login

FEATURES = "/api/v1/admin/features"
STATUS = "/api/v1/research/status"


@pytest.fixture
async def lab_app(settings: Settings):
    app = create_app(settings.model_copy(update={"lab_enabled": True}))
    async with app.router.lifespan_context(app):
        yield app
        await _reset_state(app)


@pytest.fixture
async def lab_client(lab_app):
    async with AsyncClient(transport=ASGITransport(app=lab_app), base_url="http://test") as c:
        yield c


async def _beat(app, age_s: float, *, busy: int = 0, worker_id: str = "w1") -> None:
    async with app.state.db.sessionmaker() as s:
        await s.merge(
            LabWorker(worker_id=worker_id, slots=2, busy=busy, seen_at=utcnow() - timedelta(seconds=age_s))
        )
        await s.commit()


def test_the_lab_is_off_by_default_with_one_slot():
    settings = Settings()
    assert settings.lab_enabled is False and settings.lab_concurrency == 1
    assert not FeatureSwitches(settings, None).is_on("lab")
    assert FeatureSwitches(Settings(lab_enabled=True), None).is_on("lab")


async def test_feature_off_routes_return_404_and_nothing_is_scheduled(app, client, auth):
    # Whatever is asked, by whomever: the server does not say that a Lab exists.
    for headers in (auth, {}):
        r = await client.get(STATUS, headers=headers)
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found", r.text
    names = [t.get_name() for t in [*app.state.periodic, *app.state.background, *asyncio.all_tasks()]]
    assert not [n for n in names if "lab" in n.lower()]
    async with app.state.db.sessionmaker() as s:
        for table in Base.metadata.sorted_tables:
            if table.name.startswith("lab_"):
                assert (await s.execute(select(func.count()).select_from(table))).scalar() == 0, table.name


async def test_switched_off_in_the_app_the_routes_are_gone_at_once(lab_app, lab_client):
    auth = await register_and_login(lab_client)
    assert (await lab_client.get(STATUS, headers=auth)).status_code == 200
    assert (await lab_client.get(STATUS)).status_code == 401
    r = await lab_client.patch(f"{FEATURES}/lab", json={"enabled": False}, headers=auth)
    assert r.status_code == 200 and r.json()["active"] is False
    assert (await lab_client.get(STATUS, headers=auth)).status_code == 404


async def test_reachable_means_a_worker_reported_within_a_minute(lab_app, lab_client):
    auth = await register_and_login(lab_client)
    features: FeatureSwitches = lab_app.state.features

    async def worker() -> dict:
        return (await lab_client.get(STATUS, headers=auth)).json()["worker"]

    assert await features.probe("lab") == "unreachable"
    assert await worker() == {"state": "offline", "busy": 0, "slots": 0, "seen_at": None}
    await _beat(lab_app, 61)
    assert await features.probe("lab") == "unreachable"
    out = await worker()
    assert out["state"] == "offline" and out["seen_at"] is not None
    await _beat(lab_app, 50)
    assert await features.probe("lab") == "reachable"
    assert (await worker())["state"] == "idle"
    await _beat(lab_app, 1, busy=1, worker_id="w2")
    out = await worker()
    assert (out["state"], out["busy"], out["slots"]) == ("busy", 1, 4)
    lab = next(f for f in (await lab_client.get(FEATURES, headers=auth)).json() if f["key"] == "lab")
    assert (lab["label"], lab["status"], lab["active"]) == ("Argus Lab", "reachable", True)
    assert lab["install_command"] == "./scripts/deploy.sh --with lab"


async def test_the_probe_answers_when_the_database_does_not():
    class Broken:
        def __call__(self):
            raise RuntimeError("database down")

    features = FeatureSwitches(Settings(lab_enabled=True), Broken())  # type: ignore[arg-type]
    assert await features.probe("lab") == "unreachable"


async def test_api_keys_can_hold_the_lab_scope(client, auth):
    r = await client.post(
        "/api/v1/auth/api-keys", json={"name": "lab", "scopes": ["lab:write"]}, headers=auth
    )
    assert r.status_code == 201, r.text
    assert r.json()["scopes"] == ["lab:write"]
