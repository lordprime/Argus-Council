"""The formulas behind performance records, in plain Python (no numerical library).

Each function names the paper or standard reference it implements. Every function is pure and
deterministic: the bootstrap takes an explicit seed.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Hashable, Iterable, Sequence
from dataclasses import dataclass

Z95 = 1.959963984540054  # the 97.5% quantile of the standard normal distribution


# ---------------------------------------------------------------- the normal distribution
def normal_sf(z: float) -> float:
    """Upper tail of the standard normal, P(Z > z)."""
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def two_sided_p(z: float) -> float:
    return min(1.0, 2.0 * normal_sf(abs(z)))


# ---------------------------------------------------------------- proportions
def wilson_interval(k: float, n: float, z: float = Z95) -> tuple[float, float] | None:
    """Wilson score interval for a binomial proportion ``k / n``; ``None`` when ``n`` is 0.

    E. B. Wilson, "Probable inference, the law of succession, and statistical inference", JASA 22
    (1927). Recommended over the Wald interval at small n by L. D. Brown, T. T. Cai and A. DasGupta,
    "Interval Estimation for a Binomial Proportion", Statistical Science 16 (2001). Its lower bound
    is the ranking rule in E. Miller, "How Not To Sort By Average Rating" (2009).
    """
    if n <= 0:
        return None
    p = min(max(k / n, 0.0), 1.0)
    z2 = z * z
    denom = 1.0 + z2 / n
    centre = (p + z2 / (2.0 * n)) / denom
    half = z * math.sqrt(p * (1.0 - p) / n + z2 / (4.0 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def fit_beta_prior(
    counts: Iterable[tuple[float, float]], min_n: float = 10, min_groups: int = 3
) -> tuple[float, float] | None:
    """A Beta(alpha, beta) prior fitted by the method of moments to the rates ``k / n`` of groups with
    at least ``min_n`` trials; ``None`` when there are too few groups or no spread to fit.

    Empirical Bayes as in B. Efron and C. Morris, "Data Analysis Using Stein's Estimator and its
    Generalizations", JASA 70 (1975); the Beta-binomial form follows D. Robinson, "Understanding
    empirical Bayes estimation (using baseball statistics)" (2015).
    """
    rates = [k / n for k, n in counts if n >= min_n]
    if len(rates) < min_groups:
        return None
    m = sum(rates) / len(rates)
    v = sum((r - m) ** 2 for r in rates) / len(rates)
    if v <= 0 or not 0 < m < 1 or v >= m * (1 - m):
        return None
    common = m * (1 - m) / v - 1
    return m * common, (1 - m) * common


JEFFREYS = (0.5, 0.5)


def beta_shrink(k: float, n: float, prior: tuple[float, float] = JEFFREYS) -> float:
    """The posterior mean ``(k + a) / (n + a + b)``: a small sample is pulled toward the prior mean, so
    2/2 does not outrank 95/100 (see :func:`fit_beta_prior`; Jeffreys' Beta(1/2, 1/2) by default)."""
    a, b = prior
    return (k + a) / (n + a + b)


def newcombe_diff_interval(
    k1: float, n1: float, k2: float, n2: float, z: float = Z95
) -> tuple[float, float] | None:
    """Interval for ``p1 - p2`` of two independent proportions from their Wilson intervals (the
    hybrid score method, number 10 in R. G. Newcombe, "Interval estimation for the difference
    between independent proportions: comparison of eleven methods", Statistics in Medicine 17
    (1998))."""
    w1, w2 = wilson_interval(k1, n1, z), wilson_interval(k2, n2, z)
    if w1 is None or w2 is None:
        return None
    p1, p2 = k1 / n1, k2 / n2
    (l1, u1), (l2, u2) = w1, w2
    d = p1 - p2
    return (
        d - math.sqrt((p1 - l1) ** 2 + (u2 - p2) ** 2),
        d + math.sqrt((u1 - p1) ** 2 + (p2 - l2) ** 2),
    )


def two_proportion_p(k1: float, n1: float, k2: float, n2: float) -> float:
    """Two-sided p-value of the pooled two-proportion z-test (the score test for ``p1 = p2``)."""
    if n1 <= 0 or n2 <= 0:
        return 1.0
    pooled = (k1 + k2) / (n1 + n2)
    se = math.sqrt(pooled * (1 - pooled) * (1 / n1 + 1 / n2))
    if se == 0:
        return 1.0
    return two_sided_p((k1 / n1 - k2 / n2) / se)


# ---------------------------------------------------------------- means
def mean_se(xs: Sequence[float], clusters: Sequence[Hashable] | None = None) -> tuple[float, float] | None:
    """Mean and its standard error, clustered when ``clusters`` gives each value's cluster.

    E. Miller, "Adding Error Bars to Evals: A Statistical Approach to Language Model Evaluations",
    2024, arXiv:2411.00640, equations 1 and 4: the clustered SE adds the within-cluster cross terms,
    ``SE_cl^2 = SE^2 + (1/n^2) sum_c sum_i sum_{j != i} (s_ic - mean)(s_jc - mean)``. Here the cluster
    is the run: the seats of one run share a task and talk to each other.
    """
    n = len(xs)
    if n == 0:
        return None
    m = sum(xs) / n
    if n == 1:
        return m, 0.0
    var = sum((x - m) ** 2 for x in xs) / (n * (n - 1))
    if clusters is not None:
        sums: dict[Hashable, float] = defaultdict(float)
        squares: dict[Hashable, float] = defaultdict(float)
        for x, c in zip(xs, clusters, strict=True):
            sums[c] += x - m
            squares[c] += (x - m) ** 2
        var += sum(sums[c] ** 2 - squares[c] for c in sums) / (n * n)
    return m, math.sqrt(max(var, 0.0))


# ---------------------------------------------------------------- rank tests
def _ranks(values: Sequence[float]) -> tuple[list[float], list[int]]:
    """Average ranks (1-based) and the sizes of the tie groups."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    ties: list[int] = []
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        ties.append(j - i + 1)
        i = j + 1
    return ranks, ties


@dataclass(frozen=True)
class MannWhitney:
    u: float  # U of the first sample
    z: float
    p: float  # two-sided, normal approximation with tie and continuity corrections
    rank_biserial: float  # 2U/(n1 n2) - 1: positive when the first sample tends to be larger


def mann_whitney_u(x: Sequence[float], y: Sequence[float]) -> MannWhitney | None:
    """Mann-Whitney U test of whether ``x`` tends to be larger or smaller than ``y``.

    H. B. Mann and D. R. Whitney, "On a Test of Whether one of Two Random Variables is
    Stochastically Larger than the Other", Annals of Mathematical Statistics 18 (1947). Normal
    approximation with the tie-corrected variance
    ``sigma^2 = n1 n2 / 12 * ((n + 1) - sum(t^3 - t) / (n (n - 1)))``; the effect size is the
    rank-biserial correlation (D. S. Kerby, "The Simple Difference Formula", 2014).
    """
    n1, n2 = len(x), len(y)
    if n1 == 0 or n2 == 0:
        return None
    ranks, ties = _ranks([*x, *y])
    u1 = sum(ranks[:n1]) - n1 * (n1 + 1) / 2
    n = n1 + n2
    mu = n1 * n2 / 2
    var = n1 * n2 / 12 * ((n + 1) - sum(t**3 - t for t in ties) / (n * (n - 1)))
    if var <= 0:
        return MannWhitney(u1, 0.0, 1.0, 0.0)
    diff = u1 - mu
    corrected = max(abs(diff) - 0.5, 0.0) * (1 if diff >= 0 else -1)
    z = corrected / math.sqrt(var)
    return MannWhitney(u1, z, two_sided_p(z), 2 * u1 / (n1 * n2) - 1)


def holm(pvalues: Sequence[float]) -> list[float]:
    """Holm-adjusted p-values, in the input order (S. Holm, "A Simple Sequentially Rejective Multiple
    Test Procedure", Scandinavian Journal of Statistics 6 (1979))."""
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: pvalues[i])
    out = [1.0] * m
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * pvalues[i]))
        out[i] = running
    return out


