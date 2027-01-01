// Many datasets, several rounds, correlations and the plan file on the Lab's pages: what each says in
// every state, what it sends, and what it refuses to show or to do.

import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { chartSvg } from "@/components/lab/exportSvg";
import { downloadText } from "@/features/insights/logic";
import {
  canDownload, caretAt, coarseStep, confirmRoundsNote, corr, correlationGrid, correlationViews, datasetSplits, fetchText, fileSize, groupResults, heterogeneityText, jitter, onlyZeroOne, pairsOf, planProblems,
  rateSplits, roundsLabel, roundsLeft, sortProblems,
} from "@/features/lab/logic";
import type { StageInfo } from "@/features/lab/types";
import { ApiError } from "@/lib/api";
import { useToasts } from "@/stores/toast";

import { calls, fail, mockApi, renderLab, resetScreen, screenWidth, signIn, study, where } from "./labPage";
import {
  scriptedConfirmRunning, scriptedCorrelations, scriptedDatasetRows, scriptedDatasets, scriptedFrozen, scriptedFrozenProtocol, scriptedJob, scriptedMeasures, scriptedPlan, scriptedPlanCheck,
  scriptedPlanText, scriptedPoints, scriptedPreview, scriptedProtocol, scriptedReport, scriptedManifest, scriptedResults, scriptedSeries, scriptedSeriesConfirm, scriptedSeriesDone, scriptedSeriesResults,
  scriptedStage,
} from "./scriptedLab";

vi.setConfig({ testTimeout: 20_000 });
vi.mock("@/features/insights/logic", async (orig) => ({ ...(await orig<typeof import("@/features/insights/logic")>()), downloadText: vi.fn() }));

beforeEach(() => {
  screenWidth(1440);
  signIn();
  vi.mocked(downloadText).mockClear();
  useToasts.setState({ toasts: [] });
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  resetScreen();
  delete document.documentElement.dataset.theme;
});

type Spy = ReturnType<typeof mockApi>;
const sent = (spy: Spy, method: string, part: string, i = 0) => JSON.parse(String(calls(spy, method, part)[i]![1]!.body)) as unknown;
const card = async (name: string | RegExp) => (await screen.findByRole("heading", { name })).closest("section")!;
const row = (name: string | RegExp) => screen.getByRole("row", { name });

