import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import RunPerformance from "@/components/viz/performance/RunPerformance";
import { buildOutcomeGrid, cellFor, COLUMNS } from "@/components/viz/performance/model";
import type { PairOutcome, SeatRecord } from "@/features/performance/queries";
import { emptyRun } from "@/stores/run";
import { useToasts } from "@/stores/toast";

afterEach(() => {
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
  render(<QueryClientProvider client={qc}><RunPerformance run={run} /></QueryClientProvider>);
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
        <QueryClientProvider client={qc}><RunPerformance run={{ ...emptyRun("r1"), status }} /></QueryClientProvider>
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
    expect(await screen.findByText("50%")).toBeInTheDocument();
    expect(screen.getByText("Challenge outcomes")).toBeInTheDocument();
    expect(screen.getAllByText("ghost").length).toBeGreaterThan(0);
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
