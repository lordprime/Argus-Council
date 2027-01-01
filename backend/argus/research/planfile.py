"""One YAML file that plans a whole round of research (docs/concepts/lab-plan-file.md).

The file is the protocol manifest itself, written short: what it leaves out comes from the study's own
draft, so the hash of the freeze covers everything the file says. A mistake is reported with its line,
in words, and all mistakes at once.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import difflib
import json
import math
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path as FilePath
from types import UnionType
from typing import Any, Union, get_args, get_origin

import yaml
from pydantic import BaseModel, ValidationError

from argus.core.errors import ArgusError
from argus.providers.cli.provider import CLI_PROVIDERS
from argus.research.manifest import PILOT, Manifest, as_dict, digest, stored_manifest
from argus.research.packs import base
from argus.research.packs.base import STAGES, StudyPack, load_pack
from argus.research.plan_yaml import Path, Place, Problem, Unreadable, plain, read, show
from argus.research.tables import SCRIPTED_PROVIDERS, LabProtocol

EXAMPLES = FilePath(__file__).parent / "examples"

# What a whole file starts with (:func:`dump`): the study's own draft adds nothing to it.
WHOLE = "none"
# Names that are in the file and not in the manifest.
SHORT = ("datasets", "seed", "defaults")
DATASET_SETTINGS = ("items", "revision", "sha256", "over_limit")
# A design is stated and not patched: naming one condition must not leave five others in.
DESIGN = ("worlds", "conditions", "outcomes")

# Measures that every trial has or that a pack may record, beside its own outcomes. The correlation part
# of the Lab has the list with their meaning; this one stands in where it is not installed.
MEASURES = (
    *("cost", "tokens", "tokens_in", "tokens_out", "seconds", "attempts", "failed", "disagreement"),
    *("turns", "calls", "reviews", "flags", "corrections"),
)
FACTORS = ("dataset", "stratum", "world", "model", "condition")


class PlanProblems(ArgusError):
    """A plan that cannot be used. ``problems`` says why, all of it, each with its line."""

    status_code = 422
    code = "plan_invalid"

    def __init__(self, problems: Sequence[Problem]) -> None:
        found = sorted(problems, key=lambda p: (p.line or 0, p.column or 0))
        self.problems = [p.as_dict() for p in found]
        lines = [f"line {p.line}: {p.text}" if p.line else p.text for p in found]
        super().__init__("The plan has problems. " + "; ".join(lines), details={"problems": self.problems})


@dataclass(frozen=True)
class Parsed:
    manifest: Manifest
    lines: dict[str, Place]  # "budget.trial_usd" -> line and column in the file, from 1


def near(word: Any, known: Iterable[str]) -> str:
    """ " Did you mean ...?", or the names there are when none is close and they are few."""
    names = [str(k) for k in known]
    lower = {n.lower(): n for n in names}
    if close := difflib.get_close_matches(str(word).lower(), list(lower), 1, 0.6):
        return f" Did you mean {lower[close[0]]}?"
    return f" Known: {', '.join(names)}." if 0 < len(names) <= 15 else ""


def pair_text(x: str, y: str) -> str:
    return f"{x} with {y}"


# ------------------------------------------------------------------ reading a plan
def parse(text: str, *, pack: StudyPack | None = None) -> Parsed:
    """The protocol that ``text`` plans. Raises :class:`PlanProblems`.

    ``pack`` stands in for the one that the file's ``study`` names. Nothing is downloaded and no
    database is asked."""
    try:
        doc = read(text)
    except Unreadable as exc:
        raise PlanProblems(exc.problems) from exc
    if doc.value is None:
        raise PlanProblems([Problem("The file is empty. A plan starts with `study: ` and its name")])
    if not isinstance(doc.value, dict):
        raise PlanProblems(
            [Problem("A plan is a list of `name: value` lines, starting with `study:`", None, 1, 1)]
        )
    check = _Check(doc.value, doc.places, doc.raw)
    m = check.manifest(pack)
    if check.problems or m is None:
        raise PlanProblems(check.problems)
    return Parsed(m, {show(path): place for path, place in doc.places.items() if path})


@dataclass
class _Check:
    """One file on its way to a manifest, and everything found wrong with it."""

    given: dict[str, Any]
    places: dict[Path, Place]
    raw: dict[Path, str]
    problems: list[Problem] = field(default_factory=list)
    said: set[Path] = field(default_factory=set)  # one sentence for one place

    def add(self, path: Path, text: str, at: Path | None = None) -> None:
        """``text`` about ``path``, at the line of ``at`` or of the nearest thing above it in the file."""
        shown = self._written(path)
        if shown in self.said:
            return
        self.said.add(shown)
        where = self._written(at if at is not None else path)
        while where and where not in self.places:
            where = where[:-1]
        line, column = self.places[where] if where else (None, None)
        self.problems.append(Problem(f"{show(shown)}: {text}", show(shown), line, column))

    def _written(self, path: Path) -> Path:
        """The place in the manifest as the file calls it."""
        if path[:1] == ("master_seed",) and "seed" in self.given:
            return ("seed", *path[1:])
        if path[:2] == ("params", "datasets") and "datasets" in self.given:
            return ("datasets", *path[2:])
        return path

    def below(self, path: Path) -> bool:
        """Whether something is wrong at ``path`` or inside it already."""
        shown = self._written(path)
        return any(p[: len(shown)] == shown for p in self.said)

    # -------------------------------------------------------- the whole way
    def manifest(self, pack: StudyPack | None) -> Manifest | None:
        known = [f.alias or name for name, f in Manifest.model_fields.items()]
        for name in self.given:
            if name not in known and name not in SHORT:
                self.add((name,), f"there is no such setting.{near(name, [*SHORT[:2], *known])}")
        pack, default = self._study(pack)
        if pack is None:
            return None
        data = self._merged(pack, default)
        own = Manifest.model_validate(default)
        m = None
        try:
            m = Manifest.model_validate(data)
        except ValidationError as exc:
            self._explain(exc, data, Manifest)
        self._models(data)
        self._pack_settings(data, pack)
        self._comparisons(data, pack, m or own)
        self._measures(data, pack, m if m is not None and not self.problems else own)
        if m is not None:
            self._sizes(m)
        if m is not None and not self.problems:
            self._design(m, pack)
        return m

    def _study(self, pack: StudyPack | None) -> tuple[StudyPack | None, dict[str, Any]]:
        key = self.given.get("study")
        if pack is None:
            if key is None:
                self.add(("study",), f"is missing. Say which study this plans: {', '.join(base.STUDIES)}")
                return None, {}
            if not isinstance(key, str) or key not in base.STUDIES:
                self.add(
                    ("study",), f"no study is called {_quoted(key).strip(chr(39))}.{near(key, base.STUDIES)}"
                )
                return None, {}
            pack = load_pack(base.STUDIES[key])
        default = pack.default_manifest()
        return pack, default | ({"study": key} if isinstance(key, str) else {})

    def _merged(self, pack: StudyPack, default: dict[str, Any]) -> dict[str, Any]:
        # A section with nothing after its name says nothing.
        said = {k: copy.deepcopy(v) for k, v in self.given.items() if v is not None and k not in SHORT}
        whole = self.given.get("defaults")
        if whole not in (None, WHOLE, "study"):
            self.add(("defaults",), f"must be study (what is left out comes from the study) or {WHOLE}")
        start: dict[str, Any] = {} if whole == WHOLE else copy.deepcopy(default)
        if (seed := self.given.get("seed")) is not None:
            if "master_seed" in said:
                self.add(("seed",), "is short for master_seed, which is here too. Keep one of them")
            said["master_seed"] = seed
        if isinstance(said.get("models"), list):
            said["models"] = [self._model(i, entry) for i, entry in enumerate(said["models"])]
        for name in DESIGN:
            if isinstance(said.get(name), dict):
                said[name] = self._stated(name, said[name], start.get(name) or {})
                start.pop(name, None)
        data = _merge(start, said)
        if self.given.get("datasets") is not None:
            data = self._datasets(pack, data, said)
        return {k: v for k, v in data.items() if k in _TOP}

    def _model(self, i: int, entry: Any) -> Any:
        """``provider/model`` is short for the two of them. Only the first slash counts: a model's own
        name may have more."""
        given = {"model": entry} if isinstance(entry, str) else entry
        if not isinstance(given, dict) or "provider" in given or not isinstance(given.get("model"), str):
            return entry
        if given["model"] == PILOT:
            return given | {"provider": PILOT}
        provider, slash, model = given["model"].partition("/")
        if not (provider and slash and model):
            self.add(("models", i), f"write it as provider/model, for example anthropic/{given['model']}")
            return given | {"provider": "?"}
        return given | {"provider": provider, "model": model}

    def _stated(self, section: str, said: dict[str, Any], default: dict[str, Any]) -> dict[str, Any]:
        out = {name: v for name, v in said.items() if v is not None}
        if not said or out:
            for name in said.keys() - out.keys():
                self.add(
                    (section, name),
                    "has nothing after it. List every condition with its settings, or only the ones to leave "
                    "out, each with null".replace("condition", section[:-1]),
                )
            return out
        for name in said:
            if name not in default:
                self.add(
                    (section, name), f"this study has nothing of this name to leave out.{near(name, default)}"
                )
        return {name: v for name, v in default.items() if name not in said}

    # -------------------------------------------------------- benchmarks
    def _datasets(self, pack: StudyPack, data: dict[str, Any], said: dict[str, Any]) -> dict[str, Any]:
        from argus.research.datasets import DatasetError, registry

        if "worlds" in said:
            self.add(("worlds",), "follow from the benchmarks under datasets. Keep one of the two")
        params = said.get("params")
        if isinstance(params, dict) and "datasets" in params:
            self.add(("params",), "params.datasets and datasets say the same thing. Keep datasets")
        given = self.given["datasets"]
        if isinstance(given, list):
            where: dict[str, Path] = {str(name): ("datasets", i) for i, name in enumerate(given)}
            given = {str(name): None for name in given}
        elif isinstance(given, dict):
            where = {name: ("datasets", name) for name in given}
        else:
            self.add(("datasets",), "must be a list of names, or one line for each with its settings")
            return data
        chosen: dict[str, dict[str, Any]] = {}
        for name, options in given.items():
            if name not in registry.ENTRIES:
                known = [e.name for e in registry.ENTRIES.values() if e.parse is not None]
                self.add(("datasets", name), f"no benchmark has this name.{near(name, known)}", where[name])
            elif options is not None and not isinstance(options, dict):
                self.add(("datasets", name), f"write it as {name}: {{items: {options}}}")
            else:
                chosen[name] = self._dataset(name, options or {})
        hook = getattr(pack, "with_datasets", None)
        if hook is None:
            self.add(("datasets",), "this study does not choose benchmarks. Take this part out")
            return data
        if not chosen:
            if not given:
                self.add(("datasets",), "names no benchmark")
            return data
        try:
            data = hook(data, chosen)
        except DatasetError as exc:
            for name, options in chosen.items():
                try:
                    hook(copy.deepcopy(data), {name: options})
                except DatasetError as one:
                    self.add(("datasets", name), str(one).removeprefix(f"{name}: "), where[name])
            if not self.below(("datasets",)):
                self.add(("datasets",), str(exc))
            return data
        except _UNFIT as exc:
            if not self.problems:
                self.add(("datasets",), f"do not fit the rest of the plan: {exc}")
            return data
        # The benchmarks give the sizes. What the file says of them itself comes last.
        return _merge(data, {k: v for k, v in said.items() if k in ("units", "stages", "params")})

    def _dataset(self, name: str, options: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in options.items():
            path: Path = ("datasets", name, key)
            if key not in DATASET_SETTINGS:
                self.add(path, f"there is no such setting.{near(key, DATASET_SETTINGS)}")
            elif value is None:
                continue
            elif key == "items":
                if not isinstance(value, int) or isinstance(value, bool):
                    self.add(path, f"must be a whole number, not {_quoted(value)}")
                elif value < 1:
                    self.add(path, f"must be 1 or more, not {value}")
                else:
                    out[key] = value
            elif key == "over_limit":
                if value not in ("files", "drop"):
                    self.add(path, f"must be files or drop, not {_quoted(value)}")
                else:
                    out[key] = value
            else:
                # As written: digits alone are a number to YAML, and 0123 is not 123.
                text = self.raw.get(path, str(value))
                if key == "sha256" and text != PILOT and not re.fullmatch(r"[0-9a-fA-F]{64}", text):
                    self.add(path, "must be 64 letters and digits, as `argus-lab datasets pin` prints them")
                else:
                    out[key] = text.lower() if key == "sha256" and text != PILOT else text
        return out

    # -------------------------------------------------------- what pydantic says, in words
    def _explain(self, exc: ValidationError, data: Any, model: Any, at: Path = ()) -> None:
        wants: dict[Path, list[str]] = {}
        values: dict[Path, Any] = {}
        for e in exc.errors(include_url=False):
            kind, ctx = e["type"], e.get("ctx") or {}
            path = (*at, *_inside(data, e["loc"], missing=kind == "missing"))
            if kind == "extra_forbidden":
                self.add(
                    path, f"there is no such setting.{near(path[-1], _settings(model, path[len(at) : -1]))}"
                )
            elif kind == "missing":
                self.add(path, "is missing")
            elif kind == "value_error":
                self.add(path, str(ctx.get("error") or e["msg"]))
            else:
                wants.setdefault(path, []).append(_wanted(kind, ctx, e["msg"]))
                values[path] = e["input"]
        for path, texts in wants.items():
            words = list(dict.fromkeys(texts))
            hint = ""
            if isinstance(values[path], str) and (names := _choices(exc, path[len(at) :])):
                hint = near(values[path], names)
                hint = hint if hint.startswith(" Did") else ""
            self.add(
                path,
                f"must be {' or '.join(words)}, not {_quoted(values[path])}" + ("." if hint else "") + hint,
            )

    # -------------------------------------------------------- what the manifest cannot know
    def _models(self, data: dict[str, Any]) -> None:
        seen: dict[tuple[Any, Any], int] = {}
        models = data.get("models")
        for i, entry in enumerate(models if isinstance(models, list) else []):
            if not isinstance(entry, dict) or self.below(("models", i)):
                continue
            provider, model = entry.get("provider"), entry.get("model")
            name = f"{provider}/{model}"
            if PILOT in (provider, model):
                continue
            if (provider, model) in seen:
                self.add(("models", i), f"{name} is here twice")
            elif provider in SCRIPTED_PROVIDERS:
                self.add(("models", i), f"{name} is scripted. The scripted stage brings it along by itself")
            elif provider in CLI_PROVIDERS:
                self.add(("models", i), f"{name} is a CLI agent, whose prompts and version cannot be pinned")
            seen[provider, model] = i

    def _pack_settings(self, data: dict[str, Any], pack: StudyPack) -> None:
        """The parts that each study defines for itself (packs.base.PackHooks.shapes)."""
        shapes: dict[str, type[BaseModel]] = getattr(pack, "shapes", {})
        for section, shape in shapes.items():
            values = data.get(section)
            if not isinstance(values, dict):
                continue
            each = (
                [((section,), values)]
                if section == "params"
                else [((section, k), v) for k, v in values.items()]
            )
            for path, value in each:
                if self.below(path):
                    continue
                try:
                    shape.model_validate(value)
                except ValidationError as exc:
                    self._explain(exc, value, shape, path)

    def _comparisons(self, data: dict[str, Any], pack: StudyPack, m: Manifest) -> None:
        conditions, outcomes, worlds = (_map(data, k) for k in ("conditions", "outcomes", "worlds"))
        derived = getattr(pack, "derived_arms", None)
        arms = set(conditions)
        if derived is not None:
            arms |= {k for k, v in derived(m).items() if set(v.sources) <= set(conditions)}
        for name, outcome in outcomes.items():
            world = outcome.get("world") if isinstance(outcome, dict) else None
            if isinstance(world, str) and world not in worlds:
                self.add(("outcomes", name), f"there is no world {world}.{near(world, worlds)}", ("worlds",))
        primary = data["primary"].get("contrasts") if isinstance(data.get("primary"), dict) else None
        ids: set[str] = set()
        for path, rows in ((("primary", "contrasts"), primary), (("secondary",), data.get("secondary"))):
            for i, c in enumerate(rows if isinstance(rows, list) else []):
                here: Path = (*path, i)
                if not isinstance(c, dict):
                    continue
                called = c.get("id")
                if called is not None and str(called) in ids:
                    self.add((*here, "id"), f"two comparisons are called {called}")
                ids.add(str(called))
                outcome, greater, than = (c.get(k) for k in ("outcome", "greater", "than"))
                if isinstance(outcome, str) and outcome not in outcomes:
                    text = f"there is no outcome {outcome}.{near(outcome, outcomes)}"
                    self.add((*here, "outcome"), text, self._or(here, "outcomes"))
                gone = [a for a in (greater, than) if isinstance(a, str) and a not in arms]
                if gone:
                    self.add(
                        here,
                        f"{called} compares {greater} with {than}, and the plan has no "
                        f"condition {' or '.join(map(str, gone))}. Its conditions: {', '.join(conditions)}. "
                        f"State the comparisons yourself under {show(path)}",
                        self._or(here, "conditions"),
                    )
                if c.get("test") == "tost" and c.get("margin") is None:
                    self.add((*here, "margin"), "is missing. An equivalence test (tost) needs one")

    def _or(self, path: Path, section: str) -> Path:
        """``path`` where the file has it. Otherwise the section whose change brought the problem."""
        return path if path in self.places else (section,)

    def _measures(self, data: dict[str, Any], pack: StudyPack, m: Manifest) -> None:
        outcomes, conditions = _map(data, "outcomes"), _map(data, "conditions")
        known = list(dict.fromkeys([*outcomes, *measure_names(m, pack)]))
        seen: set[str] = set()
        record = data.get("record")
        for i, name in enumerate(record if isinstance(record, list) else []):
            if isinstance(name, str) and name not in known:
                self.add(("record", i), f"nothing is recorded under {name}.{near(name, known)}")
            elif str(name) in seen:
                self.add(("record", i), f"{name} is here twice")
            seen.add(str(name))
        plan = data.get("correlate")
        if not isinstance(plan, dict):
            return
        for part in ("registered", "explore"):
            pairs: set[str] = set()
            for i, pair in enumerate(plan[part] if isinstance(plan.get(part), list) else []):
                path: Path = ("correlate", part, i)
                if self.below(path):
                    continue
                whole = isinstance(pair, dict)
                names = (
                    [pair.get("x"), pair.get("y")] if whole else list(pair) if isinstance(pair, list) else []
                )
                for name in names:
                    if isinstance(name, str) and (why := _unknown(name, known, data)):
                        self.add(path, why)
                arms = pair.get("conditions") if whole else None
                for k, arm in enumerate(arms if isinstance(arms, list) else []):
                    if arm not in conditions:
                        text = f"there is no condition {arm}.{near(arm, conditions)}"
                        self.add((*path, "conditions", k), text)
                options = {k: v for k, v in pair.items() if k not in ("x", "y")} if whole else {}
                key = json.dumps([sorted(map(str, names)), options], sort_keys=True, default=str)
                if key in pairs:
                    self.add(path, f"{' and '.join(map(str, names))} are paired twice")
                pairs.add(key)

    def _sizes(self, m: Manifest) -> None:
        from argus.research.assign import units_per_world
        from argus.research.stages import MAX_TRIALS, _design_size

        for stage in STAGES:
            size = _design_size(m, stage, units_per_world(m, stage))
            if size > MAX_TRIALS:
                path: Path = ("units",) if stage == "confirm" else ("stages",)
                if ("datasets",) in self.places and path not in self.places:
                    path = ("datasets",)
                self.add(
                    path,
                    f"the {stage} stage would have {size:,} trials. One stage holds up to {MAX_TRIALS:,}",
                )

    def _design(self, m: Manifest, pack: StudyPack) -> None:
        """What only shows when the parts are put together. The scripted stage needs no files."""
        from argus.research import cleanroom

        for path, value in _numbers(as_dict(m)):
            if not math.isfinite(value):
                self.add(path, "numbers must be finite")
        try:
            pack.units("scripted", m)
        except _UNFIT as exc:
            self.problems.append(Problem(f"The design does not fit together: {exc}"))
        try:
            cleanroom.guardrails(m)
        except ValidationError as exc:
            self._explain(exc, m.clean_room, cleanroom.Guardrails, ("clean_room",))
        except (ValueError, ArgusError) as exc:
            self.add(("clean_room",), str(exc))
        plan = getattr(pack, "dataset_plan", None)
        for stage in STAGES:
            if plan is None or self.problems:
                break
            try:
                plan(m, stage)
            except _UNFIT as exc:
                self.add(("stages", stage) if stage != "confirm" else ("units",), str(exc))
        limits = getattr(pack, "limits", None)
        if limits is not None and not self.problems:
            try:
                limits(m)
            except _UNFIT as exc:
                self.problems.append(Problem(f"The design does not fit together: {exc}"))


# What a study's own code may raise about a design that it cannot run.
_UNFIT = (ValueError, KeyError, TypeError, ArithmeticError, ArgusError)
_TOP = frozenset(f.alias or name for name, f in Manifest.model_fields.items())


def _unknown(name: str, known: list[str], data: dict[str, Any]) -> str | None:
    """Why a pair cannot name this. Beside the measures there are parts of the design: ``dataset`` for
    each benchmark in turn, and ``dataset=gsm8k`` for one of them."""
    if name in known or name.startswith("recorded:"):  # a pack's number whose name was taken
        return None
    factor, equals, level = name.partition("=")
    if not equals or factor not in FACTORS:
        return f"nothing is recorded under {name}.{near(name, known)}"
    worlds = _map(data, "worlds")
    listed = data["models"] if isinstance(data.get("models"), list) else []
    models = [f"{p.get('provider')}/{p.get('model')}" for p in listed if isinstance(p, dict)]
    there = {
        "world": list(worlds),
        "dataset": [n for w, p in worlds.items() for n in (_map(worlds, w).get("datasets") or [w])],
        "condition": list(_map(data, "conditions")),
        "model": models,
    }.get(factor)
    if there is None or level in there:  # the groups inside a benchmark are known once it is read
        return None
    return f"this plan has no {factor} called {level}.{near(level, there)}"


def _map(data: dict[str, Any], name: str) -> dict[str, Any]:
    """A section, or nothing where it is something else, which is reported as such."""
    value = data.get(name)
    return value if isinstance(value, dict) else {}


def _merge(under: Mapping[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    """Maps key by key; everything else, lists too, is replaced."""
    out = dict(under)
    for key, value in over.items():
        old = out.get(key)
        out[key] = _merge(old, value) if isinstance(old, dict) and isinstance(value, dict) else value
    return out


def measure_names(m: Manifest, pack: StudyPack) -> list[str]:
    """Everything a round of this study can report and correlate."""
    from argus.research import seams

    mod = seams.module("measures")
    listed = getattr(mod, "MEASURES", None) or MEASURES
    return list(dict.fromkeys([*m.outcomes, *recorded(m, pack), *listed, *FACTORS]))


def recorded(m: Manifest, pack: StudyPack) -> list[str]:
    """The metrics and numbers of the study's own, as one scripted trial in each world leaves them."""
    from argus.research.assign import expand

    out: dict[str, None] = {}
    try:
        trials = expand(m, "scripted", units=1, pack=pack)
        for spec in {t.world: t for t in trials}.values():
            raw = pack.scripted(spec, m)
            out |= dict.fromkeys(raw.detail.get("measures") or {})
            out |= dict.fromkeys(s.metric for s in pack.score(raw, pack.truth(spec, m)))
    except _UNFIT:
        pass  # a design with problems of its own, which are reported as such
    return list(out)


