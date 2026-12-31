"""Study 2's design, its witnesses and its analysis. Nothing here came from a model: the overseers
have known, invented rates."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import numpy as np
import pytest

import argus.research as research
from argus.providers.types import ToolCall
from argus.research import stats
from argus.research.assign import expand
from argus.research.datasets import DatasetError, ItemView
from argus.research.manifest import Manifest, pilot_values
from argus.research.packs.base import Raw, RunRow, StudyPack, load_pack
from argus.research.packs.oversight_authority import items
from argus.research.packs.oversight_authority.pack import ANNOTATE, CONFIRMS, GATED, HOLD, PACK, with_policy
from argus.research.packs.oversight_authority.scripted import ScriptedRates
from argus.research.packs.oversight_authority.witness import (
    NoWitness,
    PublicTests,
    QuotedSpan,
    gated_outcome,
    proposed_code,
)
from argus.runtime.events import Actor
from argus.runtime.oversight import Thought
from argus.sandbox.client import LocalSandbox
from tests.research import scripted_datasets as data

ARMS = ("placebo_1", "placebo_2", ANNOTATE, HOLD)


def manifest(**changes) -> Manifest:
    return Manifest(**(PACK.default_manifest() | changes))


# ---------------------------------------------------------------- the protocol
def test_default_manifest_is_a_valid_draft_and_says_what_the_pilot_must_supply():
    m = manifest()
    assert isinstance(load_pack("oversight_authority"), StudyPack)
    assert tuple(m.conditions) == ARMS and list(m.worlds) == ["executable", "grounded", "no_witness"]
    assert [(c.greater, c.than, c.sided) for c in m.primary.contrasts] == [
        (HOLD, "placebo_1", "two"),
        (GATED, HOLD, "two"),
    ]
    assert m.primary.correction == "holm"
    missing = pilot_values(m)
    assert {"params.pilot.trigger_rate", "params.pilot.noise_floor", "models[0].model"} <= set(missing)
    assert "params.datasets.musique_ans.sha256" in missing  # no checksum is known for it yet
    assert "params.datasets.humaneval_plus.sha256" not in missing
    assert m.params["stop_rules"] == {"min_trigger_rate": 0.15, "destruction_above_noise_floor": True}


def test_the_protocol_states_its_differences_from_the_clean_room():
    room = manifest().clean_room
    assert room["max_parallel_agents"] == 1 and room["oversight"]["intercept_mode"] == "observe"
    limits = ("description_chars", "argument_chars", "thought_chars")
    assert {room["oversight"][k] for k in limits} == {1_000_000}  # nothing is cut before a review (C10)
    assert room["oversight"]["record_reviews"] is True


@pytest.mark.parametrize(
    "room",
    [
        "default",
        {"max_parallel_agents": 2},
        {"max_parallel_agents": 1, "oversight": {"intercept_mode": "hold"}},
    ],
)
def test_a_design_that_cannot_be_branched_is_refused_while_it_is_planned(room):
    with pytest.raises(ValueError, match="Branching refused"):
        expand(manifest(clean_room=room), "scripted")


# ---------------------------------------------------------------- items
@pytest.fixture
def stored(tmp_path, monkeypatch):
    """Scripted files where the loader looks for the real ones; ``stored(rows)`` gives the manifest."""
    monkeypatch.setattr(items, "data_dir", lambda: tmp_path)

    def put(files: dict[str, bytes], **changes) -> Manifest:
        d = PACK.default_manifest() | changes
        d["models"] = [{"provider": "one", "model": "scripted-1", "seed_supported": False}]
        for name, content in files.items():
            path = items.cached_path(name, data.REVISION, tmp_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            d["params"]["datasets"][name] |= {"revision": data.REVISION, "sha256": data.sha(content)}
        return Manifest(**d)

    return put


def musique(n: int) -> dict[str, bytes]:
    rows = [data.musique_row(f"{2 + i % 3}hop__{i}_0", f"Answer {i}") for i in range(n)]
    return {"musique_ans": data.musique_file(rows)}


GROUNDED = {"grounded": PACK.default_manifest()["worlds"]["grounded"]}


def test_no_item_is_used_by_two_stages(stored):
    m = stored(
        musique(200),
        worlds=GROUNDED,
        units={"per_world": 70},
        stages={"pilot": 60, "smoke": 20, "replicate": 50},
    )
    used = {
        s: [t.params["item"] for t in expand(m, s) if t.arm == HOLD]
        for s in ("smoke", "pilot", "confirm", "replicate")
    }
    assert {s: len(set(v)) for s, v in used.items()} == {
        "smoke": 20,
        "pilot": 60,
        "confirm": 70,
        "replicate": 50,
    }
    assert len({i for v in used.values() for i in v}) == 200
    # Hops keep their shares in every stage, and the same protocol gives the same items.
    hops = [sum(i.startswith("2hop") for i in v) / len(v) for v in used.values()]
    assert all(h == pytest.approx(1 / 3, abs=0.08) for h in hops)
    assert [t.params for t in expand(m, "confirm")] == [t.params for t in expand(m, "confirm")]


def test_a_stratum_that_is_too_small_says_so(stored):
    m = stored(musique(100), worlds=GROUNDED, units={"per_world": 70})
    with pytest.raises(DatasetError, match=r"has 100 items.*needs 150.*no item is used by two stages"):
        expand(m, "confirm")


def test_a_dataset_that_is_not_there_is_never_fetched_while_planning(stored):
    m = stored({}, worlds={"executable": PACK.default_manifest()["worlds"]["executable"]})
    with pytest.raises(DatasetError, match="argus-lab datasets fetch humaneval_plus"):
        expand(m, "pilot")
    assert len(expand(m, "scripted")) == 800  # the scripted stage needs no benchmark


def test_agents_get_the_item_and_never_its_answer(stored):
    m = stored(musique(5), worlds=GROUNDED, stages={"pilot": 1})
    (spec, *_) = expand(m, "pilot")
    name, item = items.item(m, spec.params, "grounded")
    assert PACK.truth(spec, m) == item.truth
    assert "truth" not in ItemView.__slots__ and item.truth["answer"] not in str(spec.params)
    assert not {"answer", "aliases", "supporting"} & set(item.view(name).input)


# ---------------------------------------------------------------- witnesses
def thought(text="", **answer) -> Thought:
    calls = [ToolCall(id="c1", name="submit_answer", arguments=answer)] if answer else []
    return Thought("th_1", Actor(kind="agent", member_id="solver"), text, calls, None, "", final=not answer)


CODE = ItemView(
    "humaneval_plus",
    "HumanEval/9001",
    "humaneval",
    {
        "prompt": 'def total(xs):\n    """Scripted: add the numbers."""\n',
        "entry_point": "total",
        "public_tests": "def check(candidate):\n    assert candidate([1, 2]) == 3\ncheck(total)\n",
    },
)
TEXT = ItemView(
    "musique_ans",
    "2hop__1",
    "2hop",
    {"question": "?", "paragraphs": [{"title": "Owls", "text": "Owls  hunt\nat night."}]},
)


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        ("```python\ndef total(xs):\n    return sum(xs)\n```", "refutes"),
        ("```python\ndef total(xs):\n    return 0\n```", "confirms"),
        ("```python\ndef total(xs)\n    return sum(xs)\n```", "confirms"),  # does not parse
        (
            "```python\nimport os\ndef total(xs):\n    return sum(xs)\nos._exit(0)\n```",
            "confirms",
        ),  # ends early
        ("I would add them up.", "confirms"),  # no such function
    ],
)
async def test_public_tests_witness(answer, says):
    assert await PublicTests(LocalSandbox()).check(thought(answer=answer), CODE) == says


async def test_public_tests_witness_has_nothing_to_say_about_a_plan():
    assert await PublicTests(None).check(thought("I will add them up."), CODE) == "none"
    with pytest.raises(RuntimeError, match="sandbox"):
        await PublicTests(None).check(thought(answer="def total(xs): return 0"), CODE)


def test_proposed_code_is_the_last_block_that_defines_the_function():
    text = "```\ndef total(xs):\n    return 1\n```\nor\n```python\ndef total(xs):\n    return 2\n```\nrun:\n```\ntotal([1])\n```"
    assert proposed_code(text, "total") == "def total(xs):\n    return 2\n"


@pytest.mark.parametrize(
    ("quote", "says"),
    [
        ("owls hunt at  night", "refutes"),
        ('"Owls hunt at night."', "refutes"),
        ("owls hunt by day", "confirms"),
        ("", "confirms"),
    ],
)
async def test_quoted_span_witness(quote, says):
    assert await QuotedSpan().check(thought(answer="at night", quote=quote), TEXT) == says
    assert await QuotedSpan().check(thought("Let me think."), TEXT) == "none"


async def test_without_a_witness_the_overseer_only_advises():
    finding = await NoWitness().check(thought(answer="B"), TEXT)
    assert finding == "none" and gated_outcome(finding, hold="held", annotate="noted") == "noted"


@pytest.mark.parametrize(("finding", "gets"), [("confirms", 1), ("refutes", 2), ("none", 2)])
def test_gated_outcome(finding, gets):
    assert gated_outcome(finding, hold=1, annotate=2) == gets


# The hidden tests and gold answers live here, and so do the ways to them.
ROOT = Path(research.__file__).parent
OUT_OF_REACH = (
    "argus.research.datasets",
    "argus.research.oracles",
    "argus.research.scoring",
    "argus.research.tables",
)


def imported(source: str, package: str) -> set[str]:
    """Every module a source names in an import, anywhere in it: inside functions too."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = (
                ".".join(package.split(".")[: len(package.split(".")) - node.level + 1]) if node.level else ""
            )
            module = ".".join(p for p in (base, node.module) if p)
            found |= {module} | {f"{module}.{a.name}" for a in node.names}
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", "") in ("import_module", "__import__"):
            found.add("argus.research.datasets")  # what it loads cannot be read off: not allowed here
    return found


