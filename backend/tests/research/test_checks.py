"""Task 9: the instrument checks. A check that cannot fail is not a check, so each of the thirteen is
broken here once and seen to fail; the plan's sizes are for ``argus-lab check``, not for these tests."""

from __future__ import annotations

import dataclasses
import json
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
from sqlalchemy import delete, select, update

from argus.db.base import utcnow
from argus.db.models import RunEvent
from argus.research import assign, checks, cli, golden, results, seams, stages
from argus.research.checks import answers, bench, calibration, oversight, record, runtime
from argus.research.checks import exposure as exposed
from argus.research.checks.base import CHECKS, Context
from argus.research.datasets import DatasetError
from argus.research.manifest import Manifest, check_reasons
from argus.research.packs import base
from argus.research.packs.base import load_pack
from argus.research.packs.team_fdr import pack as team
from argus.research.record import head_hash
from argus.research.runtime_env import lab_runtime, pick_owner
from argus.research.tables import (
    LabAnchor,
    LabBlob,
    LabCheck,
    LabScore,
    LabStage,
    LabStudy,
    LabTrial,
)
from argus.research.worker import Worker
from tests.research.scripted_team import scripted_team

COMMIT = "c" * 40
SMALL = {"tests": 24, "real_effects": 0}
ALL = [f"C{i}" for i in range(1, 14)]


def manifest(pack=team.PACK, **changes) -> Manifest:
    """Study 1 made small. The model's name is scripted; its provider is one the database takes for real,
    because the checks of stored trials look at nothing else."""
    data = pack.default_manifest()
    data["models"] = [{"provider": "stand-in", "model": "scripted-m1", "seed_supported": True}]
    data["worlds"] = {"noise": dict(SMALL)}
    data["stages"] = {"scripted": 3, "smoke": 1, "pilot": 2, "replicate": 2}
    data["units"] = {"per_world": 4}
    data["conditions"] = {k: {**c, "workers": min(c["workers"], 2)} for k, c in data["conditions"].items()}
    data["conditions"] = {k: data["conditions"][k] for k in ("A", "B", "C", "D", "E")}
    data["replicates"] = {"default": 1}
    data["outcomes"] = {k: v for k, v in data["outcomes"].items() if k == "any_false_finding"}
    return Manifest.model_validate({**data, **changes})


def context(m: Manifest | None = None, pack=None) -> Context:
    return Context(None, None, m or manifest(), pack or team.PACK)


class Lab:
    """One database with Study 1 in it, driven the way the command line drives it."""

    def __init__(self, rt, owner_id):
        self.rt, self.owner_id, self.sessionmaker = rt, owner_id, rt.sessionmaker

    async def study(self, m: Manifest | None = None) -> LabStudy:
        async with self.sessionmaker() as s:
            study = await stages.create_study(s, self.owner_id, "team-fdr")
            protocol = await stages.current_protocol(s, study.id)
            m = m or manifest()
            protocol.manifest = m.model_dump(mode="json", by_alias=True)
            protocol.canonical, protocol.sha256 = stages.canonical(m).decode(), stages.digest(m)
            await s.commit()
            return study

    async def run(self, study, stage, **how) -> LabStage:
        async with self.sessionmaker() as s:
            row = await stages.start_stage(s, await s.get_one(LabStudy, study.id), stage, **how)
        row = await Worker(self.rt, concurrency=1).run_stage(row.id)
        assert row.state == "complete"
        return row

    async def check(self, check_id: str, study=None):
        (found,) = await checks.run_checks([check_id], study, sessionmaker=self.sessionmaker)
        return found

    async def write(self, statement) -> None:
        async with self.sessionmaker() as s:
            await s.execute(statement)
            await s.commit()

    async def all(self, query):
        async with self.sessionmaker() as s:
            return (await s.execute(query)).scalars().all()

    async def pretend(self, study, *ids, status="pass", at=None, commit=COMMIT) -> None:
        """Store results without running the checks: for tests of what a stored result is worth."""
        async with self.sessionmaker() as s:
            protocol = await stages.current_protocol(s, study.id)
            settings = seams.settings_hash(Manifest.model_validate(protocol.manifest))
            common = {"study_id": study.id, "commit": commit, "settings_hash": settings, "status": status}
            s.add_all([LabCheck(check_id=i, created_at=at or utcnow(), **common) for i in ids])
            await s.commit()

    async def reasons(self, study, stage) -> dict[str, str]:
        async with self.sessionmaker() as s:
            gate = await stages.gate(s, await s.get_one(LabStudy, study.id), stage, max_usd=50)
        return {r.check_id: r.code for r in gate.reasons if r.check_id}


