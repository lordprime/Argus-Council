"""Correlations against scipy, against published numbers and against data made to have a known one.
Everything drawn here is scripted by the test."""

from __future__ import annotations

import numpy as np
import pytest
from scipy import stats as sp

from argus.research import corr, stats

FAST = {"resamples": 400, "seed": 5}

# Acidity and carbon dioxide in eight patients (J. M. Bland and D. G. Altman, BMJ 310 (1995), 446), the
# example data of the R package rmcorr, whose documentation gives r = -0.5067697 on 38 degrees of freedom.
BLAND = {
    1: "6.68 3.97 6.53 4.12 6.43 4.09 6.33 3.97",
    2: "6.85 5.27 7.06 5.37 7.13 5.41 7.17 5.44",
    3: "7.40 5.67 7.42 3.64 7.41 4.32 7.37 4.73 7.34 4.96 7.35 5.04 7.28 5.22 7.30 4.82 7.34 5.07",
    4: "7.36 5.67 7.33 5.10 7.29 5.53 7.30 4.75 7.35 5.51",
    5: "7.35 4.28 7.30 4.44 7.30 4.32 7.37 3.23 7.27 4.46 7.28 4.72 7.32 4.75 7.32 4.99",
    6: "7.38 4.78 7.30 4.73 7.29 5.12 7.33 4.93 7.31 5.03 7.33 4.93",
    7: "6.86 6.85 6.94 6.44 6.92 6.52",
    8: "7.19 5.28 7.29 4.56 7.21 4.34 7.25 4.32 7.20 4.41 7.19 3.69 6.77 6.09 6.82 5.58",
}


def one(x, y, method="pearson", **kw):
    return corr.between(np.column_stack([x, y]), [(0, 1)], method, **{**FAST, **kw})[0]


# ------------------------------------------------------------ the point estimates
def test_pearson_and_spearman_agree_with_scipy():
    rng = np.random.default_rng(1)
    x = rng.normal(size=60)
    y = 0.5 * x + rng.normal(size=60)
    assert one(x, y).r == pytest.approx(sp.pearsonr(x, y).statistic, abs=1e-12)
    assert one(x, y, "spearman").r == pytest.approx(sp.spearmanr(x, y).statistic, abs=1e-12)
    tied = np.round(x)  # ties get their average rank
    assert one(tied, y, "spearman").r == pytest.approx(sp.spearmanr(tied, y).statistic, abs=1e-12)
    assert corr.ranks(tied).tolist() == sp.rankdata(tied).tolist()


def test_point_biserial_agrees_with_scipy_and_is_named():
    rng = np.random.default_rng(2)
    x = (rng.random(80) < 0.4).astype(float)
    y = x + rng.normal(size=80)
    assert one(x, y).r == pytest.approx(sp.pointbiserialr(x, y).statistic, abs=1e-12)
    assert corr.name_of(x, y, "pearson") == corr.name_of(y, x, "pearson") == "point_biserial"


def test_phi_is_the_phi_of_the_contingency_table():
    rng = np.random.default_rng(3)
    x = (rng.random(90) < 0.5).astype(float)
    y = np.where(rng.random(90) < 0.7, x, 1 - x)
    table = np.histogram2d(x, y, bins=2)[0]
    phi = np.sqrt(sp.chi2_contingency(table, correction=False).statistic / 90)
    assert one(x, y).r == pytest.approx(phi, abs=1e-12)
    assert corr.name_of(x, y, "pearson") == "phi"
    assert one(x, y, "spearman").r == pytest.approx(one(x, y).r, abs=1e-12)  # why there is one row


def test_repeated_measures_correlation_gives_the_published_number():
    rows = [(k, *pair) for k, text in BLAND.items() for pair in np.reshape(text.split(), (-1, 2))]
    values = np.array([[float(a), float(b)] for _, a, b in rows])
    r = corr.within(values, [k for k, _, _ in rows], [(0, 1)], resamples=2000, seed=1)[0]
    assert r.r == pytest.approx(-0.5067697, abs=1e-7)
    assert (r.n, r.rows, r.df) == (8, 47, 38)
    assert r.p < 0.01  # published, from the t distribution: 0.0008471


def test_repeated_measures_correlation_is_the_one_of_an_analysis_of_covariance():
    """Its definition: fit y on x with an intercept for every item; r is the sign of the slope times the
    root of the share of the residual sum of squares that x takes away."""
    rng = np.random.default_rng(4)
    unit = np.repeat(np.arange(12), 5)[:-3]  # the last item has fewer trials
    x = rng.normal(size=len(unit)) + unit
    y = -0.4 * x + 3 * unit + rng.normal(size=len(unit))
    own = np.eye(12)[unit]
    rest = np.linalg.lstsq(own, y, rcond=None)[1][0]
    fit, left, *_ = np.linalg.lstsq(np.column_stack([own, x]), y, rcond=None)
    expected = np.sign(fit[-1]) * np.sqrt((rest - left[0]) / rest)
    r = corr.within(np.column_stack([x, y]), unit, [(0, 1)], **FAST)[0]
    assert r.r == pytest.approx(expected, abs=1e-12)
    assert r.df == len(unit) - 12 - 1
    # Between items the two go up together; within an item they do not.
    assert one(x, y).r > 0 > r.r


