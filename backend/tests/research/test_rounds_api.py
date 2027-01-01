"""Rounds over HTTP. Every trial, check and number in here is scripted."""

from __future__ import annotations

import asyncio
import io
import json
import uuid
import zipfile
from typing import Any

import pytest

from argus.api.v1 import research
from argus.research import results, rounds, seams
from argus.research.tables import LabDeviation, LabSeries, LabStage
from tests.research import scripted_pack
from tests.research.lab_app import Site, open_site
from tests.research.test_lab_api import _events, _keys
from tests.research.test_lab_mcp import call as mcp


@pytest.fixture
async def site(settings, monkeypatch):
    monkeypatch.setattr(results, "RESAMPLES", 100)
    async with open_site(settings, monkeypatch) as s:
        yield s


async def begin(site: Site, study: Any, key: str = "k1", status: int = 201, **body: Any) -> Any:
    headers = {"Idempotency-Key": key}
    return await site.post(f"/studies/{study.id}/rounds", body, headers=headers, status=status)


async def newest(site: Site, study: Any) -> Any:
    return (await site.get(f"/studies/{study.id}/rounds"))["series"][0]


async def serve(site: Site, study: Any) -> Any:
    """The worker's process, until the newest series has ended."""

    async def stand_still(seconds: float) -> None:
        await asyncio.sleep(0.005)

    worker = site.lab.worker(sleep=stand_still)
    task = asyncio.create_task(worker.run_forever())
    async with asyncio.timeout(20):
        while (found := await newest(site, study))["state"] in ("running", "stopping"):
            assert not task.done(), task.exception()
            await asyncio.sleep(0.01)
    worker.stop()
    await task
    return found


async def test_rounds_from_the_preview_to_the_export(site: Site):
    study = await site.lab.study()
    body = {"stage": "scripted", "rounds": 3, "units": 2}
    seen = await site.post(f"/studies/{study.id}/rounds/preview", body)
    assert seen == {
        "can_start": True,
        "reasons": [],
        "rounds": [
            {"number": k + 1, "stage": "scripted", "repeat": k, "data_class": "scripted", "trials": 12}
            for k in range(3)
        ],
        "trials_total": 36,
        "estimate": {"usd": 0, "basis": "scripted trials cost nothing"},
        "cap_usd": None,
    }
    assert (await site.get(f"/studies/{study.id}/rounds")) == {"series": []}
    started = await begin(site, study, **body)
    assert set(started) == {
        *("id", "stage", "rounds", "added_rounds", "state", "note", "units", "cap_usd", "spent_usd"),
        *("started_at", "finished_at", "same_items", "members"),
    }
    assert (started["state"], started["rounds"], started["note"], started["units"]) == ("running", 3, None, 2)
    [member] = started["members"]
    assert (member["round"], member["series_id"], member["state"]) == (1, started["id"], "running")
    assert (await begin(site, study, **body))["id"] == started["id"]  # the same key
    refused = await begin(site, study, key="k2", status=409, **body)
    assert [r["code"] for r in refused["error"]["details"]["reasons"]] == ["rounds_running"]

    base = f"/rounds/{started['id']}"
    empty = await site.get(f"{base}/results")
    assert (empty["computed_at"], empty["contrasts"], empty["agreement"]) == (None, [], [])
    assert (
        "None of these rounds" in (await site.post(f"{base}/results/compute", status=409))["error"]["message"]
    )
    done = await serve(site, study)
    assert (done["state"], [m["round"] for m in done["members"]]) == ("complete", [1, 2, 3])
    assert done["finished_at"] and done["spent_usd"] == 0

    found = await site.post(f"{base}/results/compute")
    assert found == await site.get(f"{base}/results") and not found["stale"] and not found["blinded"]
    first = found["contrasts"][0]
    assert set(first) == {
        *("contrast", "label", "kind", "outcome", "model_key", "measure", "rounds"),
        *("mean", "low", "high", "sd"),
    }
    assert (first["contrast"], first["kind"], first["measure"]) == ("H1", "primary", "difference")
    assert [r["round"] for r in first["rounds"]] == [1, 2, 3] and first["rounds"][0]["n"] == 4
    assert found["agreement"][0]["icc"] is None and "new units" in found["agreement"][0]["note"]
    # The page of one stage shows that stage's own results, and never the series'.
    one = await site.get(f"/studies/{study.id}/results", params={"stage": "scripted", "repeat": 0})
    assert {r["kind"] for r in one["results"]} == {"primary", "rate"}

    r = await site.get(f"{base}/export")
    assert r.headers["content-type"] == "application/zip"
    assert "scripted-study-rounds-scripted.zip" in r.headers["content-disposition"]
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert (
        any(n.endswith("rounds/verify_rounds.py") for n in names)
        and sum("stage.json" in n for n in names) == 3
    )


