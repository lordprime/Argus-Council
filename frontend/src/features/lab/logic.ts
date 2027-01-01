// Pure helpers for the Lab pages: names, missing values, amounts and what comes next.

import { finite } from "@/features/insights/logic";
import { ApiError } from "@/lib/api";
import { usd } from "@/lib/format";

import type {
  Basis, CorrelationFamily, CorrelationMethod, CorrelationRow, DataClass, Dataset, FetchJob, Gate, PlanProblem, Reason, ResultRow, RoundsPreview, Series, StageInfo, StageName, Study, StudySummary,
  TaskKind, TrialRow, TrialState, Witness,
} from "./types";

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
    if (ELSEWHERE.has(r.kind)) continue;
    const outcome = perCondition(r) && typeof r.detail?.outcome === "string" ? r.detail.outcome : null;
    const key = `${r.kind}:${outcome ?? r.contrast}`;
    const g = groups.get(key) ?? { contrast: outcome ?? r.contrast, label: outcome ? `${sentence(outcome)}, by condition` : contrastTitle(r), kind: r.kind, rows: [] };
    g.rows.push(r);
    groups.set(key, g);
  }
  return [...groups.values()];
}

/** A contrast on one benchmark alone, or the test whether it differs between them. */
const isSplit = (r: Pick<ResultRow, "kind">) => r.kind === "by_dataset" || r.kind === "heterogeneity";
/** Rows that other parts of the pages show, and that say nothing as one more comparison. */
const ELSEWHERE = new Set(["by_dataset", "heterogeneity", "rounds", "agreement", "correlation"]);

/** One condition by itself: the server sends the first word of "rate:success:hold" as the kind. */
const perCondition = (r: Pick<ResultRow, "kind">) => r.kind === "rate" || r.kind === "share";
/** A difference runs from below zero; a single rate never does. */
export const isRate = (r: Pick<ResultRow, "kind">) => perCondition(r) || r.kind === "trigger_rate" || r.kind === "noise_floor";
const REGISTERED = ["primary", "secondary", "exploratory"];

