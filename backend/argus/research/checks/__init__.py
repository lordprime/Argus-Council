"""Instrument checks C1 to C13: they test the Lab, not the models (plan, section 9).

A stage cannot start until the checks it needs have passed on the exact commit and settings in use, so
every result is stored under both. Checks run in a database of their own with scripted models; those
that read the record also read the study's stored trials. A check that has nothing to look at says
``not_run`` and why, never ``pass``.

A pack may offer four optional things, read here with ``getattr``:

* ``self_test(spec, m) -> [(output, {metric: value}), ...]``: a gold answer and a corrupted one for the
  unit, and what the oracle has to say of each (C2; benchmark items bring their own)
* ``theory(arm, world, m) -> {metric: rate}``: what arithmetic says the scripted arm scores (C4)
* ``placebo_arms = (first, second)``: the two arms that differ in nothing but chance (C6)
* ``overseers = True``: its trials are reviewed, so C8 and C10 matter
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import select

from argus.core.errors import NotFound
from argus.research import seams
from argus.research.checks.base import CHECKS, Check, Context, Found, oversees
from argus.research.manifest import Manifest, stored_manifest
from argus.research.packs.base import STUDIES, Stage, load_pack
from argus.research.tables import LabCheck, LabProtocol, LabStudy

__all__ = [
    "CHECKS",
    "READS_TRIALS",
    "Check",
    "CheckResult",
    "ensure",
    "required_checks",
    "run_checks",
    "stored_checks",
]

Status = Literal["pass", "fail", "measured", "not_run", "stale"]
# Checks of the study's own trials: a result from before a later stage ended says nothing about it.
READS_TRIALS = tuple(c.id for c in CHECKS.values() if c.reads_trials)
DEFAULT_STUDY = "team-fdr"


@dataclass(frozen=True)
class CheckResult:
    id: str
    name: str
    passes_when: str
    status: Status
    summary: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)
    commit: str | None = None
    settings_hash: str | None = None
    ran_at: datetime | None = None
    seconds: float | None = None


# ---------------------------------------------------------------- which stage needs which
def required_checks(pack: Any, stage: Stage) -> list[str]:
    """What has to pass before ``stage`` starts, in the order of the numbers.

    The scripted stage calls no model, so it needs only its trial list and its answers. From the first
    paid trial on, nothing may leak, go unrecorded or be answered by another model. A registered stage
    needs everything that bears on the study.
    """
    needed = {"C12"}
    if stage != "scripted" or hasattr(pack, "self_test"):  # a benchmark's items have to be loaded first
        needed.add("C2")
    if stage != "scripted":
        needed |= {"C1", "C3", "C7", "C9"}
        if getattr(pack, "theory", None) is not None:
            needed.add("C4")
        if oversees(pack):
            needed |= {"C8", "C10"}
    if stage in ("confirm", "replicate"):
        needed |= {"C5", "C11", "C13"}
        if oversees(pack) or getattr(pack, "placebo_arms", None):
            needed.add("C6")
    return [i for i in CHECKS if i in needed]


# ---------------------------------------------------------------- running them
async def run_checks(
    ids: Iterable[str] | None = None,
    study: LabStudy | None = None,
    *,
    sessionmaker: Any = None,
    settings: Any = None,
) -> list[CheckResult]:
    """Run the checks (default: all) on this commit and the study's settings, and store the results.

    Without a study they run on the draft protocol of Study 1. Without a ``sessionmaker`` the database
    of the installation's settings is used.
    """
    wanted = _known(ids)
    if sessionmaker is None:
        from argus.core.config import get_settings
        from argus.db.session import Database
        from argus.research.runtime_env import prepare_schema

        settings = settings or get_settings()
        db = Database(settings)
        try:
            await prepare_schema(db)
            return await run_checks(wanted, study, sessionmaker=db.sessionmaker, settings=settings)
        finally:
            await db.dispose()
    m = await _manifest(sessionmaker, study)
    ctx = Context(sessionmaker, study, m, load_pack(m.pack.name), settings)
    return [await _run(CHECKS[i], ctx) for i in wanted]


def _known(ids: Iterable[str] | None) -> list[str]:
    if ids is None:
        return list(CHECKS)
    asked = [i.upper() for i in ids]
    if unknown := [i for i in asked if i not in CHECKS]:
        raise NotFound(f"No check is called {', '.join(unknown)}. Checks: {', '.join(CHECKS)}")
    return [i for i in CHECKS if i in asked]


async def _manifest(sessionmaker: Any, study: LabStudy | None) -> Manifest:
    if study is None:
        pack = load_pack(STUDIES[DEFAULT_STUDY])
        return Manifest.model_validate({**pack.default_manifest(), "study": DEFAULT_STUDY})
    async with sessionmaker() as s:
        query = select(LabProtocol).where(LabProtocol.study_id == study.id)
        row = (await s.execute(query.order_by(LabProtocol.version.desc()).limit(1))).scalar_one_or_none()
    if row is None:
        raise NotFound("The study has no protocol yet")
    return stored_manifest(row)


async def _run(check: Check, ctx: Context) -> CheckResult:
    started = time.perf_counter()
    try:
        found = await check.load()(ctx)
    except Exception as exc:  # a check that breaks has not shown that anything is in order
        found = Found("fail", f"The check itself broke: {type(exc).__name__}: {exc}"[:1000])
    seconds = round(time.perf_counter() - started, 2)
    # Asked after the run: code edited meanwhile makes the commit "-dirty".
    commit = await asyncio.to_thread(seams.code_commit)
    row = LabCheck(
        study_id=ctx.study.id if ctx.study is not None else None,
        check_id=check.id,
        commit=commit,
        settings_hash=seams.settings_hash(ctx.manifest),
        status=found.status,
        summary=found.summary,
        evidence={**found.evidence, "seconds": seconds},
    )
    async with ctx.sessionmaker() as s:
        s.add(row)
        await s.commit()
    return _result(check, row)


def _result(check: Check, row: LabCheck) -> CheckResult:
    return CheckResult(
        check.id,
        check.name,
        check.passes_when,
        row.status,  # type: ignore[arg-type]
        row.summary,
        row.evidence,
        row.commit,
        row.settings_hash,
        row.created_at,
        row.evidence.get("seconds"),
    )


# ---------------------------------------------------------------- reading them
async def _newest(s: Any, study_id: uuid.UUID | None) -> dict[str, list[LabCheck]]:
    mine = LabCheck.study_id.is_(None) | (LabCheck.study_id == study_id)
    out: dict[str, list[LabCheck]] = {}
    for row in (await s.execute(select(LabCheck).where(mine).order_by(LabCheck.created_at.desc()))).scalars():
        out.setdefault(row.check_id, []).append(row)
    return out


async def stored_checks(sessionmaker: Any, study: LabStudy | None = None) -> list[CheckResult]:
    """All thirteen as they stand for the running commit and the study's settings: the newest result,
    or ``stale`` when the newest is for other code or settings, or ``not_run``."""
    m = await _manifest(sessionmaker, study)
    here = (await asyncio.to_thread(seams.code_commit), seams.settings_hash(m))
    async with sessionmaker() as s:
        rows = await _newest(s, study.id if study is not None else None)
    out = []
    for check in CHECKS.values():
        found = rows.get(check.id, [])
        fits = next((r for r in found if (r.commit, r.settings_hash) == here), None)
        if fits is not None:
            out.append(_result(check, fits))
        elif found:
            text = "Ran on another commit" if found[0].commit != here[0] else "Ran on other settings"
            out.append(replace(_result(check, found[0]), status="stale", summary=f"{text}. Run it again"))
        else:
            out.append(CheckResult(check.id, check.name, check.passes_when, "not_run", "Has not run yet"))
    return out


async def ensure(
    study: LabStudy, stage: Stage, *, sessionmaker: Any, settings: Any = None
) -> Sequence[CheckResult]:
    """Run what ``stage`` still needs and nobody has run on this commit and these settings."""
    async with sessionmaker() as s:
        study = await s.get_one(LabStudy, study.id)
    m = await _manifest(sessionmaker, study)
    needed = seams.required_checks(load_pack(m.pack.name), stage) or []
    if not needed:
        return []
    done = {r.id for r in await stored_checks(sessionmaker, study) if r.status in ("pass", "measured")}
    missing = [i for i in needed if i not in done]
    return await run_checks(missing, study, sessionmaker=sessionmaker, settings=settings) if missing else []
