"""Loading, pinning and handling of the benchmarks (plan, Task 12)."""

from __future__ import annotations

import dataclasses
import gc
import gzip
import json
from types import FunctionType, ModuleType

import httpx
import pytest
from sqlalchemy import select

from argus.api.schemas import RunIn
from argus.db.base import Base
from argus.db.session import Database
from argus.research.datasets import (
    DESCRIPTION_LIMIT,
    ChecksumMismatch,
    DatasetConflict,
    DatasetError,
    DatasetFormatError,
    Item,
    ItemView,
    NotPinned,
    SizeRule,
    UnknownDataset,
    evalplus,
    load,
    registry,
    store_dataset,
    stratified_sample,
)
from argus.research.manifest import Manifest
from argus.research.tables import LabCheck, LabDataset, LabItem
from tests.research import scripted_datasets as sd


@pytest.fixture
async def db(settings):
    database = Database(settings)
    await database.create_all()
    async with database.sessionmaker() as s:
        yield s
    async with database.engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await database.dispose()


def client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


# ------------------------------------------------------------------ what a prompt builder gets
def _reachable(root) -> list:
    """Everything ``root`` leads to, short of classes, modules and functions."""
    seen, queue = {}, [root]
    while queue:
        value = queue.pop()
        if id(value) in seen or isinstance(value, type | ModuleType | FunctionType):
            continue
        seen[id(value)] = value
        queue.extend(gc.get_referents(value))
    return list(seen.values())


def test_item_view_does_not_reach_the_truth(tmp_path):
    for name in ("humaneval_plus", "musique_ans", "mmlu_pro"):
        dataset = sd.scripted(tmp_path, name)
        for item, view in zip(dataset.items, dataset.views(), strict=True):
            assert [f.name for f in dataclasses.fields(view)] == ["dataset", "key", "stratum", "input"]
            assert not hasattr(view, "truth") and not hasattr(view, "__dict__")
            assert "truth" not in repr(view) and "truth" not in str(dataclasses.asdict(view))
            reached = {id(v) for v in _reachable(view)}
            assert id(item) not in reached and id(item.truth) not in reached
            view.input["added"] = 1  # a copy: a prompt builder cannot change the item either
            assert "added" not in item.input


def test_item_view_of_a_stored_row_reads_the_input_column_only():
    class Row:
        item_key, stratum, input = "scripted/1", "law", {"question": "scripted"}

        @property
        def truth(self):
            raise AssertionError("the truth was read")

    assert ItemView.from_row(Row(), "mmlu_pro").input == {"question": "scripted"}


@pytest.mark.parametrize("given", [{"answer": "B"}, {"paragraphs": [{"text": "x", "is_supporting": True}]}])
def test_input_with_an_answer_field_is_refused(given):
    with pytest.raises(DatasetFormatError, match="answer fields"):
        Item("scripted/1", "", given, {"oracle": "choice"})


def test_item_text_stays_out_of_repr(tmp_path):
    dataset = sd.scripted(tmp_path, "musique_ans")
    assert "Scripted River" not in repr(dataset) + repr(dataset.items) + repr(dataset.views())


# ------------------------------------------------------------------ revision and checksum
def test_checksum_mismatch_stops_the_load(tmp_path, monkeypatch):
    path = tmp_path / "scripted.gz"
    path.write_bytes(sd.humaneval_file())

    def never(files):
        raise AssertionError("the content was read before the checksum was verified")

    unread = dataclasses.replace(registry.ENTRIES["humaneval_plus"], parse=never)
    monkeypatch.setitem(registry.ENTRIES, "humaneval_plus", unread)
    with pytest.raises(ChecksumMismatch, match="It was not read"):
        load("humaneval_plus", "v0.1.10", path=path)  # against the checksum pinned in the code
    with pytest.raises(ChecksumMismatch, match="It was not read"):
        load("humaneval_plus", sd.REVISION, path=path, sha256="0" * 64)  # against the manifest's


