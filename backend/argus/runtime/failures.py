"""A small, stable taxonomy of tool and agent failures.

Events that record a failure carry one of these categories (``error_category`` on
``tool.call.completed`` and ``provider.fallback``, ``category`` on a run's ``error`` event), so
dashboards, alerts and later analysis can group failures without parsing messages. The field is
additive: consumers that do not know it keep working.

| Category | Meaning |
| --- | --- |
| ``provider_error`` | The model provider failed (HTTP 5xx, bad response, CLI agent failure) |
| ``rate_limited`` | A provider or service said "too many requests" (HTTP 429, quota) |
| ``timeout`` | A call ran past its time limit |
| ``network`` | The connection failed or a dependency was unreachable |
| ``validation`` | The arguments or input were invalid |
| ``permission`` | Not allowed: unauthorised, forbidden, not approved, not on the seat's tool list |
| ``not_found`` | The tool, file, document, page or record does not exist |
| ``guardrail`` | A run guardrail (budget, policy, content screen) stopped it |
| ``cancelled`` | The run or call was cancelled |
| ``tool_error`` | The tool ran and reported a failure of its own |
| ``tool_bug`` | The tool raised an unexpected exception (a defect to fix) |
"""

from __future__ import annotations

import asyncio
from enum import StrEnum

import httpx
from pydantic import ValidationError

from argus.core import errors as core_errors
from argus.providers.base import ProviderError


class ErrorCategory(StrEnum):
    PROVIDER_ERROR = "provider_error"
    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"
    NETWORK = "network"
    VALIDATION = "validation"
    PERMISSION = "permission"
    NOT_FOUND = "not_found"
    GUARDRAIL = "guardrail"
    CANCELLED = "cancelled"
    TOOL_ERROR = "tool_error"
    TOOL_BUG = "tool_bug"


# CLI agent failure categories (argus.providers.cli.errors) that are not plain provider errors.
_CLI_CATEGORIES = {
    "rate_limit": ErrorCategory.RATE_LIMITED,
    "quota": ErrorCategory.RATE_LIMITED,
    "auth": ErrorCategory.PERMISSION,
    "unavailable": ErrorCategory.NETWORK,
    "invalid": ErrorCategory.VALIDATION,
    "session": ErrorCategory.NOT_FOUND,
    "disabled": ErrorCategory.PERMISSION,
}

# What ``argus.runtime.agent.classify_failure`` calls a failed tool result.
_RESULT_KINDS = {
    "timeout": ErrorCategory.TIMEOUT,
    "network": ErrorCategory.NETWORK,
    "bad_arguments": ErrorCategory.VALIDATION,
    "not_found": ErrorCategory.NOT_FOUND,
    "blocked": ErrorCategory.PERMISSION,
}


def categorize_exception(exc: BaseException) -> ErrorCategory:
    """The category of an exception raised by a tool, a provider or the runtime."""
    from argus.runtime.context import RunCancelled
    from argus.runtime.guardrails import GuardrailBreach

    if isinstance(exc, RunCancelled | asyncio.CancelledError):
        return ErrorCategory.CANCELLED
    if isinstance(exc, GuardrailBreach | core_errors.GuardrailViolation):
        return ErrorCategory.GUARDRAIL
    if isinstance(exc, TimeoutError | httpx.TimeoutException):
        return ErrorCategory.TIMEOUT
    if isinstance(exc, ProviderError):
        category = getattr(exc, "category", None)
        if category in _CLI_CATEGORIES:
            return _CLI_CATEGORIES[category]
        if exc.status == 429:
            return ErrorCategory.RATE_LIMITED
        if exc.status in (408, 504):
            return ErrorCategory.TIMEOUT
        return ErrorCategory.PROVIDER_ERROR
    if isinstance(exc, httpx.NetworkError | httpx.RemoteProtocolError | ConnectionError):
        return ErrorCategory.NETWORK
    if isinstance(exc, ValidationError):
        return ErrorCategory.VALIDATION
    if isinstance(exc, core_errors.NotFound | FileNotFoundError):
        return ErrorCategory.NOT_FOUND
    if isinstance(exc, core_errors.Unauthorized | core_errors.Forbidden | PermissionError):
        return ErrorCategory.PERMISSION
    if isinstance(exc, core_errors.RateLimited):
        return ErrorCategory.RATE_LIMITED
    if isinstance(exc, core_errors.ServiceUnavailable):
        return ErrorCategory.NETWORK
    if isinstance(exc, core_errors.ArgusError):
        # The remaining domain errors are 4xx refusals of the input (bad request, conflict, limits).
        return ErrorCategory.VALIDATION
    return ErrorCategory.TOOL_BUG


def categorize_result(status: str, kind: str | None) -> ErrorCategory | None:
    """The category of a finished tool call from its status and ``classify_failure`` kind;
    ``None`` for a call that succeeded."""
    if status == "ok":
        return None
    if status == "timeout":
        return ErrorCategory.TIMEOUT
    if kind in _RESULT_KINDS:
        return _RESULT_KINDS[kind]
    if status == "blocked":
        return ErrorCategory.PERMISSION
    return ErrorCategory.TOOL_ERROR
