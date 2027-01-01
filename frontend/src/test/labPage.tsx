// What the Lab's page tests share: the scripted API behind fetch, a screen width, and the app's own routes.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider, useLocation, type RouteObject } from "react-router";
import { vi } from "vitest";

import { appRoutes } from "@/app/router";
import { AppShell } from "@/components/layout/AppShell";
import type { StageInfo } from "@/features/lab/types";
import { useSession } from "@/stores/session";

import { scriptedLabApi, scriptedStudy } from "./scriptedLab";

export const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
export const fail = (status: number, code: string, message: string, details: object = {}) => json({ error: { code, message, details } }, status);

export function mockApi(over: Parameters<typeof scriptedLabApi>[0] = {}) {
  const answer = scriptedLabApi(over);
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    if (!url.includes("/api/v1/research")) return url.includes("/runs") ? json([]) : fail(404, "not_found", url);
    const body = answer((init?.method ?? "GET").toUpperCase(), url, init ?? {});
    return body instanceof Response ? body.clone() : body === undefined ? fail(404, "not_found", url) : json(body);
  });
}
export const calls = (spy: ReturnType<typeof mockApi>, method: string, part: string) =>
  spy.mock.calls.filter(([u, i]) => String(u).includes(part) && (i?.method ?? "GET").toUpperCase() === method);

const realMatchMedia = window.matchMedia;
/** Desktop unless a test asks for a phone. */
export function screenWidth(px: number) {
  window.matchMedia = ((q: string) => ({
    ...realMatchMedia(q), media: q, matches: px >= Number(/min-width:\s*(\d+)px/.exec(q)?.[1] ?? Infinity),
    addEventListener() {}, removeEventListener() {},
  })) as typeof window.matchMedia;
}

const Where = () => { const l = useLocation(); return <output data-testid="where">{l.pathname + l.search + l.hash}</output>; };
export const where = () => screen.getByTestId("where").textContent;

/** The app's own Lab routes, with a stand-in for the run workspace. */
export function renderLab(path: string, shell = false) {
  const lab = appRoutes.filter((r) => String(r.path).startsWith("lab"));
  const children = [...lab, { path: "*", element: <h1>Elsewhere</h1> }] as RouteObject[];
  const wrap = shell ? <AppShell /> : undefined;
  const routes: RouteObject[] = wrap ? [{ element: wrap, children }] : children;
  const router = createMemoryRouter(routes.map((r) => (shell ? r : { ...r, element: <main>{r.element}<Where /></main> }) as RouteObject), { initialEntries: [path] });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return { ...render(<QueryClientProvider client={qc}><RouterProvider router={router} /></QueryClientProvider>), router };
}

/** Undoes what `screenWidth` set. */
export const resetScreen = () => { window.matchMedia = realMatchMedia; };

export function signIn(over: { role?: "admin" | "member" | "viewer" } = {}) {
  useSession.setState({ user: { id: "u1", email: "ada@example.com", display_name: "Ada", is_admin: true, created_at: "2026-01-01T00:00:00Z", ...over }, status: "authenticated", bootError: null });
}

export const study = (stages: StageInfo[], over = {}) => ({ "GET /studies/s1": scriptedStudy(stages, over) });
