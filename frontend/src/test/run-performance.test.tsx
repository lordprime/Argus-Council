import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import RunPerformance from "@/components/viz/performance/RunPerformance";
import { buildOutcomeGrid, cellFor, COLUMNS } from "@/components/viz/performance/model";
import { downloadText } from "@/features/insights/logic";
import type { PairOutcome, SeatRecord } from "@/features/performance/queries";
import { emptyRun } from "@/stores/run";
import { useToasts } from "@/stores/toast";

vi.mock("@/features/insights/logic", async (orig) => ({ ...(await orig<typeof import("@/features/insights/logic")>()), downloadText: vi.fn() }));

afterEach(() => {
  vi.mocked(downloadText).mockClear();
  vi.restoreAllMocks();
  useToasts.setState({ toasts: [] });
});

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

const col = (label: string) => COLUMNS.find((c) => c.label === label)!;

const REC = (over: Partial<SeatRecord> = {}): SeatRecord => ({
  member_id: "m1", member_name: "Ana", role: "analyst", provider: "mock", model: "mock-1",
  tokens_in: 1000, tokens_out: 500, cost_usd: 0.0123, latency_ms: 900,
  counts: { tasks_ok: 9, tasks: 11, claims_upheld: 3, claims_rejected: 1, citations_fabricated: 3, citations_checked: 4 },
  scores: { task_success_rate: 9 / 11, claim_upheld_rate: 0.75, fabricated_citation_rate: 0.75, brier: 0.2, latency_ms_per_thought: 450.4, tool_success_rate: null },
  ...over,
});
const OUT = (a: string, b: string, result: number): PairOutcome => ({
  kind: "challenge", source_key: `${a}${b}${result}`, a_member_id: a, a_role: "r", a_model: "m", b_member_id: b, b_role: "r", b_model: "m", result,
});

function setup(opts: { status?: string; handler: (url: string, init: RequestInit) => Response }) {
  const spy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => opts.handler(String(input), init ?? {}));
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const run = { ...emptyRun("r1"), status: opts.status ?? "completed" };
  render(<QueryClientProvider client={qc}><MemoryRouter><RunPerformance run={run} /></MemoryRouter></QueryClientProvider>);
  return spy;
}

const data = (records: SeatRecord[], outcomes: PairOutcome[] = []) => ({ run_id: "r1", metrics_version: 3, records, outcomes });

