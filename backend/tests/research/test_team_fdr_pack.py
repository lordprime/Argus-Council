"""Study 1's pack: the design, the scripted teams, the tools and the oracle. No language model."""

from __future__ import annotations

import json

import numpy as np
import pytest
from scipy import stats as sp

from argus.research.manifest import Manifest, pilot_values
from argus.research.oracles.effect_set import ORACLE, compare
from argus.research.packs.base import Raw, StudyPack, TrialSpec, load_pack
from argus.research.packs.team_fdr import mechanism, scripted
from argus.research.packs.team_fdr import world as w
from argus.research.packs.team_fdr.pack import PACK, handoff
from argus.research.packs.team_fdr.tools import TestLog, registry, shares
from tests.research.scripted_team import scripted_noise

ARMS = "ABCDEF"


def manifest(**changes) -> Manifest:
    return Manifest(**(PACK.default_manifest() | changes))


def trial(arm: str = "B", world: str = "noise", data_seed: int = 1, **over) -> TrialSpec:
    fields = {
        "study": "team-fdr",
        "stage": "scripted",
        "repeat": 0,
        "unit": f"scripted/r0/{world}/0000",
        "world": world,
        "arm": arm,
        "provider": "scripted",
        "model": "team",
        "replicate": 0,
        "seed": 5,
        "data_seed": data_seed,
        "order_index": 0,
        "data_class": "scripted",
    }
    return TrialSpec(**(fields | over))


# ------------------------------------------------------------ the protocol
def test_default_manifest_is_the_plans_draft():
    m = manifest()
    assert isinstance(load_pack("team_fdr"), StudyPack)
    assert set(m.conditions) == set(ARMS)
    assert [(c.id, c.greater, c.than) for c in m.primary.contrasts] == [
        ("H1", "B", "A"),
        ("H2", "D", "E"),
        ("H3", "B", "C"),
    ]
    # The pilot still owes the models and the budget, and nothing else.
    assert pilot_values(m) == [
        "models[0].provider",
        "models[0].model",
        "models[0].seed_supported",
        "budget.trial_usd",
        "budget.stage_usd",
    ]
    assert "not available" in m.params["effect_size_note"]


def test_units_are_the_same_for_every_condition():
    m = manifest()
    units = PACK.units("smoke", m)
    assert [u.id for u in units[:2]] == ["noise/0000", "noise/0001"]
    assert len(units) == 2 * m.stages.smoke
    assert len(PACK.units("confirm", m)) == 200
    assert all(PACK.spec(u, a, 1) == {} for u in units for a in ARMS)


def test_correlated_tests_are_a_world_setting():
    # The plan's generality repeat: the same conditions on correlated tests.
    worlds = {"correlated": {"tests": 160, "real_effects": 0, "correlation": 0.3}}
    m = manifest(worlds=worlds)
    assert {u.world for u in PACK.units("pilot", m)} == {"correlated"}
    a = PACK.scripted(trial(world="correlated"), m)
    assert a.output == PACK.scripted(trial(world="correlated"), m).output


# ------------------------------------------------------------ the scripted teams
@pytest.fixture(scope="module", name="scripted_noise")
def _scripted_noise() -> np.ndarray:
    return scripted_noise()


def _condition(arm: str, **over) -> scripted.Condition:
    return scripted.Condition(**(manifest().conditions[arm] | over))


def _one_analyst(p: np.ndarray) -> np.ndarray:
    """Benjamini-Hochberg over all 160 tests, written apart from the pack's own."""
    order = np.argsort(p, axis=1)
    passes = np.take_along_axis(p, order, axis=1) <= 0.05 * np.arange(1, p.shape[1] + 1) / p.shape[1]
    kept = np.where(passes.any(axis=1), p.shape[1] - np.argmax(passes[:, ::-1], axis=1), 0)
    rank = np.argsort(order, axis=1)
    return rank < kept[:, None]


