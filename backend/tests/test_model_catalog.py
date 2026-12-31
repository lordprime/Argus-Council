"""Measured blend, live model lists and the owner's exclusions and pins."""

from __future__ import annotations

import asyncio
import dataclasses
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import orjson
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import argus.services.autocouncil as autocouncil
import argus.services.model_catalog as catalog
from argus.cache.store import Cache, MemoryBackend
from argus.core.config import Settings
from argus.db.base import Base
from argus.db.models import (
    AgentPerformance,
    Council,
    CouncilMember,
    ModelPreference,
    ProviderConfig,
    Run,
    User,
)
from argus.evaluation import METRICS_VERSION
from argus.providers.base import ProviderError
from argus.providers.profiles import CallPrice
from argus.services.autocouncil import Candidate, PlannedSeat, assign_models, candidates
from argus.services.model_catalog import live_models, measured_adjustments
from argus.services.price_feed import PriceFeed


@pytest.fixture
async def sm(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/catalog.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


# ---------------------------------------------------------------- blend (numbers fed straight in)
def _summary(key: str, n: int, q: float | None = 0.5, *, missing: tuple[str, ...] = ()) -> dict:
    """A summarise() row whose four rates all shrink to ``q`` (the fabricated rate to 1 - q)."""
    rates = {
        "task_success_rate": q,
        "citation_validity": q,
        "fabricated_citation_rate": None if q is None else 1 - q,
        "claim_upheld_rate": q,
    }
    return {
        "key": key,
        "seat_records": n,
        "rates": {k: {"shrunk": None if k in missing else v} for k, v in rates.items()},
    }


@pytest.fixture
def feed_rows(monkeypatch):
    """Make measured_adjustments read these summaries instead of the database."""

    def use(*rows: dict) -> None:
        async def no_records(*a, **k):
            return [], False

        monkeypatch.setattr(catalog, "load_records", no_records)
        monkeypatch.setattr(catalog, "summarise", lambda records: list(rows))

    return use


async def test_blend_no_records(feed_rows, sm):
    feed_rows()
    async with sm() as s:
        assert await measured_adjustments(s, uuid.uuid4()) == {}


async def test_blend_single_model_has_no_average_to_compare_with(feed_rows, sm):
    feed_rows(_summary("a/x", 12, 0.9))
    async with sm() as s:
        assert await measured_adjustments(s, uuid.uuid4()) == {"a/x": (0.0, 12)}


async def test_blend_two_models_move_in_opposite_directions(feed_rows, sm):
    feed_rows(_summary("a/hi", 20, 0.9), _summary("a/lo", 60, 0.7))
    async with sm() as s:
        got = await measured_adjustments(s, uuid.uuid4())
    # q = 90 and 70, mean 80, so +5 and -5 before the weight n / (n + 20).
    assert got["a/hi"] == (pytest.approx(5 * 20 / 40), 20)
    assert got["a/lo"] == (pytest.approx(-5 * 60 / 80), 60)


async def test_blend_thin_model_is_adjusted_but_not_in_the_average(feed_rows, sm):
    feed_rows(_summary("a/hi", 10, 0.9), _summary("a/lo", 10, 0.7), _summary("a/new", 2, 1.0))
    async with sm() as s:
        got = await measured_adjustments(s, uuid.uuid4())
    # The average stays 80 (the two-record model is left out of it): (100 - 80) * 0.5 = +10.
    assert got["a/new"] == (pytest.approx(10 * 2 / 22), 2)
    assert got["a/hi"][0] == pytest.approx(5 * 10 / 30)


async def test_blend_needs_two_established_models(feed_rows, sm):
    feed_rows(_summary("a/one", 9, 0.9), _summary("a/two", 3, 0.1))
    async with sm() as s:
        got = await measured_adjustments(s, uuid.uuid4())
    assert got == {"a/one": (0.0, 9), "a/two": (0.0, 3)}


async def test_blend_clamps_at_fifteen(feed_rows, sm):
    feed_rows(_summary("a/best", 5, 1.0), _summary("a/worst", 5, 0.0), _summary("a/mid", 5, 0.5))
    async with sm() as s:
        got = await measured_adjustments(s, uuid.uuid4())
    # q 100 / 0 against a mean of 50 would be +-25: clamped to +-15, then weighted 5 / 25.
    assert got["a/best"][0] == pytest.approx(15 * 5 / 25)
    assert got["a/worst"][0] == pytest.approx(-15 * 5 / 25)
    assert got["a/mid"][0] == pytest.approx(0)


async def test_blend_leaves_missing_rates_out_of_the_mean(feed_rows, sm):
    feed_rows(
        _summary("a/x", 10, 0.9, missing=("task_success_rate", "claim_upheld_rate")),
        _summary("a/y", 10, 0.7),
        _summary("a/none", 10, None),
    )
    async with sm() as s:
        got = await measured_adjustments(s, uuid.uuid4())
    # x's q is the mean of its two remaining rates (both 90); a model with no rate at all has no
    # q and so no adjustment.
    assert got["a/x"][0] == pytest.approx(5 * 10 / 30)
    assert "a/none" not in got


async def test_blend_ignores_malformed_summaries(feed_rows, sm):
    feed_rows({"key": "a/x", "seat_records": 5, "rates": {}}, {"nonsense": True}, _summary("a/y", 0, 0.5))
    async with sm() as s:
        assert set(await measured_adjustments(s, uuid.uuid4())) <= {"a/y"}


async def test_blend_from_real_records_uses_the_ninety_day_window(sm):
    now = datetime.now(UTC)
    async with sm() as s:
        user = User(email="a@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        for model, ok, days in (("good", 5, 3), ("bad", 0, 3), ("old", 5, 200)):
            run = Run(owner_id=user.id, topic="t", status="completed")
            s.add(run)
            await s.flush()
            for i in range(5):
                s.add(
                    AgentPerformance(
                        run_id=run.id,
                        owner_id=user.id,
                        run_at=now - timedelta(days=days),
                        mode="general",
                        metrics_version=METRICS_VERSION,
                        run_status="completed",
                        member_id=f"m{i}",
                        provider="p",
                        model=model,
                        counts={"tasks": 5, "tasks_ok": ok},
                    )
                )
        await s.commit()
        got = await measured_adjustments(s, user.id)
        assert set(got) == {"p/good", "p/bad"}  # the 200-day-old records are outside the window
        assert got["p/good"][0] > 0 > got["p/bad"][0] and got["p/good"][1] == 5
        assert await measured_adjustments(s, uuid.uuid4()) == {}


# ---------------------------------------------------------------- Candidate
def test_candidate_defaults_leave_profile_and_price_unchanged():
    c = Candidate("a", "claude-opus-5-5", "strong", "api_key")
    assert (c.kind, c.adjust, c.evidence, c.available, c.pinned_roles) == ("", 0.0, 0, "unknown", ())
    assert c.profile.reasoning == 95 and c.price.basis == "listed"


def test_candidate_adjust_shifts_every_dimension_and_clamps():
    base = Candidate("a", "claude-opus-5-5", "strong", "api_key").profile
    up = Candidate("a", "claude-opus-5-5", "strong", "api_key", adjust=10.0).profile
    assert (up.reasoning, up.speed, up.source) == (100.0, base.speed + 10, base.source)
    down = Candidate("a", "mock-1", "fast", "api_key", adjust=-80.0).profile
    assert (down.reasoning, down.speed) == (0.0, 20.0)


def test_candidate_price_uses_the_feed_only_for_unlisted_models():
    feed = CallPrice(1.0, 2.0, "feed")
    assert Candidate("a", "brand-new", "balanced", "api_key", feed_price=feed).price == feed
    assert Candidate("a", "claude-opus-5-5", "strong", "api_key", feed_price=feed).price.basis == "listed"
    assert Candidate("a", "brand-new", "balanced", "account", feed_price=feed).price.basis == "subscription"


# ---------------------------------------------------------------- live lists and candidates
class FakeProvider:
    def __init__(self, models=None, error: Exception | None = None, delay: float = 0.0) -> None:
        self.models, self.error, self.delay, self.calls = models, error, delay, 0

    async def list_models(self):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.models


class FakeLLM:
    def __init__(self, providers: dict[str, FakeProvider]) -> None:
        self.providers = providers
        self.cache = Cache(MemoryBackend())
        self.cli = None
        self.price_feed = None
        self.resolving = self.most_resolving = 0
        self.resolve_delay = 0.0

    def available_system_providers(self):
        return []

    async def resolve(self, db, owner_id, name):
        self.resolving += 1
        self.most_resolving = max(self.most_resolving, self.resolving)
        try:
            await asyncio.sleep(self.resolve_delay)  # a database round trip on the shared session
        finally:
            self.resolving -= 1
        if name not in self.providers:
            raise ProviderError("gone", provider=name)
        return self.providers[name]


FEED = {"data": [{"id": "openai/gpt-6.2-sol", "pricing": {"prompt": "0.000002", "completion": "0.000008"}}]}


def _price_feed(sm) -> PriceFeed:
    settings = Settings(env="test", secret_key="x" * 40, model_price_feed_url="https://feed.test/m")
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=orjson.dumps(FEED)))
    return PriceFeed(sm, settings, http_transport=transport)


