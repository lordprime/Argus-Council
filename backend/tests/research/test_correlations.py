"""Correlations from stored trials: what is measured, what counts as a point, what is registered, what is
refused. Every trial is scripted by the test; none of the numbers is a finding."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import numpy as np
import pytest
from scipy import stats as sp
from sqlalchemy import select

from argus.db.base import Base
from argus.db.models import User
from argus.db.session import Database
from argus.research import correlations, measures, results, stats, views
from argus.research.correlation_text import family_text
from argus.research.correlations import CorrelationRefused, Request
from argus.research.manifest import digest
from argus.research.tables import (
    LabAttempt,
    LabProtocol,
    LabResult,
    LabScore,
    LabSeries,
    LabStage,
    LabStudy,
    LabTrial,
)
from tests.research.scripted_trials import AT, contrast, fill, manifest

PLAN = {
    "registered": [["cost", "success"], ["disagreement", "turns"], {"x": "turns", "y": "success", "within": True}],
    "explore": "all",
    "by": ["dataset"],
}  # fmt: skip


@pytest.fixture
async def make(settings):
    db = Database(settings)
    await db.create_all()
    session = db.sessionmaker()

    async def make(*, frozen=False, **over):
        m = manifest(**over)
        owner = User(email=f"{uuid.uuid4().hex}@example.com", password_hash="x")
        session.add(owner)
        await session.flush()
        study = LabStudy(owner_id=owner.id, key=m.study, name=m.study, pack=m.pack.name)
        session.add(study)
        await session.flush()
        protocol = LabProtocol(
            study_id=study.id,
            manifest=m.model_dump(mode="json", by_alias=True),
            sha256=digest(m),
            frozen_at=AT if frozen else None,
        )
        session.add(protocol)
        await session.flush()
        return SimpleNamespace(s=session, study=study, protocol=protocol, m=m)

    yield make
    await session.close()
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await db.dispose()


async def ask(lab, *pairs, stage="pilot", repeat=0, **kw):
    request = Request(pairs=tuple(pairs) or "all", **kw)
    return await correlations.compute(lab.s, lab.study, stage, repeat, request)


def told(row):
    return family_text(row.detail, row.data_class)


async def table(lab, stage):
    d = await results._load(lab.s, stage)
    attempts = list((await lab.s.execute(select(LabAttempt))).scalars())
    return measures.table(d.trials, attempts, d.scores, d.manifest)


# ------------------------------------------------------------ the table of measures
async def test_every_recorded_number_is_a_measure(make):
    lab = await make()
    stage = await fill(lab.s, lab.protocol, units=4)
    m = await table(lab, stage)
    assert m.columns == [
        *("success", "share_right", "witness"),
        *("cost", "tokens", "tokens_in", "tokens_out", "seconds", "attempts", "failed"),
        *("flags", "turns"),
    ]
    t = m.trials[5]
    (a,) = (await lab.s.execute(select(LabAttempt).where(LabAttempt.trial_id == t.id))).scalars()
    row = dict(zip(m.columns, m.values[5], strict=True))
    turns = a.detail["measures"]["turns"]
    assert (row["cost"], row["turns"], row["attempts"]) == (t.cost_usd, turns, t.attempts)
    assert row["tokens"] == row["tokens_in"] + row["tokens_out"] == sum(t.usage.values())
    assert row["seconds"] == pytest.approx((a.finished_at - a.started_at).total_seconds())
    assert m.about["turns"].label == "Turns the agents took" and m.about["success"].kind == "binary"
    assert m.about["dataset"].levels == ("arc", "gsm8k", "mmlu")
    assert m.about["model"].levels == ("openai/m-1", "openai/m-2")
    assert m.column("dataset=arc").sum() == 4 * 2 * 3
    assert np.isnan(m.column("stratum=easy")).sum() == 4 * 2 * 3  # items of a dataset without groups


async def test_failures_count_missing_stays_missing_and_void_never_enters(make):
    lab = await make()
    stage = await fill(lab.s, lab.protocol, units=4)
    trials = list((await lab.s.execute(select(LabTrial).order_by(LabTrial.order_index))).scalars())
    trials[0].state, trials[1].state, trials[2].failure = "void", "pending", "budget"
    score = select(LabScore).where(LabScore.trial_id == trials[2].id, LabScore.metric == "success")
    await lab.s.delete((await lab.s.execute(score)).scalar_one())
    trials[3].usage = {}
    await lab.s.flush()
    m = await table(lab, stage)
    assert len(m.trials) == len(trials) - 2
    rows = [dict(zip(m.columns, r, strict=True)) for r in m.values]
    assert (rows[0]["success"], rows[0]["failed"]) == (0.0, 1.0)  # as the protocol says
    assert np.isnan(rows[1]["tokens"]) and rows[1]["cost"] > 0
    world = m.levels["world"]
    # An outcome of one world has no value in another, not even for a failed trial.
    assert all(np.isnan(r["share_right"]) for r, w in zip(rows, world, strict=True) if w == "worked")
    assert any(r["failed"] and r["share_right"] is not None for r in rows)


async def test_the_measures_are_those_of_the_last_scored_attempt(make):
    lab = await make()
    stage = await fill(lab.s, lab.protocol, units=1, datasets=["gsm8k"], arms=["hold"], models=["openai/m-1"])
    (t,) = (await lab.s.execute(select(LabTrial))).scalars()
    lab.s.add(
        LabAttempt(
            trial_id=t.id, number=9, started_at=AT, finished_at=None, detail={"measures": {"turns": 999}}
        )
    )
    later = LabAttempt(
        trial_id=t.id, number=8, started_at=AT, finished_at=AT, detail={"measures": {"cost": 3}}
    )
    lab.s.add(later)
    await lab.s.flush()
    lab.s.add(
        LabScore(
            trial_id=t.id, attempt_id=later.id, metric="success", value=1, oracle="item", oracle_version="1"
        )
    )
    await lab.s.flush()
    m = await table(lab, stage)
    row = dict(zip(m.columns, m.values[0], strict=True))
    assert "turns" not in row and row["recorded:cost"] == 3 and row["cost"] == t.cost_usd
    assert np.isnan(row["seconds"])  # the last attempt has no end


def test_what_the_design_or_arithmetic_settles_is_refused_without_data():
    say = lambda x, y, **kw: measures.refusal(x, y, outcomes=("success",), disagreement_of="success", **kw)  # noqa: E731
    assert "paired with itself" in say("cost", "cost")
    assert "two levels of one factor" in say("dataset=a", "dataset=b")
    for x, y in (("dataset=a", "model=m"), ("dataset=a", "condition=hold"), ("model=m", "condition=hold")):
        assert "The design sets" in say(x, y)
    assert "arithmetic" in say("tokens", "tokens_in") and "arithmetic" in say("tokens_out", "cost")
    assert "arithmetic" in say("success", "disagreement")
    assert "by rule" in say("failed", "success")
    assert "runs every item under every condition" in say("condition=hold", "success")
    assert say("condition=hold", "success", within=True) is None
    assert "same dataset" in say("dataset=a", "success", within=True)
    assert "one number for disagreement" in say("disagreement", "cost", within=True)
    assert "one point per item" in say("dataset=a", "success", points="dataset")
    for x, y in (("cost", "success"), ("dataset=a", "success"), ("disagreement", "turns")):
        assert say(x, y) is None


# ------------------------------------------------------------ points
async def test_an_item_is_the_mean_of_its_trials_replicates_first_then_models_then_conditions(make):
    lab = await make()
    stage = await fill(lab.s, lab.protocol, units=9, datasets=["gsm8k"])
    first = (await lab.s.execute(select(LabTrial).order_by(LabTrial.order_index))).scalars().first()
    same = {
        c.key: getattr(first, c.key) for c in LabTrial.__table__.columns if c.key not in ("id", "replicate")
    }
    again = LabTrial(**same | {"replicate": 1, "cost_usd": 1.0, "order_index": 999})
    lab.s.add(again)
    await lab.s.flush()
    m = await table(lab, stage)
    p = correlations.points_of(m, np.arange(len(m.trials)), ["cost"], "item")
    mine = [t for t in m.trials if t.unit == first.unit]
    cell = {}
    for t in mine:
        cell.setdefault((t.arm, t.model_key), []).append(t.cost_usd)
    arms = {}
    for (arm, _), costs in cell.items():
        arms.setdefault(arm, []).append(np.mean(costs))
    assert p.values[p.labels.index(first.unit), 0] == pytest.approx(
        np.mean([np.mean(v) for v in arms.values()])
    )
    by_model = correlations.points_of(m, np.arange(len(m.trials)), ["success"], "model")
    assert by_model.labels == ["openai/m-1", "openai/m-2"]


async def test_disagreement_is_how_an_items_trials_split(make):
    lab = await make()
    stage = await fill(lab.s, lab.protocol, units=3, datasets=["gsm8k"])
    trials = list((await lab.s.execute(select(LabTrial).order_by(LabTrial.order_index))).scalars())
    wanted = [1, 1, 1, 0, 0, 0] + [1] * 6 + [1, 0, 0, 0, 0, 0]
    for t, v in zip(trials, wanted, strict=True):
        t.failure = None
        q = select(LabScore).where(LabScore.trial_id == t.id, LabScore.metric == "success")
        (await lab.s.execute(q)).scalar_one().value = v
    await lab.s.flush()
    m = await table(lab, stage)
    p = correlations.points_of(m, np.arange(18), ["disagreement"], "item")
    assert p.values[:, 0] == pytest.approx([1.0, 0.0, 1 / 3])
    alone = correlations.points_of(m, np.array([0, 6]), ["disagreement"], "item")
    assert np.isnan(alone.values).all()  # one trial cannot disagree


async def test_the_numbers_are_scipys_on_the_items(make):
    lab = await make()
    stage = await fill(lab.s, lab.protocol, units=12)
    rows = {r.detail["method"]: r for r in await ask(lab, ("cost", "success"))}
    m = await table(lab, stage)
    p = correlations.points_of(m, np.arange(len(m.trials)), ["cost", "success"], "item").values
    assert set(rows) == {"pearson", "spearman"}
    assert rows["pearson"].estimate == pytest.approx(sp.pearsonr(*p.T).statistic)
    assert rows["spearman"].estimate == pytest.approx(sp.spearmanr(*p.T).statistic)
    assert rows["pearson"].n == 36  # items, not the 216 trials
    r = rows["pearson"]
    assert r.ci_low < r.estimate < r.ci_high and 0 < r.p_value <= r.p_adjusted <= 1
    assert "does not show cause" in r.detail["text"]


async def test_within_an_item_the_differences_between_items_are_taken_out(make):
    lab = await make()
    await fill(lab.s, lab.protocol, units=12)
    (r,) = await ask(lab, ("turns", "success"), within=True)
    assert (r.detail["method"], r.n, r.detail["trials"]) == ("repeated_measures", 36, 216)
    assert r.detail["df"] == 216 - 36 - 1
    (cause,) = await ask(lab, ("condition=hold", "success"), within=True)
    assert cause.estimate is not None


# ------------------------------------------------------------ registered and exploratory
async def test_pairs_of_a_frozen_protocol_are_registered_on_a_registered_stage_only(make):
    lab = await make(frozen=True, correlate=PLAN)
    for stage, kind in (("pilot", "pilot"), ("confirm", "confirmatory"), ("replicate", "replication")):
        await fill(lab.s, lab.protocol, stage=stage, data_class=kind, units=9)
        rows = await correlations.compute_planned(lab.s, lab.study, stage)
        named = [r for r in rows if r.detail["family"] != "explore"]
        assert {r.detail["registered"] for r in named} == {stage != "pilot"}
        assert {r.data_class for r in rows} == {kind}
        assert not any(r.detail["registered"] for r in rows if r.detail["family"] == "explore")
        assert {r.detail["resamples"] for r in named} == {10_000}
        assert {r.detail["resamples"] for r in rows if r not in named} == {2_000}
        text = told(named[0])
        assert text.startswith("Registered: named" if stage != "pilot" else "Named in the protocol but not")
        assert stage != "pilot" or "the pilot stage is not a registered run" in text


async def test_pairs_of_a_draft_are_not_registered(make):
    lab = await make(correlate=PLAN)
    await fill(lab.s, lab.protocol, stage="replicate", data_class="replication", units=9)
    rows = await correlations.compute_planned(lab.s, lab.study, "replicate")
    assert not any(r.detail["registered"] for r in rows)
    assert "was not frozen" in told(rows[0])


async def test_a_family_is_corrected_as_a_whole_refused_pairs_included(make):
    plan = {"registered": [["cost", "success"], ["turns", "flags"], ["missing", "cost"]], "by": ["dataset"]}
    lab = await make(frozen=True, correlate=plan)
    await fill(lab.s, lab.protocol, stage="confirm", data_class="confirmatory", units=9)
    rows = await correlations.compute_planned(lab.s, lab.study, "confirm")
    assert len(rows) == 3 * 2 * (1 + 3)  # pairs, methods, all items and three datasets
    raw = [1.0 if r.p_value is None else r.p_value for r in rows]
    assert [r.p_adjusted for r in rows if r.p_value is not None] == pytest.approx(
        [p for p, r in zip(stats.holm(raw), rows, strict=True) if r.p_value is not None]
    )
    assert {r.detail["family_size"] for r in rows} == {24} and {r.detail["adjustment"] for r in rows} == {
        "Holm"
    }
    gone = [r for r in rows if r.detail["x"] == "missing"]
    assert {r.detail["refused"] for r in gone} == {"There is no measure called missing here."}
    assert all((r.estimate, r.ci_low, r.p_value, r.p_adjusted) == (None,) * 4 for r in gone)
    split = [r.detail["split"] for r in rows if r.detail["split"]]
    assert {s["level"] for s in split} == {"arc", "gsm8k", "mmlu"}
    assert {r.n for r in rows if r.detail["split"] and r.estimate is not None} == {9}


async def test_a_mistake_in_a_frozen_protocol_closes_only_its_own_pair(make):
    plan = {"registered": [["nothing", "nobody"], {"x": "cost", "y": "success", "conditions": ["gated"]}, ["cost", "success"]]}  # fmt: skip
    lab = await make(frozen=True, correlate=plan)
    await fill(lab.s, lab.protocol, stage="confirm", data_class="confirmatory", units=9)
    rows = await correlations.compute_planned(lab.s, lab.study, "confirm")
    assert [r.detail["refused"] for r in rows[:4]] == [
        *["There is no measure called nothing here."] * 2,
        *["There is no condition called gated with trials of its own."] * 2,
    ]
    assert all(r.estimate is not None for r in rows[4:]) and len(rows) == 6


async def test_an_early_look_is_said_beside_the_numbers(make):
    lab = await make(frozen=True, correlate=PLAN)
    await fill(lab.s, lab.protocol, stage="confirm", data_class="confirmatory", units=9, pending=2)
    await results.unblind(lab.s, lab.study, "confirm", "scripted reason")
    rows = await correlations.compute_planned(lab.s, lab.study, "confirm")
    assert "opened before it was complete" in told(rows[0]) and "2 trials had not ended" in told(rows[0])


async def test_all_pairs_are_one_exploratory_family_that_says_how_many_were_looked_at(make):
    lab = await make()
    await fill(lab.s, lab.protocol, units=12)
    rows = await ask(lab)
    assert {r.detail["family_id"] for r in rows} == {rows[0].detail["family_id"]}
    assert [r.p_adjusted for r in rows] == pytest.approx(stats.benjamini_hochberg([r.p_value for r in rows]))
    assert not any(r.detail["registered"] or r.detail["refused"] for r in rows)
    text = told(rows[0])
    assert f"all {len(rows)} correlations" in text and "None was chosen beforehand" in text
    assert "Benjamini-Hochberg" in text and "does not show cause" in text
    seen = {(r.detail["x"], r.detail["y"]) for r in rows}
    assert ("success", "cost") in seen and ("cost", "dataset=arc") in seen
    names = {n for pair in seen for n in pair}
    assert not any(n.startswith(("model", "condition")) for n in names)
    assert "world=worked" not in names  # it is gsm8k by another name
    for x, y in seen:
        assert measures.refusal(x, y, outcomes=("success", "share_right"), disagreement_of="success") is None


async def test_the_permutations_limit_what_a_large_family_can_show_and_it_says_so(make):
    lab = await make()
    await fill(lab.s, lab.protocol, units=12)
    rows = await ask(lab, by=("dataset", "model", "condition"))
    assert len(rows) > 200
    assert "no p value is below 0.0005" in told(rows[0])


async def test_record_limits_what_all_means(make):
    lab = await make(record=["success", "cost", "turns"])
    await fill(lab.s, lab.protocol, units=9)
    names = {n for r in await ask(lab) for n in (r.detail["x"], r.detail["y"]) if "=" not in n}
    assert names == {"success", "cost", "turns"}


async def test_a_pair_asked_for_is_a_family_of_its_own_and_always_corrected(make):
    lab = await make(frozen=True, correlate=PLAN)
    await fill(lab.s, lab.protocol, stage="confirm", data_class="confirmatory", units=9)
    rows = await ask(lab, ("cost", "success"), stage="confirm")  # registered or not: this one was asked for
    assert {r.detail["registered"] for r in rows} == {False} and len(rows) == 2
    assert "asked for and not registered" in told(rows[0])
    with pytest.raises(CorrelationRefused, match="always corrected"):
        await ask(lab, ("cost", "success"), stage="confirm", correction="none")
    with pytest.raises(CorrelationRefused, match="nothing else can be set"):
        await correlations.compute(lab.s, lab.study, "confirm", 0, Request("planned", by=("dataset",)))
    with pytest.raises(CorrelationRefused, match="no measure called nothing"):
        await ask(lab, ("nothing", "success"), stage="confirm")
    with pytest.raises(CorrelationRefused, match="no condition called gated"):
        await ask(lab, ("cost", "success"), stage="confirm", conditions=("gated",))


async def test_a_factor_stands_for_its_levels_and_two_ways_round_are_one_pair(make):
    lab = await make()
    await fill(lab.s, lab.protocol, units=9)
    rows = await ask(
        lab, ("dataset", "cost"), ("cost", "dataset=arc"), ("world", "cost"), method=("pearson",)
    )
    assert [r.detail["x"] for r in rows] == ["dataset=arc", "dataset=gsm8k", "dataset=mmlu", "world=worked"]
    assert {r.detail["method"] for r in rows} == {"point_biserial"}


async def test_two_yes_or_no_measures_have_one_row(make):
    lab = await make()
    await fill(lab.s, lab.protocol, units=40, arms=["hold"], models=["openai/m-1"], seed=3)
    rows = await ask(lab, ("success", "dataset=arc"))
    assert [r.detail["method"] for r in rows] == ["phi"] and rows[0].detail["family_size"] == 1


async def test_a_condition_that_only_some_items_have_is_left_out_unless_named(make):
    conditions = {arm: {} for arm in ("placebo", "hold", "block", "policy_hold")}
    lab = await make(conditions=conditions)
    await fill(lab.s, lab.protocol, units=9)
    first = (await lab.s.execute(select(LabTrial).order_by(LabTrial.order_index))).scalars().first()
    same = {c.key: getattr(first, c.key) for c in LabTrial.__table__.columns if c.key != "id"}
    lab.s.add(LabTrial(**same | {"arm": "policy_hold", "order_index": 999}))
    await lab.s.flush()
    (r,) = await ask(lab, ("cost", "attempts"), method=("pearson",))
    assert r.detail["conditions"] == ["placebo", "hold", "block"]
    (r,) = await ask(lab, ("cost", "attempts"), method=("pearson",), conditions=("policy_hold",))
    assert r.n == 1 and "Only 1 item has both values" in r.detail["refused"]


@pytest.mark.parametrize("points", ["dataset", "model", "condition"])
async def test_too_few_datasets_models_or_conditions_are_refused(make, points):
    lab = await make()
    await fill(lab.s, lab.protocol, units=9)
    for r in await ask(lab, ("cost", "success"), points=points):
        assert f"at least 8 are needed" in r.detail["refused"] and r.estimate is None  # noqa: F541
        assert points in r.detail["refused"]


async def test_eight_datasets_are_eight_points(make):
    lab = await make()
    stage = await fill(lab.s, lab.protocol, units=4, datasets=[f"d{i}" for i in range(9)])
    for t in (await lab.s.execute(select(LabTrial))).scalars():
        t.dataset = t.unit.split("/")[2]
    await lab.s.flush()
    r = (await ask(lab, ("cost", "success"), points="dataset"))[0]
    assert r.n == 9 and r.estimate is not None
    assert "how much the datasets vary, not the items in them" in r.detail["text"]
    m = await table(lab, stage)
    items = correlations.points_of(m, np.arange(len(m.trials)), ["cost"], "item")
    whole = correlations.points_of(m, np.arange(len(m.trials)), ["cost"], "dataset")
    mine = [v for v, unit in zip(items.values[:, 0], items.labels, strict=True) if "/d3/" in unit]
    assert whole.values[whole.labels.index("d3"), 0] == pytest.approx(np.mean(mine))


# ------------------------------------------------------------ honesty of the record
async def test_a_closed_stage_has_no_correlations(make):
    lab = await make(frozen=True, correlate=PLAN)
    await fill(lab.s, lab.protocol, stage="confirm", data_class="confirmatory", units=9, pending=1)
    for work in (
        correlations.compute_planned(lab.s, lab.study, "confirm"),
        ask(lab, ("cost", "success"), stage="confirm"),
        correlations.points(lab.s, lab.study, "confirm", x="cost", y="success"),
        correlations.measures_view(lab.s, lab.study, "confirm"),
    ):
        with pytest.raises(results.StageBlinded):
            await work
    view = await correlations.read(lab.s, lab.study, "confirm")
    assert view.blinded and not view.rows and not view.families


async def test_scripted_data_says_so(make):
    lab = await make()
    await fill(lab.s, lab.protocol, stage="scripted", data_class="scripted", units=9)
    rows = await ask(lab, ("cost", "success"), stage="scripted")
    assert {r.data_class for r in rows} == {"scripted"}
    assert "Scripted data" in told(rows[0])


async def test_correlations_stay_out_of_the_results_and_keep_their_history(make):
    lab = await make()
    stage = await fill(lab.s, lab.protocol, units=9)
    await results.compute(lab.s, lab.study, "pilot")
    await ask(lab, ("cost", "success"))
    first = await ask(lab)
    second = await ask(lab)
    listed = await results.latest_results(lab.s, lab.study, "pilot")
    assert listed and "correlation" not in {r.kind for r in listed}
    page = await views.results_view(lab.s, lab.study, stage)
    assert page.results and not page.stale
    view = await correlations.read(lab.s, lab.study, "pilot")
    assert view.families[0].id == second[0].detail["family_id"]
    assert len(view.families) == 2 and len(view.rows) == len(second) + 2
    assert first[0].detail["family_id"] not in {f.id for f in view.families}
    whole = await correlations.read(lab.s, lab.study, "pilot", everything=True)
    assert len(whole.families) == 3
    # The same request gives the same numbers.
    a, b = (
        [(r.contrast, r.estimate, r.ci_low, r.ci_high, r.p_value) for r in rows] for rows in (first, second)
    )
    assert a == b


async def test_correlations_alone_are_not_the_results_of_a_stage(make):
    lab = await make()
    stage = await fill(lab.s, lab.protocol, units=9)
    await ask(lab, ("cost", "success"))
    assert (await views._after_the_last(lab.s, lab.study, stage)).code == "compute_results"


async def test_a_changed_trial_makes_a_correlation_stale(make):
    lab = await make()
    await fill(lab.s, lab.protocol, units=9)
    rows = await ask(lab, ("cost", "success"), by=("dataset",))
    assert not (await correlations.read(lab.s, lab.study, "pilot")).stale
    assert not any([await results.is_stale(lab.s, r) for r in rows])
    t = (await lab.s.execute(select(LabTrial).where(LabTrial.dataset == "arc"))).scalars().first()
    t.row_hash = "0" * 64
    await lab.s.flush()
    assert (await correlations.read(lab.s, lab.study, "pilot")).stale
    stale = {(r.detail["split"] or {}).get("level"): await results.is_stale(lab.s, r) for r in rows}
    assert stale == {None: True, "arc": True, "gsm8k": False, "mmlu": False}


async def test_names_fit_their_column(make):
    long = "a_very_long_name_of_a_benchmark_that_somebody_thought_was_a_good_idea_at_the_time_x"[:80]
    lab = await make()
    await fill(lab.s, lab.protocol, units=9)
    for t in (await lab.s.execute(select(LabTrial).where(LabTrial.dataset == "arc"))).scalars():
        t.dataset = long
    await lab.s.flush()
    rows = await ask(lab, by=("dataset", "model"))
    rows += await results.compute(lab.s, lab.study, "pilot")
    assert max(len(r.contrast) for r in rows) <= 80 and max(len(r.label) for r in rows) <= 300
    assert len({(r.kind, r.contrast, r.model_key) for r in rows}) == len(rows)


# ------------------------------------------------------------ rounds
async def rounds(lab, count, stage="pilot", data_class="pilot", confirm=False, **kw):
    series = LabSeries(study_id=lab.study.id, protocol_id=lab.protocol.id, stage=stage, rounds=count, units=9)
    lab.s.add(series)
    await lab.s.flush()
    for i in range(count):
        name, kind, repeat = stage, data_class, i
        if confirm:
            name, kind = ("confirm", "confirmatory") if i == 0 else ("replicate", "replication")
            repeat = max(0, i - 1)
        await fill(
            lab.s, lab.protocol, stage=name, data_class=kind, repeat=repeat, units=9, seed=20,
            series_id=series.id, round_no=i + 1, **kw,
        )  # fmt: skip
    return series


async def test_rounds_stand_side_by_side_and_are_never_added_up(make):
    lab = await make(correlate=PLAN)
    series = await rounds(lab, 3)
    await correlations.compute_series(lab.s, lab.study, series, Request((("cost", "success"),)))
    view = await correlations.read_series(lab.s, series)
    assert (view.series_id, view.repeat, view.stale) == (series.id, None, False)
    r = next(r for r in view.rows if r.method == "pearson")
    assert [v.round for v in r.rounds] == [1, 2, 3] and {v.n for v in r.rounds} == {27}
    alone = [(await correlations.read(lab.s, lab.study, "pilot", i)).rows for i in range(3)]
    assert [v.estimate for v in r.rounds] == [
        next(a.estimate for a in rows if a.method == "pearson") for rows in alone
    ]
    assert r.estimate == r.rounds[0].estimate and r.n == 27  # never 81
    assert "not added to them" in view.families[0].text
    planned = await correlations.compute_series(lab.s, lab.study, series)
    assert {(x.stage, x.repeat) for x in planned} == {("pilot", 0), ("pilot", 1), ("pilot", 2)}


async def test_eight_rounds_can_be_points_and_seven_cannot(make):
    lab = await make()
    series = await rounds(lab, 8, datasets=["gsm8k"])
    ask_rounds = Request((("cost", "success"),), points="round", method=("pearson",))
    (r,) = await correlations.compute_series(lab.s, lab.study, series, ask_rounds)
    assert (r.n, r.series_id, len(r.query["rounds"])) == (8, series.id, 8) and r.estimate is not None
    view = await correlations.read_series(lab.s, series)
    assert [x.points for x in view.rows] == ["round"] and view.rows[0].rounds == [] and not view.stale
    # It is no number of its first round.
    assert not (await correlations.read(lab.s, lab.study, "pilot", 0)).rows
    got = await correlations.points(
        lab.s, lab.study, "pilot", x="cost", y="success", points="round", series=series
    )
    assert (got.total, got.points[0].label) == (8, "round 1")
    everything = await correlations.compute_series(lab.s, lab.study, series, Request("all", points="round"))
    assert {x.n for x in everything} == {8}
    with pytest.raises(CorrelationRefused, match="One round is one point"):
        await ask(lab, ("cost", "success"), points="round")
    t = (await lab.s.execute(select(LabTrial).join(LabStage).where(LabStage.repeat == 7))).scalars().first()
    t.row_hash = "0" * 64
    await lab.s.flush()
    assert (await correlations.read_series(lab.s, series)).stale


async def test_a_confirmatory_round_is_not_mixed_with_its_replications(make):
    plan = {"registered": [["cost", "success"], {"x": "cost", "y": "turns", "points": "round"}]}
    lab = await make(frozen=True, correlate=plan)
    series = await rounds(lab, 8, confirm=True, datasets=["gsm8k"], arms=["hold"], models=["openai/m-1"])
    rows = await correlations.compute_series(lab.s, lab.study, series)
    over = [r for r in rows if r.series_id is not None]
    assert {r.data_class for r in over} == {"replication"} and {r.n for r in over} >= {7}
    assert "Only 7 rounds have both values" in next(
        r.detail["refused"] for r in over if r.detail["y"] == "turns"
    )
    by_round = {(r.stage, r.repeat): r.data_class for r in rows}
    assert by_round["confirm", 0] == "confirmatory" and by_round["replicate", 6] == "replication"
    assert all(r.detail["registered"] for r in rows)


async def test_a_series_with_a_closed_round_shows_nothing(make):
    lab = await make(frozen=True, correlate=PLAN)
    series = await rounds(lab, 1, confirm=True, pending=1)
    with pytest.raises(results.StageBlinded):
        await correlations.compute_series(lab.s, lab.study, series)
    view = await correlations.read_series(lab.s, series)
    assert view.blinded and view.rows == []


# ------------------------------------------------------------ what a page asks for
async def test_the_list_of_measures_says_what_can_be_correlated(make):
    lab = await make()
    await fill(lab.s, lab.protocol, units=12)
    view = await correlations.measures_view(lab.s, lab.study, "pilot")
    by = {m.name: m for m in view.measures}
    assert (by["success"].units, by["share_right"].units, by["disagreement"].units) == (36, 24, 36)
    assert by["dataset"].levels == ["arc", "gsm8k", "mmlu"] and by["dataset"].kind == "category"
    assert not by["cost"].constant and "constant" not in by
    points = {p.id: p for p in view.points}
    assert points["item"].available and points["item"].n == 36
    assert (points["dataset"].available, points["round"].n) == (False, 0)
    assert points["dataset"].why == "There are 3 datasets; at least 8 are needed."
    assert view.models == ["openai/m-1", "openai/m-2"] and view.conditions == ["placebo", "hold", "block"]


async def test_points_are_limited_and_counted(make, monkeypatch):
    lab = await make()
    await fill(lab.s, lab.protocol, units=12)
    whole = await correlations.points(lab.s, lab.study, "pilot", x="cost", y="success")
    assert (whole.shown, whole.total, len(whole.points)) == (36, 36, 36)
    assert {p.group for p in whole.points} == {"gsm8k", "arc", "mmlu"}
    some = await correlations.points(
        lab.s, lab.study, "pilot", x="cost", y="share_right", by="dataset", level="arc"
    )
    assert some.total == 12
    monkeypatch.setattr(correlations, "MAX_POINTS", 10)
    few = await correlations.points(lab.s, lab.study, "pilot", x="cost", y="success")
    assert (few.shown, few.total, len(few.points)) == (10, 36, 10)
    within = await correlations.points(lab.s, lab.study, "pilot", x="turns", y="success", within=True)
    assert within.total == 216
    with pytest.raises(CorrelationRefused, match="arithmetic"):
        await correlations.points(lab.s, lab.study, "pilot", x="tokens", y="cost")


async def test_a_request_that_is_too_large_is_refused_before_it_is_computed(make, monkeypatch):
    lab = await make()
    await fill(lab.s, lab.protocol, units=9)
    monkeypatch.setattr(correlations, "MAX_TESTS", 20)
    with pytest.raises(CorrelationRefused, match="more than 20 correlations"):
        await ask(lab)
    assert (await lab.s.execute(select(LabResult))).first() is None


async def test_a_plan_too_large_with_its_splits_goes_without_them_and_says_so(make, monkeypatch):
    lab = await make(frozen=True, correlate=PLAN)
    await fill(lab.s, lab.protocol, stage="confirm", data_class="confirmatory", units=9)
    monkeypatch.setattr(correlations, "MAX_TESTS", 300)
    rows = await correlations.compute_planned(lab.s, lab.study, "confirm")
    looked = [r for r in rows if r.detail["family"] == "explore"]
    assert looked and not any(r.detail["split"] for r in looked)
    assert "The splits are left out: with them there are more than 300." in told(looked[0])
    assert any(r.detail["split"] for r in rows if r.detail["registered"])


# ------------------------------------------------------------ results by dataset
async def test_contrasts_and_rates_come_once_more_for_each_dataset(make):
    lab = await make()
    await fill(lab.s, lab.protocol, units=12)
    rows = {r.contrast: r for r in await results.compute(lab.s, lab.study, "pilot") if r.model_key == "all"}
    whole, part = rows["H1"], rows["H1@gsm8k"]
    assert (part.kind, part.n, part.p_adjusted) == ("by_dataset", 12, None)
    assert (part.detail["of"], part.detail["dataset"], part.detail["level"]) == ("H1", "gsm8k", 0.95)
    assert part.detail["test"] == whole.detail["test"] and "description" in part.detail["note"]
    parts = [rows[f"H1@{d}"] for d in ("arc", "gsm8k", "mmlu")]
    assert sum(r.n * r.estimate for r in parts) / whole.n == pytest.approx(whole.estimate)
    assert "S1@arc" in rows and "S1@datasets" in rows
    assert not await results.is_stale(lab.s, part)
    assert {r.contrast for r in await results.latest_results(lab.s, lab.study, "pilot")} >= set(rows)

    all_rows = await results.compute(lab.s, lab.study, "pilot")
    rates = [r for r in all_rows if r.kind == "by_dataset" and r.contrast.startswith(("rate:", "share:"))]
    assert len(rates) == 2 * (
        3 * 3 + 3 * 2
    )  # models; success in 3 datasets, share_right in the 2 of its world
    one = next(r for r in rates if r.contrast == "rate:success:hold@arc" and r.model_key == "openai/m-1")
    assert (one.ci_low, one.ci_high) == pytest.approx(stats.wilson_interval(one.detail["k"], 12))
    assert one.p_value is None and one.detail["of"] == "rate:success:hold"


async def test_a_pair_the_protocol_names_is_not_looked_at_a_second_time(make):
    lab = await make(correlate={"registered": [["cost", "success"]], "explore": "all"})
    await fill(lab.s, lab.protocol, units=12)
    rows = await correlations.compute_planned(lab.s, lab.study, "pilot")
    named = [r for r in rows if r.detail["family"] == "planned"]
    looked = [r for r in rows if r.detail["family"] == "explore"]
    pair = {"cost", "success"}
    assert named and all({r.detail["x"], r.detail["y"]} == pair for r in named)
    assert looked and not any({r.detail["x"], r.detail["y"]} == pair for r in looked)
    assert "named in the protocol and reported there" in told(looked[0])
    view = await correlations.read(lab.s, lab.study, "pilot")
    assert [r.family_id for r in view.rows][: len(named)] == [named[0].detail["family_id"]] * len(named)


async def test_heterogeneity_asks_whether_the_datasets_differ(make):
    lab = await make()
    await fill(lab.s, lab.protocol, units=12)
    r = next(r for r in await results.compute(lab.s, lab.study, "pilot") if r.contrast == "H1@datasets")
    assert (r.kind, r.n, r.p_adjusted) == ("heterogeneity", 36, None) and 0 < r.p_value <= 1
    parts = r.detail["datasets"]
    assert [(p["dataset"], p["n"]) for p in parts] == [("arc", 12), ("gsm8k", 12), ("mmlu", 12)]
    overall = np.mean([p["estimate"] for p in parts])
    assert r.detail["statistic"] == pytest.approx(sum(12 * (p["estimate"] - overall) ** 2 for p in parts))
    assert r.estimate == pytest.approx((r.detail["statistic"] / 36) ** 0.5)


async def test_datasets_of_different_worlds_are_compared_and_the_row_says_what_else_may_differ(make):
    lab = await make()
    await fill(lab.s, lab.protocol, units=12, datasets=["gsm8k", "arc"])
    r = next(r for r in await results.compute(lab.s, lab.study, "pilot") if r.contrast == "H1@datasets")
    assert 0 < r.p_value <= 1 and r.estimate is not None
    assert "a difference may come from the kind of task" in r.detail["method"]


async def test_one_dataset_or_generated_data_has_no_rows_by_dataset(make):
    lab = await make(secondary=[contrast("S1", "block", "placebo", test="tost", margin=0.3)])
    await fill(lab.s, lab.protocol, units=9, datasets=["gsm8k"])
    kinds = {r.kind for r in await results.compute(lab.s, lab.study, "pilot")}
    assert kinds == {"primary", "secondary", "descriptive"}