# ---------------------------------------------------------------- calibration
def brier(pairs: Sequence[tuple[float, int]]) -> float | None:
    """Mean squared error of stated probabilities against 0/1 outcomes (G. W. Brier, "Verification
    of forecasts expressed in terms of probability", Monthly Weather Review 78 (1950)). 0 is perfect;
    always saying 0.5 scores 0.25."""
    if not pairs:
        return None
    return sum((p - y) ** 2 for p, y in pairs) / len(pairs)


def log_loss(pairs: Sequence[tuple[float, int]], eps: float = 0.01) -> float | None:
    """Mean negative log-likelihood, with ``p`` clipped to ``[eps, 1 - eps]`` (the logarithmic score,
    T. Gneiting and A. E. Raftery, "Strictly Proper Scoring Rules, Prediction, and Estimation", JASA
    102 (2007))."""
    if not pairs:
        return None
    total = 0.0
    for p, y in pairs:
        q = min(max(p, eps), 1 - eps)
        total -= math.log(q) if y else math.log(1 - q)
    return total / len(pairs)


def reliability_bins(pairs: Iterable[Sequence[float]], bins: int = 10) -> list[dict[str, float]]:
    """Equal-width bins over [0, 1] that hold at least one ``(p, y)`` pair, for a reliability diagram:
    ``{"lo", "hi", "n", "mean_p", "mean_y"}``. A ``p`` of 1 falls in the last bin; pairs whose ``p``
    is not a number in [0, 1] (or whose ``y`` is not a number) are ignored."""
    groups: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for pair in pairs:
        try:
            p, y = float(pair[0]), float(pair[1])
        except (TypeError, ValueError, IndexError):
            continue
        if 0.0 <= p <= 1.0 and math.isfinite(y):
            groups[min(int(p * bins), bins - 1)].append((p, y))
    return [
        {
            "lo": b / bins,
            "hi": (b + 1) / bins,
            "n": len(g),
            "mean_p": sum(p for p, _ in g) / len(g),
            "mean_y": sum(y for _, y in g) / len(g),
        }
        for b, g in sorted(groups.items())
    ]


