"""Blind scoring, and scoring stored outputs again (check C13)."""

from __future__ import annotations

import inspect
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from argus.db.base import Base
from argus.db.models import User
from argus.db.session import Database
from argus.research import scoring
from argus.research.blobs import put_blob, sha256_text
from argus.research.oracles import ORACLES, get_oracle
from argus.research.packs.base import Raw, TrialSpec
from argus.research.tables import LabAttempt, LabBlob, LabProtocol, LabScore, LabStage, LabStudy, LabTrial
from argus.sandbox.client import LocalSandbox
from tests.research import scripted_datasets as sd
from tests.research.test_datasets import _manifest

RIGHT = "```python\ndef scripted_total(xs):\n    return sum(xs)\n```"
WRONG = "```python\ndef scripted_total(xs):\n    return 0\n```"


class ScriptedPack:
    """Two items: a multiple choice question and a coding task."""

    name, version, title = "scripted_pack", "1", "Scripted"

    def __init__(self, tmp_path) -> None:
        self.code = sd.scripted(tmp_path, "humaneval_plus").items[0].truth
        self.seen: list[Raw] = []

    def truth(self, spec, m):
        return self.code if spec.world == "code" else {"oracle": "choice", "answer": "B", "keys": ["A", "B"]}

    def score(self, raw, truth):
        self.seen.append(raw)
        return scoring.score_output(raw.output, truth, raw.detail.get(scoring.EXECUTION))


@pytest.fixture
async def lab(settings, tmp_path):
    """A finished stage of four trials whose scores were written the way the worker writes them."""
    database = Database(settings)
    await database.create_all()
    async with database.sessionmaker() as s:
        user = User(email=f"{uuid.uuid4().hex}@x.io", password_hash="x")
        s.add(user)
        await s.flush()
        study = LabStudy(owner_id=user.id, key="scripted", name="Scripted", pack="scripted_pack")
        s.add(study)
        await s.flush()
        manifest = _manifest({}).model_dump(mode="json", by_alias=True)
        protocol = LabProtocol(study_id=study.id, manifest=manifest)
        s.add(protocol)
        await s.flush()
        stage = LabStage(study_id=study.id, protocol_id=protocol.id, stage="scripted", data_class="scripted")
        s.add(stage)
        await s.flush()
        pack, specs = ScriptedPack(tmp_path), []
        rows = [("choice", "Answer: B"), ("choice", "I can't say."), ("code", RIGHT), ("code", WRONG)]
        for i, (world, output) in enumerate(rows):
            spec = TrialSpec(
                "scripted", "scripted", 0, f"scripted/r0/{world}/{i}", world, f"arm-{i}", "scripted", "team",
                0, 1, 2, i, "scripted",
            )  # fmt: skip
            specs.append(spec)
            trial = LabTrial(
                study_id=study.id, protocol_id=protocol.id, stage_id=stage.id, unit=spec.unit, world=world,
                arm=spec.arm, provider="scripted", model="team", model_key="scripted/team", seed=1, data_seed=2,
                order_index=i, data_class="scripted", state="done", output_sha256=sha256_text(output),
            )  # fmt: skip
            s.add(trial)
            await s.flush()
            raw = Raw(
                output=output, run_id=uuid.uuid4(), served_models=["scripted-served"], detail={"seed": 1}
            )
            await put_blob(s, output, "output")
            scores = await scoring.score_attempt(pack, raw, pack.truth(spec, None), sandbox=LocalSandbox())
            attempt = LabAttempt(
                trial_id=trial.id,
                number=1,
                outcome="done",
                output_sha256=trial.output_sha256,
                detail=raw.detail,
            )
            s.add(attempt)
            await s.flush()
            s.add_all(scoring.score_rows(trial, attempt, scores))
        await s.commit()

        async def rescore():
            return await scoring.rescore(s, study, "scripted", pack=pack, specs=specs)

        yield SimpleNamespace(s=s, study=study, pack=pack, rescore=rescore)
    async with database.engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await database.dispose()


async def _values(lab) -> list[float]:
    rows = (
        select(LabScore.value).join(LabTrial, LabTrial.id == LabScore.trial_id).order_by(LabTrial.order_index)
    )
    return list((await lab.s.execute(rows)).scalars())


async def test_scoring_stored_outputs_again_gives_identical_scores(lab, monkeypatch):
    assert await _values(lab) == [1.0, 0.0, 1.0, 0.0]

    async def never(*args):
        raise AssertionError("scoring again must not run code")

    monkeypatch.setattr(LocalSandbox, "run", never)
    report = await lab.rescore()
    assert report.identical and report.as_dict() == {
        "identical": True,
        "checked": 4,
        "changed": [],
        "unreadable": [],
    }
    assert await _values(lab) == [1.0, 0.0, 1.0, 0.0]


async def test_a_changed_score_is_reported_and_left_alone(lab):
    score = (await lab.s.execute(select(LabScore).where(LabScore.value == 0.0).limit(1))).scalar_one()
    score.value = 1.0
    await lab.s.flush()
    report = await lab.rescore()
    assert not report.identical
    assert [(c["stored"], c["again"]) for c in report.changed] == [(1.0, 0.0)]
    assert (await _values(lab)).count(1.0) == 3


async def test_a_changed_or_missing_output_is_reported(lab):
    import zlib

    blob = await lab.s.get(LabBlob, sha256_text("Answer: B"))
    blob.data = zlib.compress(b"Answer: A")
    await lab.s.delete(await lab.s.get(LabBlob, sha256_text("I can't say.")))
    await lab.s.flush()
    report = await lab.rescore()
    reasons = sorted(u["reason"] for u in report.unreadable)
    assert [("hash" in r, "missing" in r) for r in reasons] == [(True, False), (False, True)]
    assert report.checked == 2 and not report.identical


async def test_a_done_trial_without_a_score_is_reported(lab):
    for row in (await lab.s.execute(select(LabScore))).scalars():
        await lab.s.delete(row)
    await lab.s.flush()
    report = await lab.rescore()
    assert len(report.unreadable) == 4 and not report.identical


async def test_a_stage_that_never_ran_is_not_identical(lab):
    assert not (await scoring.rescore(lab.s, lab.study, "confirm")).identical


async def test_the_oracle_is_not_told_which_trial_it_scores(lab):
    for raw in lab.pack.seen:
        assert raw.run_id is None and raw.served_models == [] and set(raw.detail) <= {scoring.EXECUTION}
    for name in ORACLES:
        if name == "effect_set":
            continue  # the team study's own oracle, tested with it
        assert list(inspect.signature(get_oracle(name).score).parameters)[:2] == ["output", "truth"]
        assert "arm" not in inspect.signature(get_oracle(name).scores).parameters