def test_manifest_cannot_replace_a_pinned_checksum(tmp_path):
    path = tmp_path / "scripted.gz"
    path.write_bytes(sd.humaneval_file())
    with pytest.raises(ChecksumMismatch, match="not the one pinned here"):
        load("humaneval_plus", "v0.1.10", path=path, sha256=sd.sha(sd.humaneval_file()))


@pytest.mark.parametrize("name", ["musique_ans", "mmlu_pro"])
def test_unpinned_dataset_is_refused_with_instructions(tmp_path, name):
    def offline(request):
        raise AssertionError("an unpinned dataset must not be fetched by load()")

    entry = registry.entry(name)
    with pytest.raises(NotPinned) as err:
        load(name, entry.revision, data_dir=tmp_path, client=client(offline))
    assert f"argus-lab datasets pin {name}" in str(err.value)
    assert f"params.datasets.{name}.sha256" in str(err.value)


def test_unknown_and_generated_datasets_are_refused():
    with pytest.raises(UnknownDataset, match="humaneval_plus"):
        load("scripted_unknown", "1")
    with pytest.raises(DatasetError, match="generated by its study pack"):
        load("team_fdr_worlds", "generated")


def test_pin_computes_what_load_accepts(tmp_path):
    path = tmp_path / "scripted.zip"
    path.write_bytes(sd.musique_file())
    pin = registry.pin("musique_ans", path=path)
    assert (pin.sha256, pin.known) == (sd.sha(sd.musique_file()), None)
    assert f'params.datasets.musique_ans.sha256 = "{pin.sha256}"' in str(pin)
    assert len(load("musique_ans", "v1.0", path=path, sha256=pin.sha256).items) == 2
    assert registry.pin("humaneval_plus", path=path).known is False


def test_download_is_checked_cached_and_whole(tmp_path):
    data = sd.musique_file()
    calls = []

    def serve(request):
        calls.append(str(request.url))
        return httpx.Response(200, content=data, headers={"content-type": "application/zip"})

    pin = registry.pin("musique_ans", data_dir=tmp_path, client=client(serve))
    again = load("musique_ans", "v1.0", sha256=pin.sha256, data_dir=tmp_path, client=client(serve))
    assert again.sha256 == sd.sha(data) and calls == [registry.entry("musique_ans").url]
    folder = tmp_path / "lab" / "datasets" / "musique_ans" / "v1.0"
    assert [p.name for p in folder.iterdir()] == ["musique_v1.0.zip"]


@pytest.mark.parametrize(
    ("response", "match"),
    [
        (httpx.Response(200, content=b"x" * 2000), "passed the limit"),
        (httpx.Response(503), "HTTP 503"),
        (httpx.Response(200, html="<p>scripted</p>"), "sent a web page"),
        (httpx.Response(302, headers={"location": "http://scripted.test/x"}), "without TLS"),
    ],
)
def test_bad_download_leaves_nothing_behind(tmp_path, monkeypatch, response, match):
    small = dataclasses.replace(registry.entry("mmlu_pro"), max_bytes=1000)
    monkeypatch.setitem(registry.ENTRIES, "mmlu_pro", small)

    def serve(request):
        return response if request.url.scheme == "https" else httpx.Response(200, content=b"x")

    with pytest.raises(DatasetError, match=match):
        registry.pin("mmlu_pro", data_dir=tmp_path, client=client(serve))
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


def test_revision_cannot_leave_the_cache_folder(tmp_path):
    for revision in ("../../etc", "/etc", ".hidden", "a/b"):
        with pytest.raises(DatasetError, match="is not a revision"):
            load("mmlu_pro", revision, sha256="0" * 64, data_dir=tmp_path)


