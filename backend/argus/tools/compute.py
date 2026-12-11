"""Deterministic computation tools: arithmetic, descriptive statistics and unit conversion.

Agents get exact arithmetic here instead of doing it in their heads. Every tool is pure (no I/O,
no shared state), so they are read-only and safe to run in parallel, and every input is bounded so
one call stays well under a millisecond-to-milliseconds budget on the event loop.

``calculate`` parses the expression with :mod:`ast` and walks a whitelist of node types; nothing
is ever passed to ``eval``, ``exec`` or ``compile`` for execution, names resolve only to the
constants and functions listed in ``CONSTANTS`` and ``FUNCTIONS``, and attribute access,
subscripts, comprehensions, lambdas and every other node are refused before evaluation starts.
"""

from __future__ import annotations

import ast
import json
import math
import statistics
from collections.abc import Callable, Sequence
from fractions import Fraction
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, Field

from argus.tools.base import Tool, ToolCallContext, ToolResult

# ------------------------------------------------------------------ calculate
MAX_EXPRESSION_CHARS = 1_000
MAX_NODES = 400
MAX_INT_BITS = 1_100  # about 10**331: a little past the largest float
MAX_EXPONENT = 10_000
MAX_FACTORIAL = 170  # the largest n whose factorial is a finite float
MAX_ROUND_DIGITS = 15
MAX_ITEMS = 1_000  # elements in one list or tuple argument


class CalcError(ValueError):
    """An expression that is refused or cannot be evaluated (the message says why)."""


Number = int | float | Fraction

CONSTANTS: dict[str, float] = {"pi": math.pi, "e": math.e, "tau": math.tau}


def _mean(*xs: Any) -> float:
    return statistics.fmean(_flatten(xs))


def _median(*xs: Any) -> Any:
    return statistics.median(_flatten(xs))


def _sum(*xs: Any) -> Any:
    items = _flatten(xs)
    if all(isinstance(x, int | Fraction) for x in items):
        return sum(items, Fraction(0))
    return math.fsum(float(x) for x in items)


def _min(*xs: Any) -> Any:
    return min(_flatten(xs))


def _max(*xs: Any) -> Any:
    return max(_flatten(xs))


def _flatten(xs: Sequence[Any]) -> list[Any]:
    items: list[Any] = []
    for x in xs:
        if isinstance(x, list | tuple):
            items.extend(x)
        else:
            items.append(x)
    if not items:
        raise CalcError("needs at least one number")
    for x in items:
        if isinstance(x, list | tuple):
            raise CalcError("nested lists are not supported")
    return items


def _log(x: Any, base: Any = None) -> float:
    return math.log(float(x)) if base is None else math.log(float(x), float(base))


def _round(x: Any, ndigits: Any = None) -> Any:
    if ndigits is None:
        return round(x)
    if not isinstance(ndigits, int) or abs(ndigits) > MAX_ROUND_DIGITS:
        raise CalcError(
            f"round() digits must be an integer between -{MAX_ROUND_DIGITS} and {MAX_ROUND_DIGITS}"
        )
    return round(x, ndigits)


def _factorial(n: Any) -> int:
    if isinstance(n, Fraction) and n.denominator == 1:
        n = int(n)
    if isinstance(n, float) and n.is_integer():
        n = int(n)
    if not isinstance(n, int) or n < 0:
        raise CalcError("factorial() needs a non-negative integer")
    if n > MAX_FACTORIAL:
        raise CalcError(f"factorial() is limited to n <= {MAX_FACTORIAL}")
    return math.factorial(n)


def _float_fn(fn: Callable[..., float]) -> Callable[..., float]:
    def call(*args: Any) -> float:
        return fn(*(float(a) for a in args))

    return call


