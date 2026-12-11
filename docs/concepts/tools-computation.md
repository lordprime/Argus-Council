# Computation Tools

Three tools let council members compute instead of doing arithmetic in their heads: `calculate`,
`statistics` and `unit_convert`. They run inside the backend process, make no network calls,
touch no files and give the same answer every time. All three are read-only and parallel-safe, so
several of them in one turn run at once (see
[Councils and Roles](councils.md)), and none needs an approval.

They are granted by default to the chair, researcher, analyst, writer, coder, assistant, scout,
market analyst, fact checker and data analyst roles. A seat's own `tools` list and the run's
guardrails can still remove them, as for any tool.

## calculate

Evaluates one arithmetic expression.

| Argument | Meaning |
| --- | --- |
| `expression` | Up to 1,000 characters, e.g. `(1250 * 1.18) / 12` or `mean([3, 4, 8])` |
| `exact` | `true` for exact rational arithmetic: `0.1 + 0.2` is `3/10`, `1/3 + 1/6` is `1/2` |

Supported: numbers (including `1_000` and `1e6`), `+ - * / // % **`, unary minus, parentheses, lists
inside function calls, the constants `pi`, `e` and `tau`, and the functions `abs`, `acos`, `asin`,
`atan`, `atan2`, `cbrt`, `ceil`, `cos`, `cosh`, `degrees`, `exp`, `factorial`, `floor`, `hypot`,
`ln`, `log` (natural, or `log(x, base)`), `log10`, `log2`, `max`, `mean`, `median`, `min`,
`radians`, `round`, `sin`, `sinh`, `sqrt`, `sum`, `tan` and `tanh`. The typographic signs `×`, `÷`
and `−` are read as `*`, `/` and `-`. Integer arithmetic is exact at any size within the bounds
below; results above 2^53 are returned in `data.result` as a string so JSON readers keep every digit.

**How it is kept safe.** The expression is parsed with Python's `ast` module and walked node by
node against a whitelist; nothing is passed to `eval` or `exec`. Names other than the constants,
attribute access, subscripts, keyword arguments, `*` unpacking, strings, comparisons, lambdas and
comprehensions are refused, as is any name containing `__`. `^` is refused with a hint to use `**`
(models often mean a power), and the bitwise operators are refused. Work and size are bounded
before they are done:

| Bound | Limit |
| --- | --- |
| Expression length | 1,000 characters |
| Syntax tree | 400 nodes |
| Exponent | absolute value up to 10,000, and an integer power whose result would exceed about 10^330 is refused before it is computed |
| Integer or fraction size | 1,100 bits (about 330 digits) |
| `factorial` | n up to 170 |
| `round` digits | -15 to 15 |
| List arguments | 1,000 items |

Division by zero, NaN, overflow to infinity and domain errors (`sqrt(-1)`, `log(0)`) come back as a
tool error that says what went wrong, so the model can correct the call.

## statistics

Descriptive statistics over up to 10,000 numbers. `values` (and `y`) may be a JSON array, or a
string of numbers separated by commas, spaces or new lines, as models often pass them.

| `operation` | Arguments | Returns |
| --- | --- | --- |
| `summary` (default) | `values` | n, sum, mean, median, sample and population standard deviation and variance, min, max, quartiles |
| `quantiles` | `values`, `probabilities` (0 to 1, default 0.25, 0.5, 0.75) | quantiles by linear interpolation (Hyndman and Fan type 7, as in R and NumPy) |
| `correlation` | `values`, `y` (same length) | Pearson r and Spearman rho |
| `regression` | `values` (x), `y` | least-squares slope, intercept and r squared |
| `wilson` | `successes`, `trials`, `confidence` (default 0.95) | Wilson score interval for a proportion |

Sums use `math.fsum` and the Python `statistics` module, so results do not drift with the order of
the input. NaN and infinite values are refused. The Wilson interval (E. B. Wilson, 1927) is used
instead of the normal "Wald" interval because it keeps close to its nominal coverage for small
samples and proportions near 0 or 1 (L. Brown, T. Cai and A. DasGupta, "Interval Estimation for a
Binomial Proportion", Statistical Science, 2001).

## unit_convert

Converts `value` from `from_unit` to `to_unit` within one kind of quantity. Factors are exact
fractions taken from the unit definitions (an inch is exactly 0.0254 m, a pound exactly
0.45359237 kg), so a conversion and its reverse round-trip.

| Kind | Units |
| --- | --- |
| Length | m, km, cm, mm, um, nm, in, ft, yd, mi, nmi |
| Area | m2, km2, cm2, ha, acre, ft2, in2, mi2 |
| Volume | m3, l, ml, gal (US), qt, pt, cup, floz, impgal |
| Mass | kg, g, mg, ug, t, lb, oz, st |
| Time | s, ms, us, ns, min, h, day, week, year (365.25 days) |
| Speed | m/s, km/h, mph, knot, ft/s |
| Data | bit, kbit, Mbit, Gbit, Tbit, B, kB, MB, GB, TB, PB, KiB, MiB, GiB, TiB, PiB |
| Energy | J, kJ, cal, kcal, Wh, kWh, eV, BTU |
| Pressure | Pa, kPa, bar, mbar, atm, psi, mmHg |
| Temperature | C, F, K, R (Rankine) |

Common spellings and plurals are accepted (`miles`, `kilograms`, `°F`, `fl oz`). Case matters only
where it changes the unit: `MB` is megabytes and `Mb` megabits, and a case-insensitive spelling
that could mean either (`mb`, `kb`) is refused with the choices rather than guessed. Decimal data
units are powers of 1,000 and binary ones (`KiB`, `MiB`) powers of 1,024. Temperatures below
absolute zero are refused. Currencies are not supported, since their rates change; agents use
`market_data` or a search for those.