# ------------------------------------------------------------------ pydantic's errors
def _inside(data: Any, loc: Sequence[str | int], *, missing: bool) -> Path:
    """The part of pydantic's location that is in the data. It also names the branch of a union."""
    path: list[str | int] = []
    for i, part in enumerate(loc):
        if isinstance(data, dict) and part in data:
            data = data[part]
        elif isinstance(data, list) and isinstance(part, int) and part < len(data):
            data = data[part]
        elif not (missing and i == len(loc) - 1):
            continue
        path.append(part)
    return tuple(path)


def _choices(exc: ValidationError, path: Path) -> list[str]:
    """The words a field takes, for a hint."""
    for e in exc.errors(include_url=False):
        if e["type"] == "literal_error" and e["loc"][: len(path)] == path:
            return re.findall(r"'([^']*)'", str((e.get("ctx") or {}).get("expected", "")))
    return []


def _wanted(kind: str, ctx: dict[str, Any], message: str) -> str:
    if kind.startswith(("float", "decimal")):
        return "a number"
    if kind.startswith("int"):
        return "a whole number"
    if kind.startswith("bool"):
        return "true or false"
    if kind.startswith("string") and "pattern" not in kind and "short" not in kind and "long" not in kind:
        return "a text"
    if kind.startswith(("list", "tuple")):
        return "a list"
    if kind.startswith(("dict", "model")):
        return "a group of `name: value` lines"
    if kind == "literal_error":
        names = re.findall(r"'([^']*)'", str(ctx.get("expected", "")))
        return f"{', '.join(names[:-1])} or {names[-1]}" if len(names) > 1 else (names or [message])[0]
    limits = {
        "greater_than": "more than {gt}",
        "greater_than_equal": "{ge} or more",
        "less_than": "less than {lt}",
        "less_than_equal": "{le} or less",
        "too_short": "a list with {min_length} or more entries",
        "too_long": "a list with at most {max_length} entries",
        "string_too_short": "a text with something in it",
        "string_too_long": "a text of at most {max_length} characters",
        "string_pattern_mismatch": "a text that fits {pattern}",
    }
    ctx = {k: f"{v:g}" if isinstance(v, float) else v for k, v in ctx.items()}
    return limits[kind].format(**ctx) if kind in limits else f"valid ({message})"


