"""The deterministic computation tools: calculate, statistics and unit_convert."""

import math
from fractions import Fraction

import pytest

from argus.agents.roles import COMPUTE_TOOLS, ROLES
from argus.tools.compute import (
    CalcError,
    Calculate,
    Statistics,
    UnitConvert,
    calculate,
    compute_tools,
    convert,
    parse_expression,
    quantile,
    regression,
    resolve_unit,
    summary,
    wilson_interval,
)

CTX = None  # the computation tools never read their call context


async def _call(tool, **args):
    return await tool.invoke(args, CTX)


# ------------------------------------------------------------------ calculate
@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("1 + 2 * 3", 7),
        ("(1 + 2) * 3", 9),
        ("2 ** 10", 1024),
        ("7 // 2", 3),
        ("7 % 3", 1),
        ("10 / 4", 2.5),
        ("-3 + +4", 1),
        ("2 ** -2", 0.25),
        ("sqrt(16)", 4.0),
        ("abs(-3.5)", 3.5),
        ("round(pi, 4)", 3.1416),
        ("round(2.5)", 2),
        ("log(8, 2)", 3.0),
        ("ln(e)", 1.0),
        ("log10(1000)", 3.0),
        ("min(3, 1, 2)", 1),
        ("max([3, 9, 2])", 9),
        ("sum([1, 2, 3.5])", 6.5),
        ("mean([2, 4, 9])", 5.0),
        ("median(5, 1, 3)", 3),
        ("floor(2.7) + ceil(2.1)", 5),
        ("factorial(5)", 120),
        ("3 \u00d7 4 \u2212 2 \u00f7 2", 11.0),  # typographic times, minus and divide
        ("1_000 * 3", 3000),
    ],
)
def test_calculate_evaluates_arithmetic(expression, expected):
    assert calculate(expression) == pytest.approx(expected)


def test_calculate_trigonometry_and_exact_mode():
    assert calculate("sin(pi / 2)") == pytest.approx(1.0)
    assert calculate("degrees(atan2(1, 1))") == pytest.approx(45.0)
    assert calculate("0.1 + 0.2") == pytest.approx(0.3)
    assert calculate("0.1 + 0.2", exact=True) == Fraction(3, 10)
    assert calculate("1 / 3", exact=True) == Fraction(1, 3)
    assert calculate("6 / 3", exact=True) == 2 and isinstance(calculate("6 / 3", exact=True), int)


@pytest.mark.parametrize(
    ("expression", "reason"),
    [
        ("__import__('os').system('id')", "double underscores"),
        ("().__class__.__bases__", "double underscores"),
        ("x.real", "attribute access"),
        ("(1).real", "attribute access"),
        ("[1, 2][0]", "indexing"),
        ("open('/etc/passwd')", "only the listed functions"),
        ("eval('1')", "only the listed functions"),
        ("lambda: 1", "Lambda"),
        ("[x for x in [1]]", "ListComp"),
        ("1 if 1 else 2", "IfExp"),
        ("x := 3", "not a valid expression"),
        ("'a' * 3", "only numbers"),
        ("True + 1", "only numbers"),
        ("1 < 2", "Compare"),
        ("sqrt(x=4)", "keyword arguments"),
        ("max(*[1, 2])", "* arguments"),
        ("unknown(1)", "only the listed functions"),
        ("foo + 1", "unknown name 'foo'"),
        ("2 ^ 3", "use **"),
        ("2 ** 100000", "exponent is too large"),
        ("9 ** 9 ** 9", "exponent is too large"),
        ("10 ** 400", "too large"),
        ("(10 ** 300) * (10 ** 300)", "too large"),
        ("1e308 * 10", "too large"),
        ("factorial(1000)", "factorial() is limited"),
        ("round(1.5, 100)", "round() digits"),
        ("1 / 0", "division by zero"),
        ("5 % 0", "division by zero"),
        ("sqrt(-1)", "math error"),
        ("sqrt(1, 2)", "takes 1 argument"),
        ("sqrt([1, 2])", "not a list"),
        ("[1, 2] + 3", "arithmetic on lists"),
        ("[1, 2]", "evaluates to a list"),
        ("sqrt", "is a function"),
        ("", "empty"),
        ("1 +", "not a valid expression"),
    ],
)
def test_calculate_refuses_unsafe_or_unbounded_expressions(expression, reason):
    with pytest.raises(CalcError, match=None) as caught:
        calculate(expression)
    assert reason in str(caught.value)