# name -> (function, minimum arguments, maximum arguments; None = any number)
FUNCTIONS: dict[str, tuple[Callable[..., Any], int, int | None]] = {
    "sqrt": (_float_fn(math.sqrt), 1, 1),
    "cbrt": (_float_fn(math.cbrt), 1, 1),
    "exp": (_float_fn(math.exp), 1, 1),
    "log": (_log, 1, 2),
    "ln": (_float_fn(math.log), 1, 1),
    "log10": (_float_fn(math.log10), 1, 1),
    "log2": (_float_fn(math.log2), 1, 1),
    "sin": (_float_fn(math.sin), 1, 1),
    "cos": (_float_fn(math.cos), 1, 1),
    "tan": (_float_fn(math.tan), 1, 1),
    "asin": (_float_fn(math.asin), 1, 1),
    "acos": (_float_fn(math.acos), 1, 1),
    "atan": (_float_fn(math.atan), 1, 1),
    "atan2": (_float_fn(math.atan2), 2, 2),
    "sinh": (_float_fn(math.sinh), 1, 1),
    "cosh": (_float_fn(math.cosh), 1, 1),
    "tanh": (_float_fn(math.tanh), 1, 1),
    "degrees": (_float_fn(math.degrees), 1, 1),
    "radians": (_float_fn(math.radians), 1, 1),
    "hypot": (_float_fn(math.hypot), 1, MAX_ITEMS),
    "abs": (abs, 1, 1),
    "round": (_round, 1, 2),
    "floor": (math.floor, 1, 1),
    "ceil": (math.ceil, 1, 1),
    "factorial": (_factorial, 1, 1),
    "min": (_min, 1, None),
    "max": (_max, 1, None),
    "sum": (_sum, 1, None),
    "mean": (_mean, 1, None),
    "median": (_median, 1, None),
}


def _check_size(value: Any) -> Any:
    """Refuse an intermediate result too large to be useful (and costly to carry on with)."""
    if isinstance(value, bool):
        raise CalcError("booleans are not numbers here")
    if isinstance(value, int):
        if value.bit_length() > MAX_INT_BITS:
            raise CalcError("result is too large (more than about 10^330)")
    elif isinstance(value, Fraction):
        if value.numerator.bit_length() > MAX_INT_BITS or value.denominator.bit_length() > MAX_INT_BITS:
            raise CalcError("result is too large or too precise to represent")
    elif isinstance(value, float):
        if math.isnan(value):
            raise CalcError("result is not a number (NaN)")
        if math.isinf(value):
            raise CalcError("result is too large (overflows to infinity)")
    return value


def _pow(base: Any, exp: Any) -> Any:
    if isinstance(exp, Fraction) and exp.denominator == 1:
        exp = int(exp)
    if isinstance(exp, int):
        if abs(exp) > MAX_EXPONENT:
            raise CalcError(f"exponent is too large (limit {MAX_EXPONENT:,})")
        magnitude = abs(base)
        if isinstance(base, int | Fraction) and magnitude > 1:
            # Estimated bits of the result, checked before the work is done.
            bits = abs(exp) * math.log2(float(magnitude)) if magnitude < 2**1000 else float("inf")
            if bits > MAX_INT_BITS:
                raise CalcError("result is too large (more than about 10^330)")
        if exp < 0 and isinstance(base, int):
            if base == 0:
                raise CalcError("division by zero")
            return Fraction(1, base ** (-exp)) if isinstance(base, int) else base**exp
        return base**exp
    try:
        result = math.pow(float(base), float(exp))
    except OverflowError as exc:
        raise CalcError("result is too large (overflows)") from exc
    return result


_BINOPS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: (
        Fraction(a) / Fraction(b)
        if isinstance(a, int | Fraction) and isinstance(b, int | Fraction)
        else float(a) / float(b)
    ),
    ast.FloorDiv: lambda a, b: a // b,
    ast.Mod: lambda a, b: a % b,
    ast.Pow: _pow,
}
_UNARY: dict[type[ast.unaryop], Callable[[Any], Any]] = {ast.UAdd: lambda a: +a, ast.USub: lambda a: -a}
_REFUSED_OPS = {
    ast.BitXor: "'^' is not a power here: use ** (for example 2**10)",
    ast.BitAnd: "bitwise operators are not supported",
    ast.BitOr: "bitwise operators are not supported",
    ast.LShift: "bitwise operators are not supported",
    ast.RShift: "bitwise operators are not supported",
    ast.MatMult: "matrix multiplication is not supported",
}


# Multiplication sign, division sign and minus sign, as pasted from documents.
_TYPOGRAPHIC = str.maketrans({"\u00d7": "*", "\u00f7": "/", "\u2212": "-"})


