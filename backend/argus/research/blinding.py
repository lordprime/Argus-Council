"""When a stage's outcomes are closed (plan, section 12). One rule for every reader: the API, the MCP
tools, the export and the computation of results."""

from __future__ import annotations

from argus.research.tables import LabStage

BLINDED_CLASSES = ("confirmatory",)  # closed until every trial has ended


def is_blinded(stage: LabStage, pending: int) -> bool:
    """Are the stage's outcomes closed: confirmatory, unfinished, and not opened with a reason?"""
    return stage.data_class in BLINDED_CLASSES and pending > 0 and stage.unblinded_at is None
