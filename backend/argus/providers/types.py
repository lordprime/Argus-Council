"""Provider-neutral request/response types."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, Field, PrivateAttr

Role = Literal["system", "user", "assistant", "tool"]
FinishReason = Literal["stop", "length", "tool_calls", "refusal", "error"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]
# How much of a model's reasoning to ask for (guardrails ``oversight.reasoning``): "auto" records
# what a model returns unasked; "on" also asks providers that need a parameter for a readable
# summary; "off" records none. Providers read it from CompletionRequest.reasoning.
Reasoning = Literal["auto", "on", "off"]


class ToolSpec(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Z0-9_\-]{1,64}$")
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class SystemPrompt(str):
    """A system prompt whose first ``stable_chars`` chars stay the same from turn to turn.

    ``Message.system`` records the split, so a provider that supports prompt caching can mark the
    stable prefix as cacheable; every other provider sees an ordinary string.
    """

    stable_chars: int

    def __new__(cls, text: str, stable_chars: int) -> SystemPrompt:
        obj = super().__new__(cls, text)
        obj.stable_chars = max(0, min(int(stable_chars), len(text)))
        return obj


class Message(BaseModel):
    role: Role
    content: str = ""
    name: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    is_error: bool = False
    # Provider-native content blocks for lossless replay to the same provider
    # (e.g. Anthropic thinking blocks must be passed back unchanged).
    raw: dict[str, Any] | None = None
    # System messages: the length of the stable (cacheable) prefix of ``content`` (see SystemPrompt).
    cache_prefix: int | None = None
    # The ids of what the text shows (argus.runtime.exposure), read only when a run records its
    # prompts: never sent, dumped or hashed.
    _sources: dict[str, list[str]] | None = PrivateAttr(default=None)

    @property
    def sources(self) -> dict[str, list[str]] | None:
        return self._sources

    def showing(self, sources: dict[str, list[str]] | None) -> Message:
        """This message, marked as built from ``sources``."""
        self._sources = sources
        return self

    @classmethod
    def system(cls, text: str) -> Message:
        prefix = getattr(text, "stable_chars", None)
        return cls(role="system", content=str(text), cache_prefix=prefix or None)

    @classmethod
    def user(cls, text: str) -> Message:
        return cls(role="user", content=text)

    @classmethod
    def assistant(cls, text: str, tool_calls: list[ToolCall] | None = None) -> Message:
        return cls(role="assistant", content=text, tool_calls=tool_calls or [])

    @classmethod
    def tool_result(cls, call_id: str, content: str, is_error: bool = False) -> Message:
        return cls(role="tool", content=content, tool_call_id=call_id, is_error=is_error)


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            cost_usd=round(self.cost_usd + other.cost_usd, 8),
        )

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


# What ``provider_params`` may not carry, as names with case and ``_``/``-`` removed, so camelCase and
# snake_case spellings are one: who answers, what it reads, which tools it has, how the answer
# arrives, the output limit (budgets count on it), and settings with a field of their own.
_RESERVED_PARAMS = frozenset(
    {
        *("model", "models", "fallbacks"),
        *("messages", "contents", "system", "systeminstruction", "cachedcontent"),
        *("tools", "functions", "stream", "streamoptions"),
        *("maxtokens", "maxcompletiontokens", "maxoutputtokens", "seed", "randomseed", "topp"),
        # The Anthropic SDK's own request options: any of the above could travel inside them.
        *("extrabody", "extraheaders", "extraquery"),
    }
)


def _param_name(key: str) -> str:
    return key.replace("_", "").replace("-", "").lower()


def check_provider_params(params: dict[str, Any]) -> dict[str, Any]:
    """``params`` unchanged, or a ValueError naming the keys a request's own fields decide."""
    taken = [k for k in params if _param_name(k) in _RESERVED_PARAMS]
    for key, value in params.items():
        if _param_name(key) == "generationconfig" and isinstance(value, dict):  # Gemini nests them
            taken += [f"{key}.{k}" for k in value if _param_name(k) in _RESERVED_PARAMS]
    if taken:
        raise ValueError(f"provider_params cannot set {', '.join(sorted(taken))}")
    return params