# ------------------------------------------------------------ intervals and tests on known data
def test_the_interval_covers_a_known_correlation_about_95_times_in_100():
    rng, rho, runs = np.random.default_rng(10), 0.5, 300
    inside = 0
    for i in range(runs):
        x = rng.normal(size=80)
        y = rho * x + np.sqrt(1 - rho**2) * rng.normal(size=80)
        e = one(x, y, resamples=400, seed=i)
        inside += e.low <= rho <= e.high
    assert 0.90 <= inside / runs <= 0.98


def test_the_interval_of_a_within_item_correlation_covers_it():
    rng, runs = np.random.default_rng(11), 200
    inside = 0
    unit = np.repeat(np.arange(50), 4)
    for i in range(runs):
        x = rng.normal(size=200)
        y = 0.6 * x + 0.8 * rng.normal(size=200) + 5 * unit
        e = corr.within(np.column_stack([x, y]), unit, [(0, 1)], resamples=400, seed=i)[0]
        inside += e.low <= 0.6 <= e.high
    assert 0.88 <= inside / runs <= 0.985


@pytest.mark.parametrize("kind", ["pearson", "spearman", "binary", "within"])
def test_the_test_rejects_true_nulls_at_its_level(kind):
    rng, runs = np.random.default_rng(12), 400
    unit = np.repeat(np.arange(15), 3)
    hits = 0
    for i in range(runs):
        x, y = rng.exponential(size=45), rng.normal(size=45)
        if kind == "binary":
            x, y = (x > 0.7).astype(float), (y > 0.3).astype(float)
        if kind == "within":
            e = corr.within(np.column_stack([x + unit, y + unit]), unit, [(0, 1)], resamples=199, seed=i)[0]
        else:
            e = one(x, y, "spearman" if kind == "spearman" else "pearson", resamples=199, seed=i)
        hits += e.p <= 0.05
    # Two yes-or-no measures have few possible tables, so their test may reject less often, never more.
    assert (0.0 if kind == "binary" else 0.025) <= hits / runs <= 0.08


def test_the_p_value_is_the_permutation_p_value():
    rng = np.random.default_rng(13)
    x = rng.normal(size=30)
    y = 0.4 * x + rng.normal(size=30)
    ref = sp.permutation_test(
        (y,), lambda v: sp.pearsonr(x, v).statistic, permutation_type="pairings", n_resamples=4_000, rng=1
    )
    e = one(x, y, resamples=20_000)
    assert e.p == pytest.approx(ref.pvalue, abs=0.01)
    assert e.p == pytest.approx(sp.pearsonr(x, y).pvalue, abs=0.01)
    strong = one(x, x + 1e-3 * y, resamples=500)
    assert strong.p == 1 / 501  # never 0


def test_the_interval_is_the_percentile_bootstrap_and_ranks_again():
    """Each draw worked out one at a time with scipy."""
    rng = np.random.default_rng(14)
    x = np.round(rng.normal(size=25), 1)
    y = np.round(x + rng.normal(size=25), 1)
    idx = np.random.default_rng(9).integers(0, 25, size=(300, 25))
    for method, ref in (("pearson", sp.pearsonr), ("spearman", sp.spearmanr)):
        draws = [ref(x[i], y[i]).statistic for i in idx]
        e = one(x, y, method, resamples=300, seed=9)
        assert (e.low, e.high) == pytest.approx(tuple(np.quantile(draws, [0.025, 0.975])), abs=1e-12)


def test_resamples_with_a_constant_side_are_dropped_and_counted():
    x = np.array([1.0] + [0.0] * 11)  # one resample in three does not draw the first point
    y = np.arange(12.0)
    e = one(x, y, resamples=1000)
    assert 250 < e.dropped < 450
    assert e.low is not None


def test_a_perfect_correlation_has_no_interval():
    x = np.arange(10.0)
    e = one(x, 2 * x)
    assert (e.r, e.low, e.high) == (1.0, None, None)


# ------------------------------------------------------------ all pairs together
def test_pairs_worked_out_together_are_the_same_as_one_by_one():
    rng = np.random.default_rng(15)
    table = rng.normal(size=(40, 5))
    table[:, 1] = np.round(table[:, 1])
    table[:, 2] = table[:, 2] > 0
    table[rng.random(40) < 0.3, 3] = np.nan  # its pairs rest on fewer points
    pairs = [(i, j) for i in range(5) for j in range(i + 1, 5)]
    unit = np.repeat(np.arange(10), 4)
    for method in ("pearson", "spearman"):
        together = corr.between(table, pairs, method, **FAST)
        for pair, e in zip(pairs, together, strict=True):
            alone = corr.between(table[:, pair], [(0, 1)], method, **FAST)[0]
            _same(alone, e)
            assert e.n == (~np.isnan(table[:, pair]).any(axis=1)).sum()
    for pair, e in zip(pairs, corr.within(table, unit, pairs, **FAST), strict=True):
        _same(corr.within(table[:, pair], unit, [(0, 1)], **FAST)[0], e)


