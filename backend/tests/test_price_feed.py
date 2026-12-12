"""Price feed: parsing, fetching, storing and looking up list prices from OpenRouter."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import orjson
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from argus.core.config import Settings
from argus.db.base import Base
from argus.db.models import ModelPreference, ModelPrice, User
from argus.providers.profiles import CallPrice, price_for
from argus.services.price_feed import FEED_PREFIX, PriceFeed, normalise_model_id, parse_feed

URL = "https://feed.test/api/v1/models"


def _entry(model_id: str, prompt: object = "0.0000025", completion: object = "0.00001") -> dict:
    return {"id": model_id, "pricing": {"prompt": prompt, "completion": completion}}


GOOD = {
    "data": [
        _entry("openai/gpt-6.2-sol"),
        _entry("anthropic/claude-sonnet-5.5", "0.000003", "0.000015"),
        _entry("google/gemini-3-pro", "0.000001", "0.000004"),
        _entry("openrouter/auto", "0.000002", "0.000006"),
    ]
}


class Server:
    """A stand-in for the feed that counts requests."""

    def __init__(self, handler=None) -> None:
        self.calls = 0
        self.handler = handler or (lambda request: httpx.Response(200, content=orjson.dumps(GOOD)))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        return self.handler(request)


@pytest.fixture
async def sm(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/feed.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def _feed(sm, server: Server, url: str = URL) -> PriceFeed:
    settings = Settings(env="test", secret_key="x" * 40, model_price_feed_url=url)
    return PriceFeed(sm, settings, http_transport=httpx.MockTransport(server))


# ---------------------------------------------------------------- normalise / parse
@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("openai/GPT-6.2-Sol", "gpt-6-2-sol"),
        ("anthropic/claude-sonnet-5.5", "claude-sonnet-5-5"),
        ("a/b/c.d", "c-d"),
        ("plain", "plain"),
        ("", ""),
        ("trailing/", ""),
    ],
)
def test_normalise(raw, want):
    assert normalise_model_id(raw) == want


def test_feed_prefix_table():
    assert FEED_PREFIX == {
        "openai": "openai/",
        "anthropic": "anthropic/",
        "gemini": "google/",
        "mistral": "mistralai/",
        "deepseek": "deepseek/",
        "xai": "x-ai/",
    }


def test_parse_good():
    assert parse_feed({"data": [_entry("openai/gpt-6.2-sol")]}) == {"openai/gpt-6.2-sol": (2.5, 10.0)}


@pytest.mark.parametrize(
    "entry",
    [
        _entry("openai/gpt-6.2-sol:free"),
        _entry("x/zero", "0", "0.00001"),
        _entry("x/zero2", "0.00001", "0"),
        _entry("x/neg", "-1", "-1"),
        _entry("x/text", "cheap", "0.00001"),
        _entry("x/nan", "nan", "0.00001"),
        _entry("x/inf", "inf", "0.00001"),
        _entry("x/none", None, None),
        _entry("x/bool", True, True),
        {"id": "x/nopricing"},
        {"id": "x/badpricing", "pricing": "free"},
        {"id": "x/missing", "pricing": {"prompt": "0.1"}},
        {"pricing": {"prompt": "0.1", "completion": "0.1"}},
        {"id": 7, "pricing": {"prompt": "0.1", "completion": "0.1"}},
        {"id": "x" * 201, "pricing": {"prompt": "0.1", "completion": "0.1"}},
        "string",
        None,
        42,
        ["list"],
    ],
)
def test_parse_skips_bad_entries(entry):
    assert parse_feed({"data": [entry]}) == {}


def test_parse_keeps_good_beside_bad():
    assert parse_feed({"data": ["junk", _entry("a/ok"), None, _entry("b/free:free")]}) == {
        "a/ok": (2.5, 10.0)
    }


@pytest.mark.parametrize("payload", [None, [], "x", 3, {}, {"data": None}, {"data": {}}, {"data": "x"}])
def test_parse_bad_payload(payload):
    assert parse_feed(payload) == {}


# ---------------------------------------------------------------- refresh
async def test_refresh_stores_and_looks_up(sm):
    server = Server()
    feed = _feed(sm, server)
    assert await feed.refresh() == 4
    assert server.calls == 1
    async with sm() as s:
        assert {r.catalog_id for r in (await s.scalars(select(ModelPrice))).all()} == {
            "openai/gpt-6.2-sol",
            "anthropic/claude-sonnet-5.5",
            "google/gemini-3-pro",
            "openrouter/auto",
        }
    status = feed.status()
    assert status["enabled"] is True
    assert status["source"] == URL
    assert status["entries"] == 4
    assert status["fetched_at"] is not None


async def test_refresh_sends_no_credentials(sm):
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=GOOD)

    await _feed(sm, Server(handler)).refresh()
    assert str(seen[0].url) == URL
    assert seen[0].method == "GET"
    for header in ("authorization", "cookie", "x-api-key"):
        assert header not in seen[0].headers


async def test_refresh_skipped_when_fresh_unless_forced(sm):
    server = Server()
    feed = _feed(sm, server)
    await feed.refresh()
    assert await feed.refresh() == 4
    assert server.calls == 1
    await feed.refresh(force=True)
    assert server.calls == 2


async def test_refresh_when_stale(sm):
    server = Server()
    feed = _feed(sm, server)
    await feed.refresh()
    async with sm() as s:
        for row in (await s.scalars(select(ModelPrice))).all():
            row.fetched_at = datetime.now(UTC) - timedelta(days=2)
        await s.commit()
    await feed.load()
    await feed.refresh()
    assert server.calls == 2


async def test_fresh_stored_copy_survives_restart(sm):
    await _feed(sm, Server()).refresh()
    server = Server()
    again = _feed(sm, server)
    await again.load()
    assert await again.refresh() == 4
    assert server.calls == 0
    assert again.lookup("openai", "gpt-6.2-sol") == CallPrice(2.5, 10.0, "feed")


async def test_refresh_replaces_the_old_copy(sm):
    feed = _feed(sm, Server())
    await feed.refresh()
    feed.http_transport = httpx.MockTransport(
        Server(lambda r: httpx.Response(200, json={"data": [_entry("a/new")]}))
    )
    assert await feed.refresh(force=True) == 1
    assert feed.lookup("openai", "gpt-6.2-sol") is None
    async with sm() as s:
        assert [r.catalog_id for r in (await s.scalars(select(ModelPrice))).all()] == ["a/new"]


async def test_disabled_makes_no_request(sm):
    server = Server()
    feed = _feed(sm, server, url="")
    assert await feed.refresh(force=True) == 0
    assert server.calls == 0
    assert feed.status() == {"enabled": False, "source": None, "fetched_at": None, "entries": 0}
    assert feed.lookup("openai", "gpt-6.2-sol") is None


async def test_http_500_keeps_old_copy(sm):
    feed = _feed(sm, Server())
    await feed.refresh()
    feed.http_transport = httpx.MockTransport(Server(lambda r: httpx.Response(500)))
    assert await feed.refresh(force=True) == 0
    assert feed.lookup("openai", "gpt-6.2-sol") is not None
    assert feed.status()["entries"] == 4


async def test_timeout_keeps_old_copy(sm):
    def boom(request):
        raise httpx.ReadTimeout("slow", request=request)

    feed = _feed(sm, Server())
    await feed.refresh()
    feed.http_transport = httpx.MockTransport(Server(boom))
    assert await feed.refresh(force=True) == 0
    assert feed.lookup("openai", "gpt-6.2-sol") is not None


async def test_unexpected_exception_is_contained(sm):
    def boom(request):
        raise RuntimeError("weird")

    assert await _feed(sm, Server(boom)).refresh() == 0


@pytest.mark.parametrize(
    "body",
    [b"not json", b"[]", b'{"data": "x"}', b'{"data": []}', b'{"data": [{"id": "a/free:free"}]}', b""],
)
async def test_unusable_body_keeps_old_copy(sm, body):
    feed = _feed(sm, Server())
    await feed.refresh()
    feed.http_transport = httpx.MockTransport(Server(lambda r: httpx.Response(200, content=body)))
    assert await feed.refresh(force=True) == 0
    assert feed.status()["entries"] == 4


async def test_oversized_body_rejected(sm):
    big = b'{"data": [], "pad": "' + b"x" * (10 * 1024 * 1024) + b'"}'
    feed = _feed(sm, Server(lambda r: httpx.Response(200, content=big)))
    assert await feed.refresh() == 0
    assert feed.status()["entries"] == 0


async def test_oversized_declared_length_rejected(sm):
    feed = _feed(
        sm,
        Server(
            lambda r: httpx.Response(200, headers={"content-length": str(50 * 1024 * 1024)}, content=b"{}")
        ),
    )
    assert await feed.refresh() == 0


async def test_redirect_is_not_followed(sm):
    server = Server(lambda r: httpx.Response(302, headers={"location": "https://evil.test/"}))
    assert await _feed(sm, server).refresh() == 0
    assert server.calls == 1


async def test_load_with_no_table_does_not_raise(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/empty.db")
    feed = _feed(async_sessionmaker(engine), Server())
    await feed.load()
    assert feed.status()["entries"] == 0
    await engine.dispose()


async def test_loop_refreshes_then_sleeps(sm, monkeypatch):
    import asyncio

    server = Server()
    feed = _feed(sm, server)
    slept: list[float] = []

    async def fake_sleep(seconds):
        slept.append(seconds)
        raise asyncio.CancelledError

    monkeypatch.setattr("argus.services.price_feed.asyncio.sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await feed.loop()
    assert server.calls == 1
    assert 86_000 < slept[0] <= 86_400


# ---------------------------------------------------------------- lookup
@pytest.fixture
async def loaded(sm):
    feed = _feed(sm, Server())
    await feed.refresh()
    return feed


async def test_lookup_exact(loaded):
    assert loaded.lookup("openai", "gpt-6.2-sol") == CallPrice(2.5, 10.0, "feed")


async def test_lookup_dated_falls_back(loaded):
    assert loaded.lookup("openai", "gpt-6.2-sol-2026-09-01") == CallPrice(2.5, 10.0, "feed")
    assert loaded.lookup("openai", "gpt-6.2-sol-20260901") == CallPrice(2.5, 10.0, "feed")


async def test_lookup_dots_and_dashes(loaded):
    assert loaded.lookup("anthropic", "claude-sonnet-5-5") == CallPrice(3.0, 15.0, "feed")
    assert loaded.lookup("anthropic", "Claude-Sonnet-5.5") == CallPrice(3.0, 15.0, "feed")


async def test_lookup_gemini_uses_google_prefix(loaded):
    assert loaded.lookup("gemini", "gemini-3-pro") == CallPrice(1.0, 4.0, "feed")


async def test_lookup_openrouter_matches_as_is(loaded):
    assert loaded.lookup("openrouter", "openai/gpt-6.2-sol") == CallPrice(2.5, 10.0, "feed")
    assert loaded.lookup("openrouter", "openrouter/auto") == CallPrice(2.0, 6.0, "feed")
    assert loaded.lookup("openrouter", "gpt-6.2-sol") is None


async def test_lookup_does_not_cross_providers(loaded):
    assert loaded.lookup("anthropic", "gpt-6.2-sol") is None
    assert loaded.lookup("mistral", "gpt-6.2-sol") is None


@pytest.mark.parametrize("kind", ["groq", "mock", "ollama", "openai-cli", "", "OPENAI "])
async def test_lookup_unmapped_kinds(loaded, kind):
    assert loaded.lookup(kind, "gpt-6.2-sol") is None


@pytest.mark.parametrize("model", ["", "   ", "/", "nope", "gpt-6.2-sol-", "x" * 5000, "gpt\x00"])
async def test_lookup_absurd_models(loaded, model):
    assert loaded.lookup("openai", model) is None


async def test_a_stored_copy_stops_pricing_when_the_feed_is_turned_off(sm):
    on = _feed(sm, Server())
    await on.refresh()
    assert on.lookup("openai", "gpt-6.2-sol") is not None
    off = _feed(sm, Server(), url="")
    await off.load()  # the old copy is still in the table and in memory
    assert off.status()["entries"] > 0 and off.status()["enabled"] is False
    assert off.lookup("openai", "gpt-6.2-sol") is None
    assert off.lookup("openrouter", "openai/gpt-6.2-sol") is None


def test_id_variants_cover_dates_dots_prefixes_and_latest():
    from argus.services.price_feed import id_variants

    assert id_variants("GPT-6.2-Sol-2026-09-01") == ("gpt-6-2-sol-2026-09-01", "gpt-6-2-sol")
    assert id_variants("llama3:latest") == ("llama3",)
    assert id_variants("  openai/gpt-x ") == ("gpt-x",)
    assert id_variants("") == ("",)


async def test_lookup_empty_feed_is_none(sm):
    assert _feed(sm, Server()).lookup("openai", "gpt-6.2-sol") is None


# ---------------------------------------------------------------- price_for
def test_listed_model_ignores_feed():
    feed = CallPrice(0.01, 0.01, "feed")
    got = price_for("claude-sonnet-5-5", feed=feed)
    assert got.basis == "listed"
    assert got.input != 0.01


def test_unlisted_model_takes_feed_price():
    feed = CallPrice(2.5, 10.0, "feed")
    assert price_for("some-unlisted-model-xyz", feed=feed) == feed


def test_feed_beats_reference_and_estimate():
    feed = CallPrice(9.0, 9.0, "feed")
    assert price_for("zzz-unknown", feed=feed).basis == "feed"


def test_subscription_and_self_hosted_beat_feed():
    feed = CallPrice(2.5, 10.0, "feed")
    assert price_for("zzz", auth="account", feed=feed).basis == "subscription"
    assert price_for("zzz", self_hosted=True, feed=feed).basis == "self_hosted"


def test_no_feed_is_unchanged():
    assert price_for("zzz-unknown").basis == "estimated"


# ---------------------------------------------------------------- orm
async def test_preference_unique_per_owner(sm):
    async with sm() as s:
        user = User(email="a@example.com", password_hash="x")
        s.add(user)
        await s.flush()
        s.add(ModelPreference(owner_id=user.id, provider="openai", model="m"))
        await s.commit()
        row = (await s.scalars(select(ModelPreference))).one()
        assert row.excluded is False
        assert row.pinned_roles == []
        s.add(ModelPreference(owner_id=user.id, provider="openai", model="m"))
        with pytest.raises(IntegrityError):
            await s.commit()


def test_default_test_settings_have_the_feed_off(settings):
    assert settings.model_price_feed_url == ""


async def test_loop_waits_until_the_copy_is_a_day_old(sm, monkeypatch):
    import asyncio

    feed = _feed(sm, Server())
    await feed.refresh()
    slept: list[float] = []

    async def fake_sleep(seconds):
        slept.append(seconds)
        raise asyncio.CancelledError

    monkeypatch.setattr("argus.services.price_feed.asyncio.sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await feed.loop()
    assert 86_000 < slept[0] <= 86_400


async def test_loop_retries_soon_after_a_failed_fetch(sm, monkeypatch):
    import asyncio

    feed = _feed(sm, Server(lambda r: httpx.Response(500)))
    slept: list[float] = []

    async def fake_sleep(seconds):
        slept.append(seconds)
        raise asyncio.CancelledError

    monkeypatch.setattr("argus.services.price_feed.asyncio.sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await feed.loop()
    assert slept == [3600.0]


@pytest.mark.parametrize("price", ["1e308", "1e300", 1e301, "1e12", "100"])
def test_parse_rejects_overflowing_or_absurd_prices(price):
    assert parse_feed({"data": [_entry("a/big", price, "0.00001")]}) == {}


async def test_store_conflict_adopts_the_winners_copy(sm, monkeypatch):
    winner = _feed(sm, Server())
    await winner.refresh()
    loser = _feed(sm, Server(lambda r: httpx.Response(200, json={"data": [_entry("a/mine")]})))

    async def conflict(prices, now):
        raise RuntimeError("duplicate key")

    monkeypatch.setattr(loser, "_store", conflict)
    assert await loser.refresh(force=True) == 4
    assert loser.lookup("openai", "gpt-6.2-sol") is not None
    assert loser.lookup("openai", "mine") is None


async def test_store_failure_with_nothing_stored_returns_zero(sm, monkeypatch):
    feed = _feed(sm, Server())

    async def broken(prices, now):
        raise RuntimeError("db down")

    monkeypatch.setattr(feed, "_store", broken)
    assert await feed.refresh() == 0
    assert feed.status()["entries"] == 0
