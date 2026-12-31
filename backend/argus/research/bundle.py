"""The evidence bundle: one stage as a zip that a stranger can check without this program.

It holds the protocol, every trial with its attempts and scores, the exact prompts and outputs, the
checks and results, tables for the thesis, and ``verify.py``, which needs only Python. The same data
gives the same bytes. Keys, host names and the text of gated items stay out, and leave a mark.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tempfile
import uuid
import zipfile
import zlib
from collections import defaultdict
from collections.abc import AsyncIterator, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy import Table, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from argus.core.config import Settings, get_settings
from argus.core.errors import ArgusError
from argus.db.base import Base
from argus.research import bundle_text, correlation_text, correlations, results, stages
from argus.research import bundle_verify as verify
from argus.research.assign import with_units
from argus.research.blobs import sha256_text
from argus.research.bundle_clean import WITHHELD, Cleaner, GatedText, dumps
from argus.research.bundle_text import csv_cell
from argus.research.datasets import DatasetError
from argus.research.datasets.registry import ENTRIES
from argus.research.manifest import Manifest, canonical
from argus.research.packs.base import UnknownPack, load_pack
from argus.research.record import _plain, utc
from argus.research.tables import (
    LabAnchor,
    LabAttempt,
    LabBlob,
    LabCheck,
    LabDataset,
    LabDeviation,
    LabItem,
    LabProtocol,
    LabResult,
    LabScore,
    LabStage,
    LabStudy,
    LabTrial,
)

FORMAT = 1
PAGE = 500  # trials read at a time
BLOBS = 25  # prompts or outputs read at a time: one can be a megabyte
ROW_GROUP = 5_000
_HERE = Path(__file__).parent
_EPOCH = (1980, 1, 1, 0, 0, 0)  # the zip's dates say nothing, so that equal content is equal bytes
_KIND_ORDER = {
    **{"primary": 0, "secondary": 1, "by_dataset": 2, "heterogeneity": 3},
    **{"exploratory": 4, "descriptive": 5},
}

_TRIALS = (
    "order_index trial_id unit world dataset stratum arm provider model model_key replicate seed data_seed "
    "data_class state failure attempts cost_usd usage output_sha256 finished_at row_hash redacted"
).split()
_ATTEMPTS = (
    "order_index number worker commit outcome category error cost_usd usage served_models detail "
    "output_sha256 started_at finished_at redacted"
).split()
_SCORES = (
    "order_index unit world dataset stratum arm model_key replicate data_class failure attempt metric value "
    "oracle oracle_version detail scored_at in_row_hash redacted"
).split()
_OUTCOMES = (
    "order_index unit world dataset stratum arm model_key replicate data_class outcome type value failed"
).split()
_RESULTS = (
    "kind contrast label model_key estimate ci_low ci_high p_value p_adjusted n data_class method void "
    "trial_set_hash code_version"
).split()
_FLOATS = {*verify.FLOAT, "estimate", "ci_low", "ci_high", "p_value", "p_adjusted"}
_INTS = {*verify.INT, "n", "void"}
_TYPES = {
    **dict.fromkeys(_FLOATS, pa.float64()),
    **dict.fromkeys(_INTS, pa.int64()),
    **dict.fromkeys(("in_row_hash", "failed"), pa.bool_()),
}


class BundleTooLarge(ArgusError):
    status_code = 413
    code = "export_too_large"


# ---------------------------------------------------------------- files
class _Limit:
    """The bytes an export may take, on disk and as a finished file."""

    def __init__(self, most: int) -> None:
        self.most = most

    def check(self, size: int) -> None:
        if size > self.most:
            mb = 1024 * 1024
            raise BundleTooLarge(
                f"The bundle is larger than the limit of {self.most / mb:.0f} MB "
                "(ARGUS_EXPORT_MAX_BYTES). Raise it, or export a smaller stage"
            )


class _Rows:
    """One table as CSV and Parquet, written as the rows come."""

    def __init__(self, folder: Path, name: str, columns: Sequence[str], numbers: Iterable[str] = ()) -> None:
        self.columns, self.path = columns, folder / name
        self.count = 0
        types = {**_TYPES, **dict.fromkeys(numbers, pa.float64())}
        self._schema = pa.schema([(c, types.get(c, pa.string())) for c in columns])
        self._csv = self.path.with_suffix(".csv").open("w", encoding="utf-8", newline="")
        self._csv.write(",".join(columns) + "\n")
        self._parquet = pq.ParquetWriter(self.path.with_suffix(".parquet"), self._schema)
        self._held: list[dict[str, Any]] = []

    def add(self, rows: Iterable[dict[str, Any]]) -> None:
        for row in rows:
            self._csv.write(",".join(csv_cell(row[c]) for c in self.columns) + "\n")
            self._held.append({c: row[c] for c in self.columns})
            self.count += 1
            if len(self._held) >= ROW_GROUP:
                self._flush()

    def _flush(self) -> None:
        if self._held:
            self._parquet.write_table(pa.Table.from_pylist(self._held, schema=self._schema))
            self._held = []

    def size(self) -> int:
        return sum(self.path.with_suffix(x).stat().st_size for x in (".csv", ".parquet"))

    def close(self, caption: str) -> None:
        self._flush()
        self._parquet.add_key_value_metadata({"caption": caption})
        self._parquet.close()
        self._csv.close()
        self.path.with_suffix(".caption.txt").write_text(caption + "\n", encoding="utf-8")

    def abandon(self) -> None:
        self._csv.close()
        self._parquet.close()


class _Zip:
    """The bundle's files under one folder, each hashed as it is written."""

    def __init__(self, path: Path, folder: str, limit: _Limit) -> None:
        self.folder, self.limit, self.sums = folder, limit, dict[str, str]()
        self._file = path.open("wb")
        self._zip = zipfile.ZipFile(self._file, "w", zipfile.ZIP_DEFLATED, compresslevel=6)

    @contextmanager
    def open(self, name: str) -> Iterator[Any]:
        info = zipfile.ZipInfo(f"{self.folder}/{name}", _EPOCH)
        info.compress_type, info.create_system = zipfile.ZIP_DEFLATED, 3
        info.external_attr = 0o100644 << 16
        digest = hashlib.sha256()
        with self._zip.open(info, "w", force_zip64=True) as f:

            def write(data: bytes) -> None:
                digest.update(data)
                f.write(data)
                self.limit.check(self._file.tell())

            yield write
        self.sums[name] = digest.hexdigest()

    def text(self, name: str, content: str | bytes) -> None:
        with self.open(name) as write:
            write(content if isinstance(content, bytes) else content.encode())

    def json(self, name: str, value: Any) -> None:
        self.text(name, _readable(value))

    def file(self, name: str, path: Path) -> None:
        with self.open(name) as write, path.open("rb") as f:
            while chunk := f.read(1 << 20):
                write(chunk)

    def close(self) -> None:
        self._zip.close()
        self._file.close()
        self.limit.check(Path(self._file.name).stat().st_size)


