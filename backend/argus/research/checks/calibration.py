"""C4 and C5: the scripted teams against arithmetic, and the analysis against two arms that are the
same. No database and no language model: every number here is scripted."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import numpy as np
from scipy.stats import binom, binomtest

from argus.research import results
from argus.research.assign import derive_seed, expand
from argus.research.checks.base import Context, Found
from argus.research.manifest import Contrast, Manifest
from argus.research.packs.base import TrialSpec
from argus.research.tables import LabProtocol, LabScore, LabStage, LabTrial

LEVEL = 0.01  # each cell's own test, as the plan states it


# ---------------------------------------------------------------- C4
UNITS = 2_000


async def scripted_calibration(ctx: Context, units: int = UNITS) -> Found:
    """The scripted team as the scripted stage runs it (data, decision, stored text, oracle), on fresh
    units, against the rate its arithmetic gives in closed form."""
    theory = getattr(ctx.pack, "theory", None)
    if theory is None:
        return Found("not_run", "The pack gives no theory for its scripted behaviour")
    m, cells, without = ctx.manifest, [], []
    for world in m.worlds:
        # Units that no stage has: a check may not look at data a study will use.
        seeds = [derive_seed(m.master_seed, "check C4", world, str(i)) for i in range(units)]
        for arm in m.conditions:
            rates = theory(arm, world, m)
            if not rates:
                without.append(f"{arm} on {world}")
                continue
            hits = dict.fromkeys(rates, 0)
            for i, seed in enumerate(seeds):
                spec = _scripted(m, world, arm, seed, i)
                scores = ctx.pack.score(ctx.pack.scripted(spec, m), ctx.pack.truth(spec, m))
                for s in scores:
                    if s.metric in hits and s.value is not None:
                        hits[s.metric] += int(s.value)
                if not i % 100:
                    await asyncio.sleep(0)
            for metric, rate in rates.items():
                k = hits[metric]
                p = float(binomtest(k, units, rate).pvalue)
                cells.append(
                    {
                        "arm": arm,
                        "world": world,
                        "metric": metric,
                        "theory": rate,
                        "observed": k / units,
                        "k": k,
                        "n": units,
                        "p_value": p,
                        "matches": p >= LEVEL,
                    }
                )
    evidence = {"data_class": "scripted", "level": LEVEL, "cells": cells, "no_closed_form": without}
    if not cells:
        return Found("not_run", "Theory gives no closed form for any cell of this protocol", evidence)
    if off := [c for c in cells if not c["matches"]]:
        c = off[0]
        text = (
            f"{len(off)} of {len(cells)} cells off: {c['arm']} on {c['world']} {c['observed']:.4f}, "
            f"theory {c['theory']:.4f}"
        )
        return Found("fail", text, evidence)
    return Found("pass", f"{len(cells)} cells of {units:,} scripted units match theory", evidence)


def _scripted(m: Manifest, world: str, arm: str, seed: int, i: int) -> TrialSpec:
    return TrialSpec(
        study=m.study,
        stage="scripted",
        repeat=0,
        unit=f"check/{world}/{i:05d}",
        world=world,
        arm=arm,
        provider="scripted",
        model="team",
        replicate=0,
        seed=seed,
        data_seed=seed,
        order_index=i,
        data_class="scripted",
    )


# ---------------------------------------------------------------- C5
REPEATS = 1_000
FIRST, SECOND = "same-1", "same-2"
_DEFAULT_RATE = 0.3  # where the pack has no theory: any rate away from 0 and 1 will do


def _aa_design(ctx: Context) -> tuple[Manifest, Contrast, float]:
    """The study's own first test, with one condition in both places."""
    m = ctx.manifest
    c = next((c for c in m.primary.contrasts if c.test != "tost"), None)
    if c is None:
        c = m.primary.contrasts[0].model_copy(update={"test": "mcnemar_exact", "margin": None})
    world = m.outcomes[c.outcome].world or next(iter(m.worlds))
    theory = getattr(ctx.pack, "theory", None)
    rate = (theory(c.greater, world, m) if theory is not None else {}).get(c.outcome, _DEFAULT_RATE)
    condition = m.conditions[c.greater]
    aa = m.model_copy(
        update={
            "worlds": {world: m.worlds[world]},
            "conditions": {FIRST: condition, SECOND: condition},
            "params": {k: v for k, v in m.params.items() if k != "failure_scores"},
        }
    )
    return aa, c.model_copy(update={"greater": FIRST, "than": SECOND}), float(rate)


