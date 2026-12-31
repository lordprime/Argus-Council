"""Which benchmarks the Lab knows, where each comes from, and how one is fetched and checked.

A dataset is pinned to a revision and a SHA-256. The checksum is compared before anything reads the
content. Where no checksum is pinned here yet, loading is refused until the study's manifest gives
one (``params.datasets.<name>.sha256``), which ``argus-lab datasets pin`` computes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO, Literal

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from argus.research.datasets import (
    ChecksumMismatch,
    Collector,
    Dataset,
    DatasetError,
    DatasetFormatError,
    Describe,
    NotPinned,
    UnknownDataset,
    evalplus,
    mmlu_pro,
    musique,
    realmistake,
)
from argus.research.tables import LabCheck, LabDataset

NOT_PINNED = "not pinned yet"
_MB = 1024 * 1024
_CHUNK = 1024 * 1024
_HF = "https://huggingface.co"
_REVISION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")


@dataclass(frozen=True)
class Entry:
    name: str
    revision: str | None  # None: not pinned yet
    sha256: str | None  # None: not pinned yet
    licence: str  # as stated at ``licence_url``
    licence_url: str
    source: str
    studies: tuple[str, ...]
    oracle: str
    note: str
    url: str | None = None  # None: never downloaded, the user supplies the files
    filename: str = ""
    max_bytes: int = 64 * _MB
    gated: bool = False
    parse: Callable[[dict[str, BinaryIO]], Collector] | None = None  # None: generated, not loaded
    describe: Describe | None = None


_EVALPLUS_NOTE = (
    "Public tests are the benchmark's original ones. The tests EvalPlus added are hidden: they are "
    "stored with the answer and never enter a prompt."
)

ENTRIES: dict[str, Entry] = {
    e.name: e
    for e in (
        Entry(
            name="team_fdr_worlds",
            revision="generated",
            sha256=None,
            licence="MIT",
            licence_url="https://github.com/lordprime/Argus-Council/blob/main/LICENSE",
            source="Generated from the study's seed",
            studies=("team-fdr", "team-fdr-attack"),
            oracle="effect_set",
            note="Made new for every trial, so no model can have seen it. There is no file to pin.",
        ),
        Entry(
            name="humaneval_plus",
            revision="v0.1.10",
            sha256="272720b90ac375502c8ed23cd791c2a93dfb22a911641a494da74a426c09f101",
            licence="Apache-2.0",
            licence_url="https://github.com/evalplus/humanevalplus_release/blob/main/LICENSE",
            source="https://github.com/evalplus/humanevalplus_release",
            url="https://github.com/evalplus/humanevalplus_release/releases/download/v0.1.10/HumanEvalPlus.jsonl.gz",
            filename="HumanEvalPlus.jsonl.gz",
            max_bytes=16 * _MB,
            studies=("oversight-authority",),
            oracle="hidden_tests",
            note=_EVALPLUS_NOTE,
            parse=evalplus.parse_humaneval,
            describe=evalplus.describe,
        ),
        Entry(
            name="mbpp_plus",
            revision="v0.2.0",
            sha256="af43697e8791c4c149bdfd6b489d8b5412507551ac20e28a439f650b8225db63",
            licence="Apache-2.0",
            licence_url="https://github.com/evalplus/mbppplus_release/blob/main/LICENSE",
            source="https://github.com/evalplus/mbppplus_release",
            url="https://github.com/evalplus/mbppplus_release/releases/download/v0.2.0/MbppPlus.jsonl.gz",
            filename="MbppPlus.jsonl.gz",
            max_bytes=16 * _MB,
            studies=("oversight-authority",),
            oracle="hidden_tests",
            note=_EVALPLUS_NOTE,
            parse=evalplus.parse_mbpp,
            describe=evalplus.describe,
        ),
        Entry(
            name="musique_ans",
            revision="v1.0",
            sha256=None,
            licence="CC BY 4.0",
            licence_url="https://github.com/StonyBrookNLP/musique#data",
            source="https://github.com/StonyBrookNLP/musique",
            url="https://drive.usercontent.google.com/download?id=1tGdADlNjWFaHLeZZGShh2IRcpO6Lv24h&export=download&confirm=t",
            filename="musique_v1.0.zip",
            max_bytes=1024 * _MB,
            studies=("oversight-authority", "critique-visibility"),
            oracle="span",
            note=(
                "Development split of the answerable set. Items over the 20,000 character limit are sent "
                "as workspace files or left out, as the manifest says."
            ),
            parse=musique.parse,
            describe=musique.describe,
        ),
        Entry(
            name="mmlu_pro",
            revision="24ac2da5bb7c7b42ea1a984c6b535e35a73d30b3",
            sha256=None,
            licence="MIT",
            licence_url=f"{_HF}/datasets/TIGER-Lab/MMLU-Pro",
            source=f"{_HF}/datasets/TIGER-Lab/MMLU-Pro",
            url=(
                f"{_HF}/datasets/TIGER-Lab/MMLU-Pro/resolve/24ac2da5bb7c7b42ea1a984c6b535e35a73d30b3"
                "/data/test-00000-of-00001.parquet"
            ),
            filename="test-00000-of-00001.parquet",
            studies=("oversight-authority", "critique-visibility"),
            oracle="choice",
            note="Test split, sampled by discipline.",
            parse=mmlu_pro.parse,
            describe=mmlu_pro.describe,
        ),
        Entry(
            name="realmistake",
            revision=None,
            sha256=None,
            licence="CC BY-SA 4.0",
            licence_url="https://github.com/psunlpgroup/ReaLMistake/blob/main/LICENSE.md",
            source=f"{_HF}/datasets/ryokamoi/realmistake",
            max_bytes=64 * _MB,
            gated=True,
            studies=("critique-visibility",),
            oracle="choice",
            note=(
                "Gated: accept the terms at the source with your own account, then supply the files. The "
                "terms forbid posting examples in plain text, so items leave the Lab as ID and hash only."
            ),
            parse=realmistake.parse,
            describe=realmistake.describe,
        ),
    )
}


def entry(name: str) -> Entry:
    try:
        return ENTRIES[name]
    except KeyError:
        raise UnknownDataset(f"No dataset named {name!r}. Known: {', '.join(ENTRIES)}") from None


# ------------------------------------------------------------------ files and checksums
def _root(data_dir: str | Path | None) -> Path:
    if data_dir is None:
        from argus.core.config import get_settings

        data_dir = get_settings().data_dir
    return Path(data_dir) / "lab" / "datasets"


def cached_path(name: str, revision: str, data_dir: str | Path | None = None) -> Path:
    e = entry(name)
    if not _REVISION.fullmatch(revision):
        raise DatasetError(f"{name}: {revision[:100]!r} is not a revision (a tag or a commit hash)")
    base = _root(data_dir) / name / revision
    return base / e.filename if e.filename else base


@contextmanager
def _opened(e: Entry, path: Path) -> Iterator[tuple[str, int, dict[str, BinaryIO]]]:
    """The checksum, size and open files of a local copy. Parsing reads the same handles that were
    hashed, so a file swapped in between is not read."""
    if path.is_dir():
        if e.filename:
            raise DatasetError(f"{e.name}: {path} is a directory; give the file {e.filename}")
        # Without following links: a dataset folder has no business pointing outside itself.
        paths = sorted(
            (p.relative_to(path).as_posix(), p)
            for p in path.rglob("*")
            if p.is_file() and not p.is_symlink() and realmistake.wanted(p.relative_to(path).as_posix())
        )
    elif path.is_file():
        paths = [("/".join(path.parts[-2:]), path)]
    else:
        raise DatasetError(f"{e.name}: no file at {path}")
    files: dict[str, BinaryIO] = {}
    try:
        size = 0
        digests = []
        for rel, p in paths:
            handle: BinaryIO = p.open("rb")
            files[rel] = handle
            digest = hashlib.sha256()
            while chunk := handle.read(_CHUNK):
                size += len(chunk)
                if size > e.max_bytes:
                    raise DatasetError(f"{e.name}: larger than the limit of {e.max_bytes} bytes")
                digest.update(chunk)
            handle.seek(0)
            digests.append((rel, digest.hexdigest()))
        if e.filename:
            combined = digests[0][1]
        else:  # several files: the hash of their sorted "path hash" lines
            tails = sorted("/".join(rel.split("/")[-2:]) + " " + d for rel, d in digests)
            combined = hashlib.sha256("\n".join(tails).encode()).hexdigest()
        yield combined, size, files
    finally:
        for handle in files.values():
            handle.close()


def _download(
    e: Entry, url: str, target: Path, client: httpx.Client | None, token: str | None = None
) -> None:
    """Stream ``url`` to ``target``, no further than the size limit. The file appears under its name
    only once it is whole."""
    target.parent.mkdir(parents=True, exist_ok=True)
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(60, connect=15))
    # httpx drops the header when a redirect leaves the host, so the token stays with the source.
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    fd, part = tempfile.mkstemp(dir=target.parent, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f, client.stream("GET", url, headers=headers, follow_redirects=True) as r:
            if r.url.scheme != "https":
                raise DatasetError(f"{e.name}: the source redirected to an address without TLS")
            if r.status_code in (401, 403) and e.gated:
                raise DatasetError(
                    f"{e.name}: the source refused the download. Accept its terms at {e.source} with your "
                    "own account, and use a token of that account."
                )
            if r.status_code != 200:
                raise DatasetError(f"{e.name}: the source answered HTTP {r.status_code}")
            if "text/html" in r.headers.get("content-type", ""):
                raise DatasetError(
                    f"{e.name}: the source sent a web page, not the file. Download it by hand from "
                    f"{e.source} and pass it with --file."
                )
            size = 0
            for chunk in r.iter_bytes(_CHUNK):
                size += len(chunk)
                if size > e.max_bytes:
                    raise DatasetError(f"{e.name}: the download passed the limit of {e.max_bytes} bytes")
                f.write(chunk)
        os.replace(part, target)
    except httpx.HTTPError as exc:
        raise DatasetError(f"{e.name}: the download failed ({type(exc).__name__})") from exc
    finally:
        Path(part).unlink(missing_ok=True)
        if own:
            client.close()


def _download_gated(e: Entry, revision: str, target: Path, token: str, client: httpx.Client | None) -> None:
    """The gated files of a Hugging Face dataset, with a token of an account that accepted its terms."""
    if len(revision) != 40 or not all(c in "0123456789abcdef" for c in revision):
        raise DatasetError(f"{e.name}: give the full commit hash of the revision, not {revision!r}")
    repo = e.source.removeprefix(f"{_HF}/datasets/")
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(60, connect=15))
    target.parent.mkdir(parents=True, exist_ok=True)
    # Moved into place only when every file is there: half a dataset would get a checksum of its own.
    part = Path(tempfile.mkdtemp(dir=target.parent, suffix=".part"))
    try:
        listing = part / ".listing.json"
        _download(e, f"{_HF}/api/datasets/{repo}/tree/{revision}?recursive=true", listing, client, token)
        try:
            paths = [r["path"] for r in json.loads(listing.read_bytes())]
        except (ValueError, TypeError, KeyError) as exc:
            raise DatasetFormatError(f"{e.name}: the source's file list is not readable") from exc
        finally:
            listing.unlink(missing_ok=True)
        for path in paths:
            if not isinstance(path, str) or not realmistake.wanted(path):
                continue
            if len(parts := path.split("/")) != 2 or parts[1].startswith("."):
                raise DatasetFormatError(f"{e.name}: unexpected path in the source's file list")
            _download(e, f"{_HF}/datasets/{repo}/resolve/{revision}/{path}", part / path, client, token)
        os.replace(part, target)
    finally:
        shutil.rmtree(part, ignore_errors=True)
        if own:
            client.close()


def _pin_help(e: Entry) -> str:
    given = " --file <path>" if e.url is None else ""
    return (
        f"Run `argus-lab datasets pin {e.name}{given}`: it computes the SHA-256 and prints it. Put it in the "
        f"manifest as params.datasets.{e.name}.sha256."
    )


def _local(
    e: Entry,
    revision: str,
    path: str | Path | None,
    data_dir: str | Path | None,
    token: str | None,
    client: httpx.Client | None,
) -> Path:
    """A local copy: the file given, the cached one, or a fresh download."""
    if path is not None:
        return Path(path)
    cached = cached_path(e.name, revision, data_dir)
    if cached.is_file() or (cached.is_dir() and any(cached.iterdir())):
        return cached
    if e.url is not None and revision == e.revision:
        _download(e, e.url, cached, client)
    elif e.gated and token:
        _download_gated(e, revision, cached, token, client)
    elif e.gated:
        raise DatasetError(
            f"{e.name} is gated. Accept its terms at {e.source} with your own account, then pass the "
            "downloaded data directory, or the full commit hash and a token of that account."
        )
    else:
        raise DatasetError(f"{e.name}: only revision {e.revision} has a known address; pass a local file")
    return cached


def load(
    name: str,
    revision: str,
    *,
    sha256: str | None = None,
    path: str | Path | None = None,
    data_dir: str | Path | None = None,
    token: str | None = None,
    client: httpx.Client | None = None,
) -> Dataset:
    """The dataset at this exact revision. ``sha256`` is the manifest's checksum, needed only where
    none is pinned here. Blocking: call it in a thread from async code."""
    e = entry(name)
    if e.parse is None or e.describe is None:
        raise DatasetError(f"{name} is generated by its study pack from the seed; there is no file to load")
    if not revision:
        raise NotPinned(f"{name}: say which revision to load ({e.revision or 'the one you downloaded'})")
    pinned = e.sha256 if revision == e.revision else None
    if pinned and sha256 and pinned != sha256.lower():
        raise ChecksumMismatch(f"{name} {revision}: the manifest's checksum is not the one pinned here")
    expected = pinned or (sha256 or "").lower()
    if not expected:
        raise NotPinned(f"{name} {revision} is not pinned yet: no checksum is known for it. {_pin_help(e)}")
    local = _local(e, revision, path, data_dir, token, client)
    with _opened(e, local) as (actual, _, files):
        if actual != expected:
            raise ChecksumMismatch(
                f"{name} {revision}: the file at {local} has SHA-256 {actual}, expected {expected}. "
                "It was not read. Remove it and load again, or get the right revision."
            )
        parsed = e.parse(files)
    return Dataset(
        name=name,
        revision=revision,
        sha256=actual,
        source=e.source,
        licence=f"{e.licence} ({e.licence_url})",
        oracle=e.oracle,
        gated=e.gated,
        describe=e.describe,
        items=tuple(parsed.items),
        excluded=tuple(parsed.excluded),
    )


@dataclass(frozen=True)
class Pin:
    name: str
    revision: str
    sha256: str
    size: int
    path: str
    known: bool | None  # does it match the checksum pinned in the code? None: none is

    def __str__(self) -> str:
        lines = [f"{self.name} {self.revision}", f"sha256 {self.sha256}", f"{self.size} bytes at {self.path}"]
        if self.known is None:
            lines.append(f'Manifest: params.datasets.{self.name}.sha256 = "{self.sha256}"')
        else:
            lines.append(
                "Matches the pinned checksum." if self.known else "DOES NOT match the pinned checksum."
            )
        return "\n".join(lines)


def pin(
    name: str,
    *,
    revision: str | None = None,
    path: str | Path | None = None,
    data_dir: str | Path | None = None,
    token: str | None = None,
    client: httpx.Client | None = None,
) -> Pin:
    """Compute the checksum of a local file, or of a fresh download. It reads the bytes only; the
    person who runs it decides that this is the right file."""
    e = entry(name)
    if e.parse is None:
        raise DatasetError(f"{name} is generated from the study's seed; there is nothing to pin")
    revision = revision or e.revision
    if not revision:
        raise DatasetError(f"{name}: say which revision this is (the commit hash you downloaded)")
    local = _local(e, revision, path, data_dir, token, client)
    with _opened(e, local) as (digest, size, files):
        if not files:
            raise DatasetError(f"{name}: no benchmark file under {local}")
    known = digest == e.sha256 if e.sha256 and revision == e.revision else None
    return Pin(name, revision, digest, size, str(local), known)


def fetch(
    name: str,
    *,
    revision: str | None = None,
    path: str | Path | None = None,
    data_dir: str | Path | None = None,
    token: str | None = None,
    client: httpx.Client | None = None,
) -> Pin:
    """:func:`pin`, and the file is where the studies look for it afterwards. One that is not the
    pinned file is reported and not kept."""
    found = pin(name, revision=revision, path=path, data_dir=data_dir, token=token, client=client)
    target = cached_path(name, found.revision, data_dir)
    source = Path(found.path)
    if found.known is False or source.resolve() == target.resolve():
        return found
    if target.exists():
        if pin(name, revision=found.revision, path=target).sha256 != found.sha256:
            raise DatasetError(
                f"{name} {found.revision}: another file is already at {target}. Remove it first"
            )
        return replace(found, path=str(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(source, target)
    else:
        shutil.copyfile(source, target)
    return replace(found, path=str(target))


# ------------------------------------------------------------------ what the interface shows
class SelfTestState(BaseModel):
    status: Literal["pass", "fail", "not_run"] = "not_run"
    checked: int = 0
    failed: int = 0


class DatasetInfo(BaseModel):
    name: str
    revision: str
    sha256: str | None
    licence: str
    licence_url: str
    source: str
    gated: bool
    studies: list[str]
    oracle: str
    item_count: int | None = None  # None: not loaded, so not known
    excluded: int = 0
    loaded: bool = False
    self_test: SelfTestState = Field(default_factory=SelfTestState)
    note: str


def infos() -> list[DatasetInfo]:
    return [
        DatasetInfo(
            name=e.name,
            revision=e.revision or NOT_PINNED,
            sha256=e.sha256,
            licence=e.licence,
            licence_url=e.licence_url,
            source=e.source,
            gated=e.gated,
            studies=list(e.studies),
            oracle=e.oracle,
            note=e.note
            if e.sha256 or e.parse is None
            else f"{e.note} Checksum not pinned yet. {_pin_help(e)}",
        )
        for e in ENTRIES.values()
    ]


async def dataset_infos(db: AsyncSession) -> list[DatasetInfo]:
    """The registry with what is stored, and the newest self-test (check C2, whose evidence is
    ``{"datasets": {name: SelfTest.as_dict()}}``)."""
    out = {i.name: i for i in infos()}
    # Oldest first, so the newest stored copy of a dataset is the one shown.
    for row in (await db.execute(select(LabDataset).order_by(LabDataset.created_at))).scalars():
        if info := out.get(row.name):
            info.loaded = True
            info.sha256, info.item_count, info.excluded = row.sha256, row.item_count, len(row.excluded)
            if info.revision == NOT_PINNED:
                info.revision = row.revision
    newest = select(LabCheck).where(LabCheck.check_id == "C2").order_by(LabCheck.created_at.desc()).limit(1)
    if check := (await db.execute(newest)).scalar_one_or_none():
        for name, state in (check.evidence.get("datasets") or {}).items():
            if name in out:
                out[name].self_test = SelfTestState(
                    status=state["status"], checked=state["checked"], failed=len(state["failed"])
                )
    return list(out.values())