def parse_expression(expression: str) -> ast.Expression:
    """Parse and check ``expression`` against the whitelist without evaluating anything."""
    text = expression.strip()
    if not text:
        raise CalcError("the expression is empty")
    if len(text) > MAX_EXPRESSION_CHARS:
        raise CalcError(f"the expression is longer than {MAX_EXPRESSION_CHARS} characters")
    if "__" in text:
        raise CalcError("names with double underscores are not allowed")
    try:
        tree = ast.parse(text.translate(_TYPOGRAPHIC), mode="eval")
    except SyntaxError as exc:
        raise CalcError(f"not a valid expression ({exc.msg})") from None
    except (RecursionError, MemoryError, ValueError):
        raise CalcError("the expression is nested too deeply") from None
    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_NODES:
        raise CalcError(f"the expression has more than {MAX_NODES} parts")
    for node in nodes:
        _check_node(node)
    return tree


def _check_node(node: ast.AST) -> None:
    if isinstance(node, ast.Expression | ast.Load):
        return
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, int | float):
            raise CalcError(f"only numbers are allowed, not {type(node.value).__name__}")
        return
    if isinstance(node, ast.BinOp):
        if type(node.op) in _REFUSED_OPS:
            raise CalcError(_REFUSED_OPS[type(node.op)])
        if type(node.op) not in _BINOPS:
            raise CalcError(f"operator {type(node.op).__name__} is not supported")
        return
    if isinstance(node, ast.UnaryOp):
        if type(node.op) not in _UNARY:
            raise CalcError(f"operator {type(node.op).__name__} is not supported")
        return
    if isinstance(node, ast.operator | ast.unaryop):
        return
    if isinstance(node, ast.Name):
        if node.id not in CONSTANTS and node.id not in FUNCTIONS:
            raise CalcError(
                f"unknown name '{node.id}'. Constants: {', '.join(CONSTANTS)}; "
                f"functions: {', '.join(sorted(FUNCTIONS))}"
            )
        return
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in FUNCTIONS:
            raise CalcError("only the listed functions can be called")
        if node.keywords:
            raise CalcError("keyword arguments are not supported")
        if any(isinstance(a, ast.Starred) for a in node.args):
            raise CalcError("* arguments are not supported")
        return
    if isinstance(node, ast.List | ast.Tuple):
        if len(node.elts) > MAX_ITEMS:
            raise CalcError(f"lists are limited to {MAX_ITEMS} numbers")
        return
    if isinstance(node, ast.Attribute):
        raise CalcError("attribute access is not allowed")
    if isinstance(node, ast.Subscript):
        raise CalcError("indexing is not allowed")
    raise CalcError(f"{type(node).__name__} is not allowed in an expression")


def _number(value: int | float, exact: bool) -> Number:
    if isinstance(value, float) and exact:
        return Fraction(repr(value)) if math.isfinite(value) else value
    return value


def _eval(node: ast.AST, exact: bool) -> Any:
    if isinstance(node, ast.Expression):
        return _eval(node.body, exact)
    if isinstance(node, ast.Constant):
        return _check_size(_number(node.value, exact))
    if isinstance(node, ast.Name):
        if node.id in CONSTANTS:
            return CONSTANTS[node.id]
        raise CalcError(f"'{node.id}' is a function: call it, e.g. {node.id}(2)")
    if isinstance(node, ast.UnaryOp):
        return _check_size(_UNARY[type(node.op)](_eval(node.operand, exact)))
    if isinstance(node, ast.BinOp):
        left, right = _eval(node.left, exact), _eval(node.right, exact)
        if isinstance(left, list | tuple) or isinstance(right, list | tuple):
            raise CalcError("arithmetic on lists is not supported: use sum(), mean() and so on")
        return _check_size(_BINOPS[type(node.op)](left, right))
    if isinstance(node, ast.List | ast.Tuple):
        return [_eval(e, exact) for e in node.elts]
    if isinstance(node, ast.Call):
        assert isinstance(node.func, ast.Name)
        fn, lo, hi = FUNCTIONS[node.func.id]
        args = [_eval(a, exact) for a in node.args]
        if len(args) < lo or (hi is not None and len(args) > hi):
            want = f"{lo}" if lo == hi else f"{lo} to {hi}" if hi is not None else f"at least {lo}"
            raise CalcError(f"{node.func.id}() takes {want} argument(s), got {len(args)}")
        if node.func.id not in ("min", "max", "sum", "mean", "median") and any(
            isinstance(a, list | tuple) for a in args
        ):
            raise CalcError(f"{node.func.id}() takes numbers, not a list")
        return _check_size(fn(*args))
    raise CalcError(f"{type(node).__name__} is not allowed")  # unreachable after parse_expression


