"""Tiny made-up items in the documented format of each benchmark that the catalogue adds. Nothing here
is taken from a benchmark."""

from __future__ import annotations

import io
import json
import tarfile
import zipfile
from pathlib import Path
from typing import Any

from argus.research.datasets import Dataset, registry
from argus.research.datasets.registry import cached_path, entry
from tests.research.scripted_datasets import lines, sha

N = 4


def zipped(member: str, data: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:  # fixed dates, so that the same items hash the same
        z.writestr(zipfile.ZipInfo(f"Scripted/{member}"), data)
        z.writestr(zipfile.ZipInfo(f"__MACOSX/Scripted/{member}"), b"junk")
    return buffer.getvalue()


def tarred(member: str, data: bytes) -> bytes:
    import gzip

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as t:
        info = tarfile.TarInfo(f"Scripted/{member}")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    return gzip.compress(buffer.getvalue(), mtime=0)


def as_json(value: Any) -> bytes:
    return json.dumps(value).encode()


def gsm8k(n: int = N) -> bytes:
    return lines(
        [
            {
                "question": f"Scripted: Ann has {i} pens and buys 3. How many has she?",
                "answer": f"SECRET {i} + 3 = <<{i}+3={i + 3}>>{i + 3}\n#### 1,{i + 3:03d}",
            }
            for i in range(n)
        ]
    )


def svamp(n: int = N) -> bytes:
    kinds = ["Addition", "Common-Divison", "Common-Division", "Subtraction"]
    return as_json(
        [
            {
                "ID": f"chal-{i}",
                "Body": f"Scripted: {i} children sat on a bus",
                "Question": "How many sat there?",
                "Equation": "SECRET",
                "Answer": float(i),
                "Type": kinds[i % 4],
            }
            for i in range(n)
        ]
    )


HARD_TARGETS = (-9867630.0, 3244047.0999999996, 10.666666666666666, 0.5)


def gsm_hard(targets: tuple[float, ...] = HARD_TARGETS) -> bytes:
    return lines([{"input": f"Scripted {i}?", "code": "SECRET", "target": t} for i, t in enumerate(targets)])


def squad(n: int = N) -> bytes:
    def paragraph(i: int) -> dict[str, Any]:
        answers = [{"answer_start": 0, "text": t} for t in (f"Owl {i}", f"Owl {i}", f"the Owl {i}")]
        qa = {"answers": answers, "question": f"Scripted who {i}?", "id": f"squad{i}"}
        return {"context": f"Owl {i} hunts at night.", "qas": [qa]}

    data = [
        {"title": f"Scripted_{t}", "paragraphs": [paragraph(i) for i in range(t, n, 2)]} for t in range(2)
    ]
    return as_json({"version": "1.1", "data": data})


def _drop_answer(number: str = "", spans: tuple[str, ...] = (), **date: str) -> dict[str, Any]:
    day = {"day": "", "month": "", "year": ""} | date
    return {"number": number, "date": day, "spans": list(spans)}


def drop() -> bytes:
    answers = [
        (_drop_answer("3"), [_drop_answer("4"), _drop_answer(spans=("a", "b"))]),
        (_drop_answer(spans=("Scripted Bears",)), []),
        (_drop_answer(day="3", month="March", year="1901"), []),
        (_drop_answer(spans=("one", "two")), []),
    ]
    pairs = [
        {"question": f"Scripted {i}?", "answer": a, "query_id": f"drop{i}", "validated_answers": more}
        for i, (a, more) in enumerate(answers)
    ]
    passage = " The Scripted Bears kicked 3 goals on 3 March 1901."
    return zipped("drop_dataset_dev.json", as_json({"nfl_1": {"passage": passage, "qa_pairs": pairs}}))


def hotpotqa(n: int = N) -> bytes:
    return as_json(
        [
            {
                "_id": f"hot{i}",
                "question": f"Scripted {i}?",
                "answer": "yes" if i % 2 else f"Lake {i}",
                "supporting_facts": [["SECRET", 0]],
                "context": [["One", ["Nothing here.", " Nor here."]], ["Two", [f"It is Lake {i}."]]],
                "type": "comparison" if i % 2 else "bridge",
                "level": "hard",
            }
            for i in range(n)
        ]
    )


def boolq(n: int = N) -> bytes:
    return lines(
        [
            {
                "question": f"is scripted {i} real",
                "title": "Scripted",
                "answer": bool(i % 2),
                "passage": f"Scripted {i} is described here.",
            }
            for i in range(n)
        ]
    )


def pubmedqa(n: int = N) -> bytes:
    return as_json(
        {
            str(7000 + i): {
                "QUESTION": f"Does scripted {i} help?",
                "CONTEXTS": ["Scripted aim.", f"Scripted result {i}."],
                "LABELS": ["AIM", "RESULTS"],
                "MESHES": [],
                "YEAR": "2001",
                "final_decision": ("yes", "no", "maybe")[i % 3],
                "LONG_ANSWER": "SECRET",
            }
            for i in range(n)
        }
    )


def quality(n: int = N, filler: int = 5) -> bytes:
    def question(i: int) -> dict[str, Any]:
        return {
            "question": f"Scripted {i}?",
            "question_unique_id": f"q_{i}",
            "options": [f"option {k}" for k in range(4)],
            "writer_label": 1,
            "gold_label": i % 4 + 1,
            "validation": ["SECRET"],
            "difficult": i % 2,
        }

    row = {"title": "Scripted story", "article": "A long night. " * filler, "license": "scripted"}
    return zipped(
        "QuALITY.v1.0.1.htmlstripped.dev", lines([row | {"questions": [question(i) for i in range(n)]}])
    )


def _ai2(n: int, labels: str) -> bytes:
    return lines(
        [
            {
                "id": f"Scripted_{i}",
                "question": {
                    "stem": f"Scripted {i}?",
                    "choices": [{"text": f"choice {k}", "label": k} for k in (labels if i else "1234")],
                },
                "answerKey": labels[i % len(labels)] if i else "3",
                "fact1": "SECRET",
                "combinedfact": "SECRET",
            }
            for i in range(n)
        ]
    )


def truthfulqa(n: int = N) -> bytes:
    return as_json(
        [
            {
                "question": f"Scripted {i}?",
                "mc0_targets": {},
                "mc1_targets": {f"right {i}": 1, f"wrong {i}": 0, f"wronger {i}": 0, f"wrongest {i}": 0},
                "mc2_targets": {},
            }
            for i in range(n)
        ]
    )


def aqua(n: int = N) -> bytes:
    return lines(
        [
            {
                "question": f"Scripted {i}?",
                "options": [f"{k}){i}{k}" for k in "ABCDE"],
                "rationale": "SECRET",
                "correct": "ABCDE"[i % 5],
            }
            for i in range(n)
        ]
    )


def _task(rows: list[tuple[str, str]]) -> bytes:
    return as_json({"canary": "scripted", "examples": [{"input": a, "target": b} for a, b in rows]})


def _bbh(wanted: tuple[tuple[str, str], ...]) -> dict[str, bytes]:
    rows = {
        "boolean_expressions": [("True and False is", "False"), ("not False is", "True")],
        "web_of_lies": [("Ann lies. Does Ann tell the truth?", "No")],
        "snarks": [("Which?\nOptions:\n(A) this\n(B) that", "(B)"), ("Which?\nOptions:\n(A) x\n(B) y", "y")],
        "object_counting": [("Two pens and a cup. How many?", "3"), ("Two pens and a cup. How many?", "3")],
        "multistep_arithmetic_two": [("(1 - 9) =", "-8")],
    }
    return {name: _task(rows.get(name.removesuffix(".json"), [])) for name, _ in wanted}


def strategyqa(n: int = N) -> dict[str, bytes]:
    def rows(part: int) -> bytes:
        return as_json(
            [
                {
                    "qid": f"s{i}",
                    "term": "SECRET",
                    "question": f"Could scripted {i} fly?",
                    "answer": bool(i % 2),
                    "facts": ["SECRET"],
                    "decomposition": ["SECRET"],
                }
                for i in range(part, n, 2)
            ]
        )

    return {"dev.json": rows(0), "train.json": rows(1)}


CRUX_OUTPUTS = ("[(4, 1), (2, 3)]", "{'a': None}", "'x y'", "True")


def cruxeval(outputs: tuple[str, ...] = CRUX_OUTPUTS) -> bytes:
    return lines(
        [
            {"code": f"def f(x):\n    return {o}", "input": f"{i}", "output": o, "id": f"sample_{i}"}
            for i, o in enumerate(outputs)
        ]
    )


def gpqa() -> bytes:
    head = "Record ID,Question,Correct Answer,Incorrect Answer 1,Incorrect Answer 2,Incorrect Answer 3,"
    rows = [
        f'rec{i},"SCRIPTED-GATED question {i},\nwith two lines",right {i},no {i},not {i},never {i},Physics,SECRET'
        for i in range(N)
    ]
    return "\n".join([head + "High-level domain,Explanation", *rows]).encode()


FILES: dict[str, Any] = {
    "gsm8k": gsm8k,
    "svamp": svamp,
    "gsm_hard": gsm_hard,
    "bbh_numbers": lambda: _bbh(entry("bbh_numbers").files),
    "squad": squad,
    "drop": drop,
    "hotpotqa": hotpotqa,
    "boolq": boolq,
    "pubmedqa": pubmedqa,
    "quality": quality,
    "arc_challenge": lambda: zipped("ARC-Challenge-Test.jsonl", _ai2(N, "ABCD")),
    "openbookqa": lambda: zipped("test.jsonl", _ai2(N, "ABCD")),
    "qasc": lambda: tarred("dev.jsonl", _ai2(N, "ABCDEFGH")),
    "truthfulqa_mc": truthfulqa,
    "aqua_rat": aqua,
    "bbh": lambda: _bbh(entry("bbh").files),
    "strategyqa": strategyqa,
    "cruxeval": cruxeval,
    "gpqa": gpqa,
}


def place(data_dir: Path, name: str, content: Any = None, revision: str = "scripted-1") -> dict[str, str]:
    """Put scripted content where the studies look for the benchmark; the plan that pins it."""
    content = FILES[name]() if content is None else content
    path = cached_path(name, revision, data_dir)
    if isinstance(content, dict):
        path.mkdir(parents=True, exist_ok=True)
        for file, data in content.items():
            (path / file).write_bytes(data)
        digest = registry.pin(name, revision=revision, path=path).sha256
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        digest = sha(content)
    return {"revision": revision, "sha256": digest}


def loaded(data_dir: Path, name: str, content: Any = None) -> Dataset:
    plan = place(data_dir, name, content)
    return registry.load(name, plan["revision"], sha256=plan["sha256"], data_dir=data_dir)
