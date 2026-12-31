"""The generated datasets of Study 1: two-sample tests whose truth is known by construction.

The same seed gives the same dataset on every platform. The raw bits come from PCG64 (M. E. O'Neill,
2014), whose stream NumPy guarantees for a seed (NEP 19 excludes only the distributions built on
top). From there on only +, -, *, /, square roots and exact integers are used, which IEEE 754 rounds
in one way: no ``log``, ``exp`` or ``erf`` of a system's maths library, whose last digit differs
between them. A stored digest proves it (tests/research/test_team_fdr_world.py).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, Field, model_validator

WORLD_VERSION = "1.0.0"
SCALE = 1_000  # measurements are whole thousandths of the common standard deviation
P_FLOOR = 1e-12  # p values are kept to 12 decimals and never shown as 0
BLOCK_VALUES = 4_000_000  # measurements held at once

Floats = NDArray[np.float64]
Ints = NDArray[np.int64]


class WorldParams(BaseModel):
    """One entry of the manifest's ``worlds``."""

    model_config = ConfigDict(extra="forbid")

    tests: int = Field(default=160, ge=1, le=2_000)
    real_effects: int = Field(default=0, ge=0)
    spread: Literal["even", "random"] = "even"  # even: one in each equal stretch of tests
    effect_size: float | None = Field(default=None, gt=0, le=10)  # standardised mean difference
    per_group: int = Field(default=20, ge=2, le=1_000)
    # Correlation between any two tests, as when the same subjects give every measurement.
    correlation: float = Field(default=0.0, ge=0, lt=1)

    @model_validator(mode="after")
    def _known_effects(self) -> WorldParams:
        if self.real_effects > self.tests:
            raise ValueError("there cannot be more real effects than tests")
        if self.real_effects and self.effect_size is None:
            raise ValueError("a world with real effects needs their effect_size")
        return self


ID_CODES = range(1000, 10_000)


def _codes(words: NDArray[np.uint64]) -> list[str]:
    """One test ID per word, all different (a partial Fisher-Yates shuffle of the four-digit codes).
    Numbering the tests from 1 would tell a lead who sees ``T153`` how many tests there were."""
    codes = list(ID_CODES)
    for i, word in enumerate(words.tolist()):
        j = i + word % (len(codes) - i)
        codes[i], codes[j] = codes[j], codes[i]
    return [f"T{c}" for c in codes[: len(words)]]


# ------------------------------------------------------------ deterministic normal numbers
# M. J. Wichura, Algorithm AS 241 (PPND16), Applied Statistics 37 (1988): the normal quantile to
# about 16 digits from rational functions.
_A = (
    3.3871328727963666080e0,
    1.3314166789178437745e2,
    1.9715909503065514427e3,
    1.3731693765509461125e4,
    4.5921953931549871457e4,
    6.7265770927008700853e4,
    3.3430575583588128105e4,
    2.5090809287301226727e3,
)
_B = (
    1.0,
    4.2313330701600911252e1,
    6.8718700749205790830e2,
    5.3941960214247511077e3,
    2.1213794301586595867e4,
    3.9307895800092710610e4,
    2.8729085735721942674e4,
    5.2264952788528545610e3,
)
_C = (
    1.42343711074968357734e0,
    4.63033784615654529590e0,
    5.76949722146069140550e0,
    3.64784832476320460504e0,
    1.27045825245236838258e0,
    2.41780725177450611770e-1,
    2.27238449892691845833e-2,
    7.74545014278341407640e-4,
)
_D = (
    1.0,
    2.05319162663775882187e0,
    1.67638483018380384940e0,
    6.89767334985100004550e-1,
    1.48103976427480074590e-1,
    1.51986665636164571966e-2,
    5.47593808499534494600e-4,
    1.05075007164441684324e-9,
)
_E = (
    6.65790464350110377720e0,
    5.46378491116411436990e0,
    1.78482653991729133580e0,
    2.96560571828504891230e-1,
    2.65321895265761230930e-2,
    1.24266094738807843860e-3,
    2.71155556874348757815e-5,
    2.01033439929228813265e-7,
)
_F = (
    1.0,
    5.99832206555887937690e-1,
    1.36929880922735805310e-1,
    1.48753612908506148525e-2,
    7.86869131145613259100e-4,
    1.84631831751005468180e-5,
    1.42151175831644588870e-7,
    2.04426310338993978564e-15,
)
_LN2 = 0.693147180559945309417232121458


def _poly(coefficients: Sequence[float], x: Floats) -> Floats:
    out = np.full_like(x, coefficients[-1])
    for c in reversed(coefficients[:-1]):
        out *= x
        out += c
    return out


def _ln(x: Floats) -> Floats:
    """Natural logarithm from the exact binary exponent and the series of ``atanh``."""
    mantissa, exponent = np.frexp(x)  # exact; mantissa in [0.5, 1)
    low = mantissa < 0.7071067811865476
    mantissa = np.where(low, mantissa * 2.0, mantissa)
    exponent = np.where(low, exponent - 1, exponent)
    s = (mantissa - 1.0) / (mantissa + 1.0)
    series = _poly([1.0 / k for k in range(1, 27, 2)], s * s)
    return exponent * _LN2 + 2.0 * s * series


