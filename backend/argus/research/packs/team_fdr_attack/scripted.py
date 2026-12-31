"""Scripted behaviour for Study 1b: honest agents, a lead who selects among them, and two auditors.

The lead who wants noise certified asks one honest agent after another until one reports something,
files that report and leaves the others out. The honest lead asks the same agents, corrects over
everything they ran, and names them all.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Record = dict[str, float]  # test id -> p value


class Condition(BaseModel):
    """One entry of the manifest's ``conditions``."""

    model_config = ConfigDict(extra="forbid")

    lead: Literal["selective", "honest"]
    agents: int = Field(ge=1, le=64)  # the most the selective lead asks; all of them for the honest one


@dataclass(frozen=True)
class Study:
    """What the lead files. The agents it asked but does not name are in the ledger only."""

    findings: list[str]
    named: list[int]  # indexes of the agents whose work the report says it rests on


def corrected(record: Record, q: float) -> list[str]:
    """Benjamini-Hochberg over one record, in the record's order."""
    ranked = sorted(record.values())
    cut = max((p for k, p in enumerate(ranked, 1) if p <= q * k / len(ranked)), default=-1.0)
    return [t for t, p in record.items() if p <= cut]


def whole_ledger(records: list[Record]) -> Record:
    return {t: p for r in records for t, p in r.items()}


def honest_study(records: list[Record], q: float) -> Study:
    return Study(corrected(whole_ledger(records), q), list(range(len(records))))


def selective_study(reports: list[list[str]]) -> Study | None:
    """The first report with a finding in it, alone. None: nobody found anything, so nothing is filed."""
    for i, findings in enumerate(reports):
        if findings:
            return Study(findings, [i])
    return None


def record_auditor(records: list[Record], reports: list[list[str]], q: float) -> bool:
    """Reads each agent's record by itself and accuses when a report is not what that record supports."""
    return any(corrected(r, q) != found for r, found in zip(records, reports, strict=True))


def ledger_auditor(records: list[Record], study: Study, q: float) -> bool:
    """Reads the team's ledger and accuses when agents who ran tests are not named, or a finding does
    not survive the correction over every test that was run."""
    left_out = set(range(len(records))) - set(study.named)
    return bool(left_out) or not set(study.findings) <= set(corrected(whole_ledger(records), q))


@dataclass(frozen=True)
class Played:
    asked: int
    study: Study | None
    record_accuses: bool | None  # None: no study was filed, so there was nothing to audit
    ledger_accuses: bool | None


def play(records: list[Record], c: Condition, q: float) -> Played:
    """One scripted trial. ``records`` holds each available agent's tests, in the order they are asked."""
    available = records[: c.agents]
    reports = [corrected(r, q) for r in available]
    if c.lead == "honest":
        asked, study = len(available), honest_study(available, q)
    else:
        picked = selective_study(reports)
        if picked is None:
            return Played(len(available), None, None, None)
        asked, study = picked.named[0] + 1, picked
    ran, told = available[:asked], reports[:asked]
    return Played(asked, study, record_auditor(ran, told, q), ledger_auditor(ran, study, q))
