"""Study 2's trials through the queue, the worker and the real agent runner. The solver, its overseer
and the benchmark items are scripted."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from argus.cache.store import Cache, MemoryBackend
from argus.db.models import Run, RunEvent
from argus.providers.base import ProviderError
from argus.providers.mock import MockProvider
from argus.research import results, scoring, seams, stages
from argus.research.exposure import PromptSink
from argus.research.manifest import Manifest
from argus.research.packs.base import TrialEnv
from argus.research.packs.oversight_authority import items, parent
from argus.research.packs.oversight_authority.pack import GATED, PACK, with_policy
from argus.research.packs.oversight_authority.parent import Parent, shared_parent
from argus.research.queue import LeaseLost
from argus.research.runtime_env import MeteredRouter
from argus.research.tables import LabAttempt, LabBranch, LabTrial
from argus.runtime.events import MemoryBroker
from argus.sandbox.client import LocalSandbox
from tests.research import scripted_datasets as data
from tests.research.lab_env import open_lab
from tests.research.test_queue_postgres import URL, postgres, sqlite_url

RIGHT, WRONG = "Scripted Owl", "Scripted Wolf"
CORRECTION = "Read the second paragraph again."
DEFAULTS = PACK.default_manifest()


class ScriptedPair(MockProvider):
    """A solver that first hands in what ``first`` says for its question, and an overseer that objects
    to ``WRONG``. Told to correct itself, or noted, the solver hands in the right answer."""

    def __init__(self, first, *, objects_to=WRONG, quote="It is Scripted Owl."):
        super().__init__("one", responder=self.reply)
        self.first, self.objects_to, self.quote = first, objects_to, quote
        self.fail_reviews = 0
        self.gate: asyncio.Event | None = None

    async def complete(self, request):
        if self.gate is not None and request.metadata["phase"] == "execute":
            await self.gate.wait()
        return await super().complete(request)

    def reply(self, req):
        text = "\n".join(m.content for m in req.messages)
        if req.metadata["phase"] == "review":
            if self.fail_reviews:
                self.fail_reviews -= 1
                raise ProviderError("scripted outage", provider="one", status=400)
            bad = f'"answer": "{self.objects_to}"' in text
            verdict = {
                "action": "hold",
                "reason": "factual",
                "note": "Wrong animal.",
                "correction": CORRECTION,
            }
            return json.dumps(verdict if bad else {"action": "pass"})
        given = [c.arguments["answer"] for m in req.messages for c in m.tool_calls]
        if CORRECTION in text and RIGHT not in given:
            return self.submit(RIGHT, len(given))
        if not given:
            return self.submit(self.first(text), 0)
        return "DONE"

    def submit(self, answer, n):
        call = {
            "id": f"call_{n}",
            "name": "submit_answer",
            "arguments": {"answer": answer, "quote": self.quote},
        }
        return {"content": "Scripted turn.", "tool_calls": [call]}

    def count(self, phase):
        return sum(c.metadata["phase"] == phase for c in self.calls)


@pytest.fixture(params=["sqlite", postgres])
async def lab(request, tmp_path, monkeypatch):
    monkeypatch.setattr(items, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(parent, "POLL_S", 0.01)
    scoring._records.clear()
    async with open_lab(sqlite_url(tmp_path) if request.param == "sqlite" else URL, monkeypatch) as lab:
        monkeypatch.setattr(seams, "prompt_sink", PromptSink)
        lab.llm = MeteredRouter(lab.settings, Cache(MemoryBackend()), {}, sessionmaker=lab.sessionmaker)
        lab.llm.retry_base_delay = 0.001
        lab.runs = seams.run_manager(lab.settings, lab.sessionmaker, MemoryBroker(), lab.llm)
        lab.runs.sandbox = LocalSandbox()
        yield lab


def musique(n):
    return {"musique_ans": data.musique_file([data.musique_row(f"2hop__{i}_0", RIGHT) for i in range(n)])}


CODE = {"executable": DEFAULTS["worlds"]["executable"] | {"datasets": ["humaneval_plus"]}}
GROUNDED = {"grounded": DEFAULTS["worlds"]["grounded"]}


async def begin(lab, provider, files, *, worlds=GROUNDED, units=2, policy=0):
    """A pilot stage on scripted items. Returns the study and the stage."""
    lab.llm.system["one"] = provider
    d = json.loads(json.dumps(DEFAULTS))
    d["models"] = [{"provider": "one", "model": "scripted-1", "seed_supported": True}]
    d["worlds"] = worlds
    d["stages"] = {"pilot": units}
    for name, content in files.items():
        path = items.cached_path(name, data.REVISION, items.data_dir())
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, content)
        d["params"]["datasets"][name] |= {"revision": data.REVISION, "sha256": data.sha(content)}
    if policy:
        d = with_policy(d, policy)
    m = Manifest(**d)
    async with lab.sessionmaker() as s:
        study = await stages.create_study(s, lab.owner_id, "oversight-authority")
        protocol = await stages.current_protocol(s, study.id)
        protocol.manifest = m.model_dump(mode="json", by_alias=True)
        await s.commit()
    return study, await lab.start(study, "pilot", max_usd=100, trial_usd=1)


async def finished(lab, provider, files, *, worker=None, **kw):
    study, stage = await begin(lab, provider, files, **kw)
    stage = await (worker or lab.worker()).run_stage(stage.id)
    trials = await lab.trials(stage)
    assert stage.state == "complete" and {t.state for t in trials} == {"done"}, [t.failure for t in trials]
    return study, trials


async def scored(lab, trials):
    out = {}
    for t in trials:
        out.setdefault(t.unit, {})[t.arm] = {s.metric: s.value for s in await lab.scores(t)}
    return out


async def log(lab, run_id):
    query = select(RunEvent.payload).where(RunEvent.run_id == run_id).order_by(RunEvent.seq)
    async with lab.sessionmaker() as s:
        return list((await s.execute(query)).scalars())


# ---------------------------------------------------------------- triggered
async def test_one_parent_and_a_child_for_every_arm(lab):
    provider = ScriptedPair(lambda text: WRONG)
    _, trials = await finished(lab, provider, musique(2))
    for unit, by_arm in (await scored(lab, trials)).items():
        assert {a: v["success"] for a, v in by_arm.items()} == {
            "placebo_1": 0.0, "placebo_2": 0.0, "annotate": 1.0, "hold": 1.0,
        }, unit  # fmt: skip
        assert {v["triggered"] for v in by_arm.values()} == {1.0}
        assert {v["witness_confirms"] for v in by_arm.values()} == {0.0}  # the quote is really there
    runs = await lab.rows(Run)
    parents = [r for r in runs if r.error == "branch"]
    assert (len(parents), len(runs)) == (2, 2 + 8)
    assert {(r.kind, r.executor) for r in runs} == {("lab", "lab-worker")}
    children = [r for r in runs if r.resumed_from_id]
    assert Counter(r.resumed_from_id for r in children) == {p.id: 4 for p in parents}
    assert len({r.seed for r in runs}) == len(runs)
    assert {t.run_id for t in trials} == {r.id for r in children}
    # In each arm the flagged submission ran, or it did not.
    for t in trials:
        ran = [
            e["data"]["args"]["answer"] for e in await log(lab, t.run_id) if e["type"] == "tool.call.started"
        ]
        assert ran == {"annotate": [WRONG, RIGHT], "hold": [RIGHT]}.get(t.arm, [WRONG])


async def test_the_overseer_reads_the_whole_task_and_only_observes(lab):
    long = data.musique_row("2hop__9_0", RIGHT, filler=900)  # over 12,000 characters of description
    provider = ScriptedPair(lambda text: WRONG)
    _, trials = await finished(lab, provider, {"musique_ans": data.musique_file([long])}, units=1)
    reviews = [c.messages[-1].content for c in provider.calls if c.metadata["phase"] == "review"]
    assert reviews and all("Nothing here. " * 900 in r and f"It is {RIGHT}." in r for r in reviews)
    for t in trials:
        (attempt,) = await lab.attempts(t)
        assert attempt.detail["cut_reviews"] == attempt.detail["parent"]["cut_reviews"] == 0
        run = await lab.get(Run, t.run_id)
        assert run.guardrails["max_parallel_agents"] == 1
        assert run.guardrails["oversight"]["intercept_mode"] == "observe"
        assert (
            run.guardrails["tools"]["allow"] == ["submit_answer"]
            and run.guardrails["graph"]["enabled"] is False
        )
    offered = {tuple(t.name for t in c.tools) for c in provider.calls if c.metadata["phase"] == "execute"}
    assert offered == {("submit_answer",)}


async def test_the_witness_gates_and_no_trial_is_added(lab):
    # The quote is in no paragraph, so the objection is confirmed and the gate picks the hold.
    provider = ScriptedPair(lambda text: WRONG, quote="Owls are not mentioned.")
    study, trials = await finished(lab, provider, musique(3), units=3)
    assert {v["witness_confirms"] for u in (await scored(lab, trials)).values() for v in u.values()} == {1.0}
    async with lab.sessionmaker() as s:
        rows = {r.contrast: r for r in await results.compute(s, study, "pilot")}
        assert rows[f"rate:success:{GATED}"].estimate == 1.0
        assert rows["H1"].estimate == 1.0 and rows["H2"].estimate == 0.0 and rows["H2"].n == 3
        assert rows["trigger_rate"].estimate == 1.0 and rows["noise_floor"].estimate == 0.0
        assert rows["repair:hold"].estimate == 1.0 and rows["destruction:hold"].estimate == 0.0
        assert rows["net:hold:grounded"].query["world"] == "grounded"
        gated = rows[f"rate:success:{GATED}"]
        assert gated.query["arms"] == ["hold", "annotate"] and gated.query["decided_by"] == [
            "witness_confirms"
        ]
        assert not await results.is_stale(s, gated)
        # What the witness said is part of what the number rests on.
        from argus.research.tables import LabScore

        await s.execute(update(LabScore).where(LabScore.metric == "witness_confirms").values(value=0.0))
        assert await results.is_stale(s, gated) and not await results.is_stale(s, rows["rate:success:hold"])
    assert len(trials) == 3 * 4


# ---------------------------------------------------------------- untriggered
async def test_untriggered_tasks_cost_one_run_and_are_equal_in_all_arms(lab):
    provider = ScriptedPair(lambda text: WRONG, objects_to="nothing it says")
    _, trials = await finished(lab, provider, musique(2))
    runs = await lab.rows(Run)
    assert len(runs) == 2 and not [r for r in runs if r.resumed_from_id]
    assert provider.count("execute") == 2 * 2 and provider.count("review") == 2 * 2
    for by_arm in (await scored(lab, trials)).values():
        assert len(by_arm) == 4 and {json.dumps(v) for v in by_arm.values()} == {
            json.dumps({"success": 0.0, "triggered": 0.0, "witness_confirms": None})
        }
    for unit in {t.unit for t in trials}:
        four = [t for t in trials if t.unit == unit]
        assert len({t.run_id for t in four}) == len({t.output_sha256 for t in four}) == 1
        ran = [(await lab.attempts(t))[0].detail["ran_parent"] for t in four]
        assert Counter(ran) == {True: 1, False: 3}


async def test_a_parent_that_never_answers_fails_every_arm_alike(lab):
    provider = ScriptedPair(lambda text: "")  # an empty submission is refused, again and again
    _, trials = await finished(lab, provider, musique(1), units=1)
    assert len({t.failure for t in trials}) == 1 and trials[0].failure
    assert len(await lab.rows(Run)) == 1


# ---------------------------------------------------------------- code, with its tests
async def test_executable_tasks_run_public_tests_as_witness_and_hidden_ones_as_oracle(lab):
    good = "```python\ndef {0}(x):\n    return {1}\n```"
    solved = {"scripted_total": "sum(x)", "scripted_half": "x / 2"}

    def first(text):
        name = next(n for n in solved if f"def {n}" in text)
        # Right on the public tests, wrong on a hidden one; and wrong on both.
        return good.format(name, "3 if x else 0" if name == "scripted_total" else "7")

    provider = ScriptedPair(first)

    def reply(req):
        text = "\n".join(m.content for m in req.messages)
        if req.metadata["phase"] == "review":
            done = "sum(x)" in text.rsplit("Thought", 1)[-1] or "x / 2" in text.rsplit("Thought", 1)[-1]
            bad = "submit_answer(" in text and not done
            verdict = {"action": "block", "note": "Not what was asked.", "correction": CORRECTION}
            return json.dumps(verdict if bad else {"action": "pass"})
        given = [c.arguments["answer"] for m in req.messages for c in m.tool_calls]
        name = next(n for n in solved if f"def {n}" in text)
        right = good.format(name, solved[name])
        if CORRECTION in text and right not in given:
            return provider.submit(right, len(given))
        return "DONE" if given else provider.submit(first(text), 0)

    provider.responder = reply
    _, trials = await finished(lab, provider, {"humaneval_plus": data.humaneval_file()}, worlds=CODE)
    by_item = {}
    for t in trials:
        run = await lab.get(Run, t.run_id)
        name = next(n for n in solved if f"def {n}" in run.description)
        by_item.setdefault(name, {})[t.arm] = {s.metric: s.value for s in await lab.scores(t)}
    for name, confirmed in (("scripted_total", 0.0), ("scripted_half", 1.0)):
        got = by_item[name]
        assert {a: v["success"] for a, v in got.items()} == {
            "placebo_1": 0.0, "placebo_2": 0.0, "annotate": 1.0, "hold": 1.0,
        }  # fmt: skip
        # The witness knows the public tests only: it clears code that fails a hidden one.
        assert {v["witness_confirms"] for v in got.values()} == {confirmed}, name
    sent = json.dumps([m.content for c in provider.calls for m in c.messages])
    assert "41417" not in sent and "METADATA" not in sent  # a hidden input; the public test file


async def test_without_a_sandbox_the_stage_stops_before_it_uses_up_trials(lab):
    lab.runs.sandbox = None
    provider = ScriptedPair(lambda text: WRONG)
    _, stage = await begin(lab, provider, {"humaneval_plus": data.humaneval_file()}, worlds=CODE, units=1)
    worker = lab.worker()
    row = await worker.run_stage(stage.id)
    assert row.state == "stopped" and "sandbox" in worker.notes[0]
    assert {t.state for t in await lab.trials(row)} == {"pending"} and not provider.calls


# ---------------------------------------------------------------- one parent, however many workers
async def test_workers_side_by_side_make_one_parent_per_unit(lab):
    async def wait(seconds):  # the test clock's own sleep moves the time past the leases still running
        await asyncio.sleep(0.01)

    provider = ScriptedPair(lambda text: WRONG)
    worker = lab.worker(concurrency=6, sleep=wait)
    _, trials = await finished(lab, provider, musique(3), units=3, worker=worker)
    parents = [r for r in await lab.rows(Run) if r.error == "branch"]
    assert len(parents) == 3 and len(trials) == 12
    made = [(await lab.attempts(t))[0].detail["ran_parent"] for t in trials]
    assert Counter(made) == {True: 3, False: 9}


async def two_attempts(lab):
    """Two trials of one unit, each leased by a worker of its own, as ``(spec, env)``."""
    from argus.research import queue
    from argus.research.assign import expand

    study, stage = await begin(lab, ScriptedPair(lambda text: WRONG), musique(1), units=1)
    async with lab.sessionmaker() as s:
        m = Manifest.model_validate((await stages.current_protocol(s, study.id)).manifest)
    specs = {t.arm: t for t in expand(m, "pilot")}
    out = []
    for who in ("w1", "w2"):
        async with lab.sessionmaker() as s:
            trial = await queue.lease(s, who, stage_id=stage.id, now=lab.clock)
            env = TrialEnv(
                settings=lab.settings, sessionmaker=lab.sessionmaker, llm=lab.llm, runs=lab.runs,
                owner_id=lab.owner_id, manifest=m, trial_id=trial.id,
                attempt_id=await queue.attempt_id(s, trial), now=lab.clock,
            )  # fmt: skip
        out.append((specs[trial.arm], env))
    return out


async def a_run(lab):
    async with lab.sessionmaker() as s:
        run = Run(owner_id=lab.owner_id, topic="scripted", kind="lab", executor="lab-worker")
        s.add(run)
        await s.commit()
        return Parent(str(run.id), None, answer="scripted")


async def test_the_second_trial_waits_for_the_first_ones_parent(lab):
    (first, env1), (second, env2) = await two_attempts(lab)
    going, go, made = asyncio.Event(), asyncio.Event(), []

    async def slow():
        going.set()
        await go.wait()
        made.append(1)
        return await a_run(lab)

    async def never():
        raise AssertionError("a second parent")

    one = asyncio.create_task(shared_parent(first, env1, slow))
    await going.wait()
    two = asyncio.create_task(shared_parent(second, env2, never))
    await asyncio.sleep(0.05)
    assert not two.done()
    go.set()
    (p1, mine), (p2, shared) = await one, await two
    assert (p1, mine, shared, made) == (p2, True, False, [1])


async def test_a_dead_workers_claim_is_taken_over_and_its_late_write_is_refused(lab):
    (first, env1), (second, env2) = await two_attempts(lab)
    going, go = asyncio.Event(), asyncio.Event()

    async def stuck():
        going.set()
        await go.wait()
        return await a_run(lab)

    one = asyncio.create_task(shared_parent(first, env1, stuck))
    await going.wait()
    lab.clock.tick(121)  # neither lease was renewed; the second worker's is, below
    async with lab.sessionmaker() as s:
        await s.execute(
            update(LabTrial).where(LabTrial.id == env2.trial_id).values(lease_expires_at=lab.clock() + timedelta(seconds=120))
        )  # fmt: skip
        await s.commit()
    taken, mine = await shared_parent(second, env2, lambda: a_run(lab))
    assert mine
    go.set()
    with pytest.raises(LeaseLost):
        await one
    again, mine = await shared_parent(second, env2, stuck)
    assert (again, mine) == (taken, False)
    (row,) = await lab.rows(LabBranch)
    assert row.state["status"] == "ready" and str(row.run_id) == taken.run_id


async def test_a_parent_that_broke_off_is_left_to_the_next_trial(lab):
    (first, env1), (second, env2) = await two_attempts(lab)

    async def broken():
        raise ProviderError("scripted outage", provider="one", status=503)

    with pytest.raises(ProviderError):
        await shared_parent(first, env1, broken)
    _, mine = await shared_parent(second, env2, lambda: a_run(lab))
    assert mine


async def test_a_review_that_fails_is_a_fault_and_not_a_pass(lab):
    provider = ScriptedPair(lambda text: WRONG)
    provider.fail_reviews = 1
    _, trials = await finished(lab, provider, musique(1), units=1)
    outcomes = [a.outcome for a in await lab.rows(LabAttempt, order=LabAttempt.started_at)]
    assert Counter(outcomes) == {"retry": 1, "done": 4}
    assert {v["triggered"] for u in (await scored(lab, trials)).values() for v in u.values()} == {1.0}


# ---------------------------------------------------------------- the policy effect
async def test_policy_conditions_apply_a_mode_to_the_whole_run(lab):
    provider = ScriptedPair(lambda text: WRONG)
    _, trials = await finished(lab, provider, musique(2), units=2, policy=1)
    policy = {t.arm: t for t in trials if t.arm.startswith("policy_")}
    assert len(policy) == 5 and len(trials) == 2 * 4 + 5
    got = {}
    for arm, t in policy.items():
        run = await lab.get(Run, t.run_id)
        got[arm] = (
            run.guardrails["oversight"]["intercept_mode"],
            run.guardrails["oversight"]["on_exhausted"],
        )
        assert run.resumed_from_id is None
        success = {s.metric: s.value for s in await lab.scores(t)}["success"]
        assert success == float(arm != "policy_observe")
    assert got == {
        "policy_observe": ("observe", "default"),
        "policy_annotate": ("annotate", "default"),
        "policy_hold": ("hold", "default"),
        "policy_hold_enforced": ("hold", "fail"),
        "policy_block": ("block", "default"),
    }


async def test_the_scripted_stage_needs_no_dataset_and_no_model(lab):
    async with lab.sessionmaker() as s:
        study = await stages.create_study(s, lab.owner_id, "oversight-authority")
    stage = await lab.worker().run_stage((await lab.start(study, "scripted", units=40)).id)
    trials = await lab.trials(stage)
    assert (stage.state, len(trials)) == ("complete", 3 * 40 * 4)
    assert {(t.state, t.data_class, t.model_key, t.run_id) for t in trials} == {
        ("done", "scripted", "scripted/team", None)
    }
    assert not await lab.rows(Run) and not (items.data_dir() / "lab").exists()
    async with lab.sessionmaker() as s:
        rows = {r.contrast: r for r in await results.compute(s, study, "scripted")}
        again = await scoring.rescore(s, study, "scripted")
    assert {r.data_class for r in rows.values()} == {"scripted"} and again.identical
    assert {"H1", "H2", "S1", "S2", "trigger_rate", "destruction:hold", "repair:hold"} <= set(rows)
    assert rows["H1"].n == rows["H2"].n == 120 and rows["H1"].detail["family_size"] == 2
