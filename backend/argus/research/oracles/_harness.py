"""Runs inside the sandbox, on its Python alone. It is sent there as text and never imported.

``run``    executes the solution on the inputs and writes what it returned. This process holds no
           expected value and gives no verdict, so exiting early, printing a success marker or
           patching anything in it can only lose tests.
``judge``  a later process in a sandbox of its own, without the solution. It works out the expected
           values with the reference solution and compares. The solution's results are data to it."""

import copy
import hashlib
import json
import math
import os
import re
import sys

BASIC = (type(None), bool, int, float, complex, str, bytes, list, tuple, dict, set, frozenset)
MAX_RESULTS = 16_000_000  # encoded characters, all results of a solution together
LARGE = 100_000  # a result over this is sent as its fingerprint, and has to match exactly
PART = 900_000  # the sandbox returns no file over 1 MB

# Task handling follows EvalPlus (Apache-2.0): evalplus/data/mbpp.py and evalplus/eval.
SET_EQUAL = {
    "similar_elements",
    "find_char_long",
    "common_in_nested_lists",
    "extract_singly",
    "larg_nnum",
    "intersection_array",
    "find_dissimilar",
    "Diff",
}
NOT_NONE = {"check_str", "text_match_three", "text_starta_endb"}


# ------------------------------------------------------------------ values as JSON
def encode(value):
    """JSON that keeps Python's types. A subclass is written as its base type, so an object that
    claims to equal everything arrives as the plain value it holds."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return {"i": hex(int(value))}
    if isinstance(value, float):
        return {"f": float.__repr__(value)}
    if isinstance(value, complex):
        return {"c": [repr(value.real), repr(value.imag)]}
    if isinstance(value, str):
        return str.__str__(value)
    if isinstance(value, bytes):
        return {"b": bytes(value).hex()}
    for kind, name in ((list, "l"), (tuple, "t"), (set, "s"), (frozenset, "z")):
        if isinstance(value, kind):
            return {name: [encode(v) for v in kind.__iter__(value)]}  # type: ignore[arg-type]
    if isinstance(value, dict):
        return {"d": [[encode(k), encode(dict.__getitem__(value, k))] for k in dict.__iter__(value)]}
    return {"o": type(value).__name__}


class Opaque:
    """A returned object with no plain value. It equals nothing, itself included."""

    __hash__ = object.__hash__

    def __eq__(self, other):
        return False


def decode(value):
    if value is None or isinstance(value, bool | str):
        return value
    ((name, inner),) = value.items()
    if name == "i":
        return int(inner, 16)
    if name == "f":
        return float(inner)
    if name == "c":
        return complex(float(inner[0]), float(inner[1]))
    if name == "b":
        return bytes.fromhex(inner)
    if name == "d":
        return {decode(k): decode(v) for k, v in inner}
    if name == "o":
        return Opaque()
    return {"l": list, "t": tuple, "s": set, "z": frozenset}[name](decode(v) for v in inner)


def fingerprint(value):
    """A hash that two values share when they are equal in Python's sense: 1, 1.0 and True agree, and
    the order of a set or dict does not count. Some reference results take 20 MB, too much to carry."""
    digest = hashlib.sha256()

    def add(v):
        if v is None:
            digest.update(b"N")
        elif isinstance(v, int) or (isinstance(v, float) and v.is_integer()):
            digest.update(b"n%x;" % int(v))
        elif isinstance(v, float | complex):
            digest.update(b"f" + repr(v).encode() + b";")
        elif isinstance(v, str | bytes):
            raw = v if isinstance(v, bytes) else v.encode("utf-8", "surrogatepass")
            digest.update((b"b%d:" if isinstance(v, bytes) else b"s%d:") % len(raw) + raw)
        elif isinstance(v, list | tuple):
            digest.update(b"[" if isinstance(v, list) else b"(")
            for x in v:
                add(x)
            digest.update(b"]")
        elif isinstance(v, dict):
            digest.update(b"d" + "".join(sorted(fingerprint(kv) for kv in v.items())).encode() + b";")
        elif isinstance(v, set | frozenset):
            digest.update(b"z" + "".join(sorted(map(fingerprint, v))).encode() + b";")
        else:
            raise TypeError("no plain value")

    add(value)
    return digest.hexdigest()


# ------------------------------------------------------------------ inputs
def _tuples(value):
    return tuple(_tuples(v) for v in value) if isinstance(value, list) else value


def _each(depth):
    """Turn the lists ``depth`` levels below an argument into tuples."""

    def go(value, level=depth):
        if level == 0:
            return tuple(value) if isinstance(value, list) else value
        return [go(v, level - 1) for v in value]

    return go


_MBPP = {
    **dict.fromkeys(
        (2, 116, 132, 143, 222, 261, 273, 394, 399, 421, 424, 429, 470, 560, 579, 596, 616, 630, 726),
        lambda a: [tuple(x) for x in a],
    ),
    **dict.fromkeys((740, 744, 809), lambda a: [tuple(x) for x in a]),
    **dict.fromkeys(
        (63, 64, 70, 94, 120, 237, 272, 299, 400, 409, 417, 438, 473, 614, 780),
        lambda a: [_each(1)(x) for x in a],
    ),
    **dict.fromkeys((75, 413, 444, 753), lambda a: [_each(1)(a[0]), a[1]]),
    **dict.fromkeys((106, 750), lambda a: [a[0], tuple(a[1])]),
    115: lambda a: [[set(x) if isinstance(x, list) and x else {} for x in a[0]]],
    124: lambda a: [float(a[0]), complex(a[1])],
    **dict.fromkeys((250, 405, 446, 617, 720, 763, 808), lambda a: [tuple(a[0]), a[1]]),
    **dict.fromkeys((259, 401, 445), lambda a: [tuple(_each(1)(x)) for x in a]),
    278: lambda a: [tuple(_each(1)(a[0]))],
    307: lambda a: [tuple(a[0]), a[1], a[2]],
    722: lambda a: [{k: tuple(v) for k, v in a[0].items()}, *a[1:]],
    252: lambda a: [complex(a[0])],
    **dict.fromkeys((580, 615, 791), _tuples),
}


def arguments(suite, task_id, inputs):
    """The inputs as Python values: the source stores MBPP's tuples, sets and complex numbers as JSON."""
    convert = _MBPP.get(int(task_id.split("/")[-1])) if suite == "mbpp" else None
    return [list(convert(i)) if convert else i for i in inputs]


