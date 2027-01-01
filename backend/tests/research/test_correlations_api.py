"""Correlations over HTTP and at the shell. Every trial in here is scripted."""

from __future__ import annotations

import csv
import io
import json
import uuid
import zipfile

import pytest

from argus.providers.types import Usage
from argus.research import cli, seams
from argus.research.packs.base import Raw, Unit
from argus.research.tables import LabSeries, LabStage, LabTrial
from tests.research import scripted_pack
from tests.research.lab_app import Site, open_site
from tests.research.lab_env import sqlite_url

PLAN = {"registered": [["tokens", "right"], ["turns", "tokens"]], "by": ["dataset"], "method": ["pearson"]}


def act(self, spec, m, cost):
    turns = 1 + spec.data_seed % 5 + spec.seed % 3
    usage = Usage(input_tokens=10 * turns + spec.seed % 7, output_tokens=turns)
    answer = spec.data_seed % 2 if spec.seed % 9 > turns else 2
    return Raw(output=json.dumps({"answer": answer}), usage=usage, detail={"measures": {"turns": turns}})


def units(self, stage, m):
    n = m.units.per_world if stage == "confirm" else getattr(m.stages, stage)
    return [Unit(f"{w}/{i:04d}", w, {"dataset": f"set-{i % 2}"}) for w in m.worlds for i in range(n)]


@pytest.fixture
def measured(monkeypatch):
    monkeypatch.setattr(scripted_pack.ScriptedPack, "_act", act)
    monkeypatch.setattr(scripted_pack.ScriptedPack, "units", units)


@pytest.fixture
async def site(settings, monkeypatch, measured):
    async with open_site(settings, monkeypatch) as s:
        yield s


async def ready(site: Site, **changes):
    study = await site.lab.study(**{"units": {"per_world": 10}, "correlate": PLAN, **changes})
    await site.start(study.id, "scripted", body={"units": 10})
    await site.drive(study.id, "scripted")
    return study, f"/studies/{study.id}/correlations"


# ------------------------------------------------------------------ over HTTP
async def test_from_the_measures_to_the_export(site: Site):
    study, path = await ready(site)
    listed = await site.get(f"{path}/measures", params={"stage": "scripted"})
    by = {m["name"]: m for m in listed["measures"]}
    assert set(by["turns"]) == {"name", "label", "kind", "levels", "units", "constant"}
    assert (by["right"]["kind"], by["turns"]["units"], by["cost"]["constant"]) == ("binary", 20, True)
    assert by["dataset"]["levels"] == listed["datasets"] == ["set-0", "set-1"]
    assert [p["id"] for p in listed["points"]] == ["item", "dataset", "round", "model", "condition"]
    assert listed["points"][0] == {
        **{"id": "item", "label": "One point per item", "n": 20, "available": True, "why": None}
    }
    empty = await site.get(path, params={"stage": "scripted"})
    assert (empty["families"], empty["rows"], empty["blinded"], empty["stale"]) == ([], [], False, False)

    planned = await site.post(f"{path}/compute", {"stage": "scripted", "pairs": "planned"})
    assert set(planned) == {
        *("stage", "repeat", "series_id", "data_class", "blinded", "stale", "families", "rows"),
    }
    assert (planned["data_class"], planned["repeat"], planned["series_id"]) == ("scripted", 0, None)
    (family,) = planned["families"]
    assert set(family) == {"id", "registered", "named", "correction", "size", "computed_at", "text"}
    assert (family["registered"], family["correction"], family["size"]) == (False, "holm", 2 * 3)
    assert "does not show cause" in family["text"]
    row = planned["rows"][0]
    assert set(row) == {
        *("id", "family_id", "x", "y", "x_label", "y_label", "method", "points", "within", "split"),
        *("estimate", "ci_low", "ci_high", "p_value", "p_adjusted", "n", "refused", "registered"),
        *("data_class", "rounds", "trial_set_hash"),
    }
    assert (row["x"], row["y"], row["n"], row["split"], row["rounds"]) == ("tokens", "right", 20, None, [])
    assert planned["rows"][1]["split"] == {"by": "dataset", "level": "set-0"}

    body = {"stage": "scripted", "pairs": [["turns", "right"], ["cost", "right"]], "correction": "holm"}
    asked = await site.post(f"{path}/compute", body)
    assert [f["size"] for f in asked["families"]] == [4, 6]  # the newest first
    refused = [r for r in asked["rows"] if r["refused"]]
    assert (
        refused[0]["refused"] == "Cost in USD is the same for all 20 items, so there is nothing to correlate."
    )
    assert refused[0]["estimate"] is None and refused[0]["p_adjusted"] is None  # nothing is null, never 0
    assert await site.get(path, params={"stage": "scripted"}) == asked

    points = await site.get(f"{path}/points", params={"stage": "scripted", "x": "turns", "y": "right"})
    assert (points["shown"], points["total"], points["x_label"]) == (20, 20, "Turns the agents took")
    assert set(points["points"][0]) == {"label", "x", "y", "group"}
    got = await site.get(f"{path}/export", params={"stage": "scripted"})
    assert got.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(got.content)) as z:
        files = {n.split("/")[1]: z.read(n).decode() for n in z.namelist()}
    assert set(files) == {"data.csv", "correlations.csv", "correlations.R", "README.txt"}
    assert len(list(csv.DictReader(io.StringIO(files["data.csv"])))) == 60
    # The results page knows nothing of them.
    assert (await site.get(f"/studies/{study.id}/results", params={"stage": "scripted"}))["results"] == []


