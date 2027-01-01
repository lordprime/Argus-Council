"""Correlations with their intervals and tests: arrays in, numbers out.

``between`` takes one row per point (an item, a dataset, a round), ``within`` one row per trial with the
item it belongs to. All pairs of one table are worked out from one set of random draws, so asking for
every pair costs little more than asking for one. Each row can still be recomputed by itself from its
seed (bundle_recompute.py does).
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from numpy.typing import ArrayLike, NDArray

from argus.research.stats import BLOCK

Method = Literal["pearson", "spearman"]
Floats = NDArray[np.float64]
Ints = NDArray[np.int64]

FEWEST = 8  # points: with fewer, an interval or a test has nothing to stand on
TIE = 1e-9  # correlations closer than this are the same number, whatever the order they were added in


@dataclass(frozen=True)
class Estimate:
    r: float
    low: float | None
    high: float | None
    p: float
    n: int  # points: items for ``within``
    dropped: int  # resamples in which one side did not vary
    df: int | None = None  # ``within``: trials - items - 1
    rows: int | None = None  # ``within``: trials


def tidy(values: ArrayLike) -> Floats:
    """Averages to twelve digits, so that 2/3 added up in two orders is one value and not two: ranks and
    "does it vary" depend on it."""
    x = np.asarray(values, dtype=np.float64)
    return np.array([float(f"{v:.12g}") for v in x.ravel()], dtype=np.float64).reshape(x.shape)


def ranks(x: Floats) -> Floats:
    """Average ranks of a column, ties sharing theirs."""
    _, code, counts = np.unique(x, return_inverse=True, return_counts=True)
    return (np.cumsum(counts) - (counts - 1) / 2.0)[code]


def name_of(x: Floats, y: Floats, method: Method) -> str:
    """What a statistician calls the number: Pearson's, on values that are 0 or 1, has names of its own."""
    if method == "spearman":
        return "spearman"
    binary = sum(bool(np.isin(v, (0.0, 1.0)).all()) for v in (x, y))
    return ("pearson", "point_biserial", "phi")[binary]


def _draws(rng: np.random.Generator, n: int, total: int, block: int) -> Iterator[Ints]:
    """``total`` resamples of ``n`` points, some at a time. The size of a block changes no draw."""
    for start in range(0, total, block):
        yield rng.integers(0, n, size=(min(block, total - start), n))


def _shuffles(rng: np.random.Generator, n: int, total: int, block: int) -> Iterator[Ints]:
    row = np.arange(n)
    for start in range(0, total, block):
        yield rng.permuted(np.tile(row, (min(block, total - start), 1)), axis=1)


def _seeds(seed: int) -> tuple[np.random.Generator, np.random.Generator]:
    """One stream for the interval and one for the test, so that neither moves the other."""
    return np.random.default_rng(seed), np.random.default_rng([seed, 1])


def _masks(present: NDArray[np.bool_], pairs: Sequence[tuple[int, int]]) -> dict[bytes, list[int]]:
    """Pairs by the rows that have both of their values: each group is one complete table."""
    out: dict[bytes, list[int]] = {}
    for at, (i, j) in enumerate(pairs):
        out.setdefault((present[:, i] & present[:, j]).tobytes(), []).append(at)
    return out


def _limits(draws: Floats, level: float) -> tuple[float | None, float | None]:
    """A percentile interval. Draws that are all the same number are no statement of certainty."""
    if len(draws) < 2 or np.ptp(draws) <= TIE:
        return None, None
    tail = (1.0 - level) / 2.0
    low, high = np.quantile(draws, [tail, 1.0 - tail])
    return float(low), float(high)


# ---------------------------------------------------------------- one value per point
def between(
    values: ArrayLike,
    pairs: Sequence[tuple[int, int]],
    method: Method = "pearson",
    *,
    resamples: int = 10_000,
    seed: int = 0,
    level: float = 0.95,
) -> list[Estimate | None]:
    """The correlation of each pair of columns over the rows that have both.

    Interval: percentile bootstrap over whole points (B. Efron, Annals of Statistics 7 (1979)); for
    Spearman's coefficient the values are ranked again inside every resample. Test: one side permuted
    over the points, two-sided, with the +1 of Phipson and Smyth (2010). None: fewer than
    :data:`FEWEST` points, or a side that does not vary (see :func:`why_not`).
    """
    x = np.asarray(values, dtype=np.float64)
    out: list[Estimate | None] = [None] * len(pairs)
    for mask, members in _masks(~np.isnan(x), pairs).items():
        rows = np.frombuffer(mask, dtype=np.bool_)
        cols = sorted({c for at in members for c in pairs[at]})
        part = x[rows][:, cols]
        moves = {c for k, c in enumerate(cols) if len(part) and np.ptp(part[:, k]) > 0}
        good = [at for at in members if set(pairs[at]) <= moves]
        if len(part) < FEWEST or not good:
            continue
        cols = sorted({c for at in good for c in pairs[at]})
        place = {c: k for k, c in enumerate(cols)}
        i = np.array([place[pairs[at][0]] for at in good])
        j = np.array([place[pairs[at][1]] for at in good])
        found = _table(x[rows][:, cols], i, j, method, resamples, seed, level)
        for at, estimate in zip(good, found, strict=True):
            out[at] = estimate
    return out