# ------------------------------------------------------------------ parsing
def test_evalplus_hidden_tests_exist_in_truth_only(tmp_path):
    dataset = sd.scripted(tmp_path, "humaneval_plus")
    item = dataset.items[0]
    assert json.loads(item.truth["public_inputs"]) == [[[1, 2]], [[]]]
    assert json.loads(item.truth["hidden_inputs"]) == [[[41417, 5]], [[-1, 1]]]  # the repeat is public
    view = dataset.views()[0]
    seen = json.dumps(view.input) + dataset.describe(view).description
    assert "41417" not in seen and "return sum" not in seen
    assert view.input["public_tests"].endswith("check(scripted_total)\n")


def test_evalplus_items_that_cannot_be_scored_are_listed(tmp_path):
    dataset = sd.scripted(tmp_path, "mbpp_plus")
    assert [i.key for i in dataset.items] == ["Mbpp/2"]
    assert dataset.excluded == (
        {"item": "Mbpp/9004", "reason": "the source has no added tests for this task"},
    )
    row = {**sd.SCRIPTED_HUMANEVAL[0], "task_id": "HumanEval/32"}
    dataset = sd.loaded(tmp_path, "humaneval_plus", sd.humaneval_file([row]))
    assert dataset.items == () and dataset.excluded[0]["reason"] == evalplus.UNUSABLE["HumanEval/32"]


def test_malformed_rows_are_listed_not_guessed(tmp_path):
    good = sd.SCRIPTED_HUMANEVAL[0]
    rows = [good, good, {**good, "task_id": "HumanEval/9003", "base_input": "none"}, {"task_id": 7}]
    dataset = sd.loaded(tmp_path, "humaneval_plus", sd.humaneval_file(rows))
    assert [i.key for i in dataset.items] == ["HumanEval/9001"]
    assert [(e["item"], e["reason"]) for e in dataset.excluded] == [
        ("HumanEval/9001", "duplicate id in the source file"),
        ("HumanEval/9003", "field 'base_input' is missing or has the wrong type"),
        ("7", "field 'task_id' is missing or has the wrong type"),
    ]


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("humaneval_plus", b"not gzip"),
        ("humaneval_plus", gzip.compress(b'{"half": ')),
        ("humaneval_plus", gzip.compress(b"[" * 200_000)),
        ("humaneval_plus", sd.humaneval_file()[:-20]),
        ("musique_ans", b"PK\x03\x04 broken"),
        ("mmlu_pro", b"PAR1 broken PAR1"),
        ("mmlu_pro", sd.parquet_file([{"scripted": 1}])),
    ],
)
def test_unreadable_file_is_a_clear_error(tmp_path, name, data):
    with pytest.raises(DatasetFormatError):
        sd.loaded(tmp_path, name, data)


def test_a_folder_without_benchmark_files_is_a_clear_error(tmp_path):
    with pytest.raises(DatasetError, match="no benchmark file"):
        registry.pin("realmistake", path=tmp_path, revision=sd.REVISION)


def test_unpacked_size_is_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(evalplus, "MAX_UNPACKED", 100)
    with pytest.raises(DatasetFormatError, match="unpacks to more than 100"):
        sd.scripted(tmp_path, "humaneval_plus")


def test_musique_keeps_the_answer_and_its_place_out_of_the_input(tmp_path):
    dataset = sd.scripted(tmp_path, "musique_ans")
    item = dataset.items[0]
    assert set(item.input) == {"question", "paragraphs"}
    assert item.input["paragraphs"][1] == {"title": "Scripted Two", "text": "It is The Scripted River."}
    assert item.truth["aliases"] == ["Scripted Stream"] and item.truth["supporting"] == [2]
    assert "scripted middle step" not in json.dumps(item.input)
    assert [i.stratum for i in dataset.items] == ["2hop", "3hop"]
    # The one file the Lab uses is accepted without the archive around it.
    assert sd.loaded(tmp_path, "musique_ans", sd.lines(sd.SCRIPTED_MUSIQUE)).items == dataset.items


