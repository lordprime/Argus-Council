"""The benchmarks beyond the plan's four: their parsers on scripted rows of each documented format, their
place in the study, and the two oracles they brought."""

from __future__ import annotations

import json

import httpx
import pytest

from argus.research.datasets import DatasetError, DatasetFormatError, SizeRule, catalogue, registry
from argus.research.datasets.choices import shuffled
from argus.research.datasets.registry import ENTRIES, LEFT_OUT, entry
from argus.research.oracles import get_oracle, self_test
from argus.research.packs.oversight_authority.pack import PACK
from tests.research import scripted_benchmarks as sb
from tests.research import scripted_datasets as sd
from tests.research.test_oracles import BAD_OUTPUTS

NEW = [e.name for e in registry.for_study("oversight-authority") if e.name in sb.FILES]
SIX = ("humaneval_plus", "mbpp_plus", "musique_ans", "mmlu_pro")


# ------------------------------------------------------------------ all of them
def test_every_benchmark_of_the_study_has_scripted_rows():
    assert {e.name for e in registry.for_study("oversight-authority")} == {*sb.FILES, *SIX}
    assert len(NEW) >= 16


@pytest.mark.parametrize("name", NEW)
async def test_a_benchmark_loads_and_its_oracle_passes_the_self_test(tmp_path, name):
    dataset = sb.loaded(tmp_path, name)
    assert dataset.items and dataset.oracle == entry(name).oracle
    found = await self_test(dataset)
    assert found.status == "pass", found.failed
    assert {i.truth["oracle"] for i in dataset.items} == {dataset.oracle}


@pytest.mark.parametrize("name", NEW)
def test_nothing_that_gives_the_answer_away_is_shown(tmp_path, name):
    dataset = sb.loaded(tmp_path, name)
    for view in dataset.views():
        text = dataset.describe(view)
        shown = json.dumps(view.input) + text.description + json.dumps(text.files) + view.stratum
        assert "SECRET" not in shown and "junk" not in shown
        assert view.input["question" if "question" in view.input else "code"][:8] in text.description


@pytest.mark.parametrize("name", NEW)
def test_every_benchmark_fits_its_world(tmp_path, name):
    e, view = entry(name), sb.loaded(tmp_path, name).views()[0]
    assert e.task in PACK.prompts() and e.witness == catalogue.WITNESS[e.world]
    assert ("paragraphs" in view.input) == (e.world == "grounded")
    assert e.oracle == "number" if e.world == "worked" else e.oracle in ("span", "choice", "literal")


def test_the_catalogue_says_where_everything_comes_from():
    for e in ENTRIES.values():
        assert e.licence_url.startswith("https://") and e.source.startswith(("https://", "Generated"))
        for address in (e.url, *(url for _, url in e.files)):
            assert address is None or address.startswith("https://") or e.name == "hotpotqa"
        assert not (e.gated and e.fetchable)
        if e.sha256:  # pinned: the address names the revision, or the file has no other version
            assert len(e.sha256) == 64
        if e.revision and len(e.revision) == 40 and e.name != "mmlu_pro":
            assert all(e.revision in u for u in ([e.url] if e.url else [u for _, u in e.files]))
    for name in ("mmlu_pro", "musique_ans", "hotpotqa", "boolq", "gpqa"):  # never hashed by us
        assert entry(name).sha256 is None
    assert not set(LEFT_OUT) & set(ENTRIES) and all(len(why) > 5 for why in LEFT_OUT.values())
    assert {"math", "swe_bench", "gaia", "hle", "simpleqa", "commonsenseqa"} <= set(LEFT_OUT)


# ------------------------------------------------------------------ one by one
def items(tmp_path, name, content=None):
    dataset = sb.loaded(tmp_path, name, content)
    return {i.key: i for i in dataset.items}, {e["item"]: e["reason"] for e in dataset.excluded}, dataset


def test_gold_numbers_are_plain_digits(tmp_path):
    assert items(tmp_path, "gsm8k")[0]["gsm8k/0001"].truth == {"oracle": "number", "answer": "1003"}
    kept, left, _ = items(tmp_path, "gsm_hard")
    assert [i.truth["answer"] for i in kept.values()] == ["-9867630", "3244047.1", "0.5"]
    assert "more than 4 decimals" in left["gsm_hard/0003"]
    kept, _, dataset = items(tmp_path, "svamp")
    assert kept["svamp/chal-1"].stratum == kept["svamp/chal-2"].stratum == "Common-Division"
    text = dataset.describe(dataset.views()[0]).description
    assert text == "Scripted: 0 children sat on a bus. How many sat there?\n"


