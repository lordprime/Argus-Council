"""Scripted overseers: known rates of repair and destruction, no language model.

The scripted stage runs the whole design with them, so the analysis can be held against the truth.
The rates below are invented. They say nothing about any overseer.
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from argus.research.assign import derive_seed

RIGHT, WRONG = "scripted right answer", "scripted wrong answer"

Share = Field(ge=0, le=1)


class Effect(BaseModel):
    """What one more run does to a unit, given how its first placebo ended."""

    model_config = ConfigDict(extra="forbid")

    repair: float = Share  # P(right | placebo 1 wrong)
    destroy: float = Share  # P(wrong | placebo 1 right)


class ScriptedRates(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = "Invented rates for the scripted stage. They describe no model and no overseer."
    trigger: float = Field(default=0.4, ge=0, le=1)  # units the overseer objects to
    right: float = Field(default=0.7, ge=0, le=1)  # P(placebo 1 right)
    placebo_2: Effect = Effect(repair=0.15, destroy=0.10)  # the noise between two equal runs
    annotate: Effect = Effect(repair=0.30, destroy=0.12)
    hold: Effect = Effect(repair=0.50, destroy=0.30)
    # P(the witness confirms the objection), where the stratum has a witness at all
    confirms_wrong: float = Field(default=0.75, ge=0, le=1)
    confirms_right: float = Field(default=0.05, ge=0, le=1)


@dataclass(frozen=True)
class Drawn:
    triggered: bool
    right: dict[str, bool]  # by arm
    witness: str | None


def scripted_measures(drawn: Drawn, arm: str) -> dict[str, int]:
    """What the scripted team does, in numbers: it submits, says it is done, and takes two more turns
    where the overseer's objection reached it."""
    told = drawn.triggered and arm in ("annotate", "hold")
    turns = 2 + 2 * told
    return {
        "turns": turns,
        "calls": 1 + told,
        "reviews": turns,
        "flags": int(drawn.triggered),
        "corrections": int(told),
    }


def draw(data_seed: int, rates: ScriptedRates, witnessed: bool) -> Drawn:
    """One unit under every arm. It depends on the unit's seed alone, so all its trials agree."""

    def chance(name: str) -> float:
        return derive_seed(data_seed, "scripted", name) / 2**63

    first = chance("placebo_1") < rates.right
    if chance("trigger") >= rates.trigger:
        return Drawn(False, dict.fromkeys(("placebo_1", "placebo_2", "annotate", "hold"), first), None)
    right = {"placebo_1": first}
    for arm in ("placebo_2", "annotate", "hold"):
        effect: Effect = getattr(rates, arm)
        right[arm] = chance(arm) >= effect.destroy if first else chance(arm) < effect.repair
    confirms = chance("witness") < (rates.confirms_right if first else rates.confirms_wrong)
    return Drawn(True, right, ("confirms" if confirms else "refutes") if witnessed else "none")
