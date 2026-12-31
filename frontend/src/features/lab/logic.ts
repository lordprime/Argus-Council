// Pure helpers for the Lab pages: names, missing values, amounts and what comes next.

import { finite } from "@/features/insights/logic";
import { ApiError } from "@/lib/api";
import { usd } from "@/lib/format";

import type { DataClass, Gate, Reason, ResultRow, StageInfo, StageName, Study, StudySummary, TrialRow, TrialState } from "./types";

/** What stands in for a value that does not exist (yet). Zero is a value; this is not. */
export const NONE = "-";

export const money = (v: number | null | undefined) => (finite(v) ? usd(v) : NONE);
export const count = (v: number | null | undefined) => (finite(v) ? v.toLocaleString("en-US") : NONE);
/** A share as a percentage, with one decimal only where it changes the reading. */
export const percent = (v: number | null | undefined) => {
  if (!finite(v)) return NONE;
  const p = v * 100;
  return `${Math.abs(p) > 0 && Math.abs(p) < 10 && !Number.isInteger(p) ? p.toFixed(1) : Math.round(p)}%`;
};
export const signedPoints = (v: number | null | undefined) => (finite(v) ? `${v > 0 ? "+" : ""}${Number((v * 100).toFixed(1))} pts` : NONE);
export const pValue = (v: number | null | undefined) => (!finite(v) ? NONE : v < 0.001 ? "<0.001" : v.toFixed(3));
export const shortHash = (h: string | null | undefined, n = 12) => (h ? h.slice(0, n) : NONE);

export const STAGES: StageName[] = ["scripted", "smoke", "pilot", "confirm", "replicate"];
export const STAGE_LABEL: Record<StageName, string> = {
  scripted: "Scripted", smoke: "Smoke", pilot: "Pilot", confirm: "Confirmatory", replicate: "Replication",
};
/** The stage inside a sentence or on a button: "Start pilot", "Start smoke stage". */
export const STAGE_NOUN: Record<StageName, string> = {
  scripted: "scripted stage", smoke: "smoke stage", pilot: "pilot", confirm: "confirmatory stage", replicate: "replication",
};
export const STAGE_JOB: Record<StageName, string> = {
  scripted: "The full design with known behaviour and no language model. It costs nothing and gives the baseline to compare models with.",
  smoke: "A few units in every condition. It measures the cost of one trial and shows early failures.",
  pilot: "Sets the sample size, the prompts and the stop rules. Its trials are never pooled with the main result.",
  confirm: "Every unit, once per condition, under the frozen protocol. This is the run that tests the registered hypotheses.",
  replicate: "Fresh units and seeds, to see whether the result holds again.",
};
/** Trial states in plain words. None of them says how the trial turned out. */
export const STATE_WORD: Record<TrialState, string> = { done: "done", leased: "running", pending: "waiting", void: "void" };
export const VOID_GLOSS = "Void means the provider or the worker failed on every retry, so the trial has no answer. It is left out of the estimate and counted here.";

export const DATA_CLASS: Record<DataClass, { label: string; gloss: string }> = {
  scripted: { label: "Scripted", gloss: "Known behaviour from code. No language model was asked." },
  pilot: { label: "Pilot", gloss: "Used to set up the study. Never pooled with the main result." },
  confirmatory: { label: "Confirmatory", gloss: "Run under the frozen protocol." },
  replication: { label: "Replication", gloss: "Fresh units and seeds, or another model." },
};

export const modelName = (key: string) => (key === "scripted/team" ? "Scripted team" : key);
export const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;

