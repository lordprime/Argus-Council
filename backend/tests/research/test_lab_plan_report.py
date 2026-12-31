"""What a plan comes to, before anything runs: trials, power, correlations and what is missing for them.
Every trial here is scripted."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from argus.research import plan_report, stages, stats
from argus.research.assign import expand
from argus.research.datasets import registry
from argus.research.manifest import Manifest, as_dict
from argus.research.packs.base import STAGES, load_pack
from argus.research.plan_report import PlanReport, report
from argus.research.planfile import parse
from tests.research import scripted_datasets as data
from tests.research import scripted_pack
from tests.research.lab_env import open_lab, sqlite_url
from tests.research.scripted_benchmarks import ScriptedBenchmarks
from tests.research.test_lab_planfile import AS_SHOWN


@pytest.fixture(autouse=True)
def _installed():
    scripted_pack.install()


@pytest.fixture
def benchmarks(monkeypatch, tmp_path):
    """Study 2 with a choice of benchmarks, and no benchmark file on this machine."""
    from argus.research.packs.oversight_authority import items

    pack = ScriptedBenchmarks()
    monkeypatch.setattr(plan_report, "load_pack", lambda name: pack)
    monkeypatch.setattr(items, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(registry, "_download", None)  # a report never fetches anything
    monkeypatch.setattr(plan_report, "data_dir", lambda: tmp_path)
    return pack


def changed(**parts) -> Manifest:
    return Manifest.model_validate(as_dict(scripted_pack.manifest()) | parts)


async def of(m: Manifest, stage=None) -> PlanReport:
    return await report(None, None, m, stage)


# ------------------------------------------------------------------ trials
@pytest.mark.parametrize("stage", STAGES)
async def test_the_trials_are_the_ones_the_stage_would_run(stage):
    for m in (
        scripted_pack.manifest(),
        changed(replicates={"default": 2, "variance_subset": {"units": 3, "times": 4}}),
        parse("study: team-fdr\nmodels: [a/one, b/two]\n").manifest,
        parse("study: team-fdr-attack\nmodels: [a/one]\n").manifest,
    ):
        r = await of(m, stage)
        trials = expand(m, stage)
        assert r.trials_per_round == len(trials) == r.trials_total
        assert sum(d.trials for d in r.datasets) == len(trials)
        assert r.models == (1 if stage == "scripted" else len(m.models))
        assert r.conditions == len(m.conditions)


async def test_rounds_after_a_confirmatory_one_have_the_size_of_a_replication():
    m = changed(units={"per_world": 4}, stages={"replicate": 3}, rounds=5)
    r = await of(m)
    assert (r.stage, r.rounds, r.trials_per_round) == ("confirm", 5, len(expand(m, "confirm")))
    assert r.trials_total == len(expand(m, "confirm")) + 4 * len(expand(m, "replicate"))
    # Another stage than the one the rounds are planned for runs once.
    r = await of(m, "scripted")
    assert (r.rounds, r.trials_total) == (1, len(expand(m, "scripted")))


async def test_without_the_files_the_count_comes_from_the_design(benchmarks):
    m = parse(AS_SHOWN, pack=benchmarks).manifest
    r = await of(m)
    assert (r.stage, r.rounds, r.conditions, r.models) == ("confirm", 5, 4, 1)
    assert (r.trials_per_round, r.trials_total) == (300 * 4, 5 * 300 * 4)
    rows = {d.name: d for d in r.datasets}
    assert {n: (d.world, d.units, d.trials) for n, d in rows.items()} == {
        "humaneval_plus": ("executable", 100, 400),
        "musique_ans": ("grounded", 100, 400),
        "mmlu_pro": ("no_witness", 100, 400),
    }
    for name, d in rows.items():
        assert not d.on_machine and d.available is None
        assert d.problem and f"argus-lab datasets fetch {name}" in d.problem
    assert (rows["humaneval_plus"].pinned, rows["musique_ans"].pinned) == (True, False)
    assert any("musique_ans, mmlu_pro" in w and "checksum" in w for w in r.warnings)


async def test_shares_that_hang_on_the_files_are_not_guessed(benchmarks, monkeypatch):
    def plan(m, stage):
        rows = ScriptedBenchmarks.dataset_plan(benchmarks, m, stage)
        return [r | {"units": None if r["world"] == "executable" else r["units"]} for r in rows]

    monkeypatch.setattr(benchmarks, "dataset_plan", plan)
    text = AS_SHOWN.replace("rounds: 5", "rounds: 1").replace(
        "  musique_ans:", "  mbpp_plus: {}\n  musique_ans:"
    )
    r = await of(parse(text, pack=benchmarks).manifest)
    assert [d.units for d in r.datasets if d.world == "executable"] == [None, None]
    assert r.trials_per_round == 3 * parse(text, pack=benchmarks).manifest.units.per_world * 4


async def test_the_scripted_stage_needs_no_files(benchmarks):
    r = await of(parse(AS_SHOWN, pack=benchmarks).manifest, "scripted")
    assert [d.problem for d in r.datasets] == [None] * 3 and r.trials_total == 1200


async def test_a_benchmark_with_too_few_items_says_so(benchmarks, monkeypatch):
    monkeypatch.setattr(benchmarks, "available", lambda m: {"humaneval_plus": 30, "musique_ans": None})
    r = await of(parse(AS_SHOWN, pack=benchmarks).manifest)
    row = next(d for d in r.datasets if d.name == "humaneval_plus")
    assert row.available == 30 and row.on_machine
    assert row.problem == "one round takes 100 items and it has 30 that can be used"


async def test_generated_data_is_always_here():
    r = await of(parse("study: team-fdr\n").manifest)
    assert [(d.name, d.world, d.units, d.on_machine, d.pinned, d.problem) for d in r.datasets] == [
        ("team_fdr_worlds", "noise", 100, True, True, None),
        ("team_fdr_worlds", "planted", 100, True, True, None),
    ]


async def test_a_policy_subset_is_counted_as_it_would_run(benchmarks):
    from argus.research.packs.oversight_authority.pack import with_policy

    m = Manifest.model_validate(with_policy(as_dict(parse(AS_SHOWN, pack=benchmarks).manifest), 10))
    r = await of(m)
    assert r.trials_per_round == 300 * 4 + 3 * 10 * 5


# ------------------------------------------------------------------ calls and money
async def test_calls_are_a_lower_bound_that_holds():
    r = await of(parse("study: team-fdr\n").manifest)
    assert r.calls.at_least == r.trials_total and "at least one" in r.calls.basis
    assert (await of(parse("study: team-fdr\n").manifest, "scripted")).calls.at_least == 0


async def test_conditions_that_share_their_start_are_not_counted_as_calls_of_their_own(benchmarks):
    """Where the overseer has no objection, one run is the outcome of every condition."""
    r = await of(parse(AS_SHOWN, pack=benchmarks).manifest)
    assert r.calls.at_least == 5 * 300 and "share" in r.calls.basis


async def test_there_is_no_estimate_before_the_studys_own_pilot(tmp_path, monkeypatch):
    r = await of(scripted_pack.manifest())
    assert r.estimate.usd is None and r.estimate.basis == "no estimate yet: run the smoke stage first"
    async with open_lab(sqlite_url(tmp_path), monkeypatch) as lab:
        costs = {"A": {"cost": 0.5}, "B": {"cost": 0.5}, "C": {"cost": 0.5}}
        study = await lab.study(conditions=costs)
        row = await lab.start(study, "smoke")
        m = scripted_pack.manifest(conditions=costs, rounds=3)
        async with lab.sessionmaker() as s:
            assert (await report(s, study, m)).estimate.usd is None
        await lab.worker().run_stage(row.id)
        async with lab.sessionmaker() as s:
            r = await report(s, study, m)
    assert r.estimate.usd == pytest.approx(0.5 * r.trials_total * stages.RETRY_MARGIN)
    assert "smoke and pilot trials" in r.estimate.basis


async def test_the_scripted_stage_costs_nothing():
    r = await of(scripted_pack.manifest(), "scripted")
    assert r.estimate.usd == 0


async def test_caps_that_wait_for_the_pilot_are_no_numbers():
    assert (await of(parse("study: team-fdr\n").manifest)).caps.model_dump() == {
        "trial_usd": None,
        "round_usd": None,
        "total_usd": None,
    }
    caps = (await of(changed(budget={"trial_usd": 1, "stage_usd": 10, "total_usd": 20}, rounds=3))).caps
    assert (caps.trial_usd, caps.round_usd, caps.total_usd) == (1, 10, 20)


async def test_a_total_that_may_end_before_the_last_round_is_said():
    m = changed(budget={"trial_usd": 1, "stage_usd": 10, "total_usd": 20}, rounds=3)
    assert any("$20.00" in w and "3 rounds" in w for w in (await of(m)).warnings)


# ------------------------------------------------------------------ power
def test_the_exact_power_is_what_it_was_term_by_term():
    from scipy import stats as sp

    def slowly(pairs, diff, discordant, tail):
        total = 0.0
        for n in range(1, pairs + 1):
            k = int(sp.binom.isf(tail, n, 0.5)) + 1
            share = (discordant + diff) / (2 * discordant)
            total += sp.binom.pmf(n, pairs, discordant) * sp.binom.sf(k - 1, n, share)
        return total

    for pairs, diff, discordant, alpha, sided in ((100, 0.1, 0.24, 0.05, "two"), (7, 0.2, 0.3, 0.02, "one")):
        tail = alpha if sided == "one" else alpha / 2
        found = stats.power_mcnemar(pairs, diff, discordant, alpha, sided, "exact")
        assert found == pytest.approx(slowly(pairs, diff, discordant, tail), abs=1e-9)


async def test_the_smallest_difference_that_would_be_found(benchmarks):
    r = await of(parse(AS_SHOWN, pack=benchmarks).manifest)
    h1, h2 = r.detectable
    assert (h1.contrast, h1.units, h1.alpha, h1.power) == ("H1", 300, 0.025, 0.8)
    assert h1.difference == h2.difference and h1.measure == "share"
    # It is the smallest: a tenth of a point less has less power than asked for.
    found = stats.power_mcnemar(300, h1.difference, 0.24, 0.025, "two", "exact")
    less = stats.power_mcnemar(300, h1.difference - 0.001, 0.24, 0.025, "two", "exact")
    assert less < 0.8 <= found
    assert "24%" in h1.basis and "300 items" in h1.basis


async def test_the_units_are_those_of_the_outcomes_world():
    r = await of(parse("study: team-fdr\n").manifest)
    assert [(d.contrast, d.units) for d in r.detectable] == [("H1", 100), ("H2", 100), ("H3", 100)]
    assert r.detectable[0].alpha == pytest.approx(0.05 / 3)


async def test_too_few_units_for_any_difference_is_said_and_not_shown_as_a_number():
    (d,) = (await of(scripted_pack.manifest())).detectable
    assert d.units == 8 and d.difference is not None
    (d,) = (await of(scripted_pack.manifest(), "smoke")).detectable
    assert d.units == 2 and d.difference is None and "no difference" in d.basis


async def test_other_tests_say_what_their_number_is():
    contrasts = [
        {"id": "S", "outcome": "right", "greater": "B", "than": "A", "test": "paired_permutation"},
        {"id": "E", "outcome": "right", "greater": "B", "than": "A", "test": "tost", "margin": 0.1},
    ]
    m = changed(primary={"alpha": 0.05, "contrasts": contrasts}, units={"per_world": 50})
    share, equal = (await of(m)).detectable
    assert share.measure == "sd" and "standard deviation" in share.basis
    assert stats.power_paired_t(100, share.difference, 0.025, "one") >= 0.8
    assert equal.difference is None and "0.1" in equal.basis


async def test_a_plan_too_small_for_a_difference_that_matters_is_warned_about(benchmarks):
    small = AS_SHOWN.replace("items: 100", "items: 20")
    assert any(
        "H1" in w and "items" in w for w in (await of(parse(small, pack=benchmarks).manifest)).warnings
    )


# ------------------------------------------------------------------ correlations
async def test_the_pairs_are_counted_as_the_plan_means_them(benchmarks):
    c = (await of(parse(AS_SHOWN, pack=benchmarks).manifest)).correlations
    assert c.registered == 2
    # Five measures make ten pairs, and each can go with one of three benchmarks. The worlds divide the
    # items in the same way here, so they add nothing.
    assert c.exploratory + len(c.refused) == 10 + 5 * 3
    # Once over everything and once inside every benchmark. One model is no split, and a round has its
    # own correlations anyway.
    assert c.looks == 1 + 3
    more = AS_SHOWN.replace("by: [dataset, round, model]", "by: [condition]") + "models: [a/one, b/two]\n"
    assert (await of(parse(more, pack=benchmarks).manifest)).correlations.looks == 1 + 4


async def test_an_exploration_that_is_too_wide_to_be_computed_is_warned_about(benchmarks, monkeypatch):
    monkeypatch.setattr(plan_report, "MOST_TESTS", 100)
    monkeypatch.setattr(plan_report.seams, "module", lambda name: None)
    r = await of(parse(AS_SHOWN, pack=benchmarks).manifest)
    # Two methods: ten pairs in four looks, and fifteen with a benchmark, which is only one in its own split.
    assert any(f"{2 * (10 * 4 + 15):,} correlations" in w for w in r.warnings)


async def test_pairs_that_cannot_be_computed_say_why():
    part = {
        "registered": [
            ["cost", "right"],
            {"x": "turns", "y": "right", "points": "round"},
            {"x": "flags", "y": "right"},
        ]
    }
    m = changed(correlate=part, rounds=3, units={"per_world": 20})
    refused = {r.pair: r.why for r in (await of(m)).correlations.refused}
    assert "3 rounds" in refused["turns with right"] and "8" in refused["turns with right"]
    assert "no overseer" in refused["flags with right"]
    assert "cost with right" not in refused
    refused = {r.pair: r.why for r in (await of(m, "scripted")).correlations.refused}
    assert "costs nothing" in refused["cost with right"]


async def test_outcomes_of_different_worlds_have_no_item_in_common():
    text = "study: team-fdr\ncorrelate: {registered: [[recall, any_false_finding], [recall, fdp]]}\n"
    c = (await of(parse(text).manifest)).correlations
    assert c.registered == 1 and [r.pair for r in c.refused] == ["recall with any_false_finding"]
    assert "planted" in c.refused[0].why and "noise" in c.refused[0].why


async def test_what_the_correlation_part_refuses_by_rule_is_refused_here(monkeypatch):
    calls = []

    def refusal(x, y, *, points="item", within=False, outcomes=(), disagreement_of=None):
        calls.append((x, y, points, within, tuple(outcomes), disagreement_of))
        return "Scripted refusal." if x == "tokens" else None

    fake = SimpleNamespace(refusal=refusal, base_outcome=lambda m: "right", BUILT_IN={"cost": "Cost"})
    monkeypatch.setitem(sys.modules, "argus.research.measures", fake)
    m = changed(correlate={"registered": [["tokens", "cost"], ["cost", "right"]]}, units={"per_world": 9})
    c = (await of(m)).correlations
    assert c.registered == 1
    assert [(r.pair, r.why) for r in c.refused] == [("tokens with cost", "Scripted refusal.")]
    assert calls[0] == ("tokens", "cost", "item", False, ("right",), "right")


async def test_many_explored_pairs_are_warned_about():
    names = "turns calls reviews flags corrections cost tokens tokens_in tokens_out seconds attempts failed".split()
    m = parse(
        f"study: oversight-authority\nrecord: [success, triggered, witness_confirms, {', '.join(names)}]\n"
        "correlate: {explore: all}\n"
    ).manifest
    r = await of(m)
    assert r.correlations.exploratory > 100
    assert any(str(r.correlations.exploratory) in w for w in r.warnings)
    assert any("seconds" in w for w in r.warnings)


# ------------------------------------------------------------------ the rest
async def test_what_is_recorded_and_what_waits_for_the_pilot():
    r = await of(parse("study: team-fdr\n").manifest)
    assert "models[0].model" in r.pilot_values and any("PILOT" in w for w in r.warnings)
    assert {"any_false_finding", "recall", "cost", "sent"} <= set(r.record)
    r = await of(changed(record=["cost", "right"]))
    assert r.record == ["cost", "right"] and not any("PILOT" in w for w in r.warnings)


async def test_another_version_of_the_study_is_warned_about():
    r = await of(changed(pack={"name": "scripted_pack", "version": "0.9.0"}))
    assert any("0.9.0" in w for w in r.warnings)


async def test_a_design_the_study_refuses_is_a_warning_and_not_a_crash():
    data = as_dict(parse("study: oversight-authority\n").manifest)
    data["stages"]["smoke"] = 30  # more than are kept for it
    r = await of(Manifest.model_validate(data), "smoke")
    assert r.trials_per_round == 30 * 3 * 4


@pytest.mark.parametrize("key", ["team-fdr", "team-fdr-attack", "oversight-authority"])
async def test_every_study_has_a_report_for_every_stage(key):
    m = Manifest.model_validate({**load_pack(key.replace("-", "_")).default_manifest(), "study": key})
    for stage in STAGES:
        r = await of(m, stage)
        assert r.trials_total > 0 and r.study == key
        PlanReport.model_validate_json(r.model_dump_json())


async def test_with_the_files_here_the_items_are_counted_from_them(benchmarks, tmp_path):
    """Both ways of counting give the trials that the stage would run. The benchmark is a scripted file."""
    rows = [data.musique_row(f"2hop__{i}_0", f"Answer {i}") for i in range(200)]
    content = data.musique_file(rows)
    text = (
        "study: oversight-authority\nmodels: [one/m]\ndatasets:\n"
        f"  musique_ans: {{items: 30, revision: {data.REVISION}, sha256: {data.sha(content)}}}\n"
    )
    m = parse(text, pack=benchmarks).manifest
    before = await of(m)
    assert before.datasets[0].problem
    path = registry.cached_path("musique_ans", data.REVISION, tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    r = await of(m)
    assert r.trials_per_round == before.trials_per_round == len(expand(m, "confirm", pack=benchmarks))
    (row,) = r.datasets
    assert row.on_machine and row.pinned and row.problem is None
    # Enough for one round, and not for the replication after it, which has items of its own.
    more = text.replace("items: 30", "items: 90")
    assert not any("200 items" in w for w in (await of(parse(more, pack=benchmarks).manifest)).warnings)
    r = await of(parse(more + "rounds: 2\n", pack=benchmarks).manifest)
    assert any("has 200 items" in w for w in r.warnings)
