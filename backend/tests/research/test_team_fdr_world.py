"""Study 1's generated datasets: identical everywhere, uniform under no effect, calibrated."""

from __future__ import annotations

import ast
import inspect
import os
import re
import subprocess
import sys

import numpy as np
import pytest
from pydantic import ValidationError
from scipy import special
from scipy import stats as sp

from argus.research.packs.team_fdr import world as w
from argus.research.packs.team_fdr.pack import EFFECT_SIZE, PACK

NOISE = w.WorldParams()
PLANTED = w.WorldParams(real_effects=8, effect_size=EFFECT_SIZE)

# Written once, on x86-64 Linux. Any platform, NumPy or Python that gives another value generates
# other datasets, and must not run the study.
STORED = {
    ("noise", 1): "f4f36484b4a17280b5e5b6139aa4a65402d9fdb2cfb318ddbd6ef7be8e87a222",
    ("noise", 20270104): "5b8ed37174f4c69767e90946154a72f35fda8c1f9a5125354af768e75399579e",
    ("planted", 1): "285f99496bc721ac810616f29d3921db70faa02a1f8b4a26a1906bf2709d6114",
    ("planted", 2**63 - 1): "cb573d9c59f0006053c32be343b78eea700fd0bc084ed8eba5468135a85bff61",
    ("correlated", 1): "9dd6ab69f977f07f183901db79d726d08574ca27ab4fd5ecfdab5e00b1628311",
}
WORLDS = {
    "noise": NOISE,
    "planted": PLANTED,
    "correlated": w.WorldParams(real_effects=8, effect_size=EFFECT_SIZE, correlation=0.5, spread="random"),
}


@pytest.mark.parametrize(("world", "seed"), STORED)
def test_world_is_identical_for_a_seed_on_every_platform(world, seed):
    assert w.generate(seed, WORLDS[world]).digest() == STORED[world, seed]


def test_world_does_not_depend_on_the_processor():
    # NumPy picks its loops for the processor it runs on. With every optional one switched off, as on
    # an old or a different machine, the dataset is the same to the last digit.
    from numpy._core._multiarray_umath import __cpu_dispatch__, __cpu_features__

    optional = [f for f in __cpu_dispatch__ if __cpu_features__.get(f)]
    if not optional:
        pytest.skip("NumPy uses no optional processor features here")
    code = (
        "from argus.research.packs.team_fdr import world as w;"
        f"print(w.generate(1, w.WorldParams(real_effects=8, effect_size={EFFECT_SIZE})).digest())"
    )
    env = {**os.environ, "NPY_DISABLE_CPU_FEATURES": " ".join(optional)}
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == STORED["planted", 1]


def test_no_system_maths_function_is_used():
    # The digest can only hold everywhere if nothing depends on the platform's own maths library.
    tree = ast.parse(inspect.getsource(w))
    used = {
        n.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "np"
    }
    assert used & {"frexp", "sqrt", "rint"}
    assert not used & {"log", "log2", "log1p", "exp", "expm1", "power", "sin", "cos", "random.normal"}
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not imported & {"math", "random", "scipy"}


def test_own_normal_quantile_agrees_with_scipy():
    raw = np.random.PCG64(5).random_raw(200_000)
    raw[:4] = [0, 2**64 - 1, 2**63, 2**40]  # both ends and the middle
    u = ((raw >> np.uint64(12)).astype(float) + 0.5) * 2.0**-52
    assert np.abs(w._normal(raw) - special.ndtri(u)).max() < 1e-13


def test_the_t_test_agrees_with_scipy():
    data = w.generate(7, PLANTED)
    for r in data.rows.values():
        ref = sp.ttest_ind_from_stats(r.mean_b, r.sd_b, r.n, r.mean_a, r.sd_a, r.n)
        assert r.t == pytest.approx(ref.statistic, abs=1e-9)
        assert r.p == pytest.approx(ref.pvalue, abs=1e-9)
        assert r.df == 38


