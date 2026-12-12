"""A daily copy of a public price list, so models without a listed price still get a real estimate.

Billing is untouched: ``argus.providers.pricing`` stays the only price a run is charged. This feed
only fills the gap for selection and cost estimates (``CallPrice.basis == "feed"``). It is a plain
GET with no key and no cookies, and it can never fail a run or app startup: any problem is logged
and the last stored copy keeps serving.
"""

from __future__ import annotations

import asyncio
import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import orjson
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from argus.core.config import Settings
from argus.core.logging import get_logger
from argus.db.models import ModelPrice
from argus.providers.profiles import CallPrice

log = get_logger(__name__)

# Our provider kind -> the feed's id prefix. Kind "openrouter" uses the feed's ids as they are.
FEED_PREFIX: dict[str, str] = {
    "openai": "openai/",
    "anthropic": "anthropic/",
    "gemini": "google/",
    "mistral": "mistralai/",
    "deepseek": "deepseek/",
    "xai": "x-ai/",
}

MAX_BODY_BYTES = 10 * 1024 * 1024
TIMEOUT_S = 15.0
MAX_AGE = timedelta(days=1)
_ID_MAX = 200
# Anything dearer than this per million tokens is a bad feed entry, not a price.
MAX_USD_PER_MTOK = 100_000.0
RETRY_AFTER_S = 3600.0
_DATE_SUFFIX = re.compile(r"-(?:\d{4}-\d{2}-\d{2}|\d{8})$")


def normalise_model_id(model_id: str) -> str:
    """Lower-case, drop any provider prefix and turn dots into dashes, so ids from both sides meet."""
    return model_id.lower().rsplit("/", 1)[-1].replace(".", "-")


def id_variants(model_id: str) -> tuple[str, ...]:
    """The forms a model id is matched by: normalised (and without Ollama's ``:latest``), then
    without a date suffix, so ``x-2026-09-01`` meets ``x`` and ``x:latest`` meets ``x``."""
    name = normalise_model_id(model_id.strip()).removesuffix(":latest")
    undated = _DATE_SUFFIX.sub("", name)
    return (name,) if undated == name else (name, undated)


def _per_mtok(value: object) -> float | None:
    """A per-token USD price as USD per million tokens; None unless it is a real positive price."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    per_mtok = number * 1_000_000
    if not math.isfinite(per_mtok) or per_mtok > MAX_USD_PER_MTOK:
        return None
    return round(per_mtok, 6)


def parse_feed(payload: object) -> dict[str, tuple[float, float]]:
    """Catalog id -> (input, output) USD per Mtok. Free, unpriced and malformed entries are dropped."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return {}
    prices: dict[str, tuple[float, float]] = {}
    for entry in data:
        if not isinstance(entry, dict):
            continue
        model_id, pricing = entry.get("id"), entry.get("pricing")
        if not isinstance(model_id, str) or not model_id or len(model_id) > _ID_MAX:
            continue
        if model_id.endswith(":free") or not isinstance(pricing, dict):
            continue
        prompt, completion = _per_mtok(pricing.get("prompt")), _per_mtok(pricing.get("completion"))
        if prompt is not None and completion is not None:
            prices[model_id] = (prompt, completion)
    return prices


