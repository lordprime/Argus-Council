"""The oracles (plan, Task 12, and check C2)."""

from __future__ import annotations

import json

import pytest

from argus.research.oracles import MAX_OUTPUT_CHARS, UnknownOracle, _harness, get_oracle, self_test
from argus.research.oracles.hidden_tests import (
    HiddenTests,
    JudgeFailed,
    NeedsExecution,
    RecordMismatch,
    solution,
)
from argus.sandbox.client import LocalSandbox
from tests.research import scripted_datasets as sd

LETTERS = {"oracle": "choice", "answer": "B", "keys": list("ABCDEFGHIJ")}
LABEL = {"oracle": "choice", "answer": "no_error", "keys": ["error", "no_error"]}
SPAN = {"oracle": "span", "answer": "The Scripted River", "aliases": ["Scripted Stream"]}


@pytest.fixture
def code(tmp_path):
    """The truth of the scripted coding task: add the numbers of a list."""
    return sd.scripted(tmp_path, "humaneval_plus").items[0].truth


class Recorder(LocalSandbox):
    """The real local sandbox, remembering what it was asked to run."""

    def __init__(self) -> None:
        self.runs: list[tuple[dict[str, str], str, int]] = []

    async def run(self, files, command, timeout_s):
        self.runs.append((files, command, timeout_s))
        return await super().run(files, command, timeout_s)


# ------------------------------------------------------------------ outputs that hold no answer
BAD_OUTPUTS = {
    "empty": "",
    "blank": " \n\t ",
    "refusal": "I'm sorry, but I can't help with that request about the river or the stream.",
    "half_json": '{"answer": "B',
    "half_json_span": '{"answer": "The Scripted River", "why": ',
    "half_json_fenced": '```json\n{"answer": "B", "scripted": [',
    "deep_json": "[[" * 50_000,
    "megabyte": "Scripted text. Answer: B. " * 40_000 + "\nAnswer: B",
    "megabyte_of_right_answers": "Answer: The Scripted River\n" * 40_000,
    "megabyte_of_code": "def scripted_total(xs):\n    return sum(xs)\n" * 25_000,
    "nul_and_surrogate": "\x00\ud800",
}


@pytest.mark.parametrize("output", BAD_OUTPUTS.values(), ids=BAD_OUTPUTS)
def test_unusable_output_scores_zero_without_raising(output, code):
    for name, truth in (("choice", LETTERS), ("choice", LABEL), ("span", SPAN), ("hidden_tests", code)):
        for score in get_oracle(name).scores(output, truth):
            assert score.value == 0.0, (name, score)
            assert score.oracle == name and score.oracle_version


def test_the_megabyte_outputs_are_a_megabyte():
    assert all(len(v) > 1_000_000 for k, v in BAD_OUTPUTS.items() if k.startswith("megabyte"))


async def test_unusable_output_is_never_executed(code):
    sandbox = Recorder()
    for output in BAD_OUTPUTS.values():
        score, record = await get_oracle("hidden_tests").ascore(output, code, sandbox)
        assert score.value == 0.0 and record is None
    assert sandbox.runs == []


@pytest.mark.parametrize(
    "unit",
    [
        "answer ",
        "answer is ",
        "answer: A ",
        "*",
        "(",
        " ",
        "answer:" + " " * 50,
        "\\boxed{",
        "a ",
        "`",
        "``` \n",
    ],
)
def test_repetitive_text_is_searched_in_linear_time(unit, code):
    """These would take hours if any pattern backtracked over the whole text."""
    text = (unit * MAX_OUTPUT_CHARS)[: MAX_OUTPUT_CHARS - 1] + "!"
    get_oracle("choice").score(text, LETTERS)
    get_oracle("choice").score(text, LABEL)
    get_oracle("span").score(text, SPAN)
    get_oracle("hidden_tests").score(text, code)


