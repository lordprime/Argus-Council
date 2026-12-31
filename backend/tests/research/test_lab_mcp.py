"""The Lab over MCP: two tools that read, state the data class and open nothing that is closed."""

from __future__ import annotations

import json
from typing import Any

import pytest

from argus.db.base import Base
from argus.research.tables import LabStudy
from tests.research import scripted_pack
from tests.research.lab_app import Site, open_site, without

LAB_TOOLS = {"lab_status", "lab_results"}


@pytest.fixture
async def site(settings, monkeypatch):
    async with open_site(settings, monkeypatch) as s:
        yield s


async def rpc(client: Any, auth: dict[str, str], method: str, params: dict[str, Any] | None = None) -> Any:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    r = await client.post("/mcp", headers=auth, json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def call(site: Site, name: str, args: dict[str, Any] | None = None, auth: Any = None) -> Any:
    """The tool's answer, or its error text."""
    params = {"name": name, "arguments": args or {}}
    r = (await rpc(site.client, auth or site.auth, "tools/call", params))["result"]
    text = r["content"][0]["text"]
    if r["isError"]:
        return text
    assert json.loads(text) == r["structuredContent"]
    return r["structuredContent"]


async def tools(client: Any, auth: dict[str, str]) -> dict[str, Any]:
    return {t["name"]: t for t in (await rpc(client, auth, "tools/list"))["result"]["tools"]}


async def test_the_lab_has_two_tools_and_both_only_read(site: Site):
    listed = await tools(site.client, site.auth)
    assert {n for n in listed if "lab" in n} == LAB_TOOLS
    for name in LAB_TOOLS:
        assert listed[name]["annotations"] == {"readOnlyHint": True}
        assert listed[name]["inputSchema"]["additionalProperties"] is False
        assert "data class" in listed[name]["description"]
    for forbidden in ("lab_start", "lab_freeze", "start_stage"):
        r = await rpc(site.client, site.auth, "tools/call", {"name": forbidden, "arguments": {}})
        assert "Unknown tool" in r["error"]["message"]


async def test_without_the_lab_the_tools_do_not_exist(client, auth, site: Site):
    assert not LAB_TOOLS & set(await tools(client, auth))  # never installed
    await site.app.state.features.set("lab", False, None)  # installed, and switched off
    assert not LAB_TOOLS & set(await tools(site.client, site.auth))
    for name in LAB_TOOLS:
        r = await rpc(site.client, site.auth, "tools/call", {"name": name, "arguments": {}})
        assert r["error"]["message"] == f"Unknown tool: {name}"


async def test_status_states_the_data_class_of_every_study(site: Site):
    assert (await call(site, "lab_status"))["studies"] == []
    study = await site.lab.study()
    (before,) = (await call(site, "lab_status"))["studies"]
    assert before["data_class"].startswith("none") and before["next_step"]["code"] == "run_scripted"
    await site.start(study.id, "scripted")
    await site.drive(study.id, "scripted")
    r = await call(site, "lab_status", {"study": scripted_pack.STUDY})
    assert r["studies"][0]["data_class"].startswith("scripted: ") and "no language model" in str(r)
    assert r["studies"][0]["stages"][0]["done"] == 18 and r["worker"]["state"] == "offline"
    assert (await call(site, "lab_status", {"study": str(study.id)}))["studies"] == r["studies"]


async def test_results_state_their_data_class(site: Site):
    study = await site.lab.study()
    assert "No stage of this study" in await call(site, "lab_results", {"study": study.key})
    await site.start(study.id, "scripted")
    await site.drive(study.id, "scripted")
    r = await call(site, "lab_results", {"study": study.key})
    assert r["results"] == [] and r["note"] == "No results have been computed for this stage"
    await site.post(f"/studies/{study.id}/results/compute", {"stage": "scripted"})
    r = await call(site, "lab_results", {"study": study.key, "stage": "scripted", "repeat": 0})
    assert r["data_class"].startswith("scripted: ") and r["trust"] and r["note"] is None
    assert r["results"] and {x["data_class"] for x in r["results"]} == {"scripted"}


async def test_a_blinded_stage_stays_closed_over_mcp(site: Site):
    study = await site.half_done_confirm()
    r = await call(site, "lab_results", {"study": study.key, "stage": "confirm"})
    assert r["blinded"] and r["results"] == [] and r["data_class"].startswith("confirmatory: ")
    assert "Closed until every trial" in r["note"]
    status = await call(site, "lab_status")
    assert status["studies"][0]["stages"][0]["blinded"]
    for text in (json.dumps(r), json.dumps(status)):
        assert "scores" not in text and '"right"' not in text and "scripted_oracle" not in text


async def test_the_tools_read_only_what_the_caller_owns_and_change_nothing(site: Site):
    study = await site.half_done_confirm()
    for name in (study.key, str(study.id), "", "x" * 36, 7):
        for tool in LAB_TOOLS:
            assert await call(site, tool, {"study": name}, auth=site.other) == "Study not found"
    assert (await call(site, "lab_status", auth=site.other))["studies"] == []

    async def lab_rows() -> dict[str, Any]:
        async with site.lab.sessionmaker() as s:
            tables = [t for t in Base.metadata.sorted_tables if t.name.startswith("lab_")]
            return {t.name: sorted(map(repr, (await s.execute(t.select())).all())) for t in tables}

    before = await lab_rows()
    body = {"name": "scripted", "scopes": []}  # a key that may write nothing at all
    r = await site.client.post("/api/v1/auth/api-keys", json=body, headers=site.auth)
    key = {"X-API-Key": r.json()["key"]}
    for tool in LAB_TOOLS:
        assert isinstance(await call(site, tool, {"study": study.key}, auth=key), dict)
    assert await lab_rows() == before


async def test_wrong_arguments_and_missing_parts_are_said_plainly(site: Site, monkeypatch):
    study = await site.lab.study()
    ask = {"study": study.key}
    assert "Unknown arguments: score" in await call(site, "lab_results", {**ask, "score": 1})
    assert "stage must be one of" in await call(site, "lab_results", {**ask, "stage": "best"})
    assert "whole number" in await call(site, "lab_results", {**ask, "repeat": "0"})
    assert "has not been started" in await call(site, "lab_results", {**ask, "stage": "pilot"})
    await site.start(study.id, "scripted")
    without(monkeypatch, "results")
    assert "argus.research.results is not installed" in await call(site, "lab_results", ask)
    assert await site.lab.rows(LabStudy)