async def test_only_the_owner_sees_them(site: Site):
    _, path = await ready(site)
    ask = {"stage": "scripted", "pairs": "all"}
    await site.post(f"{path}/compute", ask, auth=site.other, status=404)
    for route in ("", "/measures", "/points?x=turns&y=right", "/export"):
        await site.get(path + route, auth=site.other, status=404)
    await site.get(path, auth={}, status=401)
    foreign = {"series_id": str(uuid.uuid4())}
    await site.get(path, params=foreign, status=404)


async def test_a_closed_stage_answers_with_no_number(site: Site):
    study = await site.half_done_confirm()
    path = f"/studies/{study.id}/correlations"
    view = await site.get(path, params={"stage": "confirm"})
    assert view["blinded"] and view["rows"] == [] and view["families"] == []
    await site.post(f"{path}/compute", {"stage": "confirm", "pairs": "all"}, status=409)
    for route in ("/measures?", "/points?x=turns&y=right&", "/export?"):
        got = await site.get(f"{path}{route}stage=confirm", status=409)
        assert "closed until every trial has ended" in got["error"]["message"]


async def test_what_cannot_be_asked_for(site: Site):
    _, path = await ready(site)

    async def refused(status=422, **body):
        return await site.post(f"{path}/compute", {"stage": "scripted", **body}, status=status)

    said = await refused(pairs=[["turns", "right"]], correction="none")
    assert "always corrected" in said["error"]["message"]
    assert "nothing else can be set" in (await refused(pairs="planned", points="dataset"))["error"]["message"]
    assert "no measure called" in (await refused(pairs=[["turns", "nothing"]]))["error"]["message"]
    await refused(pairs=[["turns"]])
    await refused(pairs="some")
    await refused(pairs="all", estimate=0.4)  # nobody types a number in
    await site.get(f"{path}/points", params={"x": "turns"}, status=422)
    await site.post(f"{path}/compute", {"stage": "pilot", "pairs": "all"}, status=404)


async def test_the_rounds_of_a_series_side_by_side(site: Site):
    study, path = await ready(site)
    await site.start(study.id, "scripted", body={"units": 10, "repeat": 1})
    await site.drive(study.id, "scripted")
    async with site.lab.sessionmaker() as s:
        rows = [await s.get_one(LabStage, r.id) for r in await site.lab.rows(LabStage, order=LabStage.repeat)]
        series = LabSeries(
            study_id=study.id, protocol_id=rows[0].protocol_id, stage="scripted", rounds=2, units=10
        )
        s.add(series)
        await s.flush()
        for i, row in enumerate(rows):
            row.series_id, row.round_no = series.id, i + 1
        await s.commit()
        sid = str(series.id)
    view = await site.post(f"{path}/compute", {"series_id": sid, "pairs": "planned"})
    assert (view["series_id"], view["repeat"]) == (sid, None)
    assert [v["round"] for v in view["rows"][0]["rounds"]] == [1, 2] and view["rows"][0]["n"] == 20
    assert await site.get(path, params={"series_id": sid}) == view
    got = await site.get(f"{path}/export", params={"series_id": sid})
    assert "rounds-correlations.zip" in got.headers["content-disposition"]