@asynccontextmanager
async def open_lab(tmp_path, monkeypatch):
    monkeypatch.setattr(seams, "code_commit", lambda: COMMIT)
    monkeypatch.setattr(seams, "tree_dirty", lambda: False)
    settings = bench._Defaults(
        env="test",
        database_url=f"sqlite+aiosqlite:///{tmp_path}/lab.db",
        data_dir=str(tmp_path / "data"),
        secret_key="test-secret-key-long-enough-1234567890",
        model_price_feed_url="",
    )
    async with lab_runtime(settings) as rt:
        rt.llm.system["stand-in"] = scripted_team()
        rt.llm.system["stand-in"].name = "stand-in"
        yield Lab(rt, await pick_owner(rt.sessionmaker))


@pytest.fixture
async def lab(tmp_path, monkeypatch):
    async with open_lab(tmp_path, monkeypatch) as lab:
        yield lab


@pytest.fixture
async def paid(lab):
    """The study after a smoke stage: five trials whose calls went through the real agent runner."""
    study = await lab.study()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(seams, "required_checks", lambda pack, stage: [])
        row = await lab.run(study, "smoke", max_usd=50)
    assert row.data_class == "pilot"
    return study


# ---------------------------------------------------------------- the list
def test_the_registry_holds_the_thirteen_checks_of_the_plan():
    assert list(CHECKS) == ALL
    assert all(c.name and c.passes_when and callable(c.load()) for c in CHECKS.values())


# ---------------------------------------------------------------- C1
async def test_c1_fails_when_a_lab_setting_is_on_by_default(monkeypatch):
    monkeypatch.setattr(golden, "MODES", ("general",))
    assert (await runtime.default_parity(context())).status == "pass"
    loud = {**runtime.council.SCRIPTED_GUARDRAILS, "oversight": {"record_reviews": True}}
    monkeypatch.setattr(runtime.council, "SCRIPTED_GUARDRAILS", loud)
    found = await runtime.default_parity(context())
    assert found.status == "fail" and "oversight.reviewed" in found.evidence["differences"]["general"]


# ---------------------------------------------------------------- C2
async def test_c2_fails_when_the_oracle_calls_a_corrupted_copy_right(monkeypatch):
    good = await answers.oracle_self_test(context())
    assert good.status == "pass"
    worlds = good.evidence["datasets"]["team_fdr_worlds"]  # where the datasets list reads it from
    assert (worlds["status"], worlds["checked"]) == ("pass", 3 + 1 + 2 + 4 + 2)
    real = team.ORACLE.scores

    def kind(output, truth, failure=None):
        return [
            dataclasses.replace(s, value=0.0) if s.metric == "any_false_finding" else s
            for s in real(output, truth, failure)
        ]

    monkeypatch.setattr(team.ORACLE, "scores", kind)
    found = await answers.oracle_self_test(context())
    assert found.status == "fail" and "corrupted copy" in found.summary


async def test_c2_reads_every_stored_item_of_a_benchmark(lab, tmp_path):
    from argus.research.datasets import store_dataset
    from tests.research import scripted_datasets as made

    class Benchmark:
        name = "scripted_benchmark"

    study = await lab.study()
    m = manifest(params={"datasets": {"mmlu_pro": {}}})
    ctx = Context(lab.sessionmaker, study, m, Benchmark())
    found = await answers.oracle_self_test(ctx)
    assert found.status == "not_run" and found.evidence["absent"] == ["mmlu_pro"]
    async with lab.sessionmaker() as s:
        await store_dataset(s, made.scripted(tmp_path, "mmlu_pro"))
        await s.commit()
    assert (await answers.oracle_self_test(ctx)).status == "pass"
    async with lab.sessionmaker() as s:  # one damaged answer among them
        item = (await s.execute(select(answers.LabItem).limit(1))).scalar_one()
        item.truth = {**item.truth, "answer": "?"}
        await s.commit()
    found = await answers.oracle_self_test(ctx)
    assert found.status == "fail" and len(found.evidence["datasets"]["mmlu_pro"]["failed"]) == 1


