"""The Lab's estimators against scipy, published examples and the plan's section 6."""

from __future__ import annotations

import math

import numpy as np
import pytest
from scipy import stats as sp

from argus.research import stats as st

TOL = 1e-6


# ------------------------------------------------------------ agreement with scipy and published data
@pytest.mark.parametrize(("b", "c"), [(0, 0), (1, 0), (12, 3), (3, 12), (7, 7), (25, 11)])
def test_mcnemar_exact_agrees_with_the_binomial_test(b, c):
    if b + c:
        assert st.mcnemar_exact(b, c, "one") == pytest.approx(
            sp.binomtest(b, b + c, 0.5, alternative="greater").pvalue, abs=TOL
        )
        assert st.mcnemar_exact(b, c, "two") == pytest.approx(sp.binomtest(b, b + c, 0.5).pvalue, abs=TOL)
    else:
        assert st.mcnemar_exact(0, 0, "one") == st.mcnemar_exact(0, 0, "two") == 1.0


def test_paired_permutation_agrees_with_scipy_when_exact():
    # Darwin's Zea mays pairs (Fisher, The Design of Experiments, 1935, section 21): the exact
    # two-sided permutation p is 1726 / 32768.
    diffs = [49, -67, 8, 16, 6, 23, 28, 41, 14, 29, 56, 24, 75, 60, -48]
    ours = st.paired_permutation(diffs, None, n=2**15, seed=1, sided="two")
    assert ours.exact
    assert ours.p == pytest.approx(1726 / 32768, abs=TOL)
    ref = sp.permutation_test(
        (np.array(diffs, float),),
        lambda x, axis: x.mean(axis=axis),
        permutation_type="samples",
        n_resamples=np.inf,
        alternative="greater",
        vectorized=True,
    )
    assert st.paired_permutation(diffs, None, n=2**15, seed=1, sided="one").p == pytest.approx(
        ref.pvalue, abs=TOL
    )


def test_paired_permutation_is_mcnemar_on_binary_pairs():
    diffs = [1] * 9 + [-1] * 3
    assert st.paired_permutation(diffs, None, n=2**12, seed=1, sided="one").p == pytest.approx(
        st.mcnemar_exact(9, 3, "one"), abs=TOL
    )


def test_paired_permutation_monte_carlo_is_seeded_and_close():
    rng = np.random.default_rng(5)
    diffs = rng.normal(0.25, 1, 60)
    strata = ["a", "b", "c"] * 20
    one = st.paired_permutation(diffs, strata, seed=9, sided="two")
    assert one == st.paired_permutation(diffs, strata, seed=9, sided="two")
    assert not one.exact
    assert set(one.by_stratum) == {"a", "b", "c"}
    assert one.p == pytest.approx(sp.ttest_1samp(diffs, 0).pvalue, abs=0.015)


def test_paired_permutation_strata_weights():
    # Nine units of an easy stratum and three of a hard one: weighted alike, the strata count equally.
    diffs, strata = [1.0] * 9 + [0.0] * 3, ["easy"] * 9 + ["hard"] * 3
    assert st.paired_permutation(diffs, strata, seed=1).estimate == pytest.approx(0.75)
    assert st.paired_permutation(diffs, strata, seed=1, weights="strata").estimate == pytest.approx(0.5)


def test_unit_bootstrap_agrees_with_scipy():
    x = np.random.default_rng(3).gamma(2.0, 1.0, 80)  # not discrete: the resampling path
    ref = sp.bootstrap((x,), np.mean, n_resamples=20_000, method="percentile", rng=np.random.default_rng(4))
    est = st.unit_bootstrap(x, n=20_000, seed=4)
    assert est.estimate == pytest.approx(x.mean(), abs=TOL)
    assert est.low == pytest.approx(ref.confidence_interval.low, abs=0.02)
    assert est.high == pytest.approx(ref.confidence_interval.high, abs=0.02)


def test_unit_bootstrap_of_few_values_is_the_same_distribution():
    # Counting how often each distinct value is drawn is the bootstrap of the mean, only faster.
    x = np.array([1.0] * 20 + [-1.0] * 8 + [0.0] * 72)
    fast = st.unit_bootstrap(x, n=40_000, seed=1)
    slow = st.unit_bootstrap(x, n=40_000, seed=2, statistic=lambda a: a.mean(axis=1))
    assert (fast.low, fast.high) == pytest.approx((slow.low, slow.high), abs=0.0101)
    se = x.std() / 10
    assert (fast.low, fast.high) == pytest.approx((0.12 - 1.96 * se, 0.12 + 1.96 * se), abs=0.012)


def test_tost_agrees_with_two_t_tests():
    x = np.random.default_rng(8).normal(0.01, 0.1, 50)
    r = st.tost_paired(x, margin=0.05, alpha=0.05)
    assert r.p_low == pytest.approx(sp.ttest_1samp(x, -0.05, alternative="greater").pvalue, abs=TOL)
    assert r.p_high == pytest.approx(sp.ttest_1samp(x, 0.05, alternative="less").pvalue, abs=TOL)
    assert r.p == max(r.p_low, r.p_high)
    ci = sp.ttest_1samp(x, 0).confidence_interval(0.90)
    assert (r.low, r.high) == pytest.approx((ci.low, ci.high), abs=TOL)
    # The two ways of saying it agree: equivalent exactly when the 90% interval is inside the margin.
    assert (r.p < 0.05) == (-0.05 < r.low and r.high < 0.05)