async def test_a_number_of_one_dataset_leads_to_its_trials(site: Site):
    study, _ = await ready(site)
    view = await site.post(f"/studies/{study.id}/results/compute", {"stage": "scripted"})
    rows = {r["contrast"]: r for r in view["results"]}
    assert {"H1@set-0", "H1@set-1", "H1@datasets", "rate:right:A@set-1"} <= set(rows)
    one = rows["H1@set-0"]
    assert (one["kind"], one["detail"]["of"], one["detail"]["dataset"]) == ("by_dataset", "H1", "set-0")
    behind = await site.client.get(one["trial_ids_url"], headers=site.auth)
    assert behind.json()["total"] == 2 * one["n"] == 20
    stored = [await site.lab.get(LabTrial, uuid.UUID(t["id"])) for t in behind.json()["trials"]]
    assert {t.dataset for t in stored} == {"set-0"}


# ------------------------------------------------------------------ at the shell
@pytest.fixture
def shell(tmp_path, monkeypatch, capsys, measured):
    from argus.core.config import Settings

    scripted_pack.install()
    settings = Settings(
        env="test",
        database_url=sqlite_url(tmp_path),
        secret_key="test-secret-key-long-enough-1234567890",
        model_price_feed_url="",
    )
    plan = scripted_pack.manifest_dict(correlate=PLAN)
    monkeypatch.setattr(scripted_pack.PACK, "default_manifest", lambda: plan)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "configure_logging", lambda *a: None)
    monkeypatch.setattr(seams, "code_commit", lambda: "c" * 40)
    monkeypatch.setattr(seams, "required_checks", lambda pack, stage: [])

    def call(*args):
        code = cli.main(args)
        out = capsys.readouterr()
        return code, out.out + out.err

    assert call("run", scripted_pack.STUDY, "--stage", "scripted", "--units", "10")[0] == 0
    return call


def test_the_command_lists_computes_and_writes(shell, tmp_path):
    here = ("correlate", scripted_pack.STUDY, "--stage", "scripted")
    code, out = shell(*here, "--list")
    assert code == 0 and "Turns the agents took" in out and "levels: set-0, set-1" in out
    assert "One point per dataset: 2  (not enough: There are 2 datasets; at least 8 are needed.)" in out

    code, out = shell(*here)  # the plan's
    assert code == 0 and "Named in the protocol but not registered" in out
    assert "tokens ~ right [set-0]" in out and "Data class: scripted" in out and "does not show cause" in out

    folder = tmp_path / "made" / "here"
    code, out = shell(
        *here, "--pair", "turns:right", "--pair", "cost:right", "--by", "dataset", "--out", str(folder)
    )
    assert code == 0, out
    assert "exploratory" in out and "Corrected over all of them (Benjamini-Hochberg)" in out
    assert "not computed: Cost in USD is the same for all 20 items" in out
    assert {p.name for p in folder.iterdir()} == {
        "data.csv",
        "correlations.csv",
        "correlations.R",
        "README.txt",
    }

    code, out = shell(*here, "--all", "--within", "--conditions", "A", "B")
    assert code == 0 and "repeated_measures" in out

    assert shell(*here, "--rounds")[1].endswith("for the scripted stage of scripted-study\n")
    assert shell(*here, "--pair", "turns")[0] == 1
    code, out = shell("correlate", scripted_pack.STUDY, "--stage", "pilot", "--all")
    assert code == 1 and "has not been started" in out
    with pytest.raises(SystemExit):
        shell(*here, "--all", "--planned")
