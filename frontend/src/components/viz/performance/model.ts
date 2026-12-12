// Pure shaping for the Performance tab: seat table cells and the challenge outcomes grid.

import type { BarDatum, Column as StackColumn, ColumnKey } from "@/components/insights/charts";
import type { ForestRow } from "@/components/insights/statsCharts";
import { finite, fmtNum, fmtUsd } from "@/features/insights/logic";
import { intervalText, SMALL_N } from "@/features/performance/logic";
import type { PairOutcome, SeatRecord } from "@/features/performance/queries";

export type CellTone = "success" | "warning" | "danger" | "neutral";
export interface Cell { text: string; tone: CellTone; title?: string }

const NONE: Cell = { text: "—", tone: "neutral" };

interface RateColumn {
  kind: "rate";
  key: string;
  label: string;
  /** Count keys behind the score: numerator over the sum of the denominators. */
  num: string;
  den: string[];
  /** 1 when higher is better, -1 when lower is, 0 when neither (never coloured). */
  better: 1 | -1 | 0;
}
interface ValueColumn { kind: "brier" | "cost" | "tokens" | "latency"; key: string; label: string }
export type Column = RateColumn | ValueColumn;

const rate = (key: string, label: string, num: string, den: string[], better: 1 | -1 | 0 = 1): RateColumn =>
  ({ kind: "rate", key, label, num, den, better });

// Mirrors the backend's scores_of() and RATES.
export const COLUMNS: Column[] = [
  rate("task_success_rate", "Tasks", "tasks_ok", ["tasks"]),
  rate("tool_success_rate", "Tools", "tool_ok", ["tool_calls"]),
  rate("citation_coverage", "Citation coverage", "claims_with_evidence", ["claims"]),
  rate("citation_validity", "Citations valid", "citations_valid", ["citations_checked"]),
  rate("fabricated_citation_rate", "Fabricated", "citations_fabricated", ["citations_checked"], -1),
  rate("claim_upheld_rate", "Claims upheld", "claims_upheld", ["claims_upheld", "claims_rejected"]),
  rate("challenge_success_rate", "Challenges won", "challenges_raised_upheld", ["challenges_raised_settled"]),
  { kind: "brier", key: "brier", label: "Brier" },
  { kind: "cost", key: "cost_usd", label: "Cost" },
  { kind: "tokens", key: "tokens", label: "Tokens" },
  { kind: "latency", key: "latency_ms_per_thought", label: "Latency/turn" },
];

const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? v : null);

function toneOf(v: number, better: 1 | -1 | 0, good: number, bad: number): CellTone {
  if (better === 0) return "neutral";
  const score = better === 1 ? v : 1 - v; // lower-is-better metrics are judged on their complement
  return score >= good ? "success" : score >= bad ? "warning" : "danger";
}

function rateCell(r: SeatRecord, c: RateColumn): Cell {
  const v = num(r.scores?.[c.key]);
  if (v == null) return NONE;
  const n = num(r.counts?.[c.num]);
  const d = c.den.map((k) => num(r.counts?.[k]));
  const text = `${Math.round(v * 100)}%`;
  const withCounts = n != null && d.every((x) => x != null) ? `${text} (${n}/${d.reduce<number>((s, x) => s + (x ?? 0), 0)})` : text;
  const s = r.stats?.rates?.[c.key];
  const ci = intervalText(s?.lo, s?.hi);
  return { text: ci ? `${withCounts} ${ci}` : withCounts, tone: toneOf(v, c.better, 0.8, 0.5) };
}

/** How one seat reads in one column; anything missing, negative or not a number is "—". */
export function cellFor(r: SeatRecord, c: Column): Cell {
  switch (c.kind) {
    case "rate": return rateCell(r, c);
    case "brier": {
      const v = num(r.scores?.brier);
      return v == null ? NONE : { text: v.toFixed(3), tone: toneOf(v, -1, 0.75, 0.5) };
    }
    case "cost": {
      const v = num(r.cost_usd);
      return v == null ? NONE : { text: fmtUsd(v), tone: "neutral" };
    }
    case "tokens": {
      const i = num(r.tokens_in), o = num(r.tokens_out);
      return i == null || o == null ? NONE : { text: fmtNum(i + o), tone: "neutral", title: `${i} in, ${o} out` };
    }
    case "latency": {
      const v = num(r.scores?.latency_ms_per_thought);
      return v == null ? NONE : { text: `${Math.round(v)} ms`, tone: "neutral" };
    }
  }
}

export interface OutcomeGrid {
  members: { id: string; name: string }[];
  /** Keyed `${challengerId}|${targetId}`. */
  cells: Map<string, { won: number; lost: number; other: number }>;
}

/** Challenger (row) against target (column) win counts. Members only seen in outcomes get their id as name. */
export function buildOutcomeGrid(records: SeatRecord[], outcomes: PairOutcome[]): OutcomeGrid {
  const names = new Map(records.map((r) => [r.member_id, r.member_name || r.role || r.member_id]));
  const cells: OutcomeGrid["cells"] = new Map();
  const seen = new Set<string>();
  for (const o of outcomes) {
    seen.add(o.a_member_id);
    seen.add(o.b_member_id);
    const k = `${o.a_member_id}|${o.b_member_id}`;
    const c = cells.get(k) ?? { won: 0, lost: 0, other: 0 };
    if (o.result === 1) c.won += 1;
    else if (o.result === 0) c.lost += 1;
    else c.other += 1;
    cells.set(k, c);
  }
  const ordered = [...records.map((r) => r.member_id).filter((id) => seen.has(id)), ...[...seen].filter((id) => !names.has(id))];
  return { members: ordered.map((id) => ({ id, name: names.get(id) ?? id })), cells };
}

