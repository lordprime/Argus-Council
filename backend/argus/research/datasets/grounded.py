"""Questions with the text that answers them: SQuAD, DROP, HotpotQA, BoolQ, PubMedQA and QuALITY.

Every one of them gives numbered paragraphs, so one witness can look a quote up in any of them. Where a
source marks the sentences that matter, or explains its answer, that part is dropped."""

from __future__ import annotations

from collections.abc import Iterator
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
from argus.research.datasets.archives import read_all, read_json, zip_member
from argus.research.datasets.choices import add_choice, collect, numbered, options_text

Paragraphs = list[dict[str, str]]


def _paragraph(title: str, text: str) -> dict[str, str]:
    if not text.strip():
        raise DatasetFormatError("a paragraph is empty")
    return {"title": title.strip(), "text": text.strip()}


def _add_span(
    out: Collector, key: str, stratum: str, question: str, text: Paragraphs, golds: list[str]
) -> None:
    """``golds``: the answers the source accepts, its main one first."""
    if not golds or not golds[0].strip():
        raise DatasetFormatError("the gold answer is empty")
    aliases = [g for g in dict.fromkeys(golds) if g != golds[0] and g.strip()]
    out.add(
        key,
        stratum,
        {"question": question.strip(), "paragraphs": text},
        {"oracle": "span", "answer": golds[0], "aliases": aliases},
    )


def _add_label(
    out: Collector, key: str, question: str, text: Paragraphs, choices: tuple[str, ...], answer: str
) -> None:
    if answer not in choices:
        raise DatasetFormatError(f"the gold answer is none of {', '.join(choices)}")
    out.add(
        key,
        "",
        {"question": question.strip(), "choices": list(choices), "paragraphs": text},
        {"oracle": "choice", "answer": answer, "keys": list(choices)},
    )


def describe(view: ItemView) -> TaskText:
    """The question, the answers to choose from where there are any, and the paragraphs, numbered from
    1, in the text or, for an item the size rule moved, as one workspace file each."""
    given = view.input
    head = f"Question: {given['question']}\n\n"
    if options := given.get("options"):
        head += f"Options:\n{options_text(options)}\n\n"
    if choices := given.get("choices"):
        head += f"Answer with one of: {', '.join(choices)}\n\n"
    texts = ["\n".join(filter(None, (p["title"], p["text"]))) + "\n" for p in given["paragraphs"]]
    if not given.get("as_files"):
        return TaskText(head + "Paragraphs:\n\n" + "\n".join(f"[{i}] {t}" for i, t in enumerate(texts, 1)))
    files = {f"paragraphs/{i:02d}.txt": t for i, t in enumerate(texts, 1)}
    listing = "\n".join(files)
    return TaskText(head + f"The paragraphs are in these workspace files:\n{listing}\n", files)