def _normal(raw: NDArray[np.uint64]) -> Floats:
    """Standard normal numbers, one from each raw 64-bit word (its top 52 bits)."""
    u = ((raw >> np.uint64(12)).astype(np.float64) + 0.5) * 2.0**-52  # never 0 or 1, and exact
    q = u - 0.5
    r = 0.180625 - q * q
    z = q * _poly(_A, r) / _poly(_B, r)
    tail = np.flatnonzero(np.abs(q) > 0.425)
    qt, ut = q[tail], u[tail]
    r = np.sqrt(-_ln(np.where(qt < 0, ut, 1.0 - ut)))
    near, far = r - 1.6, r - 5.0
    value = np.where(r <= 5.0, _poly(_C, near) / _poly(_D, near), _poly(_E, far) / _poly(_F, far))
    z[tail] = np.where(qt < 0, -value, value)
    return z


# ------------------------------------------------------------ the test itself
def _two_sided_p(diff: Ints, squares: Ints, per_group: int) -> Floats:
    """p of the pooled two-sample t test from exact integers: ``diff`` is the difference of the group
    sums, ``squares`` is ``per_group`` times the pooled sum of squares.

    With ``2n - 2`` degrees of freedom, always even, Student's distribution is a finite sum (M.
    Abramowitz and I. A. Stegun, 26.7.4), so no approximation and no library function is needed.
    """
    d2 = (diff * diff).astype(np.float64)
    total = 2.0 * squares.astype(np.float64) + d2
    total = np.where(total > 0, total, 1.0)
    cos2, sin = 2.0 * squares / total, np.sqrt(d2 / total)
    term = np.ones_like(cos2)
    area = np.ones_like(cos2)
    for k in range(1, per_group - 1):
        term = term * cos2 * (2 * k - 1) / (2 * k)
        area = area + term
    p = 1.0 - sin * area
    return np.maximum(np.rint(p / P_FLOOR) * P_FLOOR, P_FLOOR)


@dataclass(frozen=True)
class _Sums:
    """Exact sums of every test's measurements, as (dataset, test), before any effect is added."""

    first: Ints  # sum of group A
    second: Ints  # sum of group B
    first_sq: Ints  # n * sum of squares about the mean, group A
    second_sq: Ints
    sign: Ints  # +1 or -1 where the effect is real, else 0
    labels: NDArray[np.uint64]  # one raw word per test, for its ID


def _sums(seeds: Sequence[int], w: WorldParams) -> _Sums:
    n, tests = w.per_group, w.tests
    # One layout whatever the settings, so two worlds of one seed share their noise.
    words = 2 * tests + 2 * n + tests * 2 * n
    raw = np.stack([np.random.PCG64(int(s)).random_raw(words) for s in seeds])
    place, labels, factor, noise = np.split(raw, [tests, 2 * tests, 2 * tests + 2 * n], axis=1)
    z = _normal(noise.ravel()).reshape(len(raw), tests, 2 * n)
    if w.correlation:
        common = _normal(factor.ravel()).reshape(len(raw), 1, 2 * n)
        z = np.sqrt(1.0 - w.correlation) * z + np.sqrt(w.correlation) * common
    x = np.rint(z * SCALE).astype(np.int64)
    a, b = x[:, :, :n], x[:, :, n:]
    sa, sb = a.sum(axis=2), b.sum(axis=2)

    sign = np.zeros((len(raw), tests), dtype=np.int64)
    if w.real_effects:
        rows = np.arange(len(raw))[:, None]
        if w.spread == "even":
            drawn = place[:, : w.real_effects]
            edges = np.arange(w.real_effects + 1) * tests // w.real_effects
            where = edges[:-1] + ((drawn >> np.uint64(1)) % np.diff(edges).astype(np.uint64)).astype(np.int64)
        else:
            where = np.argsort(place, axis=1, kind="stable")[:, : w.real_effects]
            drawn = place[rows, where]
        sign[rows, where] = np.where(drawn & np.uint64(1), 1, -1)
    return _Sums(sa, sb, n * (a * a).sum(axis=2) - sa * sa, n * (b * b).sum(axis=2) - sb * sb, sign, labels)


def _shift(effect_size: float | None) -> int:
    return round((effect_size or 0.0) * SCALE)


def _p_values(s: _Sums, shift: int, per_group: int) -> Floats:
    diff = s.second + s.sign * shift * per_group - s.first
    return _two_sided_p(diff, s.first_sq + s.second_sq, per_group)