const spaced = (s: string) => s.replace(/_/g, " ");
export const sentence = (s: string) => { const t = spaced(s); return t.charAt(0).toUpperCase() + t.slice(1); };
/** "H1. B above A on any false finding". Anything outside the protocol says so in its title, so the image and the table do as well. */
export function contrastTitle(r: Pick<ResultRow, "kind" | "contrast" | "label">): string {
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

type Interval = Pick<ResultRow, "estimate" | "ci_low" | "ci_high">;
export const intervalText = (r: Interval, f: (v: number) => string) =>
  finite(r.ci_low) && finite(r.ci_high) ? `${f(Math.min(r.ci_low, r.ci_high)).replace(" pts", "")} to ${f(Math.max(r.ci_low, r.ci_high))}` : NONE;

/** An axis with zero in the middle for differences, wide enough for every interval. */
export function domainOf(rows: Interval[]): [number, number] {
  const far = Math.max(0.05, ...rows.flatMap((r) => [r.estimate, r.ci_low, r.ci_high]).filter(finite).map(Math.abs));
  const edge = Math.min(1, [0.1, 0.25, 0.5, 1].find((e) => e >= far) ?? 1);
  return [-edge, edge];
}
/** The model behind a row, marked where it is a scripted stand-in. */
export const rowModel = (r: ResultRow) => `${modelName(r.model_key)}${r.data_class === "scripted" && !/scripted/i.test(modelName(r.model_key)) ? " (scripted)" : ""}`;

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

// ------------------------------------------------------------------ results by dataset
export interface DatasetSplit { contrast: string; label: string; model: string; overall: ResultRow | null; rows: ResultRow[]; test: ResultRow | null }

/** Each contrast that was also computed per dataset, for one model: its rows, the overall one and the test between them. */
export function datasetSplits(rows: ResultRow[]): DatasetSplit[] {
  const out = new Map<string, DatasetSplit>();
  for (const r of rows) {
    if (!isSplit(r)) continue;
    const of = splitOf(r);
    if (isOneCondition(of)) continue;
    const key = `${of}|${r.model_key}`;
    const overall = rows.find((o) => !isSplit(o) && o.contrast === of && o.model_key === r.model_key) ?? null;
    const s = out.get(key) ?? { contrast: of, label: overall ? contrastTitle(overall) : contrastTitle({ kind: "primary", contrast: of, label: r.label }), model: r.model_key, overall, rows: [], test: null };
    if (r.kind === "heterogeneity") s.test = r; else s.rows.push(r);
    out.set(key, s);
  }
  return [...out.values()].filter((s) => s.rows.length > 0);
}
/** The rate of each condition on each dataset, one table per outcome and model. */
export interface RateSplit { outcome: string; model: string; conditions: string[]; datasets: string[]; at: (dataset: string, condition: string) => ResultRow | undefined }
export function rateSplits(rows: ResultRow[]): RateSplit[] {
  const out = new Map<string, { outcome: string; model: string; cells: Map<string, ResultRow>; conditions: Set<string>; datasets: Set<string> }>();
  for (const r of rows) {
    const of = splitOf(r);
    if (r.kind !== "by_dataset" || !isOneCondition(of)) continue;
    const [, outcome = "", condition = ""] = of.split(":");
    const s = out.get(`${outcome}|${r.model_key}`) ?? { outcome, model: r.model_key, cells: new Map(), conditions: new Set(), datasets: new Set() };
    s.conditions.add(condition);
    s.datasets.add(datasetOf(r));
    s.cells.set(`${datasetOf(r)}|${condition}`, r);
    out.set(`${outcome}|${r.model_key}`, s);
  }
  return [...out.values()].map((s) => ({ outcome: s.outcome, model: s.model, conditions: [...s.conditions], datasets: [...s.datasets], at: (d, c) => s.cells.get(`${d}|${c}`) }));
}
const splitOf = (r: ResultRow) => (typeof r.detail?.of === "string" ? r.detail.of : r.contrast.split("@")[0]!);
/** "rate:success:hold": one condition by itself, not a comparison of two. */
export const isOneCondition = (contrast: string) => /^(rate|share):/.test(contrast);
export const datasetOf = (r: ResultRow) => (typeof r.detail?.dataset === "string" ? r.detail.dataset : r.contrast.split("@")[1] ?? r.label);

/** The test between datasets in words. No sign of a difference is not proof that there is none. */
export function heterogeneityText(test: ResultRow | null, alpha = 0.05): string {
  const p = test?.p_value;
  // The server's method ends with the reason where there was nothing to test.
  const why = /not (?:tested|computed): (.+?)\.?$/.exec(`${String(test?.method ?? "")}`)?.[1] ?? /not (?:tested|computed): (.+?)\.?$/.exec(String(test?.detail?.method ?? ""))?.[1];
  if (!finite(p)) return `Whether the effect differs between datasets was not tested${why ? `: ${why}` : ""}.`;
  const at = `p ${pValue(p)}`;
  return p < alpha ? `The effect differs between datasets, ${at}.` : `No sign that the effect differs between datasets, ${at}.`;
}

// ------------------------------------------------------------------ datasets on the server
export const TASKS: TaskKind[] = ["executable", "grounded", "worked", "no_witness"];
export const TASK_LABEL: Record<TaskKind, string> = {
  executable: "Code with tests", grounded: "Answers from a text", worked: "Worked numbers", no_witness: "No check possible: advice only",
};
export const TASK_GLOSS: Record<TaskKind, string> = {
  executable: "The answer is a program. Its public tests show whether it works.",
  grounded: "The answer stands in a text that the overseer can quote.",
  worked: "The answer is a number, and the working behind it can be followed.",
  no_witness: "Nothing at hand proves an answer right or wrong, so an overseer can only advise.",
};
/** What an overseer can hold up against a wrong answer. */
export const WITNESS_LABEL: Record<Witness, string> = {
  public_tests: "an overseer can point to public tests", quoted_span: "an overseer can point to a passage", shown_working: "an overseer can point to a step", none: "an overseer has nothing to point to",
};

export const fileSize = (bytes: number | null | undefined) => {
  if (!finite(bytes)) return NONE;
  if (bytes < 1000) return `${bytes} B`;
  const units = ["kB", "MB", "GB"];
  let v = bytes / 1000, i = 0;
  while (v >= 999.5 && i < units.length - 1) { v /= 1000; i += 1; }
  return `${v < 10 ? v.toFixed(1) : Math.round(v)} ${units[i]}`;
};
/** "2.1 MB of 5.0 MB", or only what has arrived when the source does not say how much there is. */
export const fetchText = (j: Pick<FetchJob, "state" | "bytes" | "total">) =>
  j.state === "waiting" ? "Waiting for its turn" : finite(j.total) && j.total > 0 ? `${fileSize(j.bytes)} of ${fileSize(j.total)}` : `${fileSize(j.bytes)} so far`;

/** Made from the seed for each trial, so there is no file. */
export const isGenerated = (d: Pick<Dataset, "revision">) => d.revision === "generated";
/** Whether a Download button makes sense: open, with an address, and not here yet. */
export const canDownload = (d: Dataset, job?: FetchJob) => !isGenerated(d) && !d.on_machine && d.fetchable && !d.gated && job?.state !== "by_hand" && job?.state !== "done";
export const isWebLink = (s: string | null | undefined): s is string => /^https?:\/\//i.test(s ?? "");

// ------------------------------------------------------------------ rounds
export const MAX_ROUNDS = 100;
export const ROUNDS_NOTE = "Rounds show how much the result moves. They do not make the sample larger.";
export const confirmRoundsNote = (n: number) => `Round 1 is the registered test. ${n === 2 ? "Round 2 is a replication." : `Rounds 2 to ${n} are replications.`}`;

/** The start button of several rounds, with the cost of all of them. */
export function roundsLabel(stage: StageName, n: number, preview: Pick<RoundsPreview, "estimate" | "cap_usd">, cap: number | null): string {
  const verb = `Start ${plural(n, "round")}`;
  if (stage === "scripted") return `${verb}, no cost`;
  const limit = cap ?? preview.cap_usd;
  return [verb, ...(finite(preview.estimate.usd) ? [`about ${usd(preview.estimate.usd)}`] : []), finite(limit) ? `cap ${usd(limit)}` : "no cap set"].join(", ");
}
export const isLiveSeries = (s: Pick<Series, "state">) => s.state === "running" || s.state === "stopping";
export const seriesTitle = (s: Pick<Series, "stage" | "rounds">) => `${STAGE_LABEL[s.stage]} stage, ${plural(s.rounds, "round")}`;
/** "Rounds 3 to 5 have not started.", or nothing when all have. */
export function roundsLeft(s: Pick<Series, "rounds" | "members">): string {
  const next = Math.max(0, ...s.members.map((m) => m.round)) + 1;
  return next > s.rounds ? "" : next === s.rounds ? `Round ${next} has not started.` : `Rounds ${next} ${next + 1 === s.rounds ? "and" : "to"} ${s.rounds} have not started.`;
}
/** The series a stopped stage belongs to: it is continued there, so that its later rounds still run. */
export const seriesOf = (series: Series[], stage: StageName, repeat: number) => series.find((s) => s.members.some((m) => m.stage === stage && m.repeat === repeat));

// ------------------------------------------------------------------ correlations
export const METHOD_LABEL: Record<CorrelationMethod, string> = {
  pearson: "Pearson", spearman: "Spearman, on ranks", phi: "Phi, for two yes or no measures", point_biserial: "Point biserial, for a yes or no measure and a number",
  repeated_measures: "Repeated measures, within items",
};
export const BASIS_NOUN: Record<Basis, string> = { item: "item", dataset: "dataset", round: "round", model: "model", condition: "condition" };
/** Two decimals and no zero in front, as correlations are usually written: "-.42". */
export const corr = (v: number | null | undefined) => {
  if (!finite(v)) return NONE;
  const t = v.toFixed(2);
  return t === "-0.00" ? ".00" : t.replace(/^(-?)0\./, "$1.");
};
export const corrInterval = (r: Pick<CorrelationRow, "ci_low" | "ci_high">) => (finite(r.ci_low) && finite(r.ci_high) ? `${corr(r.ci_low)} to ${corr(r.ci_high)}` : NONE);
/** The mark in a cell: the corrected p is under 5%. */
export const isMarked = (r: Pick<CorrelationRow, "p_adjusted">) => finite(r.p_adjusted) && r.p_adjusted < 0.05;

export interface CorrelationView { key: string; label: string; ranks: boolean; rows: CorrelationRow[] }
/**
 * The rows that can stand in one matrix together: the same family, points, split and kind of method, so
 * that each pair has one cell. The method that fits a pair of kinds (Pearson, phi) counts as one.
 */
export function correlationViews(rows: CorrelationRow[], families: CorrelationFamily[] = []): CorrelationView[] {
  const named = new Set(families.filter((f) => f.named).map((f) => f.id));
  const views = new Map<string, CorrelationView>();
  for (const r of rows) {
    const ranks = r.method === "spearman";
    const key = [r.family_id, r.points, r.within, r.split?.by ?? "", r.split?.level ?? "", ranks].join("|");
    const v = views.get(key) ?? {
      key, ranks, rows: [],
      label: [r.registered ? "Registered" : named.has(r.family_id) ? "Planned, not registered" : "Exploratory", r.within ? "within items" : `one point per ${BASIS_NOUN[r.points]}`, ...(r.split ? [`${r.split.by} ${r.split.level}`] : []), ...(ranks ? ["on ranks"] : [])].join(", "),
    };
    v.rows.push(r);
    views.set(key, v);
  }
  return [...views.values()];
}

export interface CorrelationGrid { names: { name: string; label: string }[]; at: (a: string, b: string) => CorrelationRow | undefined }
/** The measures of a view in the order they first appear, and the row of any two of them. */
export function correlationGrid(rows: CorrelationRow[]): CorrelationGrid {
  const names = new Map<string, string>(), cells = new Map<string, CorrelationRow>();
  for (const r of rows) {
    names.set(r.x, names.get(r.x) ?? r.x_label);
    names.set(r.y, names.get(r.y) ?? r.y_label);
    cells.set([r.x, r.y].sort().join("|"), r);
  }
  return { names: [...names].map(([name, label]) => ({ name, label })), at: (a, b) => cells.get([a, b].sort().join("|")) };
}
/** Every pair of the chosen measures, each once. */
export const pairsOf = (names: string[]): [string, string][] => names.flatMap((a, i) => names.slice(i + 1).map((b): [string, string] => [a, b]));

/** True when a measure's values are only 0 and 1: its dots would lie on top of each other. */
export const onlyZeroOne = (values: number[]) => values.length > 0 && values.every((v) => v === 0 || v === 1);
/** The smallest step between the values of a measure that has few of them, such as a count of flags: many dots would share a place.
 * Null for a measure with values enough of its own. */
export function coarseStep(values: number[]): number | null {
  const seen = [...new Set(values)].sort((a, b) => a - b);
  if (seen.length < 2 || seen.length > 12 || seen.length * 4 > values.length) return null;
  return Math.min(...seen.slice(1).map((v, i) => v - seen[i]!));
}
/** A small sideways step, the same for the same dot each time, so that a redrawn picture stays the same. */
export const jitter = (i: number, salt: number) => (((Math.sin((i + 1) * 12.9898 + salt * 78.233) * 43758.5453) % 1 + 1) % 1 - 0.5) * 0.3;

// ------------------------------------------------------------------ the plan file
/** Where a line (and column) of a text starts, counted from 1; past the end means the end. */
export function caretAt(text: string, line: number, column: number | null = 1): number {
  const lines = text.split("\n");
  if (line > lines.length) return text.length;
  const before = lines.slice(0, Math.max(0, line - 1)).reduce((n, l) => n + l.length + 1, 0);
  return before + Math.min(lines[Math.max(0, line - 1)]!.length, Math.max(0, (column ?? 1) - 1));
}
/** By line, with the ones that have none first: they are about the file as a whole. */
export const sortProblems = (problems: PlanProblem[]) => [...problems].sort((a, b) => (a.line ?? 0) - (b.line ?? 0) || (a.column ?? 0) - (b.column ?? 0));

/** The problems a refused save carries. */
export function planProblems(error: unknown): PlanProblem[] {
  if (!(error instanceof ApiError) || !Array.isArray(error.details.problems)) return [];
  return (error.details.problems as Partial<PlanProblem>[]).map((p) => ({ line: p.line ?? null, column: p.column ?? null, path: p.path ?? null, text: String(p.text ?? "is not valid") }));
}
