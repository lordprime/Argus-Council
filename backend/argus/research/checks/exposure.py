"""C7 and C9: what every model call was shown, and who answered it. Both run a scripted council with the
exposure log on, then go through the study's stored trials with a model, where there are any."""

from __future__ import annotations

import zlib
from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from argus.db.models import Run
from argus.providers.mock import council_responder
from argus.research.blobs import get_blob, sha256_text
from argus.research.checks.base import Context, Found, plural, some
from argus.research.checks.bench import COUNCIL, bench, run_events, spec
from argus.research.tables import LabAttempt, LabTrial
from argus.runtime.exposure import prompt_bytes

ASSEMBLED, SERVED = "prompt.assembled", "prompt.served"
# Everything that makes model calls, switched on: a debate, a report, helpers and overseers.
_ALL_ON: dict[str, Any] = {
    "graph": {"enabled": True},
    "debate": {"enabled": True, "devils_advocate": True},
    "report": {"enabled": True},
    "spawn": {"enabled": True},
    "tools": {"deny": []},
    "max_steps": 1000,
}


@dataclass
class Stored:
    """One attempt at a trial with a model, and its part of the exposure log."""

    trial: LabTrial
    attempt: LabAttempt
    events: list[dict[str, Any]]
    llm_calls: int  # answers the run's own usage counts


async def stored_attempts(ctx: Context, types: tuple[str, ...]) -> AsyncIterator[Stored]:
    """The study's ended attempts that called a model, oldest first."""
    if ctx.study is None:
        return
    query = (
        select(LabTrial, LabAttempt, Run.usage)
        .join(LabAttempt, LabAttempt.trial_id == LabTrial.id)
        .outerjoin(Run, Run.id == LabAttempt.run_id)
        .where(
            LabTrial.study_id == ctx.study.id,
            LabTrial.data_class != "scripted",
            LabAttempt.finished_at.is_not(None),
        )
        .order_by(LabAttempt.started_at)
    )
    async with ctx.sessionmaker() as s:
        rows = (await s.execute(query)).all()
    for trial, attempt, usage in rows:
        events = await run_events(ctx.sessionmaker, [attempt.run_id], types) if attempt.run_id else []
        yield Stored(trial, attempt, events, int((usage or {}).get("llm_calls") or 0))


async def _recomputes(s: Any, sha256: str) -> bool:
    try:
        text = await get_blob(s, sha256)
    except zlib.error:
        return False
    return text is not None and sha256_text(text) == sha256


# ---------------------------------------------------------------- C7
async def completeness(ctx: Context) -> Found:
    problems: list[str] = []
    rich = ctx.manifest.model_copy(update={"clean_room": _ALL_ON})
    async with bench() as b:
        b.script(council_responder)
        logged: list[str] = []
        for m, mode in ((ctx.manifest, "general"), (rich, "research")):
            run = await b.trial(spec(COUNCIL), m, topic="Compare lithium and sodium storage", mode=mode)
            logged += [e["data"]["sha256"] for e in await b.events(run.id, [ASSEMBLED])]
        sent = [sha256_text(prompt_bytes(r)) for r in b.sent]
        phases = sorted({str(r.metadata.get("phase")) for r in b.sent})
        if missing := Counter(sent) - Counter(logged):
            problems.append(f"{missing.total()} of {len(sent)} scripted calls have no stored prompt")
        async with b.sessionmaker() as s:
            broken = [h for h in set(logged) if not await _recomputes(s, h)]
        if broken:
            problems.append(f"{plural(len(broken), 'scripted prompt')} missing or changed in the store")

    trials, calls, bad = 0, 0, []
    async for one in stored_attempts(ctx, (ASSEMBLED, SERVED)):
        trials += 1
        shown = {e["data"]["call_id"]: e["data"]["sha256"] for e in one.events if e["type"] == ASSEMBLED}
        answered = [e["data"]["call_id"] for e in one.events if e["type"] == SERVED]
        # The run may have been deleted since; the attempt keeps the hashes.
        hashes = set(shown.values()) | set(one.attempt.detail.get("prompts") or [])
        calls += len(shown) or len(hashes)
        async with ctx.sessionmaker() as s:
            lost = [h for h in hashes if not await _recomputes(s, h)]
        why = None
        if lost:
            why = f"{plural(len(lost), 'prompt')} missing or changed"
        elif set(answered) - shown.keys():
            why = "an answer to a call that is not in the log"
        elif max(one.llm_calls, 1 if one.attempt.usage.get("output_tokens") else 0) > (
            len(shown) or len(hashes)
        ):
            why = f"{one.llm_calls} answers for {plural(len(shown), 'stored prompt')}"
        if why:
            bad.append({"trial": str(one.trial.id), "attempt": one.attempt.number, "reason": why})
    if bad:
        problems.append(f"{plural(len(bad), 'stored attempt')} with gaps in the log")
    evidence = {
        "scripted_calls": len(sent),
        "phases": phases,
        "stored_attempts": trials,
        "stored_calls": calls,
        "problems": some(bad),
    }
    if problems:
        return Found("fail", "; ".join(problems), evidence)
    return Found("pass", f"{len(sent)} scripted calls and {_stored(trials, calls)}: all recorded", evidence)