# ------------------------------------------------------------------ SQuAD 1.1
def parse_squad(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    source = read_json(read_all(handle, "squad"), "squad", dict)
    return collect(_squad_rows(need(source, "data", list)), lambda n, row: str(row[0]), _add_squad)


def _squad_rows(articles: list[Any]) -> Iterator[tuple[Any, str, str, Any]]:
    for article in articles:
        title = need(article, "title", str)
        for paragraph in need(article, "paragraphs", list):
            text = need(paragraph, "context", str)
            for qa in need(paragraph, "qas", list):
                yield need(qa, "id", str), title, text, qa


def _add_squad(out: Collector, key: str, row: tuple[str, str, str, Any]) -> None:
    _, title, text, qa = row
    golds = [need(a, "text", str) for a in need(qa, "answers", list)]
    passage = [_paragraph(title.replace("_", " "), text)]
    _add_span(out, key, title, need(qa, "question", str), passage, golds)


# ------------------------------------------------------------------ DROP
def parse_drop(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    member = "drop_dataset_dev.json"
    source = read_json(zip_member(handle, member, "drop"), "drop", dict)
    return collect(_drop_rows(source), lambda n, row: str(row[0]), _add_drop)


def _drop_rows(source: dict[str, Any]) -> Iterator[tuple[Any, str, str, Any]]:
    for name, passage in source.items():
        text = need(passage, "passage", str).strip()  # once, so that its questions share one text
        for qa in need(passage, "qa_pairs", list):
            yield need(qa, "query_id", str), name.split("_")[0], text, qa


def _drop_answer(answer: Any) -> str:
    """A number, a date or one span, as the source's own evaluation writes it."""
    if number := str(need(answer, "number", str)).strip():
        return number
    spans = need_texts(answer, "spans")
    if len(spans) > 1:
        raise DatasetFormatError("the answer is several spans, and the oracle compares one text")
    if spans:
        return spans[0]
    date = need(answer, "date", dict)
    return " ".join(str(date.get(part) or "").strip() for part in ("day", "month", "year")).strip()


def _add_drop(out: Collector, key: str, row: tuple[str, str, str, Any]) -> None:
    _, topic, text, qa = row
    golds = [_drop_answer(need(qa, "answer", dict))]
    for other in need(qa, "validated_answers", list):
        try:  # the source's evaluation accepts every annotator's answer
            golds.append(_drop_answer(other))
        except DatasetError:
            continue
    _add_span(out, key, topic, need(qa, "question", str), [_paragraph("", text)], golds)


# ------------------------------------------------------------------ HotpotQA, distractor setting
def parse_hotpotqa(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    rows = read_json(read_all(handle, "hotpotqa", 128 * 1024 * 1024), "hotpotqa", list)
    return collect(rows, _hotpot_key, _add_hotpotqa)


def _hotpot_key(number: int, row: Any) -> str:
    return str((row.get("_id") if isinstance(row, dict) else "") or f"hotpotqa row {number}")


def _add_hotpotqa(out: Collector, key: str, row: Any) -> None:
    need(row, "_id", str)
    paragraphs = []
    for pair in need(row, "context", list):
        if not (isinstance(pair, list) and len(pair) == 2 and isinstance(pair[0], str)):
            raise DatasetFormatError("a paragraph does not have the documented form")
        sentences = need_texts({"sentences": pair[1]}, "sentences")
        paragraphs.append(_paragraph(pair[0], "".join(sentences)))
    if not paragraphs:
        raise DatasetFormatError("the item has no paragraphs")
    golds = [need(row, "answer", str)]
    _add_span(out, key, need(row, "type", str), need(row, "question", str), paragraphs, golds)


# ------------------------------------------------------------------ BoolQ
def parse_boolq(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    return collect(json_lines(read_all(handle, "boolq"), "boolq"), numbered("boolq"), _add_boolq)


def _add_boolq(out: Collector, key: str, row: dict[str, Any]) -> None:
    answer = "yes" if need(row, "answer", bool) else "no"
    passage = [_paragraph(str(row.get("title") or ""), need(row, "passage", str))]
    _add_label(out, key, need(row, "question", str), passage, ("yes", "no"), answer)


# ------------------------------------------------------------------ PubMedQA, the expert labelled set
def parse_pubmedqa(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    source = read_json(read_all(handle, "pubmedqa"), "pubmedqa", dict)
    return collect(source.items(), lambda n, row: f"pubmedqa/{row[0]}", _add_pubmedqa)


def _add_pubmedqa(out: Collector, key: str, row: tuple[str, Any]) -> None:
    _, paper = row
    texts, labels = need_texts(paper, "CONTEXTS"), need_texts(paper, "LABELS")
    if not texts or len(texts) != len(labels):
        raise DatasetFormatError("the abstract's parts and their names do not match")
    # The abstract's conclusion (LONG_ANSWER) says what the answer is, so it is left out.
    parts = [_paragraph(label, text) for label, text in zip(labels, texts, strict=True)]
    answer = need(paper, "final_decision", str)
    _add_label(out, key, need(paper, "QUESTION", str), parts, ("yes", "no", "maybe"), answer)


# ------------------------------------------------------------------ QuALITY
def parse_quality(files: dict[str, BinaryIO]) -> Collector:
    (handle,) = files.values()
    member = "QuALITY.v1.0.1.htmlstripped.dev"
    rows = json_lines(zip_member(handle, member, "quality"), member)
    return collect(_quality_rows(rows), lambda n, row: str(row[0]), _add_quality)


def _quality_rows(rows: list[dict[str, Any]]) -> Iterator[tuple[Any, str, str, Any]]:
    for row in rows:
        title, article = need(row, "title", str), need(row, "article", str).strip()
        for question in need(row, "questions", list):
            yield need(question, "question_unique_id", str), title, article, question


def _add_quality(out: Collector, key: str, row: tuple[str, str, str, Any]) -> None:
    _, title, article, question = row
    right = need(question, "gold_label", int) - 1  # counted from 1 in the source
    options = need_texts(question, "options")
    if not 0 <= right < len(options):
        raise DatasetFormatError("the answer key is not one of the options")
    # "Hard" in the source: most people who only skimmed the article got it wrong.
    stratum = "hard" if question.get("difficult") else "other"
    text = need(question, "question", str)
    add_choice(out, key, stratum, text, options, right, paragraphs=[_paragraph(title, article)])