def test_mmlu_pro_items(tmp_path):
    bad = {**sd.SCRIPTED_MMLU[0], "question_id": 9100, "answer": "C"}
    dataset = sd.loaded(tmp_path, "mmlu_pro", sd.parquet_file([*sd.SCRIPTED_MMLU, bad]))
    assert len(dataset.items) == 20 and dataset.excluded[0]["item"] == "mmlu_pro/9100"
    item = dataset.items[1]
    assert item.truth == {"oracle": "choice", "answer": "B", "keys": ["A", "B", "C", "D"]}
    text = dataset.describe(item.view("mmlu_pro")).description
    assert "(D) scripted option 3" in text and "(E)" not in text


# ------------------------------------------------------------------ the size limit
def _manifest(params: dict) -> Manifest:
    return Manifest.model_validate(
        {
            "study": "oversight-authority",
            "pack": {"name": "oversight_authority", "version": "1"},
            "base_commit": "scripted",
            "master_seed": 1,
            "question": "scripted",
            "models": [{"provider": "scripted", "model": "team"}],
            "worlds": {},
            "units": {"per_world": 1},
            "conditions": {},
            "outcomes": {},
            "primary": {"alpha": 0.05, "contrasts": []},
            "params": params,
        }
    )


def test_items_over_the_limit_are_excluded_by_the_manifests_rule_and_listed(tmp_path):
    rule = SizeRule.from_manifest(
        _manifest({"datasets": {"musique_ans": {"over_limit": "drop"}}}), "musique_ans"
    )
    dataset = sd.scripted(tmp_path, "musique_ans").apply(rule)
    assert [i.key for i in dataset.items] == ["2hop__9_1"]
    assert [e["item"] for e in dataset.excluded] == ["3hop1__9_2"]
    assert "over the limit of 20000" in dataset.excluded[0]["reason"]


def test_items_over_the_limit_can_be_sent_as_workspace_files(tmp_path):
    plan = {"over_limit": "files", "reserve": 500, "sha256": "0" * 64}
    rule = SizeRule.from_manifest(_manifest({"datasets": {"musique_ans": plan}}), "musique_ans")
    dataset = sd.scripted(tmp_path, "musique_ans").apply(rule)
    assert dataset.as_files == ("3hop1__9_2",) and dataset.excluded == ()
    short, long = (dataset.describe(v) for v in dataset.views())
    assert short.files == {} and "It is The Scripted River." in short.description
    assert len(long.description) <= 19_500 and "Nothing here." not in long.description
    assert list(long.files) == ["paragraphs/01.txt", "paragraphs/02.txt"]
    assert "It is 1999." in long.files["paragraphs/02.txt"]


def test_an_item_that_is_too_long_even_as_files_is_listed(tmp_path):
    dataset = sd.scripted(tmp_path, "musique_ans").apply(SizeRule(over_limit="files", limit=60))
    assert dataset.items == () and "also with its long parts" in dataset.excluded[1]["reason"]


def test_size_rule_has_no_default():
    with pytest.raises(DatasetError, match=r"params.datasets.musique_ans.over_limit"):
        SizeRule.from_manifest(_manifest({}), "musique_ans")
    with pytest.raises(DatasetError, match="not a valid size rule"):
        SizeRule.from_manifest(_manifest({"datasets": {"mmlu_pro": {"over_limit": "cut"}}}), "mmlu_pro")


def test_the_limit_is_the_one_a_run_enforces():
    RunIn(topic="scripted", description="x" * DESCRIPTION_LIMIT)
    with pytest.raises(ValueError, match="at most"):
        RunIn(topic="scripted", description="x" * (DESCRIPTION_LIMIT + 1))


# ------------------------------------------------------------------ sampling by discipline
def test_stratified_sample_is_seeded_and_ignores_order(tmp_path):
    items = list(sd.scripted(tmp_path, "mmlu_pro").items)
    drawn = stratified_sample(items, 10, seed=7)
    for other in (items[::-1], items[7:] + items[:7]):
        assert stratified_sample(other, 10, seed=7) == drawn
    assert stratified_sample(items, 10, seed=8) != drawn
    assert len({i.key for i in drawn}) == 10


