import pytest

from argus.providers.catalog import KINDS
from argus.providers.profiles import HEURISTIC_CAP, profile_for, register_profile


def _scores(model):
    p = profile_for(model)
    return (p.reasoning, p.coding, p.writing, p.speed)


@pytest.mark.parametrize(
    ("model", "scores"),
    [
        ("gpt-6.3-astra", (94, 93, 90, 50)),
        ("gpt-6.2-sol", (88, 87, 86, 70)),
        ("gpt-6.1-terra", (80, 78, 82, 85)),
        ("gpt-6-luna", (66, 64, 66, 95)),
        ("GPT-6.3-Astra", (94, 93, 90, 50)),  # lookup ignores case
        ("gpt-5", (92, 91, 88, 50)),  # older entries stay
    ],
)
def test_openai_profiles(model, scores):
    assert _scores(model) == scores
    assert profile_for(model).source == "catalog"


def test_unknown_gpt6_variant_falls_back_to_a_guess():
    assert profile_for("gpt-6.9-nova").source == "heuristic"


def test_openai_suggestions_are_current():
    assert KINDS["openai"].suggested_models == ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6-luna")


@pytest.mark.parametrize(
    "model", ["mystery-405b", "llama-3.1-405b-instruct", "acme-ultra-max", "x-nano-3b", "plain-model"]
)
def test_guessed_scores_never_pass_the_cap(model):
    p = profile_for(model)
    assert p.source == "heuristic"
    assert max(p.reasoning, p.coding, p.writing, p.speed) <= HEURISTIC_CAP


def test_a_cap_leaves_catalogued_and_configured_models_alone():
    assert profile_for("gpt-6.3-astra").reasoning == 94
    register_profile("my-tuned-405b", {"reasoning": 99})
    assert (
        profile_for("my-tuned-405b").reasoning == 99 and profile_for("my-tuned-405b").source == "configured"
    )
