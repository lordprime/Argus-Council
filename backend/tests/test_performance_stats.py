"""The formulas behind performance records, against hand-worked and published values."""

import math

import pytest

from argus.evaluation import stats
from argus.evaluation.stats import Comparison


def close(a, b, tol=1e-4):
    return a == pytest.approx(b, abs=tol)


# ---------------------------------------------------------------- proportions
def test_wilson_interval_matches_newcombe_1998_examples():
    # R. G. Newcombe, Statistics in Medicine 17 (1998), table I: 81/263 and 15/148.
    lo, hi = stats.wilson_interval(81, 263)
    assert close(lo, 0.2553) and close(hi, 0.3662)
    lo, hi = stats.wilson_interval(15, 148)
    assert close(lo, 0.0624) and close(hi, 0.1605)
    # The interval stays inside [0, 1] at the edges, unlike the Wald interval.
    lo, hi = stats.wilson_interval(0, 10)
    assert lo == 0 and 0 < hi < 0.31
    lo, hi = stats.wilson_interval(10, 10)
    assert hi == pytest.approx(1.0) and 0.69 < lo < 1
    assert stats.wilson_interval(0, 0) is None


def test_newcombe_difference_interval_matches_published_example():
    # Newcombe (1998), the companion paper on differences: 56/70 - 48/80, method 10.
    lo, hi = stats.newcombe_diff_interval(56, 70, 48, 80)
    assert close(lo, 0.0524) and close(hi, 0.3339)
    assert stats.newcombe_diff_interval(1, 0, 1, 2) is None


def test_two_proportion_test():
    assert stats.two_proportion_p(5, 10, 5, 10) == 1.0
    assert stats.two_proportion_p(0, 0, 1, 2) == 1.0
    # 90/100 against 50/100: z = 0.4 / sqrt(0.7 * 0.3 * 0.02) = 6.17
    assert stats.two_proportion_p(90, 100, 50, 100) < 1e-8


def test_beta_shrinkage_and_prior_fit():
    # Jeffreys: two out of two does not outrank 95 out of 100.
    assert stats.beta_shrink(2, 2) == pytest.approx(2.5 / 3)
    assert stats.beta_shrink(2, 2) < stats.beta_shrink(95, 100)
    # A fitted prior has the groups' mean rate, and pulls a tiny group to it.
    prior = stats.fit_beta_prior([(2, 10), (5, 10), (8, 10), (5, 10)])
    a, b = prior
    assert a / (a + b) == pytest.approx(0.5)
    assert stats.beta_shrink(1, 1, prior) < 0.75
    # Too few groups, or no spread, gives no prior.
    assert stats.fit_beta_prior([(2, 10), (5, 10)]) is None
    assert stats.fit_beta_prior([(5, 10), (5, 10), (5, 10)]) is None
    assert stats.fit_beta_prior([(1, 2), (2, 3), (0, 4)]) is None  # below min_n


# ---------------------------------------------------------------- means and tests
def test_mean_se_plain_and_clustered():
    m, se = stats.mean_se([1, 1, 0, 0])
    assert m == 0.5 and se == pytest.approx(math.sqrt(1 / 12))
    # Miller 2024, eq. 4: values that move together within a run widen the error bar.
    m, se = stats.mean_se([1, 1, 0, 0], ["a", "a", "b", "b"])
    assert se == pytest.approx(math.sqrt(1 / 12 + 1 / 16))
    # Values that cancel within a run narrow it.
    _, narrow = stats.mean_se([1, 0, 1, 0], ["a", "a", "b", "b"])
    assert narrow < math.sqrt(1 / 12)
    assert stats.mean_se([]) is None
    assert stats.mean_se([3.0]) == (3.0, 0.0)


def test_mann_whitney_u():
    t = stats.mann_whitney_u([1, 2, 3], [4, 5, 6])
    assert t.u == 0 and t.rank_biserial == -1
    t = stats.mann_whitney_u([4, 5, 6], [1, 2, 3])
    assert t.u == 9 and t.rank_biserial == 1
    # A tie counts half: of the four pairs only (2, 2) is not a loss for the first sample.
    t = stats.mann_whitney_u([1, 2], [2, 3])
    assert t.u == pytest.approx(0.5)
    # Same values: no evidence either way.
    t = stats.mann_whitney_u([5, 5, 5], [5, 5])
    assert t.p == 1.0 and t.rank_biserial == 0
    # Larger samples clearly shifted are significant.
    t = stats.mann_whitney_u(list(range(20, 40)), list(range(0, 20)))
    assert t.p < 1e-6 and t.z > 0
    assert stats.mann_whitney_u([], [1]) is None


def test_holm_adjustment():
    assert stats.holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    assert stats.holm([0.9]) == [0.9]
    assert stats.holm([]) == []


# ---------------------------------------------------------------- calibration
def test_brier_log_loss_overconfidence():
    pairs = [(0.8, 1), (0.6, 0)]
    assert stats.brier(pairs) == pytest.approx(0.2)
    assert stats.log_loss(pairs) == pytest.approx(-(math.log(0.8) + math.log(0.4)) / 2)
    # p of 1 on a miss is clipped, not infinite.
    assert stats.log_loss([(1.0, 0)]) == pytest.approx(-math.log(0.01))
    assert stats.overconfidence(pairs) == pytest.approx(0.7 - 0.5)
    assert stats.brier([]) is None and stats.log_loss([]) is None and stats.overconfidence([]) is None