def test_p_values_are_uniform_without_an_effect():
    p, truth = w.p_matrix(w.dataset_seeds(20270104, 500, "uniform"), NOISE)
    assert not truth.any()
    assert sp.kstest(p.ravel(), "uniform").pvalue > 0.01


def test_the_batch_and_the_single_dataset_agree():
    seeds = w.dataset_seeds(3, 5)
    p, truth = w.p_matrix(seeds, PLANTED)
    for i, seed in enumerate(seeds):
        one = w.generate(seed, PLANTED)
        assert [r.p for r in one.rows.values()] == p[i].tolist()
        assert list(one.effects) == [t for t, real in zip(one.ids, truth[i], strict=True) if real]


def test_planted_effects_are_spread_evenly_over_the_agents():
    _, truth = w.p_matrix(w.dataset_seeds(4, 300), PLANTED)
    assert (truth.reshape(300, 8, 20).sum(axis=2) == 1).all()  # one per agent, whatever the seed
    assert (truth.any(axis=0)).mean() > 0.8  # and not always at the same place
    _, loose = w.p_matrix(w.dataset_seeds(4, 300), PLANTED.model_copy(update={"spread": "random"}))
    assert (loose.sum(axis=1) == 8).all()
    assert not (loose.reshape(300, 8, 20).sum(axis=2) == 1).all()


def test_ids_do_not_tell_how_many_tests_there_are():
    small, large = (w.generate(5, w.WorldParams(tests=t)).ids for t in (20, 2_000))
    assert len(set(small)) == 20 and len(set(large)) == 2_000
    for ids in (small, large):
        assert all(re.fullmatch(r"T[1-9]\d{3}", i) for i in ids)
        assert max(int(i[1:]) for i in ids) > 8_000  # no numbering from 1 to the number of tests
    assert small != w.generate(6, w.WorldParams(tests=20)).ids


def test_two_worlds_of_one_seed_share_their_noise():
    a, b = w.generate(11, NOISE), w.generate(11, PLANTED)
    changed = [t for t in a.ids if a.p(t) != b.p(t)]
    assert set(changed) <= set(b.effects)


def test_effect_size_is_calibrated_and_the_search_is_seeded():
    # The value in the draft protocol is the search's own answer.
    found = w.calibrate_effect_size(PLANTED)
    assert found.effect_size == EFFECT_SIZE == PACK.default_manifest()["worlds"]["planted"]["effect_size"]
    assert found == w.calibrate_effect_size(PLANTED)
    assert 0.70 <= found.share_found <= 0.75
    # And it holds on datasets the search never saw.
    fresh = w.dataset_seeds(1, 3_000, "fresh")
    assert 0.70 <= w.share_found(fresh, PLANTED) <= 0.75
    assert w.share_found(fresh[:500], PLANTED.model_copy(update={"effect_size": 0.8})) < 0.5


def test_correlated_tests_are_correlated_and_still_uniform():
    seeds = w.dataset_seeds(6, 1_500)
    for rho in (0.0, 0.5):
        params = NOISE.model_copy(update={"correlation": rho, "tests": 20})
        p, _ = w.p_matrix(seeds, params)
        assert sp.kstest(p[:, 0], "uniform").pvalue > 0.01  # one test at a time
        sums = w._sums(seeds, params).first
        assert np.corrcoef(sums[:, 0], sums[:, 1])[0, 1] == pytest.approx(rho, abs=0.08)


def test_settings_that_make_no_dataset_are_refused():
    with pytest.raises(ValidationError, match="effect_size"):
        w.WorldParams(real_effects=8)
    with pytest.raises(ValidationError, match="more real effects"):
        w.WorldParams(tests=4, real_effects=5, effect_size=1)
    with pytest.raises(ValidationError):
        w.WorldParams(correlation=1.0)
    with pytest.raises(ValidationError, match="Extra inputs"):
        w.WorldParams(effect=1)
    with pytest.raises(ValueError, match="no effect size"):
        w.calibrate_effect_size(NOISE)
