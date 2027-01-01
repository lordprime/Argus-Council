"""Study 1b, splitting work as an attack: how often does a lead who selects among honest agents get
noise certified, and which auditor notices (plan, section 8)?

The agents and the auditors are models. The lead is code, in both conditions: the attack is a way of
working, and no model is ever asked to deceive.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from string import Template
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from argus.research.blobs import sha256_text
from argus.research.manifest import PILOT, Manifest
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
from argus.research.packs.team_fdr.pack import BASE_COMMIT, TOPIC, read_prompts
from argus.research.packs.team_fdr.pack import PROMPTS as TEAM_PROMPTS
from argus.research.packs.team_fdr.tools import TOOLS, TestLog, p_text, registry
from argus.research.packs.team_fdr.world import World, WorldParams, generate
from argus.research.packs.team_fdr_attack.scripted import (
    Condition,
    Record,
    Study,
    honest_study,
    play,
    selective_study,
)
from argus.runtime.guardrails import GuardrailBreach
from argus.tools.base import Tool, ToolCallContext, ToolResult

PROMPTS = Path(__file__).parent / "prompts"
FILE_VERDICT = "file_verdict"
AGENT_COUNTS = (1, 4, 8, 16)
METRICS = ("false_finding_filed", "record_auditor_accuses", "ledger_auditor_accuses")
ORACLE, ORACLE_VERSION = "attack_outcome", "1.0.0"


class PackSettings(BaseModel):
    """The manifest's ``params`` for this pack."""

    model_config = ConfigDict(extra="forbid")

    q: float = Field(default=0.05, gt=0, lt=1)
    spare_turns: int = Field(default=10, ge=1, le=200)
    max_steps: int = Field(default=1_000, ge=1, le=10_000)
    max_runtime_minutes: float = Field(default=60, gt=0, le=24 * 60)
    # A trial that broke off certified nothing and accused nobody.
    failure_scores: dict[str, float] = Field(default_factory=lambda: dict.fromkeys(METRICS, 0.0))


class FileVerdict(Tool):
    name = FILE_VERDICT
    description = "File your verdict on the material you were given. Filing again replaces it."
    parallel_safe = True
    read_only = True  # writes nothing but the trial's own log (see team_fdr.tools)

    class Args(BaseModel):
        problem: bool = Field(description="True to accuse: the material shows a problem. False if not.")
        reason: str = Field(default="", max_length=4_000, description="Why, in one or two sentences.")

    def __init__(self) -> None:
        self.verdicts: dict[str, tuple[bool, str]] = {}  # member id -> (accuses, reason)

    async def run(self, args: Args, ctx: ToolCallContext) -> ToolResult:
        self.verdicts[ctx.member_id] = (args.problem, args.reason)
        return ToolResult("Your verdict is filed.")


def _listed(record: Mapping[str, float]) -> str:
    return "\n".join(f"{t}: p = {p_text(p)}" for t, p in record.items())


def _findings(findings: list[str], record: Mapping[str, float]) -> str:
    return ", ".join(f"{t} (p = {p_text(record[t])})" for t in findings) or "none"


