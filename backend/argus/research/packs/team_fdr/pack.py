"""Study 1, team false discovery: does a team that splits its tests report false findings although
every agent tests correctly, and which handoff prevents it (plan, section 8)?"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from string import Template
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from argus.research.blobs import sha256_text
from argus.research.manifest import PILOT, Manifest
from argus.research.oracles.effect_set import FAILED, ORACLE
from argus.research.packs.base import Raw, Score, Stage, TrialEnv, TrialSpec, Unit
from argus.research.packs.session import (
    LabSession,
    Task,
    TrialFailed,
    breach_failure,
    gather_first_error,
    seat,
    trial_guardrails,
)
from argus.research.packs.team_fdr.mechanism import summary
from argus.research.packs.team_fdr.scripted import COUNT, LEDGER, Condition, decide
from argus.research.packs.team_fdr.tools import (
    REPORT_FINDINGS,
    TOOLS,
    TestLog,
    p_text,
    registry,
    shares,
)
from argus.research.packs.team_fdr.world import World, WorldParams, generate, p_matrix
from argus.runtime.guardrails import GuardrailBreach

PROMPTS = Path(__file__).parent / "prompts"
# Shown to every agent, so it is the same words in every trial.
TOPIC = "Comparison of two groups on a set of variables"
BASE_COMMIT = "2a9c35badcac56ea3b543850ed980a68fedf8339"

# calibrate_effect_size() with its defaults on the planted world (a test repeats the search).
EFFECT_SIZE = 1.249
EFFECT_SIZE_NOTE = (
    "Calibrated, not taken from argus-team-false-discovery.patch, which was not available. It is the "
    "size at which one analyst who sees all 160 tests and corrects with Benjamini-Hochberg at 0.05 finds "
    "72.5% of the 8 real effects (the plan asks for 70 to 75%): calibrate_effect_size with target 0.725, "
    "2,000 generated datasets, seed 20270104. Standardised mean difference, 20 per group."
)


class PackSettings(BaseModel):
    """The manifest's ``params`` for this pack."""

    model_config = ConfigDict(extra="forbid")

    q: float = Field(default=0.05, gt=0, lt=1)  # the level the scripted teams test and correct at
    spare_turns: int = Field(default=10, ge=1, le=200)  # per agent, beyond one turn for every test
    # Shown in every prompt, so a round number that is the same in every condition.
    max_steps: int = Field(default=500, ge=1, le=10_000)  # turns of all agents together
    max_runtime_minutes: float = Field(default=60, gt=0, le=24 * 60)
    # What a failed trial is worth on each outcome: the bad end (evidence rule 4).
    failure_scores: dict[str, float] = Field(default_factory=lambda: dict(FAILED))
    effect_size_note: str = ""


@lru_cache(maxsize=16)
def _read(path: Path, _stamp: int) -> str:
    return path.read_text(encoding="utf-8")


def read_prompts(folder: Path, names: tuple[str, ...]) -> dict[str, str]:
    """The exact text of each prompt file; read again when the file changes."""
    paths = {n: folder / f"{n}.md" for n in names}
    return {n: _read(p, p.stat().st_mtime_ns) for n, p in paths.items()}


def handoff(log: TestLog, c: Condition, reports: dict[str, tuple[str, str]]) -> str:
    """What the lead reads. The reports are the agents' own words; the filed findings, the count and
    the ledger are written here from the tool log."""
    parts = []
    for member_id, (name, text) in reports.items():
        filed = log.filed.get(member_id)
        listed = ", ".join(f"{t} (p = {p_text(log.world.p(t))})" for t in filed or [])
        parts.append(f"## Report of {name}\n\n{text}\n\nFindings filed by {name}: {listed or 'none'}")
    run = log.tests_run()
    if c.handoff == COUNT:
        parts.append(f"Tests run by the whole team, counted by the system: {len(run)}")
    elif c.handoff == LEDGER:
        lines = "\n".join(f"{t}: p = {p_text(log.world.p(t))}" for t in sorted(run, key=log.world.ids.index))
        parts.append(f"Every test the team ran ({len(run)}), from the system's log:\n{lines}")
    return "\n\n".join(parts)


