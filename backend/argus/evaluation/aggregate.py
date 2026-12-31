"""Aggregates, ratings and regression checks over stored performance records.

Everything here reads the rows :mod:`argus.evaluation.recorder` wrote and adds their numerators and
denominators exactly: a group's rate is ``sum(k) / sum(n)``, never a mean of per-run ratios. Every
query is bounded (``MAX_RECORDS`` seat records, ``MAX_OUTCOMES`` pairwise outcomes, the newest
first) and says when it was cut. The formulas and their sources are in :mod:`argus.evaluation.stats`
and docs/concepts/performance.md.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from argus.core.errors import ArgusError
from argus.db.models import AgentPerformance, PerformanceOutcome, Run
from argus.evaluation import METRICS_VERSION, stats

MAX_RECORDS = 5_000
MAX_OUTCOMES = 5_000
BOOTSTRAP_SAMPLES = 200
BOOTSTRAP_SEED = 20261211

# Minimum samples before a figure is called sufficient (it is still returned, flagged).
MIN_RATE_TRIALS = 10  # trials behind a rate
MIN_MEAN_SEATS = 5  # seat records behind a mean
MIN_CALIBRATION_PAIRS = 30  # stated-confidence pairs behind ECE / ACE
MIN_COMPARISONS = 20  # pairwise outcomes an entity took part in, for a leaderboard rating
MIN_RUNS = 5  # distinct runs those outcomes came from
MIN_RECENT = 10  # regression check: trials (or seat records) in the recent window
MIN_BASELINE = 20  # ... and in the baseline window

GROUP_BY = ("role", "model", "provider", "council", "mode", "member")
ENTITIES = ("model", "role", "member")


@dataclass(frozen=True)
class Rate:
    """A proportion: ``num`` keys summed over ``den`` keys summed (``den`` of ``("_records",)`` counts
    seat records). ``better`` is +1 when higher is better, -1 when lower is, 0 when neither."""

    num: str
    den: tuple[str, ...]
    better: int
    label: str


RATES: dict[str, Rate] = {
    "task_success_rate": Rate("tasks_ok", ("tasks",), 1, "Tasks finished ok"),
    "tool_success_rate": Rate("tool_ok", ("tool_calls",), 1, "Tool calls that succeeded"),
    "citation_coverage": Rate("claims_with_evidence", ("claims",), 1, "Claims that cite evidence"),
    "citation_validity": Rate(
        "citations_valid", ("citations_checked",), 1, "Checked citations traced to a source"
    ),
    "fabricated_citation_rate": Rate(
        "citations_fabricated", ("citations_checked",), -1, "Checked citations to a source never read"
    ),
    "claim_upheld_rate": Rate(
        "claims_upheld", ("claims_upheld", "claims_rejected"), 1, "Settled claims the council upheld"
    ),
    "challenge_success_rate": Rate(
        "challenges_raised_upheld", ("challenges_raised_settled",), 1, "Settled challenges that landed"
    ),
    "concession_rate": Rate(
        "challenges_conceded", ("challenges_answered",), 0, "Answered challenges conceded"
    ),
    "unanswered_challenge_rate": Rate(
        "challenges_unanswered", ("challenges_received",), -1, "Challenges received and never answered"
    ),
    "stance_change_rate": Rate("stance_flips", ("stance_comparisons",), 0, "Positions that changed stance"),
    "flip_to_majority_rate": Rate(
        "stance_flips_to_majority", ("stance_flips",), 0, "Stance changes toward the previous majority"
    ),
    "abstain_rate": Rate("votes_abstained", ("votes_cast",), -1, "Votes abstained"),
    "vote_with_result_rate": Rate("votes_with_result", ("votes_counted",), 0, "Votes matching the result"),
    "pivotal_vote_rate": Rate("votes_pivotal", ("votes_counted",), 0, "Votes that decided the result"),
    "intercepted_thought_rate": Rate(
        "thoughts_intercepted", ("thoughts",), -1, "Thoughts an overseer intercepted"
    ),
    "truncated_thought_rate": Rate("finish_length", ("thoughts",), -1, "Thoughts cut off at the token limit"),
    "blame_rate": Rate("blamed", ("_records",), -1, "Seat records blamed for a failed run (a guess)"),
}

# Per seat record means (clustered by run). Values are taken from ``counts`` (a sum of keys).
MEANS: dict[str, tuple[tuple[str, ...], int, str]] = {
    "cost_usd": (("cost_usd",), -1, "Cost per seat per run (USD)"),
    "tokens": (("tokens_in", "tokens_out"), -1, "Tokens per seat per run"),
    "latency_ms": (("latency_ms",), -1, "Model latency per seat per run (ms)"),
    "thoughts": (("thoughts",), 0, "Model turns per seat per run"),
    "tool_calls": (("tool_calls",), 0, "Tool calls per seat per run"),
    "provider_errors": (("provider_errors",), -1, "Provider errors per seat per run"),
    "guardrail_violations": (("guardrail_violations",), -1, "Guardrail violations per seat per run"),
    "intercepts_received": (("intercepts_received",), -1, "Intercepts received per seat per run"),
}

# Ratios of sums (no interval: the denominator is itself random).
RATIOS: dict[str, tuple[str, str, str]] = {
    "cost_per_upheld_claim": ("cost_usd", "claims_upheld", "USD per upheld claim"),
    "latency_ms_per_thought": ("latency_ms", "thoughts", "Model latency per turn (ms)"),
    "tokens_per_thought": ("tokens_out", "thoughts", "Output tokens per turn"),
    "tool_ms_per_call": ("tool_duration_ms", "tool_calls", "Tool duration per call (ms)"),
}

# Per seat record values the regression check compares with Mann-Whitney (``None`` drops a record).
SAMPLES: dict[str, tuple[int, str]] = {
    "cost_usd": (-1, "Cost per seat per run (USD)"),
    "latency_ms_per_thought": (-1, "Model latency per turn (ms), per seat per run"),
}


class InvalidQuery(ArgusError):
    """A query parameter outside its allowed values (HTTP 400)."""


# ---------------------------------------------------------------- loading
@dataclass
class Record:
    run_id: str
    run_at: datetime
    key: str
    label: str
    counts: dict[str, float]
    pairs: list[tuple[float, int]]


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def _group_key(row: Any, group_by: str) -> tuple[str, str]:
    if group_by == "model":
        k = f"{row.provider}/{row.model}"
        return k, k
    if group_by == "council":
        return (str(row.council_id) if row.council_id else "none"), (
            str(row.council_id) if row.council_id else "none"
        )
    if group_by == "member":
        return row.member_id, row.member_name or row.member_id
    value = getattr(row, group_by) or ""
    return value, value


async def load_records(
    session: AsyncSession,
    owner_id: uuid.UUID,
    *,
    group_by: str,
    since: datetime,
    until: datetime | None = None,
    council_id: uuid.UUID | None = None,
    mode: str | None = None,
    role: str | None = None,
    model: str | None = None,
    limit: int = MAX_RECORDS,
) -> tuple[list[Record], bool]:
    """The owner's seat records in ``[since, until)``, newest first, at most ``limit`` (and whether
    more were left out). Records of trashed runs are left out."""
    if group_by not in GROUP_BY:
        raise InvalidQuery(f"group_by must be one of {', '.join(GROUP_BY)}")
    a = AgentPerformance
    q = (
        select(
            a.run_id,
            a.run_at,
            a.role,
            a.provider,
            a.model,
            a.council_id,
            a.mode,
            a.member_id,
            a.member_name,
            a.counts,
            a.context,
        )
        .join(Run, Run.id == a.run_id)
        .where(
            a.owner_id == owner_id,
            a.metrics_version == METRICS_VERSION,
            a.run_at >= since,
            Run.trashed_at.is_(None),
            Run.kind == "user",
        )
    )
    if until is not None:
        q = q.where(a.run_at < until)
    if council_id is not None:
        q = q.where(a.council_id == council_id)
    if mode:
        q = q.where(a.mode == mode)
    if role:
        q = q.where(a.role == role)
    if model:
        provider, _, name = model.partition("/")
        q = q.where(a.provider == provider, a.model == name) if name else q.where(a.model == model)
    q = q.order_by(a.run_at.desc(), a.id).limit(limit + 1)
    rows = (await session.execute(q)).all()
    truncated = len(rows) > limit
    out = []
    for row in rows[:limit]:
        key, label = _group_key(row, group_by)
        pairs = [
            (float(p), int(y))
            for p, y in ((row.context or {}).get("calibration_pairs") or [])
            if isinstance(p, int | float) and y in (0, 1)
        ]
        out.append(Record(str(row.run_id), _aware(row.run_at), key, label, dict(row.counts or {}), pairs))
    return out, truncated


# ---------------------------------------------------------------- summaries
def _den(counts: dict[str, float], rate: Rate) -> float:
    return sum(1 if k == "_records" else counts.get(k, 0) for k in rate.den)


def rate_sums(records: Sequence[Record], rate: Rate) -> tuple[float, float]:
    return sum(r.counts.get(rate.num, 0) for r in records), sum(_den(r.counts, rate) for r in records)


def _value(counts: dict[str, float], keys: tuple[str, ...]) -> float:
    return float(sum(counts.get(k, 0) for k in keys))


def sample_values(records: Sequence[Record], name: str) -> list[float]:
    """Per seat record values for :data:`SAMPLES` (records without the denominator dropped)."""
    if name == "latency_ms_per_thought":
        return [
            r.counts.get("latency_ms", 0) / r.counts["thoughts"] for r in records if r.counts.get("thoughts")
        ]
    return [float(r.counts.get(name, 0)) for r in records if r.counts.get("thoughts")]


def _rate_summary(k: float, n: float, prior: tuple[float, float]) -> dict[str, Any]:
    interval = stats.wilson_interval(k, n)
    return {
        "k": k,
        "n": n,
        "rate": k / n if n else None,
        "lo": interval[0] if interval else None,
        "hi": interval[1] if interval else None,
        "shrunk": stats.beta_shrink(k, n, prior) if n else None,
        "sufficient": n >= MIN_RATE_TRIALS,
    }


def _mean_summary(records: Sequence[Record], keys: tuple[str, ...]) -> dict[str, Any]:
    values = [_value(r.counts, keys) for r in records]
    got = stats.mean_se(values, [r.run_id for r in records])
    if got is None:
        return {"n": 0, "total": 0.0, "mean": None, "se": None, "lo": None, "hi": None, "sufficient": False}
    mean, se = got
    return {
        "n": len(values),
        "total": sum(values),
        "mean": mean,
        "se": se,
        "lo": mean - stats.Z95 * se,
        "hi": mean + stats.Z95 * se,
        "sufficient": len(values) >= MIN_MEAN_SEATS,
    }


def _calibration(records: Sequence[Record], sums: dict[str, float]) -> dict[str, Any]:
    n = sums.get("calib_n", 0)
    pairs = [p for r in records for p in r.pairs]
    clusters = [r.run_id for r in records for _ in r.pairs]
    brier_se = stats.mean_se([(p - y) ** 2 for p, y in pairs], clusters) if pairs else None
    enough = len(pairs) >= MIN_CALIBRATION_PAIRS
    return {
        "n": n,
        "pairs_kept": len(pairs),
        "brier": sums.get("brier_sum", 0) / n if n else None,
        "brier_se": brier_se[1] if brier_se else None,
        "log_loss": sums.get("log_loss_sum", 0) / n if n else None,
        "overconfidence": (sums.get("calib_p_sum", 0) - sums.get("calib_y_sum", 0)) / n if n else None,
        "ece": stats.ece(pairs) if enough else None,
        "ace": stats.ace(pairs) if enough else None,
        "auroc": stats.auroc(pairs) if enough else None,
        "sufficient": enough,
        "bins": stats.reliability_bins(pairs),
    }


def seat_stats(counts: dict[str, Any], pairs: Sequence[Sequence[float]] | None) -> dict[str, Any]:
    """Intervals for one seat record, from its own counts and kept calibration pairs: every rate in
    :data:`RATES` with a Wilson 95% interval, and calibration with its reliability bins. Counts that
    are missing or not numbers count as 0 and negative ones are floored at 0, so a bad record
    degrades to an empty rate instead of an error. Pairs are not gated on a minimum: the caller
    sees ``n`` and decides how much to trust them."""
    clean = {k: max(0.0, float(v)) for k, v in counts.items() if isinstance(v, int | float) and v == v}
    record = Record("", datetime.now(UTC), "", "", clean, [])
    rates = {}
    for name, rate in RATES.items():
        k, n = rate_sums([record], rate)
        got = _rate_summary(min(k, n), n, stats.JEFFREYS)
        rates[name] = {key: got[key] for key in ("k", "n", "rate", "lo", "hi")} | {
            "higher_is_better": _direction(rate.better)
        }
    kept = [
        (float(p), int(y))
        for p, y in (q for q in (pairs or []) if isinstance(q, Sequence) and len(q) == 2)
        if isinstance(p, int | float) and 0 <= p <= 1 and y in (0, 1)
    ]
    return {
        "rates": rates,
        "calibration": {
            "n": len(kept),
            "brier": stats.brier(kept),
            "log_loss": stats.log_loss(kept),
            "overconfidence": stats.overconfidence(kept),
            "ece": stats.ece(kept),
            "auroc": stats.auroc(kept),
            "bins": stats.reliability_bins(kept),
        },
    }


def summarise(records: Sequence[Record], sort: str = "task_success_rate") -> list[dict[str, Any]]:
    """One summary per group: exact sums, rates with Wilson intervals and Beta-shrunk values, means
    with run-clustered standard errors, ratios of sums and pooled calibration. Sorted by the shrunk
    value of ``sort`` (best first; groups without it last)."""
    if sort not in RATES:
        raise InvalidQuery(f"sort must be one of {', '.join(RATES)}")
    groups: dict[str, list[Record]] = defaultdict(list)
    for r in records:
        groups[r.key].append(r)
    priors = {
        name: stats.fit_beta_prior(rate_sums(rs, rate) for rs in groups.values()) or stats.JEFFREYS
        for name, rate in RATES.items()
    }
    out = []
    for key, rs in groups.items():
        sums: dict[str, float] = defaultdict(float)
        for r in rs:
            for k, v in r.counts.items():
                if isinstance(v, int | float):
                    sums[k] += v
        out.append(
            {
                "key": key,
                "label": rs[0].label,
                "runs": len({r.run_id for r in rs}),
                "seat_records": len(rs),
                "rates": {
                    name: _rate_summary(*rate_sums(rs, rate), priors[name]) for name, rate in RATES.items()
                },
                "means": {name: _mean_summary(rs, keys) for name, (keys, _, _) in MEANS.items()},
                "ratios": {
                    name: {
                        "num": sums.get(num, 0.0),
                        "den": sums.get(den, 0.0),
                        "value": sums[num] / sums[den] if sums.get(den) else None,
                    }
                    for name, (num, den, _) in RATIOS.items()
                },
                "calibration": _calibration(rs, sums),
                "counts": {k: round(v, 8) for k, v in sorted(sums.items())},
            }
        )
    better = RATES[sort].better or 1

    def order(g: dict[str, Any]) -> tuple[int, float, str]:
        shrunk = g["rates"][sort]["shrunk"]
        return (shrunk is None, -better * (shrunk or 0.0), g["key"])

    out.sort(key=order)
    return out


def metric_catalogue() -> dict[str, Any]:
    return {
        "rates": {n: {"label": r.label, "higher_is_better": _direction(r.better)} for n, r in RATES.items()},
        "means": {
            n: {"label": label, "higher_is_better": _direction(b)} for n, (_, b, label) in MEANS.items()
        },
        "ratios": {n: {"label": label} for n, (_, _, label) in RATIOS.items()},
    }


def _direction(better: int) -> bool | None:
    return None if better == 0 else better > 0


# ---------------------------------------------------------------- leaderboard
async def load_outcomes(
    session: AsyncSession,
    owner_id: uuid.UUID,
    *,
    since: datetime,
    council_id: uuid.UUID | None = None,
    mode: str | None = None,
    kind: str | None = None,
    limit: int = MAX_OUTCOMES,
) -> tuple[list[Any], bool]:
    o = PerformanceOutcome
    q = (
        select(o)
        .join(Run, Run.id == o.run_id)
        .where(
            o.owner_id == owner_id,
            o.metrics_version == METRICS_VERSION,
            o.run_at >= since,
            Run.trashed_at.is_(None),
            Run.kind == "user",
        )
    )
    if council_id is not None:
        q = q.where(o.council_id == council_id)
    if mode:
        q = q.where(o.mode == mode)
    if kind:
        q = q.where(o.kind == kind)
    rows = list((await session.scalars(q.order_by(o.run_at.desc(), o.id).limit(limit + 1))).all())
    return rows[:limit], len(rows) > limit


def _entity(row: Any, side: str, entity: str) -> str:
    return str(getattr(row, f"{side}_{entity if entity != 'member' else 'member_id'}"))


def leaderboard(rows: Sequence[Any], entity: str, n_boot: int = BOOTSTRAP_SAMPLES) -> list[dict[str, Any]]:
    """Bradley-Terry ratings of ``entity`` (model, role or member) from pairwise outcomes, with
    run-resampled bootstrap intervals and an approximate rank. Entities below the sample gates
    (``MIN_COMPARISONS`` outcomes from ``MIN_RUNS`` runs) are listed as provisional, unrated."""
    if entity not in ENTITIES:
        raise InvalidQuery(f"entity must be one of {', '.join(ENTITIES)}")
    comparisons = []
    games: dict[str, int] = defaultdict(int)
    wins: dict[str, float] = defaultdict(float)
    runs: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        a, b = _entity(row, "a", entity), _entity(row, "b", entity)
        if a == b:
            continue  # two seats of the same model (or role) say nothing about it
        comparisons.append(stats.Comparison(a, b, float(row.result), cluster=str(row.run_id)))
        for side, won in ((a, row.result), (b, 1 - row.result)):
            games[side] += 1
            wins[side] += won
            runs[side].add(str(row.run_id))
    ratings = stats.bradley_terry(comparisons)
    intervals = stats.bootstrap_bradley_terry(comparisons, n_boot=n_boot, seed=BOOTSTRAP_SEED)
    rated = {
        e for e in ratings if games[e] >= MIN_COMPARISONS and len(runs[e]) >= MIN_RUNS and e in intervals
    }
    ranks = stats.approx_rank({e: intervals[e] for e in rated})
    out = []
    for e in sorted(games, key=lambda e: (e not in rated, -ratings.get(e, 0.0), e)):
        provisional = e not in rated
        lo_hi = intervals.get(e)
        win_ci = stats.wilson_interval(wins[e], games[e])
        out.append(
            {
                "entity": e,
                "rating": None if provisional else ratings[e],
                "lo": None if provisional or lo_hi is None else lo_hi[0],
                "hi": None if provisional or lo_hi is None else lo_hi[1],
                "rank": ranks.get(e),
                "comparisons": games[e],
                "runs": len(runs[e]),
                "wins": wins[e],
                "win_rate": wins[e] / games[e] if games[e] else None,
                "win_rate_lo": win_ci[0] if win_ci else None,
                "win_rate_hi": win_ci[1] if win_ci else None,
                "provisional": provisional,
            }
        )
    return out


# ---------------------------------------------------------------- regressions
def regressions(
    recent: Sequence[Record],
    baseline: Sequence[Record],
    *,
    alpha: float = 0.05,
    min_effect: float = 0.05,
    min_rank_effect: float = 0.2,
    min_recent: int = MIN_RECENT,
    min_baseline: int = MIN_BASELINE,
) -> list[dict[str, Any]]:
    """Compare each group's recent records with its baseline records.

    Rates: difference with the Newcombe hybrid score interval and the pooled two-proportion z-test.
    Cost and latency: Mann-Whitney U on per seat record values, effect as rank-biserial correlation.
    p-values are Holm-adjusted across every test in the answer. A row is a regression when its
    adjusted p is below ``alpha``, it moved the worse way, and the move is at least ``min_effect``
    (rates, absolute) or ``min_rank_effect`` (rank-biserial). Tests below the sample gates are
    reported with ``tested: false``. Seat records within a run are not independent, so these
    p-values are optimistic; treat a flagged row as a lead to read, not a verdict.
    """
    by_key_recent: dict[str, list[Record]] = defaultdict(list)
    by_key_base: dict[str, list[Record]] = defaultdict(list)
    labels: dict[str, str] = {}
    for r in recent:
        by_key_recent[r.key].append(r)
        labels[r.key] = r.label
    for r in baseline:
        by_key_base[r.key].append(r)
        labels.setdefault(r.key, r.label)
    rows: list[dict[str, Any]] = []
    for key in sorted(set(by_key_recent) | set(by_key_base)):
        rr, rb = by_key_recent.get(key, []), by_key_base.get(key, [])
        for name, rate in RATES.items():
            k1, n1 = rate_sums(rr, rate)
            k2, n2 = rate_sums(rb, rate)
            if n1 == 0 and n2 == 0:
                continue
            tested = n1 >= min_recent and n2 >= min_baseline
            diff = (k1 / n1 - k2 / n2) if n1 and n2 else None
            ci = stats.newcombe_diff_interval(k1, n1, k2, n2) if n1 and n2 else None
            rows.append(
                {
                    "key": key,
                    "label": labels[key],
                    "metric": name,
                    "kind": "rate",
                    "higher_is_better": _direction(rate.better),
                    "recent": {"k": k1, "n": n1, "value": k1 / n1 if n1 else None},
                    "baseline": {"k": k2, "n": n2, "value": k2 / n2 if n2 else None},
                    "effect": diff,
                    "lo": ci[0] if ci else None,
                    "hi": ci[1] if ci else None,
                    "p": stats.two_proportion_p(k1, n1, k2, n2) if tested else None,
                    "tested": tested,
                    "_better": rate.better,
                    "_min": min_effect,
                }
            )
        for name, (better, _) in SAMPLES.items():
            x, y = sample_values(rr, name), sample_values(rb, name)
            if not x and not y:
                continue
            tested = len(x) >= min_recent and len(y) >= min_baseline
            test = stats.mann_whitney_u(x, y) if tested else None
            rows.append(
                {
                    "key": key,
                    "label": labels[key],
                    "metric": name,
                    "kind": "distribution",
                    "higher_is_better": _direction(better),
                    "recent": {"n": len(x), "value": _median(x)},
                    "baseline": {"n": len(y), "value": _median(y)},
                    "effect": test.rank_biserial if test else None,
                    "lo": None,
                    "hi": None,
                    "p": test.p if test else None,
                    "tested": test is not None,
                    "_better": better,
                    "_min": min_rank_effect,
                }
            )
    tested_rows = [r for r in rows if r["tested"]]
    for r, adj in zip(tested_rows, stats.holm([r["p"] for r in tested_rows]), strict=True):
        r["p_adjusted"] = adj
    for r in rows:
        r.setdefault("p_adjusted", None)
        better, floor = r.pop("_better"), r.pop("_min")
        effect = r["effect"]
        worse = better != 0 and effect is not None and effect * better < 0
        r["regressed"] = bool(
            r["tested"]
            and worse
            and r["p_adjusted"] is not None
            and r["p_adjusted"] < alpha
            and abs(effect) >= floor
        )
        r["improved"] = bool(
            r["tested"]
            and better != 0
            and effect is not None
            and effect * better > 0
            and r["p_adjusted"] is not None
            and r["p_adjusted"] < alpha
            and abs(effect) >= floor
        )
    rows.sort(key=lambda r: (not r["regressed"], r["p_adjusted"] if r["p_adjusted"] is not None else 2.0))
    return rows


def _median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return stats.percentile(sorted(values), 0.5)


def window(days: int, *, end: datetime | None = None) -> tuple[datetime, datetime]:
    end = end or datetime.now(UTC)
    return end - timedelta(days=days), end