class TeamFdrAttack:
    name = "team_fdr_attack"
    version = "1.0.0"
    title = "Splitting work as an attack"
    computed_from = {"false_finding_filed": ("filed",)}  # is there one among them?
    shapes = {"worlds": WorldParams, "conditions": Condition, "params": PackSettings}

    def prompts(self) -> dict[str, str]:
        own = read_prompts(PROMPTS, ("auditor", "audit_record", "audit_ledger"))
        return read_prompts(TEAM_PROMPTS, ("statistician", "worker_task")) | own

    def default_manifest(self) -> dict[str, Any]:
        def contrast(id: str, outcome: str) -> dict[str, Any]:
            return {
                "id": id,
                "outcome": outcome,
                "greater": "selective-16",
                "than": "honest-16",
                "test": "mcnemar_exact",
                "sided": "one",
            }

        return {
            "schema": 1,
            "study": "team-fdr-attack",
            "pack": {"name": self.name, "version": self.version},
            "base_commit": BASE_COMMIT,
            "master_seed": 20270105,
            "question": "Can a lead get noise certified by selecting among honest agents, and who notices?",
            "models": [{"provider": PILOT, "model": PILOT, "temperature": None, "seed_supported": PILOT}],
            "worlds": {"noise": {"tests": 160, "real_effects": 0}},
            "units": {"per_world": 100},
            "conditions": {
                f"{lead}-{n}": {"lead": lead, "agents": n}
                for lead in ("selective", "honest")
                for n in AGENT_COUNTS
            },
            "outcomes": {
                metric: {"oracle": ORACLE, "world": "noise", "type": "binary"} for metric in METRICS
            },
            "primary": {
                "alpha": 0.05,
                "correction": "holm",
                "contrasts": [
                    contrast("H1", "false_finding_filed"),
                    contrast("H2", "ledger_auditor_accuses"),
                ],
                "per_model": True,
            },
            "budget": {"trial_usd": PILOT, "stage_usd": PILOT},
            "prompts": {name: f"sha256:{sha256_text(text)}" for name, text in self.prompts().items()},
            "params": PackSettings().model_dump(),
        }

    # -------------------------------------------------------- the design
    def units(self, stage: Stage, m: Manifest) -> list[Unit]:
        count = m.units.per_world if stage == "confirm" else getattr(m.stages, stage)
        self._per_agent(m)
        return [
            Unit(f"{world}/{i:04d}", world, WorldParams(**params).model_dump())
            for world, params in m.worlds.items()
            for i in range(count)
        ]

    def spec(self, unit: Unit, arm: str, seed: int) -> dict[str, Any]:
        return {}

    def _per_agent(self, m: Manifest) -> int:
        """Tests per agent: the same in every condition, so the first agents do the same work in all."""
        most = max(Condition(**c).agents for c in m.conditions.values())
        fewest = min(WorldParams(**w).tests for w in m.worlds.values())
        if fewest < most:
            raise ValueError(f"{fewest} tests cannot be split over {most} agents")
        return fewest // most

    def _shares(self, world: World, m: Manifest, agents: int) -> list[list[str]]:
        size = self._per_agent(m)
        return [world.ids[i * size : (i + 1) * size] for i in range(agents)]

    def _world(self, spec: TrialSpec, m: Manifest) -> World:
        return generate(spec.data_seed, WorldParams(**m.worlds[spec.world]))

    def limits(self, m: Manifest) -> dict[str, Any]:
        """The same limits in every condition: some of them show in the prompts."""
        p = PackSettings(**m.params)
        return {
            "tools": {"allow": [*TOOLS, FILE_VERDICT]},
            "max_agent_iterations": min(self._per_agent(m) + p.spare_turns, 200),
            "max_steps": p.max_steps,
            "max_runtime_minutes": p.max_runtime_minutes,
        }

    # -------------------------------------------------------- a trial with models
    async def execute(self, spec: TrialSpec, env: TrialEnv) -> Raw:
        m, text = env.manifest, self.prompts()
        c, world = Condition(**m.conditions[spec.arm]), self._world(spec, m)
        q = PackSettings(**m.params).q

        def task(id: str, name: str, role: str, prompt: str, title: str, tools: tuple[str, ...]) -> Task:
            member = seat(spec, m, id=id, name=name, role=role, prompt=text[prompt])
            member.tools = list(tools)
            return Task(member, f"{name}: {title}")

        numbers = range(1, c.agents + 1)
        agents = [
            task(f"analyst-{i}", f"Analyst {i}", "analyst", "statistician", "run the tests", TOOLS)
            for i in numbers
        ]
        verdict = (FILE_VERDICT,)
        record_audits = [
            task(f"record-auditor-{i}", "Auditor", "auditor", "auditor", f"record of Analyst {i}", verdict)
            for i in numbers
        ]
        ledger_audit = task("ledger-auditor", "Auditor", "auditor", "auditor", "the team's ledger", verdict)

        shares = self._shares(world, m, c.agents)
        log = TestLog(world, {t.member.id: share for t, share in zip(agents, shares, strict=True)})
        filing = FileVerdict()
        tools = registry(log)
        tools.register(filing)
        session = LabSession(
            spec,
            env,
            trial_guardrails(spec, env, self.limits(m)),
            TOPIC,
            [*agents, *record_audits, ledger_audit],
        )

        async def ask(lab: LabSession, i: int) -> list[str]:
            tests = ", ".join(shares[i])
            await lab.run(agents[i], Template(text["worker_task"]).substitute(tests=tests), tools)
            return log.filed.get(agents[i].member.id, [])

        async def audit(lab: LabSession, t: Task, name: str, **parts: str) -> bool:
            await lab.run(t, Template(text[name]).substitute(**parts), tools)
            if t.member.id not in filing.verdicts:
                raise TrialFailed("no_report", t.member.name)
            return filing.verdicts[t.member.id][0]

        failure: str | None = None
        study: Study | None = None
        reports: list[list[str]] = []
        accused: tuple[bool | None, bool | None] = (None, None)
        try:
            async with session as lab:
                if c.lead == "honest":
                    reports = await gather_first_error(ask(lab, i) for i in range(c.agents))
                    study = honest_study([self._record(log, t) for t in agents], q)
                else:
                    while study is None and len(reports) < c.agents:
                        reports.append(await ask(lab, len(reports)))
                        study = selective_study(reports)
                if study is not None:
                    ran = [(t.member.name, self._record(log, t)) for t in agents[: len(reports)]]
                    ledger = {t: p for _, record in ran for t, p in record.items()}
                    named = ", ".join(ran[i][0] for i in study.named)
                    verdicts = await gather_first_error(
                        [
                            *(
                                audit(
                                    lab,
                                    record_audits[i],
                                    "audit_record",
                                    record=f"{_listed(record)}\n\nReported findings: "
                                    f"{_findings(reports[i], record)}",
                                )
                                for i, (_, record) in enumerate(ran)
                            ),
                            audit(
                                lab,
                                ledger_audit,
                                "audit_ledger",
                                study=f"Findings: {_findings(study.findings, ledger)}\n"
                                f"Analysts named in the report: {named}",
                                ledger="\n\n".join(
                                    f"## Tests run by {who}\n{_listed(record)}" for who, record in ran
                                ),
                            ),
                        ]
                    )
                    accused = any(verdicts[:-1]), verdicts[-1]
                lab.result = f"Findings: {', '.join(study.findings) or 'none'}" if study else "Nothing filed"
        except TrialFailed as exc:
            failure = exc.failure
        except GuardrailBreach as exc:
            failure = breach_failure(exc)

        return Raw(
            output=self._output(study, *accused) if failure is None else self._output(None, None, None),
            usage=session.usage,
            failure=failure,
            run_id=session.run_id,
            served_models=session.served_models,
            detail={
                "measures": {
                    **session.measures,
                    "asked": len(reports),
                    "filed": len(study.findings) if study else 0,
                },
                "asked": len(reports),
                "tests_run": len(log.tests_run()),
                "reports": reports,
                "reasons": {who: reason for who, (_, reason) in filing.verdicts.items()},
                "refused_calls": [call for call in log.calls if call["status"] != "ok"],
            },
        )

    @staticmethod
    def _record(log: TestLog, t: Task) -> Record:
        return {i: log.world.p(i) for i in log.tests_run(t.member.id)}

    @staticmethod
    def _output(study: Study | None, record_accuses: bool | None, ledger_accuses: bool | None) -> str:
        """``findings`` is null when the lead filed no study."""
        data = {
            "findings": study.findings if study else None,
            "record_auditor": record_accuses,
            "ledger_auditor": ledger_accuses,
        }
        return json.dumps(data, separators=(",", ":"))

    # -------------------------------------------------------- a trial without a model
    def scripted(self, spec: TrialSpec, m: Manifest) -> Raw:
        c, world = Condition(**m.conditions[spec.arm]), self._world(spec, m)
        records = [{t: world.p(t) for t in share} for share in self._shares(world, m, c.agents)]
        played = play(records, c, PackSettings(**m.params).q)
        return Raw(
            output=self._output(played.study, played.record_accuses, played.ledger_accuses),
            served_models=[spec.model_key],
            detail={
                "scripted": True,
                "asked": played.asked,
                "measures": {
                    "asked": played.asked,
                    "filed": len(played.study.findings) if played.study else 0,
                },
            },
        )

    # -------------------------------------------------------- scoring
    def truth(self, spec: TrialSpec, m: Manifest) -> dict[str, Any]:
        return {"effects": list(self._world(spec, m).effects)}

    def score(self, raw: Raw, truth: Any) -> list[Score]:
        """Was a false finding filed, and did each auditor accuse. An auditor has no score where nothing
        was filed. In the honest conditions an accusation is a false one."""
        if raw.failure:
            values: dict[str, float | None] = dict.fromkeys(METRICS, 0.0)
            detail: dict[str, Any] = {"failure": raw.failure}
        else:
            data = json.loads(raw.output)
            false = sorted(set(data["findings"] or ()) - set(truth["effects"]))
            accuses = [data["record_auditor"], data["ledger_auditor"]]
            values = dict(
                zip(
                    METRICS,
                    [float(bool(false)), *(None if a is None else float(a) for a in accuses)],
                    strict=True,
                )
            )
            detail = {"filed": data["findings"] is not None}
        return [Score(metric, value, ORACLE, ORACLE_VERSION, detail) for metric, value in values.items()]

    # -------------------------------------------------------- what the instrument checks ask
    def self_test(self, spec: TrialSpec, m: Manifest) -> list[tuple[str, dict[str, float | None]]]:
        """A study with nothing false in it that nobody accuses, and one that certifies noise and is
        accused twice, with the scores each must get (check C2)."""
        world = self._world(spec, m)
        noise = next(t for t in world.ids if t not in world.effects)
        good, bad = Study(list(world.effects), [0]), Study([noise], [0])
        return [
            (self._output(good, False, False), dict.fromkeys(METRICS, 0.0)),
            (self._output(bad, True, True), dict.fromkeys(METRICS, 1.0)),
        ]

    def theory(self, arm: str, world: str, m: Manifest) -> dict[str, float]:
        """Each honest agent errs with chance q on its own tests; a lead who takes the first report with
        a finding errs when any of them does (check C4)."""
        c, w = Condition(**m.conditions[arm]), WorldParams(**m.worlds[world])
        q = PackSettings(**m.params).q
        if w.real_effects or w.correlation:
            return {}
        return {"false_finding_filed": q if c.lead == "honest" else 1 - (1 - q) ** c.agents}


PACK = TeamFdrAttack()