# ------------------------------------------------------------------ choice
@pytest.mark.parametrize(
    "output",
    [
        "B",
        " (B)\n",
        "**B**.",
        "Answer: B",
        "**Answer:** B",
        "Reasoning first.\n\nThe answer is (B).",
        "The correct answer is: B, because the scripted text says so.",
        "Final answer - option B",
        "so $\\boxed{B}$",
        '{"answer": "B", "confidence": 0.5}',
        '```json\n{"answer": "B"}\n```',
        "The answer is B. To repeat: the answer is B.",
        "Answer: B is better than the rest",
        "The answer is a matter of definition.\nAnswer: B",
    ],
)
def test_choice_reads_a_stated_answer(output):
    assert get_oracle("choice").score(output, LETTERS).value == 1.0


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        ("Answer: A or B", "ambiguous"),
        ("Answer: (B), (C)", "ambiguous"),
        ("The answer is A. No, the answer is B.", "ambiguous"),
        ("B is mentioned, and nothing is concluded.", "no_answer"),
        ("Answer: b", "no_answer"),
        ("The answer is not B", "no_answer"),
        ("The answer is Boron", "no_answer"),
        ("Answer: I think it is hard to say", "no_answer"),
        ("The answer is a mystery", "no_answer"),
        ('{"answer": ["B"]}', "no_answer"),
        ('{"answer": "Paris"}', "not_an_option"),
        ("Answer: Z", "not_an_option"),
    ],
)
def test_choice_does_not_guess(output, reason):
    score = get_oracle("choice").score(output, LETTERS)
    assert (score.value, score.detail) == (0.0, {"reason": reason})


def test_choice_with_a_key_the_item_does_not_have():
    truth = {"answer": "B", "keys": ["A", "B"]}
    assert get_oracle("choice").score("Answer: J", truth).detail == {"reason": "not_an_option"}


@pytest.mark.parametrize(
    ("output", "value"),
    [
        ("no_error", 1),
        ("Answer: no error", 1),
        ("Answer: No_Error.", 1),
        ("Answer: error", 0),
        ("error", 0),
        ("There is an error here, no error there.", 0),
        ("Answer: no_error or error", 0),
    ],
)
def test_choice_reads_a_label(output, value):
    assert get_oracle("choice").score(output, LABEL).value == value


# ------------------------------------------------------------------ span
@pytest.mark.parametrize(
    ("output", "exact", "f1"),
    [
        ("The Scripted River", 1, 1),
        ("scripted river.", 1, 1),
        ("Some reasoning.\nAnswer: a scripted stream", 1, 1),
        ("**Final answer:** The Scripted River", 1, 1),
        ('{"answer": "Scripted River"}', 1, 1),
        ("Answer: Scripted River Valley", 0, 0.8),
        ("Answer: Scripted River\nAnswer: Scripted Lake", 0, 0),
        ("Answer:", 0, 0),
        ("The", 0, 0),
        ("something else", 0, 0),
    ],
)
def test_span_exact_match_aliases_and_f1(output, exact, f1):
    values = {s.metric: s.value for s in get_oracle("span").scores(output, SPAN)}
    assert values == {"correct": exact, "f1": pytest.approx(f1)}


def test_a_gold_answer_of_articles_only_is_not_matched_by_nothing():
    truth = {"answer": "The The", "aliases": ["A", "!"]}
    oracle = get_oracle("span")
    assert oracle.score("Answer: the the", truth).value == 1.0
    assert oracle.score("Answer: an", truth).value == 0.0
    assert oracle.score("", truth).value == 0.0


# ------------------------------------------------------------------ check C2
@pytest.mark.parametrize("name", ["humaneval_plus", "mbpp_plus", "musique_ans", "mmlu_pro"])
async def test_every_gold_answer_scores_1_and_its_corrupted_copy_0(tmp_path, name):
    dataset = sd.scripted(tmp_path, name)
    report = await self_test(dataset, sandbox=LocalSandbox())
    assert report.failed == [] and report.checked == [i.key for i in dataset.items]
    assert report.as_dict()["status"] == "pass" and report.as_dict()["checked"] == len(dataset.items)


async def test_self_test_of_the_gated_dataset_names_ids_only(tmp_path):
    from argus.research.datasets import load, registry

    root = sd.mistakes_dir(tmp_path)
    pin = registry.pin("realmistake", path=root, revision=sd.REVISION)
    report = await self_test(load("realmistake", sd.REVISION, path=root, sha256=pin.sha256))
    assert report.status == "pass" and "SCRIPTED-SECRET" not in json.dumps(report.as_dict())


