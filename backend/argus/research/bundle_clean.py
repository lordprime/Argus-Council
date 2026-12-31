"""What must not leave with a bundle: keys, host names, and the text of gated datasets.

Everything taken out leaves a mark in its place, so a reader sees that something was there."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

from pydantic import SecretStr

from argus.core.config import Settings
from argus.runner.process import _SECRET_RES
from argus.runtime.guardrails import _SECRET_PATTERNS

REDACTED = "[REDACTED]"
HOST = "[HOST]"
USER = "[USER]"
WITHHELD = "[WITHHELD: gated dataset]"

_MORE_SECRETS = [
    re.compile(r"hf_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"gh[ousr]_[A-Za-z0-9]{36}"),
    re.compile(r"(?:gsk|xai|r8|pplx)[_-][A-Za-z0-9]{20,}"),
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]+"),
    # As in the runner's pattern, also where the text sits escaped inside another JSON text.
    re.compile(r"(?i)(api[_-]?key|token|secret|password)([\\\"'=:\s]+)[A-Za-z0-9._\-]{12,}"),
]
_WORDS = re.compile(r"[A-Za-z]+\s+[a-z]{1,24}(?:[-.][a-z]+)*\.?")  # "token classification"
# Settings whose value is a secret by its name, whatever it looks like.
_SECRET_NAME = re.compile(
    r"(?i)(?:^|[_-])(?:password|passwd|api[_-]?key|access[_-]?key|token|secret|authorization)$"
)
_PLACE_NAME = re.compile(r"(?i)(?:url|uri|host|hostname|endpoint|address|server|proxy)$")
_ANY_SECRET_NAME = re.compile(
    r"(?i)(?:\"|_|-)(?:password|passwd|api[_-]?key|access[_-]?key|token|secret|authorization)\"\s*:"
)
_ERROR_NAME = re.compile(r"(?i)error$")

_URL = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)([^\s/?#\"'<>\\]+)")
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(?![\w.]*\w)")
_HOST_PORT = re.compile(
    r"(?<![\w./-])(?=[\w.-]*[A-Za-z])(?![\w.-]*\.(?:py|js|ts|json|md):)"
    r"(?!(?i:line|status|code|http|port|errno|error|attempt|step|turn):)[\w-]+(?:\.[\w-]+)*:\d{2,5}\b"
)
_SAID_HOST = re.compile(
    r"(?i)\b(host(?:name)?(?:\s*[=:]\s*['\"]?|\s+['\"]?(?=[\w.-]*[\d.-])))([\w-]+(?:\.[\w-]+)*)"
)
_DOMAIN = re.compile(
    r"(?i)(?<![\w.@/-])(?:[a-z0-9-]+\.)+(?:com|net|org|io|ai|dev|cloud|eu|de|uk|us|edu|gov"
    r"|internal|local|lan|corp|home|intranet)\b(?!\.?\w)"
)
_HOME = re.compile(r"((?:/home|/Users)/|(?i:[A-Z]:\\+Users\\+))[^/\\\s\"':]+")
_PRIVATE_SUFFIX = (
    ".local",
    ".internal",
    ".lan",
    ".corp",
    ".home",
    ".intranet",
    ".localdomain",
    ".cluster.local",
)
_LOOPBACK = {"localhost", "127.0.0.1", "0.0.0.0", "::1"}  # noqa: S104  (says nothing about anyone)


def _secret(m: re.Match[str]) -> str:
    """The replacement of a match, or the match itself when it is ordinary words."""
    found, text, i = m.group(0), m.string, m.start()
    if _WORDS.fullmatch(found):
        return found
    escaped = i > 1 and text[i - 2] == "\\"  # the "n" of a line break inside JSON is no letter
    inside_word = i > 0 and text[i - 1].isalnum() and found[0].isalnum() and not escaped
    if inside_word and not (len(found) >= 20 and any(c.isdigit() for c in found)):
        return found  # "task-oriented" is not "sk-oriented"
    return m.group(1) + m.group(2) + REDACTED if m.lastindex else REDACTED


def _hostname(netloc: str) -> str:
    try:
        return (urlsplit("//" + netloc).hostname or "").lower()
    except ValueError:
        return ""


def _internal(host: str) -> bool:
    if not host or host in _LOOPBACK:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host or host.endswith(_PRIVATE_SUFFIX)
    return address.is_private and not address.is_loopback


class GatedText:
    """Finds passages of gated items in other text, also when they are quoted in part or wrapped."""

    WINDOW = 8  # words

    def __init__(self) -> None:
        self._grams: dict[int, set[int]] = {}

    @staticmethod
    def _tokens(text: str) -> list[str]:
        text = re.sub(r"\\+(?:u[0-9a-fA-F]{4}|[nrtbf\"/])?", " ", text)  # escapes at any depth of JSON
        return re.findall(r"\w+", text.lower())

    def add(self, value: Any) -> None:
        if isinstance(value, dict):
            for v in value.values():
                self.add(v)
        elif isinstance(value, list | tuple):
            for v in value:
                self.add(v)
        elif isinstance(value, str) and len(value) >= 16:
            words = self._tokens(value)
            n = min(len(words), self.WINDOW)
            if n >= 3:  # shorter texts are labels and common phrases
                self._grams.setdefault(n, set()).update(self._windows(words, n))

    @staticmethod
    def _windows(words: list[str], n: int) -> Iterable[int]:
        return (hash(tuple(words[i : i + n])) for i in range(len(words) - n + 1))

    def __bool__(self) -> bool:
        return bool(self._grams)

    def quoted_in(self, text: str) -> bool:
        if not self._grams:
            return False
        words = self._tokens(text)
        return any(h in grams for n, grams in self._grams.items() for h in self._windows(words, n))


class Cleaner:
    """Takes secrets, host names and gated passages out of text.

    ``settings`` gives this installation's own keys and addresses, ``hosts`` the names of the machines
    that ran the trials.
    """

    def __init__(self, settings: Settings, hosts: Iterable[str] = (), gated: GatedText | None = None) -> None:
        self.gated = gated or GatedText()
        secrets: set[str] = set()
        known = {h.lower() for h in (*hosts, socket.gethostname()) if h}
        for name in type(settings).model_fields:
            value = getattr(settings, name)
            if isinstance(value, SecretStr):
                secrets.add(value.get_secret_value())
                continue
            for address in value if isinstance(value, list) else [value]:
                if not (isinstance(address, str) and "://" in address):
                    continue
                parts = urlsplit(address)
                if parts.password:
                    secrets.add(parts.password)
                if name != "model_price_feed_url" and parts.hostname:
                    known.add(parts.hostname.lower())
        self.hosts = known - _LOOPBACK
        # A machine called "report" is taken out of errors and addresses only: elsewhere it is a word.
        names = [h for h in self.hosts if len(h) >= 4 and re.search(r"[\d.\-]", h)]
        self._secrets = _any_of([s for s in secrets if len(s) >= 8], "", "")
        self._names = _any_of(names, r"(?<![\w.\-])", r"(?![\w\-])")
        self._all_names = _any_of(self.hosts, r"(?<![\w.\-])", r"(?![\w\-])")

    # ------------------------------------------------------------------ text
    def text(self, value: str, *, error: bool = False) -> str:
        """``value`` as it may leave. ``error``: an error message or an address, where every host goes."""
        if self.gated.quoted_in(value):
            return WITHHELD
        out = self._secrets.sub(REDACTED, value) if self._secrets else value
        for pattern in (*_SECRET_PATTERNS, *_MORE_SECRETS, *_SECRET_RES):
            out = pattern.sub(_secret, out)
        if "://" in out:
            out = _URL.sub(lambda m: self._address(m, error), out)
        names = self._all_names if error else self._names
        if names:
            out = names.sub(HOST, out)
        if error:
            for pattern in (_HOST_PORT, _IPV4, _DOMAIN):
                out = pattern.sub(HOST, out)
            out = _SAID_HOST.sub(lambda m: m.group(1) + HOST, out)
            out = _HOME.sub(lambda m: m.group(1) + USER, out)
        return out

    def _address(self, m: re.Match[str], error: bool) -> str:
        netloc = m.group(2)
        login, at, place = netloc.rpartition("@")
        host = _hostname(place)
        if at and ":" in login:
            login = REDACTED
        if host and host not in _LOOPBACK and (error or host in self.hosts or _internal(host)):
            place = HOST
        return m.group(1) + login + at + place

    # ------------------------------------------------------------------ structures
    def value(self, value: Any, *, error: bool = False) -> tuple[Any, list[str]]:
        """A JSON value as it may leave, and the paths of what was changed in it."""
        changed: list[str] = []

        def walk(v: Any, path: str, error: bool) -> Any:
            if isinstance(v, dict):
                return {self.text(str(k)): named(str(k), x, path, error) for k, x in v.items()}
            if isinstance(v, list | tuple):
                return [walk(x, f"{path}[{i}]", error) for i, x in enumerate(v)]
            if isinstance(v, str) and (clean := self.text(v, error=error)) != v:
                changed.append(path)
                return clean
            return v

        def named(key: str, v: Any, path: str, error: bool) -> Any:
            path = f"{path}.{key}" if path else key
            if self.text(key) != key:
                path = path.rpartition(".")[0] + ".(a name)"
                changed.append(path)
            if isinstance(v, str) and v and _SECRET_NAME.search(key):
                changed.append(path)
                return REDACTED
            return walk(v, path, error or bool(_ERROR_NAME.search(key)))

        return walk(value, "", error), changed

    def dumped(self, value: Any) -> tuple[str, list[str]]:
        """:meth:`value` as compact JSON text. Most values need no change, so the text is tried first."""
        text = dumps(value)
        if not _ANY_SECRET_NAME.search(text) and self.text(text, error=True) == text:
            return text, []
        cleaned, changed = self.value(value)
        return dumps(cleaned), changed

    def manifest(self, value: Any) -> tuple[Any, list[str]]:
        """A manifest as it may leave: addresses of a model's server go as well."""
        cleaned, changed = self.value(value)

        def walk(v: Any, path: str) -> Any:
            if isinstance(v, dict):
                return {k: place(k, x, f"{path}.{k}" if path else k) for k, x in v.items()}
            if isinstance(v, list):
                return [walk(x, f"{path}[{i}]") for i, x in enumerate(v)]
            return v

        def place(key: str, v: Any, path: str) -> Any:
            if not (isinstance(v, str) and _PLACE_NAME.search(key) and "://" in v):
                return walk(v, path)
            clean = self.text(v, error=True)
            if clean != v and path not in changed:
                changed.append(path)
            return clean

        if isinstance(cleaned, dict) and isinstance(cleaned.get("models"), list):
            cleaned["models"] = [walk(m, f"models[{i}]") for i, m in enumerate(cleaned["models"])]
        return cleaned, changed


def dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _any_of(values: Iterable[str], before: str, after: str) -> re.Pattern[str] | None:
    """One pattern for all values, longest first."""
    unique = sorted({v for v in values if v}, key=lambda v: (-len(v), v))
    if not unique:
        return None
    return re.compile(f"{before}(?:{'|'.join(map(re.escape, unique))}){after}", re.I)