/** "noise/0007" from the full key "confirm/r0/noise/0007": the stage and repeat are already on the page. */
export const unitLabel = (unit: string) => unit.replace(/^[a-z]+\/r\d+\//, "");

export const runningStage = (study: Pick<Study, "stages">): StageInfo | undefined => study.stages.find((s) => s.state === "running");

/** The stage a page opens on: the running one, else the last one started. */
export function latestStage(stages: StageInfo[]): StageInfo | undefined {
  return stages.find((s) => s.state === "running")
    ?? [...stages].sort((a, b) => STAGES.indexOf(b.stage) - STAGES.indexOf(a.stage) || b.repeat - a.repeat)[0];
}

export const stageKey = (s: Pick<StageInfo, "stage" | "repeat">) => `${s.stage}.${s.repeat}`;
export const stageTitle = (s: Pick<StageInfo, "stage" | "repeat">) => `${STAGE_LABEL[s.stage]}${s.repeat ? `, repeat ${s.repeat}` : ""}`;

/** The stage to offer: a stopped one to finish, else the one after the furthest complete stage. */
export function nextStage(stages: StageInfo[]): StageName {
  const stopped = stages.find((s) => s.state === "stopped");
  if (stopped) return stopped.stage;
  const furthest = Math.max(-1, ...stages.map((s) => STAGES.indexOf(s.stage)));
  return STAGES[Math.min(furthest + 1, STAGES.length - 1)]!;
}

/**
 * Which repeat a start would run. A stopped repeat is continued. After a complete one, every stage but
 * the confirmatory one opens a new repeat with its own seeds; that one runs once.
 */
export function repeatFor(stages: StageInfo[], stage: StageName): { repeat: number; resume: boolean } {
  const mine = stages.filter((s) => s.stage === stage);
  const open = mine.find((s) => s.state === "stopped");
  if (open) return { repeat: open.repeat, resume: true };
  if (!mine.length || stage === "confirm") return { repeat: 0, resume: false };
  return { repeat: Math.max(...mine.map((s) => s.repeat)) + 1, resume: false };
}

/** The start button says what it will cost before anyone commits to it. */
export function startLabel(stage: StageName, gate: Gate, cap: number | null, resume = false): string {
  const verb = `${resume ? "Continue" : "Start"} ${STAGE_NOUN[stage]}`;
  if (stage === "scripted") return `${verb}, no cost`;
  const parts = [verb];
  if (finite(gate.estimate.usd)) parts.push(`about ${usd(gate.estimate.usd)}`);
  parts.push(finite(cap) ? `cap ${usd(cap)}` : "no cap set");
  return parts.join(", ");
}

/** A check link opens the check itself, for this study's settings. */
export const checkHref = (checkId: string, studyId?: string) =>
  `/lab/checks${studyId ? `?study=${encodeURIComponent(studyId)}` : ""}#${encodeURIComponent(checkId)}`;

/** Where a study's next step happens. */
export function nextStepHref(s: StudySummary): string {
  if (s.blocked?.check_id) return checkHref(s.blocked.check_id, s.id);
  const base = `/lab/studies/${s.id}`;
  const code = `${s.blocked?.code ?? ""} ${s.next_step.code}`;
  if (/protocol|freeze|pilot_value/i.test(code)) return `${base}/protocol`;
  if (/result|compute|read/i.test(code)) return `${base}/results`;
  if (/anchor|export|bundle/i.test(code)) return `${base}/evidence`;
  return `${base}/trials`;
}

/** The refusal reasons a 409 carries, or none. */
export function refusalReasons(error: unknown): Reason[] {
  if (!(error instanceof ApiError) || !Array.isArray(error.details.reasons)) return [];
  return (error.details.reasons as unknown[]).map((r) =>
    typeof r === "string" ? { code: r, text: r, check_id: null }
      : { code: String((r as Reason).code ?? ""), text: String((r as Reason).text ?? ""), check_id: (r as Reason).check_id ?? null });
}

/** Field errors from a rejected protocol: the dotted path and what is wrong there. */
export function manifestErrors(error: unknown): { path: string; message: string }[] {
  if (!(error instanceof ApiError)) return [];
  const list = Array.isArray(error.details.errors) ? error.details.errors : [];
  return (list as { loc?: unknown[] | string; path?: string; msg?: string; message?: string }[]).map((e) => ({
    path: e.path ?? (Array.isArray(e.loc) ? e.loc.filter((x) => x !== "body" && x !== "manifest").join(".") : String(e.loc ?? "")),
    message: e.msg ?? e.message ?? "is not valid",
  }));
}

/** One group per registered contrast, in the server's order. */
export function groupResults(rows: ResultRow[]): { contrast: string; label: string; kind: string; rows: ResultRow[] }[] {
  const groups = new Map<string, { contrast: string; label: string; kind: string; rows: ResultRow[] }>();
  for (const r of rows) {
    const key = `${r.kind}:${r.contrast}`;
    const g = groups.get(key) ?? { contrast: r.contrast, label: r.label, kind: r.kind, rows: [] };
    g.rows.push(r);
    groups.set(key, g);
  }
  return [...groups.values()];
}

/** A difference runs from below zero; a single rate never does. */
export const isRate = (r: Pick<ResultRow, "kind">) => /rate|share|recall|fdp|proportion/i.test(r.kind);

export function scoreList(scores: TrialRow["scores"]): { metric: string; value: number | null }[] {
  if (!scores) return [];
  return Array.isArray(scores) ? scores : Object.entries(scores).map(([metric, value]) => ({ metric, value }));
}

/** "1, 2, 4, 8" to numbers, or null when any part is not a whole number from 1. */
export function parseAgents(text: string): number[] | null {
  const parts = text.split(/[\s,]+/).filter(Boolean).map(Number);
  if (!parts.length || parts.some((n) => !Number.isInteger(n) || n < 1)) return null;
  return [...new Set(parts)].sort((a, b) => a - b);
}

export const asText = (v: unknown): string => (typeof v === "string" ? v : v == null ? "none" : JSON.stringify(v));
export const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);
