"""Task 7: the trial list (seeds, order, overlap)."""

from __future__ import annotations

import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean

import pytest
from pydantic import ValidationError

from argus.research.assign import canonical_trials, data_class, derive_seed, expand
from argus.research.packs.base import STAGES
from tests.research import scripted_pack

scripted_pack.install()
BACKEND = Path(__file__).parents[2]


def test_derive_seed_is_sha256_in_63_bits():
    assert derive_seed(7, "data", "x") == 5836285051853095356  # pinned: a new value changes every study
    assert derive_seed(7, "a", "bc") != derive_seed(7, "ab", "c")
    assert derive_seed(7, "a") != derive_seed(8, "a")
    assert all(0 <= derive_seed(7, str(i)) < 2**63 for i in range(1000))


def test_two_calls_give_identical_lists():
    m = scripted_pack.manifest()
    assert canonical_trials(expand(m, "confirm")) == canonical_trials(expand(m, "confirm"))


@pytest.mark.parametrize("hash_seed", ["1", "4242"])
def test_a_fresh_interpreter_gives_the_same_bytes(hash_seed: str):
    code = (
        "import sys\n"
        "from tests.research import scripted_pack\n"
        "from argus.research.assign import canonical_trials, expand\n"
        "scripted_pack.install()\n"
        "sys.stdout.buffer.write(canonical_trials(expand(scripted_pack.manifest(), 'confirm', 1)))\n"
    )
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        cwd=BACKEND,
        env={**os.environ, "PYTHONHASHSEED": hash_seed},
        capture_output=True,
        check=True,
    )
    assert out.stdout == canonical_trials(expand(scripted_pack.manifest(), "confirm", 1))


def test_key_order_of_the_manifest_does_not_change_the_list():
    # Postgres JSONB does not keep the order of keys.
    m = scripted_pack.manifest()
    turned = scripted_pack.manifest(
        conditions=dict(reversed(m.conditions.items())), worlds=dict(reversed(m.worlds.items()))
    )
    assert canonical_trials(expand(m, "pilot")) == canonical_trials(expand(turned, "pilot"))


def test_a_different_repeat_shares_no_unit_seed():
    m = scripted_pack.manifest()
    lists = [expand(m, "scripted", r) for r in range(5)]
    for field in ("seed", "data_seed", "unit"):
        sets = [{getattr(t, field) for t in ts} for ts in lists]
        assert len(set.union(*sets)) == sum(map(len, sets))


def test_all_arms_of_a_unit_share_the_data_seed():
    trials = expand(scripted_pack.manifest(), "confirm")
    by_unit = defaultdict(set)
    for t in trials:
        by_unit[t.unit].add(t.data_seed)
    assert all(len(seeds) == 1 for seeds in by_unit.values())
    assert len(set.union(*by_unit.values())) == len(by_unit) == 8
    assert len({t.seed for t in trials}) == len(trials)  # each trial has randomness of its own


def test_units_run_one_block_at_a_time_in_a_seeded_order():
    trials = expand(scripted_pack.manifest(), "confirm")
    assert [t.order_index for t in trials] == list(range(len(trials)))
    blocks = [trials[i : i + 6] for i in range(0, len(trials), 6)]  # 3 arms x 2 models
    assert all(len({t.unit for t in b}) == 1 for b in blocks)
    order = [b[0].unit for b in blocks]
    assert order != sorted(order)
    other = expand(scripted_pack.manifest(master_seed=8), "confirm")
    assert [t.unit for t in other[::6]] != order


def test_no_arm_or_model_is_systematically_early():
    m = scripted_pack.manifest(units={"per_world": 1000})
    trials = expand(m, "confirm")
    for field in ("arm", "model_key"):
        places = defaultdict(list)
        for t in trials:
            places[getattr(t, field)].append(t.order_index % 6)
        for where in places.values():
            # Uniform on 0..5 has mean 2.5; the standard error is under 0.03 with these counts.
            assert abs(mean(where) - 2.5) < 0.1
    # Half the stage in, every arm and model has had the same number of trials.
    half = trials[: len(trials) // 2]
    counts = {(a, k): sum(t.arm == a and t.model_key == k for t in half) for a in "ABC" for k in m_keys(m)}
    assert set(counts.values()) == {1000}


def m_keys(m):
    return [p.key for p in m.models]


def test_pilot_and_confirmatory_units_never_overlap():
    m = scripted_pack.manifest()
    stages = [(s, r) for s in STAGES for r in (0, 1)]
    for field in ("unit", "data_seed", "seed"):
        sets = [{getattr(t, field) for t in expand(m, s, r)} for s, r in stages]
        assert len(set.union(*sets)) == sum(map(len, sets))


def test_the_variance_subset_repeats_the_first_units_of_each_world_in_confirm_only():
    m = scripted_pack.manifest(replicates={"default": 1, "variance_subset": {"units": 2, "times": 3}})
    trials = expand(m, "confirm")
    per_unit = defaultdict(set)
    for t in trials:
        per_unit[t.unit].add(t.replicate)
    thrice = {u for u, r in per_unit.items() if r == {0, 1, 2}}
    assert thrice == {f"confirm/r0/{w}/000{i}" for w in ("noise", "planted") for i in (0, 1)}
    assert all(r == {0} for u, r in per_unit.items() if u not in thrice)
    assert {t.replicate for t in expand(m, "pilot")} == {0}


def test_the_scripted_stage_uses_no_model_and_nothing_else_may():
    m = scripted_pack.manifest()
    assert {(t.model_key, t.data_class) for t in expand(m, "scripted")} == {("scripted/team", "scripted")}
    classes = {s: {t.data_class for t in expand(m, s)} for s in STAGES[1:]}
    assert classes == {
        "smoke": {"pilot"},
        "pilot": {"pilot"},
        "confirm": {"confirmatory"},
        "replicate": {"replication"},
    }
    fake = scripted_pack.manifest(models=[{"provider": "mock", "model": "x"}])
    with pytest.raises(ValueError, match="only run in the scripted stage"):
        expand(fake, "confirm")
    with pytest.raises(ValueError, match="without a model"):
        data_class("scripted", "openai")


def test_units_can_be_set_for_a_stage_within_the_protocol_limits():
    m = scripted_pack.manifest()
    assert len({t.unit for t in expand(m, "pilot", units=20)}) == 40  # 20 in each of 2 worlds
    small = {t.unit: t.data_seed for t in expand(m, "pilot", units=2)}
    assert small.items() <= {t.unit: t.data_seed for t in expand(m, "pilot", units=20)}.items()
    with pytest.raises(ValidationError):
        expand(m, "pilot", units=61)


def test_a_repeated_unit_or_model_is_refused():
    twice = scripted_pack.manifest_dict()["models"][:1] * 2
    with pytest.raises(ValueError, match="same model twice"):
        expand(scripted_pack.manifest(models=twice), "pilot")

    class Doubled(scripted_pack.ScriptedPack):
        def units(self, stage, m):
            return super().units(stage, m)[:1] * 2

    with pytest.raises(ValueError, match="same unit id twice"):
        expand(scripted_pack.manifest(), "pilot", pack=Doubled())
