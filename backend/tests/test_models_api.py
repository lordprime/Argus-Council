"""The Models API: the view the page reads, preferences, feed refresh and retired-model replacement.

The catalog is stood in for by monkeypatching ``candidates`` and ``live_models``, so these tests
cover the view and the routes, not how candidates are built.
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from argus.db.models import ModelPreference
from argus.providers.profiles import profile_for
from argus.services import models_view
from argus.services.autocouncil import ROLE_NEEDS, Candidate, fit
from tests.conftest import register_and_login

API = "/api/v1"
NO_COUNCIL = "00000000-0000-0000-0000-000000000000"


def cand(provider: str, model: str, **extra) -> Candidate:
    return Candidate(provider, model, "balanced", "api_key", kind=provider, available="yes", **extra)


POOL = [cand("openai", "gpt-6.2-sol", adjust=2.1, evidence=37), cand("openai", "gpt-6-luna")]


@pytest.fixture
def catalog(monkeypatch):
    """Patch the pool and the live lists; tests change ``state`` to steer them."""
    state = {"pool": list(POOL), "live": {"openai": ["gpt-6.2-sol", "gpt-6-luna", "tts-1"]}}

    async def fake_candidates(
        db, llm, owner_id, preferred=None, *, feed=None, include_excluded=False, lists=None
    ):
        if lists is not None:  # the real candidates() hands back the lists it read
            lists.update({c.provider: state["live"].get(c.provider) for c in state["pool"]})
        prefs = {
            (p.provider, p.model): p
            for p in await db.scalars(select(ModelPreference).where(ModelPreference.owner_id == owner_id))
        }
        out = []
        for c in state["pool"]:  # what the real candidates() does with the owner's preferences
            pref = prefs.get((c.provider, c.model))
            if pref and pref.excluded and not include_excluded:
                continue
            out.append(dataclasses.replace(c, pinned_roles=tuple(pref.pinned_roles) if pref else ()))
        return out

    async def fake_live(llm, owner_id, provider_name, *, db=None):
        return state["live"].get(provider_name)

    monkeypatch.setattr(models_view, "candidates", fake_candidates)
    monkeypatch.setattr(models_view, "live_models", fake_live)
    return state


async def make_council(client, auth, provider="openai", model="gpt-5", role="chair", name="c1"):
    body = {"name": name, "members": [{"name": "Chair", "role": role, "provider": provider, "model": model}]}
    r = await client.post(f"{API}/councils", json=body, headers=auth)
    assert r.status_code == 201, r.text
    return r.json()


async def key(client, auth, scopes):
    r = await client.post(f"{API}/auth/api-keys", json={"name": "k", "scopes": scopes}, headers=auth)
    return {"X-API-Key": r.json()["key"]}


# ------------------------------------------------------------------ GET /models
async def test_view_shape(client, auth, catalog):
    r = await client.get(f"{API}/models?strategy=economy", headers=auth)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["strategy"] == "economy"
    assert body["roles"] == list(ROLE_NEEDS)
    assert set(body["feed"]) == {"enabled", "source", "fetched_at", "entries"}
    assert body["retired_in_councils"] == []
    sol = next(m for m in body["models"] if m["model"] == "gpt-6.2-sol")
    assert sol["provider"] == "openai" and sol["kind"] == "openai"
    assert set(sol["price"]) == {"input", "output", "basis"}
    assert set(sol["prior"]) == {"reasoning", "coding", "writing", "speed", "source"}
    assert set(sol["score"]) == {"reasoning", "coding", "writing", "speed"}
    assert (sol["adjust"], sol["evidence"], sol["available"]) == (2.1, 37, "yes")
    assert sol["excluded"] is False and sol["pinned_roles"] == []
    assert sol["prior"]["reasoning"] == profile_for("gpt-6.2-sol").reasoning


async def test_utility_matches_the_ranking_the_auto_council_uses(client, auth, catalog):
    body = (await client.get(f"{API}/models?strategy=quality", headers=auth)).json()
    sol = next(m for m in body["models"] if m["model"] == "gpt-6.2-sol")
    assert set(sol["utility"]) == set(ROLE_NEEDS)
    for role, value in sol["utility"].items():
        assert value == fit(role, POOL[0], strategy="quality").utility


async def test_picks_cover_every_role_and_strategy(client, auth, catalog):
    picks = (await client.get(f"{API}/models", headers=auth)).json()["picks"]
    assert set(picks) == set(ROLE_NEEDS)
    chair = picks["chair"]
    assert set(chair) == {"quality", "balanced", "economy"}
    assert set(chair["quality"]) == {"provider", "model", "seat_usd", "pinned"}
    assert chair["quality"]["pinned"] is False


async def test_default_strategy_is_balanced(client, auth, catalog):
    assert (await client.get(f"{API}/models", headers=auth)).json()["strategy"] == "balanced"


@pytest.mark.parametrize("strategy", ["cheap", "", "QUALITY", "balanced;drop", "x" * 5000])
async def test_bad_strategy_is_422(client, auth, catalog, strategy):
    assert (await client.get(f"{API}/models", params={"strategy": strategy}, headers=auth)).status_code == 422


async def test_needs_authentication(client, catalog):
    assert (await client.get(f"{API}/models")).status_code == 401


async def test_read_only_key_can_read(client, auth, catalog):
    ro = await key(client, auth, [])
    assert (await client.get(f"{API}/models", headers=ro)).status_code == 200


async def test_empty_pool_gives_null_picks(client, auth, catalog):
    catalog["pool"] = []
    body = (await client.get(f"{API}/models", headers=auth)).json()
    assert body["models"] == [] and all(
        all(v is None for v in strategies.values()) for strategies in body["picks"].values()
    )


async def test_other_models_are_listed_but_not_candidates(client, auth, catalog):
    body = (await client.get(f"{API}/models", headers=auth)).json()
    assert body["other_models"] == [{"provider": "openai", "model": "tts-1"}]


async def test_unreadable_list_gives_no_other_models(client, auth, catalog):
    catalog["live"] = {}
    assert (await client.get(f"{API}/models", headers=auth)).json()["other_models"] == []


# ------------------------------------------------------------------ preferences
async def put_pref(client, auth, **over):
    body = {"provider": "openai", "model": "gpt-6-luna", "excluded": False, "pinned_roles": []} | over
    return await client.put(f"{API}/models/preferences", json=body, headers=auth)


async def test_exclude_keeps_the_model_listed_but_never_picked(client, auth, catalog):
    r = await put_pref(client, auth, model="gpt-6.2-sol", excluded=True)
    assert r.status_code == 200 and r.json()["excluded"] is True
    body = (await client.get(f"{API}/models", headers=auth)).json()
    assert any(m["model"] == "gpt-6.2-sol" and m["excluded"] for m in body["models"])
    for strategies in body["picks"].values():
        assert all(p["model"] != "gpt-6.2-sol" for p in strategies.values())


async def test_excluding_everything_empties_the_picks(client, auth, catalog):
    for model in ("gpt-6.2-sol", "gpt-6-luna"):
        await put_pref(client, auth, model=model, excluded=True)
    picks = (await client.get(f"{API}/models", headers=auth)).json()["picks"]
    assert picks["chair"]["balanced"] is None


async def test_pin_wins_whatever_the_strategy(client, auth, catalog):
    r = await put_pref(client, auth, model="gpt-6-luna", pinned_roles=["chair", "chair"])
    assert r.status_code == 200 and r.json()["pinned_roles"] == ["chair"]
    chair = (await client.get(f"{API}/models", headers=auth)).json()["picks"]["chair"]
    for strategy in ("quality", "balanced", "economy"):
        assert chair[strategy]["model"] == "gpt-6-luna" and chair[strategy]["pinned"] is True


async def test_pin_on_an_excluded_model_is_ignored(client, auth, catalog):
    await put_pref(client, auth, model="gpt-6-luna", excluded=True, pinned_roles=["chair"])
    chair = (await client.get(f"{API}/models", headers=auth)).json()["picks"]["chair"]
    assert chair["balanced"]["model"] == "gpt-6.2-sol" and chair["balanced"]["pinned"] is False


async def test_clearing_a_preference_deletes_the_row(client, auth, app, catalog):
    await put_pref(client, auth, pinned_roles=["writer"])
    await put_pref(client, auth)
    async with app.state.db.sessionmaker() as s:
        assert (await s.scalars(select(ModelPreference))).all() == []


async def test_update_reuses_the_row(client, auth, app, catalog):
    await put_pref(client, auth, pinned_roles=["writer"])
    await put_pref(client, auth, excluded=True)
    async with app.state.db.sessionmaker() as s:
        rows = (await s.scalars(select(ModelPreference))).all()
    assert len(rows) == 1 and rows[0].excluded and rows[0].pinned_roles == []


@pytest.mark.parametrize(
    "over",
    [
        {"pinned_roles": ["wizard"]},
        {"pinned_roles": "chair"},
        {"pinned_roles": [None]},
        {"pinned_roles": ["chair"] * 500},
        {"excluded": "maybe"},
        {"model": ""},
        {"model": "m" * 5000},
        {"provider": ""},
    ],
)
async def test_bad_preference_bodies_are_422(client, auth, catalog, over):
    assert (await put_pref(client, auth, **over)).status_code == 422


async def test_missing_fields_are_422(client, auth, catalog):
    r = await client.put(f"{API}/models/preferences", json={"provider": "openai"}, headers=auth)
    assert r.status_code == 422


async def test_unknown_model_is_404(client, auth, catalog):
    assert (await put_pref(client, auth, model="not-a-model")).status_code == 404
    assert (await put_pref(client, auth, provider="nope")).status_code == 404


async def test_a_pin_on_a_retired_model_shows_as_unavailable_and_is_never_picked(client, auth, catalog):
    await put_pref(client, auth, model="gpt-6-luna", pinned_roles=["chair"])
    catalog["pool"] = [POOL[0]]
    catalog["live"] = {"openai": ["gpt-6.2-sol"]}
    body = (await client.get(f"{API}/models", headers=auth)).json()
    gone = next(m for m in body["models"] if m["model"] == "gpt-6-luna")
    assert gone["available"] == "no" and gone["pinned_roles"] == ["chair"]
    assert body["picks"]["chair"]["balanced"] == {
        "provider": "openai",
        "model": "gpt-6.2-sol",
        "seat_usd": body["picks"]["chair"]["balanced"]["seat_usd"],
        "pinned": False,
    }


async def test_an_excluded_retired_model_shows_as_unavailable(client, auth, catalog):
    await put_pref(client, auth, model="gpt-6-luna", excluded=True)
    catalog["pool"], catalog["live"] = [POOL[0]], {"openai": ["gpt-6.2-sol"]}
    body = (await client.get(f"{API}/models", headers=auth)).json()
    gone = next(m for m in body["models"] if m["model"] == "gpt-6-luna")
    assert (gone["available"], gone["excluded"]) == ("no", True)


async def test_an_unreadable_list_does_not_invent_unavailable_models(client, auth, catalog):
    await put_pref(client, auth, model="gpt-6-luna", excluded=True)
    catalog["pool"], catalog["live"] = [POOL[0]], {}
    body = (await client.get(f"{API}/models", headers=auth)).json()
    assert [m["model"] for m in body["models"]] == ["gpt-6.2-sol"]


async def test_a_retired_models_preference_can_be_cleared(client, auth, app, catalog):
    await put_pref(client, auth, model="gpt-6-luna", excluded=True)
    catalog["pool"], catalog["live"] = [POOL[0]], {"openai": ["gpt-6.2-sol"]}
    r = await put_pref(client, auth, model="gpt-6-luna")
    assert r.status_code == 200 and r.json()["available"] == "no" and r.json()["excluded"] is False
    async with app.state.db.sessionmaker() as s:
        assert (await s.scalars(select(ModelPreference))).all() == []
    # With nothing stored there is nothing to clear, and setting a choice needs a real model.
    assert (await put_pref(client, auth, model="gpt-6-luna")).status_code == 404
    assert (await put_pref(client, auth, model="gpt-6-luna", excluded=True)).status_code == 404


async def test_a_second_request_creating_the_same_row_first_is_updated_not_a_500(client, auth, app, catalog):
    me = (await client.get(f"{API}/auth/me", headers=auth)).json()["id"]
    async with app.state.db.sessionmaker() as s:
        view = await models_view.ModelsView(s, app.state.llm, uuid.UUID(me)).load()
        rival = ModelPreference(owner_id=uuid.UUID(me), provider="openai", model="gpt-6-luna")
        async with app.state.db.sessionmaker() as other:  # the rival request commits while ours is open
            other.add(rival)
            await other.commit()
        entry = await view.set_preference("openai", "gpt-6-luna", True, ["chair"], "balanced")
        await s.commit()
    assert entry["excluded"] is True
    async with app.state.db.sessionmaker() as s:
        (row,) = (await s.scalars(select(ModelPreference))).all()
    assert row.excluded and row.pinned_roles == ["chair"]


async def test_preferences_are_per_owner(client, auth, catalog):
    await put_pref(client, auth, model="gpt-6.2-sol", excluded=True)
    other = await register_and_login(client, "second@example.com")
    body = (await client.get(f"{API}/models", headers=other)).json()
    assert all(m["excluded"] is False for m in body["models"])


async def test_preferences_need_the_providers_scope(client, auth, catalog):
    assert (await put_pref(client, await key(client, auth, ["councils:write"]))).status_code == 403
    assert (await put_pref(client, await key(client, auth, []))).status_code == 403
    assert (await put_pref(client, await key(client, auth, ["providers:write"]))).status_code == 200


# ------------------------------------------------------------------ feed refresh
async def test_refresh_returns_the_new_status(client, auth, app, catalog, monkeypatch):
    feed = app.state.price_feed
    monkeypatch.setattr(feed.settings, "model_price_feed_url", "https://feed.test/prices.json")

    async def fake_refresh(force=False):
        assert force is True
        feed._fetched_at = datetime(2026, 12, 12, 8, tzinfo=UTC)
        feed._prices = {"openai/gpt-x": (1.0, 2.0)}
        return 1

    monkeypatch.setattr(feed, "refresh", fake_refresh)
    r = await client.post(f"{API}/models/feed/refresh", headers=auth)
    assert r.status_code == 200, r.text
    assert r.json() == {"fetched_at": "2026-12-12T08:00:00+00:00", "entries": 1}


async def test_refresh_is_admin_only(client, auth, catalog):
    other = await register_and_login(client, "second@example.com")
    assert (await client.post(f"{API}/models/feed/refresh", headers=other)).status_code == 403


async def test_refresh_with_the_feed_off_is_409(client, auth, app, catalog, monkeypatch):
    monkeypatch.setattr(type(app.state.price_feed), "enabled", property(lambda self: False))
    assert (await client.post(f"{API}/models/feed/refresh", headers=auth)).status_code == 409


async def test_refresh_that_fails_is_502(client, auth, app, catalog, monkeypatch):
    monkeypatch.setattr(app.state.price_feed.settings, "model_price_feed_url", "https://feed.test/p.json")

    async def fail(force=False):
        return 0

    monkeypatch.setattr(app.state.price_feed, "refresh", fail)
    assert (await client.post(f"{API}/models/feed/refresh", headers=auth)).status_code == 502


async def test_refresh_needs_authentication(client, catalog):
    assert (await client.post(f"{API}/models/feed/refresh")).status_code == 401


# ------------------------------------------------------------------ retired models
async def test_retired_lists_only_models_missing_from_a_readable_list(client, auth, catalog):
    council = await make_council(client, auth, model="gpt-5")
    await make_council(client, auth, model="gpt-6-luna", name="fine")
    retired = (await client.get(f"{API}/models", headers=auth)).json()["retired_in_councils"]
    member = council["members"][0]
    assert retired == [
        {
            "council_id": council["id"],
            "council_name": "c1",
            "member_id": member["id"],
            "member_name": "Chair",
            "role": "chair",
            "provider": "openai",
            "model": "gpt-5",
        }
    ]


async def test_unreadable_list_flags_nothing(client, auth, catalog):
    catalog["live"] = {}
    await make_council(client, auth, model="gpt-5")
    assert (await client.get(f"{API}/models", headers=auth)).json()["retired_in_councils"] == []


async def test_retired_accepts_dated_aliases_and_latest_tags(client, auth, catalog):
    catalog["live"] = {"openai": ["gpt-6.2-sol-2026-09-01", "llama3:latest", "gpt-6-luna"]}
    await make_council(client, auth, model="gpt-6.2-sol", name="a")
    await make_council(client, auth, model="llama3", name="b")
    await make_council(client, auth, model="gpt-6-luna-2026-01-01", name="c")
    assert (await client.get(f"{API}/models", headers=auth)).json()["retired_in_councils"] == []


async def test_retired_ignores_other_owners_councils(client, auth, catalog):
    await make_council(client, auth, model="gpt-5")
    other = await register_and_login(client, "second@example.com")
    assert (await client.get(f"{API}/models", headers=other)).json()["retired_in_councils"] == []


# ------------------------------------------------------------------ replace-model
def replace_url(council, member=None):
    return f"{API}/councils/{council['id']}/members/{(member or council['members'][0])['id']}/replace-model"


async def test_replace_sets_the_strategys_pick_for_the_role(client, auth, catalog):
    council = await make_council(client, auth, model="gpt-5")
    expected = (await client.get(f"{API}/models", headers=auth)).json()["picks"]["chair"]["economy"]
    r = await client.post(replace_url(council), json={"strategy": "economy"}, headers=auth)
    assert r.status_code == 200, r.text
    assert (r.json()["provider"], r.json()["model"]) == (expected["provider"], expected["model"])
    saved = (await client.get(f"{API}/councils/{council['id']}", headers=auth)).json()
    assert saved["members"][0]["model"] == expected["model"]


async def test_replace_honors_pins_and_defaults_to_balanced(client, auth, catalog):
    await put_pref(client, auth, model="gpt-6-luna", pinned_roles=["chair"])
    council = await make_council(client, auth, model="gpt-5")
    r = await client.post(replace_url(council), json={}, headers=auth)
    assert r.status_code == 200 and r.json()["model"] == "gpt-6-luna"


async def test_replace_works_for_a_custom_role(client, auth, catalog):
    council = await make_council(client, auth, model="gpt-5", role="worker")
    r = await client.post(replace_url(council), json={"strategy": "quality"}, headers=auth)
    assert r.status_code == 200 and r.json()["model"] in {"gpt-6.2-sol", "gpt-6-luna"}


async def test_replace_with_no_candidates_is_409(client, auth, catalog):
    council = await make_council(client, auth, model="gpt-5")
    catalog["pool"] = []
    r = await client.post(replace_url(council), json={"strategy": "balanced"}, headers=auth)
    assert r.status_code == 409
    saved = (await client.get(f"{API}/councils/{council['id']}", headers=auth)).json()
    assert saved["members"][0]["model"] == "gpt-5"


@pytest.mark.parametrize("body", [{"strategy": "cheap"}, {"strategy": 3}, {"strategy": None}, []])
async def test_replace_bad_strategy_is_422(client, auth, catalog, body):
    council = await make_council(client, auth)
    assert (await client.post(replace_url(council), json=body, headers=auth)).status_code == 422


async def test_replace_in_someone_elses_council_is_404(client, auth, catalog):
    council = await make_council(client, auth)
    other = await register_and_login(client, "second@example.com")
    r = await client.post(replace_url(council), json={"strategy": "balanced"}, headers=other)
    assert r.status_code == 404


async def test_replace_unknown_member_or_council_is_404(client, auth, catalog):
    council = await make_council(client, auth)
    assert (
        await client.post(replace_url(council, {"id": NO_COUNCIL}), json={}, headers=auth)
    ).status_code == 404
    ghost = {"id": NO_COUNCIL, "members": [{"id": NO_COUNCIL}]}
    assert (await client.post(replace_url(ghost), json={}, headers=auth)).status_code == 404
    bad = f"{API}/councils/not-a-uuid/members/x/replace-model"
    assert (await client.post(bad, json={}, headers=auth)).status_code == 422


async def test_replace_refuses_a_model_id_a_seat_cannot_hold(client, auth, catalog):
    council = await make_council(client, auth)
    catalog["pool"] = [cand("openai", "m" * 130)]
    r = await client.post(replace_url(council), json={"strategy": "balanced"}, headers=auth)
    assert r.status_code == 422, r.text
    saved = (await client.get(f"{API}/councils/{council['id']}", headers=auth)).json()
    assert saved["members"][0]["model"] == "gpt-5"


async def test_replace_needs_the_councils_scope(client, auth, catalog):
    council = await make_council(client, auth)
    read_only = await key(client, auth, [])
    assert (await client.post(replace_url(council), json={}, headers=read_only)).status_code == 403
    wrong = await key(client, auth, ["providers:write"])
    assert (await client.post(replace_url(council), json={}, headers=wrong)).status_code == 403
    right = await key(client, auth, ["councils:write"])
    assert (await client.post(replace_url(council), json={}, headers=right)).status_code == 200


# ------------------------------------------------------------------ contract, with the real catalog
async def test_contract_keys_with_the_real_catalog(client, auth):
    """No patching: the mock provider is the only one connected, and the shape is what the frontend reads."""
    r = await client.get(f"{API}/models", headers=auth)
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {
        "strategy",
        "models",
        "other_models",
        "picks",
        "roles",
        "feed",
        "retired_in_councils",
    }
    assert body["models"], "the mock provider should contribute models"
    entry = body["models"][0]
    assert set(entry) == {
        "provider",
        "kind",
        "model",
        "price",
        "prior",
        "score",
        "adjust",
        "evidence",
        "available",
        "excluded",
        "pinned_roles",
        "utility",
    }
    assert set(entry["price"]) == {"input", "output", "basis"}
    assert set(entry["prior"]) == {"reasoning", "coding", "writing", "speed", "source"}
    assert set(entry["score"]) == {"reasoning", "coding", "writing", "speed"}
    assert set(entry["utility"]) == set(ROLE_NEEDS) and set(body["picks"]) == set(ROLE_NEEDS)
    assert set(body["feed"]) == {"enabled", "source", "fetched_at", "entries"}