def _same(a, b):
    assert (a.r, a.low, a.high) == pytest.approx((b.r, b.low, b.high), abs=1e-12)
    assert (a.p, a.n, a.dropped, a.df) == (b.p, b.n, b.dropped, b.df)


def test_the_size_of_a_block_changes_nothing(monkeypatch):
    rng = np.random.default_rng(16)
    table, unit = rng.normal(size=(30, 3)), np.repeat(np.arange(10), 3)
    pairs = [(0, 1), (0, 2)]
    whole = corr.between(table, pairs, "spearman", **FAST), corr.within(table, unit, pairs, **FAST)
    monkeypatch.setattr(corr, "BLOCK", 700)
    small = corr.between(table, pairs, "spearman", **FAST), corr.within(table, unit, pairs, **FAST)
    for a, b in zip([*whole[0], *whole[1]], [*small[0], *small[1]], strict=True):
        _same(a, b)


# ------------------------------------------------------------ corrections and refusals
def test_corrections_over_a_family():
    ps = [0.01, 0.04, 0.03, 0.005]
    assert stats.holm(ps) == pytest.approx([0.03, 0.06, 0.06, 0.02])
    assert stats.benjamini_hochberg(ps) == pytest.approx(sp.false_discovery_control(ps, method="bh"))


def test_refusals_say_why():
    up, flat, none = np.arange(10.0), np.ones(10), np.full(10, np.nan)
    names = ("Cost", "Success")
    assert corr.why_not(up, up[::-1], names, "items") is None
    assert corr.why_not(up, flat, names, "items") == (
        "Success is the same for all 10 items, so there is nothing to correlate."
    )
    assert corr.why_not(none, up, names, "items") == "Cost has no value here."
    few = np.where(up < 7, up, np.nan)
    assert corr.why_not(few, up, names, "items") == "Only 7 items have both values; at least 8 are needed."
    assert corr.why_not(np.where(up < 1, up, np.nan), up, names, "datasets") == (
        "Only 1 dataset has both values; at least 8 are needed."
    )
    unit = np.repeat(np.arange(5), 2)
    assert "Only 5 items have two or more trials" in corr.why_not(up, up, names, "items", unit)
    x, unit = np.arange(20.0), np.repeat(np.arange(10), 2)
    by_item = np.repeat(np.arange(10.0) / 3, 2)
    assert corr.why_not(x, by_item, names, "items", unit) == (
        "Success does not vary among the trials of any of the 10 items."
    )
    # What is refused has no number either.
    assert corr.between(np.column_stack([up, flat]), [(0, 1)], **FAST) == [None]
    assert corr.between(np.column_stack([few, up]), [(0, 1)], **FAST) == [None]
    assert corr.within(np.column_stack([x, by_item]), unit, [(0, 1)], **FAST) == [None]


def test_the_same_average_added_up_in_two_orders_is_one_value():
    a, b = (0.1 + 0.2 + 0.3) / 3, (0.3 + 0.2 + 0.1) / 3
    assert a != b
    x, y = corr.tidy([a, b])
    assert x == y


# ------------------------------------------------------------ do groups differ?
def test_between_groups_is_the_permutation_form_of_the_analysis_of_variance():
    rng = np.random.default_rng(18)
    groups = np.repeat(["a", "b", "c"], [20, 30, 25])
    x = rng.normal(size=75) + 0.45 * (groups == "b")
    r = stats.between_groups(x, groups, ["one"] * 75, n=10_000, seed=1)
    parts = [x[groups == g] for g in "abc"]
    assert r.p == pytest.approx(sp.f_oneway(*parts).pvalue, abs=0.02)
    means = np.array([p.mean() for p in parts])
    sizes = np.array([20, 30, 25])
    assert r.statistic == pytest.approx((sizes * (means - x.mean()) ** 2).sum())
    assert r.sd == pytest.approx(np.sqrt((sizes * (means - x.mean()) ** 2).sum() / 75))


def test_a_difference_between_worlds_is_not_one_between_datasets():
    rng = np.random.default_rng(19)
    worlds = np.repeat(["w1", "w2"], 60)
    groups = np.tile(np.repeat(["a", "b"], 30), 2)
    groups = np.char.add(worlds, groups)
    x = rng.normal(size=120) + 2.0 * (worlds == "w2")
    assert stats.between_groups(x, groups, ["one"] * 120, n=2000).p < 0.01
    assert stats.between_groups(x, groups, worlds, n=2000).p > 0.05
    # Nothing to shuffle: every world has one dataset.
    assert stats.between_groups(x, worlds, worlds, n=2000).p is None