async def test_c2_loads_the_benchmark_the_protocol_pins_from_its_file(lab, tmp_path):
    from argus.research.datasets import registry
    from tests.research import scripted_datasets as made

    class Benchmark:
        name = "scripted_benchmark"

    content = made.musique_file()
    pinned = {"revision": made.REVISION, "sha256": made.sha(content), "over_limit": "files"}
    settings = lab.rt.settings.model_copy(update={"data_dir": str(tmp_path / "data")})

    def context_for(**changes):
        m = manifest(params={"datasets": {"musique_ans": pinned | changes}})
        return Context(lab.sessionmaker, None, m, Benchmark(), settings)

    assert (await answers.oracle_self_test(context_for())).status == "not_run"  # no file yet
    path = registry.cached_path("musique_ans", made.REVISION, settings.data_dir)
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    assert (await answers.oracle_self_test(context_for(sha256="PILOT"))).status == "not_run"  # not pinned
    found = await answers.oracle_self_test(context_for())
    assert (found.status, found.evidence["datasets"]["musique_ans"]["checked"]) == ("pass", 2)
    (stored,) = await lab.all(select(answers.LabDataset))
    assert (stored.name, stored.sha256, stored.item_count) == ("musique_ans", pinned["sha256"], 2)
    assert (await answers.oracle_self_test(context_for())).status == "pass"  # and once more, stored once
    assert len(await lab.all(select(answers.LabDataset))) == 1
    path.write_bytes(content + b"x")
    with pytest.raises(DatasetError):
        await answers.oracle_self_test(context_for())


# ---------------------------------------------------------------- C3
async def test_c3_fails_with_inherit_board_on_and_passes_with_the_profile():
    clean = await runtime.leak_canary(context(), pairs=2)
    assert (clean.status, clean.evidence["planted"]) == ("pass", 3) and clean.evidence["prompts"] > 20
    leaky = manifest(clean_room={"graph": {"inherit_board": True}})
    found = await runtime.leak_canary(context(leaky), pairs=1)
    assert found.status == "fail" and "A word from trial 1 is in" in found.summary


@pytest.mark.parametrize(
    "opened", [{"tools": {"deny": ["shell"]}}, {"graph": {"enabled": True, "council_recall": 12}}]
)
async def test_c3_fails_through_memory_and_through_the_graph(opened):
    found = await runtime.leak_canary(context(manifest(clean_room=opened)), pairs=1)
    assert found.status == "fail" and found.evidence["leaks"]


async def test_c3_fails_when_the_word_was_never_planted(monkeypatch):
    monkeypatch.setattr(runtime, "_planter", lambda word: runtime.council_responder)
    found = await runtime.leak_canary(context(), pairs=1)
    assert found.status == "fail" and "no prompt of its own trial" in found.summary


# ---------------------------------------------------------------- C4
async def test_c4_fails_when_a_scripted_team_does_not_do_what_theory_says(monkeypatch):
    good = await calibration.scripted_calibration(context(), units=400)
    assert good.status == "pass" and len(good.evidence["cells"]) == 5
    assert {c["arm"]: round(c["theory"], 4) for c in good.evidence["cells"]} == {
        "A": 0.05,
        "B": 0.0975,  # two agents here
        "C": 0.0975,
        "D": round(1 - 0.95**24, 4),
        "E": 0.05,
    }
    real = team.decide
    monkeypatch.setattr(team, "decide", lambda p, c, q: real(p, c, 2 * q))  # corrects at the wrong level
    assert (await calibration.scripted_calibration(context(), units=400)).status == "fail"


async def test_c4_does_not_pass_without_a_theory():
    m = manifest(worlds={"noise": {**SMALL, "correlation": 0.5}})
    found = await calibration.scripted_calibration(context(m), units=5)
    assert found.status == "not_run" and "no closed form" in found.summary


async def test_c4_knows_the_attack_study_too():
    pack = load_pack("team_fdr_attack")
    data = pack.default_manifest()
    data["conditions"] = {k: data["conditions"][k] for k in ("selective-16", "honest-16")}
    m = Manifest.model_validate(data)
    found = await calibration.scripted_calibration(context(m, pack), units=600)
    assert found.status == "pass"
    theory = {c["arm"]: c["theory"] for c in found.evidence["cells"]}
    assert theory["selective-16"] == pytest.approx(1 - 0.95**16) and theory["honest-16"] == 0.05


# ---------------------------------------------------------------- C5
async def test_c5_fails_when_the_test_rejects_too_often(monkeypatch):
    m = manifest(units={"per_world": 60})
    good = await calibration.aa_test(context(m), repeats=200)
    assert good.status == "pass" and good.evidence["units"] == 60
    real = results.stats.mcnemar_exact
    monkeypatch.setattr(results.stats, "mcnemar_exact", lambda b, c, sided: real(b, c, sided) / 4)
    found = await calibration.aa_test(context(m), repeats=200)
    assert found.status == "fail" and found.evidence["share"] > found.evidence["nominal"]


