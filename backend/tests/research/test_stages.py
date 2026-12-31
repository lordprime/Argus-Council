"""Task 8: what may start, and starting it twice."""

from __future__ import annotations

import pytest

from argus.core.errors import Conflict
from argus.research import seams, stages
from argus.research.stages import NO_BASIS, StageRefused
from argus.research.tables import LabAnchor, LabCheck, LabDeviation, LabStage
from tests.research import scripted_pack
from tests.research.lab_env import COMMIT, open_lab, sqlite_url


@pytest.fixture
async def lab(tmp_path, monkeypatch):
    async with open_lab(sqlite_url(tmp_path), monkeypatch) as lab:
        yield lab


def codes(gate):
    return [r.code for r in gate.reasons]


async def refused(lab, study, stage, **kw):
    with pytest.raises(StageRefused) as err:
        await lab.start(study, stage, **kw)
    assert err.value.status_code == 409
    assert err.value.details["reasons"][0].keys() == {"code", "text", "check_id"}
    return [r.code for r in err.value.reasons]


async def test_confirm_is_refused_without_a_freeze(lab):
    study = await lab.study()
    gate = await lab.gate(study, "confirm")
    assert (gate.can_start, codes(gate), gate.data_class) == (False, ["not_frozen"], "confirmatory")
    assert await refused(lab, study, "confirm") == ["not_frozen"]
    assert await lab.rows(LabStage) == []
    await lab.freeze(study)
    gate = await lab.gate(study, "confirm")
    assert (gate.can_start, gate.reasons, gate.trials, gate.cap_usd) == (True, [], 48, 100.0)
    assert (await lab.start(study, "confirm")).data_class == "confirmatory"


async def test_confirm_needs_every_check_to_pass_on_this_commit_and_settings(lab, monkeypatch):
    study = await lab.study()
    protocol = await lab.freeze(study)
    monkeypatch.setattr(seams, "required_checks", lambda pack, stage: ["C1", "C2", "C3", "C6"])

    async def ran(check_id, status, commit=COMMIT, settings=protocol.sha256):
        async with lab.sessionmaker() as s:
            row = LabCheck(check_id=check_id, status=status, commit=commit, settings_hash=settings)
            s.add(row)
            await s.commit()

    await ran("C1", "pass", commit="d" * 40)
    await ran("C2", "fail")
    await ran("C6", "measured")
    gate = await lab.gate(study, "confirm")
    assert [(r.code, r.check_id) for r in gate.reasons] == [
        ("check_stale", "C1"),
        ("check_failed", "C2"),
        ("check_not_run", "C3"),
    ]
    for check_id in ("C1", "C2", "C3"):
        await ran(check_id, "pass")
    assert (await lab.gate(study, "confirm")).can_start
    await ran("C1", "fail")  # the newest run counts
    assert codes(await lab.gate(study, "confirm")) == ["check_failed"]
    monkeypatch.setattr(seams, "required_checks", lambda pack, stage: None)
    assert codes(await lab.gate(study, "confirm")) == ["checks_unavailable"]


async def test_confirm_needs_the_code_and_prompts_that_were_frozen(lab, monkeypatch):
    study = await lab.study()
    protocol = await lab.freeze(study, commit="d" * 40)
    assert codes(await lab.gate(study, "confirm")) == ["commit_changed"]
    async with lab.sessionmaker() as s:
        s.add(LabDeviation(protocol_id=protocol.id, reason="a fix", change={"commit": COMMIT}))
        await s.commit()
    assert (await lab.gate(study, "confirm")).can_start
    monkeypatch.setattr(seams, "tree_dirty", lambda: True)
    monkeypatch.setattr(scripted_pack.ScriptedPack, "prompts", lambda self: {"scripted": "edited"})
    assert codes(await lab.gate(study, "confirm")) == ["prompt_changed", "tree_dirty"]


async def test_a_scripted_provider_runs_in_the_scripted_stage_only(lab):
    study = await lab.study(models=[{"provider": "mock", "model": "m"}])
    for stage in ("smoke", "pilot", "confirm", "replicate"):
        assert "scripted_model" in codes(await lab.gate(study, stage))
    assert await refused(lab, study, "pilot") == ["scripted_model"]
    assert (await lab.start(study, "scripted")).data_class == "scripted"


async def test_a_model_must_be_named_and_must_not_be_a_cli_agent(lab):
    study = await lab.study(models=[{"provider": "PILOT", "model": "PILOT"}])
    assert await refused(lab, study, "smoke") == ["model_unset"]
    await lab.edit(study, models=[{"provider": "claude-cli", "model": "m"}])
    assert await refused(lab, study, "smoke") == ["cli_model"]


async def test_stages_only_move_forward(lab):
    study = await lab.study()
    pilot = await lab.start(study, "pilot")
    for stage in ("scripted", "smoke"):
        assert await refused(lab, study, stage) == ["stage_behind"]
    await lab.freeze(study)
    assert await refused(lab, study, "confirm") == ["stage_running"]
    async with lab.sessionmaker() as s:
        await stages.halt(s, pilot.id)
    assert (await lab.gate(study, "confirm")).can_start
    assert await refused(lab, study, "replicate") == ["confirm_first"]