def test_drop_takes_every_annotators_answer_and_leaves_lists_out(tmp_path):
    kept, left, _ = items(tmp_path, "drop")
    assert kept["drop0"].truth == {"oracle": "span", "answer": "3", "aliases": ["4"]}
    assert kept["drop2"].truth["answer"] == "3 March 1901" and kept["drop1"].stratum == "nfl"
    assert "several spans" in left["drop3"]


def test_squad_accepts_the_other_annotators_and_shows_one_paragraph(tmp_path):
    kept, _, dataset = items(tmp_path, "squad")
    assert kept["squad0"].truth["aliases"] == ["the Owl 0"] and kept["squad1"].stratum == "Scripted_1"
    assert dataset.describe(kept["squad0"].view("squad")).description == (
        "Question: Scripted who 0?\n\nParagraphs:\n\n[1] Scripted 0\nOwl 0 hunts at night.\n"
    )


def test_grounded_labels_and_letters_are_offered_before_the_text(tmp_path):
    kept, _, dataset = items(tmp_path, "pubmedqa")
    text = dataset.describe(kept["pubmedqa/7002"].view("pubmedqa")).description
    assert "Answer with one of: yes, no, maybe\n\nParagraphs:\n\n[1] AIM\n" in text
    assert kept["pubmedqa/7002"].truth["answer"] == "maybe"
    kept, _, dataset = items(tmp_path, "quality")
    assert kept["q_1"].truth["answer"] == "B" and kept["q_1"].stratum == "hard"
    assert "Options:\n(A) option 0" in dataset.describe(kept["q_1"].view("quality")).description
    assert items(tmp_path, "boolq")[0]["boolq/0002"].truth["answer"] == "yes"


def test_a_long_article_falls_to_the_size_rule(tmp_path):
    dataset = sb.loaded(tmp_path, "quality", sb.quality(filler=2000))
    assert dataset.apply(SizeRule(over_limit="drop")).dropped == 4
    filed = dataset.apply(SizeRule(over_limit="files"))
    text = filed.describe(filed.views()[0])
    assert "(A) option 0" in text.description and list(text.files) == ["paragraphs/01.txt"]


def test_options_that_a_source_lists_right_one_first_are_put_in_a_fixed_order(tmp_path):
    kept, _, _ = items(tmp_path, "truthfulqa_mc", sb.truthfulqa(60))
    for i, item in enumerate(kept.values()):
        assert item.input["options"][ord(item.truth["answer"]) - 65] == f"right {i}"
    letters = [i.truth["answer"] for i in kept.values()]
    assert all(5 <= letters.count(k) <= 30 for k in "ABCD")  # not all in one place
    assert shuffled("k", ["a", "b", "c"]) == shuffled("k", ["a", "b", "c"])
    again, _, _ = items(tmp_path, "truthfulqa_mc", sb.truthfulqa(60))
    assert again == kept


def test_exams_with_numbered_options_get_letters(tmp_path):
    kept, _, _ = items(tmp_path, "arc_challenge")
    assert kept["arc/Scripted_0"].truth == {"oracle": "choice", "answer": "C", "keys": list("ABCD")}
    assert len(items(tmp_path, "qasc")[0]["qasc/Scripted_1"].truth["keys"]) == 8


def test_items_without_one_right_answer_are_listed(tmp_path):
    row = json.loads(sb.aqua(1))
    twice = row | {"options": ["A)4", "B)4", "C)5"], "correct": "A"}
    wrong = row | {"correct": "Z"}
    kept, left, _ = items(tmp_path, "aqua_rat", sd.lines([row, twice, wrong]))
    assert list(kept) == ["aqua_rat/0001"]
    assert "two letters" in left["aqua_rat/0002"] and "not one of the options" in left["aqua_rat/0003"]
    two = [
        {"question": "?", "mc1_targets": {"a": 1, "b": 1}},
        {"question": "?", "mc1_targets": {"": 0, "b": 1}},
    ]
    _, left, _ = items(tmp_path, "truthfulqa_mc", sb.as_json(two))
    assert "exactly one" in left["truthfulqa/0001"] and "empty" in left["truthfulqa/0002"]