def _stored(trials: int, calls: int) -> str:
    return (
        f"{plural(calls, 'call')} of {plural(trials, 'stored attempt')}"
        if trials
        else "no trial with a model yet"
    )


# ---------------------------------------------------------------- C9
def _identity(call: dict[str, Any], allowed: set[str]) -> str | None:
    """What is wrong with who answered a call, if anything."""
    planned, requested = call["planned"], call["requested"]
    want = f"{planned['provider']}/{planned['model']}"
    if want not in allowed:
        return f"{want} is not a model of the protocol"
    if (sent := f"{requested['provider']}/{requested['model']}") != want:
        return f"planned {want}, sent to {sent}"
    if not call.get("served_model"):
        return f"planned {want}, and the provider did not name the model that answered"
    if (got := f"{call['provider']}/{call['served_model']}") != want:
        return f"planned {want}, served by {got}"
    return None


async def model_identity(ctx: Context) -> Found:
    allowed = {p.key for p in ctx.manifest.models}
    wrong: Counter[str] = Counter()
    trials_bad: list[dict[str, Any]] = []
    async with bench() as b:
        b.script(council_responder)
        trial = spec(COUNCIL)
        run = await b.trial(trial, ctx.manifest, topic="Grid storage economics")
        events = await b.events(run.id, [SERVED, "provider.fallback"])
    scripted = [e["data"] for e in events if e["type"] == SERVED]
    wrong.update(w for c in scripted if (w := _identity(c, {trial.model_key})))
    wrong.update("a fallback was used" for e in events if e["type"] != SERVED)
    trials = calls = 0
    async for one in stored_attempts(ctx, (SERVED, "provider.fallback")):
        trials += 1
        served = [e["data"] for e in one.events if e["type"] == SERVED]
        calls += len(served)
        found = [w for c in served if (w := _identity(c, allowed | {one.trial.model_key}))]
        found += ["a fallback was used" for e in one.events if e["type"] != SERVED]
        if not one.events:  # the run is gone: the attempt still names who answered
            found += [
                f"served by {k}"
                for k in one.attempt.served_models
                if k not in allowed | {one.trial.model_key}
            ]
        wrong.update(found)
        if found:
            trials_bad.append({"trial": str(one.trial.id), "calls": len(found), "first": found[0]})
    evidence = {
        "scripted_calls": len(scripted),
        "stored_attempts": trials,
        "stored_calls": calls,
        "wrong": dict(wrong.most_common(20)),
        "trials": some(trials_bad),
    }
    if not scripted:
        return Found("fail", "The scripted council left no record of who answered", evidence)
    if wrong:
        what, _n = wrong.most_common(1)[0]
        return Found("fail", f"{plural(wrong.total(), 'call')} not served as planned: {what}", evidence)
    return Found(
        "pass",
        f"{len(scripted)} scripted calls and {_stored(trials, calls)}: all served as planned",
        evidence,
    )
