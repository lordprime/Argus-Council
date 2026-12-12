import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ModelEntry, ModelsResponse } from "@/features/models/queries";
import Models from "@/routes/connections/Models";
import { useSession } from "@/stores/session";

vi.setConfig({ testTimeout: 20_000 });

afterEach(() => {
  vi.restoreAllMocks();
  useSession.setState({ user: null, status: "unknown" });
});

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

const pick = (model: string, usd = 0.41, pinned = false) => ({ provider: "openai", model, seat_usd: usd, pinned });

const RETIRED = { council_id: "c1", council_name: "Board", member_id: "m1", member_name: "Chair", role: "chair", provider: "openai", model: "gpt-5" };

const DATA = (over: Partial<ModelsResponse> = {}): ModelsResponse => ({
  strategy: "balanced",
  models: [
    {
      provider: "openai", kind: "openai", model: "gpt-6.2-sol",
      price: { input: 2.5, output: 10, basis: "feed" },
      prior: { reasoning: 88, coding: 87, writing: 86, speed: 70, source: "catalog" },
      score: { reasoning: 90.1, coding: 89.1, writing: 88.1, speed: 72.1 },
      adjust: 2.1, evidence: 37, available: "yes", excluded: false, pinned_roles: ["chair"],
    },
    {
      provider: "anthropic", kind: "anthropic", model: "claude-haiku-9",
      price: { input: 0.25, output: 1.25, basis: "listed" },
      prior: { reasoning: 60, coding: 60, writing: 60, speed: 90, source: "heuristic" },
      score: { reasoning: 60, coding: 60, writing: 60, speed: 90 },
      adjust: 0, evidence: 0, available: "no", excluded: true, pinned_roles: [],
    },
  ],
  other_models: [{ provider: "openai", model: "tts-1" }],
  picks: {
    chair: { quality: pick("gpt-6.3-astra", 0.41), balanced: pick("gpt-6.2-sol", 0.12, true), economy: pick("gpt-6-luna", 0.004) },
    analyst: { quality: null, balanced: pick("gpt-6.2-sol", 0.2), economy: pick("gpt-6-luna", 0.01) },
  },
  roles: ["chair", "analyst"],
  feed: { enabled: true, source: "https://openrouter.ai/api/v1/models", fetched_at: new Date(Date.now() - 3 * 3600_000).toISOString(), entries: 312 },
  retired_in_councils: [],
  ...over,
});

interface Call { url: string; method: string; body: unknown }
function setup(opts: { data?: ModelsResponse; admin?: boolean; fail?: boolean } = {}) {
  useSession.setState({ user: { id: "u", email: "a@b.c", is_admin: opts.admin ?? false } as never, status: "authenticated" } as never);
  const calls: Call[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (url.includes("/models/feed/refresh")) return json({ fetched_at: "2026-12-12T09:00:00Z", entries: 300 });
    if (url.includes("/preferences")) return json({});
    if (url.includes("/replace-model")) return json({});
    if (url.startsWith("/api/v1/models")) {
      if (opts.fail) return json({ error: { code: "boom", message: "Catalog exploded" } }, 500);
      return json(opts.data ?? DATA());
    }
    return json({ error: { code: "not_found", message: url } }, 404);
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/connections/models"]}><Models /></MemoryRouter>
    </QueryClientProvider>,
  );
  return { calls, ...view };
}

const modelsTable = () => screen.getByRole("table", { name: /^Models/ });
const rowOf = async (model: string) => {
  const table = await screen.findByRole("table", { name: /^Models/ });
  return (await within(table).findByText(model)).closest("tr")!;
};