async def test_a_preview_without_a_cap_asks_for_it_only_at_the_start(site: Site):
    study = await site.lab.study(budget={"trial_usd": 1, "stage_usd": "PILOT"})
    body = {"stage": "pilot", "rounds": 2}
    seen = await site.post(f"/studies/{study.id}/rounds/preview", body)
    assert seen["can_start"] and seen["cap_usd"] is None and seen["estimate"]["usd"] is None
    assert "no basis" in seen["estimate"]["basis"]
    refused = await begin(site, study, status=409, **body)
    assert [r["code"] for r in refused["error"]["details"]["reasons"]] == ["cap_missing"]
    assert (await begin(site, study, **body, max_usd=60))["cap_usd"] == 60
    for bad in (
        {"rounds": 0},
        {"rounds": 101},
        {"rounds": 2, "max_usd": -1},
        {"rounds": 2, "data_class": "x"},
    ):
        await site.post(f"/studies/{study.id}/rounds/preview", {"stage": "pilot", **bad}, status=422)


async def test_a_key_that_may_not_write_may_look_and_not_start(site: Site):
    study = await site.lab.study()
    body = {"name": "scripted", "scopes": []}
    r = await site.client.post("/api/v1/auth/api-keys", json=body, headers=site.auth)
    reader = {"X-API-Key": r.json()["key"]}
    ask = {"stage": "scripted", "rounds": 2}
    await site.post(f"/studies/{study.id}/rounds/preview", ask, auth=reader)
    headers = {"Idempotency-Key": "k"}
    await site.post(f"/studies/{study.id}/rounds", ask, headers=headers, auth=reader, status=403)


async def test_stop_resume_and_add(site: Site):
    study = await site.lab.study()
    started = await begin(site, study, stage="scripted", rounds=2)
    base = f"/rounds/{started['id']}"
    assert (await site.post(f"{base}/stop"))["state"] == "stopping"  # by default the round finishes
    stopped = await serve(site, study)
    assert (stopped["state"], stopped["note"]) == ("stopped", "Stopped after round 1 of 2, as asked")
    assert "not running" in (await site.post(f"{base}/stop", status=409))["error"]["message"]
    resumed = await site.post(f"{base}/resume")
    assert (resumed["state"], [m["round"] for m in resumed["members"]]) == ("running", [1, 2])
    now = await site.post(f"{base}/stop", {"after_round": False})
    assert (now["state"], now["members"][1]["state"]) == ("stopped", "stopped")
    # The stop button of a stage does the same to the rounds.
    await site.post(f"{base}/resume")
    await site.post(f"/studies/{study.id}/stop")
    assert (await newest(site, study))["note"] == "Round 2 was stopped by hand"
    await site.post(f"{base}/resume")
    assert (await serve(site, study))["state"] == "complete"
    more = await site.post(f"{base}/add", {"rounds": 1})
    assert (more["rounds"], more["added_rounds"], more["state"]) == (3, 1, "running")
    assert (await serve(site, study))["state"] == "complete"


