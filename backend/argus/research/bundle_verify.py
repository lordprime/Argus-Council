"""Check an evidence bundle. Needs Python 3.9 or newer and nothing else:

    python3 -I verify.py

Run it from any folder; it reads the folder it lies in, changes nothing and opens no connection.
Exit code 0: everything that can be checked holds. 1: something does not, and the text says what.

It checks the sum of every file, that no file was added or removed, the hash of every trial and the
chain over them, the hash of the protocol and of every prompt and output, and it works the rates, the
exact tests and the correlations out again from the trials, attempts and scores in data/. Texts that
were changed before the export (a key, a host name, an item of a gated dataset) are counted and named:
their hashes are of the original and cannot be recomputed here.

A file that checks itself proves only that nothing broke on the way. Compare the head hash and the
protocol hash it prints with the ones posted outside, and this file with the one in the repository.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import stat
import sys
from collections.abc import Iterable, Iterator
from datetime import datetime
from typing import Any

Row = dict  # one row of a CSV file, or one object of a JSON file
SUMS = "SHA256SUMS"
MARKS = ("[REDACTED]", "[HOST]", "[USER]", "[WITHHELD")
EXACT_PATTERNS = 10_000  # a sign-flip test with more patterns than this is drawn at random
Z95 = 1.959963984540054

# What a trial's row hash covers (argus.research.record).
TRIAL = (
    "unit world arm provider model replicate seed data_seed order_index data_class state failure "
    "cost_usd usage output_sha256"
).split()
LABELS = ("dataset", "stratum")  # covered where a trial has them
ATTEMPT = "number outcome category commit cost_usd usage served_models detail output_sha256".split()
SCORE = "metric value oracle oracle_version detail".split()

INT = set("order_index replicate seed data_seed attempts number attempt".split())
FLOAT = {"cost_usd", "value"}
JSON = {"usage", "served_models", "detail"}
NULL = {"failure", "output_sha256", "category", "error", "started_at", "finished_at", "row_hash", "value"}

# What the Lab records about any trial, and the design's factors with the column that has their level.
BUILT_IN = "cost tokens tokens_in tokens_out seconds attempts failed".split()
FACTORS = {
    "dataset": "dataset",
    "world": "world",
    "stratum": "stratum",
    "model": "model_key",
    "condition": "arm",
}
RESERVED = "round order_index unit arm model_key replicate data_class disagreement".split()

csv.field_size_limit(2**31 - 1)


# ---------------------------------------------------------------- reading
def cell(name: str, text: str) -> Any:
    """One CSV cell as it was in the database. A text that a spreadsheet would run as a formula has
    an apostrophe in front, and so has a text that begins with an apostrophe."""
    if text == "" and (name in NULL or name in INT or name in FLOAT):
        return None
    if name in INT:
        return int(text)
    if name in FLOAT:
        return float(text)
    if name in JSON:
        return json.loads(text)
    return text[1:] if text.startswith("'") else text


def rows(root: str, name: str) -> Iterator[Row]:
    with open(os.path.join(root, "data", name + ".csv"), encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f, strict=True):
            yield {k: cell(k, v) for k, v in row.items()}


def grouped(source: Iterator[Row]) -> Iterator[tuple]:
    """Rows of attempts or scores by trial. Every table is in the order the trials were planned."""
    held, key = [], None
    for row in source:
        if key is not None and row["order_index"] != key:
            yield key, held
            held = []
        key = row["order_index"]
        held.append(row)
    if held:
        yield key, held


class Joined:
    """Hands out the group of a trial, and remembers groups that belong to none."""

    def __init__(self, source):
        self.source, self.ahead, self.orphans = grouped(iter(source)), None, []

    def take(self, order):
        while True:
            if self.ahead is None:
                self.ahead = next(self.source, None)
            if self.ahead is None or self.ahead[0] > order:
                return []
            key, group = self.ahead
            self.ahead = None
            if key == order:
                return group
            self.orphans.append(key)

    def finish(self):
        if self.ahead is not None:
            self.orphans.append(self.ahead[0])
        return self.orphans + [key for key, _ in self.source]


def read_json(root: str, *path: str) -> Any:
    with open(os.path.join(root, *path), encoding="utf-8") as f:
        return json.load(f)


def trials(root: str, blinded: bool = False) -> Iterator[Row]:
    """Every trial with its attempts and scores, one at a time."""
    attempts = Joined(rows(root, "attempts"))
    scores = Joined([] if blinded else rows(root, "scores"))
    for t in rows(root, "trials"):
        t["_attempts"] = attempts.take(t["order_index"])
        t["_scores"] = scores.take(t["order_index"])
        yield t
    if attempts.finish() or scores.finish():
        raise ValueError("data/attempts.csv or data/scores.csv has rows of a trial that is not in trials.csv")


def light(t: Row) -> Row:
    """What the results need of a trial: its identity and the scores of its last scored attempt."""
    out = {k: v for k, v in t.items() if not k.startswith("_") and k != "usage"}
    last = max((s["attempt"] for s in t["_scores"]), default=None)
    out["scores"] = [
        (s["metric"], s["oracle"], s["oracle_version"], s["value"])
        for s in t["_scores"]
        if s["attempt"] == last
    ]
    out["built_in"] = built_in(t)
    said = next((a["detail"].get("measures") for a in t["_attempts"] if a["number"] == last), None)
    out["recorded"] = {k: number(v) for k, v in (said if isinstance(said, dict) else {}).items()}
    return out


def number(value: Any) -> float | None:
    """A recorded number, or None: a text or a list is no number."""
    if not isinstance(value, (bool, int, float)) or not math.isfinite(value):
        return None
    return float(value)


def built_in(t: Row) -> Row:
    """What the Lab itself recorded about a trial. Its last attempt gives the seconds."""
    read, written = number(t["usage"].get("input_tokens")), number(t["usage"].get("output_tokens"))
    out = {
        "cost": number(t["cost_usd"]),
        "tokens": None if read is None or written is None else read + written,
        "tokens_in": read,
        "tokens_out": written,
        "seconds": None,
        "attempts": number(t["attempts"]),
        "failed": float(bool(t["failure"])),
    }
    last = max(t["_attempts"], key=lambda a: a["number"], default=None)
    if last is not None and last["started_at"] and last["finished_at"]:
        took = datetime.fromisoformat(last["finished_at"]) - datetime.fromisoformat(last["started_at"])
        out["seconds"] = took.total_seconds()
    return out


# ---------------------------------------------------------------- hashes
def sha256(data: str | bytes) -> str:
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def plain(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def row_hash(trial: Row, attempts: Iterable[Row], scores: Iterable[Row]) -> str:
    body = {f: plain(trial[f]) for f in TRIAL}
    body.update({f: trial[f] for f in LABELS if trial.get(f)})
    body["finished_at"] = trial["finished_at"]
    body["attempts"] = sorted(
        ({f: plain(a[f]) for f in ATTEMPT} for a in attempts), key=lambda a: a["number"]
    )
    body["scores"] = sorted(
        ({f: plain(s[f]) for f in SCORE} for s in scores),
        key=lambda s: (s["metric"], s["oracle"], s["oracle_version"]),
    )
    return sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


def chain_start(stage: Row) -> str:
    return sha256(
        "argus-lab|{stage}|r{repeat}|{planned}|{settings_hash}".format(
            stage=stage["stage"],
            repeat=stage["repeat"],
            planned=stage["planned"],
            settings_hash=stage["settings_hash"],
        )
    )


def chain(head: str, trial: Any) -> str:
    if trial["row_hash"] is None:
        return head
    return sha256("{}|{}|{}".format(head, trial["order_index"], trial["row_hash"]))


def changed_fields(row: Row, covered: Iterable[str]) -> list[str]:
    """Fields of a row that the export changed and its hash covers."""
    return [f for f in row["redacted"].split(";") if f in covered]


def selected(all_trials: Iterable[Row], query: Row) -> list[Row]:
    return [
        t
        for t in all_trials
        if t["arm"] in query["arms"]
        and query["model_key"] in ("all", t["model_key"])
        and query.get("world") in (None, t["world"])
        and query.get("dataset") in (None, t["dataset"])
    ]


def set_hash(all_trials: Iterable[Row], query: Row) -> str:
    """The hash of the trials behind one result (argus.research.results.trial_set_hash)."""
    out, metrics = [], {query.get("metric"), *query.get("decided_by", ()), *query.get("metrics", ())}
    for t in selected(all_trials, query):
        wanted = [list(s) for s in t["scores"] if s[0] in metrics]
        out.append(
            json.dumps(
                [
                    [t["unit"], t["world"], t["arm"], t["model_key"], t["replicate"], t["data_class"]],
                    [t["state"], t["failure"], t["output_sha256"], t["row_hash"]],
                    sorted(wanted, key=json.dumps),
                ],
                separators=(",", ":"),
                ensure_ascii=False,
            )
        )
    return sha256("\n".join(sorted(out)))


# ---------------------------------------------------------------- results, from the trials
def outcome_value(t: Row, metric: str, oracle: str | None, failure_scores: Row) -> float | None:
    """A done trial's value. A failed one is worth what the protocol says, else what its oracle gave,
    else 0. It is never left out. A metric that is no outcome of the protocol (``oracle`` None) is what
    was stored."""
    if oracle is None:
        return next((s[3] for s in reversed(t["scores"]) if s[0] == metric), None)
    stored = [s[3] for s in t["scores"] if s[0] == metric and s[1] == oracle]
    value = stored[-1] if stored else None
    if t["failure"]:
        declared = failure_scores.get(metric)
        if declared is not None:
            return float(declared)
        return 0.0 if value is None else value
    return value


def mean(xs: list[float]) -> float:
    return sum(xs) / len(xs)


def arm_trials(all_trials: Iterable[Row], row: Row, arm: str, failure_scores: Row) -> list[Row]:
    """The trials of one condition. A derived one has none of its own: it is, for each unit and run, the
    trial of one of its sources, picked by a score."""
    query = row["query"]
    rule = row["detail"].get("derived", {}).get(arm)
    if rule is None:
        return selected(all_trials, dict(query, arms=[arm]))
    cells: dict[tuple, dict[str, Row]] = {}
    for t in selected(all_trials, dict(query, arms=rule["sources"])):
        cells.setdefault((t["unit"], t["model_key"], t["replicate"]), {})[t["arm"]] = t
    out, oracle = [], row["detail"]["oracles"].get(rule["metric"])
    for by_arm in cells.values():
        said = [
            outcome_value(t, rule["metric"], oracle, failure_scores)
            for t in by_arm.values()
            if t["state"] == "done"
        ]
        chosen = rule["then"] if rule["equals"] in said else rule["otherwise"]
        if said and chosen in by_arm:
            out.append(by_arm[chosen])
    return out


def recipe_values(all_trials: list[Row], row: Row, failure_scores: Row) -> dict[str, float]:
    """An estimate that only its study makes, as one number per unit: 1 where every term of ``plus``
    holds, less 1 where every term of ``minus`` does. A term is a condition, a metric and a value. Only
    units whose conditions in ``complete`` have all ended count, with their first run."""
    recipe, oracles = row["detail"]["recipe"], row["detail"]["oracles"]
    units: dict[str, dict[str, Row]] = {}
    for arm in recipe["complete"]:
        for t in arm_trials(all_trials, row, arm, failure_scores):
            if t["state"] == "done" and t["replicate"] == 0:
                units.setdefault(t["unit"], {})[arm] = t

    def hold(by_arm: dict[str, Row], terms: list) -> bool:
        return bool(terms) and all(
            outcome_value(by_arm[arm], metric, oracles.get(metric), failure_scores) == value
            for arm, metric, value in terms
        )

    return {
        unit: float(hold(by_arm, recipe["plus"])) - float(hold(by_arm, recipe["minus"]))
        for unit, by_arm in units.items()
        if len(by_arm) == len(recipe["complete"]) and ("only" not in recipe or hold(by_arm, recipe["only"]))
    }


def unit_values(all_trials: list[Row], row: Row, arm: str, failure_scores: Row) -> dict[str, float]:
    """Each unit's value in one condition: repeats of a model averaged first, then models."""
    if "recipe" in row["detail"]:
        return recipe_values(all_trials, row, failure_scores)
    query = row["query"]
    runs: dict[str, dict[str, list[float]]] = {}
    for t in arm_trials(all_trials, row, arm, failure_scores):
        if t["state"] != "done":
            continue
        value = outcome_value(t, query["metric"], query["oracle"], failure_scores)
        if value is not None:
            runs.setdefault(t["unit"], {}).setdefault(t["model_key"], []).append(value)
    return {unit: mean([mean(r) for r in by_model.values()]) for unit, by_model in runs.items()}


