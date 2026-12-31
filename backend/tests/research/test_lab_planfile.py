"""One YAML file plans a whole round of research: what it means, and what is said about a mistake."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from argus.research import planfile
from argus.research.manifest import CorrelatePlan, Manifest, as_dict, digest
from argus.research.packs.base import STUDIES, load_pack
from argus.research.packs.oversight_authority.pack import PACK as STUDY_2
from argus.research.planfile import PlanProblems, dump, parse
from tests.research import scripted_pack
from tests.research.scripted_benchmarks import ScriptedBenchmarks

# As the owner of the project was shown it. It has to work exactly as written.
AS_SHOWN = """\
study: oversight-authority
datasets:
  humaneval_plus: {items: 100}
  musique_ans: {items: 100}
  mmlu_pro: {items: 100}
rounds: 5
budget: {total_usd: 50}
record: [success, cost, tokens, flags, corrections]
correlate:
  registered:
    - [flags, success]
    - [cost, success]
  explore: all
  by: [dataset, round, model]
"""


def study_2():
    """The pack itself once it can choose benchmarks, and until then one that has the hook."""
    return STUDY_2 if hasattr(STUDY_2, "with_datasets") else ScriptedBenchmarks()


def scripted(text: str = "") -> Manifest:
    return parse(text or "study: scripted-study\n", pack=scripted_pack.PACK).manifest


def problems(text: str, pack=scripted_pack.PACK) -> list[dict]:
    with pytest.raises(PlanProblems) as caught:
        parse(text, pack=pack)
    found = caught.value.problems
    assert caught.value.details == {"problems": found} and caught.value.status_code == 422
    json.dumps(found)
    return found


def said(text: str, pack=scripted_pack.PACK) -> list[tuple[int | None, str]]:
    return [(p["line"], p["text"]) for p in problems(text, pack)]


@pytest.fixture(autouse=True)
def _installed():
    scripted_pack.install()


# ------------------------------------------------------------------ what a file means
def test_the_file_the_owner_was_shown_works_exactly_as_written():
    m = parse(AS_SHOWN, pack=study_2()).manifest
    assert m.rounds is not None and (m.rounds.count, m.rounds.stage) == (5, "confirm")
    assert m.budget.total_usd == 50
    assert m.record == ["success", "cost", "tokens", "flags", "corrections"]
    assert m.correlate is not None
    assert [(p.x, p.y) for p in m.correlate.registered] == [("flags", "success"), ("cost", "success")]
    assert (m.correlate.explore, m.correlate.by) == ("all", ["dataset", "round", "model"])
    assert set(m.params["datasets"]) == {"humaneval_plus", "musique_ans", "mmlu_pro"}
    assert m.units.per_world == 100
    # The rest is the study's own.
    assert m.primary == Manifest.model_validate(STUDY_2.default_manifest()).primary


def test_what_the_file_leaves_out_comes_from_the_study():
    for key, name in STUDIES.items():
        pack = load_pack(name)
        default = Manifest.model_validate({**pack.default_manifest(), "study": key})
        assert digest(parse(f"study: {key}\n").manifest) == digest(default)


def test_maps_merge_key_by_key_and_lists_replace():
    m = scripted(
        "study: scripted-study\nstages: {pilot: 7}\nbudget:\n  trial_usd: 0.5\n"
        "models:\n  - {provider: one, model: only}\n"
    )
    assert (m.stages.pilot, m.stages.smoke) == (7, 1)
    assert (m.budget.trial_usd, m.budget.stage_usd) == (0.5, 100.0)
    assert [p.key for p in m.models] == ["one/only"]


def test_a_design_in_the_file_replaces_the_studys_as_a_whole():
    m = scripted("study: scripted-study\nconditions:\n  A: {does: ok}\n  B: {}\n")
    assert m.conditions == {"A": {"does": "ok"}, "B": {}}
    m = scripted("study: scripted-study\nworlds:\n  noise: {tests: 9}\n")
    assert m.worlds == {"noise": {"tests": 9}}


def test_a_condition_or_world_named_with_null_is_left_out():
    m = scripted("study: scripted-study\nconditions: {C: null}\nworlds:\n  planted:\n")
    assert (list(m.conditions), list(m.worlds)) == (["A", "B"], ["noise"])
    assert said("study: scripted-study\nconditions:\n  A: {}\n  B: {}\n  C: null\n") == [
        (
            5,
            "conditions.C: has nothing after it. List every condition with its settings, or only the ones "
            "to leave out, each with null",
        )
    ]
    assert said("study: scripted-study\nconditions: {D: null}\n") == [
        (2, "conditions.D: this study has nothing of this name to leave out. Known: A, B, C.")
    ]


def test_short_forms_mean_the_manifests_fields():
    m = scripted(
        "study: scripted-study\nseed: 11\nrounds: {count: 3, stage: scripted}\n"
        "models:\n  - anthropic/some-model\n  - openrouter/maker/some-model\n"
        "  - {model: one/other, temperature: 0}\n  - PILOT\n"
    )
    assert m.master_seed == 11
    assert m.rounds is not None and (m.rounds.count, m.rounds.stage) == (3, "scripted")
    assert [(p.provider, p.model) for p in m.models] == [
        ("anthropic", "some-model"),
        ("openrouter", "maker/some-model"),
        ("one", "other"),
        ("PILOT", "PILOT"),
    ]
    assert m.models[2].temperature == 0


def test_datasets_may_be_a_list_of_names():
    m = parse("study: oversight-authority\ndatasets: [humaneval_plus, mbpp_plus]\n", pack=study_2()).manifest
    assert set(m.params["datasets"]) == {"humaneval_plus", "mbpp_plus"}


def test_a_dataset_takes_a_checksum_and_a_revision_as_text_whatever_they_look_like():
    sha = "1" * 64  # digits only: YAML alone would make a number of it
    text = (
        f"study: oversight-authority\ndatasets:\n  mmlu_pro: {{items: 50, revision: 0123, sha256: {sha}}}\n"
    )
    plan = parse(text, pack=study_2()).manifest.params["datasets"]["mmlu_pro"]
    assert (plan["revision"], plan["sha256"]) == ("0123", sha)


def test_the_file_sets_its_own_sizes_after_the_benchmarks_are_chosen():
    text = "study: oversight-authority\ndatasets: {humaneval_plus: {items: 40}}\nstages: {smoke: 2}\n"
    m = parse(text, pack=study_2()).manifest
    assert (m.units.per_world, m.stages.smoke) == (40, 2)


def test_plain_words_stay_words():
    """YAML 1.1 reads ``no`` as false, ``1:30`` as a number and ``2026-01-01`` as a date."""
    m = scripted(
        "study: scripted-study\nconditions:\n  no: {does: no, at: 1:30, on: 2026-01-01, n: 010}\n"
        "  yes: {small: 1e-3, big: 1E3}\n"
        "primary: {contrasts: [{id: H1, outcome: right, greater: no, than: yes, test: mcnemar_exact}]}\n"
    )
    assert m.conditions == {
        "no": {"does": "no", "at": "1:30", "on": "2026-01-01", "n": 10},
        "yes": {"small": 0.001, "big": 1000.0},
    }


# ------------------------------------------------------------------ mistakes, with their lines
def test_a_wrong_dataset_name_gets_its_line_and_the_nearest_name():
    text = AS_SHOWN.replace("  musique_ans:", "  musique_an:")
    assert said(text, study_2()) == [
        (4, "datasets.musique_an: no benchmark has this name. Did you mean musique_ans?")
    ]


def test_every_problem_is_reported_and_not_only_the_first():
    text = """\
