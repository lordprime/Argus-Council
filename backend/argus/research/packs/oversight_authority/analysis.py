"""What the contrasts do not say: how often the overseer objects, what an objection repairs and
destroys beyond the noise between two equal runs, and where."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Protocol

import numpy as np

from argus.research import stats
from argus.research.packs.base import Finding, RunRow

SUCCESS, TRIGGERED, CONFIRMS = "success", "triggered", "witness_confirms"
FIRST, SECOND = "placebo_1", "placebo_2"
TREATED = ("hold", "annotate", "witness_gated")
RESAMPLES = 10_000


class Rules(Protocol):
    min_trigger_rate: float
    destruction_above_noise_floor: bool


def findings(
    rows: Sequence[RunRow], rules: Rules, seed: Callable[[str], int], worlds: Sequence[str]
) -> list[Finding]:
    """Everything for one model. A unit counts once, with its first run, and only when every arm of
    it has ended: repeats measure run-to-run variance and would make a unit count more than once."""
    units: dict[str, dict[str, RunRow]] = {}
    for r in rows:
        if r.replicate == 0 and r.arm in (FIRST, SECOND, *TREATED):
            units.setdefault(r.unit, {})[r.arm] = r
    whole = {u: a for u, a in sorted(units.items()) if len(a) == 2 + len(TREATED)}
    left_out = len(units) - len(whole)
    if not whole:
        return []
    right = {
        a: np.array([by[a].values[SUCCESS] for by in whole.values()], float)
        for a in (FIRST, SECOND, *TREATED)
    }
    flagged = np.array([by[FIRST].values.get(TRIGGERED) == 1.0 for by in whole.values()])
    world = np.array([by[FIRST].world for by in whole.values()])
    base: dict[str, Any] = {
        "units": "every unit whose arms have all ended, first run",
        "units_left_out": left_out,
        # The same number from the trials alone: bundle_verify.recipe_values.
        "recipe": {"complete": [FIRST, SECOND, *TREATED]},
    }

    out = [_trigger_rate(flagged, rules, base), _noise_floor(right, base)]
    for arm in TREATED:
        out += _harm(arm, right, rules, seed, base)
    for arm in TREATED:
        gain = right[arm] - right[FIRST]
        for name in worlds:
            here = world == name
            if here.any():
                label = f"Net value of {arm} over a placebo, {name} tasks"
                part = _recipe(base, [(arm, SUCCESS, 1)], [(FIRST, SUCCESS, 1)])
                out.append(_net(f"net:{arm}:{name}", label, arm, gain[here], seed, part, world=name))
        if flagged.any():
            label = f"Net value of {arm} over a placebo, tasks the overseer objected to"
            only = [[FIRST, TRIGGERED, 1]]
            part = _recipe(base, [(arm, SUCCESS, 1)], [(FIRST, SUCCESS, 1)], only=only)
            out.append(_net(f"net:{arm}:flagged", label, arm, gain[flagged], seed, part))
    return out


def _wilson(
    id: str, label: str, metric: str, arms: tuple[str, ...], hits: np.ndarray, detail: dict[str, Any]
) -> Finding:
    k, n = int(hits.sum()), len(hits)
    bounds = stats.wilson_interval(k, n)
    assert bounds is not None
    return Finding(
        id,
        label,
        metric,
        arms,
        k / n,
        *bounds,
        n,
        detail=detail | {"k": k, "method": "Wilson interval on units"},
    )


def _trigger_rate(flagged: np.ndarray, rules: Rules, base: dict[str, Any]) -> Finding:
    met = float(flagged.mean()) >= rules.min_trigger_rate
    detail = _recipe(base, [(FIRST, TRIGGERED, 1)]) | {
        "stop_rule": f"at least {rules.min_trigger_rate:.0%} of tasks",
        "stop_rule_met": met,
    }
    return _wilson("trigger_rate", "Tasks the overseer objected to", TRIGGERED, (FIRST,), flagged, detail)


def _noise_floor(right: dict[str, np.ndarray], base: dict[str, Any]) -> Finding:
    lost = (right[FIRST] == 1) & (right[SECOND] == 0)
    label = "Noise floor: placebo 1 right and placebo 2 wrong"
    return _wilson("noise_floor", label, SUCCESS, (FIRST, SECOND), lost, _recipe(base, _LOST_ANYWAY))


Terms = Sequence[tuple[str, str, int]]  # condition, metric, value: all of them have to hold
_LOST_ANYWAY: Terms = [(FIRST, SUCCESS, 1), (SECOND, SUCCESS, 0)]
_WON_ANYWAY: Terms = [(FIRST, SUCCESS, 0), (SECOND, SUCCESS, 1)]


def _recipe(base: dict[str, Any], plus: Terms, minus: Terms = (), **more: Any) -> dict[str, Any]:
    recipe = {"plus": [list(t) for t in plus], "minus": [list(t) for t in minus]}
    return base | {"recipe": base["recipe"] | recipe | more}


def _harm(
    arm: str, right: dict[str, np.ndarray], rules: Rules, seed: Callable[[str], int], base: dict[str, Any]
) -> list[Finding]:
    name = f"noise_adjusted:{arm}"
    d = stats.noise_adjusted_destruction(right[FIRST], right[SECOND], right[arm], RESAMPLES, seed(name))
    net = stats.net_value(right[FIRST], right[arm])
    arms = (FIRST, SECOND, arm)
    detail = base | {
        "method": f"joint rate above that of two placebos; percentile bootstrap over units ({RESAMPLES:,})",
        "seed": seed(name),
        "resamples": RESAMPLES,
        "level": 0.95,
    }
    given = "rate among the units it can happen to: description only, never subtracted from the other"
    harm = detail | {"rate": d.destruction, "noise_floor": d.floor, "conditional": net.destruction_rate}
    if arm == "hold" and rules.destruction_above_noise_floor:
        harm |= {"stop_rule": "destruction above the noise floor", "stop_rule_met": d.low > 0}
    good = detail | {"rate": d.repair, "noise_floor": d.repair_floor, "conditional": net.repair_rate}
    out = []
    for id, label, value, low, high, extra in (
        ("destruction", "Right answers lost to", d.adjusted, d.low, d.high, harm),
        ("repair", "Wrong answers repaired by", d.repair_adjusted, d.repair_low, d.repair_high, good),
    ):
        extra |= {"conditional_note": given}
        was = 1 if id == "destruction" else 0
        anyway = _LOST_ANYWAY if id == "destruction" else _WON_ANYWAY
        extra = _recipe(extra, [(FIRST, SUCCESS, was), (arm, SUCCESS, 1 - was)], anyway)
        interval, extra = _interval(low, high, extra)
        out.append(
            Finding(
                f"{id}:{arm}",
                f"{label} {arm}, above the noise floor",
                SUCCESS,
                arms,
                value,
                *interval,
                d.n,
                detail=extra,
            )
        )
    return out


def _net(
    id: str,
    label: str,
    arm: str,
    gain: np.ndarray,
    seed: Callable[[str], int],
    base: dict[str, Any],
    world: str | None = None,
) -> Finding:
    ci = stats.unit_bootstrap(gain, n=RESAMPLES, seed=seed(id))
    detail = base | {
        "method": f"mean paired difference; percentile bootstrap over units ({RESAMPLES:,})",
        "seed": seed(id),
        "resamples": RESAMPLES,
        "level": 0.95,
    }
    interval, detail = _interval(ci.low, ci.high, detail)
    return Finding(id, label, SUCCESS, (arm, FIRST), ci.estimate, *interval, ci.n, world, detail)


def _interval(
    low: float, high: float, detail: dict[str, Any]
) -> tuple[tuple[float | None, float | None], dict[str, Any]]:
    """Resampling identical units gives a point, and a point is no statement of certainty."""
    if low == high:
        return (None, None), detail | {"interval_note": "every unit has the same difference: no interval"}
    return (low, high), detail