class PriceFeed:
    """Keeps the feed's prices in the database and in memory, and answers price lookups."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker,
        settings: Settings,
        *,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.sessionmaker = sessionmaker
        self.settings = settings
        # Tests stub the feed with an httpx.MockTransport.
        self.http_transport = http_transport
        self._prices: dict[str, tuple[float, float]] = {}
        # (provider prefix, normalised id) -> feed id, for lookups by our own model names.
        self._index: dict[tuple[str, str], str] = {}
        self._fetched_at: datetime | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.settings.model_price_feed_url.strip())

    # ------------------------------------------------------------------ storage
    def _adopt(self, prices: dict[str, tuple[float, float]], fetched_at: datetime | None) -> None:
        self._prices = prices
        self._fetched_at = fetched_at
        self._index = {}
        for catalog_id in prices:
            prefix = catalog_id.split("/", 1)[0] + "/" if "/" in catalog_id else ""
            self._index.setdefault((prefix, normalise_model_id(catalog_id)), catalog_id)

    async def load(self) -> None:
        """Read the stored copy into memory. A missing or unreadable table just means no feed yet."""
        try:
            async with self.sessionmaker() as s:
                rows = (await s.scalars(select(ModelPrice))).all()
        except Exception as exc:
            log.warning("price_feed.load_failed", error=str(exc))
            return
        stamps = [r.fetched_at if r.fetched_at.tzinfo else r.fetched_at.replace(tzinfo=UTC) for r in rows]
        self._adopt({r.catalog_id: (r.input, r.output) for r in rows}, max(stamps, default=None))

    async def _store(self, prices: dict[str, tuple[float, float]], now: datetime) -> None:
        async with self.sessionmaker() as s:
            await s.execute(delete(ModelPrice))
            s.add_all(
                ModelPrice(catalog_id=k, input=i, output=o, fetched_at=now) for k, (i, o) in prices.items()
            )
            await s.commit()

    # ------------------------------------------------------------------ fetching
    async def _fetch(self) -> object:
        """The feed's JSON body, read with a size cap. No cookies are kept and redirects are not followed."""
        async with httpx.AsyncClient(transport=self.http_transport, timeout=TIMEOUT_S) as client:
            async with client.stream("GET", self.settings.model_price_feed_url.strip()) as response:
                response.raise_for_status()
                if int(response.headers.get("content-length") or 0) > MAX_BODY_BYTES:
                    raise ValueError("price feed body too large")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_BODY_BYTES:
                        raise ValueError("price feed body too large")
        return orjson.loads(bytes(body))

    async def refresh(self, force: bool = False) -> int:
        """Fetch and store the feed unless the stored copy is under a day old. Returns how many prices
        are stored; on any failure the old copy stays and 0 is returned."""
        if not self.enabled:
            return 0
        now = datetime.now(UTC)
        if not force and self._fetched_at is not None and now - self._fetched_at < MAX_AGE:
            return len(self._prices)
        try:
            prices = parse_feed(await self._fetch())
            if not prices:
                raise ValueError("price feed had no usable prices")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("price_feed.refresh_failed", error=str(exc) or type(exc).__name__)
            return 0
        try:
            await self._store(prices, now)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Most likely another worker stored its copy first: take theirs instead of staying stale.
            log.warning("price_feed.store_failed", error=str(exc) or type(exc).__name__)
            await self.load()
            fresh = self._fetched_at is not None and now - self._fetched_at < MAX_AGE
            return len(self._prices) if fresh else 0
        self._adopt(prices, now)
        return len(prices)

    async def loop(self) -> None:
        """Refresh when the copy is a day old; after a failure with no fresh copy, retry in an hour."""
        while True:
            await self.refresh()
            due = (
                (self._fetched_at + MAX_AGE - datetime.now(UTC)).total_seconds() if self._fetched_at else 0.0
            )
            await asyncio.sleep(due if due > 0 else RETRY_AFTER_S)

    # ------------------------------------------------------------------ lookup
    def lookup(self, kind: str, model: str) -> CallPrice | None:
        """The feed's price for a provider kind and model name, or None. A dated name such as
        ``gpt-x-2026-09-01`` falls back to the undated one. Nothing is priced while the feed is off,
        whatever copy is still stored."""
        if not self.enabled:
            return None
        if kind == "openrouter":
            hit = self._prices.get(model)
        elif (prefix := FEED_PREFIX.get(kind)) is not None:
            hit = None
            for candidate in id_variants(model):
                if candidate and (catalog_id := self._index.get((prefix, candidate))):
                    hit = self._prices[catalog_id]
                    break
        else:
            return None
        return CallPrice(hit[0], hit[1], "feed") if hit else None

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "source": self.settings.model_price_feed_url.strip() or None,
            "fetched_at": self._fetched_at.isoformat() if self._fetched_at else None,
            "entries": len(self._prices),
        }
