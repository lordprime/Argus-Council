"""Check the evidence of several rounds together. Needs Python 3.9 or newer and nothing else:

    python3 -I rounds/verify_rounds.py

It runs the ``verify.py`` of every round, then works out again, from the CSV files of the rounds, each
number that ``rounds/summary.json`` sets side by side: the estimate of every round, their mean, lowest,
highest and standard deviation, and the agreement between rounds on the same items (ICC, point estimate).
Exit code 0: everything holds. 1: something does not, and the text says what.

Rounds are compared here and never added up into a larger sample.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
from typing import Any

sys.dont_write_bytecode = True  # a __pycache__ folder would count as an added file
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SUMS = "SHA256SUMS"


def read(path: str) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load(path: str) -> Any:
    """A round's own verify.py, whose functions read its tables."""
    spec = importlib.util.spec_from_file_location("verify", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def same(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is b
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


# ---------------------------------------------------------------- the numbers
def spread(values: list) -> dict:
    """Mean, lowest, highest and standard deviation (n - 1) of one number per round."""
    if not values:
        return {"mean": None, "low": None, "high": None, "sd": None}
    mean = math.fsum(values) / len(values)
    sd = None
    if len(values) > 1:
        sd = math.sqrt(math.fsum((v - mean) ** 2 for v in values) / (len(values) - 1))
    return {"mean": mean, "low": min(values), "high": max(values), "sd": sd}


def icc(table: list) -> float | None:
    """ICC(2,1), two-way random effects, absolute agreement (Shrout and Fleiss 1979), from the mean
    squares. A row is a unit and a column a round."""
    n, k = len(table), len(table[0])
    grand = math.fsum(v for row in table for v in row) / (n * k)
    by_unit = [math.fsum(row) / k for row in table]
    by_round = [math.fsum(row[j] for row in table) / n for j in range(k)]
    units = k * math.fsum((m - grand) ** 2 for m in by_unit) / (n - 1)
    rounds = n * math.fsum((m - grand) ** 2 for m in by_round) / (k - 1)
    rest = math.fsum(
        (table[i][j] - by_unit[i] - by_round[j] + grand) ** 2 for i in range(n) for j in range(k)
    ) / ((n - 1) * (k - 1))
    below = units + (k - 1) * rest + k * (rounds - rest) / n
    return (units - rest) / below if abs(below) > 1e-12 else None


def rounds_hash(hashes: list) -> str:
    return hashlib.sha256("\n".join(hashes).encode()).hexdigest()


# ---------------------------------------------------------------- the rounds
class Round:
    def __init__(self, about: dict) -> None:
        self.about, self.root = about, os.path.join(ROOT, about["folder"])
        self.verify = load(os.path.join(self.root, "verify.py"))
        self.trials = [self.verify.light(t) for t in self.verify.trials(self.root)]
        manifest = read(os.path.join(self.root, "protocol", "manifest.json"))
        self.failure_scores = manifest["params"].get("failure_scores") or {}
        self.results = {
            (r["kind"], r["contrast"], r["model_key"]): r
            for r in read(os.path.join(self.root, "results.json"))["results"]
        }

    def result(self, contrast: dict) -> dict:
        found = self.results.get((contrast["kind"], contrast["contrast"], contrast["model_key"]))
        if found is None:
            raise ValueError("{} has no result {}".format(self.about["folder"], contrast["contrast"]))
        return found

    def units(self, query: dict, row: dict) -> dict:
        """Each unit's value, under the name it has within its round."""
        like = {"query": query, "detail": {"derived": row["derived"], "oracles": row["oracles"]}}
        found = self.verify.unit_values(self.trials, like, row["condition"], self.failure_scores)
        return {unit.split("/", 2)[2]: value for unit, value in found.items()}


def check_files(problems: list) -> None:
    with open(os.path.join(HERE, SUMS), encoding="utf-8") as f:
        listed = {m.group(2): m.group(1) for m in re.finditer(r"([0-9a-f]{64})  (\S.*)\n", f.read())}
    there = {name for name in os.listdir(HERE) if name != SUMS}
    problems += [f"rounds/{name}: not part of the bundle (added)" for name in sorted(there - set(listed))]
    problems += [f"rounds/{name}: missing" for name in sorted(set(listed) - there)]
    for name in sorted(there & set(listed)):
        with open(os.path.join(HERE, name), "rb") as f:
            if hashlib.sha256(f.read()).hexdigest() != listed[name]:
                problems.append(f"rounds/{name}: changed, its SHA-256 is not the listed one")


def run_verify(about: dict, problems: list) -> None:
    script = os.path.join(ROOT, about["folder"], "verify.py")
    done = subprocess.run([sys.executable, "-I", script], capture_output=True, check=False)  # noqa: S603
    lines = done.stdout.decode("utf-8", "replace").splitlines()
    print("{}: {}".format(about["folder"], lines[-1] if lines else "verify.py said nothing"))
    failed = [line for line in lines if line.startswith("FAIL")]
    problems += ["{}: {}".format(about["folder"], line[4:].strip()) for line in failed]
    if done.returncode and not failed:
        problems.append("{}: verify.py ended with code {}".format(about["folder"], done.returncode))


def check_contrasts(summary: dict, rounds: dict, problems: list) -> int:
    checked = 0
    for c in summary["contrasts"]:
        name = "{} ({})".format(c["contrast"], c["model_key"])
        values, hashes = [], []
        for one in c["rounds"]:
            r = rounds[one["round"]]
            stored = r.result(c)
            again = r.verify.recompute(r.trials, stored, r.failure_scores)
            for field in ("estimate", "n"):
                if not same(again[field], one[field]):
                    text = "{} in round {}: {} is {}, recomputed {}"
                    problems.append(text.format(name, one["round"], field, one[field], again[field]))
            if one["data_class"] != r.about["data_class"]:
                problems.append("{}: round {} has another data class".format(name, one["round"]))
            hashes.append(r.verify.set_hash(r.trials, stored["query"]))
            if again["estimate"] is not None:
                values.append(again["estimate"])
        for field, value in spread(values).items():
            checked += 1
            if not same(value, c[field]):
                problems.append(f"{name}: {field} is {c[field]}, recomputed {value}")
        if rounds_hash(hashes) != c["trial_set_hash"]:
            problems.append(f"{name}: rests on other trials than the ones here")
    return checked


def check_agreement(summary: dict, rounds: dict, problems: list) -> int:
    checked = 0
    for a in summary["agreement"]:
        if a["icc"] is None:
            continue
        name = "agreement on {} in {} ({})".format(a["outcome"], a["condition"], a["model_key"])
        by_round = [rounds[one["round"]].units(one["query"], a) for one in a["rounds"]]
        shared = sorted(set.intersection(*(set(v) for v in by_round)))
        again = icc([[v[u] for v in by_round] for u in shared])
        checked += 1
        if len(shared) != a["units"] or not same(again, a["icc"]):
            text = "{}: {} over {} units, recomputed {} over {}"
            problems.append(text.format(name, a["icc"], a["units"], again, len(shared)))
    return checked


def check_table(summary: dict, problems: list) -> None:
    """summary.csv says what summary.json says."""
    with open(os.path.join(HERE, "summary.csv"), encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f, strict=True))
    wanted = [(c, one) for c in summary["contrasts"] for one in c["rounds"]]
    if len(rows) != len(wanted):
        problems.append("rounds/summary.csv: another number of rows than summary.json")
        return
    for row, (c, one) in zip(rows, wanted):  # noqa: B905 (Python 3.9)
        numbers = {**{k: one[k] for k in ("estimate", "ci_low", "ci_high", "n")}, "mean": c["mean"]}
        read_ = {k: float(row[k]) if row[k] else None for k in numbers}
        if int(row["round"]) != one["round"] or any(not same(read_[k], v) for k, v in numbers.items()):
            problems.append("rounds/summary.csv: {}, round {} differs".format(c["contrast"], one["round"]))


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):  # a Windows console may not know every character
        sys.stdout.reconfigure(errors="replace")
    summary = read(os.path.join(HERE, "summary.json"))
    print("{}, {} rounds".format(summary["study"], len(summary["rounds"])))
    print("Data classes: {}\n".format("; ".join(summary["data_classes"])))
    problems: list = []
    check_files(problems)
    for about in summary["rounds"]:
        run_verify(about, problems)
    try:
        used = {one["round"] for c in summary["contrasts"] for one in c["rounds"]}
        rounds = {r["round"]: Round(r) for r in summary["rounds"] if r["round"] in used}
        spreads = check_contrasts(summary, rounds, problems)
        agreements = check_agreement(summary, rounds, problems)
        check_table(summary, problems)
        if used:
            print(
                f"\n{spreads} numbers of the spread and {agreements} agreements recomputed from the CSV files"
            )
        else:
            print("\nThere is no summary in this bundle: rounds/README.txt says why")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error) as exc:
        problems.append(f"The summary cannot be checked any further: {type(exc).__name__}: {exc}")
    for text in problems:
        print("FAIL  " + text)
    print("The rounds do NOT hold." if problems else "The rounds hold.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
