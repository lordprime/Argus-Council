"""Golden traces: with the Lab's settings at their defaults a run's log is exactly what it was at 2a9c35b.

``ARGUS_GOLDEN_WRITE=1`` stores new files. Do that only for a change that is meant to alter every
user's runs, never to make a Lab change pass.
"""

import asyncio
import json
import os
import random
from types import SimpleNamespace

import pytest

from argus.research import golden
from argus.research.golden import MODES, first_difference, normalise
from argus.research.golden.council import SCRIPTED_GUARDRAILS, SCRIPTED_TOPIC, scripted_responder
from argus.runtime import debate
from tests.test_runs import API, install, wait_status


def seeded_advocate(monkeypatch, seed=1):
    """Make the advocate pick repeatable. The base commit had no seed setting, only system randomness."""
    pick = SimpleNamespace(SystemRandom=lambda: random.Random(seed))  # noqa: S311
    monkeypatch.setattr(debate, "secrets", pick)


async def _trace(client, auth, app, mode):
    install(app, "scripted", scripted_responder)
    r = await client.post(
        API,
        headers=auth,
        json={
            "topic": SCRIPTED_TOPIC,
            "mode": mode,
            "provider": "scripted",
            "model": "scripted-model",
            "guardrails": SCRIPTED_GUARDRAILS,
        },
    )
    assert r.status_code == 201, r.text
    run = await wait_status(client, auth, r.json()["id"], timeout=60)
    assert run["status"] == "completed", run["error"]
    # The run's row turns "completed" a moment before its closing event is stored.
    for _ in range(200):
        page = (await client.get(f"{API}/{run['id']}/events", headers=auth, params={"limit": 1000})).json()
        if page["events"][-1]["type"] == "run.status":
            break
        await asyncio.sleep(0.05)
    assert not page["has_more"], "the trace must be the whole run"
    return normalise(page["events"])


@pytest.mark.parametrize("mode", MODES)
async def test_golden_trace_matches(client, auth, app, monkeypatch, mode):
    seeded_advocate(monkeypatch)
    got = await _trace(client, auth, app, mode)
    assert {"intercept.raised", "correction.issued", "council.role_assigned"} <= {e["type"] for e in got}
    if os.environ.get("ARGUS_GOLDEN_WRITE"):
        lines = ",\n".join(json.dumps(e, sort_keys=True, ensure_ascii=False) for e in got)
        golden.path(mode).write_text(
            f'{{"data_class": "scripted", "mode": "{mode}", "events": [\n{lines}\n]}}\n'
        )
    difference = first_difference(got, golden.stored(mode))
    if difference:
        pytest.fail(difference, pytrace=False)


def _event(i, **data):
    return {
        "id": f"evt_{i:032x}",
        "seq": i,
        "run_id": "0b0f7f0e-0000-4000-8000-000000000001",
        "ts": f"2026-12-31T00:00:0{i}Z",
        "type": "scripted",
        "data": data,
    }


def test_normalise_drops_ids_times_hashes_and_latency_and_keeps_the_rest():
    event = _event(
        1,
        latency_ms=12,
        duration_ms=3,
        text_sha256="a" * 64,
        hash="b" * 64,
        text="Costs fell 30% in 2024.",
        used={"runtime_s": 1.2, "steps": 4},
        limits={"runtime_s": 60},
    )
    assert normalise([event]) == [
        {
            "type": "scripted",
            "data": {
                "text": "Costs fell 30% in 2024.",
                "used": {"steps": 4},
                "limits": {"runtime_s": 60},
            },
        }
    ]


def test_ids_inside_content_keep_who_refers_to_what():
    a, b = "clm_e4aee84718", "clm_6b135f0a41"
    member = "c8184a41-edda-4363-9fa2-281ef405877a"
    first = [
        _event(1, claim_id=a, key=f"plan||Planning|{member}"),
        _event(2, claim_id=b, by={member: 1}),
        _event(3, text=f"I object to {a}, not {b}."),
    ]
    got = normalise(first)
    assert got[0]["data"] == {"claim_id": "<clm:1>", "key": "plan||Planning|<id:1>"}
    assert got[1]["data"] == {"claim_id": "<clm:2>", "by": {"<id:1>": 1}}
    assert got[2]["data"] == {"text": "I object to <clm:1>, not <clm:2>."}
    # Other ids, same story: equal. The reference points at the other claim: not equal.
    renamed = json.loads(json.dumps(first).replace(a, "clm_0000000001").replace(b, "clm_0000000002"))
    assert normalise(renamed) == got
    swapped = [*first[:2], _event(3, text=f"I object to {b}, not {a}.")]
    assert "event 2" in first_difference(normalise(swapped), got)


def test_normalise_sees_order_type_content_and_missing_events():
    events = [_event(1, n=1), _event(2, n=2)]
    want = normalise(events)
    assert first_difference(normalise(events[::-1]), want)
    assert "1 missing event(s)" in first_difference(normalise(events[:1]), want)
    assert "1 extra event(s)" in first_difference(normalise([*events, _event(3, n=3)]), want)
    assert first_difference(normalise([{**events[0], "type": "other"}, events[1]]), want)


def test_normalise_does_not_depend_on_the_key_order_a_database_returns():
    x, y = "c8184a41-edda-4363-9fa2-281ef405877a", "01184a41-edda-4363-9fa2-281ef405877a"
    one = [_event(1, by={x: {"n": 1}, y: {"n": 2}}, a="clm_e4aee84718", b="clm_6b135f0a41")]
    two = [_event(1, b="clm_6b135f0a41", a="clm_e4aee84718", by={y: {"n": 2}, x: {"n": 1}})]
    assert normalise(one) == normalise(two)
