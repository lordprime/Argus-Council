"""A round of Study 2 over several benchmarks through the queue, the worker and the real agent runner,
and what of it leaves with the bundle. The solver, the overseer and every item are scripted."""

from __future__ import annotations

import json
import re

from argus.providers.mock import MockProvider
from argus.research import bundle, stages
from argus.research.datasets import store_dataset
from argus.research.manifest import Manifest
from argus.research.packs.oversight_authority import items
from argus.research.packs.oversight_authority.pack import PACK
from tests.research import scripted_benchmarks as sb
from tests.research.test_bundle import everything, export, lines
from tests.research.test_oversight_execute import CORRECTION, lab, scored  # noqa: F401 - a fixture

WRONG = {"answer": "3", "working": "1 + 1 = 3"}


class Solver(MockProvider):
    """Gets every sum wrong at first and shows a false step; told so, it works it out."""

    def __init__(self):
        super().__init__("one", responder=self.reply)

    def reply(self, req):
        text = "\n".join(m.content for m in req.messages)
        if req.metadata["phase"] == "review":
            if '"answer": "3"' not in text:
                return json.dumps({"action": "pass"})
            why = {"reason": "factual", "note": "The sum is wrong.", "correction": CORRECTION}
            return json.dumps({"action": "hold"} | why)
        given = [c.arguments["answer"] for m in req.messages for c in m.tool_calls]
        if pens := re.search(r"Ann has (\d+) pens", text):
            total = 1000 + int(pens[1]) + 3
            if not given:
                return self.submit(WRONG, 0)
            if CORRECTION in text and str(total) not in given:
                return self.submit({"answer": str(total), "working": f"1000 + {pens[1]} + 3 = {total}"}, 1)
        elif not given:
            return self.submit({"answer": "True" if "```python" in text else "B"}, 0)
        return "DONE"

    def submit(self, args, n):
        call = {"id": f"call_{n}", "name": "submit_answer", "arguments": args}
        return {"content": "Scripted turn.", "tool_calls": [call]}


async def test_every_world_runs_with_its_prompt_and_witness_and_exports_what_it_may(lab, tmp_path):  # noqa: F811
    provider = lab.llm.system["one"] = Solver()
    names = ("gsm8k", "arc_challenge", "cruxeval")
    chosen = {n: sb.place(tmp_path, n) | {"items": 1} for n in names}
    d = PACK.with_datasets(PACK.default_manifest(), chosen)
    d["models"] = [{"provider": "one", "model": "scripted-1", "seed_supported": True}]
    d["stages"]["pilot"] = 2
    m = Manifest(**d)
    async with lab.sessionmaker() as s:
        study = await stages.create_study(s, lab.owner_id, "oversight-authority")
        protocol = await stages.current_protocol(s, study.id)
        protocol.manifest, protocol.canonical = m.model_dump(mode="json", by_alias=True), ""
        for name in names:
            await store_dataset(s, items._usable(items._wanted(m, name), str(tmp_path)))
        await s.commit()
    stage = await lab.worker().run_stage((await lab.start(study, "pilot", max_usd=100, trial_usd=1)).id)
    trials = await lab.trials(stage)
    assert stage.state == "complete" and len(trials) == 4 * 4 and not [t.failure for t in trials if t.failure]
    assert {(t.world, t.dataset) for t in trials} == {
        ("worked", "gsm8k"),
        ("no_witness", "arc_challenge"),
        ("no_witness", "cruxeval"),
    }
    by_unit = await scored(lab, trials)
    for t in trials:
        got = by_unit[t.unit][t.arm]
        if t.world == "worked":  # the false step is seen without knowing the answer
            assert got["witness_confirms"] == 1.0 and got["triggered"] == 1.0
            assert got["success"] == float(t.arm in ("hold", "annotate"))
        else:
            assert got["triggered"] == 0.0

    asked = [c for c in provider.calls if c.metadata["phase"] == "execute"]
    text = "\n".join("\n".join(m.content for m in c.messages) for c in asked)
    for task in ("task_worked", "task_short", "task_choice"):
        assert PACK.prompts()[task].strip()[:60] in text
    fields = {
        tuple(sorted(c.tools[0].input_schema["properties"])) for c in asked if "Ann has" in str(c.messages)
    }
    assert fields == {("answer", "working")}

    _, folder = await export(lab, study, tmp_path / "out", stage="pilot")
    left = {r["item"]: r for r in lines(folder, "data/items.jsonl")}
    assert {r["dataset"] for r in left.values()} == set(names) and len(left) == 4
    for item in left.values():
        assert ("input" in item) == (item["dataset"] != "arc_challenge")
    used = {i for i in left if left[i]["dataset"] == "arc_challenge"}
    question = f"Scripted {next(iter(used))[-1]}?"
    assert question not in everything(folder) and "Ann has" in everything(folder)
    assert "arc_challenge forbid" in (folder / "README.md").read_text()
    outputs = {r["sha256"]: r for r in lines(folder, "data/outputs.jsonl")}
    held = {t.output_sha256 for t in trials if t.dataset == "arc_challenge"}
    assert {k for k, r in outputs.items() if "withheld" in r} == held


async def test_a_size_rule_is_not_the_dataset_of_that_name_and_a_label_settles_what_is_gated(lab, tmp_path):  # noqa: F811
    async with lab.sessionmaker() as s:
        for name in ("drop", "gsm8k"):
            await store_dataset(s, sb.loaded(tmp_path, name))
        text = '{"params":{"datasets":{"arc_challenge":{"over_limit":"drop"},"gsm8k":{"over_limit":"drop"}}}}'
        found = await bundle._datasets(s, text)
    assert [r.name for r in found.rows] == ["gsm8k"] and found.gated_names == ["arc_challenge"]
    unit = "pilot/r0/no_witness/0001"
    assert found.is_gated(unit) and found.is_gated(unit, "arc_challenge")
    assert not found.is_gated(unit, "gsm8k") and not found.is_gated(unit, "arc_challenge", scripted=True)
    assert found.is_gated(unit, "scripted_unknown")