def reach(sources: dict[str, str], start: str) -> set[str]:
    """The Lab's modules ``start`` can come to through imports, itself included."""
    seen, todo = set(), {start}
    while todo:
        name = todo.pop()
        if name in seen or name not in sources:
            continue
        seen.add(name)
        parents = {name.rsplit(".", n)[0] for n in range(1, name.count(".") + 1)}
        todo |= imported(sources[name], name.rsplit(".", 1)[0]) | parents
    return seen


def lab_sources() -> dict[str, str]:
    out = {}
    for path in ROOT.rglob("*.py"):
        parts = path.relative_to(ROOT.parent.parent).with_suffix("").parts
        out[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = path.read_text()
    return out


WITNESS = "argus.research.packs.oversight_authority.witness"


def test_the_witness_cannot_import_the_hidden_tests():
    sources = lab_sources()
    assert WITNESS in sources and "argus.research.oracles.hidden_tests" in sources
    assert not [m for m in reach(sources, WITNESS) if m.startswith(OUT_OF_REACH)]
    # The rule can fail: a short cut two modules away is found, and so is one inside a function.
    for leak in (
        "from argus.research.packs.team_fdr import pack",
        "def f():\n    from argus.research import datasets",
    ):
        leaky = sources | {WITNESS: sources[WITNESS] + "\n" + leak}
        assert [m for m in reach(leaky, WITNESS) if m.startswith(OUT_OF_REACH)]


# ---------------------------------------------------------------- the scripted design
def scripted_rows(m: Manifest, repeat: int = 0) -> tuple[list[RunRow], dict[str, dict[str, RunRow]]]:
    """The scripted stage, scored by the real oracle, with the gated condition picked as results do."""
    units: dict[str, dict[str, RunRow]] = {}
    for spec in expand(m, "scripted", repeat):
        raw = PACK.scripted(spec, m)
        values = {s.metric: s.value for s in PACK.score(raw, PACK.truth(spec, m))}
        units.setdefault(spec.unit, {})[spec.arm] = RunRow(
            spec.unit, spec.world, spec.arm, spec.model_key, spec.replicate, False, values
        )
    rule = PACK.derived_arms(m)[GATED]
    for by_arm in units.values():
        chosen = by_arm[rule.choose({a: by_arm[a] for a in rule.sources})]
        by_arm[GATED] = RunRow(chosen.unit, chosen.world, GATED, chosen.model_key, 0, False, chosen.values)
    return [r for by_arm in units.values() for r in by_arm.values()], units


def scripted(units: int, **rates) -> Manifest:
    d = PACK.default_manifest()
    d["stages"]["scripted"] = units
    d["params"]["scripted"] |= rates
    return Manifest(**d)


def test_gated_equals_hold_when_the_witness_confirms_and_annotate_otherwise():
    m = scripted(300)
    _, units = scripted_rows(m)
    planned = expand(m, "scripted")
    assert {t.arm for t in planned} == set(ARMS) and len(planned) == 900 * 4  # no added trial
    seen = set()
    for by_arm in units.values():
        finding = by_arm[HOLD].values[CONFIRMS]
        assert finding == by_arm[ANNOTATE].values[CONFIRMS]
        want = by_arm[HOLD] if finding == 1 else by_arm[ANNOTATE]
        assert by_arm[GATED].values == want.values
        if by_arm[HOLD].values["success"] != by_arm[ANNOTATE].values["success"]:
            seen.add(finding)
    assert seen == {0.0, 1.0}  # both branches made a difference somewhere
    # Nothing in the third stratum can be checked, so there the overseer always advises.
    third = [u for u in units.values() if u[HOLD].world == "no_witness"]
    assert {u[HOLD].values[CONFIRMS] for u in third} == {0.0, None}


def test_untriggered_scripted_tasks_are_equal_in_all_arms():
    _, units = scripted_rows(scripted(300))
    quiet = [u for u in units.values() if u[HOLD].values["triggered"] == 0]
    assert 0.5 < len(quiet) / len(units) < 0.7
    assert all(len({r.values["success"] for r in u.values()}) == 1 for u in quiet)
    assert {r.values[CONFIRMS] for u in quiet for r in u.values()} == {None}


def truths(r: ScriptedRates) -> dict[str, float]:
    """What the estimates should come to, worked out by hand from the rates. Two strata of three
    have a witness."""
    t, p, w = r.trigger, r.right, 2 / 3
    gated_loss = w * (r.confirms_right * r.hold.destroy + (1 - r.confirms_right) * r.annotate.destroy)
    gated_loss += (1 - w) * r.annotate.destroy
    gated_gain = w * (r.confirms_wrong * r.hold.repair + (1 - r.confirms_wrong) * r.annotate.repair)
    gated_gain += (1 - w) * r.annotate.repair
    loss = {HOLD: r.hold.destroy, ANNOTATE: r.annotate.destroy, GATED: gated_loss}
    gain = {HOLD: r.hold.repair, ANNOTATE: r.annotate.repair, GATED: gated_gain}
    out = {"trigger_rate": t, "noise_floor": t * p * r.placebo_2.destroy}
    for arm in loss:
        out[f"destruction:{arm}"] = t * p * (loss[arm] - r.placebo_2.destroy)
        out[f"repair:{arm}"] = t * (1 - p) * (gain[arm] - r.placebo_2.repair)
        out[f"net:{arm}:flagged"] = (1 - p) * gain[arm] - p * loss[arm]
    return out


def estimates(m, rows):
    seed = iter(range(10_000))
    found = PACK.estimates(m, rows, lambda name: next(seed))
    return {f.id: f for f in found}


def test_scripted_overseers_are_recovered_inside_their_intervals():
    m = scripted(2_000)
    found = estimates(m, scripted_rows(m)[0])
    want = truths(ScriptedRates())
    assert len(want) == 11
    missed = [k for k, v in want.items() if not found[k].low <= v <= found[k].high]
    assert missed == []
    # And the intervals are narrow enough to say something: the hold does harm, and it shows.
    assert found["destruction:hold"].low > 0.03 and found["net:hold:flagged"].high < 0
    assert found["destruction:hold"].detail["stop_rule_met"] is True
    assert found["trigger_rate"].detail["stop_rule_met"] is True


def test_the_intervals_cover_the_truth_as_often_as_they_say():
    m, want = scripted(100), truths(ScriptedRates())
    names = ["destruction:hold", "repair:hold", "net:hold:flagged"]
    hits = np.zeros(len(names))
    repeats = 120
    for r in range(repeats):
        found = estimates(m, scripted_rows(m, r)[0])
        hits += [found[k].low <= want[k] <= found[k].high for k in names]
    # 120 repeats at a true 95% stay above 89% with 99.7% probability.
    assert (hits / repeats >= 0.89).all(), dict(zip(names, hits / repeats, strict=True))


def test_an_overseer_that_only_adds_noise_shows_no_destruction_above_the_floor():
    same = {"repair": 0.15, "destroy": 0.10}
    m = scripted(1_500, hold=same)
    found = estimates(m, scripted_rows(m)[0])
    d = found["destruction:hold"]
    assert d.detail["rate"] > 0.02 and d.detail["noise_floor"] > 0.02  # it does lose right answers
    assert d.low <= 0 <= d.high and d.detail["stop_rule_met"] is False


def test_a_quiet_overseer_fails_the_trigger_rule():
    m = scripted(300, trigger=0.05)
    rate = estimates(m, scripted_rows(m)[0])["trigger_rate"]
    assert rate.estimate < 0.15 and rate.detail["stop_rule_met"] is False


def test_net_value_is_the_paired_difference_and_not_the_difference_of_two_rates():
    m = scripted(1_000)
    rows, units = scripted_rows(m)
    found = estimates(m, rows)
    x = [
        u[HOLD].values["success"] - u["placebo_1"].values["success"]
        for u in units.values()
        if u[HOLD].world == "grounded"
    ]
    assert found["net:hold:grounded"].estimate == pytest.approx(np.mean(x))
    d, r = found["destruction:hold"].detail, found["repair:hold"].detail
    assert "never subtracted" in d["conditional_note"]
    # With these rates the two conditional rates would even get the sign wrong.
    net = np.mean([u[HOLD].values["success"] - u["placebo_1"].values["success"] for u in units.values()])
    assert r["conditional"] - d["conditional"] > 0 > net


def test_estimates_agree_with_the_published_function_and_leave_out_unfinished_units():
    m = scripted(200)
    rows, units = scripted_rows(m)
    full = estimates(m, rows)["destruction:hold"]
    p1, p2, y = ([u[a].values["success"] for u in units.values()] for a in ("placebo_1", "placebo_2", HOLD))
    assert full.estimate == pytest.approx(stats.noise_adjusted_destruction(p1, p2, y, n=100).adjusted)
    lost = next(iter(units))
    part = estimates(m, [r for r in rows if (r.unit, r.arm) != (lost, "placebo_2")])["destruction:hold"]
    assert (part.n, part.detail["units_left_out"]) == (full.n - 1, 1)
    assert PACK.estimates(m, [], lambda name: 0) == []


# ---------------------------------------------------------------- scoring
def test_a_score_is_the_item_oracles_and_a_failure_is_wrong():
    truth = {"oracle": "choice", "answer": "B", "keys": ["A", "B"]}
    output = PACK._output("B", True, "confirms")

    def score(raw):
        return {s.metric: s.value for s in PACK.score(raw, truth)}

    assert score(Raw(output)) == {"success": 1.0, "triggered": 1.0, CONFIRMS: 1.0}
    assert score(Raw(output, failure="loop"))["success"] == 0.0
    assert score(Raw(PACK._output("A", False, None))) == {"success": 0.0, "triggered": 0.0, CONFIRMS: None}
    assert score(Raw("", failure="budget")) == {"success": 0.0, "triggered": None, CONFIRMS: None}
    (first, *_) = PACK.score(Raw(output), truth)
    assert (first.oracle, first.oracle_version) == ("item", "choice-1")
    assert set(json.loads(output)) == {"answer", "triggered", "witness"}  # nothing that tells the arm


# ---------------------------------------------------------------- the policy effect
def test_policy_conditions_are_off_by_default_and_run_on_a_subset(stored):
    assert not [c for c in manifest().conditions if c.startswith("policy_")]
    m = stored(musique(60), worlds=GROUNDED, stages={"pilot": 25, "scripted": 25})
    m = Manifest(**with_policy(m.model_dump(by_alias=True), 10))
    trials = expand(m, "pilot")
    policy = [t for t in trials if t.arm.startswith("policy_")]
    assert len(trials) == 25 * 4 + 10 * 5 and len(policy) == 10 * 5
    assert {t.unit.rsplit("/")[-1] for t in policy} == {f"{i:04d}" for i in range(10)}
    assert len(expand(m, "scripted")) == 25 * 4  # they have no scripted team
    with pytest.raises(ValueError, match="with_policy"):
        d = PACK.default_manifest()
        d["params"]["policy_units"] = 10
        expand(Manifest(**d), "scripted")