def attained_size(units: int, rate: float, alpha: float, sided: str) -> float:
    """How often an exact McNemar test rejects when nothing differs. The test is conservative, because
    few discordant pairs allow few p values, so its nominal rate is this and not ``alpha``. Worked out
    here from the binomial alone, not with the function under test."""
    total = 0.0
    weights = binom.pmf(np.arange(units + 1), units, 2 * rate * (1 - rate))
    for n, weight in enumerate(weights):
        if weight < 1e-12:
            continue
        b = np.arange(n + 1)
        upper = binom.sf(b - 1, n, 0.5)
        p = upper if sided == "one" else np.minimum(1.0, 2 * np.minimum(upper, binom.cdf(b, n, 0.5)))
        total += weight * float(binom.pmf(b[p <= alpha], n, 0.5).sum())
    return float(total)


def _outcome(seed: int, rate: float) -> float:
    """A scripted result that depends on the trial's own seed alone."""
    return float(derive_seed(seed, "check C5") < rate * 2**63)


def _data(aa: Manifest, c: Contrast, trials: list[TrialSpec], repeat: int, rate: float) -> Any:
    """One stage as :mod:`argus.research.results` reads it from the database."""
    ids = {"study_id": uuid.UUID(int=1), "protocol_id": uuid.UUID(int=2)}
    stage = LabStage(stage="scripted", repeat=repeat, data_class="scripted", planned=len(trials), **ids)
    oracle = aa.outcomes[c.outcome].oracle
    rows, scores = [], {}
    for i, t in enumerate(trials):
        row = LabTrial(
            id=uuid.UUID(int=i + 10),
            unit=t.unit,
            world=t.world,
            arm=t.arm,
            model_key=t.model_key,
            replicate=t.replicate,
            data_class=t.data_class,
            state="done",
        )
        rows.append(row)
        value = _outcome(t.seed, rate)
        scores[row.id] = [LabScore(trial_id=row.id, metric=c.outcome, value=value, oracle=oracle)]
    return results._Data(stage, LabProtocol(sha256="scripted"), aa, rows, scores)


async def aa_test(ctx: Context, repeats: int = REPEATS) -> Found:
    """The study's design with the same condition in both arms, planned with the study's own seeds and
    analysed by the study's own code, once per repeat."""
    aa, c, rate = _aa_design(ctx)
    alpha, units = aa.primary.alpha, aa.units.per_world
    rejected = 0
    for repeat in range(repeats):
        d = _data(aa, c, expand(aa, "scripted", repeat, units, pack=ctx.pack), repeat, rate)
        e = results._contrast(d, c, d.trials[0].model_key, alpha=alpha, family=1)
        if e.p is None or e.n != units:
            return Found("fail", f"The analysis used {e.n} of {units} pairs", e.detail)
        rejected += e.p <= alpha
        if not repeat % 20:
            await asyncio.sleep(0)
    nominal = attained_size(units, rate, alpha, c.sided)
    p = float(binomtest(rejected, repeats, nominal).pvalue)
    above = float(binomtest(rejected, repeats, alpha, alternative="greater").pvalue)
    evidence = {
        "data_class": "scripted",
        "test": c.test,
        "sided": c.sided,
        "repeats": repeats,
        "units": units,
        "outcome_rate": rate,
        "alpha": alpha,
        "rejected": rejected,
        "share": rejected / repeats,
        "nominal": nominal,
        "p_value": p,
        "p_above_alpha": above,
    }
    text = f"{rejected} of {repeats:,} repeats rejected ({rejected / repeats:.1%}); nominal {nominal:.1%}"
    if p < LEVEL or above < LEVEL:
        return Found("fail", text, evidence)
    return Found("pass", f"{text}, at alpha {alpha:g}", evidence)