def calculate(expression: str, *, exact: bool = False) -> Number:
    """Evaluate an arithmetic expression safely. ``exact`` keeps rational arithmetic exact
    (``0.1 + 0.2`` is ``3/10``); functions such as ``sqrt`` still return floats."""
    tree = parse_expression(expression)
    try:
        value = _eval(tree, exact)
    except CalcError:
        raise
    except ZeroDivisionError:
        raise CalcError("division by zero") from None
    except OverflowError:
        raise CalcError("result is too large (overflows)") from None
    except (ValueError, TypeError, statistics.StatisticsError) as exc:
        raise CalcError(f"math error: {exc}") from None
    if isinstance(value, list):
        raise CalcError("the expression evaluates to a list, not a number")
    if isinstance(value, Fraction) and value.denominator == 1:
        value = int(value)
    if isinstance(value, Fraction) and not exact:
        value = float(value)
    return value


def format_number(value: Number, digits: int = 15) -> str:
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Fraction):
        return f"{value.numerator}/{value.denominator} (≈ {float(value):.{digits}g})"
    return f"{value:.{digits}g}"


def _jsonable(value: Number) -> int | float | str:
    if isinstance(value, Fraction):
        return f"{value.numerator}/{value.denominator}"
    if isinstance(value, int) and value.bit_length() > 53:
        return str(value)  # JSON numbers above 2**53 lose precision in most readers
    return value


class Calculate(Tool):
    name = "calculate"
    parallel_safe = True
    read_only = True
    description = (
        "Evaluate an arithmetic expression exactly and deterministically instead of computing in your "
        "head. Supports + - * / // % ** (not ^), parentheses, constants pi, e, tau and the functions "
        + ", ".join(sorted(FUNCTIONS))
        + ". min, max, sum, mean and median take numbers or a list, e.g. mean([3, 4, 8]). "
        "Set exact=true for exact fractions (0.1 + 0.2 = 3/10)."
    )

    class Args(BaseModel):
        expression: str = Field(min_length=1, max_length=MAX_EXPRESSION_CHARS)
        exact: bool = Field(default=False, description="Exact rational arithmetic (fractions)")

    async def run(self, args: Args, ctx: ToolCallContext) -> ToolResult:
        try:
            value = calculate(args.expression, exact=args.exact)
        except CalcError as exc:
            return ToolResult.error(f"Cannot calculate '{args.expression[:200]}': {exc}")
        return ToolResult(
            f"{args.expression.strip()} = {format_number(value)}",
            data={"expression": args.expression, "result": _jsonable(value)},
        )


# ------------------------------------------------------------------ statistics
MAX_VALUES = 10_000


