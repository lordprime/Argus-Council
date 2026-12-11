"""Failure categories: the mapping, and the ``error_category`` failed tool calls record."""

import asyncio

import httpx
import pytest
from pydantic import BaseModel, ValidationError

from argus.core.errors import ArgusError, Forbidden, NotFound, RateLimited, ServiceUnavailable
from argus.providers.base import ProviderError
from argus.providers.cli.errors import CLIError
from argus.providers.types import ToolCall
from argus.runtime.agent import AgentRunner, MemberSpec
from argus.runtime.context import RunCancelled
from argus.runtime.failures import ErrorCategory, categorize_exception, categorize_result
from argus.runtime.guardrails import GuardrailBreach, Violation
from argus.runtime.oversight import ThoughtBus
from argus.tools.base import Tool, ToolCallContext, ToolRegistry, ToolResult
from tests import test_limit_extension as limits
from tests.test_limit_extension import QUIET, FakeLLM, make_ctx, reply

db, run_row = limits.db, limits.run_row  # fixtures


def _validation_error() -> ValidationError:
    class M(BaseModel):
        n: int

    try:
        M.model_validate({"n": "x"})
    except ValidationError as exc:
        return exc
    raise AssertionError


@pytest.mark.parametrize(
    ("exc", "category"),
    [
        (RunCancelled(), "cancelled"),
        (asyncio.CancelledError(), "cancelled"),
        (TimeoutError(), "timeout"),
        (httpx.ReadTimeout("slow"), "timeout"),
        (httpx.ConnectError("refused"), "network"),
        (ConnectionResetError(), "network"),
        (ProviderError("boom", status=500), "provider_error"),
        (ProviderError("slow down", status=429), "rate_limited"),
        (ProviderError("gateway", status=504), "timeout"),
        (CLIError("limit", provider="cli", category="quota"), "rate_limited"),
        (CLIError("login", provider="cli", category="auth"), "permission"),
        (CLIError("odd", provider="cli", category="error"), "provider_error"),
        (_validation_error(), "validation"),
        (NotFound("gone"), "not_found"),
        (FileNotFoundError(), "not_found"),
        (Forbidden("no"), "permission"),
        (PermissionError(), "permission"),
        (RateLimited("wait"), "rate_limited"),
        (ServiceUnavailable("down"), "network"),
        (ArgusError("bad input"), "validation"),
        (KeyError("x"), "tool_bug"),
        (AttributeError("x"), "tool_bug"),
    ],
)
def test_exceptions_map_to_categories(exc, category):
    assert categorize_exception(exc) == category


def test_guardrail_breaches_are_their_own_category():
    v = Violation(rule="budget", limit=1, observed=2, action="halted", message="over budget")
    assert categorize_exception(GuardrailBreach(v)) == ErrorCategory.GUARDRAIL


def test_results_map_to_categories():
    assert categorize_result("ok", None) is None
    assert categorize_result("timeout", None) == "timeout"
    assert categorize_result("error", "bad_arguments") == "validation"
    assert categorize_result("error", "not_found") == "not_found"
    assert categorize_result("error", "network") == "network"
    assert categorize_result("blocked", None) == "permission"
    assert categorize_result("error", None) == "tool_error"
    assert {c.value for c in ErrorCategory} == {
        "provider_error",
        "rate_limited",
        "timeout",
        "network",
        "validation",
        "permission",
        "not_found",
        "guardrail",
        "cancelled",
        "tool_error",
        "tool_bug",
    }


class _Args(BaseModel):
    n: int = 0


class Buggy(Tool):
    name = "buggy"
    description = "Raises an unexpected exception"
    Args = _Args

    async def run(self, args, ctx: ToolCallContext) -> ToolResult:
        raise KeyError("missing")


class Slow(Tool):
    name = "slow"
    description = "Times out"
    Args = _Args

    async def run(self, args, ctx: ToolCallContext) -> ToolResult:
        raise TimeoutError


class Missing(Tool):
    name = "missing"
    description = "Reports a missing file"
    Args = _Args

    async def run(self, args, ctx: ToolCallContext) -> ToolResult:
        return ToolResult.error("No such file: notes.md")


class Fails(Tool):
    name = "fails"
    description = "Reports a failure of its own"
    Args = _Args

    async def run(self, args, ctx: ToolCallContext) -> ToolResult:
        return ToolResult.error("The upstream service said no")


class Fine(Tool):
    name = "fine"
    description = "Works"
    Args = _Args

    async def run(self, args, ctx: ToolCallContext) -> ToolResult:
        return ToolResult("ok")


class Forbid(Tool):
    name = "forbidden_tool"
    description = "Not on the seat's list"
    Args = _Args

    async def run(self, args, ctx: ToolCallContext) -> ToolResult:
        return ToolResult("should not run")


async def test_failed_tool_calls_record_their_category(db, run_row):
    calls = [
        ToolCall(id="c1", name="buggy", arguments={}),
        ToolCall(id="c2", name="slow", arguments={}),
        ToolCall(id="c3", name="missing", arguments={}),
        ToolCall(id="c4", name="fails", arguments={}),
        ToolCall(id="c5", name="fine", arguments={"n": "not a number"}),
        ToolCall(id="c6", name="no_such_tool", arguments={}),
        ToolCall(id="c7", name="forbidden_tool", arguments={}),
        ToolCall(id="c8", name="fine", arguments={}),
    ]
    turns = iter([reply("working", calls), reply("done")])
    ctx, events = make_ctx(db, run_row, QUIET, FakeLLM(lambda req: next(turns)))
    member = MemberSpec(
        id="m1",
        name="Ada",
        role="researcher",
        provider="fake",
        model="m",
        system_prompt="",
        tools=["buggy", "slow", "missing", "fails", "fine"],
    )
    tools = ToolRegistry([Buggy(), Slow(), Missing(), Fails(), Fine(), Forbid()])
    out = await AgentRunner(member, ctx, tools, ThoughtBus(ctx, []), "brief").run_task("Try everything")
    assert out.ok
    done = {e.data["tool_call_id"]: e.data for e in events if e.type == "tool.call.completed"}
    got = {cid: (d["status"], d.get("error_category")) for cid, d in done.items()}
    assert got == {
        "c1": ("error", "tool_bug"),
        "c2": ("timeout", "timeout"),
        "c3": ("error", "not_found"),
        "c4": ("error", "tool_error"),
        "c5": ("error", "validation"),
        "c6": ("error", "not_found"),
        "c7": ("blocked", "permission"),
        "c8": ("ok", None),
    }
    assert "error_category" not in done["c8"]  # additive: successful calls are unchanged
