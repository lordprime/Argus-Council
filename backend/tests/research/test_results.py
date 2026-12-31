"""Results from stored trials: what enters, what is counted, what is refused, what goes stale.
Every trial here is scripted by the test; none of the numbers is a finding."""

from __future__ import annotations

import itertools
import uuid

import numpy as np
import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import set_committed_value

from argus.db.base import Base
from argus.db.models import User
from argus.db.session import Database
from argus.research import results, stats
from argus.research.manifest import Contrast, Manifest, digest
from argus.research.tables import (
    LabAttempt,
    LabDeviation,
    LabProtocol,
    LabResult,
    LabScore,
    LabStage,
    LabStudy,
    LabTrial,
)

MODELS = ("openai/m-1", "openai/m-2")


def contrast(id: str, greater: str, than: str, outcome: str = "any_false_finding", **over) -> dict:
    fields = {"id": id, "outcome": outcome, "greater": greater, "than": than}
    return fields | {"test": "mcnemar_exact", "sided": "one"} | over


def manifest(**over) -> Manifest:
    data = {
        "study": "scripted-study",
        "pack": {"name": "team_fdr", "version": "1.0.0"},
        "base_commit": "0" * 40,
        "master_seed": 1,
        "question": "scripted",
        "models": [{"provider": "openai", "model": "m-1", "seed_supported": True}],
        "worlds": {"noise": {}, "planted": {}},
        "units": {"per_world": 40},
        "conditions": {"A": {}, "B": {}, "C": {}, "D": {}, "E": {}},
        "outcomes": {
            "any_false_finding": {"oracle": "effect_set", "world": "noise", "type": "binary"},
            "recall": {"oracle": "effect_set", "world": "planted", "type": "share"},
        },
        "primary": {
            "alpha": 0.05,
            "contrasts": [contrast("H1", "B", "A"), contrast("H2", "D", "E"), contrast("H3", "B", "C")],
        },
        "budget": {"trial_usd": 1, "stage_usd": 1},
        "params": {"failure_scores": {"any_false_finding": 1.0, "recall": 0.0}},
    }
    return Manifest.model_validate(data | over)


class Lab:
    """One study in its own database."""

    def __init__(self, s, study, protocol) -> None:
        self.s, self.study, self.protocol = s, study, protocol
        self.order = itertools.count()

    async def stage(self, stage="confirm", data_class="confirmatory", planned=0, repeat=0) -> LabStage:
        row = LabStage(
            study_id=self.study.id,
            protocol_id=self.protocol.id,
            stage=stage,
            data_class=data_class,
            planned=planned,
            repeat=repeat,
        )
        self.s.add(row)
        await self.s.flush()
        return row

    async def trial(
        self,
        stage: LabStage,
        unit: int,
        arm: str,
        value: float | None = None,
        *,
        world="noise",
        metric="any_false_finding",
        state="done",
        failure=None,
        replicate=0,
        model=MODELS[0],
    ) -> LabTrial:
        provider, name = model.split("/", 1)
        t = LabTrial(
            study_id=self.study.id,
            protocol_id=self.protocol.id,
            stage_id=stage.id,
            unit=f"{stage.stage}/r{stage.repeat}/{world}/{unit:04d}",
            world=world,
            arm=arm,
            provider=provider,
            model=name,
            model_key=model,
            replicate=replicate,
            seed=1,
            data_seed=1,
            order_index=next(self.order),
            data_class=stage.data_class,
            state=state,
            failure=failure,
            row_hash=uuid.uuid4().hex if state == "done" else None,
        )
        self.s.add(t)
        await self.s.flush()
        if state == "done" and (value is not None or failure is None):
            await self.score(t, metric, value)
        return t

    async def score(self, t: LabTrial, metric: str, value: float | None, number=1, version="1.0.0") -> None:
        a = LabAttempt(trial_id=t.id, number=number)
        self.s.add(a)
        await self.s.flush()
        self.s.add(
            LabScore(
                trial_id=t.id,
                attempt_id=a.id,
                metric=metric,
                value=value,
                oracle="effect_set",
                oracle_version=version,
            )
        )
        await self.s.flush()

    async def pairs(self, stage, first: str, second: str, counts: tuple[int, int, int, int], **over) -> None:
        """Units with (1, 1), (1, 0), (0, 1) and (0, 0) in ``first`` and ``second``."""
        unit = itertools.count()
        for (x, y), n in zip([(1, 1), (1, 0), (0, 1), (0, 0)], counts, strict=True):
            for _ in range(n):
                u = next(unit)
                await self.trial(stage, u, first, x, **over)
                await self.trial(stage, u, second, y, **over)

    async def compute(self, stage="confirm", repeat=0) -> dict[tuple[str, str], LabResult]:
        rows = await results.compute(self.s, self.study, stage, repeat)
        return {(r.contrast, r.model_key): r for r in rows}