def mcnemar_exact(b: int, c: int, sided: str) -> float:
    """The exact binomial tail, in whole numbers."""
    n = b + c
    if n == 0:
        return 1.0
    k = b if sided == "one" else max(b, c)
    tail = sum(math.comb(n, i) for i in range(k, n + 1))
    return min(1.0, (tail if sided == "one" else 2 * tail) / 2**n)


def sign_flip_exact(diffs: list[float], sided: str) -> float | None:
    """Every sign pattern counted, or None when there are too many."""
    terms = [d / len(diffs) for d in diffs]
    observed, moving = sum(terms), [t for t in terms if t != 0]
    if not moving:
        return 1.0
    if 2 ** len(moving) > EXACT_PATTERNS:
        return None
    sums = [0.0]
    for t in moving:
        sums = [s + t for s in sums] + [s - t for s in sums]
    eps = 1e-9 * sum(abs(t) for t in moving)
    if sided == "one":
        return sum(s >= observed - eps for s in sums) / len(sums)
    return sum(abs(s) >= abs(observed) - eps for s in sums) / len(sums)


def wilson(k: float, n: int) -> tuple[float, float]:
    p, z2 = min(max(k / n, 0.0), 1.0), Z95 * Z95
    denom = 1.0 + z2 / n
    centre = (p + z2 / (2.0 * n)) / denom
    half = Z95 * math.sqrt(p * (1.0 - p) / n + z2 / (4.0 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def differences(all_trials: list[Row], row: Row, failure_scores: Row) -> tuple[list[float], bool]:
    """The paired differences behind a contrast, in the order of the units, and whether every value
    is 0 or 1."""
    first, second = (unit_values(all_trials, row, arm, failure_scores) for arm in row["detail"]["arms"])
    both = sorted(first.keys() & second.keys())
    binary = all(v in (0.0, 1.0) for u in both for v in (first[u], second[u]))
    return [first[u] - second[u] for u in both], binary


def by_dataset(all_trials: list[Row], row: Row, failure_scores: Row) -> list[tuple[str, str, str, float]]:
    """World, dataset, unit and paired difference of every unit with both conditions, in that order."""
    first, second = (unit_values(all_trials, row, arm, failure_scores) for arm in row["detail"]["arms"])
    place = {t["unit"]: (t["world"], t["dataset"], t["unit"]) for t in all_trials if t["dataset"]}
    units = sorted(place[u] for u in first.keys() & second.keys() if u in place)
    return [(world, dataset, u, first[u] - second[u]) for world, dataset, u in units]


def heterogeneity(all_trials: list[Row], row: Row, failure_scores: Row) -> Row:
    """How much the effect differs between datasets: the standard deviation of their mean differences,
    weighted by units. Its permutation test is in recompute.py."""
    diffs = by_dataset(all_trials, row, failure_scores)
    parts: dict[str, list[float]] = {}
    worlds: dict[str, set[str]] = {}
    for world, dataset, _, d in diffs:
        parts.setdefault(dataset, []).append(d)
        worlds.setdefault(world, set()).add(dataset)
    out: Row = {"n": len(diffs), "estimate": None, "ci_low": None, "ci_high": None}
    if len(parts) < 2:
        return dict(out, p_value=None)
    whole = mean([d for *_, d in diffs])
    out["estimate"] = math.sqrt(sum(len(v) * (mean(v) - whole) ** 2 for v in parts.values()) / len(diffs))
    if all(len(names) < 2 for names in worlds.values()):
        out["p_value"] = None  # nothing can be shuffled within a world
    return out


def same_parts(all_trials: list[Row], row: Row, failure_scores: Row) -> bool:
    """Do the effects listed for each dataset come out of the scores again?"""
    parts: dict[str, list[float]] = {}
    for _, dataset, _, d in by_dataset(all_trials, row, failure_scores):
        parts.setdefault(dataset, []).append(d)
    given = {d["dataset"]: d for d in row["detail"]["datasets"]}
    if len(parts) < 2:
        return not given
    return given.keys() == parts.keys() and all(
        given[k]["n"] == len(v) and same(given[k]["estimate"], mean(v)) for k, v in parts.items()
    )


def is_rate(row: Row) -> bool:
    return row["kind"] == "descriptive" or (row["kind"] == "by_dataset" and "test" not in row["detail"])


def recompute(all_trials: list[Row], row: Row, failure_scores: Row) -> Row:
    """The numbers of one result that whole numbers and square roots give. What is missing here
    (bootstrap intervals, sampled permutations, t tests) is in recompute.py."""
    if row["kind"] == "heterogeneity":
        return heterogeneity(all_trials, row, failure_scores)
    if is_rate(row):
        by_unit = unit_values(all_trials, row, row["detail"]["arms"][0], failure_scores)
        values = [by_unit[u] for u in sorted(by_unit)]
        out = {"n": len(values), "estimate": mean(values) if values else None, "p_value": None}
        if not values:
            return dict(out, ci_low=None, ci_high=None)
        if "k" in row["detail"]:
            out["ci_low"], out["ci_high"] = wilson(sum(values), len(values))
        return out
    diffs, binary = differences(all_trials, row, failure_scores)
    out = {"n": len(diffs), "estimate": mean(diffs) if diffs else None}
    if not diffs:
        return dict(out, p_value=None, ci_low=None, ci_high=None)
    test, sided = row["detail"]["test"], row["detail"]["sided"]
    if test == "mcnemar_exact" and binary:
        out["p_value"] = mcnemar_exact(sum(d > 0 for d in diffs), sum(d < 0 for d in diffs), sided)
    elif test != "tost":
        p = sign_flip_exact(diffs, sided)
        if p is not None:
            out["p_value"] = p
    return out


# ---------------------------------------------------------------- correlations, from the trials
def tidy(value: float) -> float:
    """An average to twelve digits: added up in another order it is the same number, and ties with it."""
    return float(f"{value:.12g}")


def ranks(xs: list[float]) -> list[float]:
    """Average ranks; ties share theirs."""
    order, out, at = sorted(range(len(xs)), key=lambda i: xs[i]), [0.0] * len(xs), 0
    while at < len(order):
        end = at
        while end + 1 < len(order) and xs[order[end + 1]] == xs[order[at]]:
            end += 1
        for i in order[at : end + 1]:
            out[i] = (at + end) / 2 + 1
        at = end + 1
    return out


def pearson(xs: list[float], ys: list[float]) -> float:
    mx, my = math.fsum(xs) / len(xs), math.fsum(ys) / len(ys)
    sxy = math.fsum((x - mx) * (y - my) for x, y in zip(xs, ys))  # noqa: B905 (Python 3.9)
    sxx, syy = math.fsum((x - mx) ** 2 for x in xs), math.fsum((y - my) ** 2 for y in ys)
    return min(1.0, max(-1.0, sxy / math.sqrt(sxx * syy)))


class Measured:
    """Every number there is about the finished trials (data/measures.csv has the same), and the points
    of a correlation made from them."""

    def __init__(self, all_trials: list[Row], manifest: Row):
        outcomes, declared = manifest["outcomes"], manifest["params"].get("failure_scores") or {}
        self.done = [t for t in all_trials if t["state"] == "done"]
        other = sorted({s[0] for t in self.done for s in t["scores"]} - set(outcomes))
        taken = {*outcomes, *other, *BUILT_IN, *FACTORS, *RESERVED}
        self.values: list[dict[str, float | None]] = []
        recorded = set()
        for t in self.done:
            row = {k: v for k, v in t["built_in"].items() if k not in outcomes and k not in other}
            for name, o in outcomes.items():
                here = o.get("world") in (None, t["world"])
                row[name] = outcome_value(t, name, o["oracle"], declared) if here else None
            for name in other:
                row[name] = outcome_value(t, name, None, declared)
            for name, value in t["recorded"].items():
                if value is not None:
                    name = "recorded:" + name if name in taken or "=" in name else name
                    recorded.add(name)
                    row[name] = value
            self.values.append(row)
        self.names = [*outcomes, *other]
        self.names += [n for n in BUILT_IN if n not in self.names]
        self.names += sorted(recorded)
        self._rows: dict[str, list[int]] = {}
        self._points: dict[tuple, dict[str, float]] = {}

    def rows(self, query: Row) -> list[int]:
        key = json.dumps(query, sort_keys=True)
        if key not in self._rows:
            wanted = {t["order_index"] for t in selected(self.done, query)}
            self._rows[key] = [i for i, t in enumerate(self.done) if t["order_index"] in wanted]
        return self._rows[key]

    def level(self, i: int, factor: str) -> str:
        t = self.done[i]
        return t["dataset"] or t["world"] if factor == "dataset" else t[FACTORS[factor]]

    def value(self, i: int, name: str) -> float | None:
        """A trial's number, or 1 and 0 for whether it has a level ("dataset=gsm8k")."""
        if name in self.names:
            return self.values[i].get(name)
        factor, _, level = name.partition("=")
        own = self.level(i, factor)
        return float(own == level) if own else None

    def points(self, query: Row, name: str, points: str, of: str | None) -> dict[str, float]:
        """One value per item, dataset, model or condition. An item's is the mean of its trials,
        replicates first, then models, then conditions; the others are the mean of their items."""
        key = (json.dumps(query, sort_keys=True), name, points, of)
        if key in self._points:
            return self._points[key]
        spread = name == "disagreement" and name not in self.names
        runs: dict[tuple[str, str], dict[str, dict[str, list[float]]]] = {}
        for i in self.rows(query):
            value = self.value(i, of if spread and of else name)
            if value is not None:
                t = self.done[i]
                item = ("" if points == "item" else self.level(i, points), t["unit"])
                runs.setdefault(item, {}).setdefault(t["arm"], {}).setdefault(t["model_key"], []).append(
                    value
                )
        items: dict[tuple[str, str], float] = {}
        for item, arms in runs.items():
            flat = [v for models in arms.values() for reps in models.values() for v in reps]
            if not spread:
                items[item] = mean(
                    [mean([mean(reps) for reps in models.values()]) for models in arms.values()]
                )
            elif len(flat) > 1:
                items[item] = 1 - abs(2 * mean(flat) - 1)
        if points == "item":
            out = {unit: tidy(v) for (_, unit), v in items.items()}
        else:
            levels: dict[str, list[float]] = {}
            for (level, _), v in items.items():
                levels.setdefault(level, []).append(v)
            out = {level: tidy(mean(vs)) for level, vs in levels.items()}
        self._points[key] = out
        return out

    def pairs(self, row: Row) -> tuple[list[float], list[float]]:
        """The two columns of a correlation with one value per point, in the order of the points."""
        d = row["detail"]
        x, y = (self.points(row["query"], d[k], d["points"], d["disagreement_of"]) for k in ("x", "y"))
        both = sorted(x.keys() & y.keys())
        return [x[k] for k in both], [y[k] for k in both]

    def among(self, row: Row) -> list[list[tuple[float, float]]]:
        """The two values of every trial, less their item's mean, item by item. An item with one trial
        that has both says nothing here."""
        d = row["detail"]
        items: dict[str, list[tuple[float, float]]] = {}
        for i in self.rows(row["query"]):
            x, y = self.value(i, d["x"]), self.value(i, d["y"])
            if x is not None and y is not None:
                items.setdefault(self.done[i]["unit"], []).append((x, y))
        return [
            list(zip(*(centred([t[side] for t in items[u]]) for side in (0, 1))))  # noqa: B905
            for u in sorted(items)
            if len(items[u]) > 1
        ]

    def recompute(self, row: Row) -> Row:
        """The coefficient and its number of points. Interval and p value are in recompute.py."""
        d = row["detail"]
        if d["refused"]:
            return dict.fromkeys(("estimate", "ci_low", "ci_high", "p_value", "p_adjusted"))
        if d["within"]:
            items = self.among(row)
            xs, ys = ([t[side] for item in items for t in item] for side in (0, 1))
            return {"n": len(items), "estimate": pearson(xs, ys)}
        xs, ys = self.pairs(row)
        if d["method"] == "spearman":
            return {"n": len(xs), "estimate": pearson(ranks(xs), ranks(ys))}
        return {"n": len(xs), "estimate": pearson(xs, ys)}


def centred(xs: list[float]) -> list[float]:
    if min(xs) == max(xs):
        return [0.0] * len(xs)
    middle = mean(xs)
    return [x - middle for x in xs]


def adjusted(ps: list[float], name: str) -> list[float]:
    """Holm's or Benjamini-Hochberg's adjustment, in the order given."""
    m, out, running = len(ps), [1.0] * len(ps), 0.0
    if name == "Holm":
        for rank, i in enumerate(sorted(range(m), key=lambda i: ps[i])):
            running = max(running, min(1.0, (m - rank) * ps[i]))
            out[i] = running
        return out
    if name == "Benjamini-Hochberg":
        running = 1.0
        for place, i in enumerate(sorted(range(m), key=lambda i: ps[i], reverse=True)):
            running = min(running, ps[i] * m / (m - place))
            out[i] = running
        return out
    return list(ps)


def same(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return a is b
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)


# ---------------------------------------------------------------- the checks
class Report:
    def __init__(self):
        self.good, self.bad, self.notes = [], [], []

    def say(self, problems, passed):
        """Record the problems of one check, or the sentence that says it passed."""
        self.bad += problems[:20]
        if len(problems) > 20:
            self.bad.append(f"... and {len(problems) - 20} more like the last")
        if not problems:
            self.good.append(passed)


def file_sum(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_files(root: str, report: Report) -> None:
    with open(os.path.join(root, SUMS), "rb") as f:
        raw = f.read()
    listed, problems = {}, []
    for line in raw.decode("utf-8", "replace").splitlines():
        m = re.fullmatch(r"([0-9a-f]{64})  (\S.*)", line)
        if m is None or m.group(2) in listed:
            problems.append("SHA256SUMS: a line is damaged")
        else:
            listed[m.group(2)] = m.group(1)
    if "".join(f"{listed[p]}  {p}\n" for p in sorted(listed)).encode() != raw and not problems:
        problems.append("SHA256SUMS: not written the way the export writes it")
    found = set()
    for folder, dirs, files in os.walk(root):
        for name in files + [d for d in dirs if os.path.islink(os.path.join(folder, d))]:
            path = os.path.join(folder, name)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if rel == SUMS:
                continue
            found.add(rel)
            if rel not in listed:
                problems.append(f"{rel}: not part of the bundle (added)")
            elif not stat.S_ISREG(os.lstat(path).st_mode):
                problems.append(f"{rel}: not a regular file")
            elif file_sum(path) != listed[rel]:
                problems.append(f"{rel}: changed, its SHA-256 is not the listed one")
    problems += [f"{rel}: missing" for rel in sorted(set(listed) - found)]
    report.say(problems, f"Files: {len(found)} files, all with the listed SHA-256, none added")


def check_protocol(root: str, report: Report) -> Row:
    protocol = read_json(root, "protocol", "protocol.json")
    with open(os.path.join(root, "protocol", "manifest.canonical.json"), "rb") as f:
        text = f.read()
    problems = []
    if json.loads(text) != read_json(root, "protocol", "manifest.json"):
        problems.append("protocol: the readable manifest is not the canonical one")
    if protocol["redacted"]:
        if not any(m.encode() in text for m in MARKS):
            problems.append("protocol: said to be redacted, but nothing in it is")
        report.notes.append(
            "The protocol's hash cannot be recomputed: {} was redacted before the export. The hash "
            "given is of the original.".format(", ".join(protocol["redacted"]))
        )
        passed = "Protocol: hash of the original kept, NOT recomputed (redacted)"
    else:
        if sha256(text) != protocol["sha256"]:
            problems.append("protocol: the manifest does not have the protocol's hash")
        passed = "Protocol: the manifest has the hash {}".format(protocol["sha256"])
    for p in protocol["prompts"]:
        if p["file"] is None or p["redacted"]:
            why = "was redacted" if p["redacted"] else "is no longer the text the protocol names"
            report.notes.append("Prompt template {} {}.".format(p["name"], why))
            continue
        with open(os.path.join(root, *p["file"].split("/")), "rb") as f:
            if sha256(f.read()) != p["sha256"]:
                problems.append("protocol: prompt template {} does not have its hash".format(p["name"]))
    report.say(problems, passed)
    return protocol


def check_trials(root: str, stage: Row, report: Report) -> tuple[list[Row], dict[str, set[str]]]:
    """Row hashes, the chain over them and what each trial says about itself."""
    kept: list[Row] = []
    problems: list[str] = []
    unchecked: list[int] = []
    fields: dict[str, int] = {}
    head, blinded, checked = chain_start(stage), stage["blinded"], 0
    wanted: dict[str, set[str]] = {"output": set(), "prompt": set()}
    for t in trials(root, blinded):
        name = "trial {}".format(t["order_index"])
        if t["data_class"] != stage["data_class"]:
            problems.append("{}: data class {}".format(name, t["data_class"]))
        if (t["provider"] in ("scripted", "mock")) != (t["data_class"] == "scripted"):
            problems.append(f"{name}: a scripted trial has to be labelled scripted, and no other")
        own = [s for s in t["_scores"] if s["in_row_hash"] == "true"]
        changed = changed_fields(t, [*TRIAL, *LABELS])
        parts = [(t, [*TRIAL, *LABELS])] + [(a, ATTEMPT) for a in t["_attempts"]] + [(s, SCORE) for s in own]
        for row, covered in parts:
            for f in (f for f in row["redacted"].split(";") if f):
                value = row[f] if isinstance(row[f], str) else json.dumps(row[f], ensure_ascii=False)
                if not any(m in value for m in MARKS):
                    problems.append(f"{name}: {f} is said to be redacted, but nothing in it is")
                fields[f] = fields.get(f, 0) + 1
            changed += changed_fields(row, covered) if row is not t else []
        if t["state"] in ("done", "void") and not blinded:
            if t["row_hash"] is None:
                problems.append(f"{name}: ended, but has no row hash")
            elif changed:
                unchecked.append(t["order_index"])
            elif row_hash(t, t["_attempts"], own) != t["row_hash"]:
                problems.append(f"{name}: its content does not have its row hash")
            else:
                checked += 1
        head = chain(head, t)
        for a in t["_attempts"]:
            if a["output_sha256"]:
                wanted["output"].add(a["output_sha256"])
            wanted["prompt"].update(a["detail"].get("prompts", ()))
        kept.append(light(t))
    if stage["state"] == "complete" and len(kept) != stage["planned"]:
        problems.append("the stage planned {} trials, here are {}".format(stage["planned"], len(kept)))
    if blinded:
        report.say(problems, f"Trials: {len(kept)} listed. Outcomes are closed, so no row hash is given")
        return kept, wanted
    if head != stage["head_hash"]:
        problems.append("the chain over the row hashes does not end in the stage's head hash")
    report.say(
        problems,
        f"Trials: {checked} of {checked + len(unchecked)} row hashes recomputed; "
        f"the chain ends in the head hash {head}",
    )
    if fields:
        named = ", ".join(f"{f} ({n} rows)" for f, n in sorted(fields.items()))
        report.notes.append(f"Fields changed before the export: {named}.")
    if unchecked:
        some = ", ".join(map(str, unchecked[:10])) + (", ..." if len(unchecked) > 10 else "")
        report.notes.append(
            f"{len(unchecked)} row hashes cannot be recomputed, because a field they cover was redacted or "
            f"withheld (trials {some}). Each is still pinned by the head hash."
        )
    return kept, wanted


def check_texts(root: str, wanted: dict[str, set[str]], report: Report) -> None:
    for kind in ("output", "prompt"):
        found, problems, states = set(), [], {"redacted": 0, "withheld": 0}
        with open(os.path.join(root, "data", kind + "s.jsonl"), encoding="utf-8", newline="\n") as f:
            for line in f:
                r = json.loads(line)
                found.add(r["sha256"])
                name = "{} {}".format(kind, r["sha256"][:12])
                if r.get("missing"):
                    problems.append(f"{name}: named by a trial, but not in the record")
                elif r.get("withheld"):
                    states["withheld"] += 1
                    if "text" in r:
                        problems.append(f"{name}: withheld, yet its text is here")
                elif r.get("redacted"):
                    states["redacted"] += 1
                    if not any(m in r["text"] for m in MARKS):
                        problems.append(f"{name}: said to be redacted, but nothing in it is")
                elif sha256(r["text"]) != r["sha256"]:
                    problems.append(f"{name}: its text does not have its hash")
        problems += [f"{kind} {k[:12]}: missing" for k in sorted(wanted[kind] - found)]
        same_text = len(found) - sum(states.values())
        report.say(problems, f"{kind.capitalize()}s: {same_text} texts have their hash")
        for state, n in states.items():
            if n:
                report.notes.append(
                    f"{n} {kind}s were {state}: the hash given is of the original and is NOT checked."
                )


def check_anchors(root: str, stage: Row, protocol: Row, report: Report) -> None:
    anchors = [a for a in read_json(root, "protocol", "anchors.json") if a["this_protocol"]]
    frozen = [a for a in anchors if a["stage"] == "freeze"]
    ends = [a for a in anchors if a["stage"] == stage["stage"]]
    problems = [
        "anchors: the freeze has another hash" for a in frozen if a["head_hash"] != protocol["sha256"]
    ]
    if stage["blinded"]:
        report.say(problems, f"Anchors: {len(anchors)} recorded")
        return
    if ends and stage["state"] == "complete" and stage["head_hash"] not in [a["head_hash"] for a in ends]:
        problems.append("anchors: none recorded for this stage has its head hash")
    report.say(problems, f"Anchors: {len(anchors)} recorded, none contradicts the bundle")
    places = [a["location"] for a in frozen + ends if a["location"]]
    if places:
        report.notes.append("Compare the hashes with the posts outside: {}.".format(", ".join(places)))
    else:
        report.notes.append(
            "No hash of this stage is recorded as posted outside. The bundle agrees with itself; "
            "that alone does not show when it was made or that it was never rebuilt."
        )


def check_results(root: str, all_trials: list[Row], stage: Row, report: Report) -> None:
    found = read_json(root, "results.json")["results"]
    manifest = read_json(root, "protocol", "manifest.json")
    failure_scores = manifest["params"].get("failure_scores") or {}
    measured = Measured(all_trials, manifest)
    hashes: dict[str, str] = {}  # thousands of correlations rest on a few sets of trials
    problems, exact, tests, left, related = [], 0, 0, 0, 0
    for r in found:
        name = "result {} ({})".format(r["contrast"], r["model_key"])
        if r["data_class"] != stage["data_class"]:
            problems.append("{}: data class {}".format(name, r["data_class"]))
        key = json.dumps(r["query"], sort_keys=True)
        if key not in hashes:
            hashes[key] = set_hash(all_trials, r["query"])
        if hashes[key] != r["trial_set_hash"]:
            problems.append(f"{name}: rests on other trials than the ones here")
        if r["kind"] == "correlation":
            again = measured.recompute(r)
            related += not r["detail"]["refused"]
        else:
            again = recompute(all_trials, r, failure_scores)
            if r["kind"] == "heterogeneity" and not same_parts(all_trials, r, failure_scores):
                problems.append(f"{name}: the effects of the datasets are not what the scores give")
            exact += 1
            tests += again.get("p_value") is not None
        for field, value in again.items():
            if not same(value, r[field]):
                problems.append(f"{name}: {field} is {r[field]}, recomputed {value}")
        left += "ci_low" not in again or "p_value" not in again
        for v in r["detail"].get("void", ()):
            cell_trials = selected(
                all_trials, dict(r["query"], arms=[v["condition"]], model_key=v["model_key"])
            )
            if (v["void"], v["trials"]) != (sum(t["state"] == "void" for t in cell_trials), len(cell_trials)):
                problems.append(f"{name}: another number of void trials")
    families: dict[tuple, list[Row]] = {}
    for r in found:
        if r["kind"] in ("primary", "secondary"):
            families.setdefault((r["kind"], r["model_key"]), []).append(r)
        elif r["kind"] == "correlation":
            families.setdefault((r["kind"], r["detail"]["family_id"]), []).append(r)
    for group in families.values():
        ps = [1.0 if r["p_value"] is None else r["p_value"] for r in group]
        if len(group) != group[0]["detail"]["family_size"]:
            problems.append("result {}: its family of tests is not complete".format(group[0]["contrast"]))
        for r, p in zip(group, adjusted(ps, group[0]["detail"]["adjustment"])):  # noqa: B905 (Python 3.9)
            if not same(None if r["p_value"] is None else p, r["p_adjusted"]):
                problems.append("result {}: p_adjusted recomputes to {}".format(r["contrast"], p))
    check_outcomes(root, all_trials, failure_scores, problems)
    check_measures(root, measured, problems)
    if not found:
        report.say(problems, "Results: none in this bundle")
        return
    report.say(
        problems,
        f"Results: {exact} estimates and {tests} exact p values recomputed from the scores, all equal"
        + (f"; {related} correlations recomputed from the trials, all equal" if related else ""),
    )
    if left:
        report.notes.append(
            f"{left} results also have a bootstrap interval, a sampled permutation test or a t test. "
            "recompute.py works those out again (needs numpy and scipy)."
        )


def check_outcomes(root: str, all_trials: list[Row], failure_scores: Row, problems: list[str]) -> None:
    by_order = {t["order_index"]: t for t in all_trials}
    oracles = {k: o["oracle"] for k, o in read_json(root, "protocol", "manifest.json")["outcomes"].items()}
    for r in rows(root, "outcomes"):
        t, metric = by_order.get(r["order_index"]), r["outcome"]
        if t is None or not same(outcome_value(t, metric, oracles[metric], failure_scores), r["value"]):
            problems.append(
                "outcomes: trial {}, {} is not what the scores give".format(r["order_index"], metric)
            )


def check_measures(root: str, measured: Measured, problems: list[str]) -> None:
    """data/measures.csv against the trials, attempts and scores it was made from."""
    with open(os.path.join(root, "data", "measures.csv"), encoding="utf-8", newline="") as f:
        given = list(csv.DictReader(f, strict=True))
    if len(given) != len(measured.done):
        problems.append("measures: not one row for every finished trial")
        return
    for t, values, r in zip(measured.done, measured.values, given):  # noqa: B905 (Python 3.9)
        for name in measured.names:
            value = float(r[name]) if r.get(name) else None
            if int(r["order_index"]) != t["order_index"] or not same(values.get(name), value):
                problems.append(
                    "measures: trial {}, {} is not what was recorded".format(t["order_index"], name)
                )


def verify(root: str) -> tuple[Report, Row | None]:
    report = Report()
    check_files(root, report)
    try:
        stage = read_json(root, "stage.json")
        protocol = check_protocol(root, report)
        all_trials, wanted = check_trials(root, stage, report)
        check_anchors(root, stage, protocol, report)
        closed = ("data/scores.csv", "data/outputs.jsonl", "data/prompts.jsonl", "results.json")
        if stage["blinded"]:
            there = [p for p in closed if os.path.exists(os.path.join(root, *p.split("/")))]
            report.say(
                [f"{p}: must not be in the bundle of a closed stage" for p in there],
                "Outcomes: closed until every trial has ended; no score, text or result is here",
            )
        else:
            check_texts(root, wanted, report)
            check_results(root, all_trials, stage, report)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error) as exc:
        report.bad.append(f"The bundle cannot be read any further: {type(exc).__name__}: {exc}")
        return report, None
    return report, stage


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):  # a Windows console may not know every character
        sys.stdout.reconfigure(errors="replace")
    report, stage = verify(os.path.dirname(os.path.abspath(__file__)))
    if stage is not None:
        print("{}, stage {}, repeat {}".format(stage["study"]["key"], stage["stage"], stage["repeat"]))
        print("Data class: {}".format(stage["data_class_text"]))
        print("Void trials: {} of {}\n".format(sum(v["void"] for v in stage["void"]), stage["planned"]))
    for text in report.good:
        print("ok    " + text)
    for text in report.notes:
        print("note  " + text)
    for text in report.bad:
        print("FAIL  " + text)
    print("\nThe bundle does NOT hold." if report.bad else "\nThe bundle holds.")
    return 1 if report.bad else 0


if __name__ == "__main__":
    sys.exit(main())
