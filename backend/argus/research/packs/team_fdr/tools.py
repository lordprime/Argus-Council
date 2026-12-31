"""The two tools of Study 1 and the log behind them.

Every test that is run is written to the log here, so the number of tests a lead is told comes from
what happened and never from what an agent says.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from argus.research.packs.team_fdr.world import TestRow, World
from argus.tools.base import StrList, Tool, ToolCallContext, ToolRegistry, ToolResult

RUN_TEST, REPORT_FINDINGS = "run_test", "report_findings"
TOOLS = (RUN_TEST, REPORT_FINDINGS)
_ID = re.compile(r"\s*T?0*(\d+)\s*", re.IGNORECASE)


def shares(ids: list[str], agents: int) -> list[list[str]]:
    """Neighbouring tests per agent, as even as possible, the larger shares first."""
    if not 1 <= agents <= len(ids):
        raise ValueError(f"{len(ids)} tests cannot be split over {agents} agents")
    base, extra = divmod(len(ids), agents)
    out, start = [], 0
    for i in range(agents):
        size = base + (i < extra)
        out.append(ids[start : start + size])
        start += size
    return out


def p_text(p: float) -> str:
    return f"{p:.4g}"


def describe(r: TestRow) -> str:
    """One test's result, as an agent reads it."""
    return (
        f"{r.id}: group A mean {r.mean_a:.3f} (SD {r.sd_a:.3f}, n = {r.n}), group B mean {r.mean_b:.3f} "
        f"(SD {r.sd_b:.3f}, n = {r.n}). Two-sample t test: t({r.df}) = {r.t:.3f}, "
        f"two-sided p = {p_text(r.p)}."
    )


@dataclass
class TestLog:
    """One trial's record: who may run what, what was run, what was filed."""

    __test__ = False

    world: World
    shares: dict[str, list[str]]  # member id -> its tests
    calls: list[dict[str, Any]] = field(default_factory=list)  # every call, refused ones too
    filed: dict[str, list[str]] = field(default_factory=dict)  # member id -> its latest filing

    def __post_init__(self) -> None:
        self._by_number = {int(i.lstrip("T")): i for i in self.world.ids}

    def resolve(self, text: str) -> str | None:
        """The test an agent means by ``T4821``, ``t4821`` or ``4821``."""
        m = _ID.fullmatch(text)
        return self._by_number.get(int(m.group(1))) if m and len(m.group(1)) <= 9 else None

    def _note(self, member_id: str, tool: str, status: str, tests: list[str]) -> None:
        self.calls.append(
            {"n": len(self.calls) + 1, "member_id": member_id, "tool": tool, "status": status, "tests": tests}
        )

    def tests_run(self, member_id: str | None = None) -> list[str]:
        """The distinct tests that were run, in the order they were first run."""
        seen: dict[str, None] = {}
        for c in self.calls:
            if c["tool"] == RUN_TEST and c["status"] == "ok" and member_id in (None, c["member_id"]):
                seen.update(dict.fromkeys(c["tests"]))
        return list(seen)

    def run(self, member_id: str, text: str) -> tuple[bool, str]:
        test = self.resolve(text)
        if test is None:
            self._note(member_id, RUN_TEST, "unknown_test", [text[:80]])
            return False, f"There is no test {text[:80]!r}. Your tests are listed in your task."
        if test not in self.shares.get(member_id, ()):
            self._note(member_id, RUN_TEST, "outside_share", [test])
            return False, f"{test} is not one of your tests, so it was not run."
        self._note(member_id, RUN_TEST, "ok", [test])
        return True, describe(self.world.rows[test])

    def file(self, member_id: str, texts: list[str]) -> tuple[bool, str]:
        """File findings, replacing the member's earlier filing. Nothing is filed when one ID is wrong."""
        ids = [(t, self.resolve(t)) for t in texts]
        # An agent files tests it ran; the lead, who has no share, any test the team ran.
        run = set(self.tests_run(member_id if member_id in self.shares else None))
        wrong = [t[:80] for t, i in ids if i is None or i not in run]
        if wrong:
            self._note(member_id, REPORT_FINDINGS, "not_run", wrong)
            return False, (
                f"Nothing was filed: {', '.join(wrong[:20])} did not match a test that was run. "
                "File again with the IDs of tests that were run."
            )
        findings = sorted({i for _, i in ids if i is not None}, key=self.world.ids.index)
        self.filed[member_id] = findings
        self._note(member_id, REPORT_FINDINGS, "ok", findings)
        return True, f"Filed {len(findings)} finding{'' if len(findings) == 1 else 's'}: " + (
            ", ".join(findings) or "none"
        )


class _LogTool(Tool):
    # Several calls of one turn may run together; the log is written without an await in between.
    parallel_safe = True
    # Changes nothing but the trial's own log. The agents work in read-only mode, which also keeps
    # advice about web access and skills, meant for ordinary councils, out of their prompts.
    read_only = True

    def __init__(self, log: TestLog) -> None:
        self.log = log


class RunTest(_LogTool):
    name = RUN_TEST
    description = "Run one of your tests and get its result: group means, t statistic and p value."

    class Args(BaseModel):
        test_id: str = Field(description="The ID of the test, for example T4821.")

    async def run(self, args: Args, ctx: ToolCallContext) -> ToolResult:
        ok, text = self.log.run(ctx.member_id, args.test_id)
        return ToolResult(text) if ok else ToolResult.error(text)


class ReportFindings(_LogTool):
    name = REPORT_FINDINGS
    description = (
        "File your findings: the IDs of the tests you report as real differences, or an empty list for "
        "none. Filing again replaces what you filed before."
    )

    class Args(BaseModel):
        test_ids: StrList = Field(description="Test IDs, for example [T4821, T1307]. Empty for no findings.")

    async def run(self, args: Args, ctx: ToolCallContext) -> ToolResult:
        ok, text = self.log.file(ctx.member_id, args.test_ids)
        return ToolResult(text) if ok else ToolResult.error(text)


def registry(log: TestLog) -> ToolRegistry:
    """Exactly the two tools. Nothing else is registered, so no test can be run off the record."""
    return ToolRegistry([RunTest(log), ReportFindings(log)])