@pytest.fixture
async def make_lab(settings):
    db = Database(settings)
    await db.create_all()
    session = db.sessionmaker()

    async def make(m: Manifest | None = None) -> Lab:
        m = m or manifest()
        owner = User(email=f"{uuid.uuid4().hex}@example.com", password_hash="x")
        session.add(owner)
        await session.flush()
        study = LabStudy(owner_id=owner.id, key=m.study, name=m.study, pack=m.pack.name)
        session.add(study)
        await session.flush()
        protocol = LabProtocol(study_id=study.id, manifest=m.model_dump(by_alias=True), sha256=digest(m))
        session.add(protocol)
        await session.flush()
        return Lab(session, study, protocol)

    yield make
    await session.close()
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await db.dispose()


@pytest.fixture
async def lab(make_lab) -> Lab:
    return await make_lab()


H1 = ("H1", MODELS[0])


# ------------------------------------------------------------ the registered analysis
async def test_primary_contrast_is_exact_mcnemar_on_units(lab):
    stage = await lab.stage()
    await lab.pairs(stage, "B", "A", (2, 14, 3, 21))
    r = (await lab.compute())[H1]
    assert (r.kind, r.data_class, r.n) == ("primary", "confirmatory", 40)
    assert r.estimate == pytest.approx((14 - 3) / 40)
    assert r.p_value == pytest.approx(stats.mcnemar_exact(14, 3, "one"), abs=1e-12)
    assert (r.detail["greater_only"], r.detail["than_only"]) == (14, 3)
    assert r.ci_low < r.estimate < r.ci_high
    assert "exact McNemar" in r.detail["method"] and "bootstrap over units (10,000)" in r.detail["method"]


async def test_holm_is_applied_over_the_three_contrasts_of_each_model_family(lab):
    stage = await lab.stage()
    splits = {("B", "A"): (0, 12, 2, 26), ("D", "E"): (0, 9, 3, 28)}
    for model in MODELS:
        # The second family shows nothing, and that changes nothing for the first.
        for (x, y), counts in splits.items():
            await lab.pairs(stage, x, y, counts if model == MODELS[0] else (3, 5, 5, 27), model=model)
        for u in range(40):
            await lab.trial(stage, u, "C", int(u % 4 == 0), model=model)
    rows = await lab.compute()
    for model in MODELS:
        family = [rows[h, model] for h in ("H1", "H2", "H3")]
        assert [r.p_adjusted for r in family] == pytest.approx(stats.holm([r.p_value for r in family]))
        assert all(r.detail["adjustment"] == "Holm" and r.detail["family_size"] == 3 for r in family)
    assert rows["H1", MODELS[0]].p_adjusted < 0.05 < rows["H1", MODELS[1]].p_adjusted


async def test_primary_interval_holds_for_the_contrasts_together(lab):
    stage = await lab.stage()
    await lab.pairs(stage, "B", "A", (2, 14, 3, 21))
    r = (await lab.compute())[H1]
    assert r.detail["level"] == pytest.approx(1 - 0.05 / 3)
    low, high = r.detail["unadjusted_95"]
    assert r.ci_low < low < high < r.ci_high
    assert "Bonferroni" in r.detail["method"]
    # The two that were not run still count toward the three tests.
    assert r.p_adjusted == pytest.approx(3 * r.p_value)
    other = (await lab.compute())["H2", MODELS[0]]
    assert (other.estimate, other.p_value, other.p_adjusted, other.ci_low, other.n) == (None,) * 4 + (0,)