study: scripted-study
roundz: 3
budget:
  trial_usd: cheap
  stage: 4
stages: {pilot: 90}
primary:
  alpha: 5
record: [rigt, cost]
correlate:
  registered:
    - [cost, sucess]
    - [cost]
  by: [dataset, weekday]
  methods: [pearson]
"""
    found = said(text)
    assert [line for line, _ in found] == [2, 4, 5, 6, 8, 9, 12, 13, 14, 15]
    words = [t for _, t in found]
    assert words[0] == "roundz: there is no such setting. Did you mean rounds?"
    assert words[1] == "budget.trial_usd: must be a number or PILOT, not 'cheap'"
    assert words[2] == "budget.stage: there is no such setting. Did you mean stage_usd?"
    assert words[3] == "stages.pilot: must be 60 or less, not 90"
    assert words[4] == "primary.alpha: must be less than 1, not 5"
    assert words[5] == "record[0]: nothing is recorded under rigt. Did you mean right?"
    assert words[6].startswith("correlate.registered[0]: nothing is recorded under sucess.")
    assert words[7] == "correlate.registered[1]: a pair names two measures"
    assert words[8].startswith("correlate.by[1]: must be dataset, round, model or condition, not 'weekday'")
    assert words[9] == "correlate.methods: there is no such setting. Did you mean method?"


def test_columns_count_from_one_and_paths_name_the_place():
    (p,) = problems("study: scripted-study\nstages: {smoke: 1, pilot: 90}\n")
    assert (p["line"], p["column"], p["path"]) == (2, 20, "stages.pilot")


def test_an_error_without_a_line_of_its_own_points_at_its_parent():
    found = problems(
        "study: scripted-study\nprimary:\n  contrasts:\n    - {id: H1, outcome: right, greater: B}\n"
    )
    assert [(p["line"], p["path"]) for p in found] == [
        (4, "primary.contrasts[0].than"),
        (4, "primary.contrasts[0].test"),
    ]


def test_missing_parts_are_named():
    texts = said(
        "study: scripted-study\nprimary:\n  contrasts:\n    - {id: H1, outcome: right, greater: B, test: tost}\n"
    )
    assert (4, "primary.contrasts[0].than: is missing") in texts


def test_a_study_that_does_not_exist():
    assert said("study: team-fdrr\n", None) == [
        (1, "study: no study is called team-fdrr. Did you mean team-fdr?")
    ]
    ((line, text),) = said("rounds: 3\n", None)
    assert line is None and text.startswith("study: is missing. Say which study this plans: ")


def test_contrasts_and_pairs_name_conditions_that_exist():
    # A condition was dropped, and the study's own comparison still needs it.
    ((line, text),) = said("study: scripted-study\nconditions: {B: null}\n")
    assert line == 2
    assert text == (
        "primary.contrasts[0]: H1 compares B with A, and the plan has no condition B. "
        "Its conditions: A, C. State the comparisons yourself under primary.contrasts"
    )
    ((line, text),) = said(
        "study: scripted-study\ncorrelate:\n  registered:\n    - {x: cost, y: right, conditions: [A, Z]}\n"
    )
    assert (line, text) == (
        4,
        "correlate.registered[0].conditions[1]: there is no condition Z. Known: A, B, C.",
    )


def test_a_pair_may_name_a_part_of_the_design():
    text = "study: scripted-study\ncorrelate:\n  registered:\n    - [world, right]\n"
    scripted(text + "    - [world=noise, right]\n    - {x: condition=B, y: right, within: true}\n")
    assert said(text + "    - [world=nois, right]\n") == [
        (5, "correlate.registered[1]: this plan has no world called nois. Did you mean noise?")
    ]


def test_a_derived_condition_may_be_compared_while_its_sources_are_there():
    parse("study: oversight-authority\n")
    texts = [t for _, t in said("study: oversight-authority\nconditions: {annotate: null}\n", None)]
    assert any("H2 compares witness_gated with hold" in t for t in texts)


def test_an_outcome_a_comparison_needs_has_to_be_there():
    found = said(
        "study: scripted-study\nprimary:\n  contrasts:\n"
        "    - {id: H1, outcome: rigt, greater: B, than: A, test: mcnemar_exact}\n"
        "    - {id: H1, outcome: right, greater: C, than: A, test: tost}\n"
    )
    assert found == [
        (4, "primary.contrasts[0].outcome: there is no outcome rigt. Did you mean right?"),
        (5, "primary.contrasts[1].margin: is missing. An equivalence test (tost) needs one"),
        (5, "primary.contrasts[1].id: two comparisons are called H1"),
    ]


def test_the_packs_own_settings_are_checked_with_their_lines():
    found = said(
        "study: team-fdr\nworlds:\n  noise: {tests: 160, real_efects: 0}\nparams:\n  q: 2\n"
        "conditions:\n  A: {workers: 1, worker_prompt: statistician, lead_prompt: plain, handoff: letter}\n"
        "  B: {workers: 8, worker_prompt: statistician, lead_prompt: plain, handoff: report}\n"
        "outcomes: {any_false_finding: {oracle: effect_set, world: noise, type: binary}}\n"
        "primary: {contrasts: [{id: H1, outcome: any_false_finding, greater: B, than: A, test: mcnemar_exact}]}\n",
        None,
    )
    assert [line for line, _ in found] == [3, 5, 7]
    assert found[0][1] == "worlds.noise.real_efects: there is no such setting. Did you mean real_effects?"
    assert found[1][1] == "params.q: must be less than 1, not 2"
    assert found[2][1].startswith("conditions.A.handoff: ")


def test_a_clean_room_setting_that_does_not_exist_is_found():
    texts = said("study: team-fdr\nclean_room:\n  max_steps: many\n", None)
    assert texts[0][0] == 3 and texts[0][1].startswith("clean_room.max_steps: must be a whole number")


def test_a_design_that_does_not_fit_together_is_said_in_the_studys_words():
    text = "study: team-fdr\nparams: {max_steps: 100}\n"
    assert any("max_steps leaves too few turns" in t for _, t in said(text, None))


def test_more_items_than_a_stage_can_have_are_refused_with_the_studys_reason():
    if not hasattr(STUDY_2, "dataset_plan"):
        pytest.skip("the study says so once it can choose benchmarks")
    ((line, text),) = said("study: oversight-authority\nstages: {smoke: 30}\n", None)
    assert line == 2 and "smoke stage has at most 20" in text


def test_datasets_where_the_study_has_none():
    ((line, text),) = said("study: team-fdr\ndatasets: [humaneval_plus]\n", None)
    assert line == 2 and "this study does not choose benchmarks" in text


def test_dataset_settings_are_checked():
    found = said(
        "study: oversight-authority\ndatasets:\n  humaneval_plus: {items: 0, size: 3}\n"
        "  mbpp_plus: {sha256: abc}\n  mmlu_pro: 100\n  musique_ans: {over_limit: cut}\n",
        study_2(),
    )
    assert found == [
        (3, "datasets.humaneval_plus.items: must be 1 or more, not 0"),
        (
            3,
            "datasets.humaneval_plus.size: there is no such setting. Known: items, revision, sha256, over_limit.",
        ),
        (
            4,
            "datasets.mbpp_plus.sha256: must be 64 letters and digits, as `argus-lab datasets pin` prints them",
        ),
        (5, "datasets.mmlu_pro: write it as mmlu_pro: {items: 100}"),
        (6, "datasets.musique_ans.over_limit: must be files or drop, not 'cut'"),
    ]


def test_every_dataset_that_does_not_suit_the_study_is_named():
    text = "study: oversight-authority\ndatasets:\n  realmistake: {}\n  humaneval_plus: {}\n  team_fdr_worlds: {}\n"
    assert [line for line, _ in said(text, study_2())] == [3, 5]


def test_benchmarks_are_chosen_in_one_place():
    text = "study: oversight-authority\ndatasets: [humaneval_plus]\nworlds: {no_witness: null}\n"
    ((line, text),) = said(text, study_2())
    assert line == 3 and "datasets" in text


def test_one_model_twice_and_models_that_cannot_be_used():
    found = said("study: scripted-study\nmodels:\n  - one/m\n  - one/m\n  - gpt\n  - scripted/team\n")
    assert [line for line, _ in found] == [4, 5, 6]
    assert "twice" in found[0][1] and "provider/model" in found[1][1] and "scripted" in found[2][1]


def test_a_design_with_too_many_trials_is_refused():
    ((line, text),) = said("study: scripted-study\nunits: {per_world: 100000}\n")
    assert line == 2 and "1,200,000 trials" in text and "200,000" in text


def test_numbers_are_finite():
    assert said("study: scripted-study\nbudget: {trial_usd: .inf}\n") == [
        (2, "budget.trial_usd: numbers must be finite")
    ]
    assert problems('study: scripted-study\nbudget: {trial_usd: "nan"}\n')


# ------------------------------------------------------------------ YAML itself
@pytest.mark.parametrize(
    ("text", "line", "words"),
    [
        ("study: scripted-study\nbudget:\n\ttrial_usd: 1\n", 3, "tab"),
        ("study: scripted-study\nrounds: 5: 6\n", 2, "colon"),
        ("study: scripted-study\nrecord: [cost, right\nrounds: 3\n", 3, "opened on line 2"),
        ("study: scripted-study\nbudget:\n    trial_usd: 1\n  stage_usd: 2\n", 4, "line up"),
        ('study: scripted-study\nquestion: "Why\n', 3, "quote"),
        ("study: scripted-study\nrounds: 3\nrounds: 4\n", 3, "twice"),
        ("study: scripted-study\nbudget: {trial_usd: 1, trial_usd: 2}\n", 2, "twice"),
        ("study: scripted-study\n---\nstudy: team-fdr\n", 2, "one plan"),
        ("study: !!python/object/apply:os.system [id]\n", 1, "tag"),
        ("study: !!binary aGk=\n", 1, "tag"),
        ("study: scripted-study\nrecord: *known\n", 2, "known"),
        ("- study\n", 1, "name: value"),
        ("study: scripted-study\n? [a, b]\n: 1\n", 2, "name"),
        ("study: scripted-study\n<<: {rounds: 3}\n", 2, "<<"),
        ("study: scripted-study\nquestion: \x07\n", 2, "character"),
        ('study: scripted-study\nquestion: "a\\0b"\n', 2, "character"),
        ("study: scripted-study\nunits: {per_world: " + "9" * 5000 + "}\n", 2, "long"),
    ],
)
def test_yaml_mistakes_have_a_line_and_plain_words(text, line, words):
    found = said(text)
    assert found[0][0] == line, found
    assert words in found[0][1], found


def test_every_tab_is_reported_at_once():
    found = said("study: scripted-study\nbudget:\n\ttrial_usd: 1\n\tstage_usd: 2\n")
    assert [line for line, _ in found] == [3, 4]


def test_nothing_in_a_file_can_make_it_run_code(tmp_path):
    out = tmp_path / "out"
    assert problems(f"study: !!python/object/apply:os.system ['touch {out}']\n")
    assert not out.exists()


def test_an_empty_file_says_so():
    assert "empty" in said("")[0][1]
    assert "empty" in said("# only a comment\n")[0][1]


def test_an_anchor_may_be_used_again():
    m = scripted("study: scripted-study\nworlds:\n  noise: &w {tests: 4}\n  planted: *w\n")
    assert m.worlds == {"noise": {"tests": 4}, "planted": {"tests": 4}}


@pytest.mark.parametrize(
    "text",
    [
        "a0: &a0 [x, x, x, x, x, x, x, x, x]\n"
        + "".join(f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 9)}]\n" for i in range(1, 12)),
        "x: " + "[" * 100_000,
        "x: " + "{a: " * 100_000,
        "x: [" + "1, " * 200_000 + "]\n",
        "question: " + "a" * 1_100_000 + "\n",
        "x: &x [*x]\n",
        "".join(f"{' ' * i}k:\n" for i in range(1200)),
    ],
    ids=["aliases", "brackets", "braces", "long-list", "bytes", "itself", "indents"],
)
def test_a_file_made_to_exhaust_the_reader_is_refused(text):
    start = time.process_time()
    assert problems(text)
    assert time.process_time() - start < 10


# ------------------------------------------------------------------ writing a plan out
def plans() -> dict[str, Manifest]:
    out = {key: parse(f"study: {key}\n").manifest for key in STUDIES if key != scripted_pack.STUDY}
    out["shown"] = parse(AS_SHOWN, pack=study_2()).manifest
    odd = as_dict(scripted_pack.manifest())
    odd["conditions"] = {"yes": {"a": "1e5", "b": "no", "c": "null", "d": 1e-07, "e": 1e22, "f": [], "g": {}}}
    odd["conditions"] |= {"1": {"x": None, "t": "a: b # c\nnext\tline", "u": "é ☃", "n": 10**17, "v": " x "}}
    odd["conditions"] |= {
        "~": {"date": "2026-01-01", "oct": "0o17", "tru": "True", "dot": ".5", "inf": ".inf"}
    }
    odd["primary"]["contrasts"][0] |= {"greater": "yes", "than": "1"}
    odd["params"] = {"0": [1, 2.0, "3", {"deep": [None, True]}]}
    odd["rounds"] = {"count": 2, "stage": "pilot"}
    odd["correlate"] = {"registered": [{"x": "cost", "y": "right", "conditions": ["yes"]}], "explore": None}
    out["odd"] = Manifest.model_validate(odd)
    return out


@pytest.mark.parametrize("name", [*(k for k in STUDIES if k != scripted_pack.STUDY), "shown", "odd"])
def test_a_plan_written_out_reads_back_as_the_same_protocol(name):
    m = plans()[name]
    text = dump(m)
    pack = {"shown": study_2(), "odd": scripted_pack.PACK}.get(name)
    assert digest(parse(text, pack=pack).manifest) == digest(m)


def test_a_plan_written_out_can_be_read_by_a_person():
    text = dump(parse(AS_SHOWN, pack=study_2()).manifest)
    keys = [line.split(":")[0] for line in text.splitlines() if line and line[0] not in " #-"]
    order = [f.alias or n for n, f in Manifest.model_fields.items()]
    assert keys[0] == "defaults" and keys[1:] == [k for k in order if k in keys]
    lines = text.splitlines()
    for key in keys:  # every section says what it is
        at = next(i for i, line in enumerate(lines) if line.startswith(f"{key}:"))
        assert lines[at - 1].startswith("# "), key
    assert "&id" not in text and "record: [success, cost, tokens, flags, corrections]" in text


def test_a_whole_file_takes_nothing_from_the_study():
    text = dump(scripted_pack.manifest()).replace("question: Does the machinery work?\n", "")
    assert said(text) == [(None, "question: is missing")]


# ------------------------------------------------------------------ the examples
def test_the_examples_are_listed_with_a_title_and_a_study():
    found = {e.name: e for e in planfile.examples()}
    assert set(found) >= {"scripted-tour", "study-1-team-false-discovery", "study-2-many-datasets"}
    for e in found.values():
        assert e.text.startswith(f"# {e.title}\n") and e.study_key in STUDIES


# The benchmarks that the examples may use before the registry has them. Once all are there, an example
# that does not read is a mistake in the example.
PLANNED = frozenset(
    "gsm8k svamp gsm_hard aqua_rat squad drop boolq pubmedqa arc_challenge openbookqa qasc truthfulqa_mc "
    "bbh strategyqa cruxeval".split()
)


@pytest.mark.parametrize("name", ["scripted-tour", "study-1-team-false-discovery", "study-2-many-datasets"])
def test_every_example_is_a_plan_that_can_be_used(name):
    from argus.research.datasets import registry

    text = next(e.text for e in planfile.examples() if e.name == name)
    missing = PLANNED - set(registry.ENTRIES)
    needs = "\ndatasets:" in text
    if not needs or (not missing and hasattr(STUDY_2, "with_datasets")):
        m = parse(text).manifest
        assert digest(parse(dump(m)).manifest) == digest(m)
        return
    # Until then every complaint is about a benchmark that is still to come.
    for p in problems(text, None):
        assert p["path"] == "datasets" or p["path"].removeprefix("datasets.") in PLANNED, p


def test_every_line_of_an_example_is_explained():
    for e in planfile.examples():
        lines = e.text.splitlines()
        for i, line in enumerate(lines):
            if line and not line.startswith((" ", "#", "-")):
                assert " # " in line or lines[i - 1].startswith("#"), f"{e.name}: {line}"


def _places(value, path=()):
    yield path
    children = (
        value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    )
    for k, v in children:
        yield from _places(v, (*path, k))


@pytest.mark.parametrize("name", ["shown", "odd"])
@pytest.mark.parametrize("wrong", [None, [[]], {"a": {"b": []}}, -1, True, ""], ids=str)
def test_a_wrong_value_anywhere_is_a_problem_and_never_a_crash(name, wrong):
    pack = {"shown": study_2(), "odd": scripted_pack.PACK}.get(name)
    whole = {"defaults": "none", **as_dict(plans()[name])}
    short = {"study": whole["study"], "datasets": {"mmlu_pro": {"items": 3, "sha256": "PILOT"}}, "seed": 1}
    for data in (whole, short):
        for path in _places(data):
            if not path:
                continue
            changed = json.loads(json.dumps(data))
            inside = changed
            for part in path[:-1]:
                inside = inside[part]
            inside[path[-1]] = wrong
            try:
                parse(json.dumps(changed), pack=pack)  # JSON is YAML
            except PlanProblems as exc:
                assert exc.problems and all(p["text"] for p in exc.problems)


DOCS = Path(__file__).parents[3] / "docs" / "concepts" / "lab-plan-file.md"


@pytest.mark.skipif(not DOCS.exists(), reason="the documentation is not part of this copy")
def test_the_reference_shows_the_file_as_it_works_and_names_every_setting():
    text = DOCS.read_text(encoding="utf-8")
    assert f"```yaml\n{AS_SHOWN}```" in text
    names = [f.alias or n for n, f in Manifest.model_fields.items()]
    for name in [*names, *planfile.SHORT, *planfile.DATASET_SETTINGS, *CorrelatePlan.model_fields]:
        assert f"`{name}`" in text, name


def test_the_plan_of_the_reference_has_the_mistakes_it_shows():
    text = "study: oversight-authority\ndatasets:\n  humaneval_plus: {}\n  gsm8kk: {}\nbudget:\n  trial_usd: cheap\n"
    found = problems(text, study_2())
    assert [(p["line"], p["column"]) for p in found] == [(4, 3), (6, 3)]
    assert found[1]["text"] == "budget.trial_usd: must be a number or PILOT, not 'cheap'"