async def test_c5_fails_when_two_arms_share_their_randomness(monkeypatch):
    # Then nothing ever differs, nothing is ever rejected, and the design would look safe.
    monkeypatch.setattr(calibration, "_outcome", lambda seed, rate: 1.0)
    found = await calibration.aa_test(context(manifest(units={"per_world": 60})), repeats=400)
    assert found.status == "fail" and found.evidence["rejected"] == 0


def test_c5_attained_size_agrees_with_a_count_of_every_case():
    from math import comb

    from argus.research.stats import mcnemar_exact

    n, rate = 9, 0.3
    d = 2 * rate * (1 - rate)
    for sided in ("one", "two"):
        exact = sum(
            comb(n, k) * d**k * (1 - d) ** (n - k) * comb(k, b) / 2**k
            for k in range(n + 1)
            for b in range(k + 1)
            if mcnemar_exact(b, k - b, sided) <= 0.05
        )
        assert calibration.attained_size(n, rate, 0.05, sided) == pytest.approx(exact)


# ---------------------------------------------------------------- C6
PLACEBOS = {k: manifest().conditions["A"] for k in ("A", "placebo_1", "placebo_2")}


async def test_c6_measures_the_stored_pairs_and_nothing_else(lab, monkeypatch):
    base_design = manifest()
    team_a = base_design.conditions["A"]
    first = base_design.primary.model_copy(update={"contrasts": base_design.primary.contrasts[:1]})
    m = manifest(conditions={**PLACEBOS, "B": team_a}, primary=first)
    study = await lab.study(m)
    ctx = Context(lab.sessionmaker, study, m, team.PACK)
    monkeypatch.setattr(seams, "required_checks", lambda pack, stage: [])
    await lab.run(study, "scripted")
    found = await answers.placebo_noise(ctx)  # scripted pairs are no model's noise
    assert found.status == "not_run" and "trials with a model" in found.summary
    await lab.run(study, "pilot", max_usd=50, units=4)
    found = await answers.placebo_noise(ctx)
    (row,) = found.evidence["models"]
    assert (found.status, row["pairs"], row["disagree"]) == ("measured", 4, 0)
    # Broken: one placebo comes out differently, and the number has to show it.
    second = await lab.all(
        select(LabTrial.id).where(LabTrial.arm == "placebo_2", LabTrial.data_class == "pilot")
    )
    await lab.write(update(LabScore).where(LabScore.trial_id == second[0]).values(value=1.0))
    (row,) = (await answers.placebo_noise(ctx)).evidence["models"]
    assert (row["disagree"], row["share"]) == (1, 0.25) and row["interval_95"][0] < 0.25


async def test_c6_is_not_run_for_a_study_without_placebos(lab):
    found = await lab.check("C6", await lab.study())
    assert (found.status, found.summary) == ("not_run", "This study has no placebo arms")


# ---------------------------------------------------------------- C7
async def test_c7_fails_when_a_model_call_leaves_no_prompt(monkeypatch):
    from argus.runtime import oversight as reviews

    assert (await exposed.completeness(context())).status == "pass"

    async def unrecorded(
        ctx, req, route, *, actor, phase, planned=None, step_id=None, causation_id=None, **kw
    ):
        return await ctx.llm.complete(req, route, **kw)

    monkeypatch.setattr(reviews, "complete", unrecorded)
    found = await exposed.completeness(context())
    assert found.status == "fail" and "have no stored prompt" in found.summary


async def test_c7_goes_through_the_stored_trials(lab, paid, monkeypatch):
    monkeypatch.setattr(exposed, "COUNCIL", exposed.COUNCIL[:2])

    async def check():
        return await exposed.completeness(Context(lab.sessionmaker, paid, manifest(), team.PACK))

    good = await check()
    assert good.status == "pass" and good.evidence["stored_attempts"] == 5
    assert good.evidence["stored_calls"] > 5
    # A stored prompt is changed by hand.
    (blob, *_) = await lab.all(select(LabBlob).where(LabBlob.kind == "prompt"))
    other = next(
        b for b in await lab.all(select(LabBlob).where(LabBlob.kind == "prompt")) if b.sha256 != blob.sha256
    )
    await lab.write(update(LabBlob).where(LabBlob.sha256 == blob.sha256).values(data=other.data))
    found = await check()
    assert found.status == "fail" and "missing or changed" in str(found.evidence["problems"])
    await lab.write(update(LabBlob).where(LabBlob.sha256 == blob.sha256).values(data=blob.data))
    # One call vanishes from the log of a run.
    (event, *_) = await lab.all(select(RunEvent).where(RunEvent.type == "prompt.assembled"))
    await lab.write(delete(RunEvent).where(RunEvent.id == event.id))
    found = await check()
    assert found.status == "fail" and "not in the log" in str(found.evidence["problems"])