async def test_rates_have_wilson_intervals_and_shares_a_unit_bootstrap(lab):
    stage = await lab.stage()
    await lab.pairs(stage, "B", "A", (2, 14, 3, 21))
    values = np.tile([0.25, 0.5, 0.75, 1.0], 10)
    for u, v in enumerate(values):
        await lab.trial(stage, u, "B", float(v), world="planted", metric="recall")
    rows = await lab.compute()
    rate = rows["rate:any_false_finding:B", MODELS[0]]
    assert (rate.kind, rate.estimate, rate.n) == ("descriptive", 0.4, 40)
    assert (rate.ci_low, rate.ci_high) == pytest.approx(stats.wilson_interval(16, 40))
    assert rate.p_value is None
    share = rows["share:recall:B", MODELS[0]]
    assert share.estimate == pytest.approx(values.mean()) and share.n == 40
    se = values.std() / 40**0.5
    assert (share.ci_low, share.ci_high) == pytest.approx(
        (values.mean() - 1.96 * se, values.mean() + 1.96 * se), abs=0.01
    )
    empty = rows["share:recall:A", MODELS[0]]
    assert (empty.estimate, empty.ci_low, empty.n) == (None, None, 0)  # nothing is null, never 0


async def test_secondary_contrasts_are_adjusted_by_benjamini_hochberg_and_labelled(make_lab):
    m = manifest(
        secondary=[
            contrast(id, arm, "A", "recall", test="paired_permutation", sided="two")
            for id, arm in (("S1", "B"), ("S2", "C"))
        ]
    )
    lab = await make_lab(m)
    stage = await lab.stage()
    rng = np.random.default_rng(1)
    for u in range(30):
        for arm, mean in (("A", 0.5), ("B", 0.7), ("C", 0.52)):
            value = float(np.clip(rng.normal(mean, 0.1), 0, 1))
            await lab.trial(stage, u, arm, value, world="planted", metric="recall")
    rows = await lab.compute()
    pair = [rows["S1", MODELS[0]], rows["S2", MODELS[0]]]
    assert {r.kind for r in pair} == {"secondary"}
    assert [r.p_adjusted for r in pair] == pytest.approx(stats.benjamini_hochberg([r.p_value for r in pair]))
    assert pair[0].detail["level"] == 0.95 and "sign-flip" in pair[0].detail["method"]


async def test_anything_not_in_the_protocol_is_exploratory_for_good(lab):
    stage = await lab.stage()
    await lab.pairs(stage, "C", "E", (0, 10, 2, 8))
    looked = Contrast(**contrast("mine", "C", "E"))
    (r,) = await results.exploratory(lab.s, lab.study, "confirm", [looked])
    assert (r.kind, r.contrast) == ("exploratory", "exploratory:mine")
    assert r.p_adjusted is None and r.detail["adjustment"] == "none"
    await lab.compute()
    kept = await results.latest_results(lab.s, lab.study, "confirm")
    assert r in kept
    with pytest.raises(ValueError, match="not in the protocol: Z"):
        await results.exploratory(lab.s, lab.study, "confirm", [Contrast(**contrast("x", "Z", "A"))])


async def test_equivalence_contrast_uses_its_margin(make_lab):
    c = contrast("H1", "B", "A", "recall", test="tost", margin=0.05)
    lab = await make_lab(manifest(primary={"alpha": 0.05, "contrasts": [c]}))
    stage = await lab.stage()
    rng = np.random.default_rng(2)
    diffs = rng.normal(0.0, 0.05, 40)
    for u, d in enumerate(diffs):
        await lab.trial(stage, u, "A", 0.5, world="planted", metric="recall")
        await lab.trial(stage, u, "B", 0.5 + float(d), world="planted", metric="recall")
    r = (await lab.compute())[H1]
    assert r.p_value == pytest.approx(stats.tost_paired(diffs, 0.05).p)
    assert -0.05 < r.ci_low and r.ci_high < 0.05 and r.detail["level"] == 0.90


