"""Downloads from the command line and over HTTP. No test reaches a network: the sources are stubs that
send scripted rows."""

from __future__ import annotations

import asyncio
import dataclasses
import re
import threading

import httpx
import pytest

from argus.core.config import Settings
from argus.research import cli
from argus.research.datasets import registry
from argus.research.datasets.registry import ENTRIES, cached_path, entry
from tests.research import scripted_benchmarks as sb
from tests.research import scripted_datasets as data
from tests.research.lab_app import open_site
from tests.research.lab_env import sqlite_url


class Source:
    """Every address of the catalogue, answered with scripted content, or with an error."""

    def __init__(self, monkeypatch) -> None:
        self.asked: list[str] = []
        self.broken: dict[str, int] = {}  # name -> HTTP status
        self.gate = threading.Event()
        self.gate.set()
        self.content: dict[str, tuple[str, bytes]] = {}
        for name, make in sb.FILES.items():
            e, made = entry(name), make()
            if e.url:
                self.content[e.url] = (name, made)
            self.content |= {url: (name, made[file]) for file, url in e.files}
        self.content[entry("musique_ans").url] = ("musique_ans", data.musique_file())
        self.content[entry("mmlu_pro").url] = ("mmlu_pro", data.parquet_file(data.SCRIPTED_MMLU))
        for name in ("humaneval_plus", "mbpp_plus"):
            self.content[entry(name).url] = (name, data.humaneval_file())
        for name in list(ENTRIES):  # the scripted content is not what the checksums are of
            if name != "gsm8k":
                monkeypatch.setitem(ENTRIES, name, dataclasses.replace(entry(name), sha256=None))
        real = httpx.Client
        monkeypatch.setattr(
            registry.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(self.answer))
        )

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(str(request.url))
        assert self.gate.wait(10)
        name, content = self.content[str(request.url)]
        return httpx.Response(self.broken.get(name, 200), content=content)


@pytest.fixture
def source(monkeypatch):
    return Source(monkeypatch)


# ------------------------------------------------------------------ the command
@pytest.fixture
def lab(tmp_path, monkeypatch, capsys):
    settings = Settings(
        env="test",
        database_url=sqlite_url(tmp_path),
        secret_key="test-secret-key-long-enough-1234567890",
        data_dir=str(tmp_path / "data"),
        model_price_feed_url="",
    )
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "configure_logging", lambda *a: None)

    def call(*args):
        code = cli.main(["datasets", *args])
        out = capsys.readouterr()
        return code, out.out + out.err

    call.data_dir = settings.data_dir
    return call


def test_one_command_fetches_every_open_benchmark_of_a_study(lab, source):
    source.broken = {"boolq": 403}
    code, out = lab("fetch", "--study", "oversight-authority")
    said = {line.split(":")[0]: line for line in out.splitlines() if not line.startswith(" ")}
    names = {e.name for e in registry.for_study("oversight-authority")}
    assert names <= set(said) and code == 1
    assert "failed. the source answered HTTP 403" in said["boolq"]
    assert "failed" in said["gsm8k"] and "is not the checksum known" in said["gsm8k"]
    assert "by hand" in said["gpqa"] and "gpqa_diamond.csv" in said["gpqa"]
    assert "Not fetched: gsm8k, boolq" in out  # and everything after them was fetched all the same
    done = {n for n, line in said.items() if re.search(r": done, [\d,]+ bytes, [0-9a-f]{64}, ", line)}
    assert done == names - {"boolq", "gsm8k", "gpqa"}
    kept = cached_path("squad", entry("squad").revision, lab.data_dir)
    digest = data.sha(kept.read_bytes())
    assert f'params.datasets.squad.sha256 = "{digest}"' in out
    assert not cached_path("gsm8k", entry("gsm8k").revision, lab.data_dir).exists()

    source.asked.clear()
    code, out = lab("fetch", "squad", "bbh")
    assert code == 0 and out.count("already here") == 2 and source.asked == []


def test_a_known_checksum_is_said_to_match(lab, source, monkeypatch):
    fitting = dataclasses.replace(entry("squad"), sha256=data.sha(sb.squad()))
    monkeypatch.setitem(ENTRIES, "squad", fitting)
    code, out = lab("fetch", "squad")
    assert code == 0 and "matches the known checksum" in out and "params.datasets" not in out


def test_fetch_wants_to_know_what_and_refuses_what_it_does_not_know(lab, source):
    assert lab("fetch")[0] == 1 and "--study KEY, or --all" in lab("fetch")[1]
    code, out = lab("fetch", "scripted_unknown")
    assert code == 1 and "No dataset named" in out
    assert "one dataset at a time" in lab("fetch", "squad", "--revision", "x")[1]
    assert "one at a time" in lab("pin", "squad", "svamp")[1]
    code, out = lab("fetch", "--all")
    assert "realmistake: by hand" in out and "team_fdr_worlds" not in out


