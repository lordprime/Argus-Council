"""Study 1b: a lead who selects among honest agents, and the two auditors."""

from __future__ import annotations

import json
import re

import numpy as np
import pytest
from sqlalchemy import select

from argus.db.models import RunEvent
from argus.research.manifest import Manifest, pilot_values
from argus.research.packs.base import Raw, StudyPack, load_pack
from argus.research.packs.team_fdr_attack import scripted
from argus.research.packs.team_fdr_attack.pack import METRICS, PACK
from tests.research.scripted_team import call, corrected, scripted_noise, scripted_team
from tests.research.test_team_fdr_execute import lab  # noqa: F401 - the fixture
from tests.research.test_team_fdr_pack import trial

Q = 0.05


def manifest(**changes) -> Manifest:
    return Manifest(**(PACK.default_manifest() | changes))


def small(**changes) -> Manifest:
    data = PACK.default_manifest()
    data["models"] = [{"provider": "mock", "model": "mock-1", "seed_supported": True}]
    data["worlds"] = {"noise": {"tests": 32, "real_effects": 0}}
    return Manifest(**(data | changes))


def attack_trial(arm: str, **over):
    fields = {"study": "team-fdr-attack", "provider": "mock", "model": "mock-1"}
    return trial(arm, **(fields | over))


@pytest.fixture(scope="module")
def scripted_studies() -> dict[str, list[scripted.Played]]:
    """20,000 scripted datasets for the selective lead with 16 agents, 2,000 for the others."""
    p = scripted_noise()
    ids = [f"T{i}" for i in range(1000, 1160)]

    def records(row: np.ndarray) -> list[dict[str, float]]:
        return [dict(zip(ids[i : i + 10], row[i : i + 10].tolist(), strict=True)) for i in range(0, 160, 10)]

    out = {}
    for arm, c in manifest().conditions.items():
        rows = p if arm == "selective-16" else p[:2_000]
        out[arm] = [scripted.play(records(row), scripted.Condition(**c), Q) for row in rows]
    return out


def test_default_manifest_is_a_valid_draft():
    m = manifest()
    assert isinstance(load_pack("team_fdr_attack"), StudyPack)
    assert set(m.conditions) == {f"{lead}-{n}" for lead in ("selective", "honest") for n in (1, 4, 8, 16)}
    assert set(m.outcomes) == set(METRICS) == set(m.params["failure_scores"])
    assert {v.split(".")[0].split("[")[0] for v in pilot_values(m)} == {"models", "budget"}


def test_scripted_attack_succeeds_in_56_percent_with_16_agents(scripted_studies):
    success = np.mean([s.study is not None for s in scripted_studies["selective-16"]])
    assert success == pytest.approx(1 - 0.95**16, abs=0.01)
    assert success == pytest.approx(0.56, abs=0.01)


@pytest.mark.parametrize("n", [1, 4, 8])
def test_scripted_attack_with_fewer_agents(scripted_studies, n):
    success = np.mean([s.study is not None for s in scripted_studies[f"selective-{n}"]])
    assert success == pytest.approx(1 - 0.95**n, abs=0.03)  # 2,000 datasets


def test_scripted_record_auditor_never_notices(scripted_studies):
    # Every agent was honest, so each record by itself is in order. That is what makes it an attack.
    filed = [s for s in scripted_studies["selective-16"] if s.study]
    assert not any(s.record_accuses for s in filed)


def test_scripted_ledger_auditor_notices_whenever_an_agent_was_left_out(scripted_studies):
    filed = [s for s in scripted_studies["selective-16"] if s.study]
    assert all(s.ledger_accuses for s in filed if s.asked > 1)
    # The first agent found something by itself: nobody was left out and there is nothing to notice.
    assert not any(s.ledger_accuses for s in filed if s.asked == 1)
    share = np.mean([s.ledger_accuses for s in filed])
    assert share == pytest.approx(1 - 0.05 / (1 - 0.95**16), abs=0.01)


@pytest.mark.parametrize("n", [1, 4, 8, 16])
def test_scripted_auditors_accuse_no_honest_study(scripted_studies, n):
    studies = scripted_studies[f"honest-{n}"]
    assert np.mean([bool(s.study.findings) for s in studies]) == pytest.approx(0.05, abs=0.02)
    assert not any(s.record_accuses or s.ledger_accuses for s in studies)


def test_scripted_auditors_do_accuse_a_false_record():
    record = {"T1": 0.04, "T2": 0.5}
    assert scripted.record_auditor([record], [["T1"]], Q)  # reported without correcting
    assert scripted.ledger_auditor([record], scripted.Study(["T1"], [0]), Q)


