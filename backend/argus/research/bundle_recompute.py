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


def full(verify: Any, all_trials: list[dict], row: dict, failure_scores: dict) -> dict:
    """Every field of one result."""
    out, detail = verify.recompute(all_trials, row, failure_scores), row["detail"]
    if not out["n"] or {"p_value", "ci_low"} <= out.keys():
        return out
    if row["kind"] == "descriptive":
        by_unit = verify.unit_values(all_trials, row["query"], row["query"]["arms"][0], failure_scores)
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
    different = 0
    for row in found:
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
