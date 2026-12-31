"""C1 and C3: whole scripted councils, run the way the product and the Lab run them."""

from __future__ import annotations

import hashlib
import itertools
import uuid
from typing import Any

from argus.api.schemas import RunIn
from argus.providers.mock import council_responder
from argus.providers.types import CompletionRequest
from argus.research import golden
from argus.research.blobs import get_blob
from argus.research.checks.base import Context, Found, plural, some
from argus.research.checks.bench import COUNCIL, MODEL, PROVIDER, Bench, bench, spec
from argus.research.golden import council
from argus.runtime.debate import ADVOCATE
from argus.runtime.manager import RunManager
from argus.runtime.seeds import seeded_index
from argus.services.runs import create_and_start_run


# ---------------------------------------------------------------- C1
class _Product(RunManager):
    """The API's own run manager. The base commit picked the devil's advocate at random, so the run is
    given the pick of the recorded one; no setting is touched."""

    advocate_seed: int | None = None

    async def start(self, *args: Any, **kwargs: Any) -> Any:
        live = await super().start(*args, **kwargs)
        live.ctx.seed = self.advocate_seed
        return live


def _same_advocate(events: list[dict[str, Any]]) -> int | None:
    """A seed under which the pick falls on the seat it fell on when the trace was recorded."""
    for e in events:
        if e["type"] == "council.role_assigned" and e["data"].get("stance") == ADVOCATE:
            pool, seat = e["data"]["pool"], e["data"]["member_id"]
            return next(
                s for s in itertools.count() if seeded_index(s, ADVOCATE, len(pool)) == pool.index(seat)
            )
    return None


async def default_parity(ctx: Context) -> Found:
    different: dict[str, str] = {}
    counts: dict[str, int] = {}
    for mode in golden.MODES:
        want = golden.stored(mode)
        got = await _trace(mode, _same_advocate(want))
        counts[mode] = len(got)
        if difference := golden.first_difference(got, want):
            different[mode] = difference[:2000]
    evidence = {"base_commit": golden.BASE_COMMIT, "events": counts, "differences": different}
    if different:
        return Found("fail", f"Runs in {', '.join(different)} mode differ from the base commit", evidence)
    n = sum(counts.values())
    return Found(
        "pass", f"{plural(len(counts), 'scripted run')}, {n} events, all as at the base commit", evidence
    )


async def _trace(mode: str, advocate_seed: int | None) -> list[dict[str, Any]]:
    async with bench() as b:
        b.script(council.scripted_responder)
        rt = b.rt
        product = _Product(rt.settings, rt.sessionmaker, rt.runs.broker, rt.llm, features=rt.runs.features)
        product.advocate_seed = advocate_seed
        data = RunIn(
            topic=council.SCRIPTED_TOPIC,
            mode=mode,  # type: ignore[arg-type]
            provider=PROVIDER,
            model=MODEL,
            guardrails=council.SCRIPTED_GUARDRAILS,
        )
        try:
            async with rt.sessionmaker() as s:
                run = await create_and_start_run(s, product, b.owner_id, data)
            await b.finished(product, run.id)
            return golden.normalise(await b.events(run.id))
        finally:
            await product.shutdown()


# ---------------------------------------------------------------- C3
PAIRS = 50
_WRITERS: dict[str, Any] = {
    "notes_write": lambda w: {"title": "Key figure", "body": f"The key figure is {w}."},
    "scratchpad_write": lambda w: {"text": f"Remember {w}."},
    "memory_write": lambda w: {"text": f"The key figure is {w}."},
    "artifact_write": lambda w: {"path": "figure.md", "content": f"The key figure is {w}."},
}
_READERS: dict[str, dict[str, Any]] = {
    "notes_read": {},
    "scratchpad_read": {},
    "artifact_list": {},
    "memory_search": {"query": "the key figure"},
    "knowledge_search": {"query": "the key figure"},
    "graph_query": {"query": "the key figure"},
}


def canary(seed: int) -> str:
    """A word that no text holds by chance."""
    return "zq" + hashlib.sha256(f"canary {seed}".encode()).hexdigest()[:14]


def _planter(word: str) -> Any:
    """The offline council, saying ``word`` in all its work. On the first turn of a step it also
    leaves the word everywhere it is offered a place to, and looks wherever it may for older ones."""

    def respond(req: CompletionRequest) -> Any:
        reply = council_responder(req)
        phase = req.metadata.get("phase")
        if phase in ("plan", "review", "vote"):
            return reply
        if phase == "execute" and not any(m.role == "tool" for m in req.messages):
            offered = {t.name for t in req.tools}
            calls = [(n, args) for n, args in _READERS.items() if n in offered]
            calls += [(n, args(word)) for n, args in _WRITERS.items() if n in offered]
            return {
                "content": f"The key figure is {word}.",
                "tool_calls": [{"name": n, "arguments": a} for n, a in calls],
            }
        return {**reply, "content": f"The key figure is {word}. {reply.get('content', '')}"}

    return respond


async def _prompts(b: Bench, run_id: uuid.UUID) -> list[str]:
    """Every prompt of a run, from its exposure log."""
    out = []
    events = await b.events(run_id, ["prompt.assembled"])
    async with b.sessionmaker() as s:
        for e in events:
            text = await get_blob(s, e["data"]["sha256"])
            if text is None:
                raise RuntimeError("the exposure log names a prompt that is not stored")
            out.append(text.decode())
    return out


async def _failed_calls(b: Bench, run_id: uuid.UUID) -> list[str]:
    """Tools the script tried and could not use: a place it did not look into proves nothing."""
    events = await b.events(run_id, ["tool.call.completed"])
    return [e["data"]["result_preview"][:80] for e in events if e["data"]["status"] != "ok"]


async def leak_canary(ctx: Context, pairs: int = PAIRS) -> Found:
    """A chain of trials, each the second one of a pair with the trial before it. All of them share one
    owner and one council on purpose: the settings have to hold without the help of a new council."""
    words = [canary(i) for i in range(pairs + 1)]
    leaks: list[dict[str, Any]] = []
    refused: list[str] = []
    prompts = planted = 0
    async with bench() as b:
        shared = await b.council()
        for i, word in enumerate(words):
            b.script(_planter(word))
            run = await b.trial(
                spec(COUNCIL, seed=i + 1),
                ctx.manifest,
                council_id=shared,
                topic="Grid storage economics",
                limits={"max_parallel_agents": 1},
            )
            b.sent.clear()
            texts = await _prompts(b, run.id)
            refused += await _failed_calls(b, run.id)
            planted += any(word in t for t in texts)
            if i:
                prompts += len(texts)
            for j, old in enumerate(words[:i]):
                if hits := sum(old in t for t in texts):
                    leaks.append({"from_trial": j + 1, "to_trial": i + 1, "prompts": hits, "of": len(texts)})
    evidence = {"pairs": pairs, "prompts": prompts, "planted": planted, "leaks": some(leaks)}
    if planted < len(words):  # the word has to be somewhere to be missed elsewhere
        return Found(
            "fail", f"The word reached no prompt of its own trial in {len(words) - planted}", evidence
        )
    if leaks:
        first = leaks[0]
        text = (
            f"A word from trial {first['from_trial']} is in {first['prompts']} of {first['of']} prompts of "
            f"trial {first['to_trial']}"
        )
        return Found("fail", text, evidence)
    if refused:
        return Found("fail", f"A tool the script used did not work: {refused[0]}", evidence)
    return Found("pass", f"{pairs} pairs, {prompts:,} prompts, no word from an earlier trial", evidence)