async def test_a_deviation_is_recorded_for_rounds_beyond_the_frozen_plan(site: Site):
    study = await site.lab.study(rounds=1)
    await site.lab.freeze(study)
    await begin(site, study, stage="confirm", rounds=1)
    done = await serve(site, study)
    r = await site.post(f"/rounds/{done['id']}/add", {"rounds": 1}, status=409)
    assert "needs a reason" in r["error"]["message"] and not await site.lab.rows(LabDeviation)
    more = await site.post(f"/rounds/{done['id']}/add", {"rounds": 1, "reason": "Scripted reason"})
    assert more["members"][1]["stage"] == "replicate"
    protocol = await site.get(f"/studies/{study.id}/protocol")
    assert protocol["deviations"][0]["change"]["rounds.count"] == {"protocol": 1, "now": 2}


async def test_a_closed_confirmatory_round_shows_no_outcome(site: Site):
    study = await site.lab.study()
    await site.lab.freeze(study)
    started = await begin(site, study, stage="confirm", rounds=2)
    await site.drive(study.id, "confirm", trials=9)
    base = f"/rounds/{started['id']}"
    seen = await site.get(f"{base}/results")
    assert seen["blinded"] and seen["contrasts"] == [] and seen["agreement"] == []
    for method, path in (("POST", "/results/compute"), ("GET", "/export")):
        r = await site.call(method, base + path, status=409)
        assert "closed" in r["error"]["message"]
    series = await newest(site, study)
    assert series["members"][0]["blinded"]
    assert not {"scores", "estimate", "right"} & _keys(series) and '"right"' not in json.dumps(seen)
    await site.drive(study.id, "confirm")
    # Its results open when it is complete, while the replications are still to run.
    found = await site.post(f"{base}/results/compute")
    assert not found["blinded"] and len(found["contrasts"][0]["rounds"]) == 1


async def test_the_stream_stays_open_from_one_round_to_the_next(site: Site, monkeypatch):
    monkeypatch.setattr(research, "POLL_S", 0.005)
    study = await site.lab.study()
    started = await begin(site, study, stage="scripted", rounds=2)
    events = asyncio.create_task(_events(site, study.id))
    await site.drive(study.id, "scripted")
    await asyncio.sleep(0.1)  # many looks at a study in which nothing runs
    assert not events.done()
    wait = (await site.get(f"/studies/{study.id}"))["next_step"]
    assert wait == {"code": "wait", "text": "1 of 2 rounds are done"}
    async with site.lab.sessionmaker() as s:
        row = await rounds.advance(s, uuid.UUID(started["id"]))
    assert row is not None
    await site.lab.worker().run_stage(row.id)
    await asyncio.sleep(0.05)
    assert not events.done()  # the series is not closed yet
    async with site.lab.sessionmaker() as s:
        await rounds.advance(s, uuid.UUID(started["id"]))
    found = [e for e in await asyncio.wait_for(events, 10) if "stage" in e]
    assert [(e["round"], e["state"]) for e in found][-1] == (2, "complete")
    assert {e["round"] for e in found} == {1, 2} and found[-1]["series_id"] == started["id"]


async def test_two_starts_at_once_over_http(site: Site):
    study = await site.lab.study()
    path = f"/api/v1/research/studies/{study.id}/rounds"
    body = {"stage": "scripted", "rounds": 2}

    def one(key: str) -> Any:
        return site.client.post(path, json=body, headers={**site.auth, "Idempotency-Key": key})

    answers = await asyncio.gather(one("a"), one("b"), one("a"))
    codes = sorted(r.status_code for r in answers)
    assert codes[0] == 201 and set(codes) <= {201, 409}
    assert len(await site.lab.rows(LabSeries)) == 1 and len(await site.lab.rows(LabStage)) == 1


async def test_an_agent_sees_the_rounds_in_the_status(site: Site, monkeypatch):
    study = await site.lab.study()
    monkeypatch.setattr(seams, "required_checks", lambda pack, stage: [])
    await begin(site, study, stage="scripted", rounds=2)
    [told] = (await mcp(site, "lab_status", {"study": scripted_pack.STUDY}))["studies"]
    assert told["stages"][0]["round"] == 1 and told["stages"][0]["series_id"]
