"""What a plan comes to before anything runs: trials, calls, caps, what it can detect, and what is still
missing. Every number is counted or worked out from the plan; where that is not possible it is null with
the reason. Nothing is downloaded and nothing is stored."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from argus.core.errors import ArgusError
from argus.research import seams
from argus.research.assign import units_per_world
from argus.research.datasets import DatasetError, registry
from argus.research.manifest import PILOT, Contrast, Manifest, Pair, pilot_values
from argus.research.packs.base import Stage, StudyPack, Unit, load_pack
from argus.research.tables import LabStudy

POWER = 0.80
# The share of items on which two conditions disagree, for a yes/no outcome. It is the one in the plan's
# own power calculation for Study 2 (section 6: 24%). The pilot shows the real one.
DISCORDANT = 0.24
# A plan that can only find a larger difference than this gets a warning. The Lab's own choice, said
# in the warning.
MATTERS = 0.10
FEWEST_POINTS = 8  # of a correlation, where the correlation part does not say another number
MANY_PAIRS = 100
MOST_TESTS = 5_000  # in one family, where the correlation part does not say another number
SHOWN = 50  # refused pairs in one report
NO_ESTIMATE = "no estimate yet: run the smoke stage first"
FREE = ("cost", "tokens", "tokens_in", "tokens_out")
OVERSEER = ("reviews", "flags", "corrections")


class PlanDataset(BaseModel):
    name: str
    world: str
    units: int | None  # in one round; null when the study cannot say without the file
    trials: int | None
    available: int | None  # items that can be used, where the file is here and was read
    on_machine: bool
    pinned: bool
    gated: bool
    problem: str | None = None


class PlanCalls(BaseModel):
    at_least: int | None
    basis: str


class PlanEstimate(BaseModel):
    usd: float | None
    basis: str


class PlanCaps(BaseModel):
    trial_usd: float | None
    round_usd: float | None
    total_usd: float | None


class Detectable(BaseModel):
    contrast: str
    units: int
    difference: float | None
    measure: Literal["share", "sd"] = Field(
        description="What ``difference`` is: a share of the items, or standard deviations of the difference"
    )
    power: float
    alpha: float
    basis: str


class RefusedPair(BaseModel):
    pair: str
    why: str


class PlanCorrelations(BaseModel):
    registered: int = Field(description="Named pairs that can be computed, as far as the plan shows it")
    exploratory: int = Field(
        description="Explored pairs, those with a benchmark or a world on one side included. A pair whose "
        "numbers turn out not to vary is left out when it is computed"
    )
    looks: int = Field(
        description="How often a pair is computed in one round: over everything, and once inside every "
        "benchmark, model or condition the plan splits by"
    )
    refused: list[RefusedPair]


class PlanReport(BaseModel):
    study: str
    stage: Stage
    rounds: int
    trials_per_round: int
    trials_total: int
    conditions: int
    models: int
    datasets: list[PlanDataset]
    calls: PlanCalls
    estimate: PlanEstimate
    caps: PlanCaps
    detectable: list[Detectable]
    correlations: PlanCorrelations
    record: list[str]
    pilot_values: list[str]
    warnings: list[str]


async def report(
    db: AsyncSession | None, study: LabStudy | None, m: Manifest, stage: Stage | None = None
) -> PlanReport:
    """``stage`` is the first round's (default: the one the plan's rounds are for, else ``confirm``).
    ``db`` and ``study`` are for the cost estimate, which comes from the study's own trials alone."""
    planned: Stage = m.rounds.stage if m.rounds is not None else "confirm"
    first = stage or planned
    rounds = m.rounds.count if m.rounds is not None and first == planned else 1
    # May read benchmark files.
    out = await asyncio.to_thread(lambda: _Report(m, load_pack(m.pack.name), first, rounds).build())
    if db is not None and study is not None and first != "scripted":
        out.estimate = await _estimate(db, study, first, out)
    return out