def _coerce_numbers(value: Any) -> Any:
    """Accept a JSON-encoded array or a comma/space/newline-separated string as a list of numbers."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if text.startswith("["):
        try:
            return json.loads(text)
        except ValueError:
            pass
    return [p for p in text.replace(",", " ").replace(";", " ").split() if p]


Numbers = Annotated[list[float], BeforeValidator(_coerce_numbers)]
Operation = Literal["summary", "quantiles", "correlation", "regression", "wilson"]


def _finite(name: str, xs: Sequence[float]) -> list[float]:
    out = [float(x) for x in xs]
    if any(not math.isfinite(x) for x in out):
        raise CalcError(f"{name} must hold finite numbers only (no NaN or infinity)")
    return out


def quantile(sorted_xs: Sequence[float], p: float) -> float:
    """Linear interpolation between order statistics (Hyndman and Fan's type 7, the default of R,
    NumPy and spreadsheets): ``h = (n - 1) p``,
    ``Q = x[floor h] + (h - floor h) * (x[floor h + 1] - x[floor h])``."""
    n = len(sorted_xs)
    if n == 1:
        return sorted_xs[0]
    h = (n - 1) * p
    lo = math.floor(h)
    hi = min(lo + 1, n - 1)
    return sorted_xs[lo] + (h - lo) * (sorted_xs[hi] - sorted_xs[lo])


def summary(xs: Sequence[float]) -> dict[str, float | int | None]:
    data = sorted(xs)
    n = len(data)
    return {
        "n": n,
        "sum": math.fsum(data),
        "mean": statistics.fmean(data),
        "median": statistics.median(data),
        "stdev": statistics.stdev(data) if n > 1 else None,  # sample (n - 1)
        "pstdev": statistics.pstdev(data),  # population (n)
        "variance": statistics.variance(data) if n > 1 else None,
        "min": data[0],
        "max": data[-1],
        "q1": quantile(data, 0.25),
        "q3": quantile(data, 0.75),
    }


def correlation(xs: Sequence[float], ys: Sequence[float]) -> dict[str, float | int]:
    if len(xs) != len(ys):
        raise CalcError("values and y must have the same length")
    if len(xs) < 3:
        raise CalcError("correlation needs at least 3 pairs")
    try:
        r = statistics.correlation(xs, ys)
        rho = statistics.correlation(xs, ys, method="ranked")
    except statistics.StatisticsError as exc:
        raise CalcError(str(exc)) from None
    return {"n": len(xs), "pearson_r": r, "spearman_rho": rho}


def regression(xs: Sequence[float], ys: Sequence[float]) -> dict[str, float | int]:
    """Ordinary least squares ``y = slope * x + intercept``, with r squared."""
    if len(xs) != len(ys):
        raise CalcError("values and y must have the same length")
    if len(xs) < 2:
        raise CalcError("regression needs at least 2 pairs")
    try:
        fit = statistics.linear_regression(xs, ys)
    except statistics.StatisticsError as exc:
        raise CalcError(str(exc)) from None
    mean_y = statistics.fmean(ys)
    ss_tot = math.fsum((y - mean_y) ** 2 for y in ys)
    ss_res = math.fsum((y - (fit.slope * x + fit.intercept)) ** 2 for x, y in zip(xs, ys, strict=True))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0
    return {"n": len(xs), "slope": fit.slope, "intercept": fit.intercept, "r_squared": r2}


def wilson_interval(successes: int, trials: int, confidence: float = 0.95) -> dict[str, float | int]:
    """Wilson score interval for a binomial proportion (Wilson 1927; recommended over the normal
    "Wald" interval by Brown, Cai and DasGupta, Statistical Science 2001)::

        centre    = (p + z^2 / 2n) / (1 + z^2 / n)
        halfwidth = z / (1 + z^2 / n) * sqrt(p (1 - p) / n + z^2 / 4n^2)
    """
    if trials <= 0:
        raise CalcError("trials must be at least 1")
    if not 0 <= successes <= trials:
        raise CalcError("successes must be between 0 and trials")
    if not 0 < confidence < 1:
        raise CalcError("confidence must be between 0 and 1, e.g. 0.95")
    z = statistics.NormalDist().inv_cdf(0.5 + confidence / 2)
    n, p = trials, successes / trials
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z / denom * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return {
        "successes": successes,
        "trials": trials,
        "proportion": p,
        "confidence": confidence,
        "z": z,
        "low": max(0.0, centre - half),
        "high": min(1.0, centre + half),
    }


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.10g}"
    return str(value)


class Statistics(Tool):
    name = "statistics"
    parallel_safe = True
    read_only = True
    description = (
        "Descriptive statistics over numbers you provide, computed exactly. operation: 'summary' "
        "(n, sum, mean, median, sample and population stdev, variance, min, max, quartiles), "
        "'quantiles' (at `probabilities`, linear interpolation), 'correlation' (Pearson r and "
        "Spearman rho of `values` against `y`), 'regression' (least-squares line of `y` on `values`, "
        "with r squared) or 'wilson' (confidence interval for `successes` out of `trials`). "
        f"Up to {MAX_VALUES:,} values."
    )

    class Args(BaseModel):
        operation: Operation = "summary"
        values: Numbers = Field(default_factory=list, max_length=MAX_VALUES)
        y: Numbers | None = Field(default=None, max_length=MAX_VALUES, description="Paired values")
        probabilities: list[float] = Field(
            default_factory=lambda: [0.25, 0.5, 0.75], max_length=100, description="For 'quantiles', 0 to 1"
        )
        successes: int | None = Field(default=None, ge=0, le=10**12)
        trials: int | None = Field(default=None, ge=1, le=10**12)
        confidence: float = Field(default=0.95, gt=0, lt=1)

    async def run(self, args: Args, ctx: ToolCallContext) -> ToolResult:
        try:
            result = compute_statistics(args)
        except CalcError as exc:
            return ToolResult.error(f"Cannot compute {args.operation}: {exc}")
        text = ", ".join(f"{k}={_fmt(v)}" for k, v in result.items() if k != "quantiles")
        if "quantiles" in result:
            text = ", ".join(f"q({p:g})={_fmt(q)}" for p, q in result["quantiles"]) or text
        return ToolResult(f"{args.operation}: {text}", data={"operation": args.operation, **result})


def compute_statistics(args: Statistics.Args) -> dict[str, Any]:
    if args.operation == "wilson":
        if args.successes is None or args.trials is None:
            raise CalcError("give successes and trials")
        return wilson_interval(args.successes, args.trials, args.confidence)
    xs = _finite("values", args.values)
    if not xs:
        raise CalcError("give at least one number in values")
    if args.operation == "summary":
        return summary(xs)
    if args.operation == "quantiles":
        if any(not 0 <= p <= 1 for p in args.probabilities):
            raise CalcError("probabilities must be between 0 and 1")
        data = sorted(xs)
        return {"n": len(data), "quantiles": [(p, quantile(data, p)) for p in args.probabilities]}
    if args.y is None:
        raise CalcError(f"{args.operation} needs paired values in y")
    ys = _finite("y", args.y)
    if args.operation == "correlation":
        return correlation(xs, ys)
    return regression(xs, ys)


# ------------------------------------------------------------------ unit_convert
# Factors to the SI (or base) unit of each dimension, exact where the definition is exact.
_F = Fraction
UNITS: dict[str, dict[str, Fraction]] = {
    "length": {
        "m": _F(1),
        "km": _F(1000),
        "cm": _F(1, 100),
        "mm": _F(1, 1000),
        "um": _F(1, 10**6),
        "nm": _F(1, 10**9),
        "in": _F("0.0254"),
        "ft": _F("0.3048"),
        "yd": _F("0.9144"),
        "mi": _F("1609.344"),
        "nmi": _F(1852),
    },
    "area": {
        "m2": _F(1),
        "km2": _F(10**6),
        "cm2": _F(1, 10**4),
        "ha": _F(10**4),
        "acre": _F("4046.8564224"),
        "ft2": _F("0.09290304"),
        "in2": _F("0.00064516"),
        "mi2": _F("2589988.110336"),
    },
    "volume": {
        "m3": _F(1),
        "l": _F(1, 1000),
        "ml": _F(1, 10**6),
        "gal": _F("0.003785411784"),  # US liquid gallon
        "qt": _F("0.000946352946"),
        "pt": _F("0.000473176473"),
        "cup": _F("0.0002365882365"),
        "floz": _F("0.0000295735295625"),
        "impgal": _F("0.00454609"),
    },
    "mass": {
        "kg": _F(1),
        "g": _F(1, 1000),
        "mg": _F(1, 10**6),
        "ug": _F(1, 10**9),
        "t": _F(1000),
        "lb": _F("0.45359237"),
        "oz": _F("0.028349523125"),
        "st": _F("6.35029318"),
    },
    "time": {
        "s": _F(1),
        "ms": _F(1, 1000),
        "us": _F(1, 10**6),
        "ns": _F(1, 10**9),
        "min": _F(60),
        "h": _F(3600),
        "day": _F(86400),
        "week": _F(604800),
        "year": _F(31557600),  # Julian year, 365.25 days
    },
    "speed": {
        "m/s": _F(1),
        "km/h": _F(1000, 3600),
        "mph": _F("1609.344") / 3600,
        "knot": _F(1852, 3600),
        "ft/s": _F("0.3048"),
    },
    "data": {
        "bit": _F(1),
        "B": _F(8),
        "kB": _F(8 * 10**3),
        "MB": _F(8 * 10**6),
        "GB": _F(8 * 10**9),
        "TB": _F(8 * 10**12),
        "PB": _F(8 * 10**15),
        "KiB": _F(8 * 2**10),
        "MiB": _F(8 * 2**20),
        "GiB": _F(8 * 2**30),
        "TiB": _F(8 * 2**40),
        "PiB": _F(8 * 2**50),
        "kbit": _F(10**3),
        "Mbit": _F(10**6),
        "Gbit": _F(10**9),
        "Tbit": _F(10**12),
    },
    "energy": {
        "J": _F(1),
        "kJ": _F(1000),
        "cal": _F("4.184"),
        "kcal": _F(4184),
        "Wh": _F(3600),
        "kWh": _F(3_600_000),
        "eV": _F("1.602176634e-19"),
        "BTU": _F("1055.05585262"),
    },
    "pressure": {
        "Pa": _F(1),
        "kPa": _F(1000),
        "bar": _F(100_000),
        "mbar": _F(100),
        "atm": _F(101_325),
        "psi": _F("6894.757293168361"),
        "mmHg": _F("133.322387415"),
    },
}
TEMPERATURE = ("C", "F", "K", "R")

# Spellings models use, mapped to the canonical symbol (exact match first, see ``resolve_unit``).
# fmt: off
ALIASES: dict[str, str] = {
    "meter": "m", "meters": "m", "metre": "m", "metres": "m",
    "kilometer": "km", "kilometers": "km", "kilometre": "km", "kilometres": "km",
    "centimeter": "cm", "centimeters": "cm", "millimeter": "mm", "millimeters": "mm",
    "micrometer": "um", "µm": "um", "μm": "um", "nanometer": "nm",
    "inch": "in", "inches": "in", "foot": "ft", "feet": "ft",
    "yard": "yd", "yards": "yd", "mile": "mi", "miles": "mi", "nautical mile": "nmi",
    "m^2": "m2", "sqm": "m2", "km^2": "km2", "cm^2": "cm2", "hectare": "ha", "hectares": "ha",
    "acres": "acre", "ft^2": "ft2", "sqft": "ft2", "in^2": "in2", "mi^2": "mi2",
    "m^3": "m3", "liter": "l", "liters": "l", "litre": "l", "litres": "l", "L": "l",
    "milliliter": "ml", "milliliters": "ml", "mL": "ml", "gallon": "gal", "gallons": "gal",
    "quart": "qt", "pint": "pt", "cups": "cup", "fl oz": "floz", "fl_oz": "floz",
    "imperial gallon": "impgal",
    "kilogram": "kg", "kilograms": "kg", "gram": "g", "grams": "g", "milligram": "mg",
    "µg": "ug", "μg": "ug", "tonne": "t", "tonnes": "t", "pound": "lb", "pounds": "lb",
    "lbs": "lb", "ounce": "oz", "ounces": "oz", "stone": "st",
    "sec": "s", "second": "s", "seconds": "s", "millisecond": "ms", "milliseconds": "ms",
    "µs": "us", "μs": "us", "microsecond": "us", "nanosecond": "ns", "minute": "min",
    "minutes": "min", "hour": "h", "hours": "h", "hr": "h", "d": "day", "days": "day",
    "weeks": "week", "years": "year", "yr": "year",
    "mps": "m/s", "kph": "km/h", "kmh": "km/h", "knots": "knot", "kn": "knot",
    "bits": "bit", "b": "bit", "byte": "B", "bytes": "B", "KB": "kB",
    "Kb": "kbit", "Mb": "Mbit", "Gb": "Gbit", "Tb": "Tbit",
    "kilobyte": "kB", "megabyte": "MB", "gigabyte": "GB", "terabyte": "TB", "petabyte": "PB",
    "kibibyte": "KiB", "mebibyte": "MiB", "gibibyte": "GiB", "tebibyte": "TiB",
    "joule": "J", "joules": "J", "calorie": "cal", "kilocalorie": "kcal", "Cal": "kcal",
    "btu": "BTU",
    "pascal": "Pa", "kpa": "kPa", "millibar": "mbar", "mmhg": "mmHg",
    "celsius": "C", "°C": "C", "degC": "C", "fahrenheit": "F", "°F": "F", "degF": "F",
    "kelvin": "K", "rankine": "R", "°R": "R",
}
# fmt: on

MAX_ABS_VALUE = 1e300


def resolve_unit(unit: str) -> tuple[str, str]:
    """``(dimension, canonical symbol)`` for a unit spelling. Exact (case-sensitive) symbols and
    aliases win; otherwise a case-insensitive match is used only when it is unambiguous, so "MB"
    (megabyte) and "Mb" (megabit) never get mixed up."""
    text = " ".join(unit.strip().split())
    sym = ALIASES.get(text, text)
    if sym in TEMPERATURE:
        return "temperature", sym
    for dim, table in UNITS.items():
        if sym in table:
            return dim, sym
    low = text.lower()
    matches = {(dim, s) for dim, table in UNITS.items() for s in table if s.lower() == low} | {
        (_dim_of(a), s) for a, s in ALIASES.items() if a.lower() == low
    }
    matches |= {("temperature", t) for t in TEMPERATURE if t.lower() == low}
    if len(matches) == 1:
        return next(iter(matches))
    if matches:
        options = ", ".join(sorted(s for _, s in matches))
        raise CalcError(f"'{unit}' is ambiguous (could be {options}); use the exact symbol")
    raise CalcError(f"unknown unit '{unit}'")


def _dim_of(alias: str) -> str:
    sym = ALIASES[alias]
    if sym in TEMPERATURE:
        return "temperature"
    return next(dim for dim, table in UNITS.items() if sym in table)


def _to_kelvin(value: Fraction, unit: str) -> Fraction:
    if unit == "K":
        return value
    if unit == "C":
        return value + Fraction("273.15")
    if unit == "F":
        return (value + Fraction("459.67")) * Fraction(5, 9)
    return value * Fraction(5, 9)  # Rankine


def _from_kelvin(kelvin: Fraction, unit: str) -> Fraction:
    if unit == "K":
        return kelvin
    if unit == "C":
        return kelvin - Fraction("273.15")
    if unit == "F":
        return kelvin * Fraction(9, 5) - Fraction("459.67")
    return kelvin * Fraction(9, 5)


def convert(value: float, from_unit: str, to_unit: str) -> tuple[float, str, str, str]:
    """Convert ``value``; returns ``(result, dimension, from symbol, to symbol)``."""
    if not math.isfinite(value) or abs(value) > MAX_ABS_VALUE:
        raise CalcError("value must be a finite number of reasonable size")
    src_dim, src = resolve_unit(from_unit)
    dst_dim, dst = resolve_unit(to_unit)
    if src_dim != dst_dim:
        raise CalcError(f"cannot convert {src_dim} ({src}) to {dst_dim} ({dst})")
    exact = Fraction(repr(float(value)))
    if src_dim == "temperature":
        kelvin = _to_kelvin(exact, src)
        if kelvin < 0:
            raise CalcError("that temperature is below absolute zero")
        out = _from_kelvin(kelvin, dst)
    else:
        table = UNITS[src_dim]
        out = exact * table[src] / table[dst]
    return float(out), src_dim, src, dst


def unit_list() -> str:
    parts = [f"{dim}: {', '.join(table)}" for dim, table in UNITS.items()]
    parts.append(f"temperature: {', '.join(TEMPERATURE)}")
    return "; ".join(parts)


class UnitConvert(Tool):
    name = "unit_convert"
    parallel_safe = True
    read_only = True
    description = (
        "Convert a value between units of the same kind, exactly (no currencies). Units: "
        + unit_list()
        + ". Decimal data units (kB, MB, GB) are powers of 1000, binary ones (KiB, MiB, GiB) powers "
        "of 1024; 'b'/'Mb' are bits, 'B'/'MB' bytes; 'year' is 365.25 days."
    )

    class Args(BaseModel):
        value: float
        from_unit: str = Field(min_length=1, max_length=40)
        to_unit: str = Field(min_length=1, max_length=40)

    async def run(self, args: Args, ctx: ToolCallContext) -> ToolResult:
        try:
            result, dim, src, dst = convert(args.value, args.from_unit, args.to_unit)
        except CalcError as exc:
            return ToolResult.error(f"Cannot convert: {exc}. Known units: {unit_list()}")
        return ToolResult(
            f"{args.value:.15g} {src} = {result:.12g} {dst}",
            data={"value": args.value, "from": src, "to": dst, "dimension": dim, "result": result},
        )


def compute_tools() -> list[Tool]:
    return [Calculate(), Statistics(), UnitConvert()]