def load(sources, entry_point):
    """The function that ``sources``, run one after the other, define."""
    space = {"__name__": "solution"}
    for source in sources:
        exec(source, space)  # noqa: S102 - the sandbox exists to run this
    return space[entry_point]


# ------------------------------------------------------------------ comparison
def close(out, exp, atol):
    """numpy.allclose with its default relative tolerance, on plain numbers and nested sequences."""
    if isinstance(exp, list | tuple):
        return (
            isinstance(out, list | tuple)
            and len(out) == len(exp)
            and all(close(o, e, atol) for o, e in zip(out, exp, strict=True))
        )
    if isinstance(exp, dict):
        return (
            isinstance(out, dict)
            and out.keys() == exp.keys()
            and all(close(out[k], exp[k], atol) for k in exp)
        )
    if not isinstance(exp, int | float | complex) or not isinstance(out, int | float | complex):
        return out == exp
    if out == exp:
        return True
    try:
        return math.isfinite(abs(exp)) and abs(out - exp) <= atol + 1e-07 * abs(exp)
    except OverflowError:
        return False


def _all_floats(value):
    if isinstance(value, list | tuple):
        return bool(value) and all(isinstance(v, float) for v in value)
    return isinstance(value, float)


def _surface(base, height):
    return round(base**2 + 2 * base * math.sqrt((base / 2) ** 2 + height**2))


def _digit_distance(a, b):
    a, b = str(a), str(b)
    width = max(len(a), len(b))
    return sum(abs(int(x) - int(y)) for x, y in zip(a.zfill(width), b.zfill(width), strict=True))


