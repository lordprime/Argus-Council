"""What the owner can run, what it costs and how it scores: the data behind the Models page."""

from __future__ import annotations

import uuid

from argus.services.llm import LLMRouter


# provisional: Task 3 provides this
async def measured_adjustments(db, owner_id: uuid.UUID) -> dict[str, tuple[float, int]]:
    return {}


# provisional: Task 3 provides this
async def live_models(llm: LLMRouter, owner_id: uuid.UUID, provider_name: str) -> list[str] | None:
    return None


# ====================================================================== Models page view (Task 4)
from dataclasses import asdict  # noqa: E402
from typing import Any, get_args  # noqa: E402

from fastapi import Request  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402
from sqlalchemy.orm import selectinload  # noqa: E402

from argus.core.errors import Conflict, NotFound  # noqa: E402
from argus.db.models import Council, ModelPreference  # noqa: E402
from argus.providers.profiles import profile_for  # noqa: E402
from argus.services.autocouncil import (  # noqa: E402
    ROLE_NEEDS,
    Candidate,
    Fit,
    Strategy,
    candidates,
    fit,
    ranked,
)
from argus.services.councils import _find_member  # noqa: E402
from argus.services.price_feed import PriceFeed  # noqa: E402

DIMENSIONS = ("reasoning", "coding", "writing", "speed")