def test_stratified_sample_keeps_each_disciplines_share(tmp_path):
    items = sd.scripted(tmp_path, "mmlu_pro").items  # 12 law, 6 math, 2 history

    def counts(n, allocation="proportional"):
        drawn = [i.stratum for i in stratified_sample(items, n, 7, allocation)]
        return {s: drawn.count(s) for s in ("law", "math", "history")}

    assert counts(10) == {"law": 6, "math": 3, "history": 1}
    assert counts(9, "equal")["history"] == 2 and sum(counts(9, "equal").values()) == 9
    assert counts(0) == {"law": 0, "math": 0, "history": 0} and counts(20)["law"] == 12
    with pytest.raises(DatasetError, match="cannot draw 21 of 20"):
        counts(21)


# ------------------------------------------------------------------ the gated dataset
def test_gated_dataset_is_never_fetched_without_the_users_own_access(tmp_path):
    def offline(request):
        raise AssertionError("fetched")

    with pytest.raises(NotPinned):
        load("realmistake", sd.REVISION, data_dir=tmp_path, client=client(offline))
    with pytest.raises(DatasetError, match=r"Accept its terms at .* with your own account"):
        load("realmistake", sd.REVISION, sha256="0" * 64, data_dir=tmp_path, client=client(offline))


def test_realmistake_from_the_users_own_files_exports_id_and_hash_only(tmp_path):
    root = sd.mistakes_dir(tmp_path)
    pin = registry.pin("realmistake", path=root, revision=sd.REVISION)
    dataset = load("realmistake", sd.REVISION, path=root, sha256=pin.sha256)
    assert dataset.gated and len(dataset.items) == 6  # the paper's examples are not benchmark items
    first = dataset.items[-3]
    assert first.key == "realmistake/math_word_problem_generation/gpt-4-0613/0001"
    assert first.truth == {"oracle": "choice", "answer": "error", "keys": ["error", "no_error"]}
    assert "explanation" not in json.dumps(first.input)
    rows = dataset.export()
    assert all(set(r) == {"dataset", "item", "sha256"} for r in rows)
    assert "SCRIPTED-SECRET" not in json.dumps(rows) + repr(dataset) + repr(dataset.items)
    ungated = sd.scripted(tmp_path, "mmlu_pro").export()
    assert set(ungated[0]) == {"dataset", "item", "sha256", "stratum", "input", "truth"}


def test_realmistake_checksum_covers_every_file(tmp_path):
    root = sd.mistakes_dir(tmp_path)
    pin = registry.pin("realmistake", path=root, revision=sd.REVISION)
    with (root / "answerability_classification" / "llama2.parquet").open("ab") as f:
        f.write(b"x")
    with pytest.raises(ChecksumMismatch):
        load("realmistake", sd.REVISION, path=root, sha256=pin.sha256)


def test_realmistake_token_goes_to_the_source_only(tmp_path):
    commit, sent = "a" * 40, []
    name = "math_word_problem_generation/gpt4.jsonl"

    def serve(request):
        sent.append((request.url.host, request.headers.get("authorization")))
        if "/tree/" in request.url.path:
            return httpx.Response(200, json=[{"path": "README.md"}, {"path": name}])
        if request.url.host == "huggingface.co":
            return httpx.Response(302, headers={"location": "https://cdn.scripted.test/x"})
        return httpx.Response(200, content=sd.lines(sd.SCRIPTED_MISTAKES))

    options = {"revision": commit, "data_dir": tmp_path, "token": "scripted-token", "client": client(serve)}
    pin = registry.pin("realmistake", **options)
    assert len(load("realmistake", commit, sha256=pin.sha256, data_dir=tmp_path).items) == 3
    assert ("huggingface.co", "Bearer scripted-token") in sent and ("cdn.scripted.test", None) in sent

    def refuse(request):
        return httpx.Response(403)

    options |= {"revision": "b" * 40, "client": client(refuse)}
    with pytest.raises(DatasetError, match="Accept its terms") as err:
        registry.pin("realmistake", **options)
    assert "scripted-token" not in str(err.value)
    with pytest.raises(DatasetError, match="full commit hash"):
        registry.pin("realmistake", **{**options, "revision": "main"})


