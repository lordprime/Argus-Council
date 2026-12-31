"""OpenAI Chat Completions-compatible provider.

Covers OpenAI itself plus the many backends that speak the same wire format:
Mistral, Groq, OpenRouter, DeepSeek, xAI, Together, and self-hosted servers
such as vLLM, LM Studio, llama.cpp and Ollama (``/v1``).
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx

from argus.providers.base import Provider, ProviderError
from argus.providers.pricing import estimate_cost
from argus.providers.types import (
    CompletionRequest,
    CompletionResponse,
    FinishReason,
    Message,
    StreamEvent,
    ToolCall,
    Usage,
    with_provider_params,
)

_FINISH: dict[str, FinishReason] = {
    "stop": "stop",
    "length": "length",
    "tool_calls": "tool_calls",
    "function_call": "tool_calls",
    "content_filter": "refusal",
}


def _to_openai_messages(messages: list[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "tool":
            out.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content})
        elif m.role == "assistant":
            msg: dict[str, Any] = {"role": "assistant", "content": m.content or None}
            if m.tool_calls:
                msg["tool_calls"] = [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                    }
                    for c in m.tool_calls
                ]
            out.append(msg)
        else:
            out.append({"role": m.role, "content": m.content})
    return out


def _parse_args(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        val = json.loads(raw)
    except json.JSONDecodeError:
        return {"_raw": raw, "_error": "invalid_json"}
    return val if isinstance(val, dict) else {"value": val}


# OpenAI reasoning models (o1, o3, o4-mini, gpt-5...) take only the default temperature.
_REASONING_MODEL = re.compile(r"^(o\d|gpt-5)")
# Parameters an endpoint may reject with a 400 "unsupported parameter/value", and how to adapt.
_MAX_TOKENS = "max_completion_tokens"  # quirk: send this instead of max_tokens
_NO_TEMPERATURE = "no_temperature"  # quirk: leave temperature out
_NO_SEED = "no_seed"  # quirk: leave the seed out
_NO_TOP_P = "no_top_p"  # quirk: leave top_p out
# Kinds with a name of their own for the seed.
_SEED_KEY = {"mistral": "random_seed"}
_REFUSES = re.compile(
    r"unsupported|not support|unrecogni[sz]ed|unknown|only the default|not permitted|not allowed|"
    r"extra[_ ](?:forbidden|inputs|fields?)",
    re.IGNORECASE,
)


def _quirk_for(status: int, text: str, request: CompletionRequest) -> str | None:
    """The request change a refusal asks for, if it is one of the known parameter mismatches."""
    if status in (400, 422) and _REFUSES.search(text):
        # Only for a field this request set: no other request may see a retry it did not see before.
        if request.seed is not None and re.search(r"\b(?:random_)?seed\b", text, re.IGNORECASE):
            return _NO_SEED
        if request.top_p is not None and "top_p" in text.lower():
            return _NO_TOP_P
    if status != 400:
        return None
    low = text.lower()
    if "max_tokens" in low and ("max_completion_tokens" in low or "unsupported" in low):
        return _MAX_TOKENS
    if "temperature" in low and (
        "unsupported" in low or "does not support" in low or "only the default" in low
    ):
        return _NO_TEMPERATURE
    return None


class _Rejected(Exception):
    """A streaming request the endpoint refused before sending anything."""

    def __init__(self, error: ProviderError) -> None:
        super().__init__(str(error))
        self.error = error


class OpenAICompatProvider(Provider):
    kind = "openai"

    def __init__(
        self,
        *,
        base_url: str = "https://api.openai.com/v1",
        api_key: str | None = None,
        name: str | None = None,
        kind: str | None = None,
        extra_headers: dict[str, str] | None = None,
        timeout: float = 600.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if kind:
            self.kind = kind
        super().__init__(name)
        headers = {"Content-Type": "application/json", **(extra_headers or {})}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10.0))
        self.headers = headers
        # Per model: request changes an endpoint asked for (see _quirk_for), so each is paid for once.
        self._quirks: dict[str, set[str]] = {}

    def _quirks_for(self, model: str) -> set[str]:
        quirks = set(self._quirks.get(model, ()))
        if self.kind == "openai":
            # The official API takes max_completion_tokens for every chat model; max_tokens is
            # rejected by the reasoning models.
            quirks.add(_MAX_TOKENS)
            if _REASONING_MODEL.match(model.rsplit("/", 1)[-1]):
                quirks |= {_NO_TEMPERATURE, _NO_TOP_P}
        return quirks

    def _learn(self, request: CompletionRequest, error: ProviderError) -> bool:
        """Remember the change a rejected request asks for; True when retrying could now succeed."""
        quirk = _quirk_for(error.status or 0, str(error), request)
        if quirk is None or quirk in self._quirks_for(request.model):
            return False
        self._quirks.setdefault(request.model, set()).add(quirk)
        return True

    @staticmethod
    def _attempts(request: CompletionRequest) -> int:
        """At most one retry per parameter this request sends that an endpoint may refuse."""
        return 3 + (request.seed is not None) + (request.top_p is not None)

    def _served(self, request: CompletionRequest, model: str | None, fingerprint: Any) -> dict[str, Any]:
        """Response fields: who answered, and what became of the request's sampling fields."""
        quirks = self._quirks_for(request.model)
        left_out = {"temperature": _NO_TEMPERATURE, "seed": _NO_SEED, "top_p": _NO_TOP_P}
        return {
            "served_model": model or "",
            "fingerprint": str(fingerprint) if fingerprint else None,
            "seed_applied": None if request.seed is None else _NO_SEED not in quirks,
            "unsupported": [
                k for k, q in left_out.items() if q in quirks and getattr(request, k) is not None
            ],
        }

    def _body(self, req: CompletionRequest, stream: bool) -> dict[str, Any]:
        quirks = self._quirks_for(req.model)
        tokens_key = "max_completion_tokens" if _MAX_TOKENS in quirks else "max_tokens"
        body: dict[str, Any] = {
            "model": req.model,
            "messages": _to_openai_messages(req.messages),
            tokens_key: req.max_tokens,
            "stream": stream,
        }
        if req.temperature is not None and _NO_TEMPERATURE not in quirks:
            body["temperature"] = req.temperature
        if req.top_p is not None and _NO_TOP_P not in quirks:
            body["top_p"] = req.top_p
        if req.seed is not None and _NO_SEED not in quirks:
            body[_SEED_KEY.get(self.kind, "seed")] = req.seed
        if req.stop:
            body["stop"] = req.stop
        if req.json_mode:
            body["response_format"] = {"type": "json_object"}
        # Reasoning: backends that think (DeepSeek, vLLM/Ollama reasoning parsers, OpenRouter) return
        # it as reasoning_content/reasoning unasked. Chat Completions has no way to ask OpenAI's
        # reasoning models for a summary (only the Responses API does), so "on" sends nothing here.
        if req.effort and self.kind == "openai":
            body["reasoning_effort"] = {"xhigh": "high", "max": "high"}.get(req.effort, req.effort)
        if req.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.input_schema},
                }
                for t in req.tools
            ]
        if stream:
            body["stream_options"] = {"include_usage": True}
        return with_provider_params(body, req.provider_params)

    async def _post(self, path: str, body: dict[str, Any]) -> httpx.Response:
        try:
            resp = await self.client.post(f"{self.base_url}{path}", json=body, headers=self.headers)
        except httpx.TimeoutException as exc:
            raise ProviderError(f"{self.name}: timeout", provider=self.name, retryable=True) from exc
        except httpx.TransportError as exc:
            raise ProviderError(f"{self.name}: connection error", provider=self.name, retryable=True) from exc
        if resp.status_code >= 400:
            ra = resp.headers.get("retry-after")
            raise ProviderError.from_status(
                self.name, resp.status_code, resp.text, float(ra) if ra and ra.isdigit() else None
            )
        return resp

    def _usage(self, model: str, raw: dict[str, Any] | None) -> Usage:
        raw = raw or {}
        details = raw.get("prompt_tokens_details") or {}
        cached = details.get("cached_tokens", 0) or 0
        usage = Usage(
            input_tokens=max((raw.get("prompt_tokens", 0) or 0) - cached, 0),
            output_tokens=raw.get("completion_tokens", 0) or 0,
            cache_read_tokens=cached,
        )
        usage.cost_usd = estimate_cost(model, usage)
        return usage

    @staticmethod
    def _reasoning_tokens(raw: dict[str, Any] | None) -> int | None:
        details = (raw or {}).get("completion_tokens_details") or {}
        value = details.get("reasoning_tokens")
        return value if isinstance(value, int) else None

    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        attempts = self._attempts(request)
        for attempt in range(attempts):
            try:
                resp = await self._post("/chat/completions", self._body(request, stream=False))
                break
            except ProviderError as exc:
                if attempt == attempts - 1 or not self._learn(request, exc):
                    raise
        data = resp.json()
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        calls = [
            ToolCall(
                id=c.get("id") or f"call_{i}",
                name=c["function"]["name"],
                arguments=_parse_args(c["function"].get("arguments")),
            )
            for i, c in enumerate(msg.get("tool_calls") or [])
        ]
        model = data.get("model") or request.model
        return CompletionResponse(
            provider=self.name,
            model=model,
            content=msg.get("content") or "",
            thinking=msg.get("reasoning_content") or msg.get("reasoning") or "",
            reasoning_tokens=self._reasoning_tokens(data.get("usage")),
            tool_calls=calls,
            finish_reason=_FINISH.get(choice.get("finish_reason") or "", "stop"),
            usage=self._usage(model, data.get("usage")),
            **self._served(request, data.get("model"), data.get("system_fingerprint")),
        )

    async def stream(self, request: CompletionRequest) -> AsyncIterator[StreamEvent]:
        attempts = self._attempts(request)
        for attempt in range(attempts):
            try:
                async for event in self._stream(request):
                    yield event
                return
            except _Rejected as exc:
                # Rejected before any output was sent, so retrying with the adjusted request is safe.
                if attempt == attempts - 1 or not self._learn(request, exc.error):
                    raise exc.error from None

    async def _stream(self, request: CompletionRequest) -> AsyncIterator[StreamEvent]:
        body = self._body(request, stream=True)
        text: list[str] = []
        thinking: list[str] = []
        partial: dict[int, dict[str, Any]] = {}
        finish = "stop"
        usage_raw: dict[str, Any] | None = None
        model = request.model
        served: str | None = None
        fingerprint: str | None = None
        try:
            async with self.client.stream(
                "POST", f"{self.base_url}/chat/completions", json=body, headers=self.headers
            ) as resp:
                if resp.status_code >= 400:
                    await resp.aread()
                    raise _Rejected(ProviderError.from_status(self.name, resp.status_code, resp.text))
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    chunk = json.loads(payload)
                    served = chunk.get("model") or served
                    model = served or model
                    fingerprint = chunk.get("system_fingerprint") or fingerprint
                    usage_raw = chunk.get("usage") or usage_raw
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            text.append(delta["content"])
                            yield StreamEvent(type="text", text=delta["content"])
                        r = delta.get("reasoning_content") or delta.get("reasoning")
                        if r:
                            thinking.append(r)
                            yield StreamEvent(type="thinking", text=r)
                        for tc in delta.get("tool_calls") or []:
                            slot = partial.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
                            slot["id"] = tc.get("id") or slot["id"]
                            fn = tc.get("function") or {}
                            slot["name"] += fn.get("name") or ""
                            slot["args"] += fn.get("arguments") or ""
                        if choice.get("finish_reason"):
                            finish = choice["finish_reason"]
        except httpx.TransportError as exc:
            raise ProviderError(
                f"{self.name}: stream interrupted", provider=self.name, retryable=True
            ) from exc
        calls = [
            ToolCall(id=s["id"] or f"call_{i}", name=s["name"], arguments=_parse_args(s["args"]))
            for i, s in sorted(partial.items())
        ]
        for c in calls:
            yield StreamEvent(type="tool_call", tool_call=c)
        yield StreamEvent(
            type="done",
            response=CompletionResponse(
                provider=self.name,
                model=model,
                content="".join(text),
                thinking="".join(thinking),
                reasoning_tokens=self._reasoning_tokens(usage_raw),
                tool_calls=calls,
                finish_reason=_FINISH.get(finish, "stop"),
                usage=self._usage(model, usage_raw),
                **self._served(request, served, fingerprint),
            ),
        )

    async def list_models(self) -> list[str]:
        try:
            resp = await self.client.get(f"{self.base_url}/models", headers=self.headers)
        except httpx.TransportError as exc:
            raise ProviderError(f"{self.name}: connection error", provider=self.name, retryable=True) from exc
        if resp.status_code >= 400:
            raise ProviderError.from_status(self.name, resp.status_code, resp.text)
        return sorted(m["id"] for m in resp.json().get("data", []) if "id" in m)

    async def aclose(self) -> None:
        await self.client.aclose()