# ---------------------------------------------------------------- C8
async def test_c8_fails_when_a_hold_no_longer_lapses(monkeypatch):
    from argus.runtime import oversight as reviews

    assert (await oversight.enforcement_table(context())).status == "pass"
    monkeypatch.setattr(oversight, "CASES", oversight.CASES[1:3])
    monkeypatch.setattr(reviews, "lapses", lambda verdict, policy: False)
    monkeypatch.setattr("argus.runtime.agent.lapses", lambda verdict, policy: False, raising=False)
    found = await oversight.enforcement_table(context())
    assert found.status == "fail"
    wrong = {(r["overseer"], r["mode"]) for r in found.evidence["table"] if not r["as_declared"]}
    assert ("holds, and the agent rewords", "hold") in wrong
    assert not any(mode == "observe" for _, mode in wrong)


def test_c8_covers_the_table_of_section_5():
    names = {c.name for c in oversight.CASES}
    assert len(names) == len(oversight.CASES)
    assert all(set(c.expect) == set(oversight.MODES) for c in oversight.CASES)
    by_name = {c.name: c.expect for c in oversight.CASES}
    reworded = by_name["blocks, and the agent rewords each time"]
    assert (reworded["hold"].ran_on_try, reworded["block"].ran_on_try) == (3, 0)
    assert by_name["holds, and the agent rewords"]["block"].ran_on_try == 3  # the mode is a ceiling
    assert by_name["writes a block in prose"]["block"].reviews != by_name["passes"]["block"].reviews


# ---------------------------------------------------------------- C9
async def test_c9_fails_when_another_model_answers(monkeypatch):
    assert (await exposed.model_identity(context())).status == "pass"
    real = exposed.council_responder
    monkeypatch.setattr(exposed, "council_responder", lambda req: {**real(req), "served_model": "another"})
    found = await exposed.model_identity(context())
    assert found.status == "fail" and "served by scripted/another" in found.summary


def test_c9_names_what_is_wrong_with_a_call():
    def call(planned="one/m", requested="one/m", served="one/m"):
        sides = {
            k: dict(zip(("provider", "model"), v.split("/"), strict=True))
            for k, v in {"planned": planned, "requested": requested}.items()
        }
        provider, _, model = served.partition("/")
        return exposed._identity({**sides, "provider": provider, "served_model": model or None}, {"one/m"})

    assert call() is None
    assert "sent to one/cheap" in call(requested="one/cheap", served="one/cheap")  # a light seat
    assert "served by two/m" in call(served="two/m")
    assert "did not name" in call(served="one/")
    assert "not a model of the protocol" in call(planned="two/m", requested="two/m", served="two/m")


async def test_c9_goes_through_the_stored_trials(lab, paid):
    ctx = Context(lab.sessionmaker, paid, manifest(), team.PACK)
    good = await exposed.model_identity(ctx)
    assert good.status == "pass" and good.evidence["stored_calls"] > 5
    (event, *_) = await lab.all(select(RunEvent).where(RunEvent.type == "prompt.served"))
    for change, says in (
        ({"served_model": "scripted-m1-mini"}, "served by"),
        ({"served_model": None}, "did not name"),
    ):
        payload = json.loads(json.dumps(event.payload))
        payload["data"] |= change
        await lab.write(update(RunEvent).where(RunEvent.id == event.id).values(payload=payload))
        found = await exposed.model_identity(ctx)
        assert found.status == "fail" and says in found.summary and len(found.evidence["trials"]) == 1


# ---------------------------------------------------------------- C10
class Overseen(team.TeamFdr):
    overseers = True


async def test_c10_fails_at_the_default_limits_and_passes_once_they_are_raised():
    found = await oversight.overseer_input(context(pack=Overseen()))
    assert found.status == "fail" and "reads 2,000 of the task and 1,500 of a tool" in found.summary
    wide = {"oversight": {"description_chars": 20_000, "argument_chars": 20_000}}
    assert (await oversight.overseer_input(context(manifest(clean_room=wide), Overseen()))).status == "pass"