describe("RunPerformance", () => {
  it("renders formatted rates with counts and the metrics version", async () => {
    setup({ handler: () => json(data([REC()])) });
    const row = (await screen.findByRole("row", { name: /Ana/ }));
    expect(within(row).getByText("82% (9/11)")).toBeInTheDocument();
    expect(within(row).getAllByText("75% (3/4)")).toHaveLength(2);
    expect(within(row).getByText("0.200")).toBeInTheDocument();
    expect(within(row).getByText("1.5k")).toBeInTheDocument();
    expect(within(row).getByText("450 ms")).toBeInTheDocument();
    expect(screen.getByText("Metrics v3")).toBeInTheDocument();
    expect(screen.queryByText("Challenge outcomes")).toBeNull();
  });

  it("shows a dash for null scores", async () => {
    setup({ handler: () => json(data([REC()])) });
    const row = await screen.findByRole("row", { name: /Ana/ });
    expect(within(row).getAllByText("—").length).toBeGreaterThan(0);
  });

  it("live run fetches and shows the provisional badge and rows", async () => {
    const spy = setup({ status: "running", handler: () => json({ ...data([REC()]), provisional: true }) });
    expect(await screen.findByRole("row", { name: /Ana/ })).toBeInTheDocument();
    expect(screen.getByText("Live · provisional")).toBeInTheDocument();
    expect(spy).toHaveBeenCalled();
  });

  it("live run hides Recompute", async () => {
    setup({ status: "running", handler: () => json({ ...data([REC()]), provisional: true }) });
    await screen.findByRole("row", { name: /Ana/ });
    expect(screen.queryByRole("button", { name: "Recompute" })).toBeNull();
  });

  it("live run with no records shows no seat activity and no Compute button", async () => {
    setup({ status: "running", handler: () => json({ ...data([]), provisional: true }) });
    expect(await screen.findByText("No seat activity yet")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Compute scores" })).toBeNull();
  });

  it("treats a missing provisional flag as final", async () => {
    setup({ handler: () => json(data([REC()])) });
    await screen.findByRole("row", { name: /Ana/ });
    expect(screen.queryByText("Live · provisional")).toBeNull();
  });

  it("polls while live, keeps the table when a poll fails, and refetches on finish", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let mode: "ok" | "fail" | "final" = "ok";
      const spy = vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
        mode === "fail" ? json({ error: { code: "boom", message: "Boom" } }, 500)
          : json({ ...data([REC()]), provisional: mode === "ok" }));
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      const view = (status: string) => (
        <QueryClientProvider client={qc}><MemoryRouter><RunPerformance run={{ ...emptyRun("r1"), status }} /></MemoryRouter></QueryClientProvider>
      );
      const { rerender } = render(view("running"));
      await screen.findByRole("row", { name: /Ana/ });
      expect(spy).toHaveBeenCalledTimes(1);

      await vi.advanceTimersByTimeAsync(5100);
      await waitFor(() => expect(spy).toHaveBeenCalledTimes(2));

      mode = "fail";
      await vi.advanceTimersByTimeAsync(5100);
      await waitFor(() => expect(spy).toHaveBeenCalledTimes(3));
      expect(screen.getByRole("row", { name: /Ana/ })).toBeInTheDocument();
      expect(await screen.findByText(/Could not refresh/)).toBeInTheDocument();

      mode = "final";
      rerender(view("completed"));
      await waitFor(() => expect(spy).toHaveBeenCalledTimes(4));
      await waitFor(() => expect(screen.queryByText("Live · provisional")).toBeNull());
      expect(screen.getByRole("button", { name: "Recompute" })).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("computes scores for a finished run with none, then refetches", async () => {
    let stored: SeatRecord[] = [];
    const spy = setup({
      handler: (_url, init) => {
        if (init.method === "POST") { stored = [REC()]; return json({ run_id: "r1", metrics_version: 3, records: stored }); }
        return json(data(stored));
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Compute scores" }));
    expect(await screen.findByRole("row", { name: /Ana/ })).toBeInTheDocument();
    const urls = spy.mock.calls.map((c) => `${(c[1] as RequestInit | undefined)?.method ?? "GET"} ${String(c[0])}`);
    expect(urls.some((u) => u.startsWith("POST ") && u.endsWith("/performance/runs/r1/recompute"))).toBe(true);
    expect(urls.filter((u) => u.startsWith("GET ")).length).toBe(2);
  });

  it("toasts when recompute is refused with 409", async () => {
    setup({
      handler: (_u, init) => init.method === "POST"
        ? json({ error: { code: "conflict", message: "Run has not finished" } }, 409)
        : json(data([])),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Compute scores" }));
    await waitFor(() => expect(useToasts.getState().toasts[0]?.title).toBe("Could not compute scores"));
    expect(useToasts.getState().toasts[0]?.body).toContain("Run has not finished");
    expect(screen.getByRole("button", { name: "Compute scores" })).toBeEnabled();
  });

  it("shows an error with retry when the fetch fails", async () => {
    let fail = true;
    setup({ handler: () => (fail ? json({ error: { code: "boom", message: "Boom" } }, 500) : json(data([REC()]))) });
    const retry = await screen.findByRole("button", { name: /retry|try again/i });
    fail = false;
    await userEvent.click(retry);
    expect(await screen.findByRole("row", { name: /Ana/ })).toBeInTheDocument();
  });

  it("builds the outcomes grid with win and loss counts", async () => {
    const recs = [REC(), REC({ member_id: "m2", member_name: "Bo" })];
    setup({ handler: () => json(data(recs, [OUT("m1", "m2", 1), OUT("m1", "m2", 1), OUT("m1", "m2", 0), OUT("m2", "m1", 0)])) });
    expect(await screen.findByText("Challenge outcomes")).toBeInTheDocument();
    expect(screen.getByLabelText("Ana won 2, lost 1 against Bo")).toBeInTheDocument();
    expect(screen.getByLabelText("Bo won 0, lost 1 against Ana")).toBeInTheDocument();
  });

  it("survives absurd data", async () => {
    const long = "x".repeat(500);
    const weird = REC({
      member_id: "m9", member_name: long, cost_usd: Number.NaN, tokens_in: -5,
      counts: {}, scores: { task_success_rate: 0.5, brier: -1, latency_ms_per_thought: Number.POSITIVE_INFINITY },
    });
    setup({ handler: () => json(data([weird, REC()], [OUT("ghost", "m1", 1), OUT("m1", "ghost2", 0.5)])) });
    expect((await screen.findAllByText("50%")).length).toBeGreaterThan(0);
    expect(screen.getByText("Challenge outcomes")).toBeInTheDocument();
    expect(screen.getAllByText("ghost").length).toBeGreaterThan(0);
  });
});

const WITH_STATS = (over: Partial<SeatRecord> = {}): SeatRecord => REC({
  stats: {
    rates: {
      task_success_rate: { k: 9, n: 11, rate: 9 / 11, lo: 0.523, hi: 0.949, higher_is_better: true },
      claim_upheld_rate: { k: 3, n: 4, rate: 0.75, lo: 0.3, hi: 0.95, higher_is_better: true },
    },
    calibration: {
      n: 12, brier: 0.21, log_loss: 0.6, overconfidence: 0.1, ece: 0.08, auroc: 0.7,
      bins: [{ lo: 0, hi: 0.5, n: 5, mean_p: 0.3, mean_y: 0.2 }, { lo: 0.5, hi: 1, n: 7, mean_p: 0.8, mean_y: 0.7 }],
    },
  },
  counts: { tasks_ok: 9, tasks: 11, claims_upheld: 3, claims_rejected: 1, thoughts: 6, stance_flips: 2, tool_ok: 4, tool_err_timeout: 1, reasoning_tokens: 40 },
  ...over,
});

describe("RunPerformance statistics", () => {
  it("shows the Wilson interval beside each rate and nothing extra without stats", async () => {
    setup({ handler: () => json(data([WITH_STATS()])) });
    const row = await screen.findByRole("row", { name: /Ana/ });
    expect(within(row).getByText("82% (9/11) [52–95]")).toBeInTheDocument();
    expect(within(row).getByText("75% (3/4) [30–95]")).toBeInTheDocument();
  });

  it("renders seat charts, calibration and a forest plot of the chosen metric", async () => {
    setup({ handler: () => json(data([WITH_STATS(), WITH_STATS({ member_id: "m2", member_name: "Bo" })])) });
    await screen.findByRole("row", { name: /Ana/ });
    expect(screen.getByRole("img", { name: "Tasks finished ok per seat with 95% intervals" })).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Metric"), "claim_upheld_rate");
    expect(screen.getByRole("img", { name: "Claims upheld per seat with 95% intervals" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Reliability diagram for Ana" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /Tool calls per seat by outcome/ })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /Cost against claims upheld/i })).toBeInTheDocument();
    expect(screen.getAllByText("0.210").length).toBeGreaterThan(0);
  });

  it("warns about small samples with a link to Insights, and not when every rate has 10 or more trials", async () => {
    setup({ handler: () => json(data([WITH_STATS()])) });
    expect(await screen.findByText("Small sample")).toBeInTheDocument();
    expect(screen.getByText(/Single-run numbers are descriptive/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Insights → Performance/ })).toHaveAttribute("href", "/insights/performance");
  });

  it("hides the small-sample warning when every shown rate has at least 10 trials", async () => {
    const big = REC({ counts: { tasks_ok: 18, tasks: 20 }, scores: { task_success_rate: 0.9 } });
    setup({ handler: () => json(data([big])) });
    await screen.findByRole("row", { name: /Ana/ });
    expect(screen.queryByText("Small sample")).toBeNull();
  });

  it("shows every rate with k/n and the extra counts under All metrics", async () => {
    setup({ handler: () => json(data([WITH_STATS()])) });
    await screen.findByRole("row", { name: /Ana/ });
    expect(screen.queryByText("Every rate with its interval")).toBeNull();
    await userEvent.click(screen.getByRole("switch", { name: "All metrics" }));
    const region = screen.getByRole("region", { name: "Every rate with its interval" });
    expect(within(region).getByText("9/11")).toBeInTheDocument();
    expect(within(region).getAllByText("[30–95]").length).toBe(1);
    const other = screen.getByRole("region", { name: "Other counts" });
    expect(within(other).getByRole("columnheader", { name: "Stance changes" })).toBeInTheDocument();
    expect(within(other).getByRole("row", { name: /Ana/ })).toHaveTextContent("6");
  });

  it("exports one CSV row per seat with lo and hi, and the raw response as JSON", async () => {
    const body = data([WITH_STATS(), WITH_STATS({ member_id: "m2", member_name: "Bo, the \"2nd\"" })]);
    setup({ handler: () => json(body) });
    await screen.findByRole("row", { name: /Ana/ });
    await userEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    const [name, csv, type] = vi.mocked(downloadText).mock.calls[0]!;
    expect(name).toBe("argus-performance-r1.csv");
    expect(type).toBe("text/csv");
    const lines = csv.split("\r\n");
    expect(lines).toHaveLength(3);
    expect(lines[0]).toContain("task_success_rate,task_success_rate_lo,task_success_rate_hi");
    expect(lines[0]).toContain("tool_err_timeout");
    expect(lines[1]).toContain("0.523,0.949");
    expect(lines[2]).toContain('"Bo, the ""2nd"""');
    await userEvent.click(screen.getByRole("button", { name: "Download JSON" }));
    const [jname, json_, jtype] = vi.mocked(downloadText).mock.calls[1]!;
    expect(jname).toBe("argus-performance-r1.json");
    expect(jtype).toBe("application/json");
    expect(JSON.parse(json_)).toEqual(JSON.parse(JSON.stringify(body)));
  });

  it("renders without stats: no interval, no metric selector, no calibration, and still exports", async () => {
    setup({ handler: () => json(data([REC()])) });
    const row = await screen.findByRole("row", { name: /Ana/ });
    expect(within(row).queryByText(/\[/)).toBeNull();
    expect(screen.queryByLabelText("Metric")).toBeNull();
    expect(screen.queryByText("Calibration")).toBeNull();
    await userEvent.click(screen.getByRole("switch", { name: "All metrics" }));
    expect(screen.getByText(/Intervals are not available/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Download CSV" }));
    expect(vi.mocked(downloadText).mock.calls[0]![1]).toContain("Ana");
  });

  it("survives null, reversed and non-finite stats", async () => {
    const odd = WITH_STATS({
      stats: {
        rates: { task_success_rate: { k: 1, n: 3, rate: null, lo: Number.NaN, hi: 0.2, higher_is_better: null }, claim_upheld_rate: { k: 0, n: 0, rate: 0.5, lo: 0.9, hi: 0.1, higher_is_better: true } },
        calibration: { n: 3, brier: null, log_loss: null, overconfidence: null, ece: null, auroc: null, bins: [{ lo: null, hi: null, n: 3, mean_p: Number.NaN, mean_y: null }] },
      },
    });
    setup({ handler: () => json(data([odd])) });
    const row = await screen.findByRole("row", { name: /Ana/ });
    expect(within(row).getByText("75% (3/4) [10–90]")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Reliability diagram for Ana" })).toBeInTheDocument();
  });
});

describe("performance model", () => {
  it("formats rates and colours by direction", () => {
    expect(cellFor(REC(), col("Tasks"))).toEqual({ text: "82% (9/11)", tone: "success" });
    expect(cellFor(REC(), col("Fabricated")).tone).toBe("danger"); // lower is better
    expect(cellFor(REC({ scores: { fabricated_citation_rate: 0 } }), col("Fabricated")).tone).toBe("success");
    expect(cellFor(REC(), col("Claims upheld")).text).toBe("75% (3/4)");
  });

  it("returns a dash for null, missing, negative and non-finite values", () => {
    const empty = REC({ counts: {}, scores: {}, cost_usd: -1, tokens_in: Number.NaN });
    for (const c of COLUMNS) expect(cellFor(empty, c).text).toBe("—");
    expect(cellFor(REC({ scores: { task_success_rate: Number.NaN } }), col("Tasks")).text).toBe("—");
  });

  it("drops the counts when they are missing but keeps the rate", () => {
    expect(cellFor(REC({ counts: {} }), col("Tasks")).text).toBe("82%");
  });

  it("counts wins, losses and ties and names unknown members by id", () => {
    const g = buildOutcomeGrid([REC()], [OUT("m1", "zz", 1), OUT("m1", "zz", 0), OUT("m1", "zz", 0.5)]);
    expect(g.members).toEqual([{ id: "m1", name: "Ana" }, { id: "zz", name: "zz" }]);
    expect(g.cells.get("m1|zz")).toEqual({ won: 1, lost: 1, other: 1 });
  });

  it("is empty with no outcomes", () => {
    expect(buildOutcomeGrid([REC()], []).members).toEqual([]);
  });
});
