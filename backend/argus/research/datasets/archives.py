"""Reading the files the sources publish: JSON, and one member of a zip or tar archive. Nothing is ever
unpacked to disk, and nothing is read past its limit."""

from __future__ import annotations

import json
import tarfile
import zipfile
import zlib
from typing import Any, BinaryIO

from argus.research.datasets import DatasetFormatError

MB = 1024 * 1024


def read_all(handle: BinaryIO, what: str, limit: int = 64 * MB) -> bytes:
    data = handle.read(limit + 1)
    if len(data) > limit:
        raise DatasetFormatError(f"{what}: over {limit} bytes")
    return data


def read_json(data: bytes, what: str, kind: type) -> Any:
    try:
        value = json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise DatasetFormatError(f"{what}: not readable as JSON") from exc
    if not isinstance(value, kind):
        raise DatasetFormatError(f"{what}: the file does not have the documented form")
    return value


def _one(names: list[str], member: str, what: str) -> str:
    """The one entry called ``member``, in whatever folder, without the copies macOS adds."""
    found = [n for n in names if n.split("/")[-1] == member and not n.startswith("__MACOSX")]
    if len(found) != 1:
        raise DatasetFormatError(f"{what}: the archive has {len(found)} files named {member}")
    return found[0]


def zip_member(handle: BinaryIO, member: str, what: str, limit: int = 64 * MB) -> bytes:
    try:
        with zipfile.ZipFile(handle) as archive:
            with archive.open(_one(archive.namelist(), member, what)) as f:
                data = f.read(limit + 1)
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError) as exc:
        raise DatasetFormatError(f"{what}: not a readable zip archive") from exc
    if len(data) > limit:
        raise DatasetFormatError(f"{what}: {member} is over {limit} bytes")
    return data


def tar_member(handle: BinaryIO, member: str, what: str, limit: int = 64 * MB) -> bytes:
    try:
        with tarfile.open(fileobj=handle, mode="r:gz") as archive:
            name = _one([m.name for m in archive if m.isfile()], member, what)
            f = archive.extractfile(name)
            data = b"" if f is None else f.read(limit + 1)
    except (tarfile.TarError, zlib.error, EOFError, OSError) as exc:
        raise DatasetFormatError(f"{what}: not a readable tar.gz archive") from exc
    if len(data) > limit:
        raise DatasetFormatError(f"{what}: {member} is over {limit} bytes")
    return data
