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

/** The server writes reasons for the command line as well; here the buttons are on the page. */
const REASON: Record<string, string> = {
  not_frozen: "The protocol is not frozen.",
  cap_missing: "Set a spending cap for this stage.",
};
export const reasonText = (r: Reason) => REASON[r.code] ?? r.text;
/** Reasons that are put right on the Protocol tab. */
export const fixedInProtocol = (r: Reason) => /^(not_frozen|no_protocol|model_unset|scripted_model|cli_model|prompt_changed|commit_changed|design_invalid|pilot)/.test(r.code);

/** Seeds have up to 63 bits. A number this large was rounded on the way here, so it is not shown as if exact. */
export const seedText = (v: number | string) => (typeof v === "string" || Number.isSafeInteger(v) ? String(v) : "too long to show exactly");

/** One group per contrast, in the server's order. The rates of single conditions share one group per outcome. */
export function groupResults(rows: ResultRow[]): { contrast: string; label: string; kind: string; rows: ResultRow[] }[] {
  const groups = new Map<string, { contrast: string; label: string; kind: string; rows: ResultRow[] }>();
  for (const r of rows) {
    const outcome = perCondition(r) && typeof r.detail?.outcome === "string" ? r.detail.outcome : null;
    const key = `${r.kind}:${outcome ?? r.contrast}`;
    const g = groups.get(key) ?? { contrast: outcome ?? r.contrast, label: outcome ? `${sentence(outcome)}, by condition` : contrastTitle(r), kind: r.kind, rows: [] };
    g.rows.push(r);
    groups.set(key, g);
  }
  return [...groups.values()];
}

/** One condition by itself: the server sends the first word of "rate:success:hold" as the kind. */
const perCondition = (r: Pick<ResultRow, "kind">) => r.kind === "rate" || r.kind === "share";
/** A difference runs from below zero; a single rate never does. */
export const isRate = (r: Pick<ResultRow, "kind">) => perCondition(r) || r.kind === "trigger_rate" || r.kind === "noise_floor";
const REGISTERED = ["primary", "secondary", "exploratory"];

const spaced = (s: string) => s.replace(/_/g, " ");
export const sentence = (s: string) => { const t = spaced(s); return t.charAt(0).toUpperCase() + t.slice(1); };
/** "H1. B above A on any false finding". Anything outside the protocol says so in its title, so the image and the table do as well. */
function contrastTitle(r: ResultRow): string {
  const id = r.contrast.replace(/^exploratory:/, "");
  const label = spaced(r.label || id);
  if (!REGISTERED.includes(r.kind)) return label; // an estimate of the study's own: its label says it all
  const title = id && !label.startsWith(id) ? `${id}. ${label}` : label;
  return r.kind === "exploratory" ? `Exploratory: ${title}` : r.kind === "secondary" ? `Secondary: ${title}` : title;
}

const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);
const perArm = (v: unknown) => (isRecord(v) ? Object.entries(v).flatMap(([arm, x]) => (num(x) == null ? [] : [{ arm, value: x as number }])) : []);

/** The two conditions of a contrast, the first one being the one expected to be higher. */
export const armsOf = (rows: ResultRow[]): string[] => {
  const arms = rows.map((r) => r.detail?.arms).find(Array.isArray) as unknown[] | undefined;
  return (arms ?? []).map(String);
};
/** The value of one condition behind a difference. */
export const armMean = (r: ResultRow, arm: string): number | null => perArm(r.detail?.mean).find((m) => m.arm === arm)?.value ?? null;

/** The interval's coverage, and what holds when several contrasts are tested together. */
export function coverage(rows: ResultRow[]): { head: string; note: string } {
  const d = rows.map((r) => r.detail).find((x) => num(x?.level) != null) ?? {};
  const family = num(d.family_size) ?? 1;
  if (d.adjustment === "Holm" && family > 1) return { head: "95% interval", note: `The intervals are wide enough for all ${family} main comparisons to hold together.` };
  return { head: `${Number(((num(d.level) ?? 0.95) * 100).toFixed(1))}% interval`, note: "" };
}

/** What a reader has to know about one row beside its numbers: left-out units, failures, a missing interval. */
export function rowNotes(r: ResultRow, format: (v: number) => string): string[] {
  const d = r.detail ?? {}, out: string[] = [];
  const dropped = num(d.units_dropped_incomplete);
  if (dropped) out.push(`${plural(dropped, "unit")} left out because one condition has no answer.`);
  const failed = perArm(d.trials_failed).filter((f) => f.value > 0);
  const rest = isRecord(d.without_failed_trials) ? num(d.without_failed_trials.estimate) : null;
  if (failed.length) out.push(`Failed trials count as failures (${failed.map((f) => `${f.value} in ${f.arm}`).join(", ")}).${rest == null ? "" : ` Without them the difference is ${format(rest)}.`}`);
  if (typeof d.interval_note === "string") out.push(`${sentence(d.interval_note)}.`);
  return out;
}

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

/** Breaks a label into lines of about `max` characters. */
export function wrapLabel(text: string, max: number): string[] {
  const lines: string[] = [];
  for (const word of text.split(" ")) {
    const last = lines[lines.length - 1];
    if (last != null && last.length + word.length + 1 <= max) lines[lines.length - 1] = `${last} ${word}`;
    else lines.push(word);
  }
  return lines;
}