describe("Models page", () => {
  it("renders picks, prices, basis badges and status", async () => {
    setup();
    const picks = await screen.findByRole("table", { name: /^Picks/ });
    expect(within(picks).getByText("gpt-6.3-astra")).toBeInTheDocument();
    expect(within(picks).getByText(/\$0.4100 per run/)).toBeInTheDocument();
    expect(within(picks).getByText("Pinned")).toBeInTheDocument();
    expect(within(picks).getByText("No pick")).toBeInTheDocument();

    const row = await rowOf("gpt-6.2-sol");
    expect(within(row).getByText("$2.50 / $10.00")).toBeInTheDocument();
    expect(within(row).getByText("Feed")).toBeInTheDocument();
    expect(within(row).getByText("90")).toBeInTheDocument();
    expect(row.querySelector("[title*='+2.1 from 37 runs']")).not.toBeNull();
    expect(within(row).queryByText("Unavailable")).toBeNull();
    // Excluded rows are hidden until asked for.
    expect(within(modelsTable()).queryByText("claude-haiku-9")).toBeNull();
    await userEvent.click(screen.getByRole("switch", { name: /show excluded/i }));
    const gone = await rowOf("claude-haiku-9");
    expect(within(gone).getByText("Unavailable")).toBeInTheDocument();
    expect(within(gone).getByText("Listed")).toBeInTheDocument();
    expect(within(gone).getByRole("button", { name: /^Include/ })).toBeInTheDocument();
    expect(gone.querySelector("[title*='built-in']")).not.toBeNull();
  });

  it("refetches with the chosen strategy", async () => {
    const { calls } = setup();
    await screen.findByRole("table", { name: /^Picks/ });
    expect(calls.some((c) => c.url.includes("strategy=balanced"))).toBe(true);
    await userEvent.click(screen.getByRole("radio", { name: "Economy" }));
    await waitFor(() => expect(calls.some((c) => c.url.includes("strategy=economy"))).toBe(true));
  });

  it("excludes a model with a PUT", async () => {
    const { calls } = setup();
    const row = await rowOf("gpt-6.2-sol");
    await userEvent.click(within(row).getByRole("button", { name: /^Exclude/ }));
    await waitFor(() => {
      const put = calls.find((c) => c.method === "PUT");
      expect(put?.url).toBe("/api/v1/models/preferences");
      expect(put?.body).toEqual({ provider: "openai", model: "gpt-6.2-sol", excluded: true, pinned_roles: ["chair"] });
    });
  });

  it("pin menu toggles roles and sends pinned_roles", async () => {
    const { calls } = setup();
    const row = await rowOf("gpt-6.2-sol");
    await userEvent.click(within(row).getByRole("button", { name: /^Pin to role/ }));
    expect(screen.getByRole("checkbox", { name: "chair" })).toBeChecked();
    await userEvent.click(screen.getByRole("checkbox", { name: "analyst" }));
    await waitFor(() => {
      const put = calls.find((c) => c.method === "PUT");
      expect(put?.body).toEqual({ provider: "openai", model: "gpt-6.2-sol", excluded: false, pinned_roles: ["chair", "analyst"] });
    });
  });

  it("shows Refresh only to admins and posts to the feed endpoint", async () => {
    const plain = setup({ admin: false });
    await screen.findByText(/Prices updated/);
    expect(screen.queryByRole("button", { name: /refresh/i })).toBeNull();
    plain.unmount();
    const admin = setup({ admin: true });
    await userEvent.click(await screen.findByRole("button", { name: /refresh prices/i }));
    await waitFor(() => expect(admin.calls.some((c) => c.method === "POST" && c.url.endsWith("/models/feed/refresh"))).toBe(true));
    expect(plain.calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("handles feed off and no prices yet", async () => {
    const off = setup({ data: DATA({ feed: { enabled: false, source: "", fetched_at: null, entries: 0 } }), admin: true });
    expect(await screen.findByText("Price feed off")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /refresh prices/i })).toBeNull();
    off.unmount();
    setup({ data: DATA({ feed: { enabled: true, source: "x", fetched_at: null, entries: 0 } }) });
    expect(await screen.findByText("No prices yet")).toBeInTheDocument();
  });

  it("shows an empty state when there are no models", async () => {
    setup({ data: DATA({ models: [], picks: {}, roles: [] }) });
    expect(await screen.findByText(/no models/i)).toBeInTheDocument();
  });

  it("shows an error state with retry", async () => {
    const { calls } = setup({ fail: true });
    expect(await screen.findByText(/Catalog exploded/)).toBeInTheDocument();
    const before = calls.length;
    await userEvent.click(screen.getByRole("button", { name: /retry|try again/i }));
    await waitFor(() => expect(calls.length).toBeGreaterThan(before));
  });

  it("replaces a retired model through the endpoint", async () => {
    const { calls } = setup({ data: DATA({ retired_in_councils: [RETIRED] }) });
    expect(await screen.findByText(/gpt-5/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /replace with balanced pick/i }));
    await waitFor(() => {
      const post = calls.find((c) => c.url === "/api/v1/councils/c1/members/m1/replace-model");
      expect(post?.body).toEqual({ strategy: "balanced" });
    });
  });

  it("lists other models in a collapsed details", async () => {
    const { container } = setup();
    await screen.findByRole("table", { name: /^Picks/ });
    const details = container.querySelector("details")!;
    expect(details).not.toHaveAttribute("open");
    expect(within(details).getByText(/tts-1/)).toBeInTheDocument();
  });

  it("filters by provider and search text", async () => {
    setup();
    await screen.findByRole("table", { name: /^Models/ });
    await userEvent.click(screen.getByRole("switch", { name: /show excluded/i }));
    const search = screen.getByRole("searchbox", { name: /search/i });
    await userEvent.type(search, "haiku");
    expect(within(modelsTable()).queryByText("gpt-6.2-sol")).toBeNull();
    expect(within(modelsTable()).getByText("claude-haiku-9")).toBeInTheDocument();
    await userEvent.clear(search);
    await userEvent.selectOptions(screen.getByRole("combobox", { name: /provider/i }), "openai");
    expect(within(modelsTable()).queryByText("claude-haiku-9")).toBeNull();
    await userEvent.type(search, "zzz-nothing");
    expect(screen.getByText(/no models match/i)).toBeInTheDocument();
  });

  it("survives absurd data without crashing", async () => {
    const long = "m".repeat(400);
    const base = DATA().models[0] as ModelEntry;
    setup({
      data: DATA({
        models: [
          { ...base, model: long, price: { input: Number.NaN, output: -3, basis: "mystery" as never }, score: { reasoning: Number.NaN, coding: -5, writing: 1e9, speed: null as never }, evidence: null as never, adjust: null as never, pinned_roles: null as never },
          { ...base, model: "no-price", price: null as never, score: null as never, prior: null as never },
        ],
        picks: { chair: null as never, analyst: { quality: null, balanced: pick("x", Number.NaN), economy: undefined as never } },
        feed: { enabled: true, source: "", fetched_at: "not-a-date", entries: 0 },
        other_models: null as never,
        retired_in_councils: null as never,
      }),
    });
    expect(await screen.findByText(long)).toBeInTheDocument();
    expect(screen.getByText("no-price")).toBeInTheDocument();
    expect(screen.queryByText(/NaN/)).toBeNull();
    expect(screen.getAllByText("Unknown").length).toBeGreaterThan(0);
  });

  it("passes axe", async () => {
    const { container } = setup({ admin: true, data: DATA({ retired_in_councils: [RETIRED] }) });
    await screen.findByRole("table", { name: /^Models/ });
    const res = await axe.run(container, { rules: { "color-contrast": { enabled: false }, region: { enabled: false } } });
    expect(res.violations.map((v) => `${v.id}: ${v.nodes[0]?.html}`)).toEqual([]);
  });
});