# ------------------------------------------------------------------ the database
async def test_store_dataset_keeps_truth_in_its_own_column(tmp_path, db):
    dataset = sd.scripted(tmp_path, "mbpp_plus")
    row = await store_dataset(db, dataset)
    await db.commit()
    assert (row.item_count, row.sha256, row.excluded) == (1, dataset.sha256, list(dataset.excluded))
    assert "Apache-2.0" in row.licence
    item = (await db.execute(select(LabItem))).scalar_one()
    await db.refresh(item)
    assert "canonical_solution" in item.truth and "canonical_solution" not in item.input
    # What comes back hashes the same, also from JSONB, which cannot hold the NUL in this item.
    assert Item(item.item_key, item.stratum, item.input, item.truth).sha256 == item.sha256
    assert json.loads(item.truth["hidden_inputs"])[0] == [[], ["\x00"]]


async def test_storing_twice_is_one_copy_and_other_content_is_refused(tmp_path, db):
    dataset = sd.scripted(tmp_path, "mmlu_pro")
    row = await store_dataset(db, dataset)
    assert (await store_dataset(db, dataset)).id == row.id
    with pytest.raises(DatasetConflict):
        await store_dataset(db, dataclasses.replace(dataset, items=dataset.items[1:]))


async def test_studies_with_different_size_rules_do_not_share_a_copy(tmp_path, db):
    dataset = sd.scripted(tmp_path, "musique_ans")
    dropped = await store_dataset(db, dataset.apply(SizeRule(over_limit="drop")))
    filed = await store_dataset(db, dataset.apply(SizeRule(over_limit="files")))
    assert (dropped.item_count, filed.item_count) == (1, 2)
    assert (dropped.revision, filed.revision) == ("scripted-1+drop20000", "scripted-1+files20000")


async def test_dataset_infos_show_what_is_stored_and_the_newest_self_test(tmp_path, db):
    empty = {i.name: i for i in await registry.dataset_infos(db)}
    assert empty["mmlu_pro"].item_count is None and empty["mmlu_pro"].self_test.status == "not_run"
    await store_dataset(db, sd.scripted(tmp_path, "mbpp_plus"))
    state = {"status": "fail", "checked": 2, "failed": [{"item": "Mbpp/2", "reason": "scripted"}]}
    db.add(
        LabCheck(
            check_id="C2",
            commit="c",
            settings_hash="s",
            status="fail",
            evidence={"datasets": {"mbpp_plus": state}},
        )
    )
    await db.flush()
    info = {i.name: i for i in await registry.dataset_infos(db)}["mbpp_plus"]
    assert (info.loaded, info.item_count, info.excluded) == (True, 1, 1)
    assert info.self_test.model_dump() == {"status": "fail", "checked": 2, "failed": 1}
    assert (await db.execute(select(LabDataset))).scalar_one().name == "mbpp_plus"


def test_registry_says_where_everything_comes_from():
    infos = {i.name: i for i in registry.infos()}
    assert list(infos) == [
        "team_fdr_worlds",
        "humaneval_plus",
        "mbpp_plus",
        "musique_ans",
        "mmlu_pro",
        "realmistake",
    ]
    for info in infos.values():
        assert info.licence and info.licence_url.startswith("https://") and info.source and info.studies
        assert info.sha256 is None or len(info.sha256) == 64
        generated = info.name == "team_fdr_worlds"
        assert ("Checksum not pinned yet" in info.note) == (info.sha256 is None and not generated)
    assert [n for n, i in infos.items() if i.gated] == ["realmistake"]
    assert infos["realmistake"].revision == "not pinned yet"
