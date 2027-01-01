"""The optional parts of a protocol: rounds, measures and correlations. Absent, they change no hash."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from argus.research.manifest import Manifest, as_dict, canonical, digest, pilot_values
from argus.research.provenance import settings_hash
from tests.research import scripted_pack


def test_a_protocol_without_the_new_parts_says_nothing_of_them():
    text = canonical(scripted_pack.manifest()).decode()
    for name in ("rounds", "record", "correlate", "total_usd"):
        assert f'"{name}"' not in text


def test_rounds_measures_and_correlations_are_part_of_the_hash_and_not_of_the_instrument_settings():
    plain = scripted_pack.manifest()
    planned = Manifest.model_validate(
        as_dict(plain)
        | {
            "rounds": 5,
            "record": ["success", "cost"],
            "correlate": {"registered": [["cost", "success"]], "explore": "all", "by": ["dataset"]},
        }
    )
    assert digest(planned) != digest(plain)
    assert settings_hash(planned) == settings_hash(plain)
    assert planned.rounds is not None and (planned.rounds.count, planned.rounds.stage) == (5, "confirm")
    (pair,) = planned.correlate.registered
    assert (pair.x, pair.y, pair.within) == ("cost", "success", False)
    assert digest(Manifest.model_validate(as_dict(planned))) == digest(planned)


def test_a_total_cap_may_wait_for_the_pilot():
    data = as_dict(scripted_pack.manifest())
    data["budget"]["total_usd"] = "PILOT"
    assert "budget.total_usd" in pilot_values(Manifest.model_validate(data))


@pytest.mark.parametrize(
    "part",
    [
        {"rounds": 0},
        {"rounds": True},
        {"correlate": {"registered": [["cost"]]}},
        {"correlate": {"registered": [["cost", "cost"]]}},
        {"correlate": {"by": ["dataset", "dataset"]}},
        {"correlate": {"explore": "some"}},
    ],
)
def test_a_part_that_makes_no_sense_is_refused(part):
    with pytest.raises(ValidationError):
        Manifest.model_validate(as_dict(scripted_pack.manifest()) | part)