def ece(pairs: Sequence[tuple[float, int]], bins: int = 10) -> float | None:
    """Expected calibration error with equal-width bins, ``sum_b (n_b / N) |mean(y_b) - mean(p_b)|``
    (C. Guo, G. Pleiss, Y. Sun and K. Q. Weinberger, "On Calibration of Modern Neural Networks", 2017,
    arXiv:1706.04599). The last bin is closed at 1; empty bins are skipped."""
    occupied = reliability_bins(pairs, bins)
    n = sum(b["n"] for b in occupied)
    if not n:
        return None
    return sum(b["n"] / n * abs(b["mean_y"] - b["mean_p"]) for b in occupied)


def ace(pairs: Sequence[tuple[float, int]], max_bins: int = 10) -> float | None:
    """Adaptive calibration error: equal-count bins, ``R = min(10, N // 10)`` of them (J. Nixon et al.,
    "Measuring Calibration in Deep Learning", 2019, arXiv:1904.01685); steadier than :func:`ece` on
    small samples. ``None`` below 10 pairs."""
    r = min(max_bins, len(pairs) // 10)
    if r < 1:
        return None
    ordered = sorted(pairs, key=lambda pair: pair[0])  # by p only: tied p must not be split by outcome
    size = len(ordered) / r
    total = 0.0
    for b in range(r):
        g = ordered[round(b * size) : round((b + 1) * size)]
        total += abs(sum(y for _, y in g) / len(g) - sum(p for p, _ in g) / len(g))
    return total / r


def overconfidence(pairs: Sequence[tuple[float, int]]) -> float | None:
    """Mean stated probability minus the observed rate: positive is overconfident (M. Xiong et al.,
    "Can LLMs Express Their Uncertainty?", 2023, arXiv:2306.13063, find verbalised confidence is)."""
    if not pairs:
        return None
    return sum(p for p, _ in pairs) / len(pairs) - sum(y for _, y in pairs) / len(pairs)


def auroc(pairs: Sequence[tuple[float, int]]) -> float | None:
    """How well the stated probability separates upheld from rejected claims: ``P(p_pos > p_neg)``
    with ties counted half, the Mann-Whitney identity. ``None`` without both outcomes."""
    pos = [p for p, y in pairs if y]
    neg = [p for p, y in pairs if not y]
    if not pos or not neg:
        return None
    test = mann_whitney_u(pos, neg)
    assert test is not None
    return test.u / (len(pos) * len(neg))


# ---------------------------------------------------------------- Bradley-Terry ratings
@dataclass(frozen=True)
class Comparison:
    a: str
    b: str
    result: float  # 1: a won, 0: b won, 0.5: a tie
    cluster: str = ""  # the run it came from (the bootstrap resamples whole runs)
    weight: float = 1.0


# A weak Gamma(alpha, beta) prior on each strength: mode (alpha - 1) / beta = 1, the strength of an
# average entity, worth half a win and half a game against it. It keeps an unbeaten or a winless
# entity finite, which the plain maximum-likelihood estimate does not.
BT_PRIOR = (1.5, 0.5)
ELO_SCALE = 400 / math.log(10)


def bradley_terry(
    comparisons: Iterable[Comparison],
    prior: tuple[float, float] = BT_PRIOR,
    max_iter: int = 2_000,
    tol: float = 1e-10,
) -> dict[str, float]:
    """Bradley-Terry strengths fitted by the MM algorithm with a Gamma prior (MAP), on an Elo-like
    scale centred on 1000 (ratings differ by 400 where one side wins ten times as often).

    ``P(i beats j) = lambda_i / (lambda_i + lambda_j)`` (R. A. Bradley and M. E. Terry, Biometrika
    39, 1952). The update ``lambda_i <- (alpha - 1 + W_i) / (beta + sum_j n_ij / (lambda_i +
    lambda_j))`` is equation 7 of F. Caron and A. Doucet, "Efficient Bayesian Inference for
    Generalized Bradley-Terry Models", 2012, arXiv:1011.1761 (the MM algorithm of D. R. Hunter, Annals
    of Statistics 32, 2004, with a prior). Ratings fitted in a batch rather than by online Elo
    updates, as in W.-L. Chiang et al., "Chatbot Arena", 2024, arXiv:2403.04132. Ties count half a
    win to each side.
    """
    alpha, beta = prior
    wins: dict[str, float] = defaultdict(float)
    games: dict[tuple[str, str], float] = defaultdict(float)
    for c in comparisons:
        if c.a == c.b:
            continue
        wins[c.a] += c.result * c.weight
        wins[c.b] += (1 - c.result) * c.weight
        key = (c.a, c.b) if c.a < c.b else (c.b, c.a)
        games[key] += c.weight
    entities = sorted(wins)
    if not entities:
        return {}
    opponents: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for (i, j), n in games.items():
        opponents[i].append((j, n))
        opponents[j].append((i, n))
    lam = dict.fromkeys(entities, 1.0)
    for _ in range(max_iter):
        new = {
            i: (alpha - 1 + wins[i]) / (beta + sum(n / (lam[i] + lam[j]) for j, n in opponents[i]))
            for i in entities
        }
        delta = max(abs(math.log(new[i] / lam[i])) for i in entities)
        lam = new
        if delta < tol:
            break
    logs = {i: math.log(lam[i]) for i in entities}
    centre = sum(logs.values()) / len(logs)
    return {i: 1000 + ELO_SCALE * (v - centre) for i, v in logs.items()}


def percentile(sorted_values: Sequence[float], q: float) -> float:
    """Linear-interpolation percentile of already sorted values, ``q`` in [0, 1]."""
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = q * (len(sorted_values) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def bootstrap_bradley_terry(
    comparisons: Sequence[Comparison], n_boot: int = 200, seed: int = 20261211, level: float = 0.95
) -> dict[str, tuple[float, float]]:
    """Percentile intervals for :func:`bradley_terry` ratings from a cluster bootstrap: whole runs are
    resampled with replacement, so the comparisons of one run stay together (the clustered
    resampling recommended by Miller 2024, arXiv:2411.00640; percentile bootstrap as in Chatbot
    Arena, arXiv:2403.04132). An entity absent from a resample is left out of that resample's
    ratings. Deterministic for a given ``seed``."""
    by_run: dict[str, list[Comparison]] = defaultdict(list)
    for c in comparisons:
        by_run[c.cluster].append(c)
    runs = sorted(by_run)
    if not runs or n_boot <= 0:
        return {}
    rng = random.Random(seed)  # noqa: S311 - a reproducible resample, not a secret
    samples: dict[str, list[float]] = defaultdict(list)
    for _ in range(n_boot):
        drawn = rng.choices(runs, k=len(runs))
        ratings = bradley_terry(c for r in drawn for c in by_run[r])
        for entity, rating in ratings.items():
            samples[entity].append(rating)
    tail = (1 - level) / 2
    out = {}
    for entity, values in samples.items():
        values.sort()
        out[entity] = (percentile(values, tail), percentile(values, 1 - tail))
    return out


def approx_rank(intervals: dict[str, tuple[float, float]]) -> dict[str, int]:
    """``1 +`` the number of entities whose lower bound is above this one's upper bound, so entities
    whose intervals overlap share a rank (Chatbot Arena, arXiv:2403.04132, section 6)."""
    return {
        e: 1 + sum(1 for o, (lo, _) in intervals.items() if o != e and lo > hi)
        for e, (_, hi) in intervals.items()
    }