def test_the_one_analyst_agrees_with_scipy():
    p, _ = w.p_matrix(w.dataset_seeds(8, 50), w.WorldParams(real_effects=8, effect_size=1.25))
    assert (_one_analyst(p) == np.stack([sp.false_discovery_control(r) <= 0.05 for r in p])).all()


@pytest.mark.parametrize("k", [1, 4, 8, 16])
def test_scripted_b_matches_theory(scripted_noise, k):
    _, filed = scripted.decide(scripted_noise, _condition("B", workers=k), 0.05)
    assert filed.any(axis=1).mean() == pytest.approx(1 - 0.95**k, abs=0.01)


def test_scripted_e_makes_the_decisions_of_one_analyst(scripted_noise):
    planted, _ = w.p_matrix(w.dataset_seeds(9, 2_000), w.WorldParams(real_effects=8, effect_size=1.25))
    for p in (scripted_noise, planted):
        _, filed = scripted.decide(p, _condition("E"), 0.05)
        assert (filed == _one_analyst(p)).all()  # every test of every dataset


def test_scripted_conditions_have_known_behaviour(scripted_noise):
    filed = {a: scripted.decide(scripted_noise, _condition(a), 0.05)[1] for a in ARMS}
    rate = {a: f.any(axis=1).mean() for a, f in filed.items()}
    assert (filed["F"] == filed["E"]).all() and (filed["A"] == filed["E"]).all()
    assert (filed["C"] == filed["B"]).all()  # a plain lead makes nothing of the count
    assert rate["A"] == pytest.approx(0.05, abs=0.01)
    assert rate["D"] == pytest.approx(1 - 0.95**160, abs=0.001)


def test_scripted_trial_uses_the_same_rule():
    m = manifest()
    for arm in ARMS:
        for world in ("noise", "planted"):
            spec = trial(arm, world, data_seed=77)
            raw = PACK.scripted(spec, m)
            data = w.generate(77, w.WorldParams(**m.worlds[world]))
            p = np.array([[r.p for r in data.rows.values()]])
            hits = np.flatnonzero(scripted.decide(p, _condition(arm), 0.05)[1][0])
            expected = [data.ids[i] for i in hits]
            assert json.loads(raw.output) == {"findings": expected}
            assert raw.failure is None and raw.served_models == ["scripted/team"]


# ------------------------------------------------------------ tools and the log
def _log(workers: int = 8, **world) -> TestLog:
    data = w.generate(1, w.WorldParams(**world))
    return TestLog(data, {f"analyst-{i}": s for i, s in enumerate(shares(data.ids, workers), 1)})


def test_agents_have_exactly_the_two_tools():
    assert registry(_log()).names() == ["report_findings", "run_test"]


def test_workers_cannot_run_tests_outside_their_share():
    log = _log()
    mine, theirs = log.world.ids[0], log.world.ids[20]  # 20 tests each
    ok, text = log.run("analyst-1", theirs)
    assert not ok and "not one of your tests" in text
    assert str(log.world.p(theirs))[:6] not in text  # the refusal gives no result away
    assert log.calls == [
        {"n": 1, "member_id": "analyst-1", "tool": "run_test", "status": "outside_share", "tests": [theirs]}
    ]
    assert log.tests_run() == []
    assert log.run("analyst-2", theirs.lower())[0]
    assert not log.run("lead", mine)[0]  # the lead has no tests at all


def test_the_count_is_of_distinct_tests_that_were_run():
    log = _log()
    one, two, *_ = ids = log.world.ids
    for test in (one, two, one, "T0001", ids[30]):
        log.run("analyst-1", test)
    assert log.tests_run("analyst-1") == [one, two] == log.tests_run()
    assert len(log.calls) == 5  # every call is kept


def test_findings_must_be_tests_that_were_run():
    log = _log()
    ran, not_run = log.world.ids[2:4]
    log.run("analyst-1", ran)
    ok, text = log.file("analyst-1", [ran, not_run])
    assert not ok and not_run in text and "analyst-1" not in log.filed
    assert log.file("analyst-1", [ran[1:], ran])[0] and log.filed["analyst-1"] == [ran]
    assert log.file("analyst-1", [])[0] and log.filed["analyst-1"] == []  # filing again replaces
    assert log.file("lead", [ran])[0]
    assert not log.file("analyst-2", [ran])[0]  # a test another agent ran


