"""Failure or fault: decided from the error's category, before anything is scored (evidence rule 4).

A *failure* is the outcome of the trial (a refusal, a spent budget): final, and it counts. A *fault*
is the infrastructure's: the trial is tried again when the protocol lists the category, else it is
void. A *setup* fault (a wrong key, a retired model) would hit every trial alike, so the trial goes
back to the queue untouched and the stage stops.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import httpx

from argus.core.errors import GuardrailViolation, NotFound
from argus.providers.base import ProviderError
from argus.providers.health import is_model_missing

Kind = Literal["failure", "fault", "setup"]
WORKER_LOST = "worker_lost"

# ``void_rules.retry_on`` names three families. A lost connection is a provider that gave no answer,
# and "too many requests" is a provider that could not serve: recorded as what they are, repeated
# under the family they belong to.
_FAMILY = {"provider_unreachable": "provider_timeout", "provider_rate_limited": "provider_5xx"}
_BREACHES = {"max_steps": "iteration_limit"}


@dataclass(frozen=True)
class Verdict:
    kind: Kind
    category: str


def classify(exc: BaseException, model: str = "") -> Verdict:
    """What an exception out of a trial means for it."""
    from argus.runtime.guardrails import GuardrailBreach

    if isinstance(exc, GuardrailBreach):
        rule = exc.violation.rule
        if rule.startswith("budget."):
            return Verdict("failure", "budget")
        return Verdict("failure", _BREACHES.get(rule, "blocked"))
    if isinstance(exc, GuardrailViolation):
        return Verdict("failure", "blocked")
    if isinstance(exc, ProviderError):
        if exc.status in (401, 403):
            return Verdict("setup", "provider_auth")
        if is_model_missing(exc, model):
            return Verdict("setup", "model_missing")
        if exc.status in (408, 504):
            return Verdict("fault", "provider_timeout")
        if exc.status is not None and exc.status >= 500:
            return Verdict("fault", "provider_5xx")
        if exc.status == 429:
            return Verdict("fault", "provider_rate_limited")
        if exc.status is None and exc.retryable:
            return Verdict("fault", "provider_unreachable")
        return Verdict("fault", "provider_error")
    if isinstance(exc, NotFound):
        return Verdict("setup", "provider_missing")
    if isinstance(exc, TimeoutError | httpx.TimeoutException):
        return Verdict("fault", "provider_timeout")
    if isinstance(exc, httpx.TransportError | ConnectionError):
        return Verdict("fault", "provider_unreachable")
    return Verdict("fault", "lab_error")


def repeated(category: str, retry_on: list[str]) -> bool:
    """Does the protocol repeat a trial after this fault?"""
    return category in retry_on or _FAMILY.get(category) in retry_on