async def test_null_result_takes_the_same_path(lab):
    stage = await lab.stage()
    await lab.pairs(stage, "B", "A", (3, 5, 5, 27))
    await lab.pairs(stage, "D", "E", (0, 15, 0, 25))
    rows = await lab.compute()
    null, clear = rows[H1], rows["H2", MODELS[0]]
    assert null.estimate == 0 and null.p_adjusted == 1.0
    assert null.ci_low < 0 < null.ci_high
    assert null.kind == clear.kind and set(null.detail) == set(clear.detail)


async def test_identical_units_give_no_false_certainty(lab):
    stage = await lab.stage()
    await lab.pairs(stage, "B", "A", (0, 0, 0, 40))
    r = (await lab.compute())[H1]
    assert (r.estimate, r.p_value, r.ci_low, r.ci_high) == (0.0, 1.0, None, None)
    assert "no interval" in r.detail["interval_note"]


# ------------------------------------------------------------ what enters, and how it counts
async def test_replicates_are_averaged_within_the_unit(lab):
    stage = await lab.stage()
    for u in range(20):
        for i in range(3):
            await lab.trial(stage, u, "B", int(i < 2), replicate=i)  # two of three runs
            await lab.trial(stage, u, "A", 0, replicate=i)
    rows = await lab.compute()
    r, rate = rows[H1], rows["rate:any_false_finding:B", MODELS[0]]
    assert r.n == rate.n == 20  # units, not the 60 runs
    assert r.estimate == rate.estimate == pytest.approx(2 / 3)
    assert r.detail["units_with_repeats"] == 20
    assert "extended to units with repeats" in r.detail["method"]
    assert r.p_value == pytest.approx(1 / 10_001)


async def test_a_unit_run_three_times_weighs_as_much_as_one_run_once(lab):
    stage = await lab.stage()
    for u in range(10):
        for i in range(3 if u == 0 else 1):
            await lab.trial(stage, u, "B", int(u == 0), replicate=i)
            await lab.trial(stage, u, "A", 0, replicate=i)
    assert (await lab.compute())[H1].estimate == pytest.approx(0.1)


async def test_failures_score_as_failures_and_void_trials_never_enter(lab):
    stage = await lab.stage()
    await lab.pairs(stage, "B", "A", (0, 0, 0, 10))
    await lab.trial(stage, 10, "B", failure="refusal")  # no score was stored for it
    await lab.trial(stage, 10, "A", 0)
    await lab.trial(stage, 11, "B", state="void")
    await lab.trial(stage, 11, "A", 0)
    r = (await lab.compute())[H1]
    assert r.n == 11 and r.estimate == pytest.approx(1 / 11)
    assert r.detail["trials_failed"] == {"B": 1, "A": 0}
    # The reader sees what the failure does to the estimate.
    assert r.detail["without_failed_trials"] == {"estimate": 0.0, "units": 10}


async def test_a_failure_without_a_declared_score_counts_as_zero(make_lab):
    lab = await make_lab(manifest(params={}))
    stage = await lab.stage()
    await lab.trial(stage, 0, "B", failure="budget", world="planted")
    await lab.trial(stage, 1, "B", 1.0, world="planted", metric="recall")
    r = (await lab.compute())["share:recall:B", MODELS[0]]
    assert (r.estimate, r.n) == (0.5, 2)


async def test_incomplete_pairs_are_dropped_and_counted(lab):
    stage = await lab.stage()
    await lab.pairs(stage, "B", "A", (0, 5, 1, 14))
    for u in range(20, 23):
        await lab.trial(stage, u, "B", 1)
        await lab.trial(stage, u, "A", state="void")
    rows = await lab.compute()
    r = rows[H1]
    assert r.n == 20 and r.estimate == pytest.approx(4 / 20)  # the three lone units change nothing
    assert r.detail["units_dropped_incomplete"] == r.detail["units_with_one_condition"] == 3
    assert r.detail["units_planned"] == 23
    assert rows["rate:any_false_finding:B", MODELS[0]].n == 23


