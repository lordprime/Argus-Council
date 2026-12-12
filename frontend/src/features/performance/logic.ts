// Shared by the per-run Performance tab and Insights -> Performance: metric names, number text and
// CSV exports. Pure; every number may arrive null, NaN or missing.

import { finite, toCsv } from "@/features/insights/logic";

import type { AggGroup, Leaderboard, Regressions, SeatRecord } from "./queries";

/** Below this many trials a rate is only a description of what happened, not an estimate. */
export const SMALL_N = 10;

/** Readable names for every rate the backend can report, in the order they are offered. */
export const RATE_LABELS: Record<string, string> = {
  task_success_rate: "Tasks finished ok",
  tool_success_rate: "Tool calls succeeded",
  citation_coverage: "Claims citing evidence",
  citation_validity: "Citations traced to a source",
  fabricated_citation_rate: "Fabricated citations",
  claim_upheld_rate: "Claims upheld",
  challenge_success_rate: "Challenges won",
  concession_rate: "Challenges conceded",
  unanswered_challenge_rate: "Challenges left unanswered",
  stance_change_rate: "Stance changes",
  flip_to_majority_rate: "Stance changes toward the majority",
  abstain_rate: "Votes abstained",
  vote_with_result_rate: "Votes matching the result",
  pivotal_vote_rate: "Votes that decided the result",
  intercepted_thought_rate: "Thoughts intercepted",
  truncated_thought_rate: "Thoughts cut off",
  blame_rate: "Blamed for a failed run",
};

/** Averages and per-turn ratios (the backend's means, ratios and regression samples). */
export const MEAN_LABELS: Record<string, string> = {
  cost_usd: "Cost per seat (USD)", tokens: "Tokens per seat", latency_ms: "Latency per seat (ms)", thoughts: "Turns per seat",
  tool_calls: "Tool calls per seat", provider_errors: "Provider errors per seat", guardrail_violations: "Guardrail violations per seat",
  intercepts_received: "Intercepts received per seat", latency_ms_per_thought: "Latency per turn (ms)",
};

export const rateLabel = (name: string) => RATE_LABELS[name] ?? MEAN_LABELS[name] ?? name.replace(/_/g, " ");

/** Known names first in their usual order, then anything new the backend adds. */
export function sortRateNames(names: Iterable<string>) {
  const order = Object.keys(RATE_LABELS);
  const rank = (n: string) => { const i = order.indexOf(n); return i < 0 ? order.length : i; };
  return [...new Set(names)].sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
}

export const pctText = (v: number | null | undefined) => (finite(v) ? `${Math.round(v * 100)}%` : "—");

/** `[52–95]` in whole percent, or nothing when either end is missing. Reversed ends are put right. */
export function intervalText(lo: unknown, hi: unknown) {
  if (!finite(lo) || !finite(hi)) return "";
  return `[${Math.round(Math.min(lo, hi) * 100)}–${Math.round(Math.max(lo, hi) * 100)}]`;
}

export const numText = (v: number | null | undefined, digits = 3) => (finite(v) ? v.toFixed(digits) : "—");

const union = (lists: Iterable<string>[]) => [...new Set(lists.flatMap((l) => [...l]))];

/** One row per seat: identity, spend, every count, then each rate with its interval. */
export function seatsCsv(records: SeatRecord[]) {
  const counts = union(records.map((r) => Object.keys(r.counts ?? {}))).sort();
  const rates = sortRateNames(union(records.map((r) => [...Object.keys(r.scores ?? {}), ...Object.keys(r.stats?.rates ?? {})])));
  const header = [
    "member_id", "member_name", "role", "provider", "model", "tokens_in", "tokens_out", "cost_usd", "latency_ms",
    ...counts, ...rates.flatMap((n) => [n, `${n}_lo`, `${n}_hi`]),
  ];
  return toCsv(header, records.map((r) => [
    r.member_id, r.member_name, r.role, r.provider, r.model, r.tokens_in, r.tokens_out, r.cost_usd, r.latency_ms,
    ...counts.map((k) => r.counts?.[k]),
    ...rates.flatMap((n) => {
      const s = r.stats?.rates?.[n];
      return [s?.rate ?? r.scores?.[n], s?.lo, s?.hi];
    }),
  ]));
}

/** One row per group: sizes, every rate (rate, shrunk, interval, trials) and every mean. */
export function groupsCsv(groups: AggGroup[]) {
  const rates = sortRateNames(union(groups.map((g) => Object.keys(g.rates ?? {}))));
  const means = union(groups.map((g) => Object.keys(g.means ?? {}))).sort();
  const header = [
    "key", "label", "runs", "seat_records",
    ...rates.flatMap((n) => [n, `${n}_shrunk`, `${n}_lo`, `${n}_hi`, `${n}_n`, `${n}_sufficient`]),
    ...means.flatMap((n) => [`${n}_mean`, `${n}_se`, `${n}_lo`, `${n}_hi`, `${n}_n`]),
    "brier", "log_loss", "ece", "ace", "auroc", "overconfidence", "calibration_n",
  ];
  return toCsv(header, groups.map((g) => [
    g.key, g.label, g.runs, g.seat_records,
    ...rates.flatMap((n) => { const r = g.rates?.[n]; return [r?.rate, r?.shrunk, r?.lo, r?.hi, r?.n, r?.sufficient]; }),
    ...means.flatMap((n) => { const m = g.means?.[n]; return [m?.mean, m?.se, m?.lo, m?.hi, m?.n]; }),
    g.calibration?.brier, g.calibration?.log_loss, g.calibration?.ece, g.calibration?.ace, g.calibration?.auroc,
    g.calibration?.overconfidence, g.calibration?.n,
  ]));
}

export function leaderboardCsv(lb: Leaderboard) {
  return toCsv(
    ["entity", "rank", "rating", "lo", "hi", "comparisons", "runs", "wins", "win_rate", "win_rate_lo", "win_rate_hi", "provisional"],
    lb.entries.map((e) => [e.entity, e.rank, e.rating, e.lo, e.hi, e.comparisons, e.runs, e.wins, e.win_rate, e.win_rate_lo, e.win_rate_hi, e.provisional]),
  );
}

export function regressionsCsv(rg: Regressions) {
  return toCsv(
    ["key", "label", "metric", "kind", "recent_n", "recent_value", "baseline_n", "baseline_value", "effect", "lo", "hi", "p", "p_adjusted", "tested", "regressed", "improved"],
    rg.results.map((r) => [r.key, r.label, r.metric, r.kind, r.recent.n, r.recent.value, r.baseline.n, r.baseline.value, r.effect, r.lo, r.hi, r.p, r.p_adjusted, r.tested, r.regressed, r.improved]),
  );
}