describe("Benchmarks", () => {
  const open = async (over = {}) => {
    const spy = mockApi(over);
    renderLab("/lab/benchmarks");
    await screen.findByRole("heading", { name: "Code with tests" });
    return spy;
  };

  it("groups the datasets by kind of task and filters them", async () => {
    await open();
    expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual([
      "Code with tests", "Answers from a text", "Worked numbers", "No check possible: advice only", "Generated, no benchmark",
    ]);
    expect(screen.getByText("3 of 8 datasets on this server.")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Kind of task"), "worked");
    expect(screen.getAllByRole("heading", { level: 2 })).toHaveLength(1);
    await userEvent.selectOptions(screen.getByLabelText("On this server"), "here");
    expect(screen.getByText("No datasets match these filters.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.getAllByRole("heading", { level: 2 })).toHaveLength(5);
  });

  it("downloads one dataset, shows its progress while the job runs, then the list again", async () => {
    const jobs = [scriptedJob("scripted_numbers"), scriptedJob("scripted_numbers", { state: "done", bytes: 5_000_000, sha256: "5c219ed0".repeat(8), known: true, finished_at: "2026-12-01T09:01:00Z" })];
    let asked = 0;
    const spy = await open({
      "POST /datasets/scripted_numbers/fetch": { jobs: [scriptedJob("scripted_numbers", { state: "waiting", bytes: 0 })] },
      "GET /datasets/fetch": () => ({ jobs: asked++ === 0 ? [] : [jobs[Math.min(asked - 2, 1)]] }),
    });
    const lists = calls(spy, "GET", "/research/datasets").filter(([u]) => String(u).endsWith("/datasets")).length;
    await userEvent.click(screen.getByRole("button", { name: "Download: scripted_numbers" }));
    const bar = await screen.findByRole("progressbar", { name: "Download of scripted_numbers" });
    await waitFor(() => expect(bar).toHaveAttribute("aria-valuenow", "40"));
    expect(row(/^scripted_numbers/)).toHaveTextContent("2.0 MB of 5.0 MB");
    await waitFor(() => expect(screen.queryByRole("progressbar")).not.toBeInTheDocument(), { timeout: 4000 });
    await waitFor(() => expect(calls(spy, "GET", "/research/datasets").filter(([u]) => String(u).endsWith("/datasets")).length).toBeGreaterThan(lists));
  });

  it("downloads every open one through the study, or by name when there is no study yet", async () => {
    const spy = await open({ "POST /studies/s3/datasets/fetch": { jobs: [] } });
    await userEvent.click(await screen.findByRole("button", { name: "Download all open ones for Study 2 (4)" }));
    await waitFor(() => expect(calls(spy, "POST", "/studies/s3/datasets/fetch")).toHaveLength(1));
    vi.restoreAllMocks();
    document.body.innerHTML = "";
    const alone = await open({ "GET /studies": { studies: [] }, ...Object.fromEntries(["scripted_code_large", "scripted_text_no_checksum", "scripted_numbers", "scripted_choice"].map((n) => [`POST /datasets/${n}/fetch`, { jobs: [scriptedJob(n)] }])) });
    const all = await screen.findByRole("button", { name: "Download all open ones for Study 2 (4)" });
    await waitFor(() => expect(all).toBeEnabled());
    await userEvent.click(all);
    await waitFor(() => expect(calls(alone, "POST", "/fetch")).toHaveLength(4));
  });

  it("says why a download failed, and what a person has to do for a gated one", async () => {
    await open({ "GET /datasets/fetch": { jobs: [scriptedJob("scripted_choice", { state: "failed", error: "The source answered 503." })] } });
    const failed = row(/^scripted_choice/);
    expect(await within(failed).findByRole("alert")).toHaveTextContent("The download failed. The source answered 503.");
    expect(within(failed).getByRole("button", { name: "Try again: scripted_choice" })).toBeInTheDocument();
    const gated = row(/^ReaLMistake/);
    expect(gated).toHaveTextContent(/accept the terms/);
    expect(gated).toHaveTextContent("argus-lab datasets pin ReaLMistake --file PATH");
    expect(within(gated).queryByRole("button")).not.toBeInTheDocument();
    expect(within(gated).getByRole("link", { name: /Open the source/ })).toHaveAttribute("href", "https://example.org/scripted");
  });

  it("gives the checksum of a dataset seen for the first time, to copy into the protocol", async () => {
    const copy = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", Object.assign(Object.create(navigator) as Navigator, { clipboard: { writeText: copy } }));
    const sum = "ab12cd34".repeat(8);
    await open({
      "GET /datasets": { datasets: scriptedDatasets.map((d) => (d.name === "scripted_text_no_checksum" ? { ...d, on_machine: true, bytes: 640 } : d)) },
      "GET /datasets/fetch": { jobs: [scriptedJob("scripted_text_no_checksum", { state: "done", sha256: sum, known: null })] },
    });
    const seen = row(/^scripted_text_no_checksum/);
    expect(await within(seen).findByText(sum)).toBeInTheDocument();
    expect(seen).toHaveTextContent("The protocol must name this checksum before a stage runs.");
    await act(async () => { within(seen).getByRole("button", { name: /Copy checksum/ }).click(); });
    expect(copy).toHaveBeenCalledWith(sum);
    expect(row(/^scripted_code Aon|^scripted_code A/)).toHaveTextContent("Checksum known: 5c219ed05c21");
    vi.unstubAllGlobals();
  });

  it("has no buttons for an account that cannot write", async () => {
    signIn({ role: "viewer" });
    await open({ "GET /datasets/fetch": { jobs: [scriptedJob("scripted_numbers", { state: "failed", error: "x" })] } });
    expect(await screen.findByText(/The download failed/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Download|Try again/ })).not.toBeInTheDocument();
  });

  it("folds each dataset into one column on a phone", async () => {
    screenWidth(390);
    await open({ "GET /datasets/fetch": { jobs: [scriptedJob("scripted_numbers")] } });
    const bar = await screen.findByRole("progressbar", { name: "Download of scripted_numbers" });
    expect(bar.closest("th")).toBeInTheDocument(); // under the name, not beside it
  });

  it("knows what can be downloaded, and says sizes plainly", () => {
    const by = (n: string) => scriptedDatasets.find((d) => d.name === n)!;
    expect(canDownload(by("scripted_numbers"))).toBe(true);
    expect(canDownload(by("ReaLMistake"))).toBe(false);
    expect(canDownload(by("scripted_code"))).toBe(false);
    expect(canDownload(by("Generated test worlds"))).toBe(false);
    expect([900, 1250, 999_600, 12_300_000, null].map(fileSize)).toEqual(["900 B", "1.3 kB", "1.0 MB", "12 MB", "-"]);
    expect(fetchText(scriptedJob("x", { total: null }))).toBe("2.0 MB so far");
  });
});

describe("Starting rounds", () => {
  const smoke = scriptedStage({ stage: "smoke", data_class: "pilot", planned: 10, done: 10 });
  const rounds = async (n: string) => {
    const box = await screen.findByLabelText("Rounds");
    await userEvent.clear(box);
    if (n) await userEvent.type(box, n);
    return box;
  };

  it("keeps one round as it was, and asks for no preview", async () => {
    const spy = mockApi({ ...study([scriptedStage()]), "POST /studies/s1/stages/scripted/start": scriptedStage({ repeat: 1 }) });
    renderLab("/lab/studies/s1/trials");
    expect(await screen.findByLabelText("Rounds")).toHaveValue("1");
    await userEvent.click(screen.getByRole("radio", { name: "Scripted" }));
    await userEvent.click(await screen.findByRole("button", { name: "Start scripted stage, no cost" }));
    await waitFor(() => expect(calls(spy, "POST", "/stages/scripted/start")).toHaveLength(1));
    expect(calls(spy, "POST", "/rounds")).toHaveLength(0);
  });

  it("previews several rounds with two caps, says what they are good for, and starts once per key", async () => {
    let tries = 0;
    const spy = mockApi({
      ...study([scriptedStage(), smoke]),
      "POST /studies/s1/rounds/preview": (init: RequestInit) => ({ ...scriptedPreview(JSON.parse(String(init.body))), estimate: { usd: 12, basis: "the smoke stage's cost per trial" }, cap_usd: 20 }),
      "POST /studies/s1/rounds": () => (++tries === 1 ? fail(502, "bad_gateway", "Bad gateway") : scriptedSeries()),
    });
    renderLab("/lab/studies/s1/trials");
    await rounds("3");
    expect(await screen.findByText("144 trials in all")).toBeInTheDocument();
    expect(screen.getByText("Rounds show how much the result moves. They do not make the sample larger.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("All rounds together, USD"), "15");
    await userEvent.type(screen.getByLabelText("Each round, USD (optional)"), "5");
    const start = screen.getByRole("button", { name: "Start 3 rounds, about $12.00, cap $15.00" });
    await waitFor(() => expect(start).toBeEnabled());
    await userEvent.click(start);
    expect(await screen.findByText("The rounds did not start")).toBeInTheDocument();
    await userEvent.click(start);
    const starts = () => calls(spy, "POST", "/rounds").filter(([u]) => String(u).endsWith("/rounds"));
    await waitFor(() => expect(starts()).toHaveLength(2));
    const keys = starts().map(([, i]) => new Headers(i!.headers).get("Idempotency-Key"));
    expect(keys[0]).toBeTruthy();
    expect(keys[1]).toBe(keys[0]);
    expect(JSON.parse(String(starts()[0]![1]!.body))).toEqual({ stage: "pilot", rounds: 3, max_usd: 15, round_usd: 5 });
  });

  it("calls the first confirmatory round the test and the others replications", async () => {
    mockApi(study([scriptedStage(), smoke], scriptedFrozen));
    renderLab("/lab/studies/s1/trials");
    await userEvent.click(await screen.findByRole("radio", { name: "Confirmatory" }));
    await rounds("4");
    expect(await screen.findByText("Round 1 is the registered test. Rounds 2 to 4 are replications.")).toBeInTheDocument();
    expect(screen.getByText(/There is no basis for a cost estimate yet/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Units per world")).not.toBeInTheDocument();
  });

  it("refuses a number that is no count of rounds, and shows what stands in the way", async () => {
    mockApi({ ...study([scriptedStage(), smoke]), "POST /studies/s1/rounds/preview": { ...scriptedPreview({ stage: "pilot", rounds: 2 }), can_start: false, reasons: [{ code: "check_failed", text: "Check C10 failed.", check_id: "C10" }] } });
    renderLab("/lab/studies/s1/trials");
    await rounds("0");
    expect(screen.getByText("Enter a whole number from 1 to 100.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Start/ })).not.toBeInTheDocument();
    await rounds("101");
    expect(screen.getByText("Enter a whole number from 1 to 100.")).toBeInTheDocument();
    await rounds("2");
    expect(await screen.findByText("These rounds of the pilot cannot start yet")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open check C10" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Start/ })).not.toBeInTheDocument();
  });

  it("offers nothing to start to an account that cannot write", async () => {
    signIn({ role: "viewer" });
    mockApi({ ...study([scriptedStage()]), "GET /studies/s1/rounds": { series: [scriptedSeries()] } });
    renderLab("/lab/studies/s1/trials");
    await screen.findByRole("heading", { name: "Rounds" });
    expect(screen.queryByRole("heading", { name: "Run a stage" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Stop|^Add|^Continue/ })).not.toBeInTheDocument();
  });

  it("writes the labels and notes", () => {
    const p = scriptedPreview({ stage: "pilot", rounds: 2 });
    expect(roundsLabel("scripted", 5, p, null)).toBe("Start 5 rounds, no cost");
    expect(roundsLabel("pilot", 2, p, null)).toBe("Start 2 rounds, no cap set");
    expect(confirmRoundsNote(2)).toBe("Round 1 is the registered test. Round 2 is a replication.");
    expect(roundsLeft(scriptedSeries())).toBe("Rounds 4 and 5 have not started.");
    expect(roundsLeft(scriptedSeries({ rounds: 9 }))).toBe("Rounds 4 to 9 have not started.");
    expect(roundsLeft(scriptedSeriesDone)).toBe("");
  });
});

describe("Rounds panel", () => {
  const running: StageInfo[] = [scriptedStage(), scriptedStage({ repeat: 1 }), scriptedStage({ repeat: 2, state: "running", done: 20 })];
  const show = async (series = scriptedSeries(), over = {}) => {
    const spy = mockApi({ ...study(running), "GET /studies/s1/rounds": { series: [series] }, "POST /rounds/q1/stop": scriptedSeries({ state: "stopping" }), "POST /rounds/q2/resume": scriptedSeriesConfirm, ...over });
    renderLab("/lab/studies/s1/trials");
    await screen.findByRole("heading", { name: "Rounds" });
    return spy;
  };

  it("has a row for each round with its state in words, its trials and its class, and stops in two ways", async () => {
    const spy = await show();
    const table = screen.getByRole("table", { name: "Rounds of Scripted stage, 5 rounds" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((r) => r.textContent)).toEqual([expect.stringMatching(/Round 1.*complete.*48 of 48.*Scripted data/), expect.stringMatching(/Round 2.*complete/), expect.stringMatching(/Round 3.*running.*20 of 48/)]);
    expect(within(rows[2]!).getByRole("link", { name: "Round 3" })).toHaveAttribute("href", "/lab/studies/s1/trials?stage=scripted&repeat=2");
    expect(screen.getByText("Rounds 4 and 5 have not started.")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Run a stage" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Stop after this round" }));
    await waitFor(() => expect(calls(spy, "POST", "/stop")).toHaveLength(1));
    expect(sent(spy, "POST", "/stop")).toEqual({ after_round: true });
    await userEvent.click(screen.getByRole("button", { name: "Stop now" }));
    await waitFor(() => expect(calls(spy, "POST", "/stop")).toHaveLength(2));
    expect(sent(spy, "POST", "/stop", 1)).toEqual({ after_round: false });
  });

  it("asks for the stages again when a round it lists is not among them", async () => {
    const spy = await show(scriptedSeries(), study([scriptedStage()]));
    await waitFor(() => expect(calls(spy, "GET", "/studies/s1").filter(([u]) => String(u).endsWith("/studies/s1")).length).toBeGreaterThan(1));
  });

  it("continues stopped rounds, with a new cap where the money ran out", async () => {
    const spy = await show(scriptedSeriesConfirm, study([scriptedStage({ stage: "confirm", data_class: "confirmatory" }), scriptedStage({ stage: "replicate", data_class: "replication", state: "stopped" })], scriptedFrozen));
    expect(screen.getByText("Stopped: the cap for all rounds is reached.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("New cap for all rounds, USD"), "25");
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(calls(spy, "POST", "/resume")).toHaveLength(1));
    expect(sent(spy, "POST", "/resume")).toEqual({ max_usd: 25 });
    // The stopped round is not offered a second time, where the later rounds would be left out.
    expect(screen.getByText(/Continue it under Rounds/)).toBeInTheDocument();
  });

  it("adds rounds in a dialog that wants a reason once the protocol is frozen", async () => {
    const spy = await show(scriptedSeriesConfirm, { ...study([scriptedStage({ stage: "confirm", data_class: "confirmatory" })], scriptedFrozen), "POST /rounds/q2/add": scriptedSeriesConfirm });
    await userEvent.click(screen.getByRole("button", { name: "Add rounds" }));
    const dialog = await screen.findByRole("dialog", { name: "Add rounds" });
    expect((await axe.run(dialog)).violations.map((v) => v.id)).toEqual([]);
    const many = within(dialog).getByLabelText("How many");
    await userEvent.clear(many);
    await userEvent.type(many, "97");
    expect(within(dialog).getByText("Enter a whole number from 1 to 96.")).toBeInTheDocument();
    await userEvent.clear(many);
    await userEvent.type(many, "2");
    await userEvent.type(within(dialog).getByLabelText("Extra cap, USD (optional)"), "5");
    await userEvent.click(within(dialog).getByRole("button", { name: "Add rounds" }));
    expect(within(dialog).getByText("Give the reason.")).toBeInTheDocument();
    expect(calls(spy, "POST", "/add")).toHaveLength(0);
    await userEvent.type(within(dialog).getByLabelText("Why"), "Scripted reason");
    await userEvent.click(within(dialog).getByRole("button", { name: "Add rounds" }));
    await waitFor(() => expect(calls(spy, "POST", "/add")).toHaveLength(1));
    expect(sent(spy, "POST", "/add")).toEqual({ rounds: 2, max_usd: 15, reason: "Scripted reason" }); // the $10 there is, and 5 more
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });
});

describe("Results by dataset", () => {
  const withSplit = { "GET /studies/s1/results": scriptedResults({ results: [...scriptedResults().results, ...scriptedDatasetRows] }) };

  it("draws a row per dataset and the overall one, with the test in words, and keeps them out of the comparisons", async () => {
    mockApi(withSplit);
    renderLab("/lab/studies/s1/results");
    const split = await card("H1. B above A on any false finding, by dataset");
    expect(split).toHaveTextContent("The effect differs between datasets, p 0.020. This split is descriptive.");
    expect(within(split).getByRole("img")).toHaveTextContent("scripted_code");
    await userEvent.click(within(split).getByRole("button", { name: "View as table" }));
    expect(within(split).getAllByRole("rowheader").map((h) => h.textContent)).toEqual(["scripted_code", "MuSiQue-Ans", "scripted_numbers", "All datasets"]);
    expect(screen.getAllByRole("heading", { name: /^H1/ })).toHaveLength(2);
    await userEvent.click(screen.getByText("Any false finding, each condition on each dataset", { selector: "summary" }));
    expect(screen.getByRole("row", { name: /MuSiQue-Ans 5%.*35%/ })).toBeInTheDocument();
  });

  it("says nothing about datasets when there is no split, and never lists the new kinds as comparisons", async () => {
    mockApi();
    renderLab("/lab/studies/s1/results");
    await screen.findByRole("heading", { name: /^H1\./ });
    expect(screen.queryByRole("heading", { name: "By dataset" })).not.toBeInTheDocument();
    const base = scriptedResults().results[0]!;
    expect(groupResults([...scriptedDatasetRows, { ...base, kind: "rounds" }, { ...base, kind: "agreement" }, { ...base, kind: "correlation" }])).toEqual([]);
  });

  it("puts the test between datasets into words", () => {
    const test = scriptedDatasetRows.at(-1)!;
    expect(heterogeneityText({ ...test, p_value: 0.4 })).toBe("No sign that the effect differs between datasets, p 0.400.");
    expect(heterogeneityText({ ...test, p_value: 0.0001 })).toBe("The effect differs between datasets, p <0.001.");
    expect(heterogeneityText({ ...test, p_value: null, method: "standard deviation of the effect; not tested: each world has one dataset" })).toBe("Whether the effect differs between datasets was not tested: each world has one dataset.");
    expect(heterogeneityText(null)).toBe("Whether the effect differs between datasets was not tested.");
    expect(datasetSplits(scriptedDatasetRows)).toMatchObject([{ contrast: "H1", overall: null, rows: { length: 3 } }]);
    expect(rateSplits(scriptedDatasetRows)).toMatchObject([{ outcome: "any_false_finding", conditions: ["A", "B"] }]);
  });
});

describe("All rounds", () => {
  const done = { "GET /studies/s1/rounds": { series: [scriptedSeriesDone] } };

  it("is offered only where there are rounds, and shows each one with the range over them", async () => {
    const spy = mockApi(done);
    renderLab("/lab/studies/s1/results");
    await userEvent.click(await screen.findByRole("radio", { name: "All rounds" }));
    expect(where()).toContain("rounds=q1");
    const h1 = await card("H1. B above A on any false finding, by round");
    expect(h1).toHaveTextContent("Over 3 rounds the estimate runs from +25 pts to +35 pts, on average +30 pts, standard deviation 5 pts.");
    expect(screen.getByText(/there is no estimate and no p value for all rounds together/)).toBeInTheDocument();
    await userEvent.click(within(h1).getByRole("button", { name: "View as table" }));
    expect(within(h1).getAllByRole("columnheader").map((c) => c.textContent)).toEqual(["Round", "Data class", "Estimate", "Interval", "Units"]);
    expect(within(h1).getAllByRole("rowheader").map((c) => c.textContent)).toEqual(["Round 1", "Round 2", "Round 3"]);
    const agree = within(await card("Agreement between rounds")).getAllByRole("row");
    expect(agree[1]).toHaveTextContent(/B.40.20 to .60/);
    expect(agree[2]).toHaveTextContent(/nothing to compare/);
    expect(await card("Any false finding in each condition, by round")).toHaveTextContent("1: 35%, 2: 30%, 3: 40%");
    await userEvent.click(screen.getByRole("button", { name: "Export all rounds" }));
    await waitFor(() => expect(calls(spy, "GET", "/rounds/q1/export")).toHaveLength(1));
  });

  it("offers to compare finished rounds, and folds many of them", async () => {
    const many = { ...scriptedSeriesResults().contrasts[0]!, rounds: Array.from({ length: 30 }, (_, i) => ({ ...scriptedSeriesResults().contrasts[0]!.rounds[0]!, round: i + 1 })) };
    const spy = mockApi({ ...done, "GET /rounds/q1/results": scriptedSeriesResults({ contrasts: [], agreement: [], computed_at: null }), "POST /rounds/q1/results/compute": scriptedSeriesResults({ contrasts: [many] }) });
    renderLab("/lab/studies/s1/results?rounds=q1");
    await userEvent.click(await screen.findByRole("button", { name: "Compare the rounds" }));
    const h1 = await card(/^H1\..*by round/);
    expect(calls(spy, "POST", "/results/compute")).toHaveLength(1);
    expect(within(h1).getByRole("img")).not.toHaveTextContent("Round 13");
    await userEvent.click(within(h1).getByRole("button", { name: "Show all 30 rounds" }));
    expect(within(h1).getByRole("img")).toHaveTextContent("Round 30");
  });

  it("stays closed while its confirmatory round runs, without asking for the results", async () => {
    const closed = scriptedSeries({ id: "q1", stage: "confirm", members: [{ ...scriptedConfirmRunning, round: 1 }] });
    const spy = mockApi({ ...study([scriptedConfirmRunning], scriptedFrozen), "GET /studies/s1/rounds": { series: [closed] } });
    renderLab("/lab/studies/s1/results?rounds=q1");
    expect(await screen.findByRole("heading", { name: "Results are closed until the stage is complete" })).toBeInTheDocument();
    expect(calls(spy, "GET", "/rounds/q1/results")).toHaveLength(0);
    expect(screen.queryByRole("button", { name: "Export all rounds" })).not.toBeInTheDocument();
  });

  it("reports a failure to load them", async () => {
    mockApi({ ...done, "GET /rounds/q1/results": fail(500, "boom", "Scripted outage") });
    renderLab("/lab/studies/s1/results?rounds=q1");
    expect(await screen.findByText("Could not load the results of all rounds")).toBeInTheDocument();
  });
});

describe("Correlations", () => {
  const at = "/lab/studies/s1/correlations";
  const NOTE = "A correlation does not show cause. What a condition does is answered by the comparisons on the Results tab.";

  it("correlates the chosen measures, everything, or what the protocol plans", async () => {
    const spy = mockApi({
      "GET /studies/s1/protocol": scriptedProtocol({ manifest: { ...scriptedManifest, correlate: { registered: [["turns", "calls"]], explore: "all" } } }),
      "POST /studies/s1/correlations/compute": scriptedCorrelations(),
    });
    renderLab(at);
    expect(await screen.findByText(NOTE)).toBeInTheDocument();
    const these = await screen.findByRole("button", { name: "Correlate these" });
    expect(these).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Flags raised" })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Flags raised" })).toHaveAccessibleDescription(/same value in every trial/);
    expect(screen.getByRole("checkbox", { name: "Dataset" })).toHaveAccessibleDescription(/each of its 3 values against the rest/);
    expect(screen.getByRole("option", { name: "One dataset (3)" })).toBeDisabled();
    expect(screen.getByText("One dataset is not possible. There are 3, and a correlation needs at least 5.")).toBeInTheDocument();
    for (const n of ["Turns taken", "Tool calls", "Corrections made"]) await userEvent.click(screen.getByRole("checkbox", { name: n }));
    await userEvent.click(screen.getByRole("button", { name: "dataset" }));
    await userEvent.click(screen.getByRole("radio", { name: "Spearman" }));
    await userEvent.click(these);
    await waitFor(() => expect(calls(spy, "POST", "/compute")).toHaveLength(1));
    expect(sent(spy, "POST", "/compute")).toEqual({
      stage: "scripted", repeat: 0, pairs: [["turns", "calls"], ["turns", "corrections"], ["calls", "corrections"]], points: "item", within: false, by: ["dataset"], method: ["spearman"],
    });
    await userEvent.click(screen.getByRole("switch", { name: "Within items" }));
    await userEvent.click(screen.getByRole("button", { name: "Correlate everything" }));
    await waitFor(() => expect(calls(spy, "POST", "/compute")).toHaveLength(2));
    expect(sent(spy, "POST", "/compute", 1)).toEqual({ stage: "scripted", repeat: 0, pairs: "all", points: "item", within: true, by: ["dataset"] });
    expect(screen.getByText(/The protocol registers 1 pair/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Compute the planned ones" })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: "Compute the planned ones" }));
    await waitFor(() => expect(calls(spy, "POST", "/compute")).toHaveLength(3));
    expect(sent(spy, "POST", "/compute", 2)).toEqual({ stage: "scripted", repeat: 0, pairs: "planned" });
  });

  it("reads the matrix with the keyboard: value, method, interval, mark and refusal, and picks a pair with Enter", async () => {
    const spy = mockApi();
    renderLab(at);
    const grid = await screen.findByRole("grid", { name: /Correlations between 6 measures/ });
    expect(within(grid).getAllByRole("button").filter((b) => b.tabIndex === 0)).toHaveLength(1);
    const first = within(grid).getByRole("button", { name: "Real effects found with Any false finding: .60, Point biserial, interval .40 to .80, corrected p 0.010, 48 units, marked" });
    act(() => first.focus());
    await userEvent.keyboard("{ArrowDown}{ArrowDown}{ArrowRight}");
    const refused = within(grid).getByRole("button", { name: "Tool calls with Real effects found: refused: Only 3 items have both values, and at least 5 are needed." });
    expect(refused).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(await screen.findByText(/There is no correlation for this pair. Only 3 items have both values/)).toBeInTheDocument();
    await userEvent.keyboard("{Control>}{End}{/Control}{Enter}");
    expect(within(grid).getByRole("button", { name: /^Cost of the trial with Corrections made/ })).toHaveFocus();
    expect(await screen.findByRole("heading", { name: "Corrections made and Cost of the trial" })).toBeInTheDocument();
    expect(String(calls(spy, "GET", "/correlations/points").at(-1)![0])).toContain("?stage=scripted&repeat=0&x=corrections&y=cost_usd&points=item");
    // Every cell the picture draws says its number; the star stands beside the shade.
    const picture = screen.getByRole("img", { name: /Correlations between 6 measures/ });
    expect(picture).toHaveTextContent("-.90*");
    expect(picture).toHaveTextContent("* corrected p < 0.05");
    expect(chartSvg(picture as unknown as SVGSVGElement, { title: "T", dataClass: "scripted", source: "S" })).not.toContain("data-page-only");
  });

  it("lists every number in the table, with the family it was corrected in", async () => {
    mockApi({ "GET /studies/s1/correlations": scriptedCorrelations({ rows: scriptedCorrelations().rows.map((r) => ({ ...r, rounds: [{ round: 1, estimate: 0.3, n: 48 }, { round: 2, estimate: null, n: 48 }] })) }) });
    renderLab(at);
    const matrix = await card(/^Correlations: exploratory/);
    expect(within(matrix).getByTestId("data-class")).toHaveTextContent("Scripted data");
    expect(screen.getByText(/Exploratory: 30 correlations, asked for and not registered/)).toBeInTheDocument();
    expect(screen.getByText("1 pair refused. The reason is on the cell and in the table.")).toBeInTheDocument();
    await userEvent.click(within(matrix).getByRole("button", { name: "View as table" }));
    expect(within(matrix).getAllByRole("columnheader").map((h) => h.textContent)).toEqual([
      "Pair", "Data class", "Method", "Units", "Correlation", "Interval", "p", "Corrected p", "Standing", "Refused because", "Each round",
    ]);
    expect(within(matrix).getByRole("row", { name: /^Real effects found with Tool calls/ })).toHaveTextContent("Only 3 items have both values, and at least 5 are needed.");
    expect(within(matrix).getAllByRole("row")[1]).toHaveTextContent("1: .30, 2: -");
    await userEvent.selectOptions(screen.getByLabelText("Showing"), "Registered, one point per item (1 pair)");
    expect(await screen.findByText(/Registered: named in the protocol before it was frozen/)).toBeInTheDocument();
  });

  it("plots the pair with a mark per group, and says that dots were moved and how many are shown", async () => {
    mockApi({ "GET /studies/s1/correlations/points": (_i: RequestInit, u: URL) => scriptedPoints(u.searchParams.get("x")!, u.searchParams.get("y")!, { shown: 2000, total: 5400 }) });
    renderLab(at);
    const plot = await card("Any false finding and Real effects found");
    expect(plot).toHaveTextContent("One dot is one item. Showing 2,000 of 5,400. Any false finding has only a few values, so the dots are moved a little at random to be seen.");
    expect(within(within(plot).getByRole("list", { name: "Legend" })).getAllByRole("listitem").map((l) => l.textContent)).toEqual(["MuSiQue-Ans", "scripted_code", "scripted_numbers"]);
    await userEvent.click(within(plot).getByRole("button", { name: "View as table" }));
    expect(within(plot).getByRole("row", { name: /^noise\/0002/ })).toHaveTextContent(/yes7scripted_code$/); // the recorded value, not the moved one
  });

  it("brings out one group where there are too many for colours", async () => {
    mockApi({ "GET /studies/s1/correlations/points": () => { const p = scriptedPoints("turns", "calls"); return { ...p, points: p.points.map((q, i) => ({ ...q, group: "ABCDEF"[i % 6]! })) }; } });
    renderLab(at);
    await userEvent.selectOptions(await screen.findByLabelText("Group to bring out"), "C");
    expect(within(screen.getByRole("list", { name: "Legend" })).getAllByRole("listitem").map((l) => l.textContent)).toEqual(["C", "the other 5"]);
  });

  it("asks for a series as a whole, and shows its points one round at a time", async () => {
    const spy = mockApi({ "GET /studies/s1/rounds": { series: [scriptedSeriesDone] }, "GET /studies/s1/correlations": scriptedCorrelations({ series_id: "q1", repeat: null }), "POST /studies/s1/correlations/compute": scriptedCorrelations() });
    renderLab(at);
    await userEvent.selectOptions(await screen.findByLabelText("Stage or rounds"), await screen.findByRole("option", { name: "Scripted stage, 3 rounds" }));
    await waitFor(() => expect(calls(spy, "GET", "/correlations?series_id=q1")).toHaveLength(1));
    await userEvent.selectOptions(await screen.findByLabelText("Points of"), "Round 3");
    await waitFor(() => expect(String(calls(spy, "GET", "/correlations/points").at(-1)![0])).toContain("repeat=2"));
    await userEvent.click(screen.getByRole("button", { name: "Correlate everything" }));
    await waitFor(() => expect(sent(spy, "POST", "/compute")).toMatchObject({ stage: "scripted", series_id: "q1", pairs: "all" }));
    await userEvent.click(screen.getByRole("button", { name: "Export correlations" }));
    await waitFor(() => expect(calls(spy, "GET", "/correlations/export?series_id=q1")).toHaveLength(1));
  });

  it("is closed while a confirmatory stage runs, and asks for nothing", async () => {
    const spy = mockApi(study([scriptedStage(), scriptedConfirmRunning], scriptedFrozen));
    renderLab(at);
    expect(await screen.findByRole("heading", { name: "Results are closed until the stage is complete" })).toBeInTheDocument();
    expect(screen.getByText(NOTE)).toBeInTheDocument();
    expect(calls(spy, "GET", "/correlations")).toHaveLength(0);
    expect(screen.queryByRole("button", { name: /Export|Correlate/ })).not.toBeInTheDocument();
  });

  it("says when there is nothing yet, when it is out of date and when it failed", async () => {
    mockApi({ "GET /studies/s1/correlations": scriptedCorrelations({ rows: [], families: [] }), "GET /studies/s1/correlations/measures": { ...scriptedMeasures, measures: [] } });
    const { unmount } = renderLab(at);
    expect(await screen.findByRole("heading", { name: "No correlations computed yet" })).toBeInTheDocument();
    expect(await screen.findByText(/There is nothing to correlate yet/)).toBeInTheDocument();
    unmount();
    vi.restoreAllMocks();
    mockApi({ "GET /studies/s1/correlations": scriptedCorrelations({ stale: true }), "POST /studies/s1/correlations/compute": fail(422, "correlation_refused", "Scripted refusal") });
    const second = renderLab(at);
    expect(await screen.findByText("The trials changed after this was computed")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Correlate everything" }));
    expect(await screen.findByText("The correlations were not computed")).toBeInTheDocument();
    second.unmount();
    vi.restoreAllMocks();
    mockApi(study([]));
    renderLab(at);
    expect(await screen.findByRole("heading", { name: "No trials yet" })).toBeInTheDocument();
  });

  it("shows a viewer what is there, without the form", async () => {
    signIn({ role: "viewer" });
    mockApi();
    renderLab(at);
    expect(await screen.findByRole("grid")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Correlate measures" })).not.toBeInTheDocument();
  });

  it("writes numbers, pairs and matrices", () => {
    expect([0.42, -0.905, 0, -0.001, 1, null].map(corr)).toEqual([".42", "-.91", ".00", ".00", "1.00", "-"]);
    expect(pairsOf(["a", "b", "c"])).toEqual([["a", "b"], ["a", "c"], ["b", "c"]]);
    const views = correlationViews(scriptedCorrelations().rows);
    expect(views.map((v) => [v.label, v.rows.length])).toEqual([["Exploratory, one point per item", 15], ["Exploratory, one point per item, on ranks", 15], ["Registered, one point per item", 1]]);
    const draft = scriptedCorrelations(); // named in a protocol that is not frozen: planned, and no registered test
    expect(correlationViews(draft.rows.map((r) => ({ ...r, registered: false })), draft.families).map((v) => v.label)).toContain("Planned, not registered, one point per item");
    const grid = correlationGrid(views[0]!.rows);
    expect(grid.names).toHaveLength(6);
    expect(grid.at("recall", "any_false_finding")).toBe(grid.at("any_false_finding", "recall"));
    expect(onlyZeroOne([0, 1, 1])).toBe(true);
    expect(onlyZeroOne([0, 0.5])).toBe(false);
    expect(coarseStep([0, 1, 2, 2, 1, 0, 0, 1, 1, 2, 0, 1])).toBe(1); // a count: its dots share places
    expect(coarseStep([0, 0.25, 0.5, 0.75, 1, 0.1])).toBeNull();
    expect(coarseStep([1, 1, 1, 1])).toBeNull();
    expect(jitter(3, 1)).toBe(jitter(3, 1));
    expect(Math.max(...Array.from({ length: 500 }, (_, i) => Math.abs(jitter(i, 2))))).toBeLessThanOrEqual(0.15);
  });
});

describe("Plan file", () => {
  const at = "/lab/studies/s1/protocol";
  const bad = scriptedPlanCheck({ ok: false, report: null, sha256: null, problems: [{ line: 9, column: 3, path: "rounds.count", text: "must be 100 or less" }, { line: 6, column: 14, path: "units.per_world", text: "must be at least 1" }] });
  const editor = () => screen.findByRole<HTMLTextAreaElement>("textbox", { name: "Plan as YAML" });
  const write = async (text: string) => {
    const box = await editor();
    await userEvent.clear(box);
    await userEvent.click(box);
    await userEvent.paste(text);
    return box;
  };

  it("shows the saved plan and what it amounts to", async () => {
    mockApi();
    renderLab(at);
    expect(await editor()).toHaveValue(scriptedPlanText);
    const sum = within(screen.getByRole("region", { name: "What the plan amounts to" }));
    expect(sum.getByText("Scripted stage, 5 rounds")).toBeInTheDocument();
    expect(sum.getByText(/48 in each round, 240 in all/)).toBeInTheDocument();
    expect(sum.getByText("At least 480")).toBeInTheDocument();
    expect(sum.getByText(/There is no basis for one until the smoke stage/)).toBeInTheDocument();
    expect(sum.getByText("Two datasets give fewer than 30 items each, so a result for one of them alone says little.")).toBeInTheDocument();
    expect(sum.getByText("budget.trial_usd, budget.stage_usd")).toBeInTheDocument();
    expect(sum.getByText(/flags with turns: refused/)).toBeInTheDocument();
    const missing = sum.getByRole("row", { name: /^scripted_text_no_checksum/ });
    expect(missing).toHaveTextContent("no checksum named");
    expect(within(missing).getByRole("link", { name: "download it" })).toHaveAttribute("href", "/lab/benchmarks");
    expect(sum.getByRole("row", { name: /^H1/ })).toHaveTextContent("25 pts");
    expect(screen.getByRole("button", { name: "Save as draft" })).toBeDisabled();
    expect(screen.getByRole("region", { name: "Conditions table" })).toBeInTheDocument(); // the design view stays
  });

  it("checks the text while it is written, lists the problems by line and puts the caret there", async () => {
    const spy = mockApi({ "POST /studies/s1/plan/validate": bad });
    renderLab(at);
    const box = await write(`${scriptedPlanText}# more`);
    const go = await screen.findByRole("button", { name: "Line 6: go to it" });
    expect(calls(spy, "POST", "/plan/validate")).toHaveLength(1); // once the typing has settled
    expect(screen.getAllByRole("button", { name: /^Line \d/ }).map((b) => b.textContent)).toEqual(["Line 6: go to it", "Line 9: go to it"]);
    expect(screen.getByText("Not saved. 2 problems to fix.")).toBeInTheDocument();
    expect(box).toHaveAttribute("aria-invalid", "true");
    expect(document.querySelectorAll("[data-problem]")).toHaveLength(2);
    await userEvent.click(go);
    expect(box).toHaveFocus();
    expect(box.selectionStart).toBe(caretAt(box.value, 6, 14));
    expect(box.value.slice(0, box.selectionStart).split("\n")).toHaveLength(6);
  });

  it("saves the text as the draft, and shows the problems of a refused save", async () => {
    let saves = 0;
    const text = "study: team-fdr\nrounds: 3\n";
    const after = scriptedPlan({ text, version: 2, report: scriptedReport({ rounds: 3 }) });
    const spy = mockApi({
      "GET /studies/s1/plan": () => (saves < 2 ? scriptedPlan() : after),
      "PUT /studies/s1/plan": () => (++saves === 1 ? fail(422, "invalid_plan", "Not accepted", { problems: [{ line: 2, column: 1, path: "rounds", text: "Scripted problem" }] }) : after),
    });
    renderLab(at);
    await write(text);
    expect(await screen.findByText("No problems found. Not saved yet.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save as draft" }));
    expect(await screen.findByText(/Scripted problem/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save as draft" }));
    expect(await screen.findByText("This is the saved draft.")).toBeInTheDocument();
    expect(sent(spy, "PUT", "/plan", 1)).toEqual({ text });
    expect(screen.getByText("Scripted stage, 3 rounds")).toBeInTheDocument();
    expect(useToasts.getState().toasts.at(-1)?.title).toBe("Plan saved as the draft protocol");
  });

  it("asks before an example or a file takes the place of the text", async () => {
    mockApi();
    renderLab(at);
    const box = await editor();
    const pick = screen.getByLabelText("Start from an example");
    await waitFor(() => expect(pick).toBeEnabled());
    expect(within(pick).getAllByRole("option").map((o) => o.textContent)).toEqual(["Pick one", "Small scripted trial run"]); // this study's only
    await userEvent.selectOptions(pick, "Small scripted trial run");
    expect(screen.getByText("Replace the text with Small scripted trial run?")).toBeInTheDocument();
    expect(box).toHaveValue(scriptedPlanText);
    await userEvent.click(screen.getByRole("button", { name: "Keep my text" }));
    expect(box).toHaveValue(scriptedPlanText);
    await userEvent.upload(screen.getByLabelText("Plan file to upload"), new File(["study: team-fdr\n"], "mine.yaml", { type: "application/yaml" }));
    expect(await screen.findByText("Replace the text with mine.yaml?")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Replace the text" }));
    expect(box).toHaveValue("study: team-fdr\n");
    // What is on the page is what a download gives.
    await userEvent.click(screen.getByRole("button", { name: "Download" }));
    expect(vi.mocked(downloadText).mock.calls[0]).toEqual(["team-fdr-plan.yaml", "study: team-fdr\n", "text/yaml"]);
    await userEvent.click(screen.getByRole("button", { name: "Go back to the saved draft" }));
    expect(box).toHaveValue(scriptedPlanText);
  });

  it("downloads the saved plan from the server", async () => {
    const spy = mockApi({ "GET /studies/s1/plan.yaml": fail(503, "down", "Scripted outage") });
    renderLab(at);
    await editor();
    await userEvent.click(screen.getByRole("button", { name: "Download" }));
    await waitFor(() => expect(calls(spy, "GET", "/plan.yaml")).toHaveLength(1));
    await waitFor(() => expect(useToasts.getState().toasts.at(-1)?.title).toBe("The plan was not downloaded"));
  });

  it.each([["the protocol is frozen", { ...study([scriptedStage()], scriptedFrozen), "GET /studies/s1/protocol": scriptedFrozenProtocol, "GET /studies/s1/plan": scriptedPlan({ frozen_at: "2026-12-01T09:00:00Z" }) }, "admin"], ["the account cannot write", {}, "viewer"]] as const)(
    "can only be read and downloaded when %s", async (_why, over, role) => {
      signIn({ role });
      mockApi(over);
      renderLab(at);
      expect(await screen.findByRole("textbox", { name: "Plan as YAML, read only" })).toHaveAttribute("readonly");
      expect(screen.getByRole("button", { name: "Download" })).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /Save as draft|Upload|Edit protocol|Freeze protocol/ })).not.toBeInTheDocument();
      expect(screen.queryByLabelText("Start from an example")).not.toBeInTheDocument();
    });

  it("reports a plan that did not load, and leaves the rest of the tab alone", async () => {
    mockApi({ "GET /studies/s1/plan": fail(500, "boom", "Boom") });
    renderLab(at);
    expect(await screen.findByText("Could not load the plan file")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Conditions table" })).toBeInTheDocument();
  });

  it("finds a line's place in the text, and reads the problems of an error", () => {
    expect(caretAt("ab\ncde\n", 2, 3)).toBe(5);
    expect(caretAt("ab\ncde\n", 2, 99)).toBe(6);
    expect(caretAt("ab", 9)).toBe(2);
    expect(planProblems(new ApiError(422, "x", "x", { problems: [{ text: "a" }] }))).toEqual([{ line: null, column: null, path: null, text: "a" }]);
    expect(planProblems(new Error("x"))).toEqual([]);
    expect(sortProblems([{ line: 4, column: null, path: null, text: "b" }, { line: null, column: null, path: null, text: "a" }]).map((p) => p.text)).toEqual(["a", "b"]);
  });
});

describe("The new states of every route", () => {
  const split = { "GET /studies/s1/results": scriptedResults({ results: [...scriptedResults().results, ...scriptedDatasetRows] }) };
  const series = { "GET /studies/s1/rounds": { series: [scriptedSeriesDone, scriptedSeriesConfirm] } };
  const ROUTES: [string, string, RegExp, Record<string, unknown>][] = [
    ["benchmarks, downloading", "/lab/benchmarks", /2.0 MB so far/, { "GET /datasets/fetch": { jobs: [scriptedJob("scripted_numbers", { total: null }), scriptedJob("scripted_choice", { state: "failed", error: "x" })] } }],
    ["benchmarks, error", "/lab/benchmarks", /Could not load the datasets/, { "GET /datasets": fail(500, "boom", "Boom") }],
    ["trials, rounds", "/lab/studies/s1/trials", /Rounds 4 and 5 have not started/, { "GET /studies/s1/rounds": { series: [scriptedSeries(), scriptedSeriesConfirm] } }],
    ["results, by dataset", "/lab/studies/s1/results", /The effect differs between datasets/, split],
    ["results, all rounds", "/lab/studies/s1/results?rounds=q1", /Agreement between rounds/, series],
    ["correlations", "/lab/studies/s1/correlations", /One dot is one item/, {}],
    ["correlations, none", "/lab/studies/s1/correlations", /No correlations computed yet/, { "GET /studies/s1/correlations": scriptedCorrelations({ rows: [], families: [] }) }],
    ["plan", "/lab/studies/s1/protocol", /Smallest difference it can show/, {}],
    ["plan, frozen", "/lab/studies/s1/protocol", /The protocol is frozen, so its plan/, { "GET /studies/s1/plan": scriptedPlan({ frozen_at: "2026-12-01T09:00:00Z" }) }],
  ];
  it.each(["light", "dark"].flatMap((theme) => [1440, 390].flatMap((w) => ROUTES.map((r) => [theme, w, ...r] as const))))(
    "has no axe violations: %s, %ipx, %s", async (theme, width, _name, path, ready, over) => {
      document.documentElement.dataset.theme = theme;
      screenWidth(width);
      mockApi(over);
      const { container } = renderLab(path);
      expect((await screen.findAllByText(ready)).length).toBeGreaterThan(0);
      expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
      const { violations } = await axe.run(container, { rules: { "color-contrast": { enabled: false } } });
      expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html.slice(0, 200)).join(" | ")}`)).toEqual([]);
    });
});
