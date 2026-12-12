import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { downloadText } from "@/features/insights/logic";
import type { AggGroup, Aggregates, Leaderboard, Regressions } from "@/features/performance/queries";
import Performance from "@/routes/insights/Performance";

vi.setConfig({ testTimeout: 20_000 });
vi.mock("@/features/insights/logic", async (orig) => ({ ...(await orig<typeof import("@/features/insights/logic")>()), downloadText: vi.fn() }));

afterEach(() => {
  vi.mocked(downloadText).mockClear();
  vi.restoreAllMocks();
});

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

const rate = (k: number, n: number, over = {}) => ({ k, n, rate: n ? k / n : null, lo: 0.3, hi: 0.8, shrunk: 0.55, sufficient: n >= 10, ...over });
const mean = (m: number) => ({ n: 20, total: m * 20, mean: m, se: 0.1, lo: m * 0.8, hi: m * 1.2, sufficient: true });
const GROUP = (key: string, over: Partial<AggGroup> = {}): AggGroup => ({
  key, label: key, runs: 12, seat_records: 30,
  rates: { claim_upheld_rate: rate(15, 20), task_success_rate: rate(9, 10) },
  means: { cost_usd: mean(0.05), latency_ms: mean(900) },
  ratios: {},
  calibration: { n: 40, pairs_kept: 40, brier: 0.2, brier_se: 0.02, log_loss: 0.55, overconfidence: 0.05, ece: 0.07, ace: 0.06, auroc: 0.71, sufficient: true,
    bins: [{ lo: 0, hi: 0.5, n: 10, mean_p: 0.3, mean_y: 0.25 }, { lo: 0.5, hi: 1, n: 30, mean_p: 0.8, mean_y: 0.75 }] },
  counts: {},
  ...over,
});
const AGG = (groups: AggGroup[], over: Partial<Aggregates> = {}): Aggregates => ({
  group_by: "model", since: "2026-01-01T00:00:00Z", until: "2026-02-01T00:00:00Z", metrics_version: 3, records: 60, truncated: false, groups, metrics: {}, ...over,
});
const BOARD = (over: Partial<Leaderboard> = {}): Leaderboard => ({
  entity: "model", kind: "challenge", since: "2026-01-01T00:00:00Z", metrics_version: 3, outcomes: 50, truncated: false, min_comparisons: 20, min_runs: 5,
  entries: [
    { entity: "gpt-x", rating: 1080, lo: 1010, hi: 1150, rank: 1, comparisons: 40, runs: 9, wins: 28, win_rate: 0.7, win_rate_lo: 0.55, win_rate_hi: 0.82, provisional: false },
    { entity: "tiny-1", rating: 960, lo: 800, hi: 1100, rank: null, comparisons: 4, runs: 1, wins: 1, win_rate: 0.25, win_rate_lo: 0.05, win_rate_hi: 0.7, provisional: true },
  ],
  ...over,
});
const REG = (over: Partial<Regressions> = {}): Regressions => ({
  group_by: "model", recent_since: "a", baseline_since: "b", until: "c", metrics_version: 3, truncated: false, min_recent: 10, min_baseline: 10, alpha: 0.05,
  results: [
    { key: "m1", label: "m1", metric: "claim_upheld_rate", kind: "rate", higher_is_better: true, recent: { k: 5, n: 20, value: 0.25 }, baseline: { k: 40, n: 60, value: 0.67 },
      effect: -0.42, lo: -0.6, hi: -0.2, p: 0.0004, p_adjusted: 0.002, tested: true, regressed: true, improved: false },
    { key: "m2", label: "m2", metric: "cost_usd", kind: "distribution", higher_is_better: false, recent: { n: 12, value: 0.02 }, baseline: { n: 30, value: 0.05 },
      effect: -0.5, lo: null, hi: null, p: 0.01, p_adjusted: 0.03, tested: true, regressed: false, improved: true },
    { key: "m3", label: "m3", metric: "task_success_rate", kind: "rate", higher_is_better: true, recent: { k: 1, n: 2, value: 0.5 }, baseline: { k: 1, n: 3, value: 0.33 },
      effect: null, lo: null, hi: null, p: null, p_adjusted: null, tested: false, regressed: false, improved: false },
  ],
  ...over,
});

