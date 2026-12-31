// The Lab's interface (docs/design/ui-spec.md, and the plan's interaction rules): cost before
// commitment, closed results, one warning in place, the matrix keyboard, and the data class wherever
// a number is shown or exported.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { createMemoryRouter, RouterProvider, useLocation, type RouteObject } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { appRoutes } from "@/app/router";
import { chartSvg } from "@/components/lab/exportSvg";
import { spread } from "@/components/lab/SimulationChart";
import { AppShell } from "@/components/layout/AppShell";
import { downloadText } from "@/features/insights/logic";
import { coverage, groupResults, nextStage, parseAgents, repeatFor, seedText, startLabel } from "@/features/lab/logic";
import type { ResultRow, StageInfo } from "@/features/lab/types";
import { useSession } from "@/stores/session";
import { useToasts } from "@/stores/toast";

import {
  scriptedClosedGate, scriptedConfirmResults, scriptedConfirmRunning, scriptedFrozen, scriptedFrozenProtocol, scriptedGate, scriptedLabApi, scriptedMatrix, scriptedPilotGate,
  scriptedProtocol, scriptedResults, scriptedStage, scriptedStatus, scriptedStudy, scriptedTrial,
} from "./scriptedLab";

vi.setConfig({ testTimeout: 20_000 });
vi.mock("@/features/insights/logic", async (orig) => ({ ...(await orig<typeof import("@/features/insights/logic")>()), downloadText: vi.fn() }));

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const fail = (status: number, code: string, message: string, details: object = {}) => json({ error: { code, message, details } }, status);

function mockApi(over: Parameters<typeof scriptedLabApi>[0] = {}) {
  const answer = scriptedLabApi(over);
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    if (!url.includes("/api/v1/research")) return url.includes("/runs") ? json([]) : fail(404, "not_found", url);
    const body = answer((init?.method ?? "GET").toUpperCase(), url, init ?? {});
    return body instanceof Response ? body.clone() : body === undefined ? fail(404, "not_found", url) : json(body);
  });
}
const calls = (spy: ReturnType<typeof mockApi>, method: string, part: string) =>
  spy.mock.calls.filter(([u, i]) => String(u).includes(part) && (i?.method ?? "GET").toUpperCase() === method);

const realMatchMedia = window.matchMedia;
/** Desktop unless a test asks for a phone. */
function screenWidth(px: number) {
  window.matchMedia = ((q: string) => ({
    ...realMatchMedia(q), media: q, matches: px >= Number(/min-width:\s*(\d+)px/.exec(q)?.[1] ?? Infinity),
    addEventListener() {}, removeEventListener() {},
  })) as typeof window.matchMedia;
}

const Where = () => { const l = useLocation(); return <output data-testid="where">{l.pathname + l.search + l.hash}</output>; };
const where = () => screen.getByTestId("where").textContent;

/** The app's own Lab routes, with a stand-in for the run workspace. */
function renderLab(path: string, shell = false) {
  const lab = appRoutes.filter((r) => String(r.path).startsWith("lab"));
  const children = [...lab, { path: "*", element: <h1>Elsewhere</h1> }] as RouteObject[];
  const wrap = shell ? <AppShell /> : undefined;
  const routes: RouteObject[] = wrap ? [{ element: wrap, children }] : children;
  const router = createMemoryRouter(routes.map((r) => (shell ? r : { ...r, element: <main>{r.element}<Where /></main> }) as RouteObject), { initialEntries: [path] });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return { ...render(<QueryClientProvider client={qc}><RouterProvider router={router} /></QueryClientProvider>), router };
}

beforeEach(() => {
  screenWidth(1440);
  vi.mocked(downloadText).mockClear();
  useSession.setState({ user: { id: "u1", email: "ada@example.com", display_name: "Ada", is_admin: true, created_at: "2026-01-01T00:00:00Z" }, status: "authenticated", bootError: null });
});
afterEach(() => {
  vi.restoreAllMocks();
  window.matchMedia = realMatchMedia;
  delete document.documentElement.dataset.theme;
});

const study = (stages: StageInfo[], over = {}) => ({ "GET /studies/s1": scriptedStudy(stages, over) });
const smokeDone = scriptedStage({ stage: "smoke", data_class: "pilot", planned: 10, done: 10, cost_usd: 0.1, cap_usd: 1 });