class ModelsView:
    """One owner's models as the page shows them: entries, per-role picks and retired seats.

    Picks go through ``ranked``, the same ranking the auto council uses, so the page shows what a
    run would choose. Excluded models are listed but never picked; a pinned model beats the ranking.
    """

    def __init__(
        self, db: AsyncSession, llm: LLMRouter, owner_id: uuid.UUID, feed: PriceFeed | None = None
    ) -> None:
        self.db, self.llm, self.owner_id, self.feed = db, llm, owner_id, feed
        self.pool: list[Candidate] = []
        self.prefs: dict[tuple[str, str], ModelPreference] = {}
        self._lists: dict[str, list[str] | None] = {}

    @classmethod
    async def for_request(cls, request: Request, db: AsyncSession, owner_id: uuid.UUID) -> ModelsView:
        """A loaded view for the owner, using the app's router and price feed."""
        view = cls(db, request.app.state.llm, owner_id, getattr(request.app.state, "price_feed", None))
        return await view.load()

    async def load(self) -> ModelsView:
        self.pool = await candidates(self.db, self.llm, self.owner_id, feed=self.feed, include_excluded=True)
        rows = await self.db.scalars(select(ModelPreference).where(ModelPreference.owner_id == self.owner_id))
        self.prefs = {(p.provider, p.model): p for p in rows}
        return self

    def _excluded(self, c: Candidate) -> bool:
        pref = self.prefs.get((c.provider, c.model))
        return bool(pref and pref.excluded)

    def _pinned(self, c: Candidate) -> list[str]:
        pref = self.prefs.get((c.provider, c.model))
        return list(pref.pinned_roles) if pref else []

    # ------------------------------------------------------------------ picks
    def pick(self, role: str, strategy: Strategy) -> tuple[Fit, bool] | None:
        """The best usable model for ``role`` and whether a pin chose it, or None for an empty pool."""
        usable = [c for c in self.pool if not self._excluded(c)]
        pins = [c for c in usable if role in self._pinned(c)]
        best = ranked(role, pins or usable, strategy=strategy)
        return (best[0], bool(pins)) if best else None

    def picks(self) -> dict[str, dict[str, dict[str, Any] | None]]:
        out: dict[str, dict[str, dict[str, Any] | None]] = {}
        for role in ROLE_NEEDS:
            out[role] = {}
            for strategy in get_args(Strategy):
                chosen = self.pick(role, strategy)
                out[role][strategy] = (
                    None
                    if chosen is None
                    else {
                        "provider": chosen[0].candidate.provider,
                        "model": chosen[0].candidate.model,
                        "seat_usd": chosen[0].seat_usd,
                        "pinned": chosen[1],
                    }
                )
        return out

    # ------------------------------------------------------------------ entries
    def entry(self, c: Candidate, strategy: Strategy) -> dict[str, Any]:
        price, prior, blended = c.price, profile_for(c.model), c.profile
        return {
            "provider": c.provider,
            "kind": c.kind,
            "model": c.model,
            "price": {"input": price.input, "output": price.output, "basis": price.basis},
            "prior": asdict(prior),
            "score": {d: round(getattr(blended, d), 1) for d in DIMENSIONS},
            "adjust": c.adjust,
            "evidence": c.evidence,
            "available": c.available,
            "excluded": self._excluded(c),
            "pinned_roles": self._pinned(c),
            "utility": {role: fit(role, c, strategy=strategy).utility for role in ROLE_NEEDS},
        }

    async def _live(self, provider: str) -> list[str] | None:
        if provider not in self._lists:
            self._lists[provider] = await live_models(self.llm, self.owner_id, provider)
        return self._lists[provider]

    async def other_models(self) -> list[dict[str, str]]:
        """Models the providers list that are not candidates (embeddings, speech and the like)."""
        known = {(c.provider, c.model) for c in self.pool}
        out: list[dict[str, str]] = []
        for provider in dict.fromkeys(c.provider for c in self.pool):
            for model in await self._live(provider) or []:
                if (provider, model) not in known:
                    out.append({"provider": provider, "model": model})
        return out

    async def retired(self) -> list[dict[str, str]]:
        """Seats whose model is missing from a provider list that was read; unreadable lists flag nothing."""
        councils = await self.db.scalars(
            select(Council)
            .where(Council.owner_id == self.owner_id)
            .options(selectinload(Council.members))
            .order_by(Council.name)
        )
        out: list[dict[str, str]] = []
        for council in councils:
            for m in sorted(council.members, key=lambda m: m.position):
                listed = await self._live(m.provider)
                if listed is not None and m.model not in listed:
                    out.append(
                        {
                            "council_id": str(council.id),
                            "council_name": council.name,
                            "member_id": str(m.id),
                            "member_name": m.name,
                            "role": m.role,
                            "provider": m.provider,
                            "model": m.model,
                        }
                    )
        return out

    async def snapshot(self, strategy: Strategy) -> dict[str, Any]:
        return {
            "strategy": strategy,
            "models": [self.entry(c, strategy) for c in self.pool],
            "other_models": await self.other_models(),
            "picks": self.picks(),
            "roles": list(ROLE_NEEDS),
            "feed": self.feed.status()
            if self.feed
            else {"enabled": False, "source": None, "fetched_at": None, "entries": 0},
            "retired_in_councils": await self.retired(),
        }

    # ------------------------------------------------------------------ preferences
    async def set_preference(
        self, provider: str, model: str, excluded: bool, pinned_roles: list[str], strategy: Strategy
    ) -> dict[str, Any]:
        """Store the owner's choice for a model and return its entry; no choice at all deletes the row."""
        target = next((c for c in self.pool if (c.provider, c.model) == (provider, model)), None)
        if target is None:
            raise NotFound("No such model on your providers")
        roles = list(dict.fromkeys(pinned_roles))
        pref = self.prefs.get((provider, model))
        if not excluded and not roles:
            if pref is not None:
                await self.db.delete(pref)
                del self.prefs[(provider, model)]
        else:
            if pref is None:
                pref = ModelPreference(owner_id=self.owner_id, provider=provider, model=model)
                self.db.add(pref)
                self.prefs[(provider, model)] = pref
            pref.excluded, pref.pinned_roles = excluded, roles
        await self.db.flush()
        return self.entry(target, strategy)

    # ------------------------------------------------------------------ replacing a retired model
    async def replace_member_model(self, council: Council, member_id: uuid.UUID, strategy: Strategy):
        """Point a seat at the strategy's pick for its role. Nothing changes when there is no pick."""
        member = _find_member(council, member_id)
        chosen = self.pick(member.role, strategy)
        if chosen is None:
            raise Conflict("No model is available to replace it with")
        member.provider, member.model = chosen[0].candidate.provider, chosen[0].candidate.model
        await self.db.flush()
        return member
