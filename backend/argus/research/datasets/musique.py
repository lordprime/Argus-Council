"""MuSiQue-Ans, development split: questions that need 2 to 4 facts from 20 paragraphs."""

from __future__ import annotations

import zipfile
import zlib
from typing import Any, BinaryIO

from argus.research.datasets import (
    Collector,
    DatasetError,
    DatasetFormatError,
    ItemView,
    TaskText,
    json_lines,
    need,
    need_texts,
)

MEMBER = "musique_ans_v1.0_dev.jsonl"
MAX_UNPACKED = 256 * 1024 * 1024


def parse(files: dict[str, BinaryIO]) -> Collector:
    """Accepts the official archive, or the one file of it that is used."""
    (handle,) = files.values()
    packed = handle.read(4) == b"PK\x03\x04"
    handle.seek(0)
    data = _member(handle) if packed else handle.read(MAX_UNPACKED + 1)
    if len(data) > MAX_UNPACKED:
        raise DatasetFormatError(f"musique: {MEMBER} is over {MAX_UNPACKED} bytes")
    out = Collector()
    for number, row in enumerate(json_lines(data, "musique"), 1):
        key = str(row.get("id") or f"musique line {number}")
        try:
            _add(out, key, row)
        except DatasetError as exc:
            out.exclude(key, str(exc))
    return out


def _member(handle: BinaryIO) -> bytes:
    try:
        with zipfile.ZipFile(handle) as archive:
            names = [
                n for n in archive.namelist() if n.split("/")[-1] == MEMBER and not n.startswith("__MACOSX")
            ]
            if len(names) != 1:
                raise DatasetFormatError(f"musique: the archive has {len(names)} files named {MEMBER}")
            with archive.open(names[0]) as f:
                return f.read(MAX_UNPACKED + 1)
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError) as exc:
        raise DatasetFormatError("musique: not a readable zip archive") from exc


def _add(out: Collector, key: str, row: dict[str, Any]) -> None:
    need(row, "id", str)
    question = need(row, "question", str)
    answer = need(row, "answer", str)
    if not answer.strip():
        raise DatasetFormatError("the gold answer is empty")
    if row.get("answerable") is False:
        out.exclude(key, "marked unanswerable in the source")
        return
    paragraphs: list[dict[str, str]] = []
    supporting: list[int] = []
    for p in need(row, "paragraphs", list):
        text = {"title": need(p, "title", str), "text": need(p, "paragraph_text", str)}
        if need(p, "is_supporting", bool):  # says where the answer is, so it belongs to the truth
            supporting.append(len(paragraphs) + 1)
        paragraphs.append(text)
    if not paragraphs:
        raise DatasetFormatError("the item has no paragraphs")
    hops = key.split("__")[0]
    stratum = hops[:4] if hops[:4] in ("2hop", "3hop", "4hop") else ""
    out.add(
        key,
        stratum,
        {"question": question, "paragraphs": paragraphs},
        {
            "oracle": "span",
            "answer": answer,
            "aliases": [a for a in need_texts(row, "answer_aliases") if a.strip()],
            "supporting": supporting,
        },
    )


def describe(view: ItemView) -> TaskText:
    """The question and its paragraphs, numbered from 1 in source order, in the text or, for an item
    the size rule moved, as one workspace file each."""
    question = f"Question: {view.input['question']}\n\n"
    paragraphs = [f"{p['title']}\n{p['text']}\n" for p in view.input["paragraphs"]]
    if not view.input.get("as_files"):
        return TaskText(
            question + "Paragraphs:\n\n" + "\n".join(f"[{i}] {p}" for i, p in enumerate(paragraphs, 1))
        )
    files = {f"paragraphs/{i:02d}.txt": p for i, p in enumerate(paragraphs, 1)}
    listing = "\n".join(files)
    return TaskText(question + f"The paragraphs are in these workspace files:\n{listing}\n", files)
