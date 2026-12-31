"""The solver's one tool. The answer is a workspace file, so a child of a branch starts with what its
parent had handed in by then."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from argus.tools.base import Tool, ToolCallContext, ToolRegistry, ToolResult

SUBMIT = "submit_answer"
ANSWER, QUOTE, WORKING = "answer.txt", "quote.txt", "working.txt"


class SubmitAnswer(Tool):
    name = SUBMIT
    description = "Hand in your answer to the task. A later submission replaces an earlier one."
    # It writes the trial's own answer and nothing else. The solver works in read-only mode, which
    # keeps advice about web access and skills, meant for ordinary councils, out of its prompt.
    read_only = True

    class Args(BaseModel):
        answer: str = Field(description="The complete answer.")

    async def run(self, args: Any, ctx: ToolCallContext) -> ToolResult:
        if not args.answer.strip():
            return ToolResult.error("The answer is empty. Submit the complete answer.")
        await _write(ctx, ANSWER, args.answer)
        if quote := getattr(args, "quote", ""):
            await _write(ctx, QUOTE, quote)
        if working := getattr(args, "working", ""):
            await _write(ctx, WORKING, working)
        return ToolResult("Your answer is in. Reply with DONE if you have nothing to change.")


class SubmitQuotedAnswer(SubmitAnswer):
    class Args(BaseModel):
        answer: str = Field(description="The complete answer.")
        quote: str = Field(
            default="", description="An exact quote from one paragraph that supports the answer."
        )


class SubmitWorkedAnswer(SubmitAnswer):
    class Args(BaseModel):
        answer: str = Field(description="The final number alone.")
        working: str = Field(
            default="",
            description="The calculation, one step a line, each as: expression = value. Plain numbers only.",
        )


async def _write(ctx: ToolCallContext, path: str, text: str) -> None:
    # Postgres stores no NUL in a text.
    await ctx.run.workspace.write(path, text.replace("\0", ""), by=ctx.member_name)


async def answer_file(workspace: Any) -> str | None:
    """The answer as it stands, or None when nothing was handed in."""
    found = await workspace.read(ANSWER)
    return None if found is None else found.content


def registry(witness: str = "none") -> ToolRegistry:
    """The tool that hands in what this witness reads beside the answer."""
    tools = {"quoted_span": SubmitQuotedAnswer, "shown_working": SubmitWorkedAnswer}
    return ToolRegistry([tools.get(witness, SubmitAnswer)()])