def with_provider_params(body: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """``body`` with a request's ``provider_params`` laid over it; nested objects are merged.

    Checked again here: ``model_copy`` and a changed dict get past the request's own validation.
    """

    def merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
        out = dict(base)
        for k, v in over.items():
            out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
        return out

    return merge(body, check_provider_params(params)) if params else body


# Sampling fields of a request, a seat (its ``config``) and a saved council; all unset by default.
Seed = Annotated[int, Field(strict=True, ge=0, lt=2**63)]
TopP = Annotated[float, Field(gt=0.0, le=1.0)]
ProviderParams = Annotated[dict[str, Any], AfterValidator(check_provider_params)]
SAMPLING_FIELDS = ("seed", "top_p", "provider_params")


class CompletionRequest(BaseModel):
    model: str
    messages: list[Message]
    tools: list[ToolSpec] = Field(default_factory=list)
    max_tokens: int = Field(default=16_000, ge=1, le=200_000)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    effort: Effort | None = None
    stop: list[str] = Field(default_factory=list)
    json_mode: bool = False
    reasoning: Reasoning = "auto"
    # Unset, the body sent is the one Argus always sent. ``provider_params`` go into the body as they
    # are (e.g. vLLM's ``chat_template_kwargs``).
    seed: Seed | None = None
    top_p: TopP | None = None
    provider_params: ProviderParams = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def sampling(self) -> dict[str, Any]:
        """The sampling fields that are set."""
        return {k: v for k in SAMPLING_FIELDS if (v := getattr(self, k)) not in (None, {})}

    @property
    def system_prompt(self) -> str:
        return "\n\n".join(m.content for m in self.messages if m.role == "system" and m.content)

    def system_blocks(self) -> list[tuple[str, bool]]:
        """The system prompt as ``(text, cacheable)`` parts: a message with a stable prefix is split
        in two. Joined, the parts are ``system_prompt`` (providers without caching just use that)."""
        out: list[tuple[str, bool]] = []
        for m in self.messages:
            if m.role != "system" or not m.content:
                continue
            cut = m.cache_prefix or 0
            if 0 < cut <= len(m.content):
                out.append((m.content[:cut], True))
                tail = m.content[cut:].lstrip("\n")
                if tail.strip():
                    out.append((tail, False))
            else:
                out.append((m.content, False))
        return out

    @property
    def conversation(self) -> list[Message]:
        return [m for m in self.messages if m.role != "system"]


class CompletionResponse(BaseModel):
    provider: str
    model: str
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    finish_reason: FinishReason = "stop"
    usage: Usage = Field(default_factory=Usage)
    thinking: str = ""  # the model's reasoning (often a provider summary); "" when none returned
    reasoning_tokens: int | None = None  # reasoning tokens, when the provider reports them
    raw: dict[str, Any] | None = None
    cached: bool = False
    # "subscription": a CLI agent signed in with the user's vendor account. Such turns carry no API
    # dollar cost (usage.cost_usd == 0); estimated_cost_usd says what they would cost on the API.
    billing: Literal["api", "api_key", "subscription"] = "api"
    estimated_cost_usd: float | None = None
    session_id: str | None = None  # CLI agents: the vendor session this turn ran in
    # The model the provider says it ran, "" when it names none (``model`` then repeats the request).
    served_model: str = ""
    fingerprint: str | None = None  # the backend configuration that answered, when reported
    # Whether the request's seed was sent and accepted; None when it had none.
    seed_applied: bool | None = None
    # Sampling settings the request had (temperature too) that this provider or model does not take:
    # the answer was made without them.
    unsupported: list[str] = Field(default_factory=list)

    def as_message(self) -> Message:
        return Message(role="assistant", content=self.content, tool_calls=self.tool_calls, raw=self.raw)


StreamEventType = Literal["text", "thinking", "tool_call", "done", "error"]


class StreamEvent(BaseModel):
    type: StreamEventType
    text: str = ""
    tool_call: ToolCall | None = None
    response: CompletionResponse | None = None
    error: str | None = None
