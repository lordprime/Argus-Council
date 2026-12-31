"""Tiny made-up items in the exact format of each source. Nothing here is taken from a benchmark."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from argus.research.datasets import Dataset, load

REVISION = "scripted-1"


def lines(rows: list[dict[str, Any]]) -> bytes:
    return b"".join(json.dumps(r).encode() + b"\n" for r in rows)


SCRIPTED_HUMANEVAL = [
    {
        "task_id": "HumanEval/9001",
        "prompt": 'from typing import List\n\n\ndef scripted_total(xs: List[int]) -> int:\n    """Scripted: add the numbers."""\n',
        "entry_point": "scripted_total",
        "canonical_solution": "    return sum(xs)\n",
        "test": "\n\nMETADATA = {}\n\n\ndef check(candidate):\n    assert candidate([1, 2]) == 3\n    assert candidate([]) == 0\n",
        "contract": "\n    assert isinstance(xs, list)\n",
        "base_input": [[[1, 2]], [[]]],
        "atol": 0,
        "plus_input": [[[1, 2]], [[41417, 5]], [[-1, 1]]],  # the first repeats a public test
    },
    {
        "task_id": "HumanEval/9002",
        "prompt": 'def scripted_half(x: float) -> float:\n    """Scripted: half of x."""\n',
        "entry_point": "scripted_half",
        "canonical_solution": "    return x / 2\n",
        "test": "\n\ndef check(candidate):\n    assert candidate(3.0) == 1.5\n",
        "contract": "",
        "base_input": [[3.0]],
        "atol": 1e-06,
        "plus_input": [[0.1], [float("inf")]],
    },
]
SCRIPTED_MBPP = [
    {
        "task_id": "Mbpp/2",  # an id whose arguments the source stores as lists and means as tuples
        "prompt": '"""\nScripted: join two tuples.\nassert scripted_join((1,), (2,)) == (1, 2)\n"""\n',
        "entry_point": "scripted_join",
        "canonical_solution": "\ndef scripted_join(a, b):\n    return a + b\n",
        "base_input": [[[1], [2]]],
        "atol": 0,
        "plus_input": [[[], ["\x00"]], [[1, 2], [3]]],
        "contract": "",
        "assertion": "\nassert scripted_join((1,), (2,)) == (1, 2)\n",
    },
    {
        "task_id": "Mbpp/9004",
        "prompt": '"""\nScripted: a task without added tests.\n"""\n',
        "entry_point": "scripted_none",
        "canonical_solution": "\ndef scripted_none(x):\n    return x\n",
        "base_input": [[1]],
        "atol": 0,
        "plus_input": {},
        "contract": "",
        "assertion": "\nassert scripted_none(1) == 1\n",
    },
]


def musique_row(key: str, answer: str, filler: int = 10, aliases: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "id": key,
        "paragraphs": [
            {
                "idx": 0,
                "title": "Scripted One",
                "paragraph_text": "Nothing here. " * filler,
                "is_supporting": False,
            },
            {"idx": 1, "title": "Scripted Two", "paragraph_text": f"It is {answer}.", "is_supporting": True},
        ],
        "question": f"Scripted question {key}?",
        "question_decomposition": [
            {"id": 1, "question": "q", "answer": "scripted middle step", "paragraph_support_idx": 1}
        ],
        "answer": answer,
        "answer_aliases": list(aliases),
        "answerable": True,
    }


SCRIPTED_MUSIQUE = [
    musique_row("2hop__9_1", "The Scripted River", aliases=("Scripted Stream",)),
    musique_row("3hop1__9_2", "1999", filler=2000),  # over 20,000 characters
]
SCRIPTED_MMLU = [
    {
        "question_id": 9000 + i,
        "question": f"Scripted question {i}?",
        "options": [f"scripted option {n}" for n in range(4 if i % 2 else 10)],
        "answer": "ABCD"[i % 4],
        "answer_index": i % 4,
        "cot_content": "",
        "category": category,
        "src": "scripted",
    }
    for i, category in enumerate(["law"] * 12 + ["math"] * 6 + ["history"] * 2)
]
SCRIPTED_MISTAKES = [
    {
        "input": f"SCRIPTED-SECRET-INPUT {i}",
        "llm_response": f"SCRIPTED-SECRET-RESPONSE {i}",
        "label": label,
        "error_categories": ["Reasoning Correctness"] if label == "error" else [],
        "human_explanation": "scripted explanation",
        "metadata": {"llm_response_model": "scripted"},
    }
    for i, label in enumerate(["error", "no_error", "error"])
]


def humaneval_file(rows: list[dict[str, Any]] = SCRIPTED_HUMANEVAL) -> bytes:
    return gzip.compress(lines(rows), mtime=0)


def musique_file(rows: list[dict[str, Any]] = SCRIPTED_MUSIQUE) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:  # fixed dates, so that the same items hash the same
        z.writestr(zipfile.ZipInfo("data/musique_ans_v1.0_dev.jsonl"), lines(rows))
        z.writestr(zipfile.ZipInfo("data/musique_ans_v1.0_test.jsonl"), b"{}")
        z.writestr(zipfile.ZipInfo("__MACOSX/data/musique_ans_v1.0_dev.jsonl"), b"junk")
    return buffer.getvalue()


def parquet_file(rows: list[dict[str, Any]]) -> bytes:
    buffer = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(rows), buffer)
    return buffer.getvalue()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def loaded(tmp_path: Path, name: str, data: bytes, filename: str = "scripted.bin") -> Dataset:
    """``data`` through the real loader, pinned the way a manifest pins it."""
    path = tmp_path / filename
    path.write_bytes(data)
    return load(name, REVISION, path=path, sha256=sha(data), data_dir=tmp_path)


def scripted(tmp_path: Path, name: str) -> Dataset:
    return loaded(
        tmp_path,
        name,
        {
            "humaneval_plus": humaneval_file,
            "mbpp_plus": lambda: humaneval_file(SCRIPTED_MBPP),
            "musique_ans": musique_file,
            "mmlu_pro": lambda: parquet_file(SCRIPTED_MMLU),
        }[name](),
    )


def mistakes_dir(tmp_path: Path) -> Path:
    root = tmp_path / "scripted_realmistake" / "data"
    folder = root / "math_word_problem_generation"
    folder.mkdir(parents=True)
    (folder / "gpt-4-0613.jsonl").write_bytes(lines(SCRIPTED_MISTAKES))
    (root / "example.jsonl").write_bytes(lines(SCRIPTED_MISTAKES[:1]))
    other = root / "answerability_classification"
    other.mkdir()
    renamed = [{("error_label" if k == "label" else k): v for k, v in r.items()} for r in SCRIPTED_MISTAKES]
    (other / "llama2.parquet").write_bytes(parquet_file(renamed))
    return root