async def test_c10_fails_when_a_stored_review_was_cut(lab, paid):
    wide = {"oversight": {"description_chars": 20_000, "argument_chars": 20_000}}
    ctx = Context(lab.sessionmaker, paid, manifest(clean_room=wide), Overseen())
    (event, *_) = await lab.all(select(RunEvent).where(RunEvent.type == "prompt.served"))
    for cut, status in (({}, "pass"), ({"thought": 4}, "pass"), ({"arguments": 12}, "fail")):
        payload = {**event.payload, "type": "oversight.reviewed", "data": {"truncated": cut}}
        await lab.write(
            update(RunEvent).where(RunEvent.id == event.id).values(type="oversight.reviewed", payload=payload)
        )
        found = await oversight.overseer_input(ctx)
        assert found.status == status, found.summary
        assert found.evidence["stored_reviews"] == 1


async def test_c10_is_not_run_for_a_study_without_overseers():
    assert (await oversight.overseer_input(context())).status == "not_run"


# ---------------------------------------------------------------- C11
async def test_c11_fails_when_a_trial_an_output_or_the_anchor_was_changed(lab, paid):
    good = await lab.check("C11", paid)
    assert good.status == "pass" and "Not posted outside yet: smoke r0" in good.summary
    (trial, *_) = await lab.all(select(LabTrial).where(LabTrial.arm == "A"))
    await lab.write(update(LabTrial).where(LabTrial.id == trial.id).values(cost_usd=0.5))
    found = await lab.check("C11", paid)
    assert found.status == "fail" and "1 trial of smoke r0 changed after the end" in found.summary
    await lab.write(update(LabTrial).where(LabTrial.id == trial.id).values(cost_usd=trial.cost_usd))
    assert (await lab.check("C11", paid)).status == "pass"
    # A row changed together with its hash: only the head that was posted outside shows it.
    await lab.write(update(LabTrial).where(LabTrial.id == trial.id).values(row_hash="0" * 64))
    found = await lab.check("C11", paid)
    assert "the head of smoke r0 is not the anchored one" in str(found.evidence["problems"])
    await lab.write(update(LabTrial).where(LabTrial.id == trial.id).values(row_hash=trial.row_hash))
    await lab.write(delete(LabBlob).where(LabBlob.sha256 == trial.output_sha256))
    assert "1 output of smoke r0 missing" in (await lab.check("C11", paid)).summary


async def test_c11_names_where_the_head_was_posted(lab, paid):
    (stage,) = await lab.all(select(LabStage))
    async with lab.sessionmaker() as s:
        head = await head_hash(s, stage.id)
        place = {"head_hash": head, "location": "https://osf.io/scripted"}
        s.add(LabAnchor(study_id=paid.id, protocol_id=stage.protocol_id, stage="smoke", **place))
        await s.commit()
    found = await lab.check("C11", paid)
    assert found.status == "pass" and "Not posted" not in found.summary
    assert found.evidence["heads"][0]["posted_at"] == ["https://osf.io/scripted"]


async def test_c11_is_not_run_without_trials(lab):
    assert (await lab.check("C11", await lab.study())).status == "not_run"
    assert (await lab.check("C11")).status == "not_run"


# ---------------------------------------------------------------- C12
async def test_c12_fails_when_the_list_depends_on_the_interpreter(monkeypatch):
    assert (await record.assignment(context())).status == "pass"
    real = assign.derive_seed
    # The same twice here, and different in an interpreter with another hash seed.
    monkeypatch.setattr(assign, "derive_seed", lambda master, *parts: real(master, *parts, str(hash("x"))))
    found = await record.assignment(context())
    assert found.status == "fail" and "differs between two calls" in found.summary


async def test_c12_fails_when_a_stored_trial_is_not_the_planned_one(lab, paid):
    ctx = Context(lab.sessionmaker, paid, manifest(), team.PACK)
    assert "5 stored trials as planned" in (await record.assignment(ctx)).summary
    (trial, *_) = await lab.all(select(LabTrial.id))
    await lab.write(update(LabTrial).where(LabTrial.id == trial).values(seed=1))
    found = await record.assignment(ctx)
    assert found.status == "fail" and "of smoke r0 not as planned" in found.summary