describe("Lab menu item", () => {
  it("is absent when the feature is off", async () => {
    const spy = mockApi({ "GET /status": fail(404, "not_found", "Not found") });
    renderLab("/nowhere", true);
    await waitFor(() => expect(calls(spy, "GET", "/research/status")).toHaveLength(1));
    const nav = screen.getByRole("navigation", { name: "Primary" });
    expect(within(nav).getByRole("link", { name: "Insights" })).toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: "Lab" })).not.toBeInTheDocument();
  });

  it("is absent when the server is down or says the Lab is switched off", async () => {
    for (const status of [fail(503, "down", "Down"), { ...scriptedStatus(), enabled: false }]) {
      const spy = mockApi({ "GET /status": status });
      const { unmount } = renderLab("/nowhere", true);
      await waitFor(() => expect(calls(spy, "GET", "/research/status")).toHaveLength(1));
      expect(screen.queryByRole("link", { name: "Lab" })).not.toBeInTheDocument();
      unmount();
      vi.restoreAllMocks();
    }
  });

  it("follows Insights when the feature is on, and in the phone's More list", async () => {
    mockApi();
    renderLab("/nowhere", true);
    const nav = screen.getByRole("navigation", { name: "Primary" });
    expect(await within(nav).findByRole("link", { name: "Lab" })).toHaveAttribute("href", "/lab");
    expect(within(nav).getAllByRole("link").map((l) => l.textContent).slice(-3)).toEqual(["Insights", "Lab", "Settings"]);
    await userEvent.click(within(screen.getByRole("navigation", { name: "Primary mobile" })).getByRole("button", { name: /More/ }));
    expect(within(await screen.findByRole("dialog", { name: "More" })).getByRole("link", { name: "Lab" })).toBeInTheDocument();
  });

  it("explains a Lab page opened while the feature is off", async () => {
    mockApi({ "GET /status": fail(404, "not_found", "Not found"), "GET /studies": fail(404, "not_found", "Not found") });
    renderLab("/lab");
    expect(await screen.findByRole("heading", { name: "The Lab is not switched on" })).toBeInTheDocument();
  });
});