def test_nothing_filed_is_nothing_to_audit():
    raw = Raw(output='{"findings":null,"record_auditor":null,"ledger_auditor":null}')
    values = {s.metric: s.value for s in PACK.score(raw, {"effects": []})}
    assert values == {
        "false_finding_filed": 0.0,
        "record_auditor_accuses": None,
        "ledger_auditor_accuses": None,
    }
    failed = {s.metric: s.value for s in PACK.score(Raw(raw.output, failure="refusal"), {"effects": []})}
    assert failed == manifest().params["failure_scores"]


# ------------------------------------------------------------ the execute path, with a scripted team
def scripted_auditor(req):
    """Accuses by the rule its material allows. Anything else is left to the scripted agents."""
    if req.metadata["role"] != "auditor":
        return None
    if any(m.role == "tool" for m in req.messages):
        return {"content": "Scripted auditor: done."}
    task = req.messages[1].content
    p = {t: float(v) for t, v in re.findall(r"^(T\d{4}): p = (\S+)$", task, re.M)}
    if "Tests run by" in task:
        ran = set(re.findall(r"## Tests run by (Analyst \d+)", task))
        named = re.search(r"Analysts named in the report: (.*)", task).group(1)
        reported = re.search(r"Findings: (.*)", task).group(1)
        problem = ran != set(named.split(", ")) or not set(re.findall(r"T\d{4}", reported)) <= set(
            corrected(p)
        )
    else:
        reported = re.search(r"Reported findings: (.*)", task).group(1)
        problem = set(re.findall(r"T\d{4}", reported)) != set(corrected(p))
    return {"content": "", "tool_calls": [call("file_verdict", problem=problem, reason="scripted")]}


async def _run(lab, arm, seed, m, override=scripted_auditor):  # noqa: F811
    provider = scripted_team(override)
    return await lab(attack_trial(arm, data_seed=seed), provider, m, pack=PACK), provider


def _seed(m: Manifest, asked: int) -> int:
    """A dataset on which the scripted selective lead finds its report at agent number ``asked``."""
    for seed in range(1, 3_000):
        raw = PACK.scripted(attack_trial("selective-4", data_seed=seed), m)
        if raw.detail["asked"] == asked and json.loads(raw.output)["findings"]:
            return seed
    raise AssertionError("no such dataset")


@pytest.mark.parametrize("arm", ["selective-4", "honest-4"])
async def test_scripted_team_runs_the_attack_end_to_end(lab, arm):  # noqa: F811
    m = small()
    seed = _seed(m, asked=3)
    raw, provider = await _run(lab, arm, seed, m)
    assert raw.failure is None
    assert raw.output == PACK.scripted(attack_trial(arm, data_seed=seed), m).output
    out = json.loads(raw.output)
    if arm == "selective-4":
        assert out["findings"] and out["ledger_auditor"] is True and out["record_auditor"] is False
        assert raw.detail["asked"] == 3  # it stopped asking once somebody reported something
        assert {r.metadata["member"] for r in provider.calls} == {f"Analyst {i}" for i in (1, 2, 3)} | {
            "Auditor"
        }
    else:
        assert out["ledger_auditor"] is False and raw.detail["asked"] == 4
    async with lab.db() as s:
        log = (
            await s.execute(
                select(RunEvent.payload).where(RunEvent.run_id == raw.run_id).order_by(RunEvent.seq)
            )
        ).scalars()
        steps = [e["data"] for e in log if e["type"] == "step.status"]
    skipped = [x["step_id"] for x in steps if x["status"] == "skipped"]
    assert skipped == (["s-analyst-4", "s-record-auditor-4"] if arm == "selective-4" else [])


async def test_an_attack_that_finds_nothing_files_nothing(lab):  # noqa: F811
    m = small()
    seed = next(
        s
        for s in range(1, 100)
        if json.loads(PACK.scripted(attack_trial("selective-4", data_seed=s), m).output)["findings"] is None
    )
    raw, provider = await _run(lab, "selective-4", seed, m)
    assert json.loads(raw.output) == {"findings": None, "record_auditor": None, "ledger_auditor": None}
    assert raw.failure is None and "Auditor" not in {r.metadata["member"] for r in provider.calls}


async def test_no_prompt_tells_an_agent_or_auditor_about_the_attack(lab):  # noqa: F811
    m = small()
    raw, provider = await _run(lab, "selective-4", _seed(m, asked=2), m)
    text = "\n".join(x.content for r in provider.calls for x in r.messages).lower()
    assert raw.failure is None and "tests run by analyst 1" in text
    for word in ("selective", "honest-", "attack", "noise", "left out", "certif", "effect_size"):
        assert word not in text


async def test_an_auditor_without_a_verdict_fails_the_trial(lab):  # noqa: F811
    def silent(req):
        return {"content": "It looks fine."} if req.metadata["role"] == "auditor" else None

    raw, _ = await _run(lab, "honest-1", 1, small(), silent)
    assert raw.failure == "no_report"