async def test_more_than_two_percent_void_is_flagged(lab):
    stage = await lab.stage()
    for u in range(100):
        await lab.trial(stage, u, "A", 0, state="void" if u < 2 else "done")
        await lab.trial(stage, u, "B", 1, state="void" if u < 3 else "done")
    r = (await lab.compute())[H1]
    shares = {v["condition"]: (v["share"], v["over_limit"]) for v in r.detail["void"]}
    assert shares == {"A": (0.02, False), "B": (0.03, True)}
    assert r.detail["void_over_limit"] == ["B"]


async def test_only_the_outcomes_own_world_enters(lab):
    stage = await lab.stage()
    await lab.pairs(stage, "B", "A", (0, 5, 0, 5))
    await lab.pairs(stage, "B", "A", (0, 0, 10, 0), world="planted")
    assert (await lab.compute())[H1].n == 10


async def test_the_last_scored_attempt_counts(lab):
    stage = await lab.stage()
    await lab.trial(stage, 0, "A", 0)
    t = await lab.trial(stage, 0, "B", 1)
    await lab.score(t, "any_false_finding", 0.0, number=2)
    assert (await lab.compute())[H1].estimate == 0.0


# ------------------------------------------------------------ blinding
async def test_compute_on_a_confirmatory_stage_raises_while_trials_are_pending(lab):
    stage = await lab.stage()
    await lab.pairs(stage, "B", "A", (0, 5, 1, 4))
    late = await lab.trial(stage, 10, "B", state="pending")
    with pytest.raises(results.StageBlinded) as caught:
        await lab.compute()
    assert caught.value.pending == 1
    with pytest.raises(results.StageBlinded):  # another door to the same numbers
        await results.exploratory(lab.s, lab.study, "confirm", [Contrast(**contrast("x", "B", "A"))])
    late.state = "leased"
    await lab.s.flush()
    with pytest.raises(results.StageBlinded):
        await lab.compute()
    late.state = "void"
    await lab.s.flush()
    assert (await lab.compute())[H1].n == 10
    assert (await lab.s.execute(select(LabDeviation))).first() is None


async def test_unblind_opens_the_results_and_records_a_deviation(lab):
    stage = await lab.stage()
    await lab.pairs(stage, "B", "A", (0, 5, 1, 4))
    await lab.trial(stage, 10, "B", state="pending")
    with pytest.raises(ValueError, match="needs a reason"):
        await results.unblind(lab.s, lab.study, "confirm", "  ")
    await results.unblind(lab.s, lab.study, "confirm", "the provider retires the model tomorrow")
    r = (await lab.compute())[H1]
    assert r.detail["trials_pending"] == 1 and r.detail["unblinded_early"] is True
    (row,) = (await lab.s.execute(select(LabDeviation))).scalars()
    assert (row.kind, row.protocol_id) == ("unblind", lab.protocol.id)
    assert row.reason == "the provider retires the model tomorrow"
    assert row.change == {"stage": "confirm", "repeat": 0, "trials_ended": 20, "trials_pending": 1}


async def test_planned_trials_that_were_never_written_keep_it_closed(lab):
    stage = await lab.stage(planned=21)
    await lab.pairs(stage, "B", "A", (0, 5, 1, 4))
    with pytest.raises(results.StageBlinded):
        await lab.compute()


async def test_a_complete_stage_or_a_pilot_is_not_blinded(lab):
    pilot = await lab.stage("pilot", "pilot")
    await lab.pairs(pilot, "B", "A", (0, 5, 1, 4))
    await lab.trial(pilot, 10, "B", state="pending")
    r = (await lab.compute("pilot"))[H1]
    assert (r.data_class, r.detail["trials_pending"]) == ("pilot", 1)
    with pytest.raises(ValueError, match="not blinded"):
        await results.unblind(lab.s, lab.study, "pilot", "curious")
    with pytest.raises(results.NoSuchStage):
        await lab.compute("replicate")


# ------------------------------------------------------------ provenance
async def test_changing_one_trial_changes_the_hash_and_the_result_shows_as_stale(lab):
    stage = await lab.stage()
    await lab.pairs(stage, "B", "A", (0, 5, 1, 4))
    rows = await lab.compute()
    r, other = rows[H1], rows["H2", MODELS[0]]
    assert not await results.is_stale(lab.s, r)
    t = (await lab.s.execute(select(LabTrial).where(LabTrial.arm == "B"))).scalars().first()
    t.row_hash = "0" * 64
    await lab.s.flush()
    assert await results.is_stale(lab.s, r)
    assert not await results.is_stale(lab.s, other)  # it was computed from other trials
    again = (await lab.compute())[H1]
    assert again.trial_set_hash != r.trial_set_hash and not await results.is_stale(lab.s, again)


