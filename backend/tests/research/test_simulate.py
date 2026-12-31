"""The scripted simulation: agreement with theory and the plan's section 6, limits, determinism."""

from __future__ import annotations

import tracemalloc

import numpy as np
import pytest
from pydantic import ValidationError
from scipy import stats as sp

from argus.research import simulate as sim


def _line(result: dict, line: str) -> dict[int, dict]:
    points = next(s["points"] for s in result["series"] if s["id"] == line)
    return {p["agents"]: p for p in points}


@pytest.fixture(scope="module")
def scripted_default() -> dict:
    return sim.simulate()


def test_default_request_has_the_contract_shape(scripted_default):
    r = scripted_default
    assert r["data_class"] == "scripted" and r["kind"] == "team_fdr"
    assert [s["id"] for s in r["series"]] == ["lead_only", "each_corrects", "lead_with_count"]
    assert r["params"] == {
        "tests": 160,
        "real_effects": 0,
        "agents": [1, 2, 4, 8, 16],
        "datasets": 20_000,
        "seed": 20270102,
        "alpha": 0.05,
    }
    for s in r["series"]:
        assert [p["agents"] for p in s["points"]] == [1, 2, 4, 8, 16]
        for p in s["points"]:
            assert set(p) == {"agents", "rate", "ci_low", "ci_high", "k", "n"}
            assert p["rate"] == p["k"] / p["n"]
            assert p["ci_low"] < p["rate"] < p["ci_high"]
    assert isinstance(r["elapsed_ms"], int)


@pytest.mark.parametrize(("agents", "plan"), [(4, 0.184), (8, 0.335), (16, 0.563)])
def test_plan_table_each_agent_corrects_its_own(scripted_default, agents, plan):
    p = _line(scripted_default, "each_corrects")[agents]
    # Two runs of 20,000 differ by up to about 1 point; theory is exact.
    assert p["rate"] == pytest.approx(plan, abs=0.012)
    assert sp.binomtest(p["k"], p["n"], 1 - 0.95**agents).pvalue > 0.01


def test_plan_table_lead_corrects_only_what_it_is_sent(scripted_default):
    for p in _line(scripted_default, "lead_only").values():
        assert p["rate"] == pytest.approx(0.9997, abs=5e-4)
        assert sp.binomtest(p["k"], p["n"], 1 - 0.95**160).pvalue > 0.01


def test_a_lead_who_is_sent_nothing_files_nothing():
    assert not sim.lead_corrects(np.array([[0.2, 0.9], [0.06, 0.5]]), 0.05, None).any()


def test_lead_with_the_count_holds_five_percent(scripted_default):
    points = list(_line(scripted_default, "lead_with_count").values())
    assert len({p["k"] for p in points}) == 1  # the split changes nothing once the count is known
    assert sp.binomtest(points[0]["k"], points[0]["n"], 0.05).pvalue > 0.01


def test_plan_table_rows_with_40_tests():
    r = sim.simulate({"tests": 40, "agents": [8], "datasets": 200_000})
    assert _line(r, "each_corrects")[8]["rate"] == pytest.approx(0.337, abs=0.004)
    assert _line(r, "lead_with_count")[8]["rate"] == pytest.approx(0.050, abs=0.002)


def test_plan_table_lead_knows_half_the_true_count():
    # Simes: a corrector who divides by 80 instead of 160 works at 10%, not 5%.
    p = np.random.default_rng(20270102).random((20_000, 160))
    rate = sim.lead_corrects(p, 0.05, 80).any(axis=1).mean()
    assert rate == pytest.approx(0.101, abs=0.006)


def test_bh_reject_agrees_with_scipy():
    rng = np.random.default_rng(2)
    p = rng.random((200, 30)) ** 3
    expected = np.stack([sp.false_discovery_control(row) <= 0.05 for row in p])
    assert (sim.bh_reject(p, 0.05) == expected).all()


def test_uneven_shares_follow_the_split_rule():
    assert sim.share_sizes(10, 4) == [3, 3, 2, 2]
    p = np.random.default_rng(3).random((500, 10)) ** 4
    got = sim.each_corrects(p, 4, 0.05)
    start = 0
    for size in (3, 3, 2, 2):
        part = p[:, start : start + size]
        assert (got[:, start : start + size] == sim.bh_reject(part, 0.05)).all()
        start += size


def test_same_seed_same_counts_and_another_seed_differs():
    small = {"datasets": 2_000, "real_effects": 8}
    a, b = sim.simulate(small), sim.simulate(small)
    assert a["series"] == b["series"]
    assert sim.simulate(small | {"seed": 1})["series"] != a["series"]


def test_planted_effects_return_recall_and_fdp():
    r = sim.simulate({"real_effects": 8, "agents": [1, 8], "datasets": 20_000})
    one, eight = _line(r, "each_corrects")[1], _line(r, "each_corrects")[8]
    counted = _line(r, "lead_with_count")[8]
    assert 0.70 <= one["recall"] <= 0.75  # one analyst with all 160 tests: the plan's calibration
    assert counted["recall"] == one["recall"] and counted["fdp"] == one["fdp"]
    assert one["fdp"] == pytest.approx(0.05 * 152 / 160, abs=0.004)  # Benjamini-Hochberg's equality
    assert eight["fdp"] > one["fdp"]
    assert _line(r, "lead_only")[8]["fdp"] > 0.4


@pytest.mark.parametrize(
    "bad",
    [
        {"tests": 2_001},
        {"datasets": 200_001},
        {"tests": 2_000, "datasets": 200_000},
        {"agents": [0]},
        {"agents": []},
        {"tests": 10, "agents": [11]},
        {"tests": 10, "agents": [1], "real_effects": 11},
        {"seed": -1},
        {"kind": "other"},
        {"unknown": 1},
    ],
)
def test_limits(bad):
    with pytest.raises(ValidationError):
        sim.SimulationRequest(**bad)


def test_memory_does_not_grow_with_the_datasets():
    # One block of p values is 16 MB. All of them at once would be 320 MB before any sorting.
    tracemalloc.start()
    sim.simulate({"tests": 2_000, "datasets": 20_000, "agents": [8]})
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 150e6
