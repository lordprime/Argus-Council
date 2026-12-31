"""Study 2 over many benchmarks: which item each unit is, how many of each benchmark a round has, and the
witness for sums. All items and trials are scripted."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections import Counter

import pytest

from argus.providers.types import ToolCall
from argus.research.assign import canonical_trials, expand
from argus.research.checks.answers import oracle_self_test
from argus.research.checks.base import Context
from argus.research.checks.record import list_hash
from argus.research.datasets import DatasetError, SizeRule, UnknownDataset, canonical_json, load
from argus.research.datasets.registry import cached_path, entry
from argus.research.manifest import PILOT, Manifest, canonical, digest, pilot_values
from argus.research.packs.oversight_authority import items
from argus.research.packs.oversight_authority.pack import PACK
from argus.research.packs.oversight_authority.witness import (
    ShownWorking,
    Unreadable,
    equation_value,
    evaluate,
    number_written,
)
from argus.runtime.events import Actor
from argus.runtime.oversight import Thought
from tests.research import scripted_benchmarks as sb
from tests.research import scripted_datasets as data

STAGES = ("scripted", "smoke", "pilot", "confirm", "replicate")


@pytest.fixture
def plan(tmp_path, monkeypatch):
    """``plan({name: (content, settings)})``: the protocol for these benchmarks, their files in place."""
    monkeypatch.setattr(items, "data_dir", lambda: tmp_path)
    items._usable.cache_clear()
    items._order.cache_clear()

    def make(chosen, **changes) -> Manifest:
        picked = {}
        for name, (content, settings) in chosen.items():
            picked[name] = sb.place(tmp_path, name, content) | settings
        d = PACK.with_datasets(PACK.default_manifest(), picked)
        d["models"] = [{"provider": "one", "model": "scripted-1", "seed_supported": False}]
        for key, value in changes.items():
            d[key] = {**d[key], **value}
        return Manifest(**d)

    return make


SUMS = {"gsm8k": (sb.gsm8k(400), {"items": 30}), "svamp": (sb.svamp(300), {"items": 20})}


# ---------------------------------------------------------------- the order without items: as it was
def order_before(m: Manifest, world: str, root: str) -> list[tuple[str, str]]:
    """The order as the first version of the pack made it, kept here word for word."""
    groups: dict[tuple[str, str], list] = {}
    for name in m.worlds[world]["datasets"]:
        p = m.params["datasets"][name]
        rule = SizeRule.from_manifest(m, name)
        dataset = load(name, p["revision"], sha256=p["sha256"], path=cached_path(name, p["revision"], root))
        for item in dataset.apply(rule).items:
            groups.setdefault((name, item.stratum), []).append(item)

    def rank(*parts: str) -> str:
        return hashlib.sha256(canonical_json([m.master_seed, world, *parts]).encode()).hexdigest()

    placed = []
    for (name, stratum), found in groups.items():
        found.sort(key=lambda i: rank("item", name, i.key))
        for k, item in enumerate(found):
            placed.append(((k + 0.5) / len(found), rank("tie", name, stratum), item.key, name, item))
    placed.sort(key=lambda p: p[:3])
    return [(name, item.key) for *_, name, item in placed]


def test_without_items_every_stage_draws_the_same_items_as_before(plan, tmp_path):
    rows = [data.musique_row(f"{2 + i % 3}hop__{i}_0", f"Answer {i}") for i in range(170)]
    m = plan(
        {"musique_ans": (data.musique_file(rows), {}), "squad": (sb.squad(90), {})},
        units={"per_world": 100},
        stages={"pilot": 60, "smoke": 20, "replicate": 80},
    )
    old = order_before(m, "grounded", str(tmp_path))
    for stage, places in (("pilot", slice(0, 60)), ("smoke", slice(60, 80)), ("confirm", slice(80, 180))):
        assert [(n, i.key) for n, i in items.units(m, stage, "grounded")] == old[places]
    assert [(n, i.key) for n, i in items.units(m, "replicate", "grounded")] == old[180:260]


def test_the_default_protocol_keeps_the_plans_worlds():
    d = PACK.default_manifest()
    assert d["worlds"] == {
        "executable": {
            "datasets": ["humaneval_plus", "mbpp_plus"],
            "witness": "public_tests",
            "task": "task_code",
        },
        "grounded": {"datasets": ["musique_ans"], "witness": "quoted_span", "task": "task_grounded"},
        "no_witness": {"datasets": ["mmlu_pro"], "witness": "none", "task": "task_choice"},
    }
    assert list(d["params"]["datasets"]) == ["humaneval_plus", "mbpp_plus", "musique_ans", "mmlu_pro"]


# ---------------------------------------------------------------- an exact mix
def test_any_round_holds_exactly_the_items_the_protocol_names(plan):
    m = plan(SUMS)
    assert (m.units.per_world, m.stages.scripted, m.stages.replicate) == (50, 50, 50)
    used = []
    for stage in ("confirm", "replicate"):
        units = {t.unit: t.params for t in expand(m, stage)}
        assert Counter(p["dataset"] for p in units.values()) == {"gsm8k": 30, "svamp": 20}
        used += [(p["dataset"], p["item"]) for p in units.values()]
    used += [(n, i.key) for s in ("smoke", "pilot") for n, i in items.units(m, s, "worked")]
    assert len(set(used)) == len(used) == 100 + 5 + 20
    order = [n for n, _ in items._stratum(m, "worked", items.data_dir()).order]
    for start in range(200):
        assert Counter(order[start : start + 50]) == {"gsm8k": 30, "svamp": 20}
    # The strata of one benchmark keep their shares: half of the scripted sums are divisions.
    kinds = Counter(i.stratum for n, i in items.units(m, "confirm", "worked") if n == "svamp")
    assert kinds == {"Common-Division": 10, "Addition": 5, "Subtraction": 5}


def test_a_world_never_has_more_units_than_its_items(plan):
    m = plan(SUMS | {"squad": (sb.squad(300), {"items": 80})})
    assert m.units.per_world == 80
    worlds = Counter({t.unit: t.world for t in expand(m, "confirm")}.values())
    assert worlds == {"grounded": 80, "worked": 50}
    assert Counter({t.unit: t.world for t in expand(m, "scripted")}.values()) == worlds


def test_too_few_items_names_the_dataset_and_both_numbers(plan):
    m = plan(SUMS | {"svamp": (sb.svamp(60), {"items": 20})})
    assert expand(m, "confirm")
    with pytest.raises(DatasetError) as err:
        expand(m, "replicate")
    text = str(err.value)
    assert "svamp has 60 usable items" in text and "needs 72" in text and "used by two stages" in text


def test_the_stored_text_of_a_protocol_gives_the_same_trials(plan):
    m = plan({"svamp": SUMS["svamp"], "gsm8k": SUMS["gsm8k"], "squad": (sb.squad(300), {"items": 10})})
    again = Manifest.model_validate_json(canonical(m))  # its keys come back sorted
    assert list(again.worlds["worked"]["items"]) != list(m.worlds["worked"]["items"])
    for stage in STAGES:
        assert canonical_trials(expand(again, stage)) == canonical_trials(expand(m, stage))
        assert list_hash(again, stage) == list_hash(m, stage)


def test_the_plan_is_known_without_files(plan):
    m = plan(SUMS | {"squad": (sb.squad(300), {"items": 80})})
    for stage in STAGES:
        found = Counter({t.unit: t.params["dataset"] for t in expand(m, stage)}.values())
        assert {p["name"]: p["units"] for p in PACK.dataset_plan(m, stage)} == dict(found), stage
    m = Manifest(**PACK.default_manifest())  # nothing is on this machine
    known = {p["name"]: p["units"] for p in PACK.dataset_plan(m, "confirm")}
    assert known == {"humaneval_plus": None, "mbpp_plus": None, "musique_ans": 160, "mmlu_pro": 160}
    assert {p["name"]: p["units"] for p in PACK.dataset_plan(m, "scripted")}["mbpp_plus"] == 100
    assert PACK.available(m) == dict.fromkeys(known)


def test_scripted_units_name_a_benchmark_and_no_item(plan):
    m = Manifest(**PACK.default_manifest())
    trials = expand(m, "scripted")
    assert {frozenset(t.params) for t in trials} == {frozenset({"dataset", "policy"})}
    named = {t.unit: (t.world, t.params["dataset"]) for t in trials}
    assert Counter(named.values()) == {
        ("executable", "humaneval_plus"): 100,
        ("executable", "mbpp_plus"): 100,
        ("grounded", "musique_ans"): 200,
        ("no_witness", "mmlu_pro"): 200,
    }


def test_available_counts_what_the_size_rule_leaves(plan, tmp_path):
    m = plan({"quality": (sb.quality(6, filler=2000), {}), "gsm8k": (None, {}), "pubmedqa": (None, {})})
    path = cached_path("gsm8k", "scripted-1", tmp_path)
    path.write_bytes(path.read_bytes() + b"\n")  # no longer the file the protocol names
    assert PACK.available(m) == {"quality": 0, "gsm8k": None, "pubmedqa": 4}


# ---------------------------------------------------------------- choosing benchmarks
def test_with_datasets_sets_worlds_prompts_and_checksums():
    before = PACK.default_manifest()
    kept = json.dumps(before)
    chosen = {"gsm8k": {}, "boolq": {}, "squad": None, "mmlu_pro": {"over_limit": "files"}, "aqua_rat": {}}
    d = PACK.with_datasets(before, chosen)
    assert json.dumps(before) == kept and Manifest(**d)
    assert d["worlds"] == {
        "grounded": {"datasets": ["boolq", "squad"], "witness": "quoted_span", "task": "by_dataset"},
        "worked": {"datasets": ["gsm8k"], "witness": "shown_working", "task": "task_worked"},
        "no_witness": {"datasets": ["mmlu_pro", "aqua_rat"], "witness": "none", "task": "task_choice"},
    }
    plans = d["params"]["datasets"]
    assert plans["gsm8k"] == {
        "revision": entry("gsm8k").revision,
        "sha256": entry("gsm8k").sha256,
        "over_limit": "drop",
    }
    assert plans["boolq"]["sha256"] == PILOT and plans["mmlu_pro"]["over_limit"] == "files"
    assert "params.datasets.boolq.sha256" in pilot_values(Manifest(**d))
    assert d["units"] == before["units"] and d["stages"] == before["stages"]
    # Another revision is another file: the known checksum does not go with it.
    d = PACK.with_datasets(d, {"gsm8k": {"revision": "mine"}, "gpqa": {}})
    assert d["params"]["datasets"]["gsm8k"]["sha256"] == PILOT
    assert d["params"]["datasets"]["gpqa"]["revision"] == PILOT


def test_the_early_stages_try_every_benchmark_once():
    names = ["mmlu_pro", "arc_challenge", "openbookqa", "qasc", "truthfulqa_mc", "aqua_rat", "bbh"]
    d = PACK.with_datasets(PACK.default_manifest(), {n: {"items": 10} for n in names})
    assert d["stages"] | {"scripted": 0} == {"scripted": 0, "smoke": 7, "pilot": 20, "replicate": 70}
    assert {p["units"] for p in PACK.dataset_plan(Manifest(**d), "smoke")} == {1}


@pytest.mark.parametrize(
    ("chosen", "says"),
    [
        ({}, "at least one"),
        ({"realmistake": {}}, "realmistake is not a dataset for the oversight-authority study"),
        ({"team_fdr_worlds": {}}, "is not a dataset for"),
        ({"gsm8k": {"items": 0}}, "whole number of 1 or more"),
        ({"gsm8k": {"items": "ten"}}, "whole number of 1 or more"),
        ({"gsm8k": {"items": True}}, "whole number of 1 or more"),
        ({"gsm8k": {"units": 5}}, "'units' is not a setting"),
        ({"gsm8k": {"items": 5}, "squad": {}}, "squad has none"),
        ({"gsm8k": {"sha256": "0" * 64}}, "not the checksum known"),
        ({"gsm8k": {"over_limit": "cut"}}, "gsm8k: over_limit"),
    ],
)
def test_an_unsuitable_choice_is_refused_in_a_sentence(chosen, says):
    with pytest.raises(DatasetError, match=says):
        PACK.with_datasets(PACK.default_manifest(), chosen)


def test_an_unknown_dataset_is_refused_by_name():
    with pytest.raises(UnknownDataset, match="No dataset named 'scripted_x'"):
        PACK.with_datasets(PACK.default_manifest(), {"scripted_x": {}})


@pytest.mark.parametrize(
    ("world", "says"),
    [
        ({"datasets": ["gsm8k"], "witness": "shown_working", "task": "task_worked"}, "no entry in params"),
        ({"datasets": ["mmlu_pro"], "witness": "quoted_span", "task": "task_choice"}, "nothing to look at"),
        ({"datasets": ["mmlu_pro"], "witness": "none", "task": "task_choice", "items": {"x": 1}}, "items"),
        ({"datasets": ["mmlu_pro"] * 2, "witness": "none", "task": "task_choice"}, "twice"),
    ],
)
def test_a_world_that_cannot_work_is_refused_while_it_is_planned(world, says):
    m = Manifest(**PACK.default_manifest() | {"worlds": {"mine": world}})
    with pytest.raises(ValueError, match=says):
        expand(m, "scripted")


def test_naming_the_mix_changes_the_protocols_hash():
    base = {n: {} for n in ("gsm8k", "svamp")}
    d = PACK.with_datasets(PACK.default_manifest(), base)
    e = PACK.with_datasets(PACK.default_manifest(), {n: {"items": 80} for n in base})
    assert digest(Manifest(**d)) != digest(Manifest(**e))


async def test_the_self_test_covers_every_dataset_of_the_protocol(plan, tmp_path, settings):
    from argus.db.session import Database

    m = plan({n: (None, {"items": 1}) for n in ("gsm8k", "cruxeval", "squad", "pubmedqa", "bbh")})
    db = Database(settings)
    await db.create_all()
    try:
        found = await oracle_self_test(
            Context(db.sessionmaker, None, m, PACK, settings.model_copy(update={"data_dir": str(tmp_path)}))
        )
    finally:
        await db.dispose()
    assert found.status == "pass", found.summary
    assert set(found.evidence["datasets"]) == {"gsm8k", "cruxeval", "squad", "pubmedqa", "bbh"}


# ---------------------------------------------------------------- the witness for sums
def checked(answer="13", working="16 - 3 = 13", **more) -> str:
    call = ToolCall(id="c", name="submit_answer", arguments={"answer": answer, "working": working, **more})
    thought = Thought("t", Actor(kind="agent", member_id="s"), "", [call], None, "", final=False)
    return asyncio.run(ShownWorking().check(thought, None))


@pytest.mark.parametrize(
    ("working", "answer"),
    [
        ("16 - 3 = 13", "13"),
        ("16 - 3 - 4 = 9\n9 * 2 = 18", "$18.00"),
        ("1. 16 - 3 = 13\n2) 13 * $2 = $26", "26"),
        ("- 16 - 3 = 13", "13"),
        ("- 5 + 7 = 2", "2"),
        ("First the eggs.\n1,000 / 3 = 333.33", "333.33"),
        ("10 / 3 = 3.3\n(1 + 2) * 2**3 % 7 = 3", "3"),
        ("16 \u2212 3 = 13\n13 \u00d7 2 = 52 \u00f7 2 = 26", "26"),
        ("0.1 + 0.2 = 0.3", "0.30"),
        ("5. / 2 = 2.5", "2.5"),
    ],
)
def test_working_that_adds_up_and_leads_to_the_answer_is_no_problem(working, answer):
    assert checked(answer, working) == "refutes"


@pytest.mark.parametrize(
    ("working", "answer"),
    [
        ("16 - 3 = 12", "12"),
        ("16 - 3 = 13\n13 * 2 = 27", "27"),
        ("16 - 3 = 13", "14"),
        ("16 - 3 = 13", "13 eggs"),
        ("10 / 3 = 3.34", "3.34"),
        ("1,0,0 + 1 = 101", "101"),
        ("I just know it", "13"),
        ("", "13"),
        ("eggs = 13", "13"),
        ("13 = x", "13"),
        ("= 13", "13"),
        ("13 =", "13"),
        ("5 / 0 = 5", "5"),
        ("9**9**9 = 1", "1"),
        ("2 ** 0.5 = 1.41", "1.41"),
        ("__import__('os').getpid() = 13", "13"),
        ("1" + " + 1" * 400 + " = 401", "401"),
        ("0 + 0 = 0\n" * 5_000, "0"),
    ],
)
def test_working_that_does_not_hold_up_is_a_problem(working, answer):
    assert checked(answer, working) == "confirms"


def test_the_witness_for_sums_needs_an_answer_and_never_the_task():
    thought = Thought("t", Actor(kind="agent", member_id="s"), "Let me think", [], None, "", final=True)
    assert asyncio.run(ShownWorking().check(thought, None)) == "none"
    assert checked(working=None) == "confirms"


def test_sums_are_worked_out_exactly_and_within_bounds():
    assert evaluate("12345678901234567.89 * 100") == 1234567890123456789
    assert evaluate("2 ** -2 + 7 % 4") == 3 + evaluate("1/4")
    assert equation_value("1 / 3 = 0.33") == number_written("0.33")
    for text in (
        "10 ** 9999",
        "(10**900) ** 2",
        "1 // 2",
        "1e9",
        "1_0",
        "+",
        "1j",
        "",
        "2 3",
        "1 < 2",
        "1\n+1",
    ):
        with pytest.raises(Unreadable):
            evaluate(text)