// ---------------------------------------------------------------- Stats, charts and extra counts
export const seatName = (r: SeatRecord) => r.member_name || r.role || r.member_id;
const count = (r: SeatRecord, k: string) => (finite(r.counts?.[k]) && r.counts[k] >= 0 ? r.counts[k] : 0);

/** Trials behind a shown rate: the stats' n when sent, else the denominators of its table column. */
function trialsOf(r: SeatRecord, c: RateColumn): number | null {
  const n = r.stats?.rates?.[c.key]?.n;
  if (finite(n)) return n;
  const d = c.den.map((k) => num(r.counts?.[k]));
  return d.every((x) => x != null) ? d.reduce<number>((s, x) => s + (x ?? 0), 0) : null;
}

/** True when any rate shown in the table rests on fewer than SMALL_N trials (a rate with no trials is not shown). */
export function hasSmallSample(records: SeatRecord[]): boolean {
  return records.some((r) => COLUMNS.some((c) => {
    if (c.kind !== "rate" || cellFor(r, c).text === "—") return false;
    const n = trialsOf(r, c);
    return n != null && n > 0 && n < SMALL_N;
  }));
}

/** Rates the backend sent intervals for, across all seats. */
export const statRateNames = (records: SeatRecord[]) => records.flatMap((r) => Object.keys(r.stats?.rates ?? {}));

export function forestRows(records: SeatRecord[], metric: string): ForestRow[] {
  return records.map((r) => {
    const s = r.stats?.rates?.[metric];
    const small = !finite(s?.n) || s.n < SMALL_N;
    return { label: seatName(r), value: s?.rate ?? null, lo: s?.lo ?? null, hi: s?.hi ?? null, n: s?.n, muted: small, note: small ? "small sample" : undefined };
  });
}

export const TOKEN_KEYS: ColumnKey[] = [
  { key: "in", label: "In", tone: "accent" }, { key: "out", label: "Out", tone: "neutral" }, { key: "reasoning", label: "Reasoning", tone: "info" },
];

export const tokenColumns = (records: SeatRecord[]): StackColumn[] => records.map((r) => ({
  label: seatName(r),
  values: { in: finite(r.tokens_in) ? Math.max(0, r.tokens_in) : 0, out: finite(r.tokens_out) ? Math.max(0, r.tokens_out) : 0, reasoning: count(r, "reasoning_tokens") },
}));

export const TOOL_KEYS: ColumnKey[] = [
  { key: "tool_ok", label: "Ok", tone: "success" }, { key: "tool_err_timeout", label: "Timeout", tone: "warning" },
  { key: "tool_err_network", label: "Network", tone: "info" }, { key: "tool_err_bad_arguments", label: "Bad arguments", tone: "danger" },
  { key: "tool_err_not_found", label: "Not found", tone: "accent" }, { key: "tool_err_blocked", label: "Blocked", tone: "neutral" },
  { key: "tool_err_other", label: "Other", tone: "neutral" },
];

export const toolColumns = (records: SeatRecord[]): StackColumn[] =>
  records.map((r) => ({ label: seatName(r), values: Object.fromEntries(TOOL_KEYS.map((k) => [k.key, count(r, k.key)])) }));

export const costBars = (records: SeatRecord[]): BarDatum[] =>
  records.filter((r) => finite(r.cost_usd) && r.cost_usd >= 0).map((r) => ({ label: seatName(r), value: r.cost_usd, display: fmtUsd(r.cost_usd) }));

export const latencyBars = (records: SeatRecord[]): BarDatum[] => records.flatMap((r) => {
  const v = r.scores?.latency_ms_per_thought;
  return finite(v) && v >= 0 ? [{ label: seatName(r), value: v, display: `${Math.round(v)} ms` }] : [];
});

/** Quality for the cost scatter: claims upheld when any seat has it, else tasks finished. */
export function qualityPoints(records: SeatRecord[]) {
  for (const metric of ["claim_upheld_rate", "task_success_rate"]) {
    const points = records.flatMap((r) => {
      const y = r.stats?.rates?.[metric]?.rate ?? r.scores?.[metric];
      return finite(y) && finite(r.cost_usd) && r.cost_usd >= 0 ? [{ label: seatName(r), x: r.cost_usd, y }] : [];
    });
    if (points.length) return { metric, points };
  }
  return { metric: "claim_upheld_rate", points: [] };
}

/** Counts beyond the table, shown under "All metrics". */
export const EXTRA_COUNTS: { key: string; label: string }[] = [
  { key: "thoughts", label: "Thoughts" }, { key: "finish_length", label: "Cut off at the token limit" },
  { key: "provider_errors", label: "Provider errors" }, { key: "guardrail_violations", label: "Guardrail violations" },
  { key: "intercepts_received", label: "Intercepts received" }, { key: "stance_flips", label: "Stance changes" },
  { key: "votes_cast", label: "Votes cast" },
];