async def test_units_cannot_be_added_to_a_confirmatory_stage(lab):
    study = await lab.study()
    await lab.freeze(study)
    assert await refused(lab, study, "confirm", units=5) == ["units_fixed"]
    stage = await lab.start(study, "confirm")
    for units in (5, 3):
        assert await refused(lab, study, "confirm", units=units) == ["units_added"]
    assert await refused(lab, study, "confirm", repeat=1) == ["confirm_once"]
    assert len(await lab.trials(stage)) == 48
    assert (await lab.start(study, "confirm", units=4)).id == stage.id


async def test_units_can_be_added_to_a_pilot_and_run_after_the_first(lab):
    study = await lab.study()
    stage = await lab.start(study, "pilot", units=2)
    before = [(t.id, t.unit, t.seed, t.order_index) for t in await lab.trials(stage)]
    stage = await lab.start(study, "pilot", units=5)
    rows = await lab.trials(stage)
    assert (len(before), len(rows), stage.planned, stage.units) == (24, 60, 60, 5)
    assert [(t.id, t.unit, t.seed, t.order_index) for t in rows][:24] == before
    assert [t.order_index for t in rows] == list(range(60))
    assert await refused(lab, study, "pilot", units=1) == ["units_fewer"]
    assert (await lab.start(study, "pilot")).planned == 60  # no number given: as it is
    assert await refused(lab, study, "pilot", units=61) == ["units_invalid"]


async def test_start_is_idempotent_by_key(lab):
    study = await lab.study()
    first = await lab.start(study, "pilot", idempotency_key="k1")
    again = await lab.start(study, "pilot", idempotency_key="k1")
    other_key = await lab.start(study, "pilot", idempotency_key="k2")
    assert first.id == again.id == other_key.id
    assert len(await lab.trials(first)) == first.planned == 24
    with pytest.raises(Conflict, match="another stage"):
        await lab.start(study, "confirm", idempotency_key="k1")


async def test_an_edited_draft_does_not_mix_with_the_trials_it_made_before(lab):
    study = await lab.study()
    first = await lab.start(study, "pilot")
    await lab.edit(study, question="Another question?")
    assert await refused(lab, study, "pilot") == ["settings_changed"]
    # A worker that was away meanwhile will not run them either.
    worker = lab.worker()
    assert (await worker.run_stage(first.id)).state == "stopped"
    assert "edited after the stage started" in worker.notes[0]
    assert {t.state for t in await lab.trials(first)} == {"pending"}
    second = await lab.start(study, "pilot", repeat=1)
    assert not {t.seed for t in await lab.trials(first)} & {t.seed for t in await lab.trials(second)}


async def test_a_stage_with_a_model_needs_a_cap(lab):
    study = await lab.study(budget={"trial_usd": "PILOT", "stage_usd": "PILOT"})
    assert codes(await lab.gate(study, "smoke")) == ["cap_missing"]
    assert codes(await lab.gate(study, "smoke", max_usd=0.5)) == ["cap_too_small"]
    stage = await lab.start(study, "smoke", max_usd=25, trial_usd=2.5)
    assert (stage.cap_usd, stage.trial_cap_usd) == (25, 2.5)
    fixed = await lab.study()
    await lab.freeze(fixed)
    assert "cap_above_protocol" in codes(await lab.gate(fixed, "confirm", max_usd=101))


async def test_there_is_no_estimate_before_the_first_smoke_stage(lab):
    study = await lab.study(conditions={"A": {"cost": 0.2}, "B": {"cost": 0.4}})
    scripted = await lab.start(study, "scripted")
    await lab.worker().run_stage(scripted.id)
    gate = await lab.gate(study, "smoke")
    assert (
        gate.estimate
        == {"usd": None, "basis": NO_BASIS}
        == {
            "usd": None,
            "basis": "no basis for an estimate yet",
        }
    )
    smoke = await lab.start(study, "smoke")
    assert smoke.planned == 8
    await lab.worker().run_stage(smoke.id)
    gate = await lab.gate(study, "pilot")
    assert gate.estimate["usd"] == pytest.approx(0.3 * 16 * 1.3)
    assert "8 smoke and pilot trials" in gate.estimate["basis"]


async def test_a_finished_stage_leaves_one_head_hash_to_post(lab):
    study = await lab.study()
    stage = await lab.start(study, "smoke")
    await lab.worker().run_stage(stage.id)
    [anchor] = await lab.rows(LabAnchor)
    assert (anchor.stage, anchor.location, len(anchor.head_hash)) == ("smoke", None, 64)
    [(event, data)] = lab.events
    assert (event, data["head_hash"], data["state"]) == ("lab.stage.finished", anchor.head_hash, "complete")
    async with lab.sessionmaker() as s:
        assert await stages.close_stage(s, stage.id) is None


async def test_stop_and_start_again(lab):
    study = await lab.study()
    stage = await lab.start(study, "pilot")
    async with lab.sessionmaker() as s:
        assert (await stages.stop_stage(s, study)).id == stage.id
        assert await stages.stop_stage(s, study) is None
    assert (await lab.start(study, "pilot")).state == "running"
    assert (await lab.worker().run_stage(stage.id)).state == "complete"