def test_benjamini_hochberg_agrees_with_scipy_and_the_1995_example():
    # Benjamini and Hochberg (1995), section 3.2: 15 tests, four rejected at 0.05.
    p = [0.0001, 0.0004, 0.0019, 0.0095, 0.0201, 0.0278, 0.0298, 0.0344, 0.0459, 0.3240, 0.4262]
    p += [0.5719, 0.6528, 0.7590, 1.0]
    q = st.benjamini_hochberg(p)
    assert q == pytest.approx(sp.false_discovery_control(p, method="bh"), abs=TOL)
    assert sum(v <= 0.05 for v in q) == 4
    assert st.benjamini_hochberg([]) == []


def test_reused_estimators_are_the_ones_performance_records_use():
    from argus.evaluation import stats as base

    assert st.wilson_interval is base.wilson_interval
    assert st.holm is base.holm


# ------------------------------------------------------------ net value and the noise floor
def test_net_value_sign():
    # 100 tasks: the placebo solves 80; 8 of the 20 failures are repaired (40%), 20 of the 80
    # successes destroyed (25%). The rates differ by +0.15; the overseer does harm.
    placebo = [1] * 80 + [0] * 20
    treated = [0] * 20 + [1] * 60 + [1] * 8 + [0] * 12
    e = st.net_value(placebo, treated)
    assert e.repair_rate == pytest.approx(0.40)
    assert e.destruction_rate == pytest.approx(0.25)
    assert e.net == pytest.approx(-0.12)
    assert e.net < 0 < e.repair_rate - e.destruction_rate


def test_noise_adjusted_destruction_removes_the_floor():
    p1 = [1, 1, 1, 1, 0]
    p2 = [1, 1, 1, 0, 0]
    y = [0, 0, 1, 1, 1]
    r = st.noise_adjusted_destruction(p1, p2, y, seed=1)
    assert (r.destruction, r.floor, r.adjusted) == pytest.approx((0.4, 0.2, 0.2))
    assert (r.repair, r.repair_floor, r.repair_adjusted) == pytest.approx((0.2, 0.0, 0.2))


def test_adjusted_destruction_covers_zero_without_an_effect():
    # Scripted: two placebos and a treatment that does nothing, 80% success, tasks of unequal
    # difficulty. The 95% interval must hold zero in 95% of 1,000 repeats, within 2 points.
    rng = np.random.default_rng(20270104)
    covered = unadjusted = 0
    for i in range(1_000):
        difficulty = rng.beta(4, 1, 300)
        p1, p2, y = (rng.random((3, 300)) < difficulty).astype(int)
        r = st.noise_adjusted_destruction(p1, p2, y, n=2_000, seed=i)
        covered += r.low <= 0 <= r.high
        unadjusted += r.destruction > 0.05
    assert abs(covered / 1_000 - 0.95) <= 0.02
    assert unadjusted == 1_000  # what the documents would have reported as harm


# ------------------------------------------------------------ power, and the plan's section 6
def test_power_mcnemar_reproduces_the_plan():
    # Connor (1987), alpha 0.025 two-sided: 0.05 split over the two primary contrasts.
    assert st.power_mcnemar(491, 0.07, 0.24, 0.025) == pytest.approx(0.825, abs=5e-4)
    # The other readings of "alpha 0.025" do not give it.
    assert st.power_mcnemar(491, 0.07, 0.24, 0.025, "one") == pytest.approx(0.889, abs=5e-4)


def test_power_mcnemar_exact_agrees_with_a_simulation():
    exact = st.power_mcnemar(120, 0.15, 0.25, 0.05, "one", method="exact")
    rng = np.random.default_rng(1)
    draws = rng.multinomial(120, [0.20, 0.05, 0.75], 20_000)
    pairs, counts = np.unique(draws[:, :2], axis=0, return_counts=True)
    hits = sum(k for (b, c), k in zip(pairs, counts, strict=True) if st.mcnemar_exact(b, c, "one") <= 0.05)
    assert exact == pytest.approx(hits / 20_000, abs=0.01)
    assert exact < st.power_mcnemar(120, 0.15, 0.25, 0.05, "one")


def test_plan_table_three_seeds_are_worth_491_tasks():
    assert st.effective_units(360, 3, 0.6) == pytest.approx(490.909, abs=1e-3)
    n = st.effective_units(360, 3, 0.6)
    assert st.power_mcnemar(n, 0.07, 0.24, 0.025) == pytest.approx(0.825, abs=5e-4)


def test_plan_table_15_point_drop_on_120_pairs():
    # Same formula and alpha as the 82.5% row; it needs 25% discordant pairs, which the plan omits.
    assert st.power_mcnemar(120, 0.15, 0.25, 0.025) == pytest.approx(0.863, abs=5e-4)


