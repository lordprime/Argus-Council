"""Sampling controls (seed, top_p, provider parameters) and the identity of the model that answered."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from argus.api.schemas import MemberIn, MemberPatch, SeatIn
from argus.cache.store import Cache, MemoryBackend
from argus.providers.anthropic import AnthropicProvider
from argus.providers.cli.provider import CLIProvider
from argus.providers.mock import MockProvider
from argus.providers.openai_compat import OpenAICompatProvider
from argus.providers.types import CompletionRequest, CompletionResponse, Message
from argus.runtime.agent import MemberSpec
from argus.runtime.orchestrator import CouncilOrchestrator
from argus.services.llm import LLMRouter
from argus.tools.base import ToolRegistry
from argus.tools.builtin import builtin_tools
from tests import test_limit_extension as limits
from tests.provider_bodies import FIXTURE, REQUESTS, body_of, capturing, case_id, cases
from tests.test_limit_extension import make_ctx
from tests.test_providers import _fake_client, _msg

db, run_row = limits.db, limits.run_row  # the same fixtures

NO_THINKING = {"chat_template_kwargs": {"enable_thinking": False}}
BIG_SEED = 2**63 - 5  # what argus.research derives: 63 bits


def ask(model: str = "m", **kw: Any) -> CompletionRequest:
    return CompletionRequest(model=model, messages=[Message.system("sys"), Message.user("hi")], **kw)


async def sent(kind: str, model: str = "m", *, stream: bool = False, **kw: Any) -> dict[str, Any]:
    return json.loads(await body_of(kind, ask(model, **kw), stream=stream))


def chat_reply(model: str | None = "m-2027-01-01", **extra: Any) -> dict[str, Any]:
    body = {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}], **extra}
    return body if model is None else {"model": model, **body}


def chat_chunks(model: str | None = "m-2027-01-01", **extra: Any) -> str:
    head = {} if model is None else {"model": model}
    chunk = {**head, "choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}], **extra}
    return f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n"


def gemini_reply(model: str) -> dict[str, Any]:
    return {
        "modelVersion": model,
        "candidates": [{"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}],
    }


async def respond(provider: Any, request: CompletionRequest, stream: bool) -> CompletionResponse:
    if not stream:
        return await provider.complete(request)
    return [e async for e in provider.stream(request)][-1].response


# ---------------------------------------------------------------- the request body
@pytest.mark.parametrize("case", cases(), ids=case_id)
async def test_unset_fields_leave_body_unchanged(case):
    kind, model, name, stream = case
    recorded = json.loads(FIXTURE.read_text())[case_id(case)]
    request = CompletionRequest(model=model, **REQUESTS[name])
    assert (await body_of(kind, request, stream=stream)) == recorded.encode()


@pytest.mark.parametrize("stream", [False, True])
async def test_vllm_gets_chat_template_kwargs(stream):
    body = await sent("vllm", stream=stream, seed=7, top_p=0.9, provider_params=NO_THINKING)
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert (body["seed"], body["top_p"]) == (7, 0.9)


async def test_each_provider_gets_the_fields_under_its_own_names():
    assert (await sent("openai", "gpt-4.1", seed=BIG_SEED))["seed"] == BIG_SEED
    mistral = await sent("mistral", seed=7)
    assert mistral["random_seed"] == 7 and "seed" not in mistral
    config = (await sent("gemini", seed=BIG_SEED, top_p=0.9, provider_params={"safetySettings": []}))[
        "generationConfig"
    ]
    # Gemini takes a 32-bit seed: a longer one is reduced the same way every time.
    assert config == {"maxOutputTokens": 16000, "topP": 0.9, "seed": BIG_SEED % 2**31}
    claude = await sent("anthropic", "claude-haiku-4-5", seed=7, provider_params={"top_k": 5})
    assert claude["top_k"] == 5 and "seed" not in claude


async def test_provider_params_are_merged_into_nested_settings():
    body = await sent("gemini", provider_params={"generationConfig": {"topK": 5}})
    assert body["generationConfig"] == {"maxOutputTokens": 16000, "topK": 5}


RESERVED = [
    {"model": "other"},
    {"messages": []},
    {"tools": []},
    {"stream": True},
    # the same four under other names a provider has for them
    {"models": ["other"]},
    {"fallbacks": "default"},
    {"contents": []},
    {"system": "be someone else"},
    {"systemInstruction": {}},
    {"system_instruction": {}},
    {"cachedContent": "cachedContents/1"},
    {"functions": []},
    {"stream_options": {}},
    # limits and settings that have a field of their own
    {"max_tokens": 5},
    {"max_completion_tokens": 5},
    {"generationConfig": {"maxOutputTokens": 5}},
    {"generation_config": {"seed": 5}},
    {"seed": 1},
    {"random_seed": 1},
    {"top_p": 0.1},
    # request options of the SDK, which could carry any of the above
    {"extra_body": {"model": "other"}},
    {"extra_headers": {}},
]


@pytest.mark.parametrize("params", RESERVED, ids=lambda p: json.dumps(p)[:40])
async def test_provider_params_cannot_override_model_messages_tools_or_stream(params):
    with pytest.raises(ValueError, match="provider_params"):
        ask(provider_params=params)
    # Nor by a way round the request's own validation: the body builders check again.
    request = ask().model_copy(update={"provider_params": params})
    for kind in ("vllm", "anthropic", "gemini"):
        with pytest.raises(ValueError, match="provider_params"):
            await capturing(kind, []).complete(request)


def test_values_out_of_range_are_refused():
    for bad in ({"seed": -1}, {"seed": 2**63}, {"seed": True}, {"top_p": 0.0}, {"top_p": 1.1}):
        with pytest.raises(ValidationError):
            ask(**bad)


# ---------------------------------------------------------------- what the provider did with it
@pytest.mark.parametrize("stream", [False, True])
async def test_provider_without_seed_records_unsupported(stream):
    client, calls = _fake_client(_msg())
    provider = AnthropicProvider(client=client)
    resp = await respond(provider, ask("claude-opus-5-5", seed=7, top_p=0.9), stream)
    assert resp.seed_applied is False and resp.unsupported == ["seed", "top_p"]
    assert not {"seed", "top_p"} & set(calls[0])
    # Not asked for: nothing to say.
    resp = await respond(provider, ask("claude-opus-5-5"), stream)
    assert resp.seed_applied is None and resp.unsupported == []


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("status", [400, 422])
async def test_an_endpoint_that_refuses_the_seed_answers_without_it_and_says_so(stream, status):
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        if "seed" in bodies[-1]:
            return httpx.Response(status, json={"error": "Unsupported parameter: 'seed'"})
        if "top_p" in bodies[-1]:
            return httpx.Response(status, json={"error": "'top_p' does not support 0.9 with this model"})
        ok = {"text": chat_chunks()} if bodies[-1]["stream"] else {"json": chat_reply()}
        return httpx.Response(200, **ok)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    p = OpenAICompatProvider(base_url="https://api.test/v1", kind="vllm", client=client)
    resp = await respond(p, ask(seed=7, top_p=0.9), stream)
    assert resp.content == "ok" and resp.seed_applied is False and resp.unsupported == ["seed", "top_p"]
    assert len(bodies) == 3
    await respond(p, ask(seed=7), stream)
    assert len(bodies) == 4  # learned once per model


async def test_a_refusal_that_names_the_seed_is_not_retried_when_none_was_sent():
    seen: list[bytes] = []
    p = capturing("vllm", seen, json={"error": "Unsupported parameter: 'seed'"})
    with pytest.raises(Exception, match="seed"):
        await p.complete(ask())
    assert len(seen) == 1


@pytest.mark.parametrize("stream", [False, True])
async def test_a_seed_that_was_sent_and_taken_is_recorded_as_applied(stream):
    ok = {"text": chat_chunks()} if stream else {"json": chat_reply()}
    resp = await respond(capturing("vllm", [], 200, **ok), ask(seed=7), stream)
    assert resp.seed_applied is True and resp.unsupported == []
    ok = (
        {"text": "data: " + json.dumps(gemini_reply("g")) + "\n\n"} if stream else {"json": gemini_reply("g")}
    )
    resp = await respond(capturing("gemini", [], 200, **ok), ask(seed=7), stream)
    assert resp.seed_applied is True


# ---------------------------------------------------------------- who answered
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("served", ["m", "m-2027-01-01"])
async def test_served_model_is_what_the_provider_returned(stream, served):
    print_ = {"system_fingerprint": "fp_1"}
    ok = {"text": chat_chunks(served, **print_)} if stream else {"json": chat_reply(served, **print_)}
    resp = await respond(capturing("vllm", [], 200, **ok), ask(), stream)
    assert (resp.served_model, resp.fingerprint) == (served, "fp_1")

    reply = gemini_reply(served)
    ok = {"text": f"data: {json.dumps(reply)}\n\n"} if stream else {"json": reply}
    resp = await respond(capturing("gemini", [], 200, **ok), ask(), stream)
    assert (resp.served_model, resp.fingerprint) == (served, None)

    client, _ = _fake_client(_msg(model=served))
    resp = await respond(AnthropicProvider(client=client), ask(), stream)
    assert resp.served_model == served


@pytest.mark.parametrize("stream", [False, True])
async def test_a_provider_that_names_no_model_leaves_served_model_empty(stream):
    """The planned model must not stand in for an answer nobody gave."""
    ok = {"text": chat_chunks(None)} if stream else {"json": chat_reply(None)}
    resp = await respond(capturing("vllm", [], 200, **ok), ask(), stream)
    assert resp.model == "m" and resp.served_model == ""


async def test_the_mock_provider_can_script_a_swapped_model():
    p = MockProvider(script=["same", {"content": "x", "served_model": "scripted-other", "fingerprint": "f"}])
    first, second = await p.complete(ask(seed=1)), await p.complete(ask())
    assert (first.served_model, first.seed_applied) == ("m", True)
    assert (second.served_model, second.fingerprint, second.seed_applied) == ("scripted-other", "f", None)


def test_a_cli_agent_applies_none_of_them():
    asked = ask(seed=1, top_p=0.5, provider_params={"top_k": 1})
    assert CLIProvider.unsupported(asked) == ["seed", "top_p", "provider_params"]
    assert CLIProvider.unsupported(ask()) == []


# ---------------------------------------------------------------- the response cache
async def test_the_response_cache_tells_the_new_fields_apart(settings):
    router = LLMRouter(settings, Cache(MemoryBackend()), {"mock": MockProvider()})
    key = lambda **kw: router._cache_key(None, "mock", ask(**kw))  # noqa: E731
    keys = {key(), key(seed=1), key(seed=2), key(top_p=0.9), key(provider_params={"top_k": 1})}
    assert len(keys) == 5
    # Unset, the key is the one answers were stored under before the fields existed.
    old = ask().model_dump(exclude={"metadata", "seed", "top_p", "provider_params"})
    assert key() == router.cache.key("llm", router.cache.fingerprint(["None", "mock", old]))


# ---------------------------------------------------------------- the seat
SAMPLING = {"seed": BIG_SEED, "top_p": 0.9, "provider_params": NO_THINKING}


def _seat(mid, role, overseer=False, **config):
    return MemberSpec.from_snapshot(
        {
            "id": mid,
            "name": role.title(),
            "role": role,
            "provider": "mock",
            "model": "m",
            "config": {"overseer": overseer, "tools": ["notes_read"], **config},
        }
    )


def _council(db, run_row, settings, seats, script=None):
    mock = MockProvider(script=script)
    ctx, events = make_ctx(
        db,
        run_row,
        {"debate": {"enabled": False}},
        LLMRouter(settings, Cache(MemoryBackend()), {"mock": mock}),
    )
    return CouncilOrchestrator(ctx, seats, ToolRegistry(builtin_tools())), mock, events


async def test_a_seats_sampling_reaches_its_turns_and_its_overseers_reviews(db, run_row, settings):
    seats = [
        _seat("m1", "analyst", **SAMPLING),
        _seat("m2", "critic", overseer=True, seed=5, top_p=0.5, provider_params={"top_k": 3}),
    ]
    orch, mock, events = _council(db, run_row, settings, seats)
    await orch.runner(seats[0]).run_task("Work", step_title="Work", tools="none")
    turn, review = mock.calls
    assert (turn.seed, turn.top_p, turn.provider_params) == (BIG_SEED, 0.9, NO_THINKING)
    assert review.metadata["phase"] == "review"
    assert (review.seed, review.top_p, review.provider_params) == (5, 0.5, {"top_k": 3})
    (done,) = [e for e in events if e.type == "thought.completed"]
    assert done.data["served_model"] == "m" and done.data["fingerprint"] is None
    assert done.data["seed_applied"] is True and done.data["unsupported"] == []


async def test_with_no_sampling_set_thought_completed_is_unchanged(db, run_row, settings):
    seats = [_seat("m1", "analyst")]
    script = [{"content": "ok", "served_model": "scripted-other"}]
    orch, mock, events = _council(db, run_row, settings, seats, script)
    await orch.runner(seats[0]).run_task("Work", step_title="Work")
    assert (mock.calls[0].seed, mock.calls[0].top_p, mock.calls[0].provider_params) == (None, None, {})
    (done,) = [e for e in events if e.type == "thought.completed"]
    assert set(done.data) == {
        "thought_id", "text", "reasoning", "reasoning_tokens", "text_sha256", "tokens", "cost_usd",
        "latency_ms", "finish", "model", "provider", "tool_calls",
    }  # fmt: skip


async def test_a_condensed_history_and_a_helper_keep_the_seats_sampling(db, run_row, settings):
    from argus.tools.spawn import HelperIn

    seat = _seat("m1", "analyst", **SAMPLING)
    orch, mock, _events = _council(db, run_row, settings, [seat])
    turns = [Message.system("s"), Message.user("t")]
    for i in range(12):
        turns += [Message.assistant(f"turn {i} " + "x" * 400), Message.user("go on")]
    assert await orch.runner(seat)._condense(turns, "t", None)
    assert mock.calls[-1].metadata["phase"] == "condense"
    assert (mock.calls[-1].seed, mock.calls[-1].top_p) == (BIG_SEED, 0.9)
    helper = await orch.helpers._spec(seat, HelperIn(role="researcher", instructions="Look"))
    assert helper.sampling == seat.sampling


@pytest.mark.parametrize(
    "config",
    [
        {"seed": -1},
        {"seed": "7"},
        {"top_p": 2},
        {"provider_params": {"model": "other"}},
        {"provider_params": [1]},
    ],
)
def test_a_seat_with_bad_sampling_is_refused_when_saved(config):
    with pytest.raises(ValidationError):
        MemberIn(name="Ada", role="analyst", config=config)
    with pytest.raises(ValidationError):
        MemberPatch(config=config)
    with pytest.raises(ValidationError):
        SeatIn(role="analyst", provider="mock", model="mock-1", **config)


async def test_seat_sampling_is_saved_and_reaches_the_run_snapshot(client, auth):
    seat = {"name": "Ada", "role": "analyst", "provider": "mock", "config": {"tools": [], **SAMPLING}}
    council = await client.post("/api/v1/councils", json={"name": "C", "members": [seat]}, headers=auth)
    assert council.status_code == 201, council.text
    run = await client.post(
        "/api/v1/runs", json={"topic": "T", "council_id": council.json()["id"]}, headers=auth
    )
    adhoc = {"role": "analyst", "provider": "mock", "model": "mock-1", **SAMPLING}
    plain = {"role": "writer", "provider": "mock", "model": "mock-1"}
    run2 = await client.post("/api/v1/runs", json={"topic": "T", "seats": [adhoc, plain]}, headers=auth)
    for r in (run, run2):
        assert r.status_code == 201, r.text
        detail = (await client.get(f"/api/v1/runs/{r.json()['id']}", headers=auth)).json()
        members = detail["council_snapshot"]["members"]
        assert MemberSpec.from_snapshot(members[0]).sampling == SAMPLING
        assert all(not set(SAMPLING) & set(m["config"]) for m in members[1:])
