"""The Lab over HTTP (plan, task 15). Every trial, check and number in here is scripted."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.routing import iter_route_contexts

from argus.api.v1 import research
from argus.core.errors import Conflict
from argus.db.base import utcnow
from argus.db.models import Run
from argus.research import provenance, seams, simulate, stages
from argus.research.packs.team_fdr.pack import PACK as TEAM_FDR
from argus.research.tables import (
    LabAnchor,
    LabAttempt,
    LabDeviation,
    LabSeries,
    LabStage,
    LabStudy,
    LabTrial,
)
from tests.research import scripted_pack
from tests.research.lab_app import API, Site, open_site, scripted_checks, without
from tests.research.lab_env import COMMIT
from tests.test_runs import API as RUNS


@pytest.fixture
async def site(settings, monkeypatch):
    async with open_site(settings, monkeypatch) as s:
        yield s


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


async def _until(true: Any) -> None:
    """Wait for something another task or thread does."""
    async with asyncio.timeout(10):
        while not true():  # noqa: ASYNC110 - there is no event to wait for
            await asyncio.sleep(0.001)


# ------------------------------------------------------------------ the whole way, on scripted data
async def test_a_scripted_study_from_creation_to_results(site: Site):
    packs = (await site.get("/packs"))["packs"]
    assert {
        "name": "team_fdr",
        "version": TEAM_FDR.version,
        "title": TEAM_FDR.title,
        "study_key": "team-fdr",
    } in packs
    study = await site.post("/studies", {"pack": "team_fdr", "name": "Scripted run"}, status=201)
    sid = study["id"]
    assert (study["key"], study["name"], study["arms"], study["stage"]) == (
        "team-fdr",
        "Scripted run",
        6,
        None,
    )
    assert study["trials"] == {"done": None, "planned": None, "void": None} and study["cost_usd"] is None
    assert study["next_step"] == {"code": "run_scripted", "text": "Run the scripted stage"}
    again = await site.post("/studies", {"pack": "team_fdr"}, status=409)
    assert again["error"]["details"] == {"study_id": sid}
    await site.post("/studies", {"pack": "nothing"}, status=404)

    protocol = await site.get(f"/studies/{sid}/protocol")
    assert (
        protocol["version"] == 1
        and protocol["frozen_at"] is None
        and "models[0].model" in protocol["pilot_values"]
    )
    assert {p["name"] for p in protocol["prompts"]} == set(TEAM_FDR.prompts())
    assert not any(p["changed"] for p in protocol["prompts"])

    gate = await site.get(f"/studies/{sid}/stages/scripted/gate", params={"units": 3})
    assert gate["can_start"] and gate["trials"] == 3 * 2 * 6 and gate["data_class"] == "scripted"
    assert gate["estimate"]["usd"] == 0
    started = await site.start(sid, "scripted", body={"units": 3})
    assert (started["state"], started["planned"], started["done"], started["units"]) == ("running", 36, 0, 3)
    running = await site.get(f"/studies/{sid}")
    assert running["stage_state"] == "running" and running["next_step"]["code"] == "wait"

    await site.drive(sid, "scripted")
    done = await site.get(f"/studies/{sid}")
    assert done["stages"][0] | {"started_at": 0, "finished_at": 0} == {
        **{"stage": "scripted", "repeat": 0, "state": "complete", "data_class": "scripted", "planned": 36},
        **{"done": 36, "pending": 0, "leased": 0, "void": 0, "failed": 0, "cost_usd": 0, "cap_usd": None},
        **{"units": 3, "started_at": 0, "finished_at": 0, "blinded": False, "series_id": None, "round": None},
    }
    assert done["next_step"]["code"] == "finish_protocol" and done["blocked"] is None  # no model named yet

    page = await site.get(f"/studies/{sid}/trials", params={"stage": "scripted", "limit": 5})
    assert page["total"] == 36 and len(page["trials"]) == 5
    row = next(t for t in page["trials"] if t["world"] == "noise")
    assert set(row["scores"]) == {"any_false_finding", "recall", "fdp"} and row["run_id"] is None
    trial = await site.get(f"/trials/{row['id']}")
    assert "findings" in json.loads(trial["output"]) and trial["attempts_log"][0]["outcome"] == "done"
    stored = await site.lab.get(LabTrial, uuid.UUID(row["id"]))
    assert (trial["seed"], trial["data_seed"]) == (str(stored.seed), str(stored.data_seed))  # 63 bits, whole

    matrix = await site.get(f"/studies/{sid}/matrix", params={"stage": "scripted"})
    assert matrix["worlds"] == ["noise", "planted"] and matrix["models"] == ["scripted/team"]
    assert [a["id"] for a in matrix["arms"]] == list("ABCDEF") and matrix["world"] == "noise"
    assert len(matrix["units"]) == 3 and len(matrix["cells"]) == 18
    assert not {"scores", "failure"} & _keys(matrix)

    before = await site.get(f"/studies/{sid}/results", params={"stage": "scripted"})
    assert before["complete"] and before["results"] == []
    results = await site.post(f"/studies/{sid}/results/compute", {"stage": "scripted"})
    assert results["data_class"] == "scripted" and not results["stale"] and not results["blinded"]
    h1 = next(r for r in results["results"] if r["contrast"] == "H1")
    assert h1["kind"] == "primary" and h1["label"].startswith("H1. ") and h1["data_class"] == "scripted"
    rate = next(r for r in results["results"] if r["contrast"] == "rate:any_false_finding:B")
    assert rate["kind"] == "rate" and rate["n"] == 3 and rate["method"]
    # Every number leads to the trials behind it.
    behind = await site.client.get(h1["trial_ids_url"], headers=site.auth)
    assert behind.json()["total"] == 6 and {t["arm"] for t in behind.json()["trials"]} == {"A", "B"}
    trust = {t["key"]: t["state"] for t in results["trust"]}
    assert trust["void"] == "yes" and trust["frozen"] == "pending"
    assert await site.get(f"/studies/{sid}/results", params={"stage": "scripted"}) == results


# ------------------------------------------------------------------ what the API does not take
def test_no_route_accepts_a_result_score_or_data_class():
    from argus.main import create_app

    spec = create_app().openapi()
    schemas = spec["components"]["schemas"]
    banned = {
        "result",
        "results",
        "score",
        "scores",
        "data_class",
        "estimate",
        "value",
        "p_value",
        "p_adjusted",
    }
    banned |= {"ci_low", "ci_high", "trial_set_hash", "output", "outcome_value", "verdict"}
    # Free-form objects by design: the protocol's own designs, and the text of a deviation.
    free = {"DeviationIn.change", "ModelPlan.provider_params"}
    free |= {f"Manifest.{f}" for f in ("worlds", "conditions", "clean_room", "outcomes", "prompts", "params")}
    seen: set[str] = set()

    def walk(node: Any, where: str) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item, where)
        if not isinstance(node, dict):
            return
        if name := str(node.get("$ref", "")).rpartition("/")[2]:
            if name not in seen:
                seen.add(name)
                model = schemas[name]
                assert model.get("additionalProperties") is False, f"{name} takes unknown fields"
                for field, spec in model["properties"].items():
                    assert field not in banned, f"{name}.{field}"
                    walk(spec, f"{name}.{field}")
            return
        if node.get("type") == "object":
            assert where in free, f"{where} is an open object"
        for key in ("anyOf", "allOf", "oneOf", "items", "additionalProperties"):
            walk(node.get(key), where)

    paths = {p: ops for p, ops in spec["paths"].items() if p.startswith(API)}
    assert len(paths) >= 20
    for path, ops in paths.items():
        for method, op in ops.items():
            for p in op.get("parameters", []):
                assert p["name"] not in banned, f"{method} {path}?{p['name']}"
            body = op.get("requestBody", {}).get("content", {})
            assert set(body) <= {"application/json"}
            walk(body.get("application/json", {}).get("schema"), f"{method} {path}")
    assert {"StartIn", "ProtocolIn", "Manifest", "SimulationRequest", "UnblindIn", "ComputeIn"} <= seen


async def test_a_smuggled_result_is_refused(site: Site):
    study = await site.lab.study()
    for body in ({"stage": "scripted", "data_class": "confirmatory"}, {"stage": "scripted", "estimate": 1}):
        await site.post(f"/studies/{study.id}/results/compute", body, status=422)
    await site.start(study.id, "scripted", body={"data_class": "pilot"}, status=422)
    await site.post(f"/studies/{study.id}/unblind", {"stage": "confirm", "reason": "\0"}, status=422)


# ------------------------------------------------------------------ who may do what
def _requests(study: Any, trial: Any) -> dict[tuple[str, str], dict[str, Any]]:
    """A valid request for every route that names something of an account."""
    s, manifest = "/studies/{study_id}", scripted_pack.manifest_dict()
    return {
        ("GET", s): {},
        ("PATCH", s): {"json": {"name": "Mine now"}},
        ("GET", s + "/protocol"): {},
        ("PUT", s + "/protocol"): {"json": {"manifest": manifest}},
        ("POST", s + "/freeze"): {"json": {"confirm_key": scripted_pack.STUDY}},
        ("POST", s + "/deviations"): {"json": {"reason": "scripted", "change": {}}},
        ("POST", s + "/anchors"): {"json": {"stage": "freeze", "location": "scripted-tag"}},
        ("GET", s + "/plan"): {},
        ("GET", s + "/plan.yaml"): {},
        ("PUT", s + "/plan"): {"json": {"text": f"study: {scripted_pack.STUDY}\n"}},
        ("POST", s + "/plan/validate"): {"json": {"text": f"study: {scripted_pack.STUDY}\n"}},
        ("GET", s + "/stages/{stage}/gate"): {},
        ("POST", s + "/stages/{stage}/start"): {"json": {}, "headers": {"Idempotency-Key": "k"}},
        ("POST", s + "/stop"): {},
        ("GET", s + "/trials"): {},
        ("GET", s + "/matrix"): {},
        ("GET", "/trials/{trial_id}"): {},
        ("GET", s + "/results"): {},
        ("POST", s + "/results/compute"): {"json": {"stage": "scripted"}},
        ("POST", s + "/unblind"): {"json": {"stage": "confirm", "reason": "scripted"}},
        ("GET", s + "/export"): {},
        ("GET", s + "/correlations"): {},
        ("GET", s + "/correlations/measures"): {},
        ("GET", s + "/correlations/points"): {"params": {"x": "cost", "y": "right"}},
        ("GET", s + "/correlations/export"): {},
        ("POST", s + "/correlations/compute"): {"json": {"pairs": "all"}},
        ("POST", s + "/stream-ticket"): {},
        ("GET", s + "/stream"): {},
        ("GET", "/checks"): {"params": {"study_id": str(study)}},
        ("POST", "/checks/run"): {"json": {"study_id": str(study)}},
        # Rounds: the series below belongs to the study too.
        ("POST", s + "/rounds/preview"): {"json": {"stage": "scripted", "rounds": 2}},
        ("POST", s + "/rounds"): {
            "json": {"stage": "scripted", "rounds": 2},
            "headers": {"Idempotency-Key": "k"},
        },
        ("GET", s + "/rounds"): {},
        ("POST", "/rounds/{series_id}/stop"): {"json": {}},
        ("POST", "/rounds/{series_id}/resume"): {"json": {}},
        ("POST", "/rounds/{series_id}/add"): {"json": {"rounds": 1}},
        ("GET", "/rounds/{series_id}/results"): {},
        ("POST", "/rounds/{series_id}/results/compute"): {},
        ("GET", "/rounds/{series_id}/export"): {},
        ("POST", s + "/datasets/fetch"): {},
    }


# These name nothing: they answer for the caller, or alike for everybody.
_OF_NOBODY = {("GET", "/status"), ("GET", "/packs"), ("GET", "/datasets"), ("POST", "/simulate")}
_OF_NOBODY |= {("GET", "/datasets/fetch"), ("POST", "/datasets/{name}/fetch")}
_OF_NOBODY |= {("GET", "/studies"), ("POST", "/studies"), ("GET", "/plan-examples")}


def _routes() -> list[tuple[str, str]]:
    """Every route, those of the parts with files of their own included."""
    prefix = research.router.prefix
    found = iter_route_contexts(research.router.routes)
    return [(m, r.path.removeprefix(prefix)) for r in found for m in r.methods]


def _fill(path: str, study: Any, trial: Any) -> str:
    # The series of the fixture has the study's own id: one name less to hand around.
    return path.format(study_id=study, trial_id=trial, stage="scripted", series_id=study, name="gsm8k")


OWNED = sorted(set(_routes()) - _OF_NOBODY)


@pytest.fixture
async def owned(site: Site):
    """A study with trials, and requests for all its routes."""
    study = await site.lab.study()
    await site.start(study.id, "scripted")
    trial = (await site.lab.trials(await site.row(study.id, "scripted")))[0]
    async with site.lab.sessionmaker() as s:
        protocol = await stages.current_protocol(s, study.id)
        fields = {"id": study.id, "study_id": study.id, "protocol_id": protocol.id, "stage": "scripted"}
        s.add(LabSeries(**fields, rounds=1, units=1, state="stopped"))
        await s.commit()
    return site, study, trial


async def test_another_users_study_is_404_on_every_route(owned, monkeypatch):
    site, study, trial = owned
    scripted_checks(monkeypatch)
    requests = _requests(study.id, trial.id)
    assert set(requests) == set(OWNED), "a route is missing from this test"
    before = await site.get(f"/studies/{study.id}")
    for method, path in OWNED:
        r = await site.client.request(
            method,
            API + _fill(path, study.id, trial.id),
            **{**requests[method, path], "headers": site.other | requests[method, path].get("headers", {})},
        )
        assert r.status_code == 404, f"{method} {path}: {r.status_code} {r.text}"
        assert r.json()["error"]["message"] in ("Study not found", "Trial not found", "Rounds not found")
    assert await site.get(f"/studies/{study.id}") == before
    assert (await site.get("/studies", auth=site.other))["studies"] == []


async def test_the_feature_off_is_404_on_every_route(owned):
    site, study, trial = owned
    await site.app.state.features.set("lab", False, None)
    requests = _requests(study.id, trial.id)
    for method, path in _routes():
        given = requests.get((method, path), {})
        # Asked by the owner, by nobody, and with nothing valid in it.
        for kw in ({**given, "headers": site.auth | given.get("headers", {})}, {}):
            r = await site.client.request(method, API + _fill(path, study.id, trial.id), **kw)
            assert r.status_code == 404 and r.json()["error"]["message"] == "Not found", (
                method,
                path,
                r.text,
            )


async def test_every_route_needs_a_sign_in(owned):
    site, study, trial = owned
    for method, path in _routes():
        r = await site.client.request(
            method,
            API + _fill(path, study.id, trial.id),
            **{**_requests(study.id, trial.id).get((method, path), {"json": {}}), "headers": {}},
        )
        assert r.status_code == 401, (method, path, r.status_code)


async def test_writing_needs_the_lab_scope_and_reading_does_not(owned):
    site, study, _ = owned

    async def key(*scopes: str) -> dict[str, str]:
        body = {"name": "scripted", "scopes": list(scopes)}
        r = await site.client.post("/api/v1/auth/api-keys", json=body, headers=site.auth)
        return {"X-API-Key": r.json()["key"]}

    reader, runner, lab = await key(), await key("runs:write"), await key("lab:write")
    start = f"/studies/{study.id}/stages/scripted/start"
    idem = {"Idempotency-Key": "scoped"}
    for who in (reader, runner):
        await site.post(start, headers=idem, auth=who, status=403)
        await site.post(f"/studies/{study.id}/stop", auth=who, status=403)
        assert (await site.get(f"/studies/{study.id}", auth=who))["key"] == scripted_pack.STUDY
        # Arithmetic that changes nothing, and a ticket for a stream the key can read anyway.
        await site.post("/simulate", {"datasets": 10, "agents": [1]}, auth=who)
        await site.post(f"/studies/{study.id}/stream-ticket", auth=who)
    await site.post(start, headers=idem, auth=lab, status=201)


# ------------------------------------------------------------------ starting
async def test_a_repeated_start_starts_one_stage(site: Site, monkeypatch):
    study = await site.lab.study()
    path = f"/studies/{study.id}/stages/scripted/start"
    r = await site.post(path, {"units": 2}, status=422)
    assert "idempotency-key" in r["error"]["message"].lower()

    first = await site.start(study.id, "scripted", key="once", body={"units": 2})
    r = await site.client.post(
        API + path, json={"units": 2}, headers={**site.auth, "Idempotency-Key": "once"}
    )
    assert r.status_code == 201 and r.json() == first and r.headers["Idempotent-Replayed"] == "true"
    changed = await site.start(study.id, "scripted", key="once", body={"units": 3}, status=409)
    assert "different request body" in changed["error"]["message"]
    # The record keeps the key too, for when the cache has forgotten the answer.
    monkeypatch.setattr(research, "idempotent", lambda request, cache, owner, status, run: run())
    assert await site.start(study.id, "scripted", key="once", body={"units": 2}) == first
    assert len(await site.lab.rows(LabStage)) == 1
    assert len(await site.lab.rows(LabTrial)) == first["planned"] == 2 * 2 * 3


async def test_two_starts_at_once_start_one_stage(site: Site):
    study = await site.lab.study()
    headers = {**site.auth, "Idempotency-Key": "twice"}
    path = f"{API}/studies/{study.id}/stages/scripted/start"
    answers = await asyncio.gather(*(site.client.post(path, json={}, headers=headers) for _ in range(2)))
    assert {r.status_code for r in answers} <= {201, 409} and 201 in {r.status_code for r in answers}
    assert len(await site.lab.rows(LabStage)) == 1 and len(await site.lab.rows(LabTrial)) == 18


async def test_a_refused_start_gives_every_reason(site: Site, monkeypatch):
    monkeypatch.setattr(seams, "required_checks", lambda pack, stage: ["C10"])
    study = await site.lab.study()
    r = await site.start(study.id, "confirm", status=409)
    assert r["error"]["code"] == "stage_refused"
    reasons = {x["code"]: x for x in r["error"]["details"]["reasons"]}
    assert {"not_frozen", "check_not_run"} <= set(reasons) and reasons["check_not_run"]["check_id"] == "C10"
    gate = await site.get(f"/studies/{study.id}/stages/confirm/gate")
    assert not gate["can_start"] and {x["code"] for x in gate["reasons"]} == set(reasons)
    shown = await site.get(f"/studies/{study.id}")
    assert shown["blocked"]["check_id"] == "C10" and shown["next_step"] == {
        "code": "run_check",
        "text": "Run check C10",
    }


async def test_the_gate_leaves_the_cap_to_the_start(site: Site):
    """A page asks before the person has typed a cap. The start itself refuses without one."""
    study = await site.lab.study(budget={"trial_usd": "PILOT", "stage_usd": "PILOT"})
    path = f"/studies/{study.id}/stages/smoke/gate"
    gate = await site.get(path)
    assert gate["can_start"] and gate["cap_usd"] is None and gate["estimate"]["usd"] is None
    assert not (await site.get(path, params={"max_usd": 0.5}))["can_start"]  # no room for one trial
    refused = await site.start(study.id, "smoke", status=409)
    assert refused["error"]["details"]["reasons"][0]["code"] == "cap_missing"
    assert (await site.start(study.id, "smoke", body={"max_usd": 5}))["cap_usd"] == 5


async def test_a_design_too_large_to_plan_is_refused_before_it_is_expanded(site: Site, monkeypatch):
    study = await site.lab.study(units={"per_world": 10**12})
    monkeypatch.setattr(stages, "expand", lambda *a, **kw: pytest.fail("expanded"))
    gate = await site.get(f"/studies/{study.id}/stages/confirm/gate")
    assert "design_too_large" in {r["code"] for r in gate["reasons"]}


async def test_stop_and_continue(site: Site):
    study = await site.lab.study()
    await site.post(f"/studies/{study.id}/stop", status=409)
    await site.start(study.id, "scripted")
    stopped = await site.post(f"/studies/{study.id}/stop")
    assert (stopped["stage"], stopped["state"]) == ("scripted", "stopped")
    shown = await site.get(f"/studies/{study.id}")
    assert shown["next_step"] == {"code": "continue_scripted", "text": "Continue the scripted stage"}
    assert (await site.start(study.id, "scripted"))["state"] == "running"
    assert len(await site.lab.rows(LabStage)) == 1


async def test_a_study_is_renamed_and_capped(site: Site):
    study = await site.lab.study()
    r = await site.call("PATCH", f"/studies/{study.id}", json={"name": "Renamed", "cap_usd": 20})
    assert (r["name"], r["cap_usd"], r["stages"]) == ("Renamed", 20, [])
    r = await site.call("PATCH", f"/studies/{study.id}", json={"description": "Scripted", "cap_usd": None})
    assert (r["name"], r["cap_usd"], r["description"]) == ("Renamed", None, "Scripted")
    for bad in ({"cap_usd": 0}, {"cap_usd": -1}, {"status": "done"}, {"spent_usd": 0}, {"name": ""}):
        await site.call("PATCH", f"/studies/{study.id}", json=bad, status=422)


# ------------------------------------------------------------------ the protocol
async def test_a_draft_is_saved_and_a_frozen_protocol_is_not(site: Site):
    study = await site.lab.study()
    path = f"/studies/{study.id}/protocol"
    changed = scripted_pack.manifest_dict(
        question="Is this scripted?", clean_room={"debate": {"enabled": True}}
    )
    saved = await site.call("PUT", path, json={"manifest": changed})
    assert saved["manifest"]["question"] == "Is this scripted?" and saved["version"] == 1
    assert "debate.enabled" in [d["path"] for d in saved["clean_room_diff"]]

    broken = await site.call(
        "PUT", path, json={"manifest": {**changed, "primary": {"alpha": 2, "contrasts": []}}}, status=422
    )
    assert ["body", "manifest", "primary", "alpha"] in [
        e["loc"] for e in broken["error"]["details"]["errors"]
    ]
    foreign = await site.call("PUT", path, json={"manifest": {**changed, "study": "team-fdr"}}, status=422)
    assert foreign["error"]["details"]["errors"][0]["loc"] == ["manifest", "study"]

    # A stage ran under version 1: it stays what its trials followed.
    await site.start(study.id, "scripted")
    assert (await site.call("PUT", path, json={"manifest": scripted_pack.manifest_dict()}))["version"] == 2
    await site.lab.freeze(study)
    refused = await site.call("PUT", path, json={"manifest": changed}, status=409)
    assert "deviation" in refused["error"]["message"]


async def test_freeze_refusal_lists_every_reason(site: Site, monkeypatch):
    monkeypatch.setattr(provenance, "code_commit", lambda: "d" * 40 + "-dirty")
    monkeypatch.setattr(provenance, "dirty_files", lambda: ["scripted.py"])
    study = await site.lab.study(
        budget={"trial_usd": "PILOT", "stage_usd": 1},
        prompts={"scripted": "sha256:" + "0" * 64},
        pack={"name": scripted_pack.NAME, "version": "0.9.0"},
    )
    path = f"/studies/{study.id}/freeze"
    assert "scripted-study" in (await site.post(path, {"confirm_key": "yes"}, status=400))["error"]["message"]
    for checks_there, code in ((False, "checks_unavailable"), (True, "check_missing")):
        with monkeypatch.context() as patch:
            scripted_checks(patch) if checks_there else without(patch, "checks")
            r = await site.post(path, {"confirm_key": scripted_pack.STUDY}, status=409)
        codes = [x["code"] for x in r["error"]["details"]["reasons"]]
        assert codes == ["pilot_value", "pack_version", "prompt_changed", "tree_dirty", code]
    assert (await site.get(f"/studies/{study.id}/protocol"))["frozen_at"] is None


async def test_freeze_then_deviate_and_say_where_the_hash_is_posted(site: Site, monkeypatch):
    monkeypatch.setattr(provenance, "code_commit", lambda: COMMIT)
    monkeypatch.setattr(provenance, "dirty_files", list)
    scripted_checks(monkeypatch)
    sys.modules["argus.research.checks"].required_checks = lambda pack, stage: []
    hashes = {k: f"sha256:{stages.sha256_text(v)}" for k, v in scripted_pack.PACK.prompts().items()}
    study = await site.lab.study(prompts=hashes)
    base = f"/studies/{study.id}"
    await site.post(f"{base}/deviations", {"reason": "too soon"}, status=409)  # a draft is edited instead
    frozen = await site.post(f"{base}/freeze", {"confirm_key": scripted_pack.STUDY})
    assert frozen["commit"] == COMMIT and frozen["anchors"][0]["head_hash"] == frozen["sha256"]
    assert frozen["anchors"][0]["location"] is None
    await site.post(f"{base}/freeze", {"confirm_key": scripted_pack.STUDY}, status=409)

    await site.post(f"{base}/anchors", {"stage": "freeze", "location": " "}, status=422)
    await site.post(f"{base}/anchors", {"stage": "pilot", "location": "tag"}, status=404)
    wrong = {"stage": "freeze", "location": "tag", "head_hash": "0" * 64}
    await site.post(f"{base}/anchors", wrong, status=404)  # nobody can add a hash of their own
    posted = await site.post(f"{base}/anchors", {"stage": "freeze", "location": "scripted-tag"}, status=201)
    assert [(a["stage"], a["location"]) for a in posted["anchors"]] == [("freeze", "scripted-tag")]
    assert len(await site.lab.rows(LabAnchor)) == 2  # append-only: the place is a row of its own

    body = {"reason": "A scripted reason", "change": {"description": "Scripted"}}
    made = await site.post(f"{base}/deviations", body, status=201)
    assert made["kind"] == "change" and made["change"] == body["change"]
    await site.post(f"{base}/deviations", {**body, "reason": "  "}, status=422)
    assert [d["reason"] for d in (await site.get(f"{base}/protocol"))["deviations"]] == ["A scripted reason"]
    assert (await site.get(base))["protocol"]["sha256"] == frozen["sha256"]


async def test_which_hash_was_posted_must_be_said_when_two_wait(site: Site):
    study = await site.lab.study()
    async with site.lab.sessionmaker() as s:
        for c in "ab":
            s.add(LabAnchor(study_id=study.id, stage="pilot", head_hash=c * 64))
        await s.commit()
    body = {"stage": "pilot", "location": "scripted-tag"}
    r = await site.post(f"/studies/{study.id}/anchors", body, status=409)
    assert r["error"]["details"]["head_hashes"] == ["a" * 64, "b" * 64]
    r = await site.post(f"/studies/{study.id}/anchors", {**body, "head_hash": "b" * 64}, status=201)
    assert {a["head_hash"][0]: a["location"] for a in r["anchors"]} == {"a": None, "b": "scripted-tag"}


# ------------------------------------------------------------------ trials
async def test_trials_come_in_pages_and_by_filter(site: Site):
    study = await site.lab.study()
    path = f"/studies/{study.id}/trials"
    assert await site.get(path) == {"trials": [], "next_cursor": None, "total": 0}
    assert (await site.get(f"/studies/{study.id}/matrix"))["cells"] == []
    await site.get(path, params={"stage": "pilot"}, status=404)
    await site.start(study.id, "scripted")
    await site.drive(study.id, "scripted")
    seen, cursor = [], ""
    while cursor is not None:
        page = await site.get(path, params={"limit": 7, "cursor": cursor})
        assert page["total"] == 18
        seen += page["trials"]
        cursor = page["next_cursor"]
    assert [t["order_index"] for t in seen] == list(range(18))
    arm_a = await site.get(path, params={"arm": "A", "model": "", "state": "done"})
    assert arm_a["total"] == 6 and {t["arm"] for t in arm_a["trials"]} == {"A"}
    assert (await site.get(path, params={"state": "void"}))["total"] == 0
    for bad in ({"cursor": "x"}, {"limit": 0}, {"limit": 1000}, {"state": "good"}, {"repeat": -1}):
        await site.get(path, params=bad, status=422)


async def test_a_trials_run_opens_for_its_owner(owned):
    site, _, trial = owned
    async with site.lab.sessionmaker() as s:
        run = Run(
            owner_id=site.lab.owner_id, topic="Task", status="completed", kind="lab", executor="lab-worker"
        )
        s.add(run)
        await s.flush()
        (await s.get_one(LabTrial, trial.id)).run_id = run.id
        await s.commit()
    run_id = (await site.get(f"/trials/{trial.id}"))["run_id"]
    assert run_id == str(run.id)
    assert (await site.client.get(f"{RUNS}/{run_id}", headers=site.auth)).status_code == 200
    assert (await site.client.get(f"{RUNS}/{run_id}", headers=site.other)).status_code == 404


# ------------------------------------------------------------------ blinding
async def _is_blind(site: Site, study: LabStudy) -> None:
    base, at = f"/studies/{study.id}", {"stage": "confirm"}
    info = (await site.get(base))["stages"][0]
    assert info["blinded"] and 0 < info["done"] < info["planned"]
    trials = await site.get(f"{base}/trials", params={**at, "limit": 200, "state": "done"})
    assert trials["total"] == info["done"] and all(t["scores"] is None for t in trials["trials"])
    detail = await site.get(f"/trials/{trials['trials'][0]['id']}")
    assert detail["scores"] is None and detail["output"] is None and detail["attempts_log"]
    results = await site.get(f"{base}/results", params=at)
    assert results["blinded"] and not results["complete"] and results["results"] == []
    for text in (json.dumps(trials), json.dumps(detail), json.dumps(results), json.dumps(info)):
        assert '"right"' not in text and "scripted_oracle" not in text  # the metric and its oracle
    assert not _keys(await site.get(f"{base}/matrix", params=at)) & {"scores", "failure", "estimate"}


async def test_a_running_confirmatory_stage_shows_no_outcome(site: Site, monkeypatch):
    study = await site.half_done_confirm()
    await _is_blind(site, study)
    base = f"/studies/{study.id}"
    r = await site.post(f"{base}/results/compute", {"stage": "confirm"}, status=409)
    assert "closed" in r["error"]["message"]
    never = SimpleNamespace(build=lambda *a, **kw: pytest.fail("a blinded stage was exported"))
    monkeypatch.setitem(sys.modules, "argus.research.bundle", never)
    assert (
        "closed"
        in (await site.get(f"{base}/export", params={"stage": "confirm"}, status=409))["error"]["message"]
    )
    # Stopping the stage does not open it either.
    await site.post(f"{base}/stop")
    await _is_blind(site, study)


async def test_the_live_stream_of_a_blinded_stage_shows_no_outcome(site: Site, monkeypatch):
    monkeypatch.setattr(research, "POLL_S", 0.005)
    study = await site.half_done_confirm()
    events = asyncio.create_task(_events(site, study.id))
    await asyncio.sleep(0.03)
    await site.drive(study.id, "confirm", trials=3)
    await site.post(f"/studies/{study.id}/stop")
    found = await asyncio.wait_for(events, 10)
    assert found and all(e["blinded"] for e in found)
    assert not {"scores", "estimate", "results", "right"} & _keys(found)


async def test_results_open_when_the_stage_is_complete(site: Site):
    study = await site.half_done_confirm()
    await site.drive(study.id, "confirm")
    base, at = f"/studies/{study.id}", {"stage": "confirm"}
    assert (await site.get(base))["next_step"]["code"] == "compute_results"
    trials = await site.get(f"{base}/trials", params=at)
    assert all(set(t["scores"]) == {"right"} for t in trials["trials"])
    assert (await site.get(f"/trials/{trials['trials'][0]['id']}"))["output"]
    results = await site.post(f"{base}/results/compute", at)
    assert results["data_class"] == "confirmatory" and results["complete"]
    trust = {t["key"]: t for t in results["trust"]}
    assert trust["model"]["state"] == "yes" and trust["deviations"]["state"] == "yes"
    assert trust["anchor"]["state"] == "pending"  # there is a hash, and nobody posted it yet
    assert (await site.get(base))["next_step"]["code"] == "post_anchor"
    await site.post(f"{base}/unblind", {**at, "reason": "scripted"}, status=409)  # nothing left to open


async def test_unblinding_needs_a_reason_and_is_recorded(site: Site):
    study = await site.half_done_confirm()
    path = f"/studies/{study.id}/unblind"
    for body in ({"stage": "confirm"}, {"stage": "confirm", "reason": " "}):
        await site.post(path, body, status=422)
    await _is_blind(site, study)
    opened = await site.post(path, {"stage": "confirm", "reason": "A scripted emergency"})
    assert not opened["blinded"] and not opened["complete"]
    (deviation,) = await site.lab.rows(LabDeviation)
    assert (deviation.kind, deviation.reason) == ("unblind", "A scripted emergency")
    assert next(t for t in opened["trust"] if t["key"] == "deviations")["state"] == "no"
    protocol = await site.get(f"/studies/{study.id}/protocol")
    assert protocol["deviations"][0]["kind"] == "unblind"
    computed = await site.post(f"/studies/{study.id}/results/compute", {"stage": "confirm"})
    assert computed["results"] and all(r["data_class"] == "confirmatory" for r in computed["results"])


async def test_an_edited_record_shows_in_the_trust_panel(site: Site):
    study = await site.half_done_confirm()
    row = await site.drive(study.id, "confirm")
    at = {"stage": "confirm"}
    assert not (await site.post(f"/studies/{study.id}/results/compute", at))["stale"]
    async with site.lab.sessionmaker() as s:
        trial = (await site.lab.trials(row))[0]
        (await s.get_one(LabTrial, trial.id)).row_hash = "0" * 64
        attempt = (await site.lab.attempts(trial))[0]
        (await s.get_one(LabAttempt, attempt.id)).served_models = ["another-scripted-model"]
        await s.commit()
    results = await site.get(f"/studies/{study.id}/results", params=at)
    trust = {t["key"]: t for t in results["trust"]}
    assert results["stale"] and trust["anchor"]["state"] == "no"
    assert trust["model"]["state"] == "no" and "another-scripted-model" in trust["model"]["detail"]


# ------------------------------------------------------------------ the export
async def test_export_gives_the_bundle_of_one_stage(site: Site, monkeypatch):
    study = await site.lab.study()
    await site.start(study.id, "scripted")
    await site.drive(study.id, "scripted")
    path = f"/studies/{study.id}/export?stage=scripted"
    with monkeypatch.context() as patch:
        without(patch, "bundle")
        assert "bundle" in (await site.get(path, status=503))["error"]["message"]
    asked = []

    async def build(db, study, stage, out, repeat=0, *, settings):
        asked.append((study.key, stage, repeat, out))
        if len(asked) > 1:
            raise Conflict("Scripted refusal")
        out.write_bytes(b"PK scripted file")
        return out

    monkeypatch.setitem(sys.modules, "argus.research.bundle", SimpleNamespace(build=build))
    r = await site.get(path)
    assert r.content == b"PK scripted file" and r.headers["content-type"] == "application/zip"
    assert "scripted-study-scripted-r0-scripted.zip" in r.headers["content-disposition"]
    await site.get(path, status=409)
    assert [a[:3] for a in asked] == [("scripted-study", "scripted", 0)] * 2
    assert not any(a[3].parent.exists() for a in asked)  # nothing is left behind


# ------------------------------------------------------------------ live progress
async def _events(site: Site, study_id: Any, **kw: Any) -> list[dict[str, Any]]:
    kw = kw or {"headers": site.auth}
    async with site.client.stream("GET", f"{API}/studies/{study_id}/stream", **kw) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        blocks = [b async for b in r.aiter_text()]
    out = []
    for block in "".join(blocks).split("\n\n"):
        if block.startswith("event: progress\ndata: "):
            out.append(json.loads(block.removeprefix("event: progress\ndata: ")))
        elif block:
            assert block == ": keep-alive"
            out.append({"heartbeat": True})
    return out


async def test_progress_is_streamed_until_the_stage_ends(site: Site, monkeypatch):
    monkeypatch.setattr(research, "POLL_S", 0.005)
    monkeypatch.setattr(research, "HEARTBEAT_S", 0.01)
    study = await site.lab.study()
    await site.start(study.id, "scripted")
    events = asyncio.create_task(_events(site, study.id))
    await asyncio.sleep(0.1)
    await site.drive(study.id, "scripted", batch=5)
    found = await asyncio.wait_for(events, 10)
    assert {"heartbeat": True} in found
    infos = [e for e in found if "stage" in e]
    assert (infos[0]["state"], infos[0]["done"]) == ("running", 0)
    assert (infos[-1]["state"], infos[-1]["done"]) == ("complete", 18)
    assert infos[-1] == (await site.get(f"/studies/{study.id}"))["stages"][0]
    assert not site.app.state.sse.buffers


async def test_a_stream_ticket_is_single_use_and_for_one_study(site: Site):
    study = await site.lab.study()
    ticket = (await site.post(f"/studies/{study.id}/stream-ticket"))["ticket"]
    url = f"/studies/{study.id}/stream"
    await site.get(url, auth={}, status=401)
    await site.get(url, auth={}, params={"ticket": "scripted"}, status=401)
    assert await _events(site, study.id, params={"ticket": ticket}) == []  # nothing has started: it ends
    await site.get(url, auth={}, params={"ticket": ticket}, status=401)
    run_only = (await site.post(f"/studies/{study.id}/stream-ticket"))["ticket"]
    r = await site.client.get(f"{RUNS}/{uuid.uuid4()}/events/stream", params={"ticket": run_only})
    assert r.status_code == 401


async def test_a_server_that_stops_ends_the_stream(site: Site):
    study = await site.lab.study()
    await site.start(study.id, "scripted")
    events = asyncio.create_task(_events(site, study.id))
    await _until(lambda: site.app.state.sse.buffers)
    site.app.state.sse.shutdown()  # with two seconds between looks, it is this that wakes it
    assert len(await asyncio.wait_for(events, 1.5)) == 1


# ------------------------------------------------------------------ simulations
async def test_simulate_answers_within_limits(site: Site):
    body = {"kind": "team_fdr", "tests": 40, "real_effects": 0, "agents": [1, 4], "datasets": 200, "seed": 1}
    r = await site.post("/simulate", body)
    assert r["data_class"] == "scripted" and r["series"][0]["id"] == "lead_only"
    point = r["series"][0]["points"][0]
    assert set(point) == {"agents", "rate", "ci_low", "ci_high", "k", "n"} and point["n"] == 200
    assert (await site.post("/simulate", body))["series"] == r["series"]
    with_effects = await site.post("/simulate", {**body, "real_effects": 4})
    assert {"recall", "fdp"} <= set(with_effects["series"][0]["points"][0])
    for bad in ({"datasets": 10**9}, {"tests": 2000, "datasets": 200_000}, {"agents": []}, {"kind": "x"}):
        await site.post("/simulate", {**body, **bad}, status=422)


async def test_simulations_run_off_the_event_loop_and_a_few_at_a_time(site: Site, monkeypatch):
    go, threads = threading.Event(), []

    def slow(request):
        threads.append(threading.current_thread())
        assert go.wait(10)
        return simulate_now(request)

    simulate_now = simulate.simulate
    monkeypatch.setattr(simulate, "simulate", slow)
    body = {"datasets": 10, "agents": [1]}
    running = [asyncio.create_task(site.post("/simulate", body)) for _ in range(research.SIMULATIONS)]
    await _until(lambda: len(threads) == 2)
    r = await site.post("/simulate", body, status=429)  # answered while the others still run
    assert r["error"]["code"] == "rate_limited"
    waiting = asyncio.create_task(site.post("/simulate", body, auth=site.other))  # another account waits
    await asyncio.sleep(0.02)
    assert not waiting.done()
    go.set()
    assert len(await asyncio.gather(*running, waiting)) == 3
    assert all(t is not threading.main_thread() and t.daemon for t in threads)
    await site.post("/simulate", body)


async def test_computing_leaves_the_event_loop_free(site: Site, monkeypatch):
    from argus.research import results

    study = await site.lab.study()
    await site.start(study.id, "scripted")
    await site.drive(study.id, "scripted")
    go, there, compute_now = threading.Event(), threading.Event(), results._registered

    def slow(data):
        there.set()
        assert go.wait(10) and threading.current_thread() is not threading.main_thread()
        return compute_now(data)

    monkeypatch.setattr(results, "_registered", slow)
    path, body = f"/studies/{study.id}/results/compute", {"stage": "scripted"}
    first = asyncio.create_task(site.post(path, body))
    await _until(there.is_set)
    await site.post(path, body, status=429)
    go.set()
    assert (await first)["results"]


_NO_NUMPY = """
import asyncio, sys
for name in ("numpy", "scipy", "pyarrow"):
    sys.modules[name] = None  # as if the dependency group were not installed