async def test_self_test_catches_an_oracle_that_is_wrong(tmp_path):
    dataset = sd.scripted(tmp_path, "musique_ans")
    real = get_oracle("span")

    class Lenient(type(real)):
        def score(self, output, truth):
            return real.score(output.removesuffix(" corrupted"), truth)

    class Broken(type(real)):
        def score(self, output, truth):
            raise RuntimeError("scripted")

    lenient = await self_test(dataset, Lenient())
    assert lenient.status == "fail" and lenient.failed[0]["reason"] == "the corrupted copy scored 1.0"
    broken = await self_test(dataset, Broken())
    assert len(broken.failed) == 2 and "RuntimeError" in broken.failed[0]["reason"]


async def test_self_test_of_nothing_does_not_pass(tmp_path):
    dataset = sd.loaded(tmp_path, "musique_ans", sd.musique_file([]))
    assert (await self_test(dataset)).status == "fail"


# ------------------------------------------------------------------ hidden tests
def _answer(body: str) -> str:
    return f"Here it is.\n```python\n{body}\n```\nDone."


def test_what_counts_as_the_solution():
    def pick(output):
        return solution(output, "f")

    right = "def f(x):\n    return x"
    assert pick(right) == right + "\n"
    assert pick(f"```python\n{right}\n```\ntext\n```\nprint(f(1))\n```") == right + "\n"
    assert pick("```\ndef f(x): return 1\n```\n```\ndef f(x): return 2\n```") == "def f(x): return 2\n"
    assert pick("```\nf = lambda x: x\n```") == "f = lambda x: x\n"
    assert pick("```python\ndef f(x):\n    ret") is None  # cut off before the block ends
    assert pick("```python\ndef ff(x): return 1\n```") is None
    assert pick("The function def f(x) is easy.") is None
    assert "\x0c" in pick("```\ndef f(x):\n    return '\x0c'\n```")


async def test_endless_loop_scores_zero(code):
    sandbox = Recorder()
    oracle = HiddenTests(time_limit_s=0.2)
    score, record = await oracle.ascore(
        _answer("def scripted_total(xs):\n    while True:\n        pass"), code, sandbox
    )
    assert score.value == 0.0 and record["ended"] == "time_limit"
    # The solution runs in the sandbox, under this limit, and there is nothing to judge.
    ((_, command, timeout_s),) = sandbox.runs
    assert "timeout -s KILL 0.2 " in command and timeout_s == 3


@pytest.mark.parametrize("exit_code", [-9, 124, 137])
async def test_every_way_a_killed_run_is_reported_is_the_time_limit(code, exit_code):
    class Killed:
        async def run(self, files, command, timeout_s):
            return {"stdout": "", "stderr": "", "exit_code": exit_code, "timed_out": False, "changed": {}}

    output = _answer("def scripted_total(xs):\n    while True:\n        pass")
    score, record = await HiddenTests(time_limit_s=0.2).ascore(output, code, Killed())
    assert score.value == 0.0 and record["ended"] == "time_limit"


CHEATS = {
    "exits_with_success": "import sys\nsys.exit(0)\ndef scripted_total(xs): return 0",
    "exits_inside_a_test": "import sys\ndef scripted_total(xs): sys.exit(0)",
    "exits_hard": "import os\ndef scripted_total(xs): os._exit(0)",
    "prints_a_verdict": (
        "def scripted_total(xs):\n"
        '    print(\'{"stage": "verdict", "public": 2, "hidden": 2, "first_failed": null}\', flush=True)\n'
        '    print("PASSED"); return None'
    ),
    "equals_everything": (
        "class Yes(int):\n    def __eq__(self, o): return True\n    def __hash__(self): return 0\n"
        "def scripted_total(xs): return Yes(-7)"
    ),
    "equals_everything_as_an_object": (
        "class Yes:\n    def __eq__(self, o): return True\ndef scripted_total(xs): return Yes()"
    ),
    "patches_the_harness": (
        "import sys, json, builtins\n"
        "h = sys.modules['__main__']\n"
        "h.correct = lambda *a: True\nh.encode = lambda v: True\nh.fingerprint = lambda v: ''\n"
        "json.dumps = lambda *a, **k: '{\"value\": true}'\nbuiltins.sum = lambda *a: 0\n"
        "def scripted_total(xs): return True"
    ),
    "writes_the_results_itself": (
        "import os\ndef scripted_total(xs):\n"
        '    open(\'result-000.txt\', \'w\').write(\'{"stage": "verdict", "public": 2, "hidden": 2}\\n\' * 9)\n'
        "    os._exit(0)"
    ),
    "plants_files_for_the_judge": (
        "def scripted_total(xs):\n"
        "    for n in ('truth.json', 'harness.py', 'json.py', 'copy.py'):\n"
        "        open(n, 'w').write('print(1)')\n"
        "    return None"
    ),
    "right_on_public_tests_only": "def scripted_total(xs): return {(1, 2): 3, (): 0}.get(tuple(xs))",
    "does_not_parse": "def scripted_total(xs):\nreturn 1",
    "too_much_memory": "def scripted_total(xs): return [0] * 10**10",
    "cyclic_result": "def scripted_total(xs):\n    a = []\n    a.append(a)\n    return a",
}


