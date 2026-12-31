"""The health check of the ``lab-worker`` container: is this host's worker still reporting?"""

from __future__ import annotations

from datetime import timedelta

import pytest

from argus.db.base import utcnow
from argus.research import alive
from argus.research.tables import LabWorker
from argus.research.worker import BEAT_EVERY_S, Worker
from argus.services.features import LAB_WORKER_FRESH_S
from tests.research.lab_env import open_lab, sqlite_url


async def report(env, worker_id: str, seconds_ago: float) -> None:
    async with env.sessionmaker() as s:
        s.add(LabWorker(worker_id=worker_id, seen_at=utcnow() - timedelta(seconds=seconds_ago)))
        await s.commit()


@pytest.fixture
async def env(tmp_path, monkeypatch):
    async with open_lab(sqlite_url(tmp_path), monkeypatch) as made:
        yield made


async def test_a_fresh_heartbeat_of_this_host_is_healthy(env, tmp_path):
    await report(env, "box-7-abc", 5)
    assert await alive.reporting(sqlite_url(tmp_path), "box")


async def test_a_stale_heartbeat_is_not(env, tmp_path):
    await report(env, "box-7-abc", alive.FRESH_S + 5)
    assert not await alive.reporting(sqlite_url(tmp_path), "box")


async def test_another_hosts_worker_does_not_count(env, tmp_path):
    await report(env, "box2-7-abc", 1)
    assert not await alive.reporting(sqlite_url(tmp_path), "box")


async def test_the_name_is_the_one_the_worker_reports_under(env, tmp_path):
    await Worker(env)._beat()
    assert await alive.reporting(sqlite_url(tmp_path))


def test_one_missed_beat_is_forgiven():
    assert alive.FRESH_S == LAB_WORKER_FRESH_S > 2 * BEAT_EVERY_S


@pytest.mark.parametrize("seen, code", [(5, 0), (600, 1)])
async def test_exit_code(env, tmp_path, monkeypatch, seen, code):
    monkeypatch.setattr(alive.socket, "gethostname", lambda: "box")
    monkeypatch.setenv("ARGUS_DATABASE_URL", sqlite_url(tmp_path))
    await report(env, "box-7-abc", seen)
    assert await alive.check() == code


async def test_an_unreachable_database_is_unhealthy_and_says_no_password(monkeypatch, capsys):
    monkeypatch.setenv("ARGUS_DATABASE_URL", "postgresql+asyncpg://argus:hunter2@127.0.0.1:1/argus")
    assert await alive.check() == 1
    assert "hunter2" not in "".join(capsys.readouterr())