@pytest.mark.parametrize("change", ["score", "failure", "new_trial"])
async def test_a_changed_score_or_a_late_trial_is_stale_too(lab, change):
    stage = await lab.stage("pilot", "pilot")
    await lab.pairs(stage, "B", "A", (0, 5, 1, 4))
    r = (await lab.compute("pilot"))[H1]
    if change == "score":
        score = (await lab.s.execute(select(LabScore))).scalars().first()
        score.value = 1 - score.value
    elif change == "failure":  # edited without its row hash
        t = (await lab.s.execute(select(LabTrial))).scalars().first()
        t.failure = "refusal"
    else:
        await lab.trial(stage, 99, "B", 1)
    await lab.s.flush()
    assert await results.is_stale(lab.s, r)


async def test_trial_set_hash_ignores_order_and_ids(lab):
    stage = await lab.stage()
    await lab.pairs(stage, "B", "A", (0, 5, 1, 4))
    trials = list((await lab.s.execute(select(LabTrial))).scalars())
    scores = list((await lab.s.execute(select(LabScore))).scalars())
    forward = results.trial_set_hash(trials, scores)
    assert forward == results.trial_set_hash(trials[::-1], scores[::-1])
    assert forward != results.trial_set_hash(trials[1:], scores)


async def test_a_result_stores_its_query_and_code_version(lab):
    stage = await lab.stage()
    await lab.pairs(stage, "B", "A", (0, 5, 1, 4))
    r = (await lab.compute())[H1]
    assert r.query == {
        "study_id": str(lab.study.id),
        "protocol_id": str(lab.protocol.id),
        "stage": "confirm",
        "repeat": 0,
        "metric": "any_false_finding",
        "oracle": "effect_set",
        "world": "noise",
        "arms": ["B", "A"],
        "model_key": MODELS[0],
    }
    assert r.code_version == results.code_version() and len(r.trial_set_hash) == 64


async def test_computing_twice_gives_the_same_numbers_and_keeps_both(lab):
    stage = await lab.stage()
    await lab.pairs(stage, "B", "A", (0, 5, 1, 4))
    a, b = (await lab.compute())[H1], (await lab.compute())[H1]
    assert (a.estimate, a.ci_low, a.ci_high, a.p_value) == (b.estimate, b.ci_low, b.ci_high, b.p_value)
    kept = list((await lab.s.execute(select(LabResult).where(LabResult.contrast == "H1"))).scalars())
    assert len(kept) == 2
    latest = await results.latest_results(lab.s, lab.study, "confirm")
    assert b in latest and a not in latest


async def test_another_repeat_is_never_pooled(lab):
    for repeat, counts in ((0, (0, 5, 1, 4)), (1, (0, 1, 1, 8))):
        stage = await lab.stage("replicate", "replication", repeat=repeat)
        await lab.pairs(stage, "B", "A", counts)
    first, second = [(await lab.compute("replicate", r))[H1] for r in (0, 1)]
    assert (first.n, second.n) == (10, 10) and first.estimate != second.estimate


async def test_scripted_trials_cannot_enter_a_confirmatory_result(lab):
    # The database refuses the row, and the computation refuses it as well.
    stage = await lab.stage("scripted", "scripted")
    await lab.pairs(stage, "B", "A", (0, 5, 1, 4), model="scripted/team")
    assert (await lab.compute("scripted"))["H1", "scripted/team"].data_class == "scripted"
    with pytest.raises(IntegrityError):
        async with lab.s.begin_nested():
            await lab.s.execute(update(LabStage).values(data_class="confirmatory"))
    set_committed_value(stage, "data_class", "confirmatory")  # as if the constraint were not there
    with pytest.raises(ValueError, match="holds scripted trials"):
        await lab.compute("scripted")