def _readable(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def _time(value: datetime | None) -> str | None:
    at = utc(value)
    return at.isoformat() if at else None


# ---------------------------------------------------------------- gated datasets
@dataclass
class _Datasets:
    """The benchmarks a protocol names, and which trials may be shown in full."""

    rows: list[LabDataset] = field(default_factory=list)
    gated_names: list[str] = field(default_factory=list)  # gated ones the protocol names
    open_items: set[str] = field(default_factory=set)
    passages: GatedText = field(default_factory=GatedText)

    def is_gated(self, unit: str, dataset: str = "", scripted: bool = False) -> bool:
        """Did the trial use a gated item? Yes unless its benchmark or its item is known to be an open
        one: a wrong no would publish what the dataset's terms forbid."""
        if not self.gated_names:
            return False
        if dataset in ENTRIES:  # a scripted trial names a benchmark and uses none of its items
            return not scripted and dataset in self.gated_names
        return not (_names_in(unit) & self.open_items)


def _names_in(unit: str) -> set[str]:
    """Every tail of a unit's name ("confirm/r0/law/9001"): one of them is the item's key."""
    parts = unit.split("/")
    return {"/".join(parts[i:]) for i in range(len(parts))}


async def _datasets(db: AsyncSession, manifest_text: str) -> _Datasets:
    out = _Datasets()
    # A size rule can say "drop", which is also the name of a benchmark.
    manifest_text = manifest_text.replace('"over_limit":"drop"', "")
    stored = (await db.execute(select(LabDataset).order_by(LabDataset.name, LabDataset.revision))).scalars()
    named = {name for name in ENTRIES if name in manifest_text}
    gated = {name for name, e in ENTRIES.items() if e.withheld}
    for row in stored:
        if row.name in manifest_text:
            named.add(row.name)
            out.rows.append(row)
        if row.gated or row.name in gated:
            gated.add(row.name)
            items = await db.stream(select(LabItem.input, LabItem.truth).where(LabItem.dataset_id == row.id))
            async for given, truth in items:
                out.passages.add([given, truth])
    out.gated_names = sorted(named & gated)
    if out.gated_names:
        open_ids = [r.id for r in out.rows if r.name not in gated]
        keys = await db.execute(select(LabItem.item_key).where(LabItem.dataset_id.in_(open_ids)))
        out.open_items = set(keys.scalars())
    return out


# ---------------------------------------------------------------- the export
class _Export:
    def __init__(
        self,
        db: AsyncSession,
        study: LabStudy,
        stage: LabStage,
        protocol: LabProtocol,
        settings: Settings,
        limit: _Limit,
    ) -> None:
        self.db, self.study, self.stage, self.protocol, self.limit = db, study, stage, protocol, limit
        self.settings = settings
        self.blinded = False
        self.counts: dict[str, int] = {}
        self.cells: dict[tuple[str, str], dict[str, int]] = defaultdict(
            lambda: {"trials": 0, "done": 0, "failed": 0, "void": 0}
        )
        self.texts: dict[str, dict[str, bool]] = {"output": {}, "prompt": {}}  # sha256 -> gated
        self.units: set[str] = set()  # names an item of this stage can have
        self.notes: list[str] = []

    async def prepare(self) -> None:
        text = self.protocol.canonical or canonical(Manifest.model_validate(self.protocol.manifest)).decode()
        self.canonical = text
        self.manifest = Manifest.model_validate(self.protocol.manifest)
        self.datasets = await _datasets(self.db, text)
        self.items_used = await asyncio.to_thread(self._items_used)
        seen = (
            select(LabAttempt.worker_id)
            .join(LabTrial, LabTrial.id == LabAttempt.trial_id)
            .where(LabTrial.stage_id == self.stage.id)
            .group_by(LabAttempt.worker_id)
            .order_by(func.min(LabAttempt.started_at), LabAttempt.worker_id)
        )
        workers = list((await self.db.execute(seen)).scalars())
        # A worker's id holds the name of its machine (worker.Worker).
        self.workers = {w: f"worker {i}" if w else "" for i, w in enumerate(workers, 1)}
        self.clean = Cleaner(self.settings, [w.rsplit("-", 2)[0] for w in workers], self.datasets.passages)
        counts = await stages.counts(self.db, self.stage.id)
        total = sum(counts[s] for s in ("pending", "leased", "done", "void"))
        pending = max(self.stage.planned, total) - counts["done"] - counts["void"]
        self.blinded = results.is_blinded(self.stage, pending)

    def _items_used(self) -> set[tuple[str, str]]:
        """The benchmark items of this stage, where the pack's units name them in their parameters."""
        stage: Any = self.stage.stage
        try:
            m = with_units(self.manifest, stage, self.stage.units)
            units = load_pack(m.pack.name).units(stage, m)
        except (DatasetError, UnknownPack):  # its message can name a folder of this machine
            self.notes.append("The list of items may be short: a benchmark file was missing at the export.")
            return set()
        return {(u.params["dataset"], u.params["item"]) for u in units if "item" in u.params}

    # ------------------------------------------------------------ trials, attempts, scores
    async def _pages(self) -> AsyncIterator[tuple[list[Any], dict[Any, list[Any]], dict[Any, list[Any]]]]:
        t, a, s = (_core(x) for x in (LabTrial, LabAttempt, LabScore))
        after = -1
        while True:
            here = (t.c.stage_id == self.stage.id) & (t.c.order_index > after)
            page = list(
                (
                    await self.db.execute(select(t).where(here).order_by(t.c.order_index).limit(PAGE))
                ).mappings()
            )
            if not page:
                return
            here &= t.c.order_index <= page[-1]["order_index"]
            after = page[-1]["order_index"]
            attempts, scores = defaultdict(list), defaultdict(list)
            rows = await self.db.execute(
                select(a).join(t, t.c.id == a.c.trial_id).where(here).order_by(a.c.number)
            )
            for row in rows.mappings():
                attempts[row["trial_id"]].append(row)
            if not self.blinded:
                rows = await self.db.execute(
                    select(s, a.c.number.label("attempt"))
                    .join(a, a.c.id == s.c.attempt_id)
                    .join(t, t.c.id == s.c.trial_id)
                    .where(here)
                    .order_by(a.c.number, s.c.created_at, s.c.metric, s.c.oracle, s.c.oracle_version)
                )
                for row in rows.mappings():
                    scores[row["trial_id"]].append(row)
            yield page, attempts, scores

    async def tables(self, folder: Path) -> list[_Rows]:
        """Write trials, attempts and scores; learn on the way which texts they name."""
        out = [_Rows(folder, "trials", _TRIALS), _Rows(folder, "attempts", _ATTEMPTS)]
        if not self.blinded:
            out.append(_Rows(folder, "scores", _SCORES))
        self.head = verify.chain_start(
            {
                "stage": self.stage.stage,
                "repeat": self.stage.repeat,
                "planned": self.stage.planned,
                "settings_hash": self.stage.settings_hash,
            }
        )
        try:
            async for page in self._pages():
                await asyncio.to_thread(self._write_page, out, *page)
                self.limit.check(sum(r.size() for r in out))
        except BaseException:
            for r in out:
                r.abandon()
            raise
        return out

    def _write_page(self, out: list[_Rows], page: list[Any], attempts: Any, scores: Any) -> None:
        for trial in page:
            scripted = trial["data_class"] == "scripted"
            gated = self.datasets.is_gated(trial["unit"], trial["dataset"], scripted)
            row = self._trial(trial)
            out[0].add([row])
            out[1].add(self._attempt(trial, a, gated) for a in attempts[trial["id"]])
            if not self.blinded:
                out[2].add(self._score(trial, row, s, gated) for s in scores[trial["id"]])

    def _fields(self, row: Any, names: Iterable[str], marks: list[str]) -> dict[str, Any]:
        """The named fields as they may leave; ``marks`` gets the ones that were changed."""
        out: dict[str, Any] = {}
        for name in names:
            value = row[name]
            if isinstance(value, str):
                clean = self.clean.text(value, error=name == "error")
                if clean != value:
                    marks.append(name)
                value = clean
            elif isinstance(value, dict | list):
                value, changed = self.clean.dumped(_plain(value))
                if changed:
                    marks.append(name)
            elif isinstance(value, datetime):
                value = _time(value)
            out[name] = value
        return out

    def _trial(self, t: Any) -> dict[str, Any]:
        self.head = verify.chain(self.head, t)
        self.units |= _names_in(t["unit"])
        cell = self.cells[t["arm"], t["model_key"]]
        cell["trials"] += 1
        cell["done"] += t["state"] == "done"
        cell["void"] += t["state"] == "void"
        cell["failed"] += bool(t["failure"])
        marks: list[str] = []
        row = self._fields(t, (c for c in _TRIALS if c not in ("trial_id", "redacted")), marks)
        if self.blinded:  # a hash of an output tells it as soon as two outputs are alike
            row |= {"output_sha256": None, "row_hash": None}
        return {**row, "trial_id": str(t["id"]), "redacted": ";".join(marks)}

    def _attempt(self, t: Any, a: Any, gated: bool) -> dict[str, Any]:
        prompts = [p for p in a["detail"].get("prompts", ()) if re.fullmatch(r"[0-9a-f]{64}", str(p))]
        if not self.blinded:
            for kind, keys in (("output", [a["output_sha256"]]), ("prompt", prompts)):
                for key in filter(None, keys):
                    self.texts[kind][key] = gated or self.texts[kind].get(key, False)
        a, marks = dict(a), []
        if self.blinded:
            a |= {"detail": {}, "output_sha256": None}
        elif gated:
            if set(a["detail"]) - {"prompts"}:
                marks.append("detail")
                a["detail"] = {"withheld": WITHHELD, "prompts": prompts, **_numbers(a["detail"])}
            if a["error"]:
                marks.append("error")
                a["error"] = WITHHELD
        names = (c for c in _ATTEMPTS if c not in ("order_index", "worker", "redacted"))
        row = self._fields(a, names, marks)
        return {
            **row,
            "order_index": t["order_index"],
            "worker": self.workers.get(a["worker_id"], "worker"),
            "redacted": ";".join(marks),
        }

    def _score(self, t: Any, trial: dict[str, Any], s: Any, gated: bool) -> dict[str, Any]:
        s, marks = dict(s), []
        if gated and s["detail"]:
            marks.append("detail")
            s["detail"] = {"withheld": WITHHELD}
        row = self._fields(s, ("attempt", "metric", "value", "oracle", "oracle_version", "detail"), marks)
        ended, at = utc(t["finished_at"]), utc(s["created_at"])
        same = (
            *("order_index", "unit", "world", "dataset", "stratum"),
            *("arm", "model_key", "replicate", "data_class", "failure"),
        )
        return {
            **{c: trial[c] for c in same},
            **row,
            "scored_at": _time(at),
            "in_row_hash": ended is not None and at is not None and at <= ended,
            "redacted": ";".join(marks),
        }

    # ------------------------------------------------------------ stage, protocol, checks
    def describe(self) -> dict[str, Any]:
        """``stage.json``: what the tables add up to."""
        st, p = self.stage, self.protocol
        cells: list[dict[str, Any]] = [
            {"condition": arm, "model_key": model, **cell}
            for (arm, model), cell in sorted(self.cells.items())
        ]
        counts = {k: sum(c[k] for c in cells) for k in ("trials", "done", "failed", "void")}
        about, _ = self.clean.value(
            {
                "study": {
                    "key": self.study.key,
                    "name": self.study.name,
                    "pack": self.study.pack,
                    "description": self.study.description,
                },
                "void": cells,
                "anchor": p.anchor,
            }
        )
        return {
            "format": FORMAT,
            "study": about["study"],
            "stage": st.stage,
            "repeat": st.repeat,
            "data_class": st.data_class,
            "data_class_text": bundle_text.DATA_CLASS_TEXT[st.data_class],
            "state": st.state,
            "planned": st.planned,
            "pending": max(st.planned, counts["trials"]) - counts["done"] - counts["void"],
            "units_per_world": st.units,
            "counts": counts,
            "void": about["void"],
            "blinded": self.blinded,
            "unblinded_at": _time(st.unblinded_at),
            "commit": st.commit,
            "settings_hash": st.settings_hash,
            "head_hash": self.head,
            "cost_usd": st.spent_usd,
            "cap_usd": st.cap_usd,
            "started_at": _time(st.created_at),
            "finished_at": _time(st.finished_at),
            "protocol": {
                "version": p.version,
                "sha256": p.sha256,
                "frozen_at": _time(p.frozen_at),
                "commit": p.commit,
                "image_digest": p.image_digest.rpartition("@")[2] if p.image_digest else None,
                "deps_hash": p.deps_hash,
                "anchor": about["anchor"],
            },
            "gated_datasets": self.datasets.gated_names,
        }

    async def protocol_files(self, z: _Zip) -> None:
        text = self.canonical
        cleaned, changed = self.clean.manifest(json.loads(text))
        if changed:
            text = dumps(cleaned)
            self.notes.append(
                "Values of the protocol were taken out before the export, so its hash cannot be recomputed "
                f"from this copy: {', '.join(sorted(changed))}."
            )
        p = self.protocol
        if p.frozen_at is None:
            self.notes.append("The protocol is a draft. It was not frozen before these trials ran.")
        z.text("protocol/manifest.canonical.json", text)
        z.json("protocol/manifest.json", cleaned)
        z.json(
            "protocol/protocol.json",
            {
                "version": p.version,
                "sha256": p.sha256,
                "frozen_at": _time(p.frozen_at),
                "redacted": sorted(changed),
                "prompts": self._templates(z),
            },
        )
        deviations = (
            await self.db.execute(
                select(LabDeviation)
                .where(LabDeviation.protocol_id == p.id)
                .order_by(LabDeviation.created_at, LabDeviation.id)
            )
        ).scalars()
        rows: list[dict[str, Any]] = [
            {"kind": d.kind, "at": _time(d.created_at), "reason": d.reason, "change": d.change}
            for d in deviations
        ]
        if rows:
            self.notes.append(
                f"{len(rows)} deviation{'s' if len(rows) > 1 else ''} from the protocol recorded, in "
                "`protocol/deviations.json`: "
                + " ".join(f"({r['at'][:10]}) {self.clean.text(r['reason'])}" for r in rows)
            )
        z.json("protocol/deviations.json", self.clean.value(rows)[0])
        anchors = (
            await self.db.execute(
                select(LabAnchor)
                .where(LabAnchor.study_id == self.study.id)
                .order_by(LabAnchor.created_at, LabAnchor.id)
            )
        ).scalars()
        z.json(
            "protocol/anchors.json",
            self.clean.value(
                [
                    {
                        "stage": a.stage,
                        "head_hash": a.head_hash,
                        "location": a.location,
                        "at": _time(a.created_at),
                        "this_protocol": a.protocol_id == p.id,
                    }
                    for a in anchors
                ]
            )[0],
        )

    def _templates(self, z: _Zip) -> list[dict[str, Any]]:
        """The pack's prompt files, where they are still the ones the protocol names."""
        try:
            files = load_pack(self.manifest.pack.name).prompts()
        except (UnknownPack, ImportError):
            files = {}
        out = []
        for name, named in sorted(self.manifest.prompts.items()):
            digest, text = named.removeprefix("sha256:"), files.get(name)
            row: dict[str, Any] = {"name": name, "sha256": digest, "file": None, "redacted": False}
            if text is not None and sha256_text(text) == digest:
                clean = self.clean.text(text)
                row |= {"file": f"protocol/prompts/{bundle_text.slug(name)}.md", "redacted": clean != text}
                z.text(row["file"], clean)
            out.append(row)
        return out

    async def checks(self) -> list[dict[str, Any]]:
        st = self.stage
        rows = (
            await self.db.execute(
                select(LabCheck)
                .where(
                    LabCheck.commit == st.commit,
                    LabCheck.settings_hash == st.settings_hash,
                    or_(LabCheck.study_id == self.study.id, LabCheck.study_id.is_(None)),
                )
                .order_by(LabCheck.check_id, LabCheck.created_at, LabCheck.id)
            )
        ).scalars()
        found: list[dict[str, Any]] = [
            {
                "id": c.check_id,
                "status": c.status,
                "summary": c.summary,
                "at": _time(c.created_at),
                "commit": c.commit,
                "settings_hash": c.settings_hash,
                # Evidence can hold scores (C13 lists them), which stay closed with the stage.
                "evidence": None if self.blinded else c.evidence,
            }
            for c in rows
        ]
        if not found:
            self.notes.append("No instrument check is stored for this commit and these settings.")
        elif failed := sorted({c["id"] for c in found if c["status"] == "fail"}):
            self.notes.append(
                f"Instrument checks failed at least once: {', '.join(failed)}. See `checks.json`."
            )
        return self.clean.value(found)[0]

    # ------------------------------------------------------------ prompts, outputs, items
    async def write_texts(self, z: _Zip, kind: str) -> None:
        texts, counts = self.texts[kind], {"redacted": 0, "withheld": 0, "missing": 0}
        keys = sorted(texts)
        with z.open(f"data/{kind}s.jsonl") as write:
            for i in range(0, len(keys), BLOBS):
                part = keys[i : i + BLOBS]
                rows = await self.db.execute(
                    select(LabBlob.sha256, LabBlob.size, LabBlob.data).where(LabBlob.sha256.in_(part))
                )
                stored = {row.sha256: row for row in rows}

                def one(part: list[str] = part, stored: dict[str, Any] = stored) -> None:
                    for key in part:
                        record = self._text(key, stored.get(key), texts[key])
                        for state in counts:
                            counts[state] += bool(record.get(state))
                        write((dumps(record) + "\n").encode())

                await asyncio.to_thread(one)
        for state, n in counts.items():
            if n:
                self.notes.append(f"{n} of {len(keys)} {kind}s {'is' if n == 1 else 'are'} {state}.")

    def _text(self, key: str, row: Any, gated: bool) -> dict[str, Any]:
        if row is None:
            return {"sha256": key, "missing": True}
        out: dict[str, Any] = {"sha256": key, "size": row.size}
        if gated:
            return out | {"withheld": "gated dataset"}
        try:
            text = zlib.decompress(row.data).decode()
        except UnicodeDecodeError:  # nothing can look for a key in it
            return out | {"withheld": "not text"}
        clean = self.clean.text(text)
        if clean == WITHHELD:
            return out | {"withheld": "gated dataset"}
        return out | {"text": clean} | ({"redacted": True} if clean != text else {})

    async def items(self, z: _Zip) -> None:
        """The items this stage used: open ones as they are, gated ones as ID and hash."""
        rows = [
            {
                "name": d.name,
                "revision": d.revision,
                "sha256": d.sha256,
                "source": d.source,
                "licence": d.licence,
                "gated": d.gated or d.name in self.datasets.gated_names,
                "items": d.item_count,
                "excluded": d.excluded,
            }
            for d in self.datasets.rows
        ]
        z.json("data/datasets.json", self.clean.value(rows)[0])
        with z.open("data/items.jsonl") as write:
            for d, about in zip(self.datasets.rows, rows, strict=True):
                items = select(LabItem).where(LabItem.dataset_id == d.id).order_by(LabItem.item_key)
                async for item in await self.db.stream_scalars(items.execution_options(yield_per=200)):
                    if item.item_key not in self.units and (d.name, item.item_key) not in self.items_used:
                        continue
                    write((dumps(self._item(d.name, item, bool(about["gated"]))) + "\n").encode())

    def _item(self, dataset: str, item: LabItem, gated: bool) -> dict[str, Any]:
        from argus.research.datasets import export_item

        row, changed = self.clean.value(export_item(dataset, item, gated=gated))
        return row | ({"redacted": sorted(changed)} if changed else {})

    # ------------------------------------------------------------ results
    async def results(self, trials: list[dict[str, Any]]) -> list[dict[str, Any]]:
        st = self.stage
        found = await results.latest_results(
            self.db, self.study, st.stage, st.repeat, protocol_id=st.protocol_id
        )
        related = await correlations.of_stage(self.db, st)
        if not found:
            self.notes.append(
                f"No results are stored. Compute them with `argus-lab results {self.study.key} "
                f"--stage {st.stage} --repeat {st.repeat}` and export again."
            )
        hashes: dict[str, str] = {}

        async def holds(r: LabResult) -> bool:
            key = json.dumps(r.query, sort_keys=True)
            if key not in hashes:
                hashes[key] = await asyncio.to_thread(verify.set_hash, trials, r.query)
            return hashes[key] == r.trial_set_hash

        # Correlations were corrected as a family, so they stay or go as one.
        broken = {r.detail["family_id"] for r in related if not await holds(r)}
        fresh, old = [], 0
        for r in [*found, *related]:
            if r.detail.get("family_id") in broken or not await holds(r):
                old += 1
                continue
            row = {c.name: getattr(r, c.name) for c in _core(LabResult).c}
            left = ("id", "study_id", "protocol_id", "stage", "repeat", "series_id")
            row = {k: v for k, v in row.items() if k not in left}
            fresh.append(self.clean.value(row | {"created_at": _time(r.created_at)})[0])
        if old:
            self.notes.append(
                f"{old} stored result{'s' if old > 1 else ''} rested on trials that have changed since and "
                "were left out. Compute the results again and export again."
            )
        order = {name: i for i, name in enumerate([*self.manifest.outcomes, *self.manifest.conditions])}

        def place(r: dict[str, Any]) -> tuple[Any, ...]:
            q = r["query"]
            where = (order.get(q["metric"], -1), order.get(q["arms"][0], -1))
            kind = "descriptive" if verify.is_rate(r) else r["kind"]
            return (_KIND_ORDER[kind], r["model_key"], where if kind == "descriptive" else (), r["contrast"])

        rest = [r for r in fresh if r["kind"] == correlations.KIND]  # in the order they were stored
        fresh = [r for r in fresh if r["kind"] != correlations.KIND]
        return sorted(fresh, key=lambda r: (*place(r), r["created_at"])) + rest

    def outcomes(self, folder: Path, trials: list[dict[str, Any]]) -> _Rows:
        """The value of each done trial as the analysis takes it: one row per trial and outcome."""
        out = _Rows(folder, "outcomes", _OUTCOMES)
        declared = self.manifest.params.get("failure_scores") or {}
        shared = "order_index unit world dataset stratum arm model_key replicate data_class".split()
        out.add(
            {c: t[c] for c in shared}
            | {
                "outcome": metric,
                "type": outcome.type,
                "value": verify.outcome_value(t, metric, outcome.oracle, declared),
                "failed": bool(t["failure"]),
            }
            for metric, outcome in self.manifest.outcomes.items()
            for t in trials
            if t["state"] == "done" and outcome.world in (None, t["world"])
        )
        return out

    def measures(self, folder: Path, trials: list[dict[str, Any]]) -> _Rows:
        """Everything that was measured about each finished trial: one row per trial."""
        measured = verify.Measured(trials, json.loads(self.canonical))
        columns = [*correlation_text.DATA, *measured.names]
        out = _Rows(folder, "measures", columns, measured.names)
        here = correlation_text.round_name(self.stage.stage, self.stage.repeat)
        out.add(
            {c: t.get(c) for c in correlation_text.DATA}
            | {"round": here}
            | {name: values.get(name) for name in measured.names}
            for t, values in zip(measured.done, measured.values, strict=True)
        )
        return out


def _numbers(detail: dict[str, Any]) -> dict[str, Any]:
    """The recorded measures of an attempt whose detail is withheld: numbers tell nothing of an item."""
    said = detail.get("measures")
    kept = {k: v for k, v in said.items() if verify.number(v) is not None} if isinstance(said, dict) else {}
    return {"measures": kept} if kept else {}


def _core(model: Any) -> Table:
    return Base.metadata.tables[model.__tablename__]


async def _write(x: _Export, z: _Zip, tmp: Path) -> None:
    tables = await x.tables(tmp)
    about = x.describe()
    names = {
        "trials": "Trials, one row each.",
        "attempts": "Attempts, one row for every try at a trial.",
        "scores": "Scores as the oracles gave them, one row per trial, attempt and metric.",
    }
    for rows in tables:
        await asyncio.to_thread(rows.close, bundle_text.caption(about, names[rows.path.name]))
    files = [r.path.name for r in tables]

    found: list[dict[str, Any]] = []
    if not x.blinded:

        def reread() -> list[dict[str, Any]]:
            """The trials as the CSV files give them, which is what a reader will have."""
            root = tmp.parent
            return [verify.light(t) for t in verify.trials(str(root))]

        trials = await asyncio.to_thread(reread)
        found = await x.results(trials)
        outcomes = await asyncio.to_thread(x.outcomes, tmp, trials)
        text = "The value of each done trial as the analysis uses it, failures included."
        await asyncio.to_thread(outcomes.close, bundle_text.caption(about, text))
        files.append("outcomes")
        measures = await asyncio.to_thread(x.measures, tmp, trials)
        text = "Every measure of each done trial: outcomes, other scores, cost, time and what was recorded."
        await asyncio.to_thread(measures.close, bundle_text.caption(about, text))
        files.append("measures")
        flat = _Rows(tmp, "results", _RESULTS)
        flat.add(
            r
            | {
                "method": r["detail"].get("method"),
                "void": sum(v["void"] for v in r["detail"].get("void", ())),
            }
            for r in found
        )
        flat.close(bundle_text.caption(about, "Results, with the void trials behind each."))

    z.json("stage.json", about)
    await x.protocol_files(z)
    z.json("checks.json", await x.checks())
    for name in files:
        for suffix in (".csv", ".parquet", ".caption.txt"):
            await asyncio.to_thread(z.file, f"data/{name}{suffix}", tmp / f"{name}{suffix}")
    if not x.blinded:
        await x.write_texts(z, "output")
        await x.write_texts(z, "prompt")
        await x.items(z)
        z.json("results.json", {"data_class": x.stage.data_class, "results": found})
        for suffix in (".csv", ".caption.txt"):
            z.file(f"tables/results{suffix}", tmp / f"results{suffix}")
        related = [r for r in found if r["kind"] == correlations.KIND]
        others = [r for r in found if r["kind"] != correlations.KIND]
        more = correlation_text.tex_tables(about, related)
        for name, content in bundle_text.tables(about, others, more).items():
            z.text(f"tables/{name}", content)
        z.text("analysis/mixed_model.R", bundle_text.r_script(about, list(x.manifest.conditions)))
        if related:
            here = correlation_text.round_name(x.stage.stage, x.stage.repeat)
            listed = correlation_text.table(
                correlation_text.LIST, (correlation_text.flat(r, here) for r in related)
            )
            z.text("tables/correlations.csv", listed)
            text = bundle_text.caption(about, f"Correlations between measures. {correlation_text.NOT_CAUSE}")
            z.text("tables/correlations.caption.txt", text + "\n")
            script = correlation_text.r_script(
                x.stage.data_class, "data/measures.csv", "tables/correlations.csv"
            )
            z.text("analysis/correlations.R", script)
        z.text("recompute.py", (_HERE / "bundle_recompute.py").read_bytes())
    if x.datasets.gated_names:
        x.notes.append(
            f"The terms of {', '.join(x.datasets.gated_names)} forbid posting its items. They appear as ID "
            "and hash, and the prompts, outputs and details of trials that used them are withheld."
        )
    z.text("verify.py", (_HERE / "bundle_verify.py").read_bytes())
    z.text("README.md", bundle_text.readme(about, x.notes))
    # Last, and without itself.
    z.text(verify.SUMS, "".join(f"{z.sums[name]}  {name}\n" for name in sorted(z.sums)))


async def build(
    db: AsyncSession,
    study: LabStudy,
    stage: str,
    out: Path,
    repeat: int = 0,
    *,
    settings: Settings | None = None,
    max_bytes: int | None = None,
    row: LabStage | None = None,
) -> Path:
    """Write the bundle of one stage and repeat to ``out`` and return its path. Reads the database
    only. A folder as ``out`` gets a file named after the stage. ``row`` names the stage exactly, where
    an edited protocol has started a newer one of the same name.

    A confirmatory stage with trials to run is exported without scores, texts and results, because
    each of them could tell how the conditions compare. ``max_bytes`` (default:
    ``ARGUS_EXPORT_MAX_BYTES``) bounds the finished file and the tables written on the way.
    """
    settings = settings or get_settings()
    limit = _Limit(max_bytes or settings.export_max_bytes)
    row = row or await results._stage_row(db, study, stage, repeat)
    protocol = await db.get_one(LabProtocol, row.protocol_id)
    name = f"{bundle_text.slug(study.key)}-{row.stage}-r{row.repeat}"
    out = out / f"{name}.zip" if await asyncio.to_thread(out.is_dir) else out
    if not await asyncio.to_thread(out.parent.is_dir):
        raise ArgusError(f"There is no folder {out.parent} to write the bundle to")
    x = _Export(db, study, row, protocol, settings, limit)
    await x.prepare()
    # Next to its place, so that a broken export never lies there under the final name.
    part = out.with_name(f".{out.name}.{uuid.uuid4().hex[:8]}.part")
    try:
        with tempfile.TemporaryDirectory(prefix="argus-lab-export-") as folder:
            data = Path(folder) / "data"
            await asyncio.to_thread(data.mkdir)
            z = _Zip(part, name, limit)
            try:
                await _write(x, z, data)
            finally:
                await asyncio.to_thread(z.close)
        await asyncio.to_thread(os.replace, part, out)
    finally:
        await asyncio.to_thread(part.unlink, missing_ok=True)
    return out