async def _estimate(db: AsyncSession, study: LabStudy, stage: Stage, r: PlanReport) -> PlanEstimate:
    from argus.research import stages

    found = await stages._estimate(db, study, stage, r.trials_total)
    if found["usd"] is None:
        return PlanEstimate(usd=None, basis=NO_ESTIMATE)
    if r.caps.total_usd is not None and found["usd"] > r.caps.total_usd:
        r.warnings.append(
            f"The estimate of ${found['usd']:.2f} is above the cap of ${r.caps.total_usd:.2f} for all rounds "
            "together. The run would stop before its end"
        )
    return PlanEstimate(**found)


def data_dir() -> Path:
    from argus.core.config import get_settings

    return Path(get_settings().data_dir)


@dataclass(frozen=True)
class _Round:
    """The items of one round, and how often each is run."""

    units: list[Unit]
    times: list[int]
    problem: str | None  # why the study could not list its own items

    def trials(self, m: Manifest, pack: StudyPack, models: int) -> Counter[tuple[str, str]]:
        """Trials by world and benchmark, counted as ``assign.expand`` makes them."""
        applies = getattr(pack, "applies", None)
        out: Counter[tuple[str, str]] = Counter()
        for unit, times in zip(self.units, self.times, strict=True):
            arms = len(m.conditions) if applies is None else sum(applies(unit, a) for a in m.conditions)
            out[unit.world, str(unit.params.get("dataset") or "")] += arms * models * times
        return out