def _quoted(value: Any) -> str:
    """What was found, short enough for a sentence."""
    if value is None:
        return "nothing"
    if isinstance(value, dict):
        return "a group of settings"
    if isinstance(value, list):
        return "a list"
    if isinstance(value, bool):
        return str(value).lower()
    text = repr(value) if isinstance(value, str) else str(value)
    return text if len(text) <= 60 else text[:57] + "..."


def _settings(model: Any, path: Path) -> list[str]:
    """The settings there are at ``path`` under ``model``."""

    def branches(kind: Any) -> Iterator[Any]:
        if get_origin(kind) in (Union, UnionType):
            for one in get_args(kind):
                yield from branches(one)
        else:
            yield kind

    here = list(branches(model))
    for part in path:
        below: list[Any] = []
        for kind in here:
            if isinstance(kind, type) and issubclass(kind, BaseModel):
                for name, f in kind.model_fields.items():
                    if part in (name, f.alias):
                        below += branches(f.annotation)
            elif get_origin(kind) in (list, dict):
                below += branches(get_args(kind)[-1])
        here = below
    names = [
        f.alias or name
        for kind in here
        if isinstance(kind, type) and issubclass(kind, BaseModel)
        for name, f in kind.model_fields.items()
    ]
    return list(dict.fromkeys(names))


