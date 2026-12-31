"""Estimators and power functions for the Lab's results (plan, section 10: analysis defaults).

Units are independent (a dataset, a benchmark item); repeats are averaged within a unit before they
get here. Every random procedure takes its seed. Each function names its reference.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
from numpy.typing import ArrayLike, NDArray
from scipy import stats as sp

from argus.evaluation.stats import holm, wilson_interval

__all__ = [
    "Agreement",
    "Between",
    "Destruction",
    "Interval",
    "Intraclass",
    "NetValue",
    "Permutation",
    "Tost",
    "benjamini_hochberg",
    "between_groups",
    "effective_units",
    "holm",
    "icc_absolute",
    "intraclass",
    "mcnemar_exact",
    "net_value",
    "noise_adjusted_destruction",
    "paired_permutation",
    "power_fisher",
    "power_mcnemar",
    "power_paired_t",
    "smallest_detectable_rate",
    "tost_paired",
    "unit_bootstrap",
    "wilson_interval",
]

Sided = Literal["one", "two"]
# Values resampled or flipped in one block: about 32 MB, whatever the size of the input.
BLOCK = 4_000_000
# At most this many distinct values: the bootstrap of a mean counts draws instead of indexing them.
FEW_VALUES = 64


def _finite(values: ArrayLike) -> NDArray[np.float64]:
    x = np.asarray(values, dtype=np.float64)
    if x.shape[0] == 0:
        raise ValueError("no units")
    if not np.isfinite(x).all():
        raise ValueError("values must be finite: drop and count missing units first")
    return x


def _binary(*columns: ArrayLike) -> list[NDArray[np.float64]]:
    out = [_finite(c) for c in columns]
    if len({c.shape for c in out}) != 1:
        raise ValueError("every column needs the same units")
    if not all(np.isin(c, (0.0, 1.0)).all() for c in out):
        raise ValueError("outcomes must be 0 or 1")
    return out


# ---------------------------------------------------------------- tests
def mcnemar_exact(b: int, c: int, sided: Sided = "two") -> float:
    """Exact McNemar test from the discordant pairs: ``b`` favour the first arm, ``c`` the second. One
    sided asks whether ``b`` is the larger (Q. McNemar, Psychometrika 12 (1947), exact binomial form)."""
    if b < 0 or c < 0:
        raise ValueError("counts cannot be negative")
    if b + c == 0:
        return 1.0
    alternative = "greater" if sided == "one" else "two-sided"
    return float(sp.binomtest(int(b), int(b + c), 0.5, alternative=alternative).pvalue)


@dataclass(frozen=True)
class Permutation:
    estimate: float
    p: float
    exact: bool  # every sign pattern was counted
    by_stratum: dict[str, float] = field(default_factory=dict)


def paired_permutation(
    diffs: ArrayLike,
    strata: Sequence[Hashable] | None = None,
    n: int = 10_000,
    seed: int = 0,
    sided: Sided = "two",
    weights: Literal["units", "strata"] = "units",
) -> Permutation:
    """Sign-flip permutation test of a mean paired difference, signs flipped unit by unit so strata stay
    whole (E. J. G. Pitman, JRSS Supplement 4 (1937); Monte Carlo p with the +1 of B. Phipson and G. K.
    Smyth, Statistical Applications in Genetics and Molecular Biology 9 (2010)).

    Counts all ``2^units`` patterns when ``n`` allows. On differences of -1, 0 and 1 that is
    McNemar's exact test. ``weights="strata"`` gives each stratum the same weight, not each unit.
    """
    x = _finite(diffs)
    labels = [str(s) for s in strata] if strata is not None else [""] * len(x)
    if len(labels) != len(x):
        raise ValueError("every unit needs a stratum")
    names, index, sizes = np.unique(labels, return_inverse=True, return_counts=True)
    w = 1.0 / len(x) if weights == "units" else 1.0 / (len(names) * sizes[index])
    terms = x * w
    observed = float(terms.sum())
    by = {str(s): float(x[index == i].mean()) for i, s in enumerate(names)} if strata is not None else {}

    moving = terms[terms != 0]  # a zero difference is the same under both signs
    m = len(moving)
    if m == 0:
        return Permutation(observed, 1.0, True, by)
    exact = m < 63 and 2**m <= n
    total = 2**m if exact else n
    # Sums that tie with the observed one must count as ties, whatever the order they were added in.
    eps = 1e-9 * float(np.abs(moving).sum())
    rng = np.random.default_rng(seed)
    block = max(1, BLOCK // m)
    hits = 0
    for start in range(0, total, block):
        size = min(block, total - start)
        if exact:
            patterns = np.arange(start, start + size, dtype=np.int64)[:, None]
            flip = (patterns >> np.arange(m, dtype=np.int64)) & 1
        else:
            flip = rng.integers(0, 2, size=(size, m), dtype=np.int8)
        sums = (1.0 - 2.0 * flip) @ moving
        if sided == "one":
            hits += int((sums >= observed - eps).sum())
        else:
            hits += int((np.abs(sums) >= abs(observed) - eps).sum())
    p = hits / total if exact else (hits + 1) / (total + 1)
    return Permutation(observed, float(p), exact, by)


@dataclass(frozen=True)
class Between:
    statistic: float  # sum over groups of n * (mean - overall mean) ** 2
    sd: float  # the same as a standard deviation of the group means, weighted by their units
    p: float | None  # None: no block holds two groups, so there is nothing to shuffle


def between_groups(
    values: ArrayLike,
    groups: Sequence[Hashable],
    blocks: Sequence[Hashable],
    n: int = 10_000,
    seed: int = 0,
) -> Between:
    """Permutation test of the between-group sum of squares, group labels shuffled within each block
    (M. J. Anderson, Austral Ecology 26 (2001); the +1 of B. Phipson and G. K. Smyth (2010))."""
    x = _finite(values)
    _, group, sizes = np.unique([str(g) for g in groups], return_inverse=True, return_counts=True)
    names, block = np.unique([str(b) for b in blocks], return_inverse=True)
    if not len(x) == len(group) == len(block):
        raise ValueError("every unit needs a group and a block")
    centred = x - x.mean()

    def statistic(sums: NDArray[Any]) -> NDArray[Any]:
        return (sums**2 / sizes).sum(axis=-1)

    observed = float(statistic(np.bincount(group, centred, len(sizes))))
    sd = math.sqrt(observed / len(x))
    parts = [np.flatnonzero(block == i) for i in range(len(names))]
    if all(len(np.unique(group[part])) < 2 for part in parts):
        return Between(observed, sd, None)
    rng = np.random.default_rng(seed)
    sums = np.zeros((n, len(sizes)))
    for part in parts:
        member = np.eye(len(sizes))[group[part]]  # which group each place of the block belongs to
        size = max(1, BLOCK // len(part))
        for start in range(0, n, size):
            rows = min(size, n - start)
            order = rng.permuted(np.tile(np.arange(len(part)), (rows, 1)), axis=1)
            sums[start : start + rows] += centred[part][order] @ member
    eps = 1e-9 * float((centred**2).sum())
    hits = int((statistic(sums) >= observed - eps).sum())
    return Between(observed, sd, (hits + 1) / (n + 1))


@dataclass(frozen=True)
class Tost:
    estimate: float
    low: float  # the 1 - 2 alpha interval
    high: float
    p: float
    p_low: float
    p_high: float
    margin: float


def tost_paired(diffs: ArrayLike, margin: float, alpha: float = 0.05) -> Tost:
    """Two one-sided paired t tests: is the mean difference inside ``(-margin, margin)``? (D. J.
    Schuirmann, Journal of Pharmacokinetics and Biopharmaceutics 15 (1987))."""
    x = _finite(diffs)
    if margin <= 0:
        raise ValueError("the margin must be positive")
    if len(x) < 2:
        raise ValueError("two units are needed for a t test")
    mean, se, df = float(x.mean()), float(x.std(ddof=1) / math.sqrt(len(x))), len(x) - 1
    if se == 0.0:
        inside_low, inside_high = mean > -margin, mean < margin
        p_low, p_high = float(not inside_low), float(not inside_high)
        return Tost(mean, mean, mean, max(p_low, p_high), p_low, p_high, margin)
    p_low = float(sp.t.sf((mean + margin) / se, df))
    p_high = float(sp.t.cdf((mean - margin) / se, df))
    half = float(sp.t.isf(alpha, df)) * se
    return Tost(mean, mean - half, mean + half, max(p_low, p_high), p_low, p_high, margin)


def benjamini_hochberg(pvalues: Sequence[float]) -> list[float]:
    """Benjamini-Hochberg adjusted p-values, in the input order (Y. Benjamini and Y. Hochberg, JRSS B 57
    (1995))."""
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: pvalues[i], reverse=True)
    out = [1.0] * m
    running = 1.0
    for position, i in enumerate(order):
        running = min(running, pvalues[i] * m / (m - position))
        out[i] = running
    return out


# ---------------------------------------------------------------- intervals
@dataclass(frozen=True)
class Interval:
    estimate: float
    low: float
    high: float
    level: float
    n: int  # units


def unit_bootstrap(
    values: ArrayLike,
    statistic: Callable[[NDArray[Any]], NDArray[Any]] | None = None,
    n: int = 10_000,
    seed: int = 0,
    level: float = 0.95,
) -> Interval:
    """Percentile interval from resampling whole units (B. Efron, Annals of Statistics 7 (1979)).

    ``values`` has one row per unit. ``statistic`` maps an array of resamples ``(resample, unit, ...)``
    to one number each; the default is the mean.
    """
    x = _finite(values)
    units = len(x)
    rng = np.random.default_rng(seed)
    distinct, counts = np.unique(x, return_counts=True) if x.ndim == 1 else (x, None)
    if statistic is None and counts is not None and len(distinct) <= FEW_VALUES:
        # Drawing units with replacement and counting each value is one multinomial draw.
        draws = rng.multinomial(units, counts / units, size=n) @ distinct / units
        estimate = float(x.mean())
    else:
        stat = statistic or (lambda a: a.mean(axis=1))
        block = max(1, BLOCK // max(1, x.size))
        draws = np.concatenate(
            [
                np.asarray(stat(x[rng.integers(0, units, size=(min(block, n - start), units))]))
                for start in range(0, n, block)
            ]
        )
        estimate = float(np.asarray(stat(x[None]))[0])
    tail = (1.0 - level) / 2.0
    low, high = np.quantile(draws, [tail, 1.0 - tail])
    return Interval(estimate, float(low), float(high), level, units)


# ---------------------------------------------------------------- net value, repair, destruction
@dataclass(frozen=True)
class NetValue:
    net: float  # the mean paired difference
    repair_rate: float | None  # P(right after | placebo wrong): description only
    destruction_rate: float | None  # P(wrong after | placebo right): description only
    n: int


def net_value(placebo: ArrayLike, treated: ArrayLike) -> NetValue:
    """The mean paired difference in success (plan, section 6). The two conditional rates have different
    denominators, so their difference can have the wrong sign and is never the net value."""
    p, y = _binary(placebo, treated)
    failed, passed = p == 0, p == 1
    return NetValue(
        net=float((y - p).mean()),
        repair_rate=float(y[failed].mean()) if failed.any() else None,
        destruction_rate=float(1 - y[passed].mean()) if passed.any() else None,
        n=len(p),
    )


@dataclass(frozen=True)
class Destruction:
    destruction: float  # P(placebo 1 right, treated wrong)
    floor: float  # P(placebo 1 right, placebo 2 wrong): what a second run "destroys" by itself
    adjusted: float
    low: float
    high: float
    repair: float
    repair_floor: float
    repair_adjusted: float
    repair_low: float
    repair_high: float
    n: int


def noise_adjusted_destruction(
    p1: ArrayLike, p2: ArrayLike, y: ArrayLike, n: int = 10_000, seed: int = 0, level: float = 0.95
) -> Destruction:
    """Destruction above the rate two placebos show between them, and repair computed the same way, with
    unit bootstrap intervals (plan, section 8: Study 2; B. Efron (1979) for the interval)."""
    first, second, treated = _binary(p1, p2, y)
    lost, lost_anyway = first * (1 - treated), first * (1 - second)
    won, won_anyway = (1 - first) * treated, (1 - first) * second
    d = unit_bootstrap(lost - lost_anyway, n=n, seed=seed, level=level)
    r = unit_bootstrap(won - won_anyway, n=n, seed=seed, level=level)
    return Destruction(
        float(lost.mean()),
        float(lost_anyway.mean()),
        d.estimate,
        d.low,
        d.high,
        float(won.mean()),
        float(won_anyway.mean()),
        r.estimate,
        r.low,
        r.high,
        len(first),
    )


# ---------------------------------------------------------------- agreement between rounds
@dataclass(frozen=True)
class Intraclass:
    """Three intraclass correlations of single measurements (P. E. Shrout and J. L. Fleiss, Psychological
    Bulletin 86 (1979)): ICC(1,1), ICC(2,1) and ICC(3,1)."""

    one_way: float
    absolute: float  # two-way random effects: a shift between rounds counts as disagreement
    consistency: float  # two-way mixed effects: it does not


@dataclass(frozen=True)
class Agreement:
    icc: float  # ICC(2,1)
    low: float
    high: float
    units: int
    rounds: int
    undefined: int  # resamples in which nothing varied: they have no correlation and are left out


def _square(matrix: ArrayLike) -> NDArray[np.float64]:
    x = _finite(matrix)
    if x.ndim != 2 or x.shape[0] < 2 or x.shape[1] < 2:
        raise ValueError("agreement needs two units and two rounds at least")
    if np.ptp(x) == 0:
        raise ValueError("agreement is not defined where every value is the same")
    return x


def _ratio(top: ArrayLike, bottom: ArrayLike) -> NDArray[np.float64]:
    top, bottom = np.asarray(top, dtype=np.float64), np.asarray(bottom, dtype=np.float64)
    out = np.full(top.shape, np.nan)
    return np.divide(top, bottom, out=out, where=np.abs(bottom) > 1e-12)


def _mean_squares(
    x: NDArray[np.float64], weights: NDArray[np.float64]
) -> tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.float64], NDArray[np.float64]]:
    """Between units, within units, between rounds and residual, for each row of ``weights``: how often
    each unit is drawn."""
    n, k = x.shape
    rows = x.sum(axis=1)
    by_round = weights @ x
    centre = by_round.sum(axis=1) ** 2 / (n * k)
    all_ = weights @ (x**2).sum(axis=1) - centre
    units = weights @ (rows**2) / k - centre
    rounds = (by_round**2).sum(axis=1) / n - centre
    return (
        units / (n - 1),
        (all_ - units) / (n * (k - 1)),
        rounds / (k - 1),
        (all_ - units - rounds) / ((n - 1) * (k - 1)),
    )


def intraclass(matrix: ArrayLike) -> Intraclass:
    """The correlations of a table with a row per unit and a column per round (or rater)."""
    x = _square(matrix)
    n, k = x.shape
    # Around the mean, so that large values with a small spread keep their digits.
    between, within, rounds, rest = _mean_squares(x - x.mean(), np.ones((1, n)))
    return Intraclass(
        one_way=float(_ratio(between - within, between + (k - 1) * within)[0]),
        absolute=float(_ratio(between - rest, between + (k - 1) * rest + k * (rounds - rest) / n)[0]),
        consistency=float(_ratio(between - rest, between + (k - 1) * rest)[0]),
    )


def icc_absolute(matrix: ArrayLike, n: int = 10_000, seed: int = 0, level: float = 0.95) -> Agreement:
    """ICC(2,1), two-way random effects, absolute agreement, one measurement (Shrout and Fleiss 1979), with
    a percentile interval from resampling whole units (B. Efron, Annals of Statistics 7 (1979)).

    ``matrix`` has a row per unit and a column per round. Its rounds are fixed in the resampling: the
    interval says how sure the number is over units, not over rounds that were never run.
    """
    x = _square(matrix)
    units, k = x.shape
    x = x - x.mean()
    rng = np.random.default_rng(seed)
    block = max(1, BLOCK // units)
    parts = []
    for start in range(0, n, block):
        drawn = rng.multinomial(units, np.full(units, 1.0 / units), size=min(block, n - start))
        between, _, rounds, rest = _mean_squares(x, drawn.astype(np.float64))
        parts.append(_ratio(between - rest, between + (k - 1) * rest + k * (rounds - rest) / units))
    draws = np.concatenate(parts)
    defined = draws[np.isfinite(draws)]
    tail = (1.0 - level) / 2.0
    low, high = np.quantile(defined, [tail, 1.0 - tail]) if len(defined) else (np.nan, np.nan)
    estimate = intraclass(x).absolute
    return Agreement(estimate, float(low), float(high), units, k, int(n - len(defined)))


# ---------------------------------------------------------------- power and sample size
def _tail(alpha: float, sided: Sided) -> float:
    if not 0 < alpha < 1:
        raise ValueError("alpha must be between 0 and 1")
    return alpha if sided == "one" else alpha / 2


def power_mcnemar(
    pairs: float,
    diff: float,
    discordant: float,
    alpha: float = 0.05,
    sided: Sided = "two",
    method: Literal["normal", "exact"] = "normal",
) -> float:
    """Power of McNemar's test for a difference ``diff`` when a share ``discordant`` of pairs disagree
    (R. J. Connor, Biometrics 43 (1987): null variance ``discordant``, alternative ``discordant - diff^2``).

    The plan's 0.825 (491 pairs, 0.07, 0.24, alpha 0.025) is this formula with alpha two-sided, that
    is 1.25% in each tail. ``method="exact"`` is the power of the exact test, which is lower.
    """
    size = abs(diff)
    if not 0 < discordant <= 1 or size > discordant:
        raise ValueError("the discordant share must be in (0, 1] and at least the difference")
    tail = _tail(alpha, sided)
    if method == "normal":
        z = float(sp.norm.isf(tail))
        rest = discordant - size * size
        shift = math.sqrt(pairs) * size - z * math.sqrt(discordant)
        return float(sp.norm.cdf(shift / math.sqrt(rest))) if rest > 0 else float(shift > 0)
    total = int(pairs)
    favour = (discordant + size) / (2 * discordant)
    power = 0.0
    for m in range(1, total + 1):
        weight = float(sp.binom.pmf(m, total, discordant))
        if weight < 1e-15:
            continue
        # The fewest favourable pairs out of m that reject.
        k = int(sp.binom.isf(tail, m, 0.5)) + 1
        power += weight * float(sp.binom.sf(k - 1, m, favour))
    return power


def power_paired_t(units: int, d: float, alpha: float = 0.05, sided: Sided = "two") -> float:
    """Power of a paired t test at a standardised mean difference ``d`` (J. Cohen, Statistical Power
    Analysis for the Behavioral Sciences, 1988, chapter 2: the noncentral t distribution)."""
    df, shift = units - 1, abs(d) * math.sqrt(units)
    cut = float(sp.t.isf(_tail(alpha, sided), df))
    power = float(sp.nct.sf(cut, df, shift))
    return power if sided == "one" else power + float(sp.nct.cdf(-cut, df, shift))


def power_fisher(per_arm: int, p1: float, p2: float, alpha: float = 0.05) -> float:
    """Exact power of the one-sided Fisher test for ``p1 > p2`` with equal arms (R. A. Fisher, 1935;
    enumeration as in J. T. Casagrande, M. C. Pike and P. G. Smith, Applied Statistics 27 (1978))."""
    k = np.arange(per_arm + 1)
    a, b = np.meshgrid(k, k, indexing="ij")
    p = sp.hypergeom.sf(a - 1, 2 * per_arm, a + b, per_arm)
    joint = np.outer(sp.binom.pmf(k, per_arm, p1), sp.binom.pmf(k, per_arm, p2))
    return float(joint[p <= alpha].sum())


def smallest_detectable_rate(
    per_arm: int, base: float, alpha: float = 0.05, power: float = 0.80, step: float = 0.01
) -> float:
    """The smallest rate, in steps of ``step``, told from ``base`` with this power by :func:`power_fisher`
    (plan, section 6: sample size for Study 1)."""
    for i in range(math.floor(base / step) + 1, math.floor(1 / step) + 1):
        if power_fisher(per_arm, i * step, base, alpha) >= power:
            return round(i * step, 10)
    raise ValueError("no rate up to 1 reaches this power")


def effective_units(units: int, repeats: int, icc: float) -> float:
    """How many independent units ``repeats`` runs of each unit are worth: ``units * repeats / (1 +
    (repeats - 1) * icc)`` (L. Kish, Survey Sampling, 1965, the design effect)."""
    if repeats < 1 or not 0 <= icc <= 1:
        raise ValueError("repeats must be at least 1 and the correlation in [0, 1]")
    return units * repeats / (1 + (repeats - 1) * icc)
