"""A study's plan over HTTP. Every trial is scripted."""

from __future__ import annotations

import pytest

from argus.research import planfile
from argus.research.manifest import digest
from argus.research.plan_report import PlanReport
from argus.research.tables import LabProtocol
from tests.research.lab_app import Site, open_site

PLAN = "# Mine\nstudy: scripted-study\nrounds: 3\nrecord: [right, cost]\n"


@pytest.fixture
async def site(settings, monkeypatch):
    async with open_site(settings, monkeypatch) as s:
        yield s


async def test_validating_a_plan_says_what_it_comes_to_and_stores_nothing(site: Site):
    study = await site.lab.study()
    before = (await site.lab.rows(LabProtocol))[0].sha256
    r = await site.post(f"/studies/{study.id}/plan/validate", {"text": PLAN})
    assert r["ok"] and r["problems"] == [] and r["sha256"] == digest(planfile.parse(PLAN).manifest)
    assert set(r["report"]) == set(PlanReport.model_fields)
    assert (r["report"]["rounds"], r["report"]["trials_per_round"]) == (3, 48)
    assert r["report"]["estimate"] == {
        "usd": None,
        "basis": "no estimate yet: run the smoke stage first",
    }
    rows = await site.lab.rows(LabProtocol)
    assert [(p.sha256, p.source) for p in rows] == [(before, "")]


async def test_a_plan_with_mistakes_is_an_answer_and_not_an_error(site: Site):
    study = await site.lab.study()
    r = await site.post(f"/studies/{study.id}/plan/validate", {"text": PLAN + "roundz: 1\n"})
    assert r == {
        "ok": False,
        "problems": [
            {
                "line": 5,
                "column": 1,
                "path": "roundz",
                "text": "roundz: there is no such setting. Did you mean rounds?",
            }
        ],
        "sha256": None,
        "report": None,
    }
    # Another study's plan has nothing to do here.
    r = await site.post(f"/studies/{study.id}/plan/validate", {"text": "# x\nstudy: team-fdr\n"})
    assert not r["ok"] and r["problems"][0]["line"] == 2 and "scripted-study" in r["problems"][0]["text"]


async def test_a_plan_is_stored_and_read_back_as_it_was_written(site: Site):
    study = await site.lab.study()
    stored = await site.call("PUT", f"/studies/{study.id}/plan", json={"text": PLAN})
    assert (stored["text"], stored["version"], stored["frozen_at"]) == (PLAN, 1, None)
    assert stored["report"]["rounds"] == 3
    again = await site.get(f"/studies/{study.id}/plan")
    assert again == stored
    protocol = await site.get(f"/studies/{study.id}/protocol")
    assert protocol["sha256"] == stored["sha256"] and protocol["manifest"]["rounds"]["count"] == 3
    r = await site.get(f"/studies/{study.id}/plan.yaml")
    assert r.text == PLAN and r.headers["content-type"].startswith("text/yaml")
    assert r.headers["content-disposition"] == 'attachment; filename="scripted-study-plan-v1.yaml"'


async def test_a_protocol_that_no_file_made_has_a_plan_too(site: Site):
    study = await site.lab.study()
    plan = await site.get(f"/studies/{study.id}/plan")
    assert digest(planfile.parse(plan["text"]).manifest) == plan["sha256"]


async def test_the_text_is_kept_only_while_it_still_means_the_protocol(site: Site):
    study = await site.lab.study()
    await site.call("PUT", f"/studies/{study.id}/plan", json={"text": PLAN})
    async with site.lab.sessionmaker() as s:
        row = await s.get_one(LabProtocol, (await site.lab.rows(LabProtocol))[0].id)
        row.source = PLAN.replace("rounds: 3", "rounds: 4")
        await s.commit()
    plan = await site.get(f"/studies/{study.id}/plan")
    assert plan["text"] != PLAN and digest(planfile.parse(plan["text"]).manifest) == plan["sha256"]


async def test_a_refused_plan_gives_every_problem_and_changes_nothing(site: Site):
    study = await site.lab.study()
    body = {"text": PLAN + "roundz: 1\nstages: {pilot: 90}\n"}
    r = await site.call("PUT", f"/studies/{study.id}/plan", json=body, status=422)
    assert [p["line"] for p in r["error"]["details"]["problems"]] == [5, 6]
    r = await site.call("PUT", f"/studies/{study.id}/plan", json={"text": "study: team-fdr\n"}, status=422)
    assert len(r["error"]["details"]["problems"]) == 1
    assert (await site.lab.rows(LabProtocol))[0].source == ""


async def test_a_frozen_plan_is_not_replaced(site: Site):
    study = await site.lab.study()
    await site.lab.freeze(study)
    await site.call("PUT", f"/studies/{study.id}/plan", json={"text": PLAN}, status=409)
    plan = await site.get(f"/studies/{study.id}/plan")
    assert plan["frozen_at"] is not None
    # A frozen study can still try out its next plan.
    assert (await site.post(f"/studies/{study.id}/plan/validate", {"text": PLAN}))["ok"]


async def test_a_plan_is_its_owners(site: Site):
    study = await site.lab.study()
    path = f"/studies/{study.id}/plan"
    await site.get(path, auth=site.other, status=404)
    await site.get(path + ".yaml", auth=site.other, status=404)
    await site.call("PUT", path, json={"text": PLAN}, auth=site.other, status=404)
    await site.post(path + "/validate", {"text": PLAN}, auth=site.other, status=404)
    await site.get(path, auth={}, status=401)
    await site.post(path + "/validate", {"text": PLAN}, auth={}, status=401)


async def test_the_text_has_a_limit(site: Site):
    study = await site.lab.study()
    long = {"text": "#" * 200_001}
    await site.call("PUT", f"/studies/{study.id}/plan", json=long, status=422)
    await site.post(f"/studies/{study.id}/plan/validate", long, status=422)
    await site.post(f"/studies/{study.id}/plan/validate", {"text": "a\u0000b"}, status=422)


async def test_a_plan_can_be_checked_with_a_key_that_only_reads(site: Site):
    study = await site.lab.study()
    r = await site.client.post(
        "/api/v1/auth/api-keys", json={"name": "scripted", "scopes": []}, headers=site.auth
    )
    auth = {"X-API-Key": r.json()["key"]}
    await site.post(f"/studies/{study.id}/plan/validate", {"text": PLAN}, auth=auth)
    await site.call("PUT", f"/studies/{study.id}/plan", json={"text": PLAN}, auth=auth, status=403)


async def test_the_examples(site: Site):
    found = (await site.get("/plan-examples"))["examples"]
    assert {(e["name"], e["title"], e["study_key"], e["text"]) for e in found} == {
        (e.name, e.title, e.study_key, e.text) for e in planfile.examples()
    }