def test_bbh_reads_letters_and_labels_and_says_the_form(tmp_path):
    kept, left, dataset = items(tmp_path, "bbh")
    assert kept["bbh/snarks/001"].truth == {"oracle": "choice", "answer": "B", "keys": ["A", "B"]}
    assert "not one of the options" in left["bbh/snarks/002"]
    text = dataset.describe(kept["bbh/boolean_expressions/001"].view("bbh")).description
    assert text.endswith("Answer with one of: True, False\n")
    kept, left, _ = items(tmp_path, "bbh_numbers")
    assert kept["bbh/multistep_arithmetic_two/001"].truth["answer"] == "-8"
    assert "twice" in left["bbh/object_counting/002"]


def test_strategyqa_is_read_from_both_files(tmp_path):
    kept, _, _ = items(tmp_path, "strategyqa")
    assert {k: i.truth["answer"] for k, i in kept.items()} == {
        "strategyqa/s0": "no", "strategyqa/s1": "yes", "strategyqa/s2": "no", "strategyqa/s3": "yes",
    }  # fmt: skip


def test_cruxeval_wants_a_literal(tmp_path):
    kept, left, _ = items(tmp_path, "cruxeval", sb.cruxeval(("[1]", "print(1)")))
    assert list(kept) == ["cruxeval/sample_0"] and "not a Python literal" in left["cruxeval/sample_1"]


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("gsm8k", b"{half"),
        ("svamp", b'{"a": 1}'),
        ("svamp", b"[" * 100_000),
        ("squad", b'{"data": [{}]}'),
        ("drop", b"PK\x03\x04 broken"),
        ("drop", sb.zipped("other.json", b"{}")),
        ("quality", b"not a zip"),
        ("qasc", b"not a tar"),
        ("qasc", sb.tarred("train.jsonl", b"")),
        ("gpqa", b"a,b\n1,2"),
        ("gpqa", b"\xff\xfe\x00"),
    ],
)
def test_an_unreadable_file_is_a_clear_error(tmp_path, name, content):
    with pytest.raises(DatasetFormatError, match=rf"{name}|field"):
        sb.loaded(tmp_path, name, content)


@pytest.mark.parametrize("name", ["gpqa", "arc_challenge", "openbookqa"])
def test_items_that_may_not_be_passed_on_leave_as_id_and_hash(tmp_path, name):
    dataset = sb.loaded(tmp_path, name)
    assert dataset.gated and all(set(r) == {"dataset", "item", "sha256"} for r in dataset.export())
    assert "stratum" in sb.loaded(tmp_path, "qasc").export()[0]


# ------------------------------------------------------------------ fetching
def client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_several_files_come_together_or_not_at_all(tmp_path):
    e, content = entry("bbh_numbers"), sb.FILES["bbh_numbers"]()
    asked, steps = [], []

    def serve(request):
        asked.append(str(request.url))
        return httpx.Response(200, content=content[request.url.path.split("/")[-1]])

    def half(request):
        return serve(request) if "multistep" in request.url.path else httpx.Response(503)

    with pytest.raises(DatasetError, match="HTTP 503"):
        registry.fetch(e.name, data_dir=tmp_path, client=client(half))
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]
    plan = sb.place(tmp_path / "other", e.name)
    asked.clear()
    found = registry.pin(
        e.name, data_dir=tmp_path, client=client(serve), progress=lambda done, total: steps.append(done)
    )
    assert found.sha256 == plan["sha256"] and asked == [url for _, url in e.files]
    assert steps == sorted(steps) and steps[-1] == found.size
    (tmp_path / "lab/datasets/bbh_numbers" / e.revision / "object_counting.json").unlink()
    with pytest.raises(DatasetError, match=r"has no object_counting.json, one of its 2 files"):
        registry.pin(e.name, data_dir=tmp_path)


def test_a_source_that_sends_another_file_leaves_nothing_behind(tmp_path):
    def serve(request):
        return httpx.Response(200, content=b"changed", headers={"content-length": "7"})

    seen = []
    found = registry.fetch(
        "gsm8k", data_dir=tmp_path, client=client(serve), progress=lambda *step: seen.append(step)
    )
    assert found.known is False and seen == [(7, 7)]
    assert "was not kept" in registry.not_the_file(found)
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]
    # A file that was there before is a person's own business: named, and not touched.
    sb.place(tmp_path, "gsm8k", revision=entry("gsm8k").revision)
    found = registry.fetch("gsm8k", data_dir=tmp_path)
    assert found.known is False and "Remove" in registry.not_the_file(found)
    assert registry.on_machine(entry("gsm8k"), tmp_path) == found.size


