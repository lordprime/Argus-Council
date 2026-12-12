"""The Models page's view: what the owner can run, what it costs, how it scores and what each
strategy would pick. Kept apart from ``model_catalog`` because it builds on the auto council's
ranking, which itself reads from the catalog."""

from __future__ import annotations

import dataclasses
import uuid
from dataclasses import asdict
from typing import Any, get_args

from fastapi import Request
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from argus.api.schemas import MemberPatch
from argus.core.errors import Conflict, GuardrailViolation, NotFound
from argus.db.models import Council, ModelPreference
from argus.providers.profiles import profile_for
from argus.services.autocouncil import (
    ROLE_NEEDS,
    Candidate,
    Fit,
    Strategy,
    candidates,
    fit,
    model_tier,
    pinned_choice,
    ranked,
)
from argus.services.councils import find_member, update_member
from argus.services.llm import LLMRouter
from argus.services.model_catalog import live_models
from argus.services.price_feed import PriceFeed, id_variants

DIMENSIONS = ("reasoning", "coding", "writing", "speed")


class ModelsView:
    """One owner's models as the page shows them: entries, per-role picks and retired seats.

    Picks go through ``ranked`` and ``pinned_choice``, the same ranking and pin rule the auto council
    uses, so the page shows what a run would choose. Excluded models are listed but never picked; a pinned
    model beats the ranking.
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
        self.pool = await candidates(
            self.db, self.llm, self.owner_id, feed=self.feed, include_excluded=True, lists=self._lists
        )
        rows = await self.db.scalars(select(ModelPreference).where(ModelPreference.owner_id == self.owner_id))
        self.prefs = {(p.provider, p.model): p for p in rows}
        self.pool += self._orphans()
        return self

    def _api_providers(self) -> set[str]:
        """The providers whose model lists say what is on offer; CLI lists are only suggestions."""
        return {c.provider for c in self.pool if c.auth == "api_key"}

    def _orphan(self, provider: str, model: str) -> Candidate:
        """A model the owner has a preference for that its provider no longer offers."""
        sibling = next((c for c in self.pool if c.provider == provider), None)
        pref = self.prefs.get((provider, model))
        return Candidate(
            provider,
            model,
            model_tier(model),
            "api_key",
            self_hosted=bool(sibling and sibling.self_hosted),
            kind=sibling.kind if sibling else "",
            available="no",
            pinned_roles=tuple(r for r in (pref.pinned_roles if pref else []) if r in ROLE_NEEDS),
        )

    def _orphans(self) -> list[Candidate]:
        """Saved preferences for models missing from a list that was read, so they can still be cleared."""
        known = {(c.provider, c.model) for c in self.pool}
        readable = self._api_providers()
        return [
            self._orphan(provider, model)
            for provider, model in self.prefs
            if (provider, model) not in known
            and provider in readable
            and self._lists.get(provider) is not None
            and model not in self._lists[provider]
        ]

    def _excluded(self, c: Candidate) -> bool:
        pref = self.prefs.get((c.provider, c.model))
        return bool(pref and pref.excluded)

    # ------------------------------------------------------------------ picks
    def pick(self, role: str, strategy: Strategy) -> tuple[Fit, bool] | None:
        """The best usable model for ``role`` and whether a pin chose it, or None for an empty pool."""
        options = ranked(
            role, [c for c in self.pool if c.available != "no" and not self._excluded(c)], strategy=strategy
        )
        pinned = pinned_choice(role, options)
        if pinned is not None:
            return pinned, True
        return (options[0], False) if options else None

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
            "pinned_roles": list(c.pinned_roles),
            "utility": {role: fit(role, c, strategy=strategy).utility for role in ROLE_NEEDS},
        }

    async def _live(self, provider: str) -> list[str] | None:
        """A provider's list: the one the pool was built from, else read now."""
        if provider not in self._lists:
            self._lists[provider] = await live_models(self.llm, self.owner_id, provider, db=self.db)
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
        """Seats on an API-key provider whose model is missing from a list that was read.

        Unreadable lists flag nothing, and neither do CLI seats (their lists are only suggestions). A
        seat's model counts as listed when its normalised or undated form is (an alias, a dated
        release, or Ollama's ``x`` for ``x:latest``).
        """
        councils = await self.db.scalars(
            select(Council)
            .where(Council.owner_id == self.owner_id)
            .options(selectinload(Council.members))
            .order_by(Council.name)
        )
        providers = self._api_providers()
        out: list[dict[str, str]] = []
        for council in councils:
            for m in sorted(council.members, key=lambda m: m.position):
                listed = await self._live(m.provider) if m.provider in providers else None
                if listed is None:
                    continue
                forms = {form for name in listed for form in id_variants(name)}
                if not forms.intersection(id_variants(m.model)):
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
        """Store the owner's choice for a model and return its entry; no choice at all deletes the row.

        A model that is not in the pool can still have its row cleared (it may have been retired).
        """
        target = next((c for c in self.pool if (c.provider, c.model) == (provider, model)), None)
        roles = list(dict.fromkeys(pinned_roles))
        clearing = not excluded and not roles
        pref = self.prefs.get((provider, model))
        if target is None:
            if not (clearing and pref is not None):
                raise NotFound("No such model on your providers")
            target = self._orphan(provider, model)
        if clearing:
            if pref is not None:
                await self.db.delete(pref)
                del self.prefs[(provider, model)]
        else:
            await self._save(provider, model, excluded, roles)
        await self.db.flush()
        target = dataclasses.replace(target, pinned_roles=tuple(r for r in roles if r in ROLE_NEEDS))
        self.pool = [target if (c.provider, c.model) == (provider, model) else c for c in self.pool]
        return self.entry(target, strategy)

    async def _save(self, provider: str, model: str, excluded: bool, roles: list[str]) -> None:
        """Create or update the row. If another request created it first, update theirs."""
        pref = self.prefs.get((provider, model))
        if pref is None:
            pref = ModelPreference(
                owner_id=self.owner_id, provider=provider, model=model, excluded=excluded, pinned_roles=roles
            )
            try:
                async with self.db.begin_nested():
                    self.db.add(pref)
                    await self.db.flush()
                self.prefs[(provider, model)] = pref
                return
            except IntegrityError:
                pref = await self.db.scalar(
                    select(ModelPreference).where(
                        ModelPreference.owner_id == self.owner_id,
                        ModelPreference.provider == provider,
                        ModelPreference.model == model,
                    )
                )
                if pref is None:
                    raise Conflict("The preference changed while saving; try again") from None
                self.prefs[(provider, model)] = pref
        pref.excluded, pref.pinned_roles = excluded, roles

    # ------------------------------------------------------------------ replacing a retired model
    async def replace_member_model(self, council: Council, member_id: uuid.UUID, strategy: Strategy):
        """Point a seat at the strategy's pick for its role. Nothing changes when there is no pick."""
        member = find_member(council, member_id)
        chosen = self.pick(member.role, strategy)
        if chosen is None:
            raise Conflict("No model is available to replace it with")
        try:  # the same checks as editing the seat by hand (a name too long for the column is refused)
            patch = MemberPatch(provider=chosen[0].candidate.provider, model=chosen[0].candidate.model)
        except ValidationError as exc:
            raise GuardrailViolation("The chosen model's id cannot be saved on a seat") from exc
        return await update_member(self.db, council, member_id, patch)