def test_ece_and_ace():
    pairs = [(0.95, 1), (0.95, 1), (0.15, 0), (0.15, 1)]
    # bin 9: |1 - 0.95| * 2/4; bin 1: |0.5 - 0.15| * 2/4
    assert stats.ece(pairs) == pytest.approx(0.025 + 0.175)
    assert stats.ece([(1.0, 1)]) == pytest.approx(0.0)  # 1.0 falls in the last bin
    assert stats.ace(pairs) is None  # fewer than 10 pairs
    perfect = [(0.5, i % 2) for i in range(20)]
    assert stats.ace(perfect) == pytest.approx(0.0)
    assert stats.ece(perfect) == pytest.approx(0.0)


def test_reliability_bins():
    bins = stats.reliability_bins([(0.95, 1), (0.91, 1), (0.15, 0), (0.15, 1)])
    assert [(b["lo"], b["hi"], b["n"]) for b in bins] == [(0.1, 0.2, 2), (0.9, 1.0, 2)]
    assert bins[0]["mean_p"] == pytest.approx(0.15) and bins[0]["mean_y"] == pytest.approx(0.5)
    assert bins[1]["mean_p"] == pytest.approx(0.93) and bins[1]["mean_y"] == pytest.approx(1.0)
    assert stats.reliability_bins([]) == []
    junk = [(1.5, 1), (-0.1, 0), (math.nan, 1), (math.inf, 0), ("x", 1), (0.5,), None, (0.5, math.nan)]
    assert stats.reliability_bins(junk) == []
    assert stats.ece(junk) is None
    one = stats.reliability_bins([(0.42, 1), (0.45, 0), (0.49, 1)])
    assert len(one) == 1 and one[0]["n"] == 3 and one[0]["mean_y"] == pytest.approx(2 / 3)
    last = stats.reliability_bins([(1.0, 1), (0.0, 0)])
    assert [(b["lo"], b["n"]) for b in last] == [(0.0, 1), (0.9, 1)]
    assert len(stats.reliability_bins([(0.6, 1)], bins=5)) == 1
    assert stats.reliability_bins([(0.6, 1)], bins=5)[0]["lo"] == pytest.approx(0.6)


def test_auroc():
    pairs = [(0.9, 1), (0.8, 1), (0.3, 0), (0.85, 0)]
    assert stats.auroc(pairs) == pytest.approx(0.75)
    assert stats.auroc([(0.5, 1), (0.5, 0)]) == pytest.approx(0.5)
    assert stats.auroc([(0.9, 1)]) is None


# ---------------------------------------------------------------- Bradley-Terry
def test_bradley_terry_recovers_a_three_to_one_record():
    games = [Comparison("a", "b", 1)] * 3 + [Comparison("a", "b", 0)]
    # Without a prior (alpha 1, beta 0) the fit is the MLE: lambda_a / lambda_b = 3.
    r = stats.bradley_terry(games, prior=(1.0, 0.0))
    assert r["a"] - r["b"] == pytest.approx(400 * math.log10(3), abs=1e-3)
    assert (r["a"] + r["b"]) / 2 == pytest.approx(1000)
    # The weak prior pulls the gap in a little, never past even.
    shrunk = stats.bradley_terry(games)
    assert 0 < shrunk["a"] - shrunk["b"] < r["a"] - r["b"]


def test_bradley_terry_prior_keeps_unbeaten_finite_and_orders_transitively():
    unbeaten = stats.bradley_terry([Comparison("a", "b", 1)] * 5)
    assert math.isfinite(unbeaten["a"]) and unbeaten["a"] > unbeaten["b"]
    games = (
        [Comparison("a", "b", 1)] * 4
        + [Comparison("b", "c", 1)] * 4
        + [Comparison("a", "c", 1)] * 4
        + [Comparison("a", "b", 0.5)]
    )
    r = stats.bradley_terry(games)
    assert r["a"] > r["b"] > r["c"]
    assert stats.bradley_terry([]) == {}
    assert stats.bradley_terry([Comparison("a", "a", 1)]) == {}


def test_bootstrap_is_deterministic_and_resamples_runs():
    games = [Comparison("a", "b", 1 if i % 4 else 0, cluster=f"run{i // 2}") for i in range(24)] + [
        Comparison("b", "c", 1, cluster=f"run{i}") for i in range(6)
    ]
    first = stats.bootstrap_bradley_terry(games, n_boot=50, seed=7)
    again = stats.bootstrap_bradley_terry(games, n_boot=50, seed=7)
    assert first == again
    assert stats.bootstrap_bradley_terry(games, n_boot=50, seed=8) != first
    assert set(first) == {"a", "b", "c"}
    assert all(lo <= hi for lo, hi in first.values())
    assert first["a"][1] > first["c"][1]
    assert stats.bootstrap_bradley_terry([], n_boot=10) == {}


def test_percentile_and_approx_rank():
    assert stats.percentile([1, 2, 3, 4], 0.5) == pytest.approx(2.5)
    assert stats.percentile([1, 2, 3, 4], 0) == 1 and stats.percentile([1, 2, 3, 4], 1) == 4
    ranks = stats.approx_rank({"a": (10, 20), "b": (0, 5), "c": (4, 12)})
    assert ranks == {"a": 1, "b": 2, "c": 1}