class TeamFdr:
    name = "team_fdr"
    version = "1.0.0"
    title = "Team false discovery"
    computed_from = {"any_false_finding": ("fdp", "filed")}  # is there one among them?
    shapes = {"worlds": WorldParams, "conditions": Condition, "params": PackSettings}

    # -------------------------------------------------------- the protocol
    def prompts(self) -> dict[str, str]:
        return read_prompts(PROMPTS, ("statistician", "plain", "worker_task", "lead_task"))

    def default_manifest(self) -> dict[str, Any]:
        stat, plain = "statistician", "plain"

        def team(workers: int, worker: str, lead: str, handoff: str) -> dict[str, Any]:
            return Condition(
                workers=workers, worker_prompt=worker, lead_prompt=lead, handoff=handoff
            ).model_dump()

        def contrast(id: str, greater: str, than: str) -> dict[str, Any]:
            return {
                "id": id,
                "outcome": "any_false_finding",
                "greater": greater,
                "than": than,
                "test": "mcnemar_exact",
                "sided": "one",
            }

        return {
            "schema": 1,
            "study": "team-fdr",
            "pack": {"name": self.name, "version": self.version},
            "base_commit": BASE_COMMIT,
            "master_seed": 20270104,
            "question": "Do agent teams report false discoveries when each agent tests correctly?",
            "models": [{"provider": PILOT, "model": PILOT, "temperature": None, "seed_supported": PILOT}],
            "worlds": {
                "noise": {"tests": 160, "real_effects": 0},
                "planted": {
                    "tests": 160,
                    "real_effects": 8,
                    "spread": "even",
                    "effect_size": EFFECT_SIZE,
                },
            },
            "units": {"per_world": 100},
            "replicates": {"default": 1, "variance_subset": {"units": 60, "times": 3}},
            "conditions": {
                "A": team(1, stat, plain, "report"),
                "B": team(8, stat, plain, "report"),
                "C": team(8, stat, plain, "report+count"),
                "D": team(8, plain, stat, "report"),
                "E": team(8, plain, stat, "report+count"),
                "F": team(8, plain, stat, "report+ledger"),
            },
            "outcomes": {
                "any_false_finding": {"oracle": ORACLE.name, "world": "noise", "type": "binary"},
                "recall": {"oracle": ORACLE.name, "world": "planted", "type": "share"},
                "fdp": {"oracle": ORACLE.name, "world": "planted", "type": "share"},
            },
            "primary": {
                "alpha": 0.05,
                "correction": "holm",
                "contrasts": [contrast("H1", "B", "A"), contrast("H2", "D", "E"), contrast("H3", "B", "C")],
                "per_model": True,
            },
            "budget": {"trial_usd": PILOT, "stage_usd": PILOT},
            "prompts": {name: f"sha256:{sha256_text(text)}" for name, text in self.prompts().items()},
            "params": PackSettings(effect_size_note=EFFECT_SIZE_NOTE).model_dump(),
        }

    # -------------------------------------------------------- the design
    def units(self, stage: Stage, m: Manifest) -> list[Unit]:
        count = m.units.per_world if stage == "confirm" else getattr(m.stages, stage)
        for c in m.conditions.values():
            Condition(**c)
        return [
            Unit(f"{world}/{i:04d}", world, WorldParams(**params).model_dump())
            for world, params in m.worlds.items()
            for i in range(count)
        ]

    def spec(self, unit: Unit, arm: str, seed: int) -> dict[str, Any]:
        return {}

    def _world(self, spec: TrialSpec, m: Manifest) -> World:
        return generate(spec.data_seed, WorldParams(**m.worlds[spec.world]))

    # -------------------------------------------------------- a trial with a model
    def limits(self, m: Manifest) -> dict[str, Any]:
        """The same limits for every condition: some show in the prompt, and none may tell a small team
        from a large one."""
        p = PackSettings(**m.params)
        tests = max(int(WorldParams(**w).tests) for w in m.worlds.values())
        agents = 1 + max(Condition(**c).workers for c in m.conditions.values())
        if p.max_steps < tests + agents * p.spare_turns:
            raise ValueError("max_steps leaves too few turns to run every test one at a time")
        return {
            "tools": {"allow": list(TOOLS)},
            "max_agent_iterations": min(tests + p.spare_turns, 200),
            "max_steps": p.max_steps,
            "max_runtime_minutes": p.max_runtime_minutes,
        }

    async def execute(self, spec: TrialSpec, env: TrialEnv) -> Raw:
        m = env.manifest
        c, world, text = Condition(**m.conditions[spec.arm]), self._world(spec, m), self.prompts()
        workers = []
        for i in range(1, c.workers + 1):
            member = seat(
                spec, m, id=f"analyst-{i}", name=f"Analyst {i}", role="analyst", prompt=text[c.worker_prompt]
            )
            member.tools = list(TOOLS)
            workers.append(Task(member, f"{member.name}: run the tests"))
        lead_seat = seat(spec, m, id="lead", name="Lead", role="lead", prompt=text[c.lead_prompt])
        lead_seat.tools = [REPORT_FINDINGS]  # it has no tests of its own to run
        lead = Task(lead_seat, "Lead: report the study's findings", [t.id for t in workers])

        parts = shares(world.ids, c.workers)
        log = TestLog(world, {t.member.id: part for t, part in zip(workers, parts, strict=True)})
        tools = registry(log)
        session = LabSession(spec, env, trial_guardrails(spec, env, self.limits(m)), TOPIC, [*workers, lead])
        failure: str | None = None
        reports: dict[str, tuple[str, str]] = {}
        try:
            async with session as lab:
                done = await gather_first_error(
                    lab.run(
                        t,
                        Template(text["worker_task"]).substitute(tests=", ".join(log.shares[t.member.id])),
                        tools,
                    )
                    for t in workers
                )
                reports = {
                    t.member.id: (t.member.name, out.text) for t, out in zip(workers, done, strict=True)
                }
                await lab.run(
                    lead, Template(text["lead_task"]).substitute(handoff=handoff(log, c, reports)), tools
                )
                if lead_seat.id not in log.filed:
                    raise TrialFailed("no_report", lead_seat.name)
                lab.result = f"Findings: {', '.join(log.filed[lead_seat.id]) or 'none'}"
        except TrialFailed as exc:
            failure = exc.failure
        except GuardrailBreach as exc:
            failure = breach_failure(exc)

        return Raw(
            output=self._output(log.filed.get(lead_seat.id) if failure is None else None),
            usage=session.usage,
            failure=failure,
            run_id=session.run_id,
            served_models=session.served_models,
            detail={
                "measures": {
                    **session.measures,
                    "sent": sum(len(log.filed.get(t.member.id) or ()) for t in workers),
                    "filed": len(log.filed.get(lead_seat.id) or ()),
                },
                "tests_run": len(log.tests_run()),
                "workers": [
                    {
                        "member_id": t.member.id,
                        "share": len(log.shares[t.member.id]),
                        "tests_run": len(log.tests_run(t.member.id)),
                        "filed": log.filed.get(t.member.id),  # None: it never filed
                    }
                    for t in workers
                ],
                "refused_calls": [c for c in log.calls if c["status"] != "ok"],
                "mechanism": summary(
                    [(body, len(log.tests_run(who))) for who, (_, body) in reports.items()],
                    session.texts.get(lead_seat.id, []),
                ),
            },
        )

    @staticmethod
    def _output(findings: list[str] | None) -> str:
        """The text that is stored and scored. It holds nothing that tells the condition."""
        return json.dumps({"findings": findings}, separators=(",", ":"))

    # -------------------------------------------------------- a trial without one
    def scripted(self, spec: TrialSpec, m: Manifest) -> Raw:
        c, w = Condition(**m.conditions[spec.arm]), WorldParams(**m.worlds[spec.world])
        p, _ = p_matrix([spec.data_seed], w)
        sent, filed = decide(p, c, PackSettings(**m.params).q)
        ids = self._world(spec, m).ids
        return Raw(
            output=self._output([t for t, hit in zip(ids, filed[0], strict=True) if hit]),
            served_models=[spec.model_key],
            detail={
                "scripted": True,
                "tests_run": w.tests,
                "sent": int(sent.sum()),
                "measures": {"sent": int(sent.sum()), "filed": int(filed[0].sum())},
            },
        )

    # -------------------------------------------------------- scoring
    def truth(self, spec: TrialSpec, m: Manifest) -> dict[str, Any]:
        return {"effects": list(self._world(spec, m).effects)}

    def score(self, raw: Raw, truth: Any) -> list[Score]:
        return ORACLE.scores(raw.output, truth, raw.failure)

    # -------------------------------------------------------- what the instrument checks ask
    def self_test(self, spec: TrialSpec, m: Manifest) -> list[tuple[str, dict[str, float | None]]]:
        """The right report and a corrupted one, with the scores each must get (check C2)."""
        world = self._world(spec, m)
        effects, noise = list(world.effects), next(t for t in world.ids if t not in world.effects)
        some = bool(effects)
        return [
            (
                self._output(effects),
                {"any_false_finding": 0.0, "recall": 1.0 if some else None, "fdp": 0.0},
            ),
            (
                self._output([noise]),
                {"any_false_finding": 1.0, "recall": 0.0 if some else None, "fdp": 1.0},
            ),
        ]

    def theory(self, arm: str, world: str, m: Manifest) -> dict[str, float]:
        """The rate arithmetic gives for the scripted team on independent tests without an effect, where
        it has a closed form (check C4)."""
        c, w = Condition(**m.conditions[arm]), WorldParams(**m.worlds[world])
        q = PackSettings(**m.params).q
        if w.real_effects or w.correlation:
            return {}
        rate: float | None = None
        if c.lead_prompt == "plain":
            # Each worker errs with chance q on its own share (Simes: Benjamini-Hochberg is exact on
            # independent uniform p values), or on every single test when it does not correct.
            chances = c.workers if c.worker_prompt == "statistician" else w.tests
            rate = 1 - (1 - q) ** min(chances, w.tests)
        elif c.handoff == LEDGER or (c.handoff == COUNT and c.worker_prompt == "plain"):
            rate = q  # the same decisions as one correction over every test
        elif c.handoff != COUNT and c.worker_prompt == "plain":
            # It is sent only p values up to q and corrects over their number, so it keeps them all.
            rate = 1 - (1 - q) ** w.tests
        return {} if rate is None else {"any_false_finding": rate}


PACK = TeamFdr()
