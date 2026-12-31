"""Every number of results.json once more, from the CSV files alone:

    python3 -I recompute.py

Needs numpy and scipy, and verify.py beside it. It repeats the random procedures with their stored
seeds, so the bootstrap intervals and sampled permutation tests come out the same and not merely
close. (numpy keeps its random streams stable within a version, and rarely changes them between
two.) Written apart from the Lab's own code: it shares no function with it.
"""

from __future__ import annotations

import importlib.util
import math
import os
import sys
from typing import Any

import numpy as np
from scipy import stats

sys.dont_write_bytecode = True  # a __pycache__ folder would count as an added file
HERE = os.path.dirname(os.path.abspath(__file__))
BLOCK = 4_000_000  # values drawn at a time
FEW_VALUES = 64  # up to this many distinct values, draws are counted and not listed


def load_verify() -> Any:
    spec = importlib.util.spec_from_file_location("verify", os.path.join(HERE, "verify.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def bootstrap(x: np.ndarray, n: int, seed: int, level: float) -> list[float]:
    """A percentile interval of the mean from whole units drawn with replacement."""
    rng = np.random.default_rng(seed)
    distinct, counts = np.unique(x, return_counts=True)
    if len(distinct) <= FEW_VALUES:
        draws = rng.multinomial(len(x), counts / len(x), size=n) @ distinct / len(x)
    else:
        block = max(1, BLOCK // len(x))
        draws = np.concatenate(
            [
                x[rng.integers(0, len(x), size=(min(block, n - start), len(x)))].mean(axis=1)
                for start in range(0, n, block)
            ]
        )
    tail = (1.0 - level) / 2.0
    return [float(v) for v in np.quantile(draws, [tail, 1.0 - tail])]


def sampled_sign_flip(x: np.ndarray, n: int, seed: int, sided: str) -> float:
    terms = x * (1.0 / len(x))
    observed = float(terms.sum())
    moving = terms[terms != 0]
    eps, rng, hits = 1e-9 * float(np.abs(moving).sum()), np.random.default_rng(seed), 0
    block = max(1, BLOCK // len(moving))
    for start in range(0, n, block):
        flip = rng.integers(0, 2, size=(min(block, n - start), len(moving)), dtype=np.int8)
        sums = (1.0 - 2.0 * flip) @ moving
        hits += int(
            (sums >= observed - eps).sum() if sided == "one" else (np.abs(sums) >= abs(observed) - eps).sum()
        )
    return (hits + 1) / (n + 1)


def equivalence(x: np.ndarray, margin: float, level: float) -> tuple[float, float, float]:
    """Two one-sided paired t tests: interval and p value."""
    centre, se, df = float(x.mean()), float(x.std(ddof=1) / math.sqrt(len(x))), len(x) - 1
    if se == 0.0:
        return centre, centre, float(not -margin < centre < margin)
    half = float(stats.t.isf((1 - level) / 2, df)) * se
    p = max(float(stats.t.sf((centre + margin) / se, df)), float(stats.t.cdf((centre - margin) / se, df)))
    return centre - half, centre + half, p


def between_datasets(diffs: list[tuple], n: int, seed: int) -> float:
    """Shuffle the dataset labels within each world: how often do the datasets differ as much?"""
    x = np.array([d for *_, d in diffs])
    names = sorted({dataset for _, dataset, _, _ in diffs})
    member = np.array([[float(dataset == name) for name in names] for _, dataset, _, _ in diffs])
    sizes, middle = member.sum(axis=0), x - x.mean()
    observed = float((((middle @ member) ** 2) / sizes).sum())
    rng, sums = np.random.default_rng(seed), np.zeros((n, len(names)))
    worlds = np.array([world for world, *_ in diffs])
    for world in np.unique(worlds):
        here = np.flatnonzero(worlds == world)
        block = max(1, BLOCK // len(here))
        for start in range(0, n, block):
            rows = min(block, n - start)
            order = rng.permuted(np.tile(np.arange(len(here)), (rows, 1)), axis=1)
            sums[start : start + rows] += middle[here][order] @ member[here]
    hits = int((((sums**2) / sizes).sum(axis=1) >= observed - 1e-9 * float((middle**2).sum())).sum())
    return (hits + 1) / (n + 1)


# ---------------------------------------------------------------- correlations
TIE = 1e-9  # two coefficients closer than this are the same number


class Draws:
    """The random draws of a selection. Its correlations share them, so they are drawn once."""

    def __init__(self) -> None:
        self.key: Any = None

    def get(self, points: int, n: int, seed: int) -> tuple[np.ndarray, np.ndarray]:
        if self.key != (points, n, seed):
            self.key = (points, n, seed)
            self.resamples = np.random.default_rng(seed).integers(0, points, size=(n, points))
            shuffle = np.random.default_rng([seed, 1])
            self.shuffles = shuffle.permuted(np.tile(np.arange(points), (n, 1)), axis=1)
        return self.resamples, self.shuffles


def rows_ranked(x: np.ndarray) -> np.ndarray:
    return stats.rankdata(x, axis=1)


def percentiles(draws: np.ndarray, level: float) -> tuple[float | None, float | None]:
    there = draws[~np.isnan(draws)]
    if len(there) < 2 or np.ptp(there) <= TIE:
        return None, None  # always the same number: no interval
    tail = (1.0 - level) / 2.0
    low, high = np.quantile(there, [tail, 1.0 - tail])
    return float(low), float(high)


def by_row(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """The correlation of each row of ``x`` with the same row of ``y``; missing where one is constant."""
    flat = (x.min(axis=1) == x.max(axis=1)) | (y.min(axis=1) == y.max(axis=1))
    x, y = x - x.mean(axis=1, keepdims=True), y - y.mean(axis=1, keepdims=True)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = (x * y).sum(axis=1) / np.sqrt((x**2).sum(axis=1) * (y**2).sum(axis=1))
    return np.where(flat, np.nan, r)


def related(x: np.ndarray, y: np.ndarray, detail: dict, draws: Draws) -> tuple:
    """Interval and p value of a correlation with one value per point."""
    ranked, n = detail["method"] == "spearman", detail["resamples"]
    resamples, shuffles = draws.get(len(x), n, detail["seed"])
    parts, hits = [], 0
    a, b = (stats.rankdata(x), stats.rankdata(y)) if ranked else (x, y)
    a, b = a - a.mean(), b - b.mean()
    scale = math.sqrt(float((a**2).sum()) * float((b**2).sum()))
    observed = abs(float((a * b).sum()) / scale)
    block = max(1, BLOCK // len(x))
    for start in range(0, n, block):
        idx = resamples[start : start + block]
        px, py = x[idx], y[idx]
        parts.append(by_row(rows_ranked(px), rows_ranked(py)) if ranked else by_row(px, py))
        hits += int((np.abs(b[shuffles[start : start + block]] @ a / scale) >= observed - TIE).sum())
    return (*percentiles(np.concatenate(parts), detail["level"]), (hits + 1) / (n + 1))


def related_within(items: list, detail: dict) -> tuple:
    """Interval and p value of a correlation among the trials of an item: whole items are resampled, and
    one side is shuffled inside each item, the items with the fewest trials first."""
    n, seed = detail["resamples"], detail["seed"]
    parts = [np.array(item) for item in items]
    sums = np.array([[(p[:, 0] ** 2).sum(), (p[:, 1] ** 2).sum(), (p[:, 0] * p[:, 1]).sum()] for p in parts])
    observed = abs(sums[:, 2].sum() / math.sqrt(sums[:, 0].sum() * sums[:, 1].sum()))
    rng, draws = np.random.default_rng(seed), []
    block = max(1, BLOCK // len(parts))
    for start in range(0, n, block):
        idx = rng.integers(0, len(parts), size=(min(block, n - start), len(parts)))
        sxx, syy, sxy = (sums[:, c][idx].sum(axis=1) for c in range(3))
        with np.errstate(divide="ignore", invalid="ignore"):
            draws.append(np.where((sxx == 0) | (syy == 0), np.nan, sxy / np.sqrt(sxx * syy)))
    shuffle, total = np.random.default_rng([seed, 1]), np.zeros(n)
    for size in sorted({len(p) for p in parts}):
        same = [p for p in parts if len(p) == size]
        x, y = np.array([p[:, 0] for p in same]), np.array([p[:, 1] for p in same])
        block = max(1, BLOCK // x.size)
        for start in range(0, n, block):
            b = min(block, n - start)
            order = shuffle.permuted(np.tile(np.arange(size), (b * len(same), 1)), axis=1)
            moved = np.take_along_axis(np.tile(y, (b, 1)), order, axis=1).reshape(b, len(same), size)
            total[start : start + b] += (moved * x).sum(axis=(1, 2))
    scale = math.sqrt(sums[:, 0].sum() * sums[:, 1].sum())
    hits = int((np.abs(total / scale) >= observed - TIE).sum())
    return (*percentiles(np.clip(np.concatenate(draws), -1, 1), detail["level"]), (hits + 1) / (n + 1))


def correlation(measured: Any, row: dict, draws: Draws) -> dict:
    out, detail = measured.recompute(row), row["detail"]
    if detail["refused"]:
        return out
    if detail["within"]:
        low, high, p = related_within(measured.among(row), detail)
    else:
        xs, ys = measured.pairs(row)
        low, high, p = related(np.array(xs), np.array(ys), detail, draws)
    return dict(out, ci_low=low, ci_high=high, p_value=p)


def full(verify: Any, all_trials: list[dict], row: dict, failure_scores: dict) -> dict:
    """Every field of one result."""
    out, detail = verify.recompute(all_trials, row, failure_scores), row["detail"]
    if not out["n"] or {"p_value", "ci_low"} <= out.keys():
        return out
    if row["kind"] == "heterogeneity":
        diffs = verify.by_dataset(all_trials, row, failure_scores)
        return dict(out, p_value=between_datasets(diffs, detail["resamples"], detail["seed"]))
    if verify.is_rate(row):
        by_unit = verify.unit_values(all_trials, row, detail["arms"][0], failure_scores)
        x = np.array([by_unit[u] for u in sorted(by_unit)])
    else:
        x = np.array(verify.differences(all_trials, row, failure_scores)[0])
        if detail["test"] == "tost":
            out["ci_low"], out["ci_high"], out["p_value"] = equivalence(x, detail["margin"], detail["level"])
            return out
        if "p_value" not in out:
            out["p_value"] = sampled_sign_flip(x, detail["resamples"], detail["seed"], detail["sided"])
    # Identical units give a point, which is no statement of certainty: no interval then.
    spread = float(np.ptp(x)) != 0
    low, high = bootstrap(x, detail["resamples"], detail["seed"], detail["level"]) if spread else (None, None)
    return dict(out, ci_low=low, ci_high=high)


def main() -> int:
    verify = load_verify()
    stage = verify.read_json(HERE, "stage.json")
    if stage["blinded"]:
        print("The outcomes of this stage are closed: there is nothing to recompute.")
        return 0
    all_trials = [verify.light(t) for t in verify.trials(HERE)]
    manifest = verify.read_json(HERE, "protocol", "manifest.json")
    failure_scores = manifest["params"].get("failure_scores") or {}
    found = verify.read_json(HERE, "results.json")["results"]
    print("Data class: {}".format(stage["data_class_text"]))
    different, measured, draws = 0, verify.Measured(all_trials, manifest), Draws()
    for row in found:
        if row["kind"] == "correlation":
            again = correlation(measured, row, draws)
        else:
            again = full(verify, all_trials, row, failure_scores)
        off = {k: (row[k], v) for k, v in again.items() if not verify.same(row[k], v)}
        for field, (stored, value) in off.items():
            print(
                "FAIL  {} ({}): {} is {}, recomputed {}".format(
                    row["contrast"], row["model_key"], field, stored, value
                )
            )
        different += bool(off)
    print(f"{len(found)} results recomputed from the CSV files, {different} differ")
    return 1 if different else 0


if __name__ == "__main__":
    sys.exit(main())