from httpx import ASGITransport, AsyncClient
from argus.core.config import Settings
from argus.main import create_app

async def main():
    app = create_app(Settings(env="test", database_url="sqlite+aiosqlite:///" + sys.argv[1], lab_enabled=True,
                              secret_key="test-secret-key-long-enough-1234567890", model_price_feed_url="",
                              data_dir=sys.argv[1] + ".data"))
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            who = {"email": "a@example.com", "password": "correct horse battery staple"}
            await c.post("/api/v1/auth/register", json=who)
            token = (await c.post("/api/v1/auth/login", json=who)).json()["access_token"]
            c.headers["Authorization"] = "Bearer " + token
            for method, path, body in (("GET", "/status", None), ("GET", "/datasets", None),
                                       ("POST", "/simulate", {}), ("GET", "/packs", None)):
                r = await c.request(method, "/api/v1/research" + path, json=body)
                print(path, r.status_code, r.json().get("error", {}).get("message", ""))
asyncio.run(main())
"""


def test_without_numpy_the_app_starts_and_a_simulation_says_what_is_missing(tmp_path):
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _NO_NUMPY, str(tmp_path / "scripted.db")],
        capture_output=True,
        text=True,
        timeout=120,
    )
    lines = [x for x in out.stdout.splitlines() if x.startswith("/")]
    assert lines[:2] == ["/status 200 ", "/datasets 200 "], out.stdout + out.stderr
    assert lines[2].startswith("/simulate 503 This server has no numpy") and "group 'lab'" in lines[2]
    assert lines[3].startswith("/packs 503 This server has no numpy")


# ------------------------------------------------------------------ checks, status, datasets
async def test_checks_run_in_the_background(site: Site, monkeypatch):
    hold = threading.Event()
    calls = scripted_checks(monkeypatch, {"C10": "fail"}, hold=hold)
    study = await site.lab.study()
    r = await site.get("/checks", params={"study_id": str(study.id)})
    assert [c["id"] for c in r["checks"]] == [f"C{i}" for i in range(1, 14)] and r["commit"] == COMMIT
    assert {c["status"] for c in r["checks"]} == {"not_run"} and len(r["settings_hash"]) == 64
    assert (await site.get("/checks"))["settings_hash"] is None

    body = {"ids": ["C3", "C10"], "study_id": str(study.id)}
    now = await site.post("/checks/run", body, status=202)  # answers while they run
    assert {c["status"] for c in now["checks"]} == {"not_run"}
    assert (await site.post("/checks/run", body, status=429))["error"]["message"].startswith(
        "Checks are running"
    )
    hold.set()
    offload = site.app.state.lab_offload
    await asyncio.gather(*offload._jobs)
    assert calls == [(["C3", "C10"], scripted_pack.STUDY)]
    found = {c["id"]: c for c in (await site.get("/checks", params={"study_id": str(study.id)}))["checks"]}
    assert (found["C3"]["status"], found["C10"]["status"], found["C1"]["status"]) == (
        "pass",
        "fail",
        "not_run",
    )
    status = await site.get("/status")
    assert status["checks"] == {
        "passed": 1,
        "total": 13,
        "failed": ["C10"],
        "not_run": [f"C{i}" for i in range(1, 14) if i not in (3, 10)],
    }
    await site.post("/checks/run", {"ids": ["C99"]}, status=404)
    await site.post("/checks/run", {"ids": []}, status=422)


async def test_without_the_checks_module_nothing_has_run_and_nothing_can(site: Site, monkeypatch):
    without(monkeypatch, "checks")
    r = await site.get("/checks")
    assert len(r["checks"]) == 13 and {c["status"] for c in r["checks"]} == {"not_run"}
    refused = await site.post("/checks/run", status=503)
    assert "argus.research.checks is not installed" in refused["error"]["message"]


async def test_status_counts_this_accounts_spend_of_this_month(site: Site):
    study = await site.half_done_confirm()
    row = await site.row(study.id, "confirm")
    async with site.lab.sessionmaker() as s:
        for t, days in zip((await site.lab.trials(row))[:2], (0, 40), strict=True):
            a = await s.get_one(LabAttempt, (await site.lab.attempts(t))[0].id)
            a.cost_usd, a.started_at = 0.25, utcnow() - timedelta(days=days)
        await s.commit()
    status = await site.get("/status")
    assert status["spend"] == {"month_usd": 0.25, "cap_usd": None}
    assert (status["commit"], status["dirty"]) == (COMMIT, False)
    assert (await site.get("/status", auth=site.other))["spend"]["month_usd"] == 0


async def test_datasets_are_listed_with_their_licences(site: Site):
    rows = {d["name"]: d for d in (await site.get("/datasets"))["datasets"]}
    assert rows["humaneval_plus"]["licence"] == "Apache-2.0" and not rows["humaneval_plus"]["loaded"]
    assert (
        rows["humaneval_plus"]["item_count"] is None
        and rows["team_fdr_worlds"]["self_test"]["status"] == "not_run"
    )
