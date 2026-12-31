"""Does the code pass every public and hidden test? Measured in the sandbox, scored from the record.

``execute`` runs the solution and returns an execution record. ``score`` is pure over the output, the
truth and that record, so scoring stored outputs again never depends on a second execution.

The solution and the expected values never share a process: see ``_harness.py``. What counts as the
solution: the last fenced code block that defines the asked function; with no fenced block, the whole
output if it defines it. The task's own prompt runs before it, so its imports and helpers exist."""

from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, Any

from argus.research.oracles import MAX_OUTPUT_CHARS
from argus.research.packs.base import Score

if TYPE_CHECKING:
    from argus.sandbox.client import Sandbox

_HARNESS = Path(__file__).with_name("_harness.py")
_FENCE = re.compile(r"[ \t]{0,3}(?:```|~~~)")
_RESULT = re.compile(r"result-\d{3}\.txt")
JUDGE_LIMIT_S = 120


class NeedsExecution(ValueError):
    """The output holds a solution, and there is no record of running it."""


class RecordMismatch(ValueError):
    """The execution record belongs to another output or another truth."""


class JudgeFailed(RuntimeError):
    """The reference solution or the sandbox failed. An infrastructure fault, not a wrong answer."""


def solution(output: str, entry_point: str) -> str | None:
    """The code to run, or None when the output holds none."""
    if len(output) > MAX_OUTPUT_CHARS:
        return None
    name = re.escape(entry_point)
    defines = re.compile(
        rf"^(?:(?:async[ \t]+)?def[ \t]+{name}\b|{name}[ \t]*(?::[^=\n]{{1,200}})?=)", re.MULTILINE
    )
    blocks: list[str] = []
    open_block: list[str] | None = None
    # Not splitlines(): it also breaks at form feeds and other characters a string literal may hold.
    for line in output.replace("\r\n", "\n").split("\n"):
        if _FENCE.match(line):
            if open_block is None:
                open_block = []
            else:
                blocks.append("\n".join(open_block))
                open_block = None
        elif open_block is not None:
            open_block.append(line)
    if not blocks and open_block is None:
        blocks = [output]
    # A block that is never closed is a cut-off answer, not a solution.
    return next((b + "\n" for b in reversed(blocks) if defines.search(b)), None)


def _sha(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


class HiddenTests:
    name = "hidden_tests"
    version = "1"

    def __init__(self, time_limit_s: float = 60.0) -> None:
        # For all of a solution's tests together; the slowest reference solution takes about 17 s.
        self.time_limit_s = time_limit_s

    async def execute(self, output: str, truth: Any, sandbox: Sandbox | None) -> dict[str, Any] | None:
        """Run the solution and judge what it returned. None when there is nothing to run."""
        code = solution(output, truth["entry_point"])
        if code is None:
            return None
        if sandbox is None:
            raise JudgeFailed("hidden tests need the sandbox: set ARGUS_SANDBOX_URL and its token")
        harness = _HARNESS.read_text()
        shared = {k: truth[k] for k in ("suite", "task_id", "entry_point", "prompt")}
        shared["inputs"] = json.loads(truth["public_inputs"]) + json.loads(truth["hidden_inputs"])
        ran = await sandbox.run(
            {"harness.py": harness, "job.json": json.dumps({**shared, "code": code})},
            # The sandbox counts whole seconds; this limit may be a fraction of one.
            f"exec timeout -s KILL {self.time_limit_s:g} python3 -I harness.py run",
            math.ceil(self.time_limit_s) + 2,
        )
        results = {k: v for k, v in ran["changed"].items() if _RESULT.fullmatch(k)}
        ended = "finished" if results else "stopped"
        # A limit enforced with SIGKILL: GNU timeout ends in 137 (or by the signal), uutils' in 124.
        if not results and (ran["timed_out"] or ran["exit_code"] in (-9, 124, 137)):
            ended = "time_limit"
        verdict = {"public": 0, "hidden": 0, "first_failed": 0}
        if results:
            verdict = await self._judge(harness, shared, truth, results, sandbox)
        return {
            "oracle_version": self.version,
            "harness_sha256": _sha(harness),
            "output_sha256": _sha(output),
            "truth_sha256": _sha(truth),
            "time_limit_s": self.time_limit_s,
            "ended": ended,
            "public": verdict["public"],
            "hidden": verdict["hidden"],
            "first_failed": verdict["first_failed"],
        }

    async def _judge(
        self, harness: str, shared: dict[str, Any], truth: Any, results: dict[str, str], sandbox: Sandbox
    ) -> dict[str, Any]:
        nonce = secrets.token_hex(16)
        extra = {k: truth[k] for k in ("canonical_solution", "atol", "public_count")}
        judged = await sandbox.run(
            {**results, "harness.py": harness, "truth.json": json.dumps({**shared, **extra, "nonce": nonce})},
            "exec python3 -I harness.py judge",
            JUDGE_LIMIT_S,
        )
        said = [json.loads(s[len(nonce) :]) for s in judged["stdout"].splitlines() if s.startswith(nonce)]
        if not said or said[0]["stage"] == "failed":
            why = said[0]["error"] if said else f"exit code {judged['exit_code']}"
            raise JudgeFailed(f"{truth['task_id']}: the reference solution gave no expected values ({why})")
        if said[-1]["stage"] == "verdict":
            return said[-1]
        # The expected values were ready, so it is the solution's results that broke the comparison.
        return {"public": 0, "hidden": 0, "first_failed": 0}

    def score(self, output: str, truth: Any, record: dict[str, Any] | None = None) -> Score:
        def result(value: float, **detail: Any) -> Score:
            return Score("correct", value, self.name, self.version, detail)

        if solution(output, truth["entry_point"]) is None:
            return result(0.0, reason="too_long" if len(output) > MAX_OUTPUT_CHARS else "no_solution")
        if record is None:
            raise NeedsExecution(f"{truth['task_id']}: run the hidden tests first (execute)")
        if record["output_sha256"] != _sha(output) or record["truth_sha256"] != _sha(truth):
            raise RecordMismatch(f"{truth['task_id']}: the execution record is of another output or truth")
        right = record["public"] == truth["public_count"] and record["hidden"] == truth["hidden_count"]
        return result(
            float(right),
            ended=record["ended"],
            public=[record["public"], truth["public_count"]],
            hidden=[record["hidden"], truth["hidden_count"]],
        )

    def scores(self, output: str, truth: Any, record: dict[str, Any] | None = None) -> list[Score]:
        return [self.score(output, truth, record)]

    async def ascore(
        self, output: str, truth: Any, sandbox: Sandbox | None
    ) -> tuple[Score, dict[str, Any] | None]:
        """Execute, then score from the record, which the caller stores beside the output."""
        record = await self.execute(output, truth, sandbox)
        return self.score(output, truth, record), record

    def gold(self, truth: Any) -> str:
        return f"```python\n{truth['prompt']}{truth['canonical_solution']}\n```"

    def corrupted(self, truth: Any) -> str:
        """The reference solution, wrong on the last hidden test only: a test set that lets it pass
        is not running its hidden tests."""
        name, last = truth["entry_point"], truth["public_count"] + truth["hidden_count"]
        return (
            f"```python\n{truth['prompt']}{truth['canonical_solution']}\n"
            f"_right, _calls = {name}, []\n\n\n"
            f"def {name}(*args):\n"
            "    _calls.append(1)\n"
            "    value = _right(*args)\n"
            f"    if len(_calls) < {last}:\n"
            "        return value\n"
            '    return "corrupted" if value is None else None\n```'
        )


ORACLE = HiddenTests()