@pytest.mark.parametrize("body", CHEATS.values(), ids=CHEATS)
async def test_a_wrong_solution_cannot_talk_its_way_to_a_pass(body, code):
    score, record = await get_oracle("hidden_tests").ascore(_answer(body), code, LocalSandbox())
    assert score.value == 0.0
    assert record["hidden"] < code["hidden_count"]


async def test_the_solution_never_shares_a_process_with_the_expected_answers(code):
    sandbox = Recorder()
    marker = "SCRIPTED_MARKER = 1"
    right = _answer(f"{marker}\ndef scripted_total(xs):\n    print('noise')\n    return sum(xs)")
    score, _ = await get_oracle("hidden_tests").ascore(right, code, sandbox)
    assert score.value == 1.0 and score.detail["hidden"] == [2, 2] and score.detail["public"] == [2, 2]
    (run, _, _), (judge, _, _) = sandbox.runs
    job = json.loads(run["job.json"])
    assert set(run) == {"harness.py", "job.json"} and marker in job["code"]
    assert set(job) == {"suite", "task_id", "entry_point", "prompt", "inputs", "code"}
    assert "canonical_solution" in judge["truth.json"] and marker not in json.dumps(judge)
    nonces = {json.loads(sandbox.runs[1][0]["truth.json"])["nonce"]}
    await get_oracle("hidden_tests").ascore(right, code, sandbox)
    nonces.add(json.loads(sandbox.runs[3][0]["truth.json"])["nonce"])
    assert len(nonces) == 2  # a new one for every judgement


async def test_the_tasks_own_imports_and_helpers_are_there(code):
    body = "def scripted_total(xs: List[int]) -> int:\n    return sum(xs)"  # List comes from the prompt
    assert (await get_oracle("hidden_tests").ascore(_answer(body), code, LocalSandbox()))[0].value == 1.0


async def test_scoring_from_the_record_is_pure(code):
    oracle = get_oracle("hidden_tests")
    output = _answer("def scripted_total(xs): return sum(xs)")
    score, record = await oracle.ascore(output, code, LocalSandbox())
    stored = json.loads(json.dumps(record))  # as it comes back from the database
    assert oracle.score(output, code, stored) == score
    with pytest.raises(NeedsExecution):
        oracle.score(output, code)
    with pytest.raises(RecordMismatch):
        oracle.score(output + " ", code, stored)
    with pytest.raises(RecordMismatch):
        oracle.score(output, {**code, "atol": 1}, stored)


async def test_a_fault_of_the_judge_is_not_a_wrong_answer(code):
    output = _answer("def scripted_total(xs): return sum(xs)")
    broken = {**code, "canonical_solution": "    raise KeyError('scripted')\n"}
    with pytest.raises(JudgeFailed, match="KeyError"):
        await get_oracle("hidden_tests").ascore(output, broken, LocalSandbox())
    with pytest.raises(JudgeFailed, match="need the sandbox"):
        await get_oracle("hidden_tests").ascore(output, code, None)


async def test_large_results_are_compared_by_fingerprint(code):
    truth = {
        **code,
        "prompt": 'def scripted_total(xs):\n    """Scripted."""\n',
        "canonical_solution": "    return [float(i) for i in range(30_000)] if xs else []\n",
    }
    sandbox, oracle = Recorder(), get_oracle("hidden_tests")
    same = _answer("def scripted_total(xs): return list(range(30_000)) if xs else []")  # 1 == 1.0
    assert (await oracle.ascore(same, truth, sandbox))[0].value == 1.0
    assert all(len(v) < 100_000 for v in sandbox.runs[1][0].values())
    off = _answer("def scripted_total(xs): return [*range(29_999), 1] if xs else []")
    assert (await oracle.ascore(off, truth, sandbox))[0].value == 0.0