def test_the_list_shows_worlds_and_on_request_what_was_left_out(lab, source):
    lab("fetch", "svamp")
    code, out = lab("list")
    assert code == 0 and re.search(r"svamp .*worked, witness shown_working .*on this machine", out)
    assert re.search(r"gpqa .*by hand only", out) and "swe_bench" not in out
    out = lab("list", "--all")[1]
    assert "Left out, and why:" in out and "swe_bench: Is scored in Docker" in out


# ------------------------------------------------------------------ over HTTP
@pytest.fixture
async def site(settings, monkeypatch, source):
    async with open_site(settings, monkeypatch) as s:
        yield s


JOB = {
    "name": "squad",
    "state": "done",
    "bytes": len(sb.squad()),
    "total": len(sb.squad()),
    "sha256": data.sha(sb.squad()),
    "known": None,
    "error": None,
}


async def job(site, name):
    await site.app.state.lab_fetches.settled()
    return {j["name"]: j for j in (await site.get("/datasets/fetch"))["jobs"]}[name]


async def test_a_download_over_http_from_start_to_the_list(site, source):
    before = {d["name"]: d for d in (await site.get("/datasets"))["datasets"]}["squad"]
    assert (before["world"], before["witness"]) == ("grounded", "quoted_span")
    assert (before["on_machine"], before["bytes"], before["fetchable"]) == (False, None, True)
    assert (await site.get("/datasets/fetch"))["jobs"] == []

    source.gate.clear()
    (first,) = (await site.post("/datasets/squad/fetch", status=202))["jobs"]
    (second,) = (await site.post("/datasets/squad/fetch", status=202))["jobs"]
    assert first["state"] in ("waiting", "running") and second["state"] in ("waiting", "running")
    assert first["finished_at"] is None and first["sha256"] is None
    source.gate.set()
    done = await job(site, "squad")
    assert done.pop("started_at") <= done.pop("finished_at") and done == JOB
    assert len(source.asked) == 1  # one download, however often it was asked for
    after = {d["name"]: d for d in (await site.get("/datasets"))["datasets"]}["squad"]
    assert (after["on_machine"], after["bytes"]) == (True, JOB["bytes"])

    await site.post("/datasets/squad/fetch", status=202)  # here already: checked again, not fetched again
    assert (await job(site, "squad"))["state"] == "done" and len(source.asked) == 1


async def test_what_cannot_be_downloaded_says_why(site, source):
    source.broken = {"boolq": 403}
    for name in ("boolq", "gsm8k", "gpqa"):
        await site.post(f"/datasets/{name}/fetch", status=202)
    found = await job(site, "boolq")
    assert found["state"] == "failed" and "HTTP 403" in found["error"] and found["finished_at"]
    found = await job(site, "gsm8k")
    assert (found["state"], found["known"]) == ("failed", False) and "was not kept" in found["error"]
    found = await job(site, "gpqa")
    assert found["state"] == "by_hand" and "Accept its terms" in found["error"]
    await site.post("/datasets/scripted_unknown/fetch", status=404)
    await site.post("/datasets/team_fdr_worlds/fetch", status=409)


async def test_all_open_benchmarks_of_a_study_with_one_call(site, source):
    study = await site.post("/studies", {"pack": "oversight_authority"}, status=201)
    await site.post(f"/studies/{study['id']}/datasets/fetch", status=404, auth=site.other)
    await site.post("/datasets/svamp/fetch", status=202)
    await job(site, "svamp")
    jobs = (await site.post(f"/studies/{study['id']}/datasets/fetch", status=202))["jobs"]
    wanted = {e.name for e in registry.for_study("oversight-authority") if e.fetchable} - {"svamp"}
    assert {j["name"] for j in jobs} == wanted
    await site.app.state.lab_fetches.settled()
    states = {j["name"]: j["state"] for j in (await site.get("/datasets/fetch"))["jobs"]}
    assert states.pop("gsm8k") == "failed" and set(states.values()) == {"done"}
    assert set(states) == wanted - {"gsm8k"} | {"svamp"}


async def test_reading_is_open_to_a_signed_in_user_and_fetching_needs_the_scope(site):
    made = await site.client.post(
        "/api/v1/auth/api-keys", json={"name": "scripted reader", "scopes": ["read"]}, headers=site.auth
    )
    assert made.status_code == 201, made.text
    reader = {"X-API-Key": made.json()["key"]}
    assert (await site.get("/datasets/fetch", auth=reader))["jobs"] == []
    await site.post("/datasets/squad/fetch", status=403, auth=reader)
    await site.get("/datasets/fetch", auth={"Authorization": ""}, status=401)


async def test_only_so_many_downloads_run_at_once(source, tmp_path):
    from argus.research.datasets.jobs import Fetches

    source.gate.clear()
    fetches = Fetches(slots=2)
    names = ["squad", "svamp", "drop", "pubmedqa"]
    fetches.start(names, str(tmp_path))
    async with asyncio.timeout(10):
        while sum(j.state == "running" for j in fetches.jobs.values()) < 2:  # noqa: ASYNC110 - set in threads
            await asyncio.sleep(0.001)
    assert [j.state for j in fetches.jobs.values()].count("waiting") == 2
    source.gate.set()
    await fetches.settled()
    assert [fetches.jobs[n].state for n in names] == ["done"] * 4