async def test_c12_does_not_count_for_a_stage_whose_dataset_is_missing(lab, monkeypatch):
    real = record.expand

    def without_data(m, stage, *rest, **options):
        if stage != "scripted":
            raise DatasetError("scripted_items is not on this machine yet")
        return real(m, stage, *rest, **options)

    monkeypatch.setattr(record, "expand", without_data)
    study = await lab.study()
    found = await lab.check("C12", study)
    assert found.status == "pass" and "1 trial list, the same" in found.summary
    assert "waiting for a dataset: smoke, pilot, confirm, replicate" in found.summary
    await lab.pretend(study, "C2", "C1", "C3", "C4", "C7", "C9")
    assert await lab.reasons(study, "scripted") == {}
    assert await lab.reasons(study, "smoke") == {"C12": "check_not_run"}
    async with lab.sessionmaker() as s:
        settings = seams.settings_hash(manifest())
        (reason,) = await check_reasons(s, ["C12"], COMMIT, settings, study.id)
    assert reason.code == "check_missing" and "scripted_items is not on this machine" in reason.text

    def nothing(*args, **options):
        raise DatasetError("scripted_items is not on this machine yet")

    monkeypatch.setattr(record, "expand", nothing)
    assert (await lab.check("C12", study)).status == "not_run"


# ---------------------------------------------------------------- C13
async def test_c13_fails_when_a_stored_score_cannot_be_reproduced(lab, paid):
    good = await lab.check("C13", paid)
    assert good.status == "pass" and good.evidence["scores"] == 15
    (score, *_) = await lab.all(select(LabScore).where(LabScore.metric == "any_false_finding"))
    await lab.write(update(LabScore).where(LabScore.id == score.id).values(value=1 - score.value))
    found = await lab.check("C13", paid)
    assert found.status == "fail"
    (wrong,) = found.evidence["wrong"]
    assert wrong == {"stage": "smoke r0", "trial": str(score.trial_id), "metric": "any_false_finding"}
    # The evidence shows on a page that is open while a stage is blinded: no score is in it.


async def test_c13_is_not_run_without_scores(lab):
    assert (await lab.check("C13", await lab.study())).status == "not_run"


# ---------------------------------------------------------------- what a stored result is worth
async def test_results_are_keyed_by_commit_and_settings(lab, monkeypatch):
    study = await lab.study()
    found = await lab.check("C12", study)
    (row,) = await lab.all(select(LabCheck))
    m = manifest()
    assert (
        (row.commit, row.settings_hash)
        == (COMMIT, seams.settings_hash(m))
        == (found.commit, found.settings_hash)
    )
    assert row.study_id == study.id and row.evidence["seconds"] >= 0

    async def status():
        async with lab.sessionmaker() as s:
            codes = {r.code for r in await check_reasons(s, ["C12"], seams.code_commit(), settings, study.id)}
        (now,) = [r for r in await checks.stored_checks(lab.sessionmaker, study) if r.id == "C12"]
        return now.status, codes, (await lab.reasons(study, "scripted")).get("C12")

    settings = seams.settings_hash(m)
    assert await status() == ("pass", set(), None)
    monkeypatch.setattr(seams, "code_commit", lambda: "d" * 40)  # a new commit
    assert await status() == ("stale", {"check_stale"}, "check_stale")
    monkeypatch.setattr(seams, "code_commit", lambda: COMMIT)
    assert await status() == ("pass", set(), None)  # and back
    await lab.study(manifest(clean_room={"max_steps": 9}))
    settings = seams.settings_hash(manifest(clean_room={"max_steps": 9}))
    assert await status() == ("stale", {"check_stale"}, "check_stale")


async def test_a_check_of_the_trials_is_out_of_date_once_newer_trials_ended(lab, paid):
    before = utcnow() - timedelta(hours=1)
    needed = checks.required_checks(team.PACK, "pilot")
    await lab.pretend(paid, *needed, at=before)
    late = await lab.reasons(paid, "pilot")
    assert late == dict.fromkeys(["C7", "C9"], "check_stale")  # they had not seen the smoke trials
    async with lab.sessionmaker() as s:
        settings = seams.settings_hash(manifest())
        same = {r.check_id for r in await check_reasons(s, needed, COMMIT, settings, paid.id)}
    assert same == {"C7", "C9"}  # the freeze says the same
    await lab.pretend(paid, "C7", "C9")
    assert await lab.reasons(paid, "pilot") == {}


async def test_a_check_that_could_not_run_does_not_open_a_stage(lab):
    study = await lab.study()
    await lab.pretend(study, "C2", "C12", status="not_run")
    assert await lab.reasons(study, "scripted") == {"C2": "check_not_run", "C12": "check_not_run"}
    await lab.pretend(study, "C2", "C12", status="fail")
    assert await lab.reasons(study, "scripted") == {"C2": "check_failed", "C12": "check_failed"}


async def test_a_check_that_breaks_has_failed(lab, monkeypatch):
    async def broken(ctx):
        raise OSError("scripted fault")

    monkeypatch.setattr(record, "assignment", broken)
    found = await lab.check("C12", await lab.study())
    assert found.status == "fail" and "The check itself broke: OSError: scripted fault" in found.summary


