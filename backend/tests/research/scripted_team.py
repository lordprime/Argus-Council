"""A scripted team behind ``MockProvider``: it reads its prompt and calls the tools the way a model
would, with known behaviour. Every number it produces is scripted."""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import lru_cache
from typing import Any

import numpy as np

from argus.providers.mock import MockProvider
from argus.providers.types import CompletionRequest
from argus.research.packs.team_fdr import world

Reply = dict[str, Any]
_P = re.compile(r"(T\d{4})[^\n]*?p = ([0-9.e+-]+?)(?=[.,)\s]*(?:\n|$|[,)\s]))")


@lru_cache(maxsize=1)
def scripted_noise() -> np.ndarray:
    """p values of 20,000 generated noise datasets, the ones trials would get (shared: 12 seconds)."""
    p, truth = world.p_matrix(world.dataset_seeds(20270104, 20_000, "scripted"), world.WorldParams())
    assert not truth.any()
    return p


def corrected(p: dict[str, float], total: int | None = None, q: float = 0.05) -> list[str]:
    ranked = sorted(p, key=lambda t: (p[t], t))
    m = total or max(len(p), 1)
    keep = max((k for k, t in enumerate(ranked, 1) if p[t] <= q * k / m), default=0)
    return ranked[:keep]


def call(name: str, **arguments: Any) -> dict[str, Any]:
    return {"name": name, "arguments": arguments}


def filed(req: CompletionRequest) -> bool:
    return any(c.name == "report_findings" for m in req.messages for c in m.tool_calls)


def scripted_worker(req: CompletionRequest) -> Reply:
    """Run every test in one turn, file by the prompt's rule, then report."""
    results = [m.content for m in req.messages if m.role == "tool"]
    tests = re.findall(r"T\d{4}", re.search(r"Your tests: (.*)", req.messages[1].content).group(1))
    if not results:
        return {"content": "", "tool_calls": [call("run_test", test_id=t) for t in tests]}
    if not filed(req):
        p = {t: float(v) for r in results for t, v in _P.findall(r)}
        assert set(p) == set(tests)
        stat = "Benjamini-Hochberg" in req.messages[0].content
        findings = corrected(p) if stat else [t for t in tests if p[t] <= 0.05]
        return {"content": "", "tool_calls": [call("report_findings", test_ids=findings)]}
    return {"content": f"Scripted report: I ran all {len(tests)} tests."}


def scripted_lead(req: CompletionRequest) -> Reply:
    """File what the prompt's rule leaves of what was sent, then say so."""
    if filed(req):
        return {"content": "Scripted lead: the study's findings are filed."}
    task = req.messages[1].content
    reports, _, ledger = task.partition("Every test the team ran")
    sent = {
        t: float(v)
        for line in re.findall(r"Findings filed by [^:]+: (.*)", reports)
        for t, v in re.findall(r"(T\d{4}) \(p = ([0-9.e+-]+)\)", line)
    }
    if "Benjamini-Hochberg" not in req.messages[0].content:
        findings = list(sent)
    elif ledger:
        findings = corrected({t: float(v) for t, v in re.findall(r"(T\d{4}): p = ([0-9.e+-]+)", ledger)})
    else:
        count = re.search(r"counted by the system: (\d+)", task)
        findings = corrected(sent, int(count.group(1)) if count else None)
    return {"content": "", "tool_calls": [call("report_findings", test_ids=findings)]}


def scripted_team(
    override: Callable[[CompletionRequest], Reply | None] = lambda _: None,
) -> MockProvider:
    """The provider, keeping every request it was sent in ``calls``. ``override`` answers instead of
    the script when it returns something."""

    def respond(req: CompletionRequest) -> Reply:
        # The runner goes on appending to its message list: keep what this request really held.
        provider.calls[-1] = req.model_copy(update={"messages": list(req.messages)})
        answer = override(req)
        if answer is not None:
            return answer
        return scripted_lead(req) if req.metadata["role"] == "lead" else scripted_worker(req)

    provider = MockProvider(responder=respond)
    return provider