def test_plan_table_power_at_d_035_on_100_pairs():
    # Paired t test at 0.05 / 3 two-sided: three contrasts.
    assert st.power_paired_t(100, 0.35, 0.05 / 3, "two") == pytest.approx(0.854, abs=5e-4)


def test_plan_table_fisher_34_against_5():
    assert st.power_fisher(60, 0.34, 0.05, 0.05 / 3) == pytest.approx(0.977, abs=5e-4)


@pytest.mark.parametrize(("n", "rate"), [(60, 0.26), (100, 0.19), (150, 0.16), (200, 0.14)])
def test_plan_table_smallest_detectable_rate(n, rate):
    assert st.smallest_detectable_rate(n, 0.05, 0.05 / 3) == pytest.approx(rate, abs=1e-9)
    assert st.power_fisher(n, rate, 0.05, 0.05 / 3) >= 0.8


def test_power_fisher_agrees_with_enumeration_by_scipy():
    n, p1, p2, alpha = 12, 0.6, 0.1, 0.05
    total = 0.0
    for a in range(n + 1):
        for b in range(n + 1):
            if sp.fisher_exact([[a, n - a], [b, n - b]], alternative="greater").pvalue <= alpha:
                total += sp.binom.pmf(a, n, p1) * sp.binom.pmf(b, n, p2)
    assert st.power_fisher(n, p1, p2, alpha) == pytest.approx(total, abs=TOL)


# ------------------------------------------------------------ inputs that would mislead
def test_bad_inputs_are_refused():
    with pytest.raises(ValueError, match="units"):
        st.noise_adjusted_destruction([1, 0], [1], [0, 1])
    with pytest.raises(ValueError, match="no units"):
        st.unit_bootstrap([])
    with pytest.raises(ValueError, match="finite"):
        st.paired_permutation([0.1, math.nan], None)
    with pytest.raises(ValueError, match="margin"):
        st.tost_paired([0.1, 0.2], margin=0.0)
    with pytest.raises(ValueError, match="discordant"):
        st.power_mcnemar(100, 0.3, 0.2, 0.05)
    with pytest.raises(ValueError, match="0 or 1"):
        st.net_value([0.5, 1], [1, 1])


# ------------------------------------------------------------ agreement between rounds
# Shrout and Fleiss, Psychological Bulletin 86 (1979), table 2: six targets, four judges.
JUDGES = [[9, 2, 5, 8], [6, 1, 3, 2], [8, 4, 6, 8], [7, 1, 2, 6], [10, 5, 6, 9], [6, 2, 4, 7]]


def test_intraclass_gives_the_example_of_shrout_and_fleiss():
    found = st.intraclass(JUDGES)
    assert [round(v, 2) for v in (found.one_way, found.absolute, found.consistency)] == [0.17, 0.29, 0.71]
    # A shift of one judge is disagreement for the absolute form and none for the other.
    moved = st.intraclass(np.add(JUDGES, [0, 0, 0, 100]))
    assert moved.consistency == pytest.approx(found.consistency) and moved.absolute < 0.01
    assert st.icc_absolute(JUDGES, 200, seed=1).icc == pytest.approx(found.absolute)


def test_icc_finds_a_known_value_and_its_interval_covers_it():
    """Scripted data: unit effects with variance 2, rounds 0.5, noise 1.5, so ICC(2,1) is 0.5."""
    rng, near, covered = np.random.default_rng(20270102), [], 0
    for seed in range(40):
        rounds = math.sqrt(0.5) * rng.standard_normal(30)
        x = (
            math.sqrt(2) * rng.standard_normal((300, 1))
            + rounds
            + math.sqrt(1.5) * rng.standard_normal((300, 30))
        )
        near.append(st.intraclass(x).absolute)
        # The interval is over units. Without round effects it has to cover the value it is for.
        y = rng.standard_normal((150, 1)) + rng.standard_normal((150, 4))
        found = st.icc_absolute(y, 500, seed)
        covered += found.low <= 0.5 <= found.high
    assert np.mean(near) == pytest.approx(0.5, abs=0.02)
    assert covered >= 34  # 95% of 40, less what chance takes


def test_icc_is_the_same_every_time_and_refuses_what_has_no_answer():
    x = np.random.default_rng(3).integers(0, 2, size=(50, 3)).astype(float)
    assert st.icc_absolute(x, 1000, 5) == st.icc_absolute(x, 1000, 5) != st.icc_absolute(x, 1000, 6)
    found = st.icc_absolute(x, 1000, 5)
    assert found.low <= found.icc <= found.high and (found.units, found.rounds) == (50, 3)
    perfect = st.icc_absolute([[0, 0]] * 11 + [[1, 1]], 1000, 1)
    assert perfect.icc == pytest.approx(1) and perfect.undefined > 0  # draws without the one that differs
    for bad, text in (
        (np.ones((12, 3)), "every value is the same"),
        (np.ones((12, 1)), "two rounds"),
        ([[1, 2]], "two units"),
        ([[1, np.nan], [2, 3]], "finite"),
    ):
        with pytest.raises(ValueError, match=text):
            st.icc_absolute(bad)