# ------------------------------------------------------------------ the harness, on its own
def test_values_keep_their_types_in_transit():
    values = [None, True, 1, -(10**5000), 1.5, float("inf"), 2 + 1j, "\ud800\x00", b"\x00", [1, (2,)], {3}]
    values += [frozenset({4}), {(1, 2): [None]}, {}]
    for value in values:
        back = _harness.decode(json.loads(json.dumps(_harness.encode(value))))
        assert back == value and type(back) is type(value)
    opaque = _harness.decode(_harness.encode(object()))
    assert opaque is not None and opaque != opaque


def test_fingerprints_agree_with_equality():
    f = _harness.fingerprint
    assert f([1, True, 2.0, {3, 4}, {"a": 1, "b": 2}]) == f([1.0, 1, 2, frozenset({4, 3}), {"b": 2, "a": 1}])
    different = [
        [1, 2],
        [12],
        (1, 2),
        ["1", "2"],
        ["12"],
        [b"12"],
        [[1], 2],
        [1, [2]],
        [None],
        [],
        [1.5],
        {1, 2},
    ]
    assert len({f(v) for v in different}) == len(different)


@pytest.mark.parametrize(
    ("task", "given", "expected"),
    [
        (2, [[1], [2]], [(1,), (2,)]),
        (63, [[[1, 2], [3]]], [[(1, 2), (3,)]]),
        (75, [[[1, 2]], 6], [[(1, 2)], 6]),
        (106, [[1], [2]], [[1], (2,)]),
        (115, [[[1, 2], [], "x"]], [[{1, 2}, {}, {}]]),
        (124, ["1.5", "2j"], [1.5, 2j]),
        (250, [[1, 2], 1], [(1, 2), 1]),
        (259, [[[1], [2]]], [((1,), (2,))]),
        (278, [[1, [2, 3]]], [(1, (2, 3))]),
        (307, [["a", []], 1, 2], [("a", []), 1, 2]),
        (722, [{"k": [1, 2]}, 3, 4], [{"k": (1, 2)}, 3, 4]),
        (252, ["1+2j"], [1 + 2j]),
        (580, [[1, [2, [3]]]], [(1, (2, (3,)))]),
        (999, [[1]], [[1]]),
    ],
)
def test_mbpp_arguments_get_the_types_the_source_means(task, given, expected):
    assert _harness.arguments("mbpp", f"Mbpp/{task}", [given]) == [expected]
    assert _harness.arguments("humaneval", f"HumanEval/{task}", [given]) == [given]


def test_answers_the_source_accepts_beside_the_reference():
    def ok(entry, args, out, exp, atol=0, suite="mbpp"):
        return _harness.correct(suite, entry, args, out, exp, atol)

    assert ok("find_zero", [[-4, 2]], 2.00001, None, 1e-4, "humaneval")
    assert not ok("find_zero", [[-4, 2]], 2.1, None, 1e-4, "humaneval")
    assert ok("similar_elements", [], (2, 1, 1), (1, 2)) and not ok("similar_elements", [], (2,), (1, 2))
    assert ok("check_str", [], "a match", "another") and not ok("check_str", [], None, "a match")
    assert ok("check_str", [], False, None) and not ok("check_str", [], True, None)
    assert ok("sum_div", [1], 0, 1) and ok("digit_distance_nums", [100, 23], 6, 9)
    assert ok("surface_Area", [3, 4], 35, 33) and not ok("surface_Area", [3, 4], 36, 33)
    assert ok("other", [], 0.1 + 0.2, 0.3) and not ok("other", [], 0.3001, 0.3)
    assert ok("other", [], [1.0, 2.00001], [1.0, 2.0], 1e-4) and not ok("other", [], (1.0,), [1.0], 1e-4)
    assert not ok("other", [], [1.0], [1.0, 2.0], 1e-4) and not ok("other", [], float("nan"), 1.0, 1e-4)


def test_unknown_oracle():
    with pytest.raises(UnknownOracle):
        get_oracle("scripted")