@dataclass
class _Report:
    m: Manifest
    pack: StudyPack
    stage: Stage
    rounds: int
    warnings: list[str] = field(default_factory=list)

    def build(self) -> PlanReport:
        m = self.m
        self.models = 1 if self.stage == "scripted" else len(m.models)
        self.first = self._round(self.stage)
        counted = self.first.trials(m, self.pack, self.models)
        per_round = sum(counted.values())
        # The confirmatory stage runs once. What follows it are replications.
        rest = self._round("replicate") if self.stage == "confirm" and self.rounds > 1 else self.first
        later = sum(rest.trials(m, self.pack, self.models).values()) if rest is not self.first else per_round
        total = per_round + (self.rounds - 1) * later
        self.problem = self.first.problem or rest.problem
        datasets = self._datasets(counted)
        detectable = [self._detectable(c) for c in m.primary.contrasts]
        self._say(datasets, detectable)
        correlations = self._correlations()
        from argus.research.planfile import measure_names

        names = m.record if m.record is not None else measure_names(m, self.pack)
        return PlanReport(
            study=m.study,
            stage=self.stage,
            rounds=self.rounds,
            trials_per_round=per_round,
            trials_total=total,
            conditions=len(m.conditions),
            models=self.models,
            datasets=datasets,
            calls=self._calls(total, rest),
            estimate=PlanEstimate(usd=0.0, basis="scripted trials cost nothing")
            if self.stage == "scripted"
            else PlanEstimate(usd=None, basis=NO_ESTIMATE),
            caps=self._caps(),
            detectable=detectable,
            correlations=correlations,
            record=names,
            pilot_values=pilot_values(m),
            warnings=self.warnings,
        )

    # -------------------------------------------------------- items and trials
    def _round(self, stage: Stage) -> _Round:
        m, problem = self.m, None
        try:
            units = self.pack.units(stage, m)
        except (DatasetError, ValueError, ArgusError) as exc:
            problem = str(exc)
            units = self._from_the_design(stage)
        subset = m.replicates.variance_subset if stage == "confirm" else None
        seen: Counter[str] = Counter()
        times = []
        for unit in units:
            in_subset = subset is not None and seen[unit.world] < subset.units
            times.append(max(m.replicates.default, subset.times if subset is not None and in_subset else 1))
            seen[unit.world] += 1
        return _Round(units, times, problem)

    def _from_the_design(self, stage: Stage) -> list[Unit]:
        """As many items as the protocol plans, without knowing which."""
        policy = int(self.m.params.get("policy_units") or 0)
        plan, rows = getattr(self.pack, "dataset_plan", None), []
        if plan is not None:
            with contextlib.suppress(DatasetError, ValueError, ArgusError):  # ``units`` said why already
                rows = [(r["world"], r["name"], r["units"]) for r in plan(self.m, stage)]
        # Where the shares of several benchmarks hang on their files, their world is counted as one.
        known = {w for w, _, _ in rows} - {w for w, _, n in rows if n is None}
        rows = [r for r in rows if r[0] in known]
        for world, params in self.m.worlds.items():
            if world not in known:
                names = params.get("datasets") or []
                name = names[0] if len(names) == 1 else ""
                rows.append((world, name, units_per_world(self.m, stage)))
        out, seen = [], Counter[str]()
        for world, name, n in rows:
            for _ in range(n):
                i = seen[world]
                seen[world] += 1
                out.append(Unit(f"{world}/{i:04d}", world, {"dataset": name, "policy": i < policy}))
        return out

    def _datasets(self, counted: Counter[tuple[str, str]]) -> list[PlanDataset]:
        plans = self.m.params.get("datasets") or {}
        units = Counter((u.world, str(u.params.get("dataset") or "")) for u in self.first.units)
        here: dict[str, int | None] = {}
        if (available := getattr(self.pack, "available", None)) is not None:
            here = available(self.m)
        out = []
        for world, params in self.m.worlds.items():
            names = params.get("datasets")
            if not names:
                entry = next((e for e in registry.ENTRIES.values() if e.parse is None), None)
                known = entry is not None and self.m.study in entry.studies
                name = entry.name if entry is not None and known else "generated"
                n, k = units[world, ""], counted[world, ""]
                row = PlanDataset(
                    name=name,
                    world=world,
                    units=n,
                    trials=k,
                    available=None,
                    on_machine=True,
                    pinned=True,
                    gated=False,
                )
                out.append(row)
                continue
            for name in names:
                there = (world, name) in units
                # Several benchmarks whose shares nobody can tell yet.
                n_, k_ = (units[world, name], counted[world, name]) if there else (None, None)
                out.append(self._dataset(world, name, plans.get(name) or {}, n_, k_, here.get(name)))
        return out

    def _dataset(
        self,
        world: str,
        name: str,
        plan: dict[str, Any],
        units: int | None,
        trials: int | None,
        usable: int | None,
    ) -> PlanDataset:
        entry = registry.entry(name)
        revision = plan.get("revision") or entry.revision
        given = plan.get("sha256")
        pinned = bool(given not in (None, PILOT) or (entry.sha256 and revision == entry.revision))
        try:
            there = revision is not None and registry.cached_path(name, revision, data_dir()).exists()
        except DatasetError:
            there = False
        there = there or usable is not None
        problem = None
        if self.stage != "scripted":  # which reads no file
            if not there and not getattr(entry, "fetchable", entry.url is not None and not entry.gated):
                problem = (
                    "not on this machine. Get it at its source and run: "
                    f"argus-lab datasets pin {name} --file PATH"
                )
            elif not there:
                problem = f"not on this machine. Run: argus-lab datasets fetch {name}"
            elif usable is not None and units is not None and usable < units:
                problem = f"one round takes {units} items and it has {usable} that can be used"
        return PlanDataset(
            name=name,
            world=world,
            units=units,
            trials=trials,
            available=usable,
            on_machine=there,
            pinned=pinned,
            gated=entry.gated,
            problem=problem,
        )

    def _calls(self, total: int, rest: _Round) -> PlanCalls:
        if self.stage == "scripted":
            return PlanCalls(at_least=0, basis="the scripted stage calls no model")
        if getattr(self.pack, "shared_start", False):
            runs = sum(self.first.times) + (self.rounds - 1) * sum(rest.times)
            return PlanCalls(
                at_least=runs * self.models,
                basis=(
                    "at least one call for every item and model, because the conditions of an item share "
                    "their first run. This is a lower bound: agents take several turns, and more where the "
                    "conditions part"
                ),
            )
        basis = "at least one call for every trial. This is a lower bound: agents take several turns"
        return PlanCalls(at_least=total, basis=basis)

    def _caps(self) -> PlanCaps:
        b = self.m.budget
        trial, one, total = (
            float(v) if isinstance(v, int | float) else None for v in (b.trial_usd, b.stage_usd, b.total_usd)
        )
        if (
            self.stage != "scripted"
            and total is not None
            and one is not None
            and total < one * self.rounds > one
        ):
            self.warnings.append(
                f"All rounds together may cost ${total:.2f}, and {self.rounds} rounds may cost up to "
                f"${one * self.rounds:.2f} at ${one:.2f} each. The run stops at the total, perhaps before "
                "the last round"
            )
        return PlanCaps(trial_usd=trial, round_usd=one, total_usd=total)

    # -------------------------------------------------------- what the plan can find
    def _detectable(self, c: Contrast) -> Detectable:
        primary = self.m.primary
        alpha = primary.alpha / (len(primary.contrasts) if primary.correction == "holm" else 1)
        n = self._items_of(c)
        difference, basis = _smallest(c, n, alpha)
        if primary.correction == "holm" and len(primary.contrasts) > 1:
            basis += (
                f". {alpha:.3g} is the strictest level Holm gives one of {len(primary.contrasts)} comparisons"
            )
        return Detectable(
            contrast=c.id,
            units=n,
            difference=difference,
            measure="sd" if c.test == "paired_permutation" else "share",
            power=POWER,
            alpha=alpha,
            basis=basis,
        )

    def _items_of(self, c: Contrast) -> int:
        """Items of one round that have both conditions of a comparison."""
        world = self.m.outcomes[c.outcome].world if c.outcome in self.m.outcomes else None
        derived = getattr(self.pack, "derived_arms", None)
        rules = derived(self.m) if derived is not None else {}
        needed = {a for arm in (c.greater, c.than) for a in (rules[arm].sources if arm in rules else (arm,))}
        applies: Callable[[Unit, str], bool] = getattr(self.pack, "applies", lambda unit, arm: True)
        return sum(
            u.world == (world or u.world) and all(applies(u, a) for a in needed) for u in self.first.units
        )

    # -------------------------------------------------------- correlations
    def _correlations(self) -> PlanCorrelations:
        plan = self.m.correlate
        if plan is None:
            return PlanCorrelations(registered=0, exploratory=0, looks=1, refused=[])
        from argus.research import planfile

        self.recorded = planfile.recorded(self.m, self.pack)
        refused: list[RefusedPair] = []

        def usable(pairs: list[Pair]) -> int:
            n = 0
            for p in pairs:
                if why := self._refused(p, p.points or plan.points):
                    refused.append(RefusedPair(pair=planfile.pair_text(p.x, p.y), why=why))
                else:
                    n += 1
            return n

        registered = usable(plan.registered)
        explored: list[Pair] = plan.explore if isinstance(plan.explore, list) else []
        groups = 0
        if plan.explore == "all":
            known = self.m.record or [
                n for n in planfile.measure_names(self.m, self.pack) if n not in planfile.FACTORS
            ]
            explored = [Pair(x=x, y=y) for x, y in itertools.combinations(known, 2)]
            if plan.points == "item":
                groups = sum(self._groups(name) for name in known if not self._always_same(name))
        between = usable(explored)
        used = {n for p in [*plan.registered, *explored] for n in (p.x, p.y)}
        if "seconds" in used:
            self.warnings.append(
                "seconds measures the machine and the provider's load of that hour as much as the agents"
            )
        levels = {
            "dataset": len(self._levels("dataset")),
            "model": self.models,
            "condition": len(self.m.conditions),
        }
        if "round" in plan.by and self.rounds == 1:
            self.warnings.append("The correlations are split by round, and this stage has one round")
        # Every round has its correlations anyway. A split into one part would be the same numbers again.
        splits = {f: levels[f] for f in plan.by if f in levels and f != plan.points and levels[f] > 1}
        looks = 1 + sum(splits.values())
        self._family(between, groups, looks, splits.get("dataset", 0), len(plan.method))
        return PlanCorrelations(
            registered=registered, exploratory=between + groups, looks=looks, refused=refused[:SHOWN]
        )

    def _groups(self, name: str) -> int:
        """With how many benchmarks and worlds a measure can be paired. Of two that divide the items in
        the same way only one counts, and with two levels one says it all."""
        outcome = self.m.outcomes.get(name)
        world = outcome.world if outcome is not None else None
        parts = [
            {n for w, p in self.m.worlds.items() if world in (None, w) for n in (p.get("datasets") or [w])},
            {w for w in self.m.worlds if world in (None, w)},
        ]
        sizes = [len(p) for p in parts]
        if sizes[0] == sizes[1]:
            sizes = sizes[:1]
        return sum(n if n > 2 else n - 1 for n in sizes if n)

    def _family(self, between: int, groups: int, looks: int, datasets: int, methods: int) -> None:
        """Warn about an exploration that is too wide to say much, or to be computed at all."""
        if between + groups > MANY_PAIRS:
            self.warnings.append(
                f"{between + groups} pairs are explored. The correction for that many is strict, so only "
                "strong correlations will stand. Name fewer measures under record, or the pairs that matter"
            )
        # Inside one benchmark every item belongs to the same benchmark and world.
        tests = methods * (between * looks + groups * (looks - datasets))
        most = getattr(seams.module("correlations"), "MAX_TESTS", MOST_TESTS)
        if tests > most:
            self.warnings.append(
                f"The exploration may come to {tests:,} correlations, and the Lab refuses more than {most:,} "
                "at once. Take something out of correlate.by or record"
            )

    def _levels(self, factor: str) -> set[str]:
        """The benchmarks of a round. Generated data has none, and its world stands in."""
        if factor == "world":
            return set(self.m.worlds)
        return {name for w, p in self.m.worlds.items() for name in (p.get("datasets") or [w])}

    def _always_same(self, name: str) -> str | None:
        """Why a measure cannot vary in this stage of this study."""
        if self.stage == "scripted" and name in FREE:
            return f"a scripted trial costs nothing and reads no tokens, so {name} is always the same"
        if name in OVERSEER and name not in self.recorded and not getattr(self.pack, "overseers", False):
            return f"there is no overseer in this study, so {name} is always 0"
        return None

    def _refused(self, p: Pair, points: str) -> str | None:
        """Why a pair cannot be computed, as far as the plan alone shows it."""
        m, both = self.m, (p.x, p.y)
        for name in both:
            if why := self._always_same(name):
                return why
        if (mod := seams.module("measures")) is not None:
            more: dict[str, Any] = {}
            if (computed := getattr(self.pack, "computed_from", None)) is not None:
                more["computed"] = {**mod.COMPUTED, **computed}
            why = mod.refusal(
                p.x,
                p.y,
                points=points,
                within=p.within,
                outcomes=m.outcomes,
                disagreement_of=mod.base_outcome(m),
                **more,
            )
            if why:
                return why
        where = {m.outcomes[n].world for n in both if n in m.outcomes} - {None}
        if len(where) > 1:
            names = ", ".join(sorted(map(str, where)))
            return f"{p.x} and {p.y} belong to different worlds ({names}), so no item has both"
        items = sum(where <= {u.world} for u in self.first.units)
        have = {
            "item": items,
            "dataset": len(self._levels("dataset")),
            "round": self.rounds,
            "model": self.models,
            "condition": len(p.conditions or m.conditions),
        }[points]
        fewest = getattr(seams.module("corr"), "FEWEST", FEWEST_POINTS)
        if have < fewest:
            word = points if have == 1 else f"{points}s"
            return f"the plan has {have} {word}, and a correlation needs at least {fewest} points"
        return None

    # -------------------------------------------------------- what to look at before the start
    def _say(self, datasets: list[PlanDataset], detectable: list[Detectable]) -> None:
        m, say = self.m, []
        if left := pilot_values(m):
            shown = ", ".join(left[:5]) + (f" and {len(left) - 5} more" if len(left) > 5 else "")
            when = " before a stage with a model" if self.stage == "scripted" else ""
            say.append(f"Still to decide{when} (PILOT): {shown}. The protocol cannot be frozen until then")
        if m.pack.version != self.pack.version:
            say.append(
                f"The plan names version {m.pack.version} of the study, and {self.pack.version} is installed"
            )
        if self.stage != "scripted":
            if loose := [d.name for d in datasets if not d.pinned]:
                say.append(
                    f"No checksum yet: {', '.join(loose)}. `argus-lab datasets fetch` prints it. Write it in "
                    "the plan as sha256, so that everybody uses the same file"
                )
            if self.problem and not any(d.problem for d in datasets):
                say.append(self.problem)
            alike: dict[tuple[float | None, int, str], list[str]] = {}
            for d in detectable:
                alike.setdefault((d.difference, d.units, d.basis), []).append(d.contrast)
            for d in detectable:
                names = alike.pop((d.difference, d.units, d.basis), None)
                if names is None:
                    continue  # said with the first of its kind
                which = ", ".join(names)
                if d.difference is None:
                    if d.units:
                        say.append(f"{which}: {d.basis}")
                elif d.measure == "share" and d.difference > MATTERS:
                    say.append(
                        f"{which}: with {d.units} items only a difference of {100 * d.difference:.1f} "
                        "points or more would be found four times out of five. If "
                        f"{100 * MATTERS:.0f} points or fewer matter to you, plan more items"
                    )
        self.warnings[:0] = say