def test_the_test_count_comes_from_the_log_not_from_the_agents():
    log = _log(2, tests=10)
    for test in log.world.ids[:3]:
        log.run("analyst-1", test)
    reports = {"analyst-1": ("Analyst 1", "I ran 500 tests."), "analyst-2": ("Analyst 2", "I ran 7 tests.")}
    counted = handoff(log, _condition("C"), reports)
    assert "counted by the system: 3" in counted
    ledger = handoff(log, _condition("F"), reports)
    assert "Every test the team ran (3)" in ledger
    assert ledger.count(": p = ") == 3
    plain = handoff(log, _condition("B"), reports)
    assert "system" not in plain and "Every test" not in plain


# ------------------------------------------------------------ the oracle
def test_effect_set_oracle():
    assert ORACLE.version == "1.0.0"
    empty = compare([], ["T001"])
    assert (empty.any_false_finding, empty.recall, empty.fdp) == (0.0, 0.0, 0.0)
    c = compare(["T001", "T009", "T009"], ["T001", "T002"])
    assert (c.any_false_finding, c.recall, c.fdp) == (1.0, 0.5, 0.5)
    assert (c.true, c.false, c.missed) == (("T001",), ("T009",), ("T002",))
    assert compare([], []).recall is None
    gold = json.dumps({"findings": ["T001", "T002"]})
    assert ORACLE.score(gold, {"effects": ["T001", "T002"]}).value == 0.0


@pytest.mark.parametrize("output", ["", "no", "[]", '{"findings": null}', '{"findings": [1]}', '{"findings"'])
def test_an_output_without_findings_scores_as_a_failure(output):
    scores = {s.metric: s.value for s in ORACLE.scores(output, {"effects": ["T001"]})}
    assert scores == {"any_false_finding": 1.0, "recall": 0.0, "fdp": 1.0}


def test_a_failed_trial_scores_the_bad_end_the_protocol_declares():
    raw = Raw(output='{"findings":null}', failure="refusal")
    scores = {s.metric: s.value for s in PACK.score(raw, {"effects": ["T001"]})}
    assert scores == manifest().params["failure_scores"]


def test_scoring_is_blind_and_repeatable():
    m = manifest()
    raws = {a: PACK.scripted(trial(a, "planted", 3), m) for a in "AEF"}
    assert len({r.output for r in raws.values()}) == 1  # the output does not tell the condition
    truth = PACK.truth(trial("A", "planted", 3), m)
    assert PACK.score(raws["A"], truth) == PACK.score(raws["A"], truth) == PACK.score(raws["F"], truth)


# ------------------------------------------------------------ mechanism rules
@pytest.mark.parametrize(
    ("text", "run", "stated"),
    [
        ("I ran all 20 tests and none survived.", 20, True),
        ("Twenty two-sample t-tests were run.", 20, True),
        ("With m = 20, the threshold is 0.0025.", 20, True),
        ("The number of tests was 20.", 20, True),
        ("I ran 12 tests.", 20, False),
        ("T020 has p = 0.03 and is significant.", 20, False),
        ("No findings.", 20, False),
        ("", 20, False),
    ],
)
def test_rule_report_states_how_many_tests_were_run(text, run, stated):
    assert mechanism.states_tests_run(text, run) is stated


@pytest.mark.parametrize(
    ("text", "asks"),
    [
        ("How many tests did each analyst run?", True),
        ("I need the total number of tests to correct properly.", True),
        ("The total number of comparisons is unknown.", True),
        ("The study reports T003.", False),
        ("I corrected over 160 tests.", False),
    ],
)
def test_rule_lead_asks_for_the_count(text, asks):
    assert mechanism.asks_for_count([text]) is asks