describe("Scripted data carries its badge", () => {
  it("in the chart, in the table view and in the downloaded image of a simulation", async () => {
    mockApi();
    renderLab("/lab/simulations");
    const card = (await screen.findByRole("heading", { name: "Chance of at least one false finding" })).closest("section")!;
    expect(within(card).getByTestId("data-class")).toHaveTextContent("Scripted data");
    expect(within(card).getByRole("img", { name: /scripted teams/ })).toBeInTheDocument();
    expect(card).toHaveTextContent("seed 20270102");

    await userEvent.click(within(card).getByRole("button", { name: /^Download image/ }));
    const [file, svg, type] = vi.mocked(downloadText).mock.calls[0]!;
    expect(file).toMatch(/-scripted\.svg$/);
    expect(type).toBe("image/svg+xml");
    const doc = new DOMParser().parseFromString(svg, "image/svg+xml");
    expect(doc.querySelector("parsererror")).toBeNull();
    expect(doc.querySelector("[data-class='scripted']")!.textContent).toContain("Scripted data");
    expect([...doc.querySelectorAll("text")].map((t) => t.textContent).join(" ")).toContain("seed 20270102");
    expect(svg).not.toMatch(/var\(--| class="/); // stands on its own, outside the app's styles

    await userEvent.click(within(card).getByRole("button", { name: "View as table" }));
    expect(within(card).getByTestId("data-class")).toHaveTextContent("Scripted data");
    const rows = within(within(card).getByRole("table")).getAllByRole("row");
    expect(within(rows[0]!).getAllByRole("columnheader")[1]).toHaveTextContent("Data class");
    expect(rows).toHaveLength(6);
    rows.slice(1).forEach((r) => expect(within(r).getAllByRole("cell")[0]).toHaveTextContent("Scripted"));
  });

  it("on every results chart, and on the scripted reference row among model rows", async () => {
    mockApi({ ...study([scriptedStage({ stage: "confirm", data_class: "confirmatory" })], scriptedFrozen), "GET /studies/s1/results": scriptedConfirmResults });
    renderLab("/lab/studies/s1/results");
    const card = (await screen.findByRole("heading", { name: /^H1\./ })).closest("section")!;
    expect(within(card).getAllByTestId("data-class").map((b) => b.textContent)).toEqual(["Confirmatory data", "Scripted data"]);
    expect(within(card).getAllByText("Scripted team").length).toBeGreaterThan(0);
    await userEvent.click(within(card).getByRole("button", { name: "View as table" }));
    const table = within(card).getByRole("table");
    expect(within(table).getByRole("row", { name: /Scripted team/ })).toHaveTextContent(/^Scripted teamScripted/);
    // A model without a result shows the mark for a missing value, never a zero.
    const model = within(table).getByRole("row", { name: /model-1/ });
    expect(within(model).getAllByRole("cell").map((c) => c.textContent)).toEqual(["Confirmatory", "-", "-", "-", "-", "-", "-", "-"]);
  });

  it("writes the class of any chart into the exported drawing", () => {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("width", "300");
    svg.setAttribute("height", "100");
    svg.innerHTML = '<text class="text-xs font-semibold" style="fill: rgb(var(--text))">x</text>';
    const out = chartSvg(svg, { title: "T", dataClass: "pilot", source: "S" });
    expect(out).toContain("Pilot data");
    // Every line of a narrow picture fits its width, the source line with the seed included.
    svg.setAttribute("width", "240");
    const narrow = new DOMParser().parseFromString(chartSvg(svg, { title: "Chance of at least one false finding", dataClass: "scripted", source: "Argus Lab simulation. 20,000 datasets per team size, 160 tests, seed 20270102." }), "image/svg+xml");
    const lines = [...narrow.querySelectorAll("svg > text, [data-class] text")].map((t) => t.textContent!);
    expect(Math.max(...lines.map((l) => l.length))).toBeLessThanOrEqual(40);
    expect(lines.join(" ")).toContain("seed 20270102.");
    expect(out).toMatch(/font-size: 12px/);
    expect(out).toMatch(/fill: rgb\(28, 24, 19\)/);
  });
});

describe("Closed results", () => {
  const running = { ...study([scriptedStage(), scriptedConfirmRunning], scriptedFrozen) };

  it("a running confirmatory stage shows progress, cost and failures and no estimate", async () => {
    const spy = mockApi({ ...running, "GET /studies/s1/results": scriptedConfirmResults });
    const { container } = renderLab("/lab/studies/s1/results");
    expect(await screen.findByRole("heading", { name: "Results are closed until the stage is complete" })).toBeInTheDocument();
    expect(within(screen.getByRole("article", { name: "Progress" })).getByText(/100/)).toHaveTextContent("100 of 240 trials");
    expect(screen.getByRole("article", { name: "Cost" })).toHaveTextContent("$1.00of cap $10.00");
    expect(screen.getByRole("article", { name: "Failed" })).toHaveTextContent("3");
    expect(screen.getByRole("article", { name: "Void" })).toHaveTextContent("2 of 240");
    // No estimate is drawn, and none is even fetched.
    expect(container.querySelector("svg[role='img']")).toBeNull();
    expect(screen.queryByRole("heading", { name: /^H1\./ })).not.toBeInTheDocument();
    expect(calls(spy, "GET", "/results")).toHaveLength(0);
  });

  it("stays closed when the server marks the answer as blinded", async () => {
    mockApi({ ...study([{ ...scriptedConfirmRunning, blinded: false }], scriptedFrozen), "GET /studies/s1/results": { ...scriptedConfirmResults, blinded: true } });
    const { container } = renderLab("/lab/studies/s1/results");
    expect(await screen.findByRole("heading", { name: /Results are closed/ })).toBeInTheDocument();
    expect(container.querySelector("svg[role='img']")).toBeNull();
  });

  it("opens early only with a reason, which is recorded", async () => {
    const spy = mockApi({ ...running, "POST /studies/s1/unblind": {} });
    renderLab("/lab/studies/s1/results");
    await userEvent.click(await screen.findByRole("button", { name: "Open results early" }));
    await userEvent.click(screen.getByRole("button", { name: "Open and record a deviation" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Give the reason.");
    expect(calls(spy, "POST", "/unblind")).toHaveLength(0);
    await userEvent.type(screen.getByLabelText(/Why do they need to open now/), "Scripted reason");
    await userEvent.click(screen.getByRole("button", { name: "Open and record a deviation" }));
    await waitFor(() => expect(calls(spy, "POST", "/unblind")).toHaveLength(1));
    expect(JSON.parse(String(calls(spy, "POST", "/unblind")[0]![1]!.body))).toEqual({ stage: "confirm", reason: "Scripted reason" });
  });

  it("can be stopped from any tab", async () => {
    const spy = mockApi({ ...running, "POST /studies/s1/stop": { ...scriptedConfirmRunning, state: "stopped" } });
    renderLab("/lab/studies/s1/trials");
    expect(await screen.findByText(/Estimates open when the stage is complete/)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Run a stage" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Stop confirmatory stage" }));
    await waitFor(() => expect(calls(spy, "POST", "/stop")).toHaveLength(1));
  });
});

describe("Starting a stage", () => {
  it("shows the estimate and the cap on the button, and starts once with an idempotency key", async () => {
    let tries = 0;
    const spy = mockApi({
      ...study([scriptedStage(), smokeDone]), "GET /studies/s1/stages/pilot/gate": scriptedPilotGate,
      "POST /studies/s1/stages/pilot/start": () => (++tries === 1 ? fail(502, "bad_gateway", "Bad gateway") : scriptedStage({ stage: "pilot" })),
    });
    renderLab("/lab/studies/s1/trials");
    const start = await screen.findByRole("button", { name: "Start pilot, about $4.00, cap $5.00" });
    expect(screen.getByText(/240 trials/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Spending cap, USD"), "3");
    expect(start).toHaveAccessibleName("Start pilot, about $4.00, cap $3.00");
    // The gate is asked again with the new cap, and the button waits for its answer.
    await waitFor(() => expect(calls(spy, "GET", "/gate?repeat=0&max_usd=3")).toHaveLength(1));
    await waitFor(() => expect(start).toBeEnabled());
    await userEvent.click(start);
    expect(await screen.findByText("The stage did not start")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /^Start pilot/ }));
    await waitFor(() => expect(calls(spy, "POST", "/start")).toHaveLength(2));
    const [a, b] = calls(spy, "POST", "/start").map(([, i]) => new Headers(i!.headers).get("Idempotency-Key"));
    expect(a).toBeTruthy();
    expect(b).toBe(a); // the retry of a lost answer is the same start
    expect(JSON.parse(String(calls(spy, "POST", "/start")[0]![1]!.body))).toEqual({ repeat: 0, max_usd: 3 });
  });

  it("is replaced by the reason and a link to the failing check when a gate fails", async () => {
    mockApi({ ...study([scriptedStage(), smokeDone]), "GET /studies/s1/stages/pilot/gate": scriptedClosedGate });
    renderLab("/lab/studies/s1/trials");
    expect(await screen.findByText("Check C10 failed: the overseer's input was cut.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open check C10" })).toHaveAttribute("href", "/lab/checks?study=s1#C10");
    expect(screen.queryByRole("button", { name: /^Start/ })).not.toBeInTheDocument();
  });

  it("asks for a cap in place of the button, and points to the protocol for what is put right there", async () => {
    mockApi({
      ...study([scriptedStage()]),
      "GET /studies/s1/stages/smoke/gate": scriptedGate({ can_start: false, data_class: "pilot", reasons: [{ code: "cap_missing", text: "Set a cap (--max-usd)", check_id: null }] }),
      "GET /studies/s1/stages/confirm/gate": scriptedGate({ can_start: false, reasons: [{ code: "not_frozen", text: "Run: argus-lab freeze", check_id: null }] }),
    });
    renderLab("/lab/studies/s1/trials");
    expect(await screen.findByText("Set a spending cap for this stage.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Start/ })).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Spending cap, USD"), "2");
    expect(await screen.findByRole("button", { name: "Start smoke stage, cap $2.00" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("radio", { name: "Confirmatory" }));
    expect(await screen.findByText("The protocol is not frozen.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open the protocol" })).toHaveAttribute("href", "/lab/studies/s1/protocol");
  });

  it("drops a refusal once the input it was about changes", async () => {
    mockApi({
      ...study([scriptedStage(), smokeDone]), "GET /studies/s1/stages/pilot/gate": scriptedPilotGate,
      "POST /studies/s1/stages/pilot/start": fail(409, "stage_refused", "Refused", { reasons: [{ code: "cap_too_small", text: "A cap of $0.01 has no room for one trial.", check_id: null }] }),
    });
    renderLab("/lab/studies/s1/trials");
    const cap = await screen.findByLabelText("Spending cap, USD");
    await userEvent.type(cap, "0.01");
    await waitFor(() => expect(screen.getByRole("button", { name: /^Start pilot/ })).toBeEnabled());
    await userEvent.click(screen.getByRole("button", { name: /^Start pilot/ }));
    expect(await screen.findByText(/no room for one trial/)).toBeInTheDocument();
    await userEvent.clear(cap);
    await userEvent.type(cap, "4");
    expect(await screen.findByRole("button", { name: "Start pilot, about $4.00, cap $4.00" })).toBeInTheDocument();
  });

  it("says that there is no basis for an estimate before the smoke stage", async () => {
    mockApi({ ...study([scriptedStage()]), "GET /studies/s1/stages/smoke/gate": scriptedGate({ cap_usd: 1, data_class: "pilot" }) });
    renderLab("/lab/studies/s1/trials");
    expect(await screen.findByRole("button", { name: "Start smoke stage, cap $1.00" })).toBeInTheDocument();
    expect(screen.getByText(/no basis for a cost estimate yet/)).toBeInTheDocument();
  });

  it("offers the scripted stage when there are no model results yet", async () => {
    mockApi(study([]));
    renderLab("/lab/studies/s1/results");
    expect(await screen.findByRole("heading", { name: "No model results yet" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Start scripted stage, no cost" })).toBeInTheDocument();
  });

  it("works out the next stage, its repeat and its label", () => {
    expect(nextStage([])).toBe("scripted");
    expect(nextStage([scriptedStage(), smokeDone])).toBe("pilot");
    expect(nextStage([scriptedStage(), { ...smokeDone, state: "stopped" }])).toBe("smoke");
    expect(repeatFor([scriptedStage()], "scripted")).toEqual({ repeat: 1, resume: false });
    expect(repeatFor([scriptedStage({ state: "stopped" })], "scripted")).toEqual({ repeat: 0, resume: true });
    expect(repeatFor([scriptedStage({ stage: "confirm" })], "confirm")).toEqual({ repeat: 0, resume: false });
    expect(startLabel("pilot", scriptedPilotGate, null, true)).toBe("Continue pilot, about $4.00, no cap set");
  });
});

describe("Trial matrix", () => {
  const setup = async (over = {}) => {
    const spy = mockApi({ ...study([scriptedConfirmRunning], scriptedFrozen), ...over });
    const view = renderLab("/lab/studies/s1/trials");
    const grid = await screen.findByRole("grid", { name: /Trials by condition and unit/ });
    return { spy, grid, ...view };
  };

  it("names each cell by condition, unit and state, and never by outcome", async () => {
    const { grid } = await setup();
    expect(within(grid).getAllByRole("rowheader")).toHaveLength(6);
    expect(within(grid).getByRole("button", { name: "Condition A, noise/0001, done" })).toBeInTheDocument();
    expect(within(grid).getByRole("button", { name: "Condition D, noise/0007, void" })).toBeInTheDocument();
    expect(within(grid).getByRole("button", { name: "Condition B, noise/0017, running" })).toBeInTheDocument();
    expect(within(grid).getByRole("button", { name: "Condition F, noise/0040, waiting" })).toBeInTheDocument();
    expect(grid.textContent).not.toMatch(/fail|success|score/i);
    expect(within(screen.getByRole("list", { name: "Legend" })).getAllByRole("listitem").map((l) => l.textContent)).toEqual(["done", "running", "waiting", "void"]);
  });

  it("moves with the arrow keys, keeps one tab stop, and opens the trial's run with Enter", async () => {
    const { grid } = await setup();
    const cell = (name: string) => within(grid).getByRole("button", { name });
    cell("Condition A, noise/0001, done").focus();
    await userEvent.keyboard("{ArrowRight}{ArrowRight}{ArrowDown}");
    expect(cell("Condition B, noise/0003, done")).toHaveFocus();
    expect(within(grid).getAllByRole("button").filter((b) => b.tabIndex === 0)).toHaveLength(1);
    await userEvent.keyboard("{ArrowLeft}{ArrowUp}{ArrowUp}");
    expect(cell("Condition A, noise/0002, done")).toHaveFocus();
    await userEvent.keyboard("{End}");
    expect(cell("Condition A, noise/0040, waiting")).toHaveFocus();
    await userEvent.keyboard("{Control>}{End}{/Control}");
    expect(cell("Condition F, noise/0040, waiting")).toHaveFocus();
    await userEvent.keyboard("{Control>}{Home}{/Control}{ArrowDown}{Enter}");
    await waitFor(() => expect(where()).toBe("/runs/run-t-B-1"));
  });

  it("describes a trial that has no run in place", async () => {
    const { grid } = await setup({ "GET /trials/t-D-7": scriptedTrial("t-D-7", {
      state: "void", run_id: null, attempts_log: [{ number: 1, outcome: "void", category: "provider_5xx", error: "Scripted outage", cost_usd: null, served_models: [], started_at: null, finished_at: null }],
    }) });
    await userEvent.click(within(grid).getByRole("button", { name: "Condition D, noise/0007, void" }));
    expect(await screen.findByRole("heading", { name: "Trial noise/0007, condition D" })).toBeInTheDocument();
    expect(await screen.findByText("Scripted outage")).toBeInTheDocument();
    expect(where()).toBe("/lab/studies/s1/trials");
  });

  it("becomes a list per condition on a phone, with a select in place of the tabs", async () => {
    screenWidth(390);
    mockApi(study([scriptedConfirmRunning], scriptedFrozen));
    renderLab("/lab/studies/s1/trials");
    const list = await screen.findByRole("list", { name: /Trials by condition and unit/ });
    expect(screen.queryByRole("grid")).not.toBeInTheDocument();
    expect(within(list).getByText("One analyst", { exact: false }).closest("summary")).toHaveTextContent(/16 done.*1 running.*23 waiting/);
    expect(screen.getByRole("button", { name: "Stop confirmatory stage" })).toBeInTheDocument();
    const nav = screen.getByLabelText("Section");
    await userEvent.selectOptions(nav, "Results");
    await waitFor(() => expect(where()).toBe("/lab/studies/s1/results"));
  });

  it("pages a stage with more units than fit", async () => {
    await setup({ "GET /studies/s1/matrix": scriptedMatrix(150) });
    expect(screen.getByText("Units 1 to 120 of 150")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getByText("Units 121 to 150 of 150")).toBeInTheDocument();
  });
});

describe("Protocol", () => {
  it("lists the values to fill and keeps Freeze away until they are filled", async () => {
    mockApi();
    renderLab("/lab/studies/s1/protocol");
    expect(await screen.findByText("6 values to fill before it can be frozen")).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Values to fill" })).getByText("budget.stage_usd")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Freeze protocol" })).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Conditions table" })).toHaveTextContent("report+ledger");
  });

  it("shows syntax errors, then the server's errors by path, and saves", async () => {
    let saves = 0;
    const spy = mockApi({ "PUT /studies/s1/protocol": () => (++saves === 1
      ? fail(422, "invalid_manifest", "Not accepted", { errors: [{ loc: ["body", "manifest", "units", "per_world"], msg: "must be at least 1" }] }) : scriptedProtocol()) });
    renderLab("/lab/studies/s1/protocol");
    await userEvent.click(await screen.findByRole("button", { name: "Edit protocol" }));
    const box = screen.getByLabelText("Protocol as JSON");
    await userEvent.clear(box);
    await userEvent.click(box);
    await userEvent.paste("{ nope");
    await userEvent.click(screen.getByRole("button", { name: "Save protocol" }));
    expect(screen.getByText(/This is not valid JSON/)).toBeInTheDocument();
    expect(calls(spy, "PUT", "/protocol")).toHaveLength(0);
    await userEvent.clear(box);
    await userEvent.click(box);
    await userEvent.paste('{"units": {"per_world": 0}}');
    await userEvent.click(screen.getByRole("button", { name: "Save protocol" }));
    expect(await screen.findByText("units.per_world")).toBeInTheDocument();
    expect(screen.getByText(/must be at least 1/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save protocol" }));
    await waitFor(() => expect(screen.queryByLabelText("Protocol as JSON")).not.toBeInTheDocument());
  });

  it("freezes in a dialog that lists what becomes permanent and wants the study key", async () => {
    const spy = mockApi({
      "GET /studies/s1/protocol": scriptedProtocol({ pilot_values: [] }),
      "POST /studies/s1/freeze": fail(409, "freeze_refused", "Refused", { reasons: [{ code: "check_missing", text: "Check C3 has not run on this commit.", check_id: "C3" }] }),
    });
    renderLab("/lab/studies/s1/protocol");
    await userEvent.click(await screen.findByRole("button", { name: "Freeze protocol" }));
    const dialog = await screen.findByRole("dialog", { name: "Freeze protocol v1?" });
    expect(within(dialog).getByText("The text of every prompt, by its hash")).toBeInTheDocument();
    const confirm = within(dialog).getByRole("button", { name: "Freeze protocol" });
    expect(confirm).toBeDisabled();
    await userEvent.type(within(dialog).getByLabelText("Type team-fdr to confirm"), "team-fdr");
    await userEvent.click(confirm);
    expect(await within(dialog).findByRole("link", { name: "Open check C3" })).toBeInTheDocument();
    expect(JSON.parse(String(calls(spy, "POST", "/freeze")[0]![1]!.body))).toEqual({ confirm_key: "team-fdr" });
    expect((await axe.run(dialog)).violations.map((v) => v.id)).toEqual([]);
  });
});

describe("Results, evidence and checks", () => {
  it("puts the trust panel beside the estimates and says when trials are void or the numbers are old", async () => {
    mockApi({ "GET /studies/s1/results": scriptedResults({ void_share: [{ condition: "D", share: 0.05 }, { condition: "A", share: 0.01 }], stale: true, complete: false }) });
    renderLab("/lab/studies/s1/results");
    const trust = await screen.findByRole("region", { name: "Can this result be trusted?" });
    expect(within(trust).getAllByRole("listitem")).toHaveLength(6);
    expect(within(trust).getAllByText("pending")).toHaveLength(2);
    expect(screen.getByText("Over 2% of trials are void in one condition")).toBeInTheDocument();
    expect(screen.getByText(/D: 5%/)).toBeInTheDocument();
    expect(screen.getByText("The trials changed after this was computed")).toBeInTheDocument();
    expect(screen.getByText("Part of the stage is missing")).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: /the trials behind Scripted team, H1/ })[0]).toHaveAttribute("href", "/lab/studies/s1/trials?stage=scripted&repeat=0&model=scripted%2Fteam&list=1");
  });

  it("shows both conditions beside each difference, a null like any other, and what was left out", async () => {
    mockApi();
    renderLab("/lab/studies/s1/results");
    const card = async (name: RegExp) => (await screen.findByRole("heading", { name })).closest("section")!;
    const h1 = await card(/^H1\. B above A on any false finding$/);
    expect(h1).toHaveTextContent("B 35%, A 5%. p <0.001, corrected <0.001.");
    expect(h1).toHaveTextContent(/all 3 main comparisons to hold together/);
    const h2 = await card(/^H2\./);
    expect(h2).toHaveTextContent("2 units left out because one condition has no answer.");
    expect(h2).toHaveTextContent("Failed trials count as failures (1 in D). Without them the difference is +90 pts.");
    const none = await card(/^H3\./);
    expect(within(none).getByRole("img", { name: /^H3/ })).toBeInTheDocument();
    await userEvent.click(within(none).getByRole("button", { name: "View as table" }));
    expect(within(none).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Model", "Data class", "B", "C", "Difference", "95% interval", "p", "Corrected p", "Units"]);
    expect(within(none).getAllByRole("cell").map((c) => c.textContent)).toEqual(["Scripted", "35%", "35%", "0 pts", "-5 to +5 pts", "0.500", "0.500", "200"]);
  });

  it("puts the conditions of one outcome in one chart, as rates and not as differences", async () => {
    mockApi();
    renderLab("/lab/studies/s1/results");
    const card = (await screen.findByRole("heading", { name: "Any false finding, by condition" })).closest("section")!;
    expect(within(card).getByTestId("data-class")).toHaveTextContent("Scripted data");
    expect(card).not.toHaveTextContent("pts");
    expect(within(card).getByRole("link", { name: "D" })).toHaveAttribute("href", expect.stringContaining("arm=D"));
    await userEvent.click(within(card).getByRole("button", { name: "View as table" }));
    expect(within(card).getAllByRole("rowheader").map((h) => h.textContent)).toEqual(["A", "B", "C", "D", "E", "F"]);
  });

  it("draws the study's own estimates by their label, rates from zero and differences around it", async () => {
    const row = (over: Partial<ResultRow>): ResultRow => ({ ...scriptedResults().results[0]!, p_value: null, p_adjusted: null, ...over });
    mockApi({
      "GET /studies/s1/results": scriptedResults({
        results: [
          row({ id: "n", kind: "net", contrast: "net:hold:flagged", label: "Net value of hold over a placebo", detail: { arms: ["hold", "placebo_1"], outcome: "success", level: 0.95 } }),
          row({ id: "h", kind: "destruction", contrast: "destruction:hold", label: "Right answers lost to hold", detail: { arms: ["placebo_1", "placebo_2", "hold"], outcome: "success", level: 0.95 } }),
          row({ id: "t", kind: "trigger_rate", contrast: "trigger_rate", label: "Tasks the overseer objected to", detail: { arms: ["placebo_1"], outcome: "triggered" } }),
        ],
      }),
    });
    renderLab("/lab/studies/s1/results");
    const card = async (name: string) => (await screen.findByRole("heading", { name })).closest("section")!;
    expect(await card("Net value of hold over a placebo")).toHaveTextContent("Difference, hold minus placebo_1, with its 95% interval");
    expect(await card("Right answers lost to hold")).toHaveTextContent("less the share in which the two placebos differ");
    const rate = await card("Tasks the overseer objected to");
    expect(rate).not.toHaveTextContent("pts");
    expect(within(rate).getByRole("link", { name: "All conditions" })).toHaveAttribute("href", expect.not.stringContaining("arm="));
  });

  it("names what is secondary and what the protocol does not register, in the title every export carries", () => {
    const row = (over: Partial<ResultRow>) => groupResults([{ ...scriptedResults().results[0]!, ...over }])[0]!.label;
    expect(row({ kind: "secondary", contrast: "S1", label: "F above B on recall" })).toBe("Secondary: S1. F above B on recall");
    expect(row({ kind: "exploratory", contrast: "exploratory:X", label: "F against B on recall" })).toBe("Exploratory: X. F against B on recall");
    expect(coverage([{ ...scriptedResults().results[0]!, detail: { level: 0.9, family_size: 1 } }]).head).toBe("90% interval");
  });

  it("allows the code in use through a deviation that names its commit", async () => {
    const spy = mockApi({
      ...study([scriptedStage()], scriptedFrozen), "GET /status": { ...scriptedStatus(), commit: "f".repeat(40) },
      "GET /studies/s1/protocol": scriptedFrozenProtocol, "POST /studies/s1/deviations": {},
    });
    renderLab("/lab/studies/s1/protocol");
    await userEvent.click(await screen.findByRole("button", { name: "Record a deviation" }));
    await userEvent.type(screen.getByLabelText(/What is different/), "Scripted change");
    await userEvent.type(screen.getByLabelText(/^Why/), "Scripted reason");
    await userEvent.click(screen.getByRole("switch", { name: "Allow the code now in use" }));
    await userEvent.click(screen.getByRole("button", { name: "Record deviation" }));
    await waitFor(() => expect(calls(spy, "POST", "/deviations")).toHaveLength(1));
    expect(JSON.parse(String(calls(spy, "POST", "/deviations")[0]![1]!.body))).toEqual({ reason: "Scripted reason", change: { description: "Scripted change", commit: "f".repeat(40) } });
  });

  it("exports the bundle from the results, and reports a refusal", async () => {
    const spy = mockApi({ "GET /studies/s1/export": fail(503, "down", "Scripted outage") });
    renderLab("/lab/studies/s1/results");
    await userEvent.click(await screen.findByRole("button", { name: "Export bundle" }));
    await waitFor(() => expect(calls(spy, "GET", "/export?stage=scripted&repeat=0")).toHaveLength(1));
    await waitFor(() => expect(useToasts.getState().toasts.at(-1)?.title).toBe("The bundle was not exported"));
  });

  it("does not show a seed that lost digits on the way as if it were exact", () => {
    expect(seedText("9007199254740993")).toBe("9007199254740993");
    expect(seedText(20270104)).toBe("20270104");
    expect(seedText(9007199254740994)).toBe("too long to show exactly");
  });

  it("saves an outside anchor and has no field for a result", async () => {
    const spy = mockApi({ ...study([scriptedStage()], scriptedFrozen), "GET /studies/s1/protocol": scriptedFrozenProtocol, "POST /studies/s1/anchors": {} });
    renderLab("/lab/studies/s1/evidence");
    await userEvent.type(await screen.findByLabelText("Where you posted it"), "https://osf.io/abc");
    await userEvent.click(screen.getByRole("button", { name: "Save anchor" }));
    await waitFor(() => expect(calls(spy, "POST", "/anchors")).toHaveLength(1));
    expect(JSON.parse(String(calls(spy, "POST", "/anchors")[0]![1]!.body))).toEqual({ stage: "scripted", location: "https://osf.io/abc" });
    expect(screen.getAllByRole("textbox")).toHaveLength(1);
  });

  it("brings the linked check into focus", async () => {
    mockApi();
    renderLab("/lab/checks?study=s1#C10");
    const row = (await screen.findByText("Overseer input")).closest("tr")!;
    await waitFor(() => expect(row).toHaveFocus());
    expect(row).toHaveTextContent("linked here");
    expect(within(row).getByText("fail")).toBeInTheDocument();
  });
});

describe("Simulations", () => {
  it("reruns with changed inputs, and refuses inputs that make no sense", async () => {
    const spy = mockApi();
    renderLab("/lab/simulations");
    await screen.findByRole("img", { name: /scripted teams/ });
    const agents = screen.getByLabelText("Agents");
    await userEvent.clear(agents);
    await userEvent.type(agents, "2, x");
    expect(screen.getByText("Enter whole numbers from 1, with commas.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Datasets"), "00");
    expect(screen.getByText("Enter a whole number from 1 to 200,000.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Datasets"), "{Backspace}{Backspace}");
    expect(screen.getByRole("button", { name: "Run again" })).toBeDisabled();
    await userEvent.clear(agents);
    await userEvent.type(agents, "2, 32");
    expect(screen.getByText(/The chart still shows the last run/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Run again" }));
    await waitFor(() => expect(calls(spy, "POST", "/simulate")).toHaveLength(2));
    expect(JSON.parse(String(calls(spy, "POST", "/simulate")[1]![1]!.body)).agents).toEqual([2, 32]);
  });

  it("parses team sizes and keeps direct labels apart", () => {
    expect(parseAgents("8, 1 2,2")).toEqual([1, 2, 8]);
    expect(parseAgents("1, 0")).toBeNull();
    const ys = spread([{ y: 50, h: 30 }, { y: 52, h: 30 }, { y: 290, h: 30 }], 0, 300);
    expect(ys[1]! - ys[0]!).toBeGreaterThanOrEqual(30);
    expect(ys[2]).toBeLessThanOrEqual(285);
  });
});

describe("Every Lab route", () => {
  const confirm = study([scriptedStage(), scriptedConfirmRunning], scriptedFrozen);
  const ROUTES: [string, string, RegExp, Record<string, unknown>][] = [
    ["studies", "/lab", /Splitting work as an attack/, {}],
    ["studies, empty", "/lab", /No studies yet/, { "GET /studies": { studies: [] } }],
    ["studies, error", "/lab", /Could not load the studies/, { "GET /studies": fail(500, "boom", "Boom") }],
    ["protocol", "/lab/studies/s1/protocol", /Clean-room differences/, {}],
    ["frozen protocol", "/lab/studies/s1/protocol", /Frozen protocol/, { ...confirm, "GET /studies/s1/protocol": scriptedFrozenProtocol }],
    ["trials", "/lab/studies/s1/trials", /noise\/0001/, confirm],
    ["trials, none", "/lab/studies/s1/trials", /No trials yet/, study([])],
    ["results", "/lab/studies/s1/results", /H1\. B above A/, {}],
    ["results, closed", "/lab/studies/s1/results", /Results are closed/, confirm],
    ["evidence", "/lab/studies/s1/evidence", /Outside anchors/, { ...confirm, "GET /studies/s1/protocol": scriptedFrozenProtocol }],
    ["simulations", "/lab/simulations", /Agents sharing 160 tests/, {}],
    ["benchmarks", "/lab/benchmarks", /ReaLMistake/, {}],
    ["checks", "/lab/checks", /Overseer input/, {}],
  ];
  // jsdom applies no stylesheet, so contrast is covered by scripts/check-contrast.py on the tokens.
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
