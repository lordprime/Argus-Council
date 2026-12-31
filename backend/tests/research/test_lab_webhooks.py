"""What the Lab tells: events written by the worker's process, delivered by the API's. Every stage and
check here is scripted."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from argus.db.models import Notification, WebhookOutbox
from argus.db.session import Database
from argus.research import cli, notify
from argus.research.worker import Worker
from argus.services.notifications import KINDS
from argus.services.webhooks import EVENTS, LAB_EVENTS, RUN_EVENTS, WebhookDispatcher, verify
from tests.research import scripted_pack
from tests.research.lab_app import Site, open_site, scripted_checks
from tests.test_webhooks_and_idempotency import capture_dispatcher

HOOKS = "/api/v1/webhooks"


@pytest.fixture
async def site(settings, monkeypatch):
    async with open_site(settings, monkeypatch) as s:
        yield s


async def hook(site: Site, *events: str) -> str:
    """Register a webhook; the secret its deliveries are signed with."""
    body = {"url": "https://hooks.example.com/lab", "events": list(events or LAB_EVENTS)}
    r = await site.client.post(HOOKS, headers=site.auth, json=body)
    assert r.status_code == 201, r.text
    return r.json()["secret"]


async def inbox(site: Site) -> list[dict[str, Any]]:
    r = await site.client.get("/api/v1/notifications", headers=site.auth)
    return r.json()["notifications"]


def test_the_lab_events_are_known():
    assert LAB_EVENTS == (
        *("lab.stage.finished", "lab.check.failed", "lab.budget.reached"),
        "lab.rounds.finished",
    )
    assert set(LAB_EVENTS) <= set(EVENTS) and set(LAB_EVENTS) <= set(KINDS)


async def test_lab_events_are_offered_only_while_the_lab_is_on(client, auth, site: Site):
    assert (await client.get(f"{HOOKS}/events", headers=auth)).json() == {"events": list(RUN_EVENTS)}
    r = await client.post(HOOKS, headers=auth, json={"url": "https://x.io", "events": ["nope"]})
    assert r.json()["error"]["details"]["allowed"] == list(RUN_EVENTS)
    assert (await site.client.get(f"{HOOKS}/events", headers=site.auth)).json() == {"events": list(EVENTS)}


async def test_a_finished_stage_reaches_the_webhook_through_the_outbox(site: Site, monkeypatch):
    """The worker is another process: another database connection, no dispatcher running in it."""
    monkeypatch.setattr(WebhookDispatcher, "process_due", _nothing)  # the API is down
    seen = capture_dispatcher(site.app, [])
    secret = await hook(site)
    study = await site.lab.study()
    await site.start(study.id, "scripted")
    own = Database(site.app.state.settings)
    try:
        env = SimpleNamespace(
            settings=site.app.state.settings, sessionmaker=own.sessionmaker, llm=None, runs=None
        )
        worker = Worker(env, hook=notify.sender(env.settings, env.sessionmaker))
        await worker.run_stage((await site.row(study.id, "scripted")).id)
    finally:
        await own.dispose()
    assert not seen
    (stored,) = await site.lab.rows(WebhookOutbox)
    assert stored.event == "lab.stage.finished" and stored.attempts == 0

    monkeypatch.undo()  # the API is back
    await site.app.state.webhooks.drain()
    (request,) = seen
    assert request.headers["x-argus-event"] == "lab.stage.finished"
    assert verify(secret, request.content, request.headers["x-argus-signature"])
    data = json.loads(request.content)["data"]
    assert (data["study"], data["stage"], data["data_class"]) == (study.key, "scripted", "scripted")
    assert data["state"] == "complete" and data["trials"]["done"] == data["planned"] == 18
    assert not {"scores", "estimate", "results"} & set(data)
    (note,) = await inbox(site)
    assert note["title"] == f"Lab stage finished: {study.key}" and "scripted data" in note["body"]
    assert note["data"]["study_id"] == str(study.id) and note["run_id"] is None


async def _nothing(self: Any, limit: int = 0) -> int:
    return 0


async def test_a_spent_budget_is_told_once(site: Site):
    study = await site.lab.study(conditions={"A": {"cost": 0.5}, "B": {"cost": 0.5}})
    await hook(site, "lab.budget.reached")
    await site.start(study.id, "smoke", body={"max_usd": 1.2})
    send = notify.sender(site.app.state.settings, site.app.state.db.sessionmaker)
    await site.lab.worker(hook=send).run_stage((await site.row(study.id, "smoke")).id)
    (note,) = await inbox(site)
    assert note["kind"] == "lab.budget.reached" and "of $1.20 spent" in note["body"]
    shown = await site.get(f"/studies/{study.id}")
    assert shown["blocked"]["code"] == "cap_reached" and shown["next_step"]["code"] == "raise_cap"


@pytest.fixture
def seen(site: Site) -> list[Any]:
    return capture_dispatcher(site.app, [])


async def test_a_failed_check_is_told(site: Site, seen, monkeypatch):
    scripted_checks(monkeypatch, {"C10": "fail"})
    await hook(site)
    study = await site.lab.study()
    await site.post("/checks/run", {"ids": ["C1", "C10"], "study_id": str(study.id)}, status=202)
    await asyncio.gather(*site.app.state.lab_offload._jobs)
    await site.app.state.webhooks.drain()
    (request,) = seen
    data = json.loads(request.content)["data"]
    assert request.headers["x-argus-event"] == "lab.check.failed"
    assert (data["check_id"], data["study"], data["summary"]) == ("C10", study.key, "Scripted: fail")
    (note,) = await inbox(site)
    assert note["data"]["check_id"] == "C10" and note["body"].startswith("C10 Scripted check 10: ")


async def test_the_command_line_tells_as_the_service_does(site: Site, seen):
    """``argus-lab run`` and ``argus-lab worker`` work outside the API's process."""
    study = await site.lab.study()
    await hook(site)
    settings = site.app.state.settings
    argv = ["run", scripted_pack.STUDY, "--stage", "scripted", "--owner", "owner@example.com"]
    args = cli.parser().parse_args(argv)
    args.argv = argv
    assert await cli._main(args, settings) == cli.OK
    await site.app.state.webhooks.drain()
    assert [r.headers["x-argus-event"] for r in seen] == ["lab.stage.finished"]
    assert len(await site.lab.rows(Notification)) == 1

    hooks = []

    class Idle(Worker):
        def __init__(self, *args: Any, **kw: Any) -> None:
            hooks.append(kw["hook"])
            super().__init__(*args, **kw)
            self.stop()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli, "Worker", Idle)
        argv = ["worker"]
        args = cli.parser().parse_args(argv)
        assert await cli._main(args, settings) == cli.OK
    await hooks[0](study.owner_id, "lab.budget.reached", {"study": study.key})
    assert [n["kind"] for n in await inbox(site)] == ["lab.budget.reached", "lab.stage.finished"]