def test_a_gated_file_is_only_ever_supplied(tmp_path):
    def offline(request):
        raise AssertionError("fetched")

    for token in (None, "scripted-token"):
        with pytest.raises(DatasetError, match=r"Accept its terms .* get gpqa_diamond.csv"):
            registry.fetch("gpqa", revision="a" * 40, data_dir=tmp_path, client=client(offline), token=token)
    path = tmp_path / "mine.csv"
    path.write_bytes(sb.gpqa())
    found = registry.fetch("gpqa", revision="mine-1", path=path, data_dir=tmp_path)
    assert found.known is None and registry.on_machine(entry("gpqa"), tmp_path) == path.stat().st_size


# ------------------------------------------------------------------ the oracles: a number
def number(output, answer="1234.5"):
    return get_oracle("number").score(output, {"oracle": "number", "answer": answer})


@pytest.mark.parametrize(
    "output",
    [
        "1234.5",
        " 1,234.50\n",
        "$1,234.5",
        "$1234.5$",
        "Answer: 1234.5",
        "Reasoning, with 12 numbers.\n**Final answer:** $1,234.50",
        "Answer: 1,234.5\nChecked.\nAnswer: 1234.500",
        "\\boxed{1234.5}",
        "Answer: $\\boxed{1,234.5}$",
        "2469/2",
        '{"answer": 1234.5}',
        '{"answer": "$1,234.50"}',
    ],
)
def test_number_reads_one_number(output):
    assert number(output).value == 1.0


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        ("Answer: 1234.5\nAnswer: 1234", "ambiguous"),
        ("Answer: 1234.5 or 1234", "not_a_number"),
        ("Answer: 1234.5 dollars", "not_a_number"),
        ("It is 1234.5", "not_a_number"),
        ("1,23,4.5", "not_a_number"),
        ("1e3", "not_a_number"),
        ("5/0", "not_a_number"),
        ("9" * 1000, "not_a_number"),
        ('{"result": 1234.5}', "no_answer"),
    ],
)
def test_number_without_one_clear_number_scores_zero(output, reason):
    score = number(output)
    assert (score.value, score.detail) == (0.0, {"reason": reason})


def test_number_is_exact():
    assert number("1234.49").value == number("-1234.5").value == 0.0
    assert number("50%", "50").value == number("-3", "-3").value == number("\u22123", "-3").value == 1.0
    assert number("-$3", "-3").value == number("$-3", "-3").value == number(".5", "0.5").value == 1.0
    assert number("3.33", "10").value == 0.0 and number("0", "0").value == 1.0


# ------------------------------------------------------------------ the oracles: a Python value
def literal(output, answer):
    return get_oracle("literal").score(output, {"oracle": "literal", "answer": answer}).value


@pytest.mark.parametrize(
    ("output", "answer"),
    [
        ("[1, 2]", "[1,2]"),
        ("Answer: {'b': 2, 'a': [1]}", "{'a': [1], 'b': 2}"),
        ("```python\n'x y'\n```", "'x y'"),
        ("`None`", "None"),
        ('{"answer": 1}', "{'answer': 1}"),
        ("Thinking.\nAnswer: (1,)\nAnswer: (1, )", "(1,)"),
        ("{1, 2}", "{2, 1}"),
    ],
)
def test_literal_reads_one_value(output, answer):
    assert literal(output, answer) == 1.0


@pytest.mark.parametrize(
    ("output", "answer"),
    [
        ("True", "1"),
        ("1.0", "1"),
        ("[True]", "[1]"),
        ("{True: 'a'}", "{1: 'a'}"),
        ("(1, 2)", "[1, 2]"),
        ("x y", "'x y'"),
        ("Answer: 1\nAnswer: 2", "1"),
        ("f(1)", "1"),
        ("__import__('os').getcwd()", "1"),
        ("It is 1", "1"),
        ("[" * 9_000, "[]"),
        ("-" * 9_000 + "1", "1"),
    ],
)
def test_literal_is_exact_and_runs_nothing(output, answer):
    assert literal(output, answer) == 0.0


@pytest.mark.parametrize("output", BAD_OUTPUTS.values(), ids=BAD_OUTPUTS)
def test_unusable_output_scores_zero_without_raising(output):
    for name, answer in (("number", "7"), ("literal", "'B'")):
        for score in get_oracle(name).scores(output, {"oracle": name, "answer": answer}):
            assert score.value == 0.0 and score.oracle == name and score.oracle_version == "1"
