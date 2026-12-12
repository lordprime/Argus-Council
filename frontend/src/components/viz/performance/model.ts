// Pure shaping for the Performance tab: seat table cells and the challenge outcomes grid.

import { fmtNum, fmtUsd } from "@/features/insights/logic";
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
  return { text: withCounts, tone: toneOf(v, c.better, 0.8, 0.5) };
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