def correct(suite, entry_point, args, out, exp, atol):
    """Is ``out`` right for these arguments? Several tasks accept more than the reference's answer."""
    if suite == "humaneval" and entry_point == "find_zero":
        return abs(sum(c * math.pow(out, i) for i, c in enumerate(args[0]))) <= atol
    if suite == "mbpp":
        if entry_point in SET_EQUAL:
            return set(out) == set(exp)
        if entry_point in NOT_NONE:
            return (
                out == (exp is not None) if isinstance(out, bool) else (out is not None) == (exp is not None)
            )
        if entry_point == "sum_div" and out == 0:
            return True
        if entry_point == "surface_Area" and abs(out - _surface(*args)) <= atol:
            return True
        if entry_point == "digit_distance_nums" and out == _digit_distance(*args):
            return True
    if out == exp:
        return True
    if atol == 0 and _all_floats(exp):
        atol = 1e-6
    return atol != 0 and type(out) is type(exp) and close(out, exp, atol)


# ------------------------------------------------------------------ the two processes
def run():
    with open("job.json") as f:
        job = json.load(f)
    quiet = os.open(os.devnull, os.O_WRONLY)
    os.dup2(quiet, 1)
    os.dup2(quiet, 2)
    results, size = [], 0
    try:
        call = load([job["prompt"], job["code"]], job["entry_point"])
        for args in arguments(job["suite"], job["task_id"], job["inputs"]):
            try:
                value = call(*args)
                if job["entry_point"] in SET_EQUAL and not isinstance(value, BASIC):
                    value = list(value)
                line = json.dumps({"value": encode(value)})
                if len(line) > LARGE:
                    line = json.dumps({"fingerprint": fingerprint(decode(encode(value)))})
            except BaseException as exc:  # a solution may raise SystemExit, or anything else
                line = json.dumps({"error": type(exc).__name__})
            size += len(line)
            if size > MAX_RESULTS:
                line = json.dumps({"error": "ResultsTooLarge"})
            results.append(line)
    except BaseException as exc:
        results = [json.dumps({"error": type(exc).__name__})]
    text = "\n".join(results)
    for number in range(0, len(text), PART):
        with open(f"result-{number // PART:03d}.txt", "w") as f:
            f.write(text[number : number + PART])


def judge():
    with open("truth.json") as f:
        truth = json.load(f)
    verdicts = os.dup(1)
    quiet = os.open(os.devnull, os.O_WRONLY)
    os.dup2(quiet, 1)
    os.dup2(quiet, 2)

    def say(value):
        os.write(verdicts, (truth["nonce"] + json.dumps(value) + "\n").encode())

    suite, entry_point = truth["suite"], truth["entry_point"]
    try:
        inputs = arguments(suite, truth["task_id"], truth["inputs"])
        reference = load([truth["prompt"] + truth["canonical_solution"]], entry_point)
        # Through the same encoding as the solution's results, and from a copy: a call may change its
        # input.
        expected = [decode(encode(reference(*copy.deepcopy(args)))) for args in inputs]
    except BaseException as exc:
        return say({"stage": "failed", "error": f"{type(exc).__name__}: {exc}"[:300]})
    say({"stage": "expected", "count": len(expected)})

    text = ""
    for name in sorted(n for n in os.listdir(".") if re.fullmatch(r"result-\d{3}\.txt", n)):
        with open(name) as f:
            text += f.read()
    lines = text.split("\n")
    passed = []
    for i, (args, exp) in enumerate(zip(inputs, expected, strict=True)):
        try:
            result = json.loads(lines[i])
            if "fingerprint" in result:
                passed.append(result["fingerprint"] == fingerprint(exp))
                continue
            out = decode(result["value"])
            passed.append(bool(correct(suite, entry_point, args, out, exp, truth["atol"])))
        except Exception:  # a result that cannot be read or compared is a failed test
            passed.append(False)
    split = truth["public_count"]
    first = next((i for i, ok in enumerate(passed) if not ok), None)
    say(
        {
            "stage": "verdict",
            "public": sum(passed[:split]),
            "hidden": sum(passed[split:]),
            "first_failed": first,
        }
    )


if __name__ == "__main__":
    sys.set_int_max_str_digits(0)
    {"run": run, "judge": judge}[sys.argv[1]]()
