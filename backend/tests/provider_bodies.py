"""The exact HTTP bodies each provider sends for a fixed set of requests.

``tests/fixtures/providers/bodies.json`` was recorded at 2a9c35b, before requests could carry a seed,
``top_p`` or provider parameters. ``uv run python -m tests.provider_bodies`` records it again.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import httpx2

from argus.providers.anthropic import AnthropicProvider
from argus.providers.base import Provider, ProviderError
from argus.providers.gemini import GeminiProvider
from argus.providers.openai_compat import OpenAICompatProvider
from argus.providers.types import CompletionRequest, Message, SystemPrompt, ToolCall, ToolSpec

FIXTURE = Path(__file__).parent / "fixtures" / "providers" / "bodies.json"

TOOL = ToolSpec(
    name="lookup",
    description="Look something up",
    input_schema={
        "type": "object",
        "properties": {"q": {"type": "string"}},
        "required": ["q"],
        "additionalProperties": False,
    },
)
CONVERSATION = [
    Message.system(SystemPrompt("Stable persona.\n\nToday's board.", 15)),
    Message.user("What is known?"),
    Message.assistant("Looking.", [ToolCall(id="c1", name="lookup", arguments={"q": "é"})]),
    Message.tool_result("c1", "nothing", is_error=True),
    Message.user("Go on."),
]
REQUESTS: dict[str, dict[str, Any]] = {
    "plain": {"messages": [Message.system("sys"), Message.user("hi")]},
    "full": {
        "messages": CONVERSATION,
        "tools": [TOOL],
        "max_tokens": 4_000,
        "temperature": 0.3,
        "effort": "xhigh",
        "stop": ["END"],
        "json_mode": True,
        "reasoning": "on",
    },
}
# Provider -> (kind, models): one model per branch of the body builder.
PROVIDERS: dict[str, tuple[str, ...]] = {
    "openai": ("gpt-4.1", "gpt-5-mini"),
    "vllm": ("qwen3-32b",),
    "mistral": ("mistral-large-latest",),
    "anthropic": ("claude-opus-5-5", "claude-haiku-4-5"),
    "gemini": ("gemini-2.5-pro", "gemini-2.0-flash"),
}


def capturing(kind: str, seen: list[bytes], status: int = 400, **answer: Any) -> Provider:
    """A provider of ``kind`` on a transport that records each body and answers ``status``."""

    def handler(request: Any) -> Any:
        seen.append(request.content)
        respond = httpx2.Response if kind == "anthropic" else httpx.Response
        return respond(status, **(answer or {"json": {"error": {"message": "recorded"}}}))

    if kind == "anthropic":
        return AnthropicProvider("k", http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    if kind == "gemini":
        return GeminiProvider("k", client=client)
    return OpenAICompatProvider(base_url="https://api.test/v1", api_key="k", kind=kind, client=client)


async def body_of(kind: str, request: CompletionRequest, *, stream: bool) -> bytes:
    """The first body ``kind`` sends for ``request`` (the recorded call itself is refused)."""
    seen: list[bytes] = []
    provider = capturing(kind, seen)
    try:
        if stream:
            async for _ in provider.stream(request):
                pass
        else:
            await provider.complete(request)
    except ProviderError:
        pass
    return seen[0]


def cases() -> list[tuple[str, str, str, bool]]:
    return [
        (kind, model, name, stream)
        for kind, models in PROVIDERS.items()
        for model in models
        for name in REQUESTS
        for stream in (False, True)
    ]


def case_id(case: tuple[str, str, str, bool]) -> str:
    kind, model, name, stream = case
    return f"{kind}/{model}/{name}/{'stream' if stream else 'complete'}"


async def record() -> dict[str, str]:
    out = {}
    for case in cases():
        kind, model, name, stream = case
        request = CompletionRequest(model=model, **REQUESTS[name])
        out[case_id(case)] = (await body_of(kind, request, stream=stream)).decode()
    return out


if __name__ == "__main__":
    FIXTURE.write_text(json.dumps(asyncio.run(record()), indent=1, ensure_ascii=False) + "\n")