def _table(
    x: Floats, i: Ints, j: Ints, method: Method, resamples: int, seed: int, level: float
) -> list[Estimate]:
    n, k = x.shape
    base = np.column_stack([ranks(c) for c in x.T]) if method == "spearman" else x
    z = base - base.mean(axis=0)
    z /= np.sqrt((z**2).sum(axis=0))
    r = np.clip((z[:, i] * z[:, j]).sum(axis=0), -1.0, 1.0)
    boot, shuffle = _seeds(seed)
    block = max(1, BLOCK // (n * k))

    codes = [np.unique(c, return_inverse=True)[1] for c in x.T]
    draws = np.concatenate(
        [_resampled(z, codes, idx, i, j, method) for idx in _draws(boot, n, resamples, block)]
    )
    left, right = np.unique(i), np.unique(j)
    at = np.searchsorted(left, i), np.searchsorted(right, j)
    hits = np.zeros(len(i), dtype=np.int64)
    for order in _shuffles(shuffle, n, resamples, block):
        shuffled = np.matmul(z[:, left].T, z[:, right][order])  # (shuffle, left, right)
        hits += (np.abs(shuffled[:, at[0], at[1]]) >= np.abs(r) - TIE).sum(axis=0)
    out = []
    for q in range(len(i)):
        there = draws[:, q][~np.isnan(draws[:, q])]
        low, high = _limits(there, level)
        p = (int(hits[q]) + 1) / (resamples + 1)
        out.append(Estimate(float(r[q]), low, high, p, n, resamples - len(there)))
    return out


def _resampled(z: Floats, codes: list[Ints], idx: Ints, i: Ints, j: Ints, method: Method) -> Floats:
    """The correlation of each pair in each resample; missing where a side is constant in it."""
    b, n = idx.shape
    drawn = np.empty((b, n, z.shape[1]))
    fixed = np.empty((b, z.shape[1]), dtype=np.bool_)
    for c, code in enumerate(codes):
        here = code[idx]
        fixed[:, c] = here.min(axis=1) == here.max(axis=1)
        if method == "spearman":
            size = int(code.max()) + 1
            flat = (here + size * np.arange(b)[:, None]).ravel()
            counts = np.bincount(flat, minlength=b * size).reshape(b, size)
            rank = np.cumsum(counts, axis=1) - (counts - 1) / 2.0
            drawn[:, :, c] = rank.ravel()[flat].reshape(b, n)
        else:
            drawn[:, :, c] = z[:, c][idx]
    drawn -= drawn.mean(axis=1, keepdims=True)
    products = np.matmul(drawn.transpose(0, 2, 1), drawn)
    size_of = np.sqrt(np.einsum("bcc->bc", products))
    with np.errstate(divide="ignore", invalid="ignore"):
        r = products[:, i, j] / (size_of[:, i] * size_of[:, j])
    r[fixed[:, i] | fixed[:, j]] = np.nan
    return np.clip(r, -1.0, 1.0)


# ---------------------------------------------------------------- among the trials of one item
def within(
    values: ArrayLike,
    units: Sequence[Any],
    pairs: Sequence[tuple[int, int]],
    *,
    resamples: int = 10_000,
    seed: int = 0,
    level: float = 0.95,
) -> list[Estimate | None]:
    """Repeated-measures correlation (J. Z. Bakdash and L. R. Marusich, Frontiers in Psychology 8 (2017)):
    do two measures move together among the trials of an item, with the differences between items taken
    out? It is the correlation of the values less their item's mean, on ``trials - items - 1`` degrees
    of freedom.

    Interval: bootstrap over whole items. Test: one side permuted among the trials of each item. Items
    with one trial that has both values say nothing here and are not counted.
    """
    x = np.asarray(values, dtype=np.float64)
    unit = np.unique([str(u) for u in units], return_inverse=True)[1]
    out: list[Estimate | None] = [None] * len(pairs)
    for mask, members in _masks(~np.isnan(x), pairs).items():
        rows = np.frombuffer(mask, dtype=np.bool_).copy()
        rows &= (np.bincount(unit[rows], minlength=unit.max(initial=0) + 1) > 1)[unit]
        cols = sorted({c for at in members for c in pairs[at]})
        order = np.argsort(unit[rows], kind="stable")
        part, own = x[rows][:, cols][order], np.unique(unit[rows], return_inverse=True)[1][order]
        if not len(own) or own[-1] + 1 < FEWEST:
            continue
        centred = _centred(part, own)
        moves = {c for k, c in enumerate(cols) if centred[:, k].any()}
        good = [at for at in members if set(pairs[at]) <= moves]
        if not good:
            continue
        place = {c: k for k, c in enumerate(cols)}
        i = np.array([place[pairs[at][0]] for at in good])
        j = np.array([place[pairs[at][1]] for at in good])
        for at, estimate in zip(good, _trials(centred, own, i, j, resamples, seed, level), strict=True):
            out[at] = estimate
    return out


def _centred(x: Floats, unit: Ints) -> Floats:
    """Less the item's own mean, and exactly 0 where the item's trials are all alike."""
    starts = np.flatnonzero(np.r_[True, unit[1:] != unit[:-1]])
    sizes = np.diff(np.r_[starts, len(unit)])
    means = np.add.reduceat(x, starts, axis=0) / sizes[:, None]
    flat = np.maximum.reduceat(x, starts, axis=0) == np.minimum.reduceat(x, starts, axis=0)
    return np.where(flat[unit], 0.0, x - means[unit])


def _trials(
    c: Floats, unit: Ints, i: Ints, j: Ints, resamples: int, seed: int, level: float
) -> list[Estimate]:
    rows = len(c)
    scale = np.sqrt((c**2).sum(axis=0))
    z = np.divide(c, scale, out=np.zeros_like(c), where=scale > 0)
    starts = np.flatnonzero(np.r_[True, unit[1:] != unit[:-1]])
    items = len(starts)
    r = np.clip((z[:, i] * z[:, j]).sum(axis=0), -1.0, 1.0)
    boot, shuffle = _seeds(seed)

    products = np.add.reduceat(z[:, i] * z[:, j], starts, axis=0)  # of each item, by pair
    squares = np.add.reduceat(z**2, starts, axis=0)
    parts = []
    for idx in _draws(boot, items, resamples, max(1, BLOCK // items)):
        flat = (idx + items * np.arange(len(idx))[:, None]).ravel()
        times = np.bincount(flat, minlength=idx.size).reshape(idx.shape).astype(np.float64)
        sums = times @ squares
        fixed = (times @ (squares > 0)) == 0
        with np.errstate(divide="ignore", invalid="ignore"):
            draw = (times @ products) / np.sqrt(sums[:, i] * sums[:, j])
        draw[fixed[:, i] | fixed[:, j]] = np.nan
        parts.append(np.clip(draw, -1.0, 1.0))
    draws = np.concatenate(parts)

    left, right = np.unique(i), np.unique(j)
    at = np.searchsorted(left, i), np.searchsorted(right, j)
    sizes = np.diff(np.r_[starts, rows])
    total = np.zeros((resamples, len(i)))
    # Items with as many trials are shuffled together, the smallest first.
    for size in np.unique(sizes):
        places = starts[sizes == size][:, None] + np.arange(size)
        block = max(1, BLOCK // (places.size * len(right)))
        for start in range(0, resamples, block):
            b = min(block, resamples - start)
            swap = shuffle.permuted(np.tile(np.arange(size), (b * len(places), 1)), axis=1)
            moved = np.take_along_axis(np.tile(places, (b, 1)), swap, axis=1).reshape(b, -1)
            sums = np.matmul(z[places.ravel()][:, left].T, z[:, right][moved])
            total[start : start + b] += sums[:, at[0], at[1]]
    hits = (np.abs(total) >= np.abs(r) - TIE).sum(axis=0)
    out = []
    for q in range(len(i)):
        there = draws[:, q][~np.isnan(draws[:, q])]
        low, high = _limits(there, level)
        p = (int(hits[q]) + 1) / (resamples + 1)
        out.append(Estimate(float(r[q]), low, high, p, items, resamples - len(there), rows - items - 1, rows))
    return out


# ---------------------------------------------------------------- refusals
def why_not(
    x: Floats, y: Floats, names: tuple[str, str], what: str, units: Sequence[Any] | None = None
) -> str | None:
    """The sentence for a pair whose data cannot carry a correlation, or None when it can. ``what`` is a
    point in the plural ("items"); ``units`` as for :func:`within`."""
    for v, name in ((x, names[0]), (y, names[1])):
        if np.isnan(v).all():
            return f"{name} has no value here."
    both = ~np.isnan(x) & ~np.isnan(y)
    n, how = int(both.sum()), "have both values"
    if units is not None:
        _, unit, counts = np.unique(
            np.array([str(u) for u in units])[both], return_inverse=True, return_counts=True
        )
        n, how = int((counts > 1).sum()), "have two or more trials with both values"
        keep = np.flatnonzero(both)[counts[unit] > 1] if n else np.empty(0, dtype=np.int64)
        order = keep[np.argsort(np.array([str(u) for u in units])[keep], kind="stable")]
    if n < FEWEST:
        verb = how if n != 1 else how.replace("have", "has", 1)
        return f"Only {n} {what if n != 1 else what.removesuffix('s')} {verb}; at least {FEWEST} are needed."
    for v, name in ((x, names[0]), (y, names[1])):
        if units is None:
            if np.ptp(v[both]) == 0:
                return f"{name} is the same for all {n} {what}, so there is nothing to correlate."
        else:
            own = np.unique(np.array([str(u) for u in units])[order], return_inverse=True)[1]
            if not _centred(v[order][:, None], own).any():
                return f"{name} does not vary among the trials of any of the {n} {what}."
    return None