interface Mocks { agg?: Aggregates | Response; board?: Leaderboard | Response; regs?: Regressions | Response }
function mock(m: Mocks = {}) {
  const wrap = (v: unknown, fallback: unknown) => (v instanceof Response ? v : json(v ?? fallback));
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    if (url.includes("/performance/aggregates")) return wrap(m.agg, AGG([GROUP("gpt-x"), GROUP("tiny-1", { rates: { claim_upheld_rate: rate(1, 3), task_success_rate: rate(1, 3) } })]));
    if (url.includes("/performance/leaderboard")) return wrap(m.board, BOARD());
    if (url.includes("/performance/regressions")) return wrap(m.regs, REG());
    return json({ error: { code: "not_found", message: url } }, 404);
  });
}
const urls = (spy: ReturnType<typeof mock>) => spy.mock.calls.map((c) => String(c[0]));

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={["/insights/performance"]}><Performance /></MemoryRouter></QueryClientProvider>);
}

describe("Insights performance", () => {
  it("renders the groups forest, calibration, leaderboard and regressions with badges", async () => {
    mock();
    renderPage();
    expect(await screen.findByRole("img", { name: /Claims upheld by model with 95% intervals/ })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Performance" })).toBeInTheDocument();
    expect(screen.getByText("60 seat records")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Reliability diagram for gpt-x" })).toBeInTheDocument();
    expect(await screen.findByRole("img", { name: /model ratings with bootstrap 95% intervals/ })).toBeInTheDocument();
    expect(screen.getByText(/at least 20 comparisons across 5 runs/)).toBeInTheDocument();
    const regs = await screen.findByRole("region", { name: "Regressions" });
    const rows = within(regs).getAllByRole("row");
    expect(within(rows[1]!).getByText("Regressed")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("-42.0 pts [-60.0 to -20.0]")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("<0.001")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("0.002")).toBeInTheDocument();
    expect(within(rows[2]!).getByText("Improved")).toBeInTheDocument();
    expect(within(rows[3]!).getByText("Too few")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Read the full definitions/ })).toHaveAttribute("href", expect.stringContaining("docs/concepts/performance.md"));
  });

  it("mutes groups with too few trials and labels them", async () => {
    mock();
    renderPage();
    const chart = await screen.findByRole("img", { name: /Claims upheld by model/ });
    expect(chart).toBeInTheDocument();
    await userEvent.click(within(screen.getByRole("heading", { level: 2, name: "Claims upheld" }).closest("section")!).getByRole("button", { name: "View as table" }));
    const table = screen.getByRole("table", { name: "Claims upheld" });
    expect(within(table).getByRole("row", { name: /tiny-1/ })).toHaveTextContent("too few");
    expect(within(table).getByRole("row", { name: /gpt-x/ })).toHaveTextContent("yes");
    expect(within(table).getByRole("row", { name: /tiny-1/ })).toHaveTextContent("55%"); // shrunk
  });

  it("queries with the chosen group, window and metric", async () => {
    const spy = mock();
    renderPage();
    await screen.findByRole("img", { name: /Claims upheld by model/ });
    expect(urls(spy)).toEqual(expect.arrayContaining([
      "/api/v1/performance/aggregates?group_by=model&days=30",
      "/api/v1/performance/leaderboard?entity=model&days=30",
      "/api/v1/performance/regressions?group_by=model&recent_days=7&baseline_days=30",
    ]));
    await userEvent.selectOptions(screen.getByLabelText("Group by"), "role");
    await waitFor(() => expect(urls(spy)).toContain("/api/v1/performance/aggregates?group_by=role&days=30"));
    expect(urls(spy)).toContain("/api/v1/performance/regressions?group_by=role&recent_days=7&baseline_days=30");
    await userEvent.selectOptions(screen.getByLabelText("Window"), "90");
    await waitFor(() => expect(urls(spy)).toContain("/api/v1/performance/aggregates?group_by=role&days=90"));
    expect(urls(spy)).toContain("/api/v1/performance/leaderboard?entity=model&days=90");
    await userEvent.selectOptions(screen.getByLabelText("Metric"), "task_success_rate");
    expect(await screen.findByRole("img", { name: /Tasks finished ok by model/ })).toBeInTheDocument();
  });

  it("warns when any result is truncated", async () => {
    mock({ board: BOARD({ truncated: true }) });
    renderPage();
    expect(await screen.findByText("Results are truncated")).toBeInTheDocument();
  });

  it("exports groups, leaderboard and regressions as CSV and JSON", async () => {
    mock();
    renderPage();
    await screen.findByRole("img", { name: /Ratings|ratings/ });
    await userEvent.click(screen.getByRole("button", { name: "CSV of groups" }));
    const [name, csv] = vi.mocked(downloadText).mock.calls[0]!;
    expect(name).toMatch(/^argus-groups-\d{4}-\d{2}-\d{2}\.csv$/);
    expect(csv.split("\r\n")[0]).toContain("claim_upheld_rate_lo");
    expect(csv.split("\r\n")).toHaveLength(3);
    await userEvent.click(screen.getByRole("button", { name: "CSV of leaderboard" }));
    expect(vi.mocked(downloadText).mock.calls[1]![1]).toContain("gpt-x,1,1080,1010,1150");
    await userEvent.click(await screen.findByRole("button", { name: "JSON of regressions" }));
    expect(JSON.parse(vi.mocked(downloadText).mock.calls[2]![1]).results).toHaveLength(3);
  });

  it("shows empty states", async () => {
    mock({ agg: AGG([]), board: BOARD({ entries: [] }), regs: REG({ results: [] }) });
    renderPage();
    expect(await screen.findByText("No performance records in this window")).toBeInTheDocument();
    expect(await screen.findByText(/nothing to rank yet/)).toBeInTheDocument();
    expect(await screen.findByText("Nothing to compare yet.")).toBeInTheDocument();
    expect(screen.getByLabelText("Metric")).toBeDisabled();
  });

  it("shows an error with retry for one failing section and keeps the others", async () => {
    let fail = true;
    mock({});
    const base = vi.mocked(globalThis.fetch).getMockImplementation()!;
    vi.mocked(globalThis.fetch).mockImplementation(async (input, init) =>
      fail && String(input).includes("/leaderboard") ? json({ error: { code: "boom", message: "Boom" } }, 500) : base(input, init));
    renderPage();
    expect(await screen.findByRole("img", { name: /Claims upheld by model/ })).toBeInTheDocument();
    const retry = await screen.findByRole("button", { name: /retry|try again/i });
    fail = false;
    await userEvent.click(retry);
    expect(await screen.findByRole("img", { name: /ratings with bootstrap/ })).toBeInTheDocument();
  });

  it("shows an error when the aggregates fail", async () => {
    mock({ agg: json({ error: { code: "boom", message: "Boom" } }, 500) });
    renderPage();
    expect(await screen.findAllByRole("button", { name: /retry|try again/i })).not.toHaveLength(0);
  });

  it("does not crash on NaN, null and reversed intervals, or missing rates, bins and means", async () => {
    const odd = GROUP("odd", {
      rates: { claim_upheld_rate: { k: 0, n: 0, rate: null, lo: null, hi: Number.NaN, shrunk: null, sufficient: false } },
      means: { cost_usd: { n: 0, total: 0, mean: null, se: null, lo: null, hi: null, sufficient: false } },
      calibration: { n: 0, pairs_kept: 0, brier: null, brier_se: null, log_loss: null, overconfidence: null, ece: null, ace: null, auroc: null, sufficient: false },
    });
    const reversed = GROUP("reversed", { rates: { claim_upheld_rate: rate(5, 10, { lo: 0.9, hi: 0.1 }) }, means: {} });
    mock({
      agg: AGG([odd, reversed, GROUP("x".repeat(300))]),
      board: BOARD({ entries: [{ entity: "n", rating: null, lo: null, hi: null, rank: null, comparisons: 0, runs: 0, wins: 0, win_rate: null, win_rate_lo: null, win_rate_hi: null, provisional: true }] }),
      regs: REG({ results: [{ ...REG().results[0]!, effect: Number.NaN, p: null, lo: 0.5, hi: -0.5 }] }),
    });
    const { container } = renderPage();
    expect(await screen.findByRole("img", { name: /Claims upheld by model/ })).toBeInTheDocument();
    await screen.findByRole("region", { name: "Regressions" });
    expect(container.innerHTML).not.toContain("NaN");
  });

  it("has no axe violations", async () => {
    mock();
    const { container } = renderPage();
    await screen.findByRole("img", { name: /model ratings with bootstrap/ });
    await screen.findByRole("region", { name: "Regressions" });
    const results = await axe.run(container);
    expect(results.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(" | ")}`)).toEqual([]);
  });
});