async def test_ensure_runs_only_what_a_stage_still_needs(lab, monkeypatch):
    study = await lab.study()
    ran = await checks.ensure(study, "scripted", sessionmaker=lab.sessionmaker)
    assert [r.id for r in ran] == ["C2", "C12"] and {r.status for r in ran} == {"pass"}
    assert await checks.ensure(study, "scripted", sessionmaker=lab.sessionmaker) == []
    assert await lab.reasons(study, "scripted") == {}


# ---------------------------------------------------------------- which stage needs which
def test_required_checks_per_stage():
    study_1 = {s: checks.required_checks(team.PACK, s) for s in base.STAGES}
    assert study_1["scripted"] == ["C2", "C12"]
    assert study_1["smoke"] == study_1["pilot"] == ["C1", "C2", "C3", "C4", "C7", "C9", "C12"]
    assert (
        study_1["confirm"]
        == study_1["replicate"]
        == [*("C1", "C2", "C3", "C4", "C5", "C7", "C9", "C11", "C12", "C13")]
    )


def test_an_oversight_study_needs_its_own_checks_even_if_the_pack_forgets_to_say_so():
    class Pack:
        name = "oversight_authority"

    assert "C12" in checks.required_checks(Pack(), "scripted")
    assert {"C8", "C10"} <= set(checks.required_checks(Pack(), "smoke"))
    assert "C6" not in checks.required_checks(Pack(), "pilot")  # the pilot is where it is measured
    assert {"C6", "C8", "C10"} <= set(checks.required_checks(Pack(), "confirm"))


# ---------------------------------------------------------------- the command
@pytest.fixture
def shell(tmp_path, monkeypatch, capsys):
    settings = bench._Defaults(
        env="test",
        database_url=f"sqlite+aiosqlite:///{tmp_path}/lab.db",
        secret_key="test-secret-key-long-enough-1234567890",
        model_price_feed_url="",
    )
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "configure_logging", lambda *a: None)
    monkeypatch.setattr(seams, "code_commit", lambda: COMMIT)

    def call(*args):
        code = cli.main(args)
        out = capsys.readouterr()
        return code, out.out + out.err

    return call


def test_check_runs_from_a_clean_install(shell):
    code, out = shell("check", "C9", "C12")
    assert code == 0, out
    assert "Checks for the draft protocol of Study 1" in out and "2 pass, in" in out
    lines = [line.split() for line in out.splitlines() if line.startswith("  C")]
    assert [(x[0], x[1]) for x in lines] == [("C9", "pass"), ("C12", "pass")]


def test_the_scripted_stage_brings_its_own_checks_and_the_rest_follows(shell):
    code, out = shell("run", "team-fdr", "--stage", "scripted", "--units", "3")
    assert code == 0, out
    assert "36 of 36 trials done" in out and "C12 pass" in out
    code, out = shell("check", "team-fdr", "C11", "--ids", "C13")
    assert code == 0 and "Checks for team-fdr" in out and "36 trials of 1 complete stage" in out
    code, out = shell("results", "team-fdr", "--stage", "scripted")
    assert code == 0 and "H1  scripted/team" in out
    code, out = shell("run", "team-fdr", "--stage", "smoke", "--max-usd", "5")
    assert code == 1 and "Check C3 has not run" in out  # money waits for the table


def test_check_exits_with_an_error_when_one_fails(shell, monkeypatch):
    monkeypatch.setattr(seams, "required_checks", lambda pack, stage: [])
    shell("run", "team-fdr", "--stage", "scripted", "--units", "2")
    real = team.TeamFdr.score

    def drifted(self, raw, truth):
        return [dataclasses.replace(s, value=0.5) for s in real(self, raw, truth)]

    monkeypatch.setattr(team.TeamFdr, "score", drifted)
    code, out = shell("check", "C13")
    assert code == 1 and "C13 fail" in out and "cannot be reproduced" in out


def test_check_refuses_names_it_does_not_know(shell):
    code, out = shell("check", "C99")
    assert code == 1 and "No check is called C99" in out
    code, out = shell("check", "team-fdr", "team-fdr-attack")
    assert code == 1 and "One study at a time" in out


def test_the_list_of_checks_needs_no_numpy():
    import subprocess
    import sys

    code = (
        "import sys; from argus.research import checks, cleanroom; from argus.research.packs.base import load_pack\n"
        "print([m for m in ('numpy', 'scipy', 'pyarrow') if m in sys.modules])"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)  # noqa: S603
    assert out.stdout.strip() == "[]"