def test_calculate_bounds_size_and_nesting():
    with pytest.raises(CalcError, match="longer than"):
        parse_expression("1+" * 600 + "1")
    with pytest.raises(CalcError, match="parts"):
        parse_expression("+".join(["1"] * 300))
    with pytest.raises(CalcError):
        parse_expression("(" * 900 + "1" + ")" * 900)


async def test_calculate_tool():
    tool = Calculate()
    assert tool.read_only and tool.parallel_safe and tool.risk == frozenset()
    ok = await _call(tool, expression="2 ** 64")
    assert not ok.is_error and ok.content == "2 ** 64 = 18446744073709551616"
    assert ok.data["result"] == "18446744073709551616"  # beyond 2**53: sent as text
    exact = await _call(tool, expression="1/3 + 1/6", exact=True)
    assert exact.data["result"] == "1/2" and "1/2" in exact.content
    bad = await _call(tool, expression="__import__('os')")
    assert bad.is_error and "Cannot calculate" in bad.content
    invalid = await _call(tool, expression="")
    assert invalid.is_error and invalid.category == "validation"


# ------------------------------------------------------------------ statistics
def test_summary_and_quantiles():
    s = summary([1, 2, 3, 4, 10])
    assert s["n"] == 5 and s["sum"] == 20 and s["mean"] == 4 and s["median"] == 3
    assert s["stdev"] == pytest.approx(math.sqrt(12.5)) and s["pstdev"] == pytest.approx(math.sqrt(10))
    assert (s["min"], s["max"], s["q1"], s["q3"]) == (1, 10, 2, 4)
    assert summary([7])["stdev"] is None
    data = [1.0, 2.0, 3.0, 4.0]
    assert quantile(data, 0.5) == 2.5 and quantile(data, 0) == 1 and quantile(data, 1) == 4
    assert quantile(data, 0.25) == pytest.approx(1.75)  # type 7, as NumPy and R by default


def test_correlation_regression_and_wilson():
    fit = regression([1, 2, 3, 4], [3, 5, 7, 9])
    assert fit["slope"] == pytest.approx(2) and fit["intercept"] == pytest.approx(1)
    assert fit["r_squared"] == pytest.approx(1)
    w = wilson_interval(8, 10)
    assert (round(w["low"], 4), round(w["high"], 4)) == (0.4902, 0.9433)  # known textbook values
    zero = wilson_interval(0, 20)
    assert zero["low"] == 0 and 0 < zero["high"] < 0.2  # the Wald interval would be [0, 0]
    with pytest.raises(CalcError):
        wilson_interval(11, 10)
    with pytest.raises(CalcError):
        regression([1, 1, 1], [1, 2, 3])  # x is constant