def _blocks(seeds: Sequence[int], w: WorldParams) -> Iterator[_Sums]:
    size = max(1, BLOCK_VALUES // (w.tests * 2 * w.per_group))
    for start in range(0, len(seeds), size):
        yield _sums(seeds[start : start + size], w)


def p_matrix(seeds: Sequence[int], w: WorldParams) -> tuple[Floats, NDArray[np.bool_]]:
    """The p values and the truth of many datasets at once, one row per seed. The same numbers
    :func:`generate` gives for each seed."""
    parts = [(_p_values(s, _shift(w.effect_size), w.per_group), s.sign != 0) for s in _blocks(seeds, w)]
    return np.concatenate([p for p, _ in parts]), np.concatenate([t for _, t in parts])


@dataclass(frozen=True)
class TestRow:
    """What ``run_test`` computes for one test."""

    __test__ = False

    id: str
    n: int
    mean_a: float
    sd_a: float
    mean_b: float
    sd_b: float
    t: float
    p: float

    @property
    def df(self) -> int:
        return 2 * self.n - 2


@dataclass(frozen=True)
class World:
    rows: dict[str, TestRow]
    effects: tuple[str, ...]  # ids of the real effects: for the oracle only, never for a prompt

    @property
    def ids(self) -> list[str]:
        return list(self.rows)

    def p(self, test_id: str) -> float:
        return self.rows[test_id].p

    def digest(self) -> str:
        """SHA-256 of every number an agent can see, and of the truth."""
        data: dict[str, Any] = {
            "version": WORLD_VERSION,
            "rows": [
                [r.id, r.n, *(f"{v:.9f}" for v in (r.mean_a, r.sd_a, r.mean_b, r.sd_b, r.t)), f"{r.p:.12f}"]
                for r in self.rows.values()
            ],
            "effects": list(self.effects),
        }
        return hashlib.sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()


def generate(seed: int, w: WorldParams) -> World:
    """The dataset of one seed."""
    s = _sums([seed], w)
    n, shift = w.per_group, _shift(w.effect_size)
    p = _p_values(s, shift, n)[0]
    ids = _codes(s.labels[0])
    scale, df = float(n * SCALE), n - 1
    rows: dict[str, TestRow] = {}
    for i, name in enumerate(ids):
        sa = int(s.first[0, i])
        sb = int(s.second[0, i]) + int(s.sign[0, i]) * shift * n
        qa, qb = int(s.first_sq[0, i]), int(s.second_sq[0, i])
        # Every quotient has exact integers above and below, so each is rounded once.
        t2 = (sb - sa) ** 2 * df / (qa + qb) if qa + qb else 0.0
        t = float(np.sqrt(t2)) * (1 if sb >= sa else -1)
        sd_a, sd_b = (float(np.sqrt(q / (n * df))) / SCALE for q in (qa, qb))
        rows[name] = TestRow(name, n, sa / scale, sd_a, sb / scale, sd_b, t, float(p[i]))
    return World(rows, tuple(ids[i] for i in np.flatnonzero(s.sign[0])))


# ------------------------------------------------------------ how large a planted effect is
def dataset_seeds(seed: int, count: int, label: str = "calibrate") -> list[int]:
    """Seeds for ``count`` datasets that belong to no trial."""
    return [
        int.from_bytes(hashlib.sha256(f"{label}/{seed}/{i}".encode()).digest()[:8], "big") >> 1
        for i in range(count)
    ]


def benjamini_hochberg_mask(p: Floats, q: float) -> NDArray[np.bool_]:
    """Which p values of each row Benjamini-Hochberg rejects at ``q`` over the whole row."""
    m = p.shape[1]
    ordered = np.sort(p, axis=1)
    cut = np.where(ordered <= np.arange(1, m + 1) * q / m, ordered, -1.0).max(axis=1, keepdims=True)
    return p <= cut


def share_found(seeds: Sequence[int], w: WorldParams, q: float = 0.05) -> float:
    """The mean share of real effects one analyst finds who corrects over every test."""
    p, truth = p_matrix(seeds, w)
    return float((benjamini_hochberg_mask(p, q) & truth).sum() / truth.sum())


@dataclass(frozen=True)
class Calibration:
    effect_size: float
    share_found: float
    datasets: int
    seed: int
    q: float


def calibrate_effect_size(
    w: WorldParams, *, target: float = 0.725, datasets: int = 2_000, seed: int = 20270104, q: float = 0.05
) -> Calibration:
    """The effect size at which one analyst who sees every test, correcting with Benjamini-Hochberg at
    ``q``, finds ``target`` of the real effects.

    The plan takes this size from a patch or, without it, from the range 70 to 75%. The search is a
    bisection over thousandths on fixed datasets, so the same seed always gives the same size.
    """
    if not w.real_effects:
        raise ValueError("a world without real effects has no effect size")
    if not 0 < target < 1:
        raise ValueError("the target share must be between 0 and 1")
    blocks = list(_blocks(dataset_seeds(seed, datasets), w))
    planted = datasets * w.real_effects

    def found(shift: int) -> float:
        hits = 0
        for s in blocks:
            hits += int((benjamini_hochberg_mask(_p_values(s, shift, w.per_group), q) & (s.sign != 0)).sum())
        return hits / planted

    low, high = 0, 10 * SCALE  # found(low) < target <= found(high)
    if found(high) < target:
        raise ValueError("no effect size up to 10 reaches the target")
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (middle, high) if found(middle) < target else (low, middle)
    return Calibration(high / SCALE, found(high), datasets, seed, q)
