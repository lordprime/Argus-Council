"""What the owner's providers offer now, and how each model has really done.

* :func:`live_models` reads a provider's model list (cached, with a short timeout) and is the one
  place that does it: selection uses it to see what can be chosen, and the models page uses it to
  see what has been retired.
* :func:`measured_adjustments` turns the owner's stored seat records into a small nudge on a
  model's built-in competence profile. It is a blend, not a replacement: a model with few records
  barely moves, and nothing moves more than ``MAX_ADJUST`` points.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from argus.core.logging import get_logger
from argus.evaluation.aggregate import MIN_MEAN_SEATS, load_records, summarise

log = get_logger(__name__)

LIST_TIMEOUT_S = 5.0
LIST_TTL_S = 600
ADJUST_TTL_S = 600  # how long an owner's measured blend is reused
FAILURE_TTL_S = 60  # a list that failed is not retried for this long, so a dead provider costs once
WINDOW_DAYS = 90
EVIDENCE_HALF = 20  # a model with this many seat records gets half of its full adjustment
ADJUST_SCALE = 0.5  # points of competence per point of quality above or below the average
MAX_ADJUST = 15.0
# The shrunk rates that make up a model's quality; True means "lower is better" (so 1 - rate).
QUALITY_RATES: dict[str, bool] = {
    "task_success_rate": False,
    "citation_validity": False,
    "fabricated_citation_rate": True,
    "claim_upheld_rate": False,
}


async def live_models(
    llm: Any,
    owner_id: uuid.UUID,
    provider_name: str,
    *,
    db: AsyncSession | None = None,
    provider: Any = None,
) -> list[str] | None:
    """The model ids the provider lists now, or None when the list could not be read (an error, a
    timeout, an empty or odd answer). Shares the cache of ``GET /providers/{name}/models``.

    Pass ``provider`` when it is already resolved (resolving uses the shared database session, so
    callers reading several lists at once resolve them one by one first). A failed read is
    remembered for a minute so the next call answers at once instead of waiting out the timeout.
    """

    async def fetch() -> list[str]:
        source = provider or await llm.resolve(db, owner_id, provider_name)
        return await source.list_models()

    key = llm.cache.key("models", str(owner_id), provider_name)
    failed_key = llm.cache.key("models_failed", str(owner_id), provider_name)
    if (
        await llm.cache.get_best_effort(key) is None
        and await llm.cache.get_best_effort(failed_key) is not None
    ):
        return None
    # The cache shares one in-flight read between callers; shielding keeps one caller's timeout from
    # cancelling that read for the others.
    read = asyncio.ensure_future(llm.cache.get_or_set(key, fetch, ttl=LIST_TTL_S))
    read.add_done_callback(lambda t: t.cancelled() or t.exception())  # a late failure is already handled
    try:
        models = await asyncio.wait_for(asyncio.shield(read), LIST_TIMEOUT_S)
    except Exception as exc:  # a list that cannot be read is "unknown", never a failure
        log.info("model_catalog.list_failed", provider=provider_name, error=type(exc).__name__)
        await llm.cache.set_best_effort(failed_key, True, ttl=FAILURE_TTL_S)
        return None
    names = [m for m in models if isinstance(m, str) and m] if isinstance(models, list) else []
    return names or None


def _quality(row: dict[str, Any]) -> float | None:
    """A model's quality on 0-100: the mean of whichever of its shrunk rates exist."""
    values = []
    for name, lower_is_better in QUALITY_RATES.items():
        shrunk = ((row.get("rates") or {}).get(name) or {}).get("shrunk")
        if isinstance(shrunk, int | float):
            values.append(1 - shrunk if lower_is_better else shrunk)
    return 100 * sum(values) / len(values) if values else None


async def measured_adjustments(db: AsyncSession, owner_id: uuid.UUID) -> dict[str, tuple[float, int]]:
    """``"provider/model"`` -> (competence adjustment, seat records behind it), over the last 90 days.

    Quality is compared with the average of the models that have at least ``MIN_MEAN_SEATS`` records
    (and only when there are two of them, otherwise there is nothing to compare with). The gap, halved
    and clamped to +-15, is scaled by ``n / (n + 20)`` so thin evidence counts for little.
    """
    since = datetime.now(UTC) - timedelta(days=WINDOW_DAYS)
    records, _ = await load_records(db, owner_id, group_by="model", since=since)
    rows: list[tuple[str, int, float]] = []
    for row in summarise(records):
        quality = _quality(row) if isinstance(row, dict) else None
        if quality is not None and row.get("key") and isinstance(row.get("seat_records"), int):
            rows.append((row["key"], row["seat_records"], quality))
    settled = [q for _, n, q in rows if n >= MIN_MEAN_SEATS]
    average = sum(settled) / len(settled) if len(settled) >= 2 else None
    out: dict[str, tuple[float, int]] = {}
    for key, n, quality in rows:
        gap = (
            0.0 if average is None else max(-MAX_ADJUST, min(MAX_ADJUST, (quality - average) * ADJUST_SCALE))
        )
        out[key] = (gap * n / (n + EVIDENCE_HALF), n)
    return out