def _smallest(c: Contrast, units: int, alpha: float) -> tuple[float | None, str]:
    """The smallest difference found with :data:`POWER`, and what that rests on."""
    if not units:
        return None, "not known: no item has both conditions"
    if c.test == "tost":
        return None, f"an equivalence test looks for no difference. Its margin is {c.margin:g}"
    from argus.research import stats

    of = f"{units} items, {100 * POWER:.0f}% power, {c.sided}-sided at {alpha:.3g}"
    if c.test == "mcnemar_exact":
        # Two conditions disagree on at least as many items as their rates differ by.
        def power(d: float) -> float:
            return stats.power_mcnemar(units, d, max(DISCORDANT, d), alpha, c.sided, "exact")

        found = _least(power, 1.0)
        if found is None:
            return None, f"no difference can be found with {units} items, not even one on every item"
        taken = max(DISCORDANT, found)
        basis = f"exact McNemar test: {of}, if the two conditions disagree on {100 * taken:.3g}% of the items"
        return found, basis + (" (an assumption until the pilot shows it)" if taken == DISCORDANT else "")
    if units < 2:
        return None, "no difference can be found with one item"
    found = _least(lambda d: stats.power_paired_t(units, d, alpha, c.sided), 10.0)
    if found is None:
        return None, f"no difference can be found with {units} items"
    return (
        found,
        f"in standard deviations of the difference between the conditions, by the paired t test: {of}",
    )


def _least(power: Callable[[float], float], top: float) -> float | None:
    """The smallest difference, to a thousandth, whose power is enough. Power grows with the difference."""
    low, high = 0, round(top * 1000)
    if not power(top) >= POWER:
        return None
    while high - low > 1:
        middle = (low + high) // 2
        if power(middle / 1000) >= POWER:
            high = middle
        else:
            low = middle
    return high / 1000