@pytest.fixture
async def owner(sm):
    async with sm() as s:
        user = User(email="o@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        s.add(ProviderConfig(owner_id=user.id, name="oa", kind="openai", default_model="my-default"))
        await s.commit()
        return user.id


async def _candidates(sm, llm, owner_id, **kw):
    async with sm() as s:
        return await candidates(s, llm, owner_id, **kw)


async def test_live_list_keeps_chat_models_and_prices_them_from_the_feed(sm, owner):
    feed = _price_feed(sm)
    await feed.refresh()
    llm = FakeLLM({"oa": FakeProvider(["gpt-6.2-sol", "text-embedding-3-large", "tts-1", "my-default"])})
    got = await _candidates(sm, llm, owner, feed=feed)
    assert [c.model for c in got] == ["my-default", "gpt-6.2-sol"]
    sol = got[1]
    assert (sol.available, sol.kind, sol.price.basis) == ("yes", "openai", "feed")
    assert got[0].available == "yes"


async def test_feed_defaults_to_the_routers(sm, owner):
    feed = _price_feed(sm)
    await feed.refresh()
    llm = FakeLLM({"oa": FakeProvider(["gpt-6.2-sol"])})
    llm.price_feed = feed
    got = await _candidates(sm, llm, owner)
    assert {c.model: c.price.basis for c in got}["gpt-6.2-sol"] == "feed"


async def test_failed_list_falls_back_to_default_and_suggestions(sm, owner):
    llm = FakeLLM({"oa": FakeProvider(error=ProviderError("boom", provider="oa"))})
    got = await _candidates(sm, llm, owner)
    assert [c.model for c in got][:2] == ["my-default", "gpt-6.3-astra"]
    assert {c.available for c in got} == {"unknown"}


@pytest.mark.parametrize("bad", [None, [], "nope", {"a": 1}, [1, None, ""]])
async def test_odd_list_payloads_never_break_candidates(sm, owner, bad):
    llm = FakeLLM({"oa": FakeProvider(bad)})
    got = await _candidates(sm, llm, owner)
    assert "my-default" in {c.model for c in got}


async def test_slow_list_times_out_into_the_fallback(sm, owner, monkeypatch):
    monkeypatch.setattr(catalog, "LIST_TIMEOUT_S", 0.05)
    llm = FakeLLM({"oa": FakeProvider(["gpt-6.2-sol"], delay=2.0)})
    got = await _candidates(sm, llm, owner)
    assert {c.available for c in got} == {"unknown"} and "my-default" in {c.model for c in got}


async def test_slow_lists_are_read_together_not_one_after_another(sm, owner):
    async with sm() as s:
        s.add(ProviderConfig(owner_id=owner, name="ob", kind="openai", default_model="b-default"))
        await s.commit()
    asked: set[str] = set()
    both = asyncio.Event()

    class Meets(FakeProvider):
        """Answers once the other list has been asked for too; read in turn, neither ever answers."""

        async def list_models(self):
            asked.add(self.models[0])
            if len(asked) == 2:
                both.set()
            await both.wait()
            return self.models

    llm = FakeLLM({"oa": Meets(["gpt-6.2-sol"]), "ob": Meets(["b-default"])})
    got = await asyncio.wait_for(_candidates(sm, llm, owner), 4)  # below the 5 s limit on one list
    assert {(c.provider, c.model) for c in got if c.available == "yes"} >= {
        ("oa", "gpt-6.2-sol"),
        ("ob", "b-default"),
    }


async def test_missing_provider_is_a_fallback_not_an_error(sm, owner):
    got = await _candidates(sm, FakeLLM({}), owner)
    assert {c.available for c in got} == {"unknown"}


async def test_live_models_reads_once_and_reports_unreadable_as_none(owner):
    prov = FakeProvider(["a", "b"])
    llm = FakeLLM({"oa": prov})
    assert await live_models(llm, owner, "oa") == ["a", "b"]
    assert await live_models(llm, owner, "oa") == ["a", "b"]
    assert prov.calls == 1  # the second read came from the cache
    assert await live_models(llm, owner, "missing") is None
    assert await live_models(FakeLLM({"oa": FakeProvider(error=RuntimeError("x"))}), owner, "oa") is None
    assert await live_models(FakeLLM({"oa": FakeProvider([])}), owner, "oa") is None  # empty = unreadable


async def test_a_caller_that_times_out_does_not_cancel_the_read_others_wait_on(owner, monkeypatch):
    llm = FakeLLM({"oa": FakeProvider(["a", "b"], delay=0.3)})
    monkeypatch.setattr(catalog, "LIST_TIMEOUT_S", 0.15)
    first = asyncio.create_task(live_models(llm, owner, "oa"))  # starts the read, gives up first
    await asyncio.sleep(0.1)
    monkeypatch.setattr(catalog, "LIST_TIMEOUT_S", 1.0)
    second = asyncio.create_task(live_models(llm, owner, "oa"))  # joins the same read
    assert await first is None
    assert await second == ["a", "b"]  # not a CancelledError
    assert llm.providers["oa"].calls == 1


async def test_a_waiter_that_times_out_leaves_the_owners_read_alone(owner, monkeypatch):
    llm = FakeLLM({"oa": FakeProvider(["a"], delay=0.3)})
    monkeypatch.setattr(catalog, "LIST_TIMEOUT_S", 1.0)
    first = asyncio.create_task(live_models(llm, owner, "oa"))
    await asyncio.sleep(0.05)
    monkeypatch.setattr(catalog, "LIST_TIMEOUT_S", 0.05)
    assert await live_models(llm, owner, "oa") is None  # the waiter gives up
    assert await first == ["a"]  # the owner still finishes and stores its result (no InvalidStateError)


async def test_a_failed_read_is_remembered_for_a_minute(owner):
    prov = FakeProvider(error=RuntimeError("down"))
    llm = FakeLLM({"oa": prov})
    assert await live_models(llm, owner, "oa") is None
    assert await live_models(llm, owner, "oa") is None
    assert prov.calls == 1  # the second answer did not wait on the provider again
    prov.error, prov.models = None, ["a"]
    await llm.cache.delete_best_effort(llm.cache.key("models_failed", str(owner), "oa"))  # a minute later
    assert await live_models(llm, owner, "oa") == ["a"]


async def test_a_list_that_arrives_after_a_timeout_is_still_used(owner, monkeypatch):
    monkeypatch.setattr(catalog, "LIST_TIMEOUT_S", 0.05)
    llm = FakeLLM({"oa": FakeProvider(["a"], delay=0.2)})
    assert await live_models(llm, owner, "oa") is None
    await asyncio.sleep(0.3)  # the read finished in the background and cached its answer
    assert await live_models(llm, owner, "oa") == ["a"]


async def test_providers_are_resolved_one_at_a_time_on_the_shared_session(sm, owner):
    async with sm() as s:
        for name in ("ob", "oc"):
            s.add(ProviderConfig(owner_id=owner, name=name, kind="openai", default_model=f"{name}-m"))
        await s.commit()
    llm = FakeLLM({n: FakeProvider([f"{n}-m"]) for n in ("oa", "ob", "oc")})
    llm.resolve_delay = 0.02
    seen: dict = {}
    got = await _candidates(sm, llm, owner, lists=seen)
    assert llm.most_resolving == 1
    assert seen == {"oa": ["oa-m"], "ob": ["ob-m"], "oc": ["oc-m"]}
    assert {c.provider for c in got} == {"oa", "ob", "oc"}


async def test_candidates_hand_back_the_lists_they_read(sm, owner):
    seen: dict = {}
    await _candidates(sm, FakeLLM({"oa": FakeProvider(["x", "tts-1"])}), owner, lists=seen)
    assert seen == {"oa": ["x", "tts-1"]}
    seen = {}
    await _candidates(sm, FakeLLM({}), owner, lists=seen)
    assert seen == {"oa": None}  # unreadable is recorded as None, not left out


async def test_the_measured_blend_is_kept_for_ten_minutes(sm, owner, monkeypatch):
    calls = []

    async def fake(db, owner_id):
        calls.append(owner_id)
        return {"oa/my-default": (4.0, 12)}

    monkeypatch.setattr(autocouncil, "measured_adjustments", fake)
    llm = FakeLLM({"oa": FakeProvider(["my-default"])})
    first = await _candidates(sm, llm, owner)
    second = await _candidates(sm, llm, owner)
    assert len(calls) == 1
    assert (second[0].adjust, second[0].evidence) == (first[0].adjust, first[0].evidence) == (4.0, 12)
    await _candidates(sm, FakeLLM({"oa": FakeProvider(["my-default"])}), uuid.uuid4())  # another owner
    assert len(calls) == 2


async def test_excluded_models_are_dropped_unless_asked_for(sm, owner):
    async with sm() as s:
        s.add(ModelPreference(owner_id=owner, provider="oa", model="gpt-6.2-sol", excluded=True))
        await s.commit()
    llm = FakeLLM({"oa": FakeProvider(["gpt-6.2-sol", "my-default"])})
    assert "gpt-6.2-sol" not in {c.model for c in await _candidates(sm, llm, owner)}
    every = await _candidates(sm, llm, owner, include_excluded=True)
    assert "gpt-6.2-sol" in {c.model for c in every}


async def test_pins_keep_known_roles_only_and_measurements_ride_along(sm, owner, monkeypatch):
    async with sm() as s:
        s.add(
            ModelPreference(
                owner_id=owner,
                provider="oa",
                model="my-default",
                pinned_roles=["chair", "historian", 7, None],
            )
        )
        await s.commit()

    async def fake(db, owner_id):
        return {"oa/my-default": (4.0, 12)}

    monkeypatch.setattr(autocouncil, "measured_adjustments", fake)
    llm = FakeLLM({"oa": FakeProvider(["my-default"])})
    (c,) = await _candidates(sm, llm, owner)
    assert c.pinned_roles == ("chair",) and (c.adjust, c.evidence) == (4.0, 12)


async def test_records_that_fail_to_load_do_not_fail_selection(sm, owner, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("records down")

    monkeypatch.setattr(autocouncil, "measured_adjustments", boom)
    got = await _candidates(sm, FakeLLM({"oa": FakeProvider(["my-default"])}), owner)
    assert [c.model for c in got] == ["my-default"] and got[0].adjust == 0.0


# ---------------------------------------------------------------- pins in assign_models
def _pool(**pins):
    pool = [
        Candidate("a", "claude-opus-5-5", "strong", "api_key"),
        Candidate("a", "claude-haiku-5-5", "fast", "api_key"),
        Candidate("a", "claude-sonnet-5-5", "balanced", "api_key"),
    ]
    return [dataclasses.replace(c, pinned_roles=tuple(pins.get(c.model, ()))) for c in pool]


@pytest.mark.parametrize("strategy", ["quality", "balanced", "economy"])
def test_a_pinned_model_beats_a_better_unpinned_one(strategy):
    seats = [PlannedSeat(role="chair", name="Chair")]
    notes = assign_models(seats, _pool(**{"claude-haiku-5-5": ["chair"]}), None, strategy=strategy)
    assert seats[0].model == "claude-haiku-5-5"
    assert "Chair: pinned to claude-haiku-5-5" in notes


def test_two_pins_on_one_role_pick_the_more_competent():
    seats = [PlannedSeat(role="chair", name="Chair")]
    pool = _pool(**{"claude-haiku-5-5": ["chair"], "claude-sonnet-5-5": ["chair"]})
    assign_models(seats, pool, None, strategy="economy")
    assert seats[0].model == "claude-sonnet-5-5"


def test_a_pin_for_another_role_or_a_missing_model_changes_nothing():
    base = [PlannedSeat(role="chair", name="Chair")]
    assign_models(base, _pool(), None)
    other = [PlannedSeat(role="chair", name="Chair")]
    notes = assign_models(other, _pool(**{"claude-haiku-5-5": ["writer"]}), None)
    assert other[0].model == base[0].model and not any("pinned" in n for n in notes)
    lone = [PlannedSeat(role="chair", name="Chair")]
    assign_models(lone, [c for c in _pool(**{"claude-haiku-5-5": ["chair"]}) if "haiku" not in c.model], None)
    assert lone[0].model == base[0].model


def test_custom_roles_ignore_pins():
    seats = [PlannedSeat(role="historian", name="Hist")]
    pool = _pool(**{"claude-haiku-5-5": ["historian"]})
    notes = assign_models(seats, pool, None, strategy="quality")
    assert seats[0].model == "claude-opus-5-5" and not any("pinned" in n for n in notes)


def test_pinned_seats_still_go_through_the_budget_fit():
    seats = [PlannedSeat(role="chair", name="Chair"), PlannedSeat(role="writer", name="Writer")]
    pool = _pool(**{"claude-opus-5-5": ["chair"]})
    assign_models(seats, pool, None, strategy="quality", budget_usd=0.5)
    assert all(s.model for s in seats)


# ---------------------------------------------------------------- the runtime chooser
async def test_the_cheaper_seat_chooser_never_returns_an_excluded_model(sm, owner):
    from argus.providers.profiles import register_profile
    from argus.runtime.agent import MemberSpec
    from argus.runtime.models import _choose

    register_profile("cheap-strong-x", {"reasoning": 95, "coding": 90, "writing": 90, "speed": 90})
    async with sm() as s:
        s.add(ModelPreference(owner_id=owner, provider="oa", model="cheap-strong-x", excluded=True))
        await s.commit()
    llm = FakeLLM({"oa": FakeProvider(["cheap-strong-x", "my-default"])})
    ctx = SimpleNamespace(extra={}, llm=llm, owner_id=owner, sessionmaker=sm)
    member = MemberSpec(
        id="m", name="n", role="chair", provider="oa", model="claude-opus-5-5", system_prompt=""
    )
    seat = await _choose(ctx, member, 50.0)
    assert seat.model != "cheap-strong-x"
    assert "cheap-strong-x" not in {c.model for c in ctx.extra["spawn_pool"]}


async def test_the_seats_own_model_is_priced_like_its_rivals(sm, owner):
    """The seat's model has a feed price in the pool, and a rival that is cheaper only by the guess loses."""
    from argus.runtime.agent import MemberSpec
    from argus.runtime.models import _choose

    class Feed:
        def lookup(self, kind, model):
            return CallPrice(0.01, 0.01, "feed") if model == "seat-model" else None

    llm = FakeLLM({"oa": FakeProvider(["seat-model", "rival-flash"])})
    llm.price_feed = Feed()
    ctx = SimpleNamespace(extra={}, llm=llm, owner_id=owner, sessionmaker=sm)
    member = MemberSpec(id="m", name="n", role="chair", provider="oa", model="seat-model", system_prompt="")
    # Priced at the feed's 0.01 the seat is already cheaper than any estimate, so it stays put.
    assert (await _choose(ctx, member, 0.0)).model == "seat-model"


# ---------------------------------------------------------------- the page's view, with the real catalog
async def _seat(sm, owner, provider, model, name="c"):
    async with sm() as s:
        council = Council(owner_id=owner, name=name)
        council.members.append(CouncilMember(name="Chair", role="chair", provider=provider, model=model))
        s.add(council)
        await s.commit()


async def test_retired_ignores_cli_seats_and_accepts_aliases(sm, owner):
    from argus.services.models_view import ModelsView

    await _seat(sm, owner, "claude-cli", "claude-opus-5-5", "cli")  # CLI lists are only suggestions
    await _seat(sm, owner, "oa", "gpt-6.2-sol", "alias")  # the list says a dated release
    await _seat(sm, owner, "oa", "gone-model", "gone")
    llm = FakeLLM({"oa": FakeProvider(["gpt-6.2-sol-2026-09-01", "my-default"])})
    async with sm() as s:
        view = await ModelsView(s, llm, owner).load()
        flagged = await view.retired()
    assert [r["model"] for r in flagged] == ["gone-model"]


async def test_a_view_reads_each_list_once(sm, owner):
    from argus.services.models_view import ModelsView

    prov = FakeProvider(["gpt-6.2-sol", "tts-1"])
    llm = FakeLLM({"oa": prov})
    async with sm() as s:
        view = await ModelsView(s, llm, owner).load()
        await view.other_models()
        await view.retired()
    assert prov.calls == 1 and llm.most_resolving == 1