def _numbers(value: Any, path: Path = ()) -> Iterator[tuple[Path, float]]:
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _numbers(v, (*path, k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _numbers(v, (*path, i))
    elif isinstance(value, float):
        yield path, value


# ------------------------------------------------------------------ writing a plan
_ABOUT = {
    "schema": "The version of this format.",
    "study": "Which study this is, and the code that runs it.",
    "pack": "The study's code, by name and version. The freeze refuses another version.",
    "base_commit": "The commit of Argus that the study was designed on.",
    "master_seed": "Every random choice follows from this number: the same seed gives the same trials.",
    "question": "What the study asks.",
    "models": "The models that take part. Use exact, dated names. PILOT: still to decide.",
    "worlds": "Where the items come from: kinds of generated data, or groups of benchmarks.",
    "units": "Items in each world, in one confirmatory round.",
    "stages": "Items in each world in one round of the other stages.",
    "replicates": "Runs of every trial. The variance subset runs the first items more than once.",
    "conditions": "What is compared. Every item runs under every condition.",
    "outcomes": "How a trial is scored, and in which world.",
    "primary": "The registered comparisons, their error rate and their correction for being several.",
    "secondary": "Further comparisons, corrected and labelled as secondary.",
    "void_rules": "Faults of the infrastructure that are tried again. Everything else counts as an answer.",
    "budget": "Spending caps in USD: for one trial, for one round, and for all rounds together.",
    "clean_room": "Where the trials' settings differ from the Lab's own profile.",
    "prompts": "The hash of every prompt file. The freeze refuses other files.",
    "params": "Further settings of this study.",
    "rounds": "How often one start runs the whole design. After a confirmatory round come replications.",
    "record": "The measures a round reports.",
    "correlate": "What is held against what. Only registered pairs are part of what the study claims.",
}


class _Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data: Any) -> bool:
        return True

    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        super().increase_indent(flow, False)  # lists stand below their name, not beside it


def _text(dumper: yaml.SafeDumper, value: str) -> yaml.Node:
    # Quotes where this module would read something else than this text.
    style = '"' if not isinstance(plain(value), str) or any(ord(c) < 32 for c in value) else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


def _list(dumper: yaml.SafeDumper, value: list[Any]) -> yaml.Node:
    short = not any(isinstance(v, dict | list) for v in value)
    return dumper.represent_sequence("tag:yaml.org,2002:seq", value, flow_style=short)


_Dumper.add_representer(str, _text)
_Dumper.add_representer(list, _list)


def dump(m: Manifest) -> str:
    """The whole protocol as a plan file. It reads back as the same protocol, hash included, whatever the
    installed study says by then."""
    lines = [
        f"# The whole plan of {m.study}, with every setting.",
        "# Lines that start with # are notes. They are not part of the protocol or its hash.",
        "",
        "# none: the file is complete. Without this line, what is left out comes from the study.",
        f"defaults: {WHOLE}",
    ]
    data = as_dict(m)
    for name in (f.alias or n for n, f in Manifest.model_fields.items()):
        if name not in data:
            continue
        body = yaml.dump({name: data[name]}, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=100)
        lines += ["", f"# {_ABOUT[name]}", body.rstrip("\n")]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ examples
@dataclass(frozen=True)
class Example:
    name: str
    title: str
    study_key: str
    text: str


def examples() -> list[Example]:
    """The plans that come with the Lab, in ``argus/research/examples``."""
    out = []
    for path in sorted(EXAMPLES.glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        title = text.partition("\n")[0].removeprefix("#").strip()
        out.append(Example(path.stem, title, str(read(text).value["study"]), text))
    return out


# ------------------------------------------------------------------ the plan of a stored protocol
def belongs(parsed: Parsed, key: str) -> None:
    """Refuse a plan of another study."""
    if parsed.manifest.study != key:
        text = f"study: this plan is for {parsed.manifest.study}, and the study here is {key}"
        raise PlanProblems([Problem(text, "study", *parsed.lines.get("study", (None, None)))])


async def text_of(protocol: LabProtocol) -> str:
    """The text the protocol was saved from, as long as it still means this protocol. A newer version of
    the study may fill its gaps in another way; then all of it is written out."""

    def text() -> str:
        if protocol.source:
            with contextlib.suppress(PlanProblems):
                if digest(parse(protocol.source).manifest) == protocol.sha256:
                    return protocol.source
        return dump(stored_manifest(protocol))

    return await asyncio.to_thread(text)
