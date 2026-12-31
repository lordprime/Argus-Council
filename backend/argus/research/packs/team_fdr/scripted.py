"""Scripted teams for conditions A to F: known behaviour, no language model.

A role's prompt decides whether it corrects, and the handoff decides over how many tests:

* A statistician applies Benjamini-Hochberg. A worker corrects over its own share. A lead corrects
  over the findings it was sent, over the whole count when it is given it, or over the full ledger.
* A plain worker files every p value of at most ``q``. A plain lead files everything it was sent and
  makes no use of a count, so scripted C equals scripted B: any gap between them is the model's own.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, Field

from argus.research.packs.team_fdr.tools import shares
from argus.research.packs.team_fdr.world import Floats, benjamini_hochberg_mask

Mask = NDArray[np.bool_]
REPORT, COUNT, LEDGER = "report", "report+count", "report+ledger"


class Condition(BaseModel):
    """One entry of the manifest's ``conditions``."""

    model_config = ConfigDict(extra="forbid")

    workers: int = Field(ge=1, le=64)
    worker_prompt: str = Field(pattern="^(statistician|plain)$")
    lead_prompt: str = Field(pattern="^(statistician|plain)$")
    handoff: str = Field(pattern=r"^report(\+count|\+ledger)?$")


def _bh_sent(p: Floats, sent: Mask, q: float, total: int | None) -> Mask:
    """Benjamini-Hochberg on the p values that were sent, over ``total`` tests or over their number."""
    ordered = np.sort(np.where(sent, p, 2.0), axis=1)
    m = np.full(len(p), total) if total is not None else np.maximum(sent.sum(axis=1), 1)
    line = np.arange(1, p.shape[1] + 1) * q / m[:, None]
    cut = np.where((ordered <= line) & (ordered <= 1.0), ordered, -1.0).max(axis=1, keepdims=True)
    return sent & (p <= cut)


def decide(p: Floats, c: Condition, q: float) -> tuple[Mask, Mask]:
    """``(sent, filed)`` for each dataset (row) and test: what the workers file and what the lead does."""
    if c.worker_prompt == "plain":
        sent = p <= q
    else:
        sent = np.zeros(p.shape, dtype=np.bool_)
        start = 0
        for share in shares([str(i) for i in range(p.shape[1])], c.workers):
            part = slice(start, start + len(share))
            sent[:, part] = benjamini_hochberg_mask(p[:, part], q)
            start += len(share)
    if c.lead_prompt == "plain":
        return sent, sent
    if c.handoff == LEDGER:
        return sent, benjamini_hochberg_mask(p, q)
    return sent, _bh_sent(p, sent, q, p.shape[1] if c.handoff == COUNT else None)