async def test_statistics_tool():
    tool = Statistics()
    assert tool.read_only and tool.parallel_safe
    out = await _call(tool, values="3, 1, 2")  # a string list is accepted
    assert not out.is_error and out.data["median"] == 2 and "mean=2" in out.content
    q = await _call(tool, operation="quantiles", values=[1, 2, 3, 4], probabilities=[0.5, 0.9])
    assert q.data["quantiles"] == [(0.5, 2.5), (0.9, pytest.approx(3.7))]
    corr = await _call(tool, operation="correlation", values=[1, 2, 3, 4], y=[2, 4, 6, 9])
    assert corr.data["spearman_rho"] == pytest.approx(1) and 0.99 < corr.data["pearson_r"] < 1
    reg = await _call(tool, operation="regression", values="[1, 2, 3]", y=[2, 4, 6])
    assert reg.data["slope"] == pytest.approx(2)
    wil = await _call(tool, operation="wilson", successes=45, trials=100, confidence=0.9)
    assert wil.data["low"] < 0.45 < wil.data["high"]
    for bad in (
        {"values": []},
        {"operation": "correlation", "values": [1, 2, 3]},
        {"operation": "correlation", "values": [1, 2, 3], "y": [1, 2]},
        {"operation": "quantiles", "values": [1, 2], "probabilities": [1.5]},
        {"operation": "wilson", "successes": 3},
        {"values": [1, float("nan")]},
    ):
        res = await _call(tool, **bad)
        assert res.is_error, bad
    too_many = await _call(tool, values=list(range(10_001)))
    assert too_many.is_error and too_many.category == "validation"


# ------------------------------------------------------------------ unit_convert
@pytest.mark.parametrize(
    ("value", "src", "dst", "expected"),
    [
        (1, "km", "m", 1000),
        (1, "mi", "km", 1.609344),
        (12, "in", "ft", 1),
        (1, "lb", "kg", 0.45359237),
        (16, "oz", "lb", 1),
        (90, "min", "h", 1.5),
        (1, "year", "day", 365.25),
        (100, "C", "F", 212),
        (32, "F", "C", 0),
        (0, "K", "C", -273.15),
        (1, "GiB", "MiB", 1024),
        (1, "GB", "MB", 1000),
        (1, "B", "bit", 8),
        (100, "Mbit", "MB", 12.5),
        (1, "kWh", "J", 3_600_000),
        (1, "atm", "kPa", 101.325),
        (36, "km/h", "m/s", 10),
        (1, "gallon", "litres", 3.785411784),
        (1, "hectare", "m2", 10_000),
    ],
)
def test_unit_conversions(value, src, dst, expected):
    assert convert(value, src, dst)[0] == pytest.approx(expected, rel=1e-12)


def test_unit_resolution_is_case_aware():
    assert resolve_unit("MB") == ("data", "MB") and resolve_unit("Mb") == ("data", "Mbit")
    assert resolve_unit("celsius") == ("temperature", "C") and resolve_unit("KM") == ("length", "km")
    with pytest.raises(CalcError, match="ambiguous"):
        resolve_unit("mb")
    with pytest.raises(CalcError, match="unknown unit"):
        resolve_unit("furlong")
    with pytest.raises(CalcError, match="cannot convert"):
        convert(1, "kg", "m")
    with pytest.raises(CalcError, match="absolute zero"):
        convert(-300, "C", "K")
    with pytest.raises(CalcError, match="finite"):
        convert(float("inf"), "m", "km")


async def test_unit_convert_tool():
    tool = UnitConvert()
    ok = await _call(tool, value=5, from_unit="miles", to_unit="km")
    assert (
        not ok.is_error and ok.data["result"] == pytest.approx(8.04672) and ok.data["dimension"] == "length"
    )
    assert "5 mi = 8.04672 km" in ok.content
    bad = await _call(tool, value=1, from_unit="USD", to_unit="EUR")
    assert bad.is_error and "unknown unit" in bad.content


# ------------------------------------------------------------------ registration
async def test_computation_tools_are_registered_and_granted(app):
    registry = app.state.runs.tool_factory(None)
    assert all(name in registry for name in COMPUTE_TOOLS)
    names = {t.name for t in compute_tools()}
    assert names == set(COMPUTE_TOOLS)
    for key in ("analyst", "data_analyst", "researcher", "fact_checker", "market_analyst"):
        assert set(COMPUTE_TOOLS) <= set(ROLES[key].default_tools), key
    for key in ("critic", "monitor", "security", "tester"):
        assert not set(COMPUTE_TOOLS) & set(ROLES[key].default_tools), key
    assert all(t.is_read_only() and t.runs_in_parallel() for t in compute_tools())
