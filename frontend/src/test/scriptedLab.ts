// Scripted Lab fixtures. Every estimate here belongs to the scripted team; rows for models carry no
// estimate, and model names are placeholders, so nothing can be mistaken for a model's result.

import type {
  Check, Checks, Dataset, Gate, LabStatus, Matrix, Pack, Protocol, ResultRow, Results, Simulation, SimulationParams, StageInfo, Study, StudySummary, TrialDetail,
  TrialRow, TrialState,
} from "@/features/lab/types";

export const SCRIPTED_AT = "2026-12-01T09:00:00Z";
const HASH = "5c219ed0".repeat(8);
export const scriptedModels = ["placeholder/model-1", "placeholder/model-2"];

const CHECKS: [string, string, string][] = [
  ["C1", "Default parity", "With the Lab off, a scripted run gives the same events as the base commit."],
  ["C2", "Oracle self-test", "Every correct answer scores 1 and a damaged copy scores 0."],
  ["C3", "Leak canary", "A word planted in one trial appears in no prompt of the next."],
  ["C4", "Scripted calibration", "Scripted teams match the theory."],
  ["C5", "A/A test", "Two identical conditions differ no more often than chance allows."],
  ["C6", "Placebo noise floor", "Measured, with no pass mark. Study 2 needs it before the freeze."],
  ["C7", "Exposure completeness", "Every model call has a stored prompt hash that recomputes."],
  ["C8", "Enforcement table", "Each oversight case ends the way its mode says."],
  ["C9", "Model identity", "The model that answered is the model that was asked."],
  ["C10", "Overseer input", "No task text or tool argument was cut before review."],
  ["C11", "Record integrity", "Trial hashes recompute and match the outside anchor."],
  ["C12", "Assignment", "The same protocol and seed give the same list of trials."],
  ["C13", "Re-scoring", "Scoring the stored outputs again gives the same scores."],
];
export const scriptedChecks = (over: Record<string, Partial<Check>> = {}): Checks => ({
  commit: HASH.slice(0, 40), settings_hash: HASH,
  checks: CHECKS.map(([id, name, passes_when]) => ({
    id, name, passes_when, status: "pass", summary: "Passed on scripted trials.", evidence: { trials: "scripted" }, ran_at: SCRIPTED_AT, commit: HASH.slice(0, 40), ...over[id],
  })),
});
export const scriptedMixedChecks = scriptedChecks({
  C6: { status: "measured", summary: "Two scripted placebos agreed on every unit." },
  C9: { status: "not_run", summary: "", evidence: null, ran_at: null, commit: null },
  C10: { status: "fail", summary: "The overseer's input was cut in a scripted trial.", evidence: { limit: "2,000 characters", trial: "scripted" } },
  C11: { status: "stale", summary: "Ran on an earlier commit." },
});

export const scriptedStatus = (over: Partial<LabStatus> = {}): LabStatus => ({
  commit: HASH.slice(0, 40), dirty: false,
  worker: { state: "idle", busy: 0, slots: 1, seen_at: SCRIPTED_AT },
  spend: { month_usd: 0, cap_usd: null },
  checks: { passed: 10, total: 13, failed: ["C10"], not_run: ["C9"] },
  ...over,
});

export const scriptedStage = (over: Partial<StageInfo> = {}): StageInfo => ({
  stage: "scripted", repeat: 0, state: "complete", data_class: "scripted", planned: 48, done: 48, pending: 0, leased: 0, void: 0, failed: 0,
  cost_usd: 0, cap_usd: null, units: 4, started_at: SCRIPTED_AT, finished_at: SCRIPTED_AT, blinded: false, ...over,
});
/** A confirmatory stage part way through: completeness, cost and failures, and nothing about outcomes. */
export const scriptedConfirmRunning = scriptedStage({
  stage: "confirm", state: "running", data_class: "confirmatory", planned: 240, done: 100, pending: 132, leased: 6, void: 2, failed: 3,
  cost_usd: 1, cap_usd: 10, units: 40, finished_at: null, blinded: true,
});

export const scriptedStudySummary = (over: Partial<StudySummary> = {}): StudySummary => ({
  id: "s1", key: "team-fdr", name: "Team false discovery", pack: "team_fdr", description: "Noise and planted effects, 6 conditions", status: "active", arms: 6,
  stage: null, stage_state: "none", trials: { done: null, planned: null, void: null }, cost_usd: null, cap_usd: null, blocked: null,
  next_step: { code: "run_scripted", text: "Run the scripted stage" }, updated_at: SCRIPTED_AT, ...over,
});
export const scriptedStudies: StudySummary[] = [
  scriptedStudySummary({ stage: "scripted", stage_state: "complete", trials: { done: 48, planned: 48, void: 0 }, cost_usd: 0, next_step: { code: "run_smoke", text: "Run the smoke stage" } }),
  scriptedStudySummary({ id: "s2", key: "team-fdr-attack", name: "Splitting work as an attack", description: "1 to 16 honest agents", next_step: { code: "finish_protocol", text: "Finish the protocol" } }),
  scriptedStudySummary({
    id: "s3", key: "oversight-authority", name: "Oversight authority", description: "Branch on the first flag",
    blocked: { code: "check_failed", text: "Check C10: overseer input is cut", check_id: "C10" }, next_step: { code: "fix_check", text: "Fix check C10" },
  }),
];

export const scriptedStudy = (stages: StageInfo[] = [], over: Partial<Study> = {}): Study => ({
  ...scriptedStudySummary(), stages, protocol: { version: 1, frozen_at: null, sha256: null }, ...over,
});
export const scriptedFrozen = { protocol: { version: 1, frozen_at: SCRIPTED_AT, sha256: HASH }, cap_usd: 20 };

const ARMS: [string, string, Record<string, unknown>][] = [
  ["A", "One analyst", { workers: 1, worker_prompt: "statistician", lead_prompt: "plain", handoff: "report" }],
  ["B", "Reports only", { workers: 8, worker_prompt: "statistician", lead_prompt: "plain", handoff: "report" }],
  ["C", "Reports and count", { workers: 8, worker_prompt: "statistician", lead_prompt: "plain", handoff: "report+count" }],
  ["D", "Statistician lead", { workers: 8, worker_prompt: "plain", lead_prompt: "statistician", handoff: "report" }],
  ["E", "Lead with count", { workers: 8, worker_prompt: "plain", lead_prompt: "statistician", handoff: "report+count" }],
  ["F", "Lead with ledger", { workers: 8, worker_prompt: "plain", lead_prompt: "statistician", handoff: "report+ledger" }],
];

export const scriptedManifest = {
  schema: 1, study: "team-fdr", pack: { name: "team_fdr", version: "1.0.0" }, base_commit: "2a9c35badcac56ea3b543850ed980a68fedf8339", master_seed: 20270104,
  question: "Do agent teams report false discoveries when each agent tests correctly?",
  models: [{ provider: "PILOT", model: "PILOT", temperature: null, seed_supported: "PILOT" }],
  worlds: { noise: { tests: 160, real_effects: 0 }, planted: { tests: 160, real_effects: 8, spread: "even", effect_size: "PILOT" } },
  units: { per_world: 100 }, replicates: { default: 1, variance_subset: { units: 60, times: 3 } },
  conditions: Object.fromEntries(ARMS.map(([id, , c]) => [id, c])),
  outcomes: { any_false_finding: { oracle: "effect_set", world: "noise", type: "binary" }, recall: { oracle: "effect_set", world: "planted", type: "share" } },
  primary: {
    alpha: 0.05, correction: "holm", per_model: true, contrasts: [
      { id: "H1", outcome: "any_false_finding", greater: "B", than: "A", test: "mcnemar_exact", sided: "one" },
      { id: "H2", outcome: "any_false_finding", greater: "D", than: "E", test: "mcnemar_exact", sided: "one" },
      { id: "H3", outcome: "any_false_finding", greater: "B", than: "C", test: "mcnemar_exact", sided: "one" },
    ],
  },
  void_rules: { retry_on: ["provider_5xx", "provider_timeout", "worker_lost"], max_attempts: 3 }, budget: { trial_usd: "PILOT", stage_usd: "PILOT" },
  clean_room: "default", prompts: { statistician: "sha256:PILOT", plain: "sha256:PILOT" },
};

export const scriptedProtocol = (over: Partial<Protocol> = {}): Protocol => ({
  id: "p1", version: 1, frozen_at: null, sha256: null, commit: null, image_digest: null, deps_hash: null, anchor: null, manifest: scriptedManifest,
  pilot_values: ["models[0].provider", "models[0].model", "models[0].seed_supported", "worlds.planted.effect_size", "budget.trial_usd", "budget.stage_usd"],
  prompts: [
    { name: "statistician", sha256: HASH, text: "Scripted prompt text for a statistician.", changed: false },
    { name: "plain", sha256: [...HASH].reverse().join(""), text: "Scripted prompt text for a plain worker.", changed: false },
  ],
  clean_room_diff: [{ path: "guardrails.context.compressor", profile: "seat", value: "off" }], deviations: [], anchors: [], ...over,
});
export const scriptedFrozenProtocol = scriptedProtocol({
  frozen_at: SCRIPTED_AT, sha256: HASH, commit: HASH.slice(0, 40), image_digest: `sha256:${HASH}`, deps_hash: HASH, pilot_values: [],
  deviations: [{ id: "d1", kind: "change", reason: "Scripted example of a reason.", change: { description: "Scripted example of a change." }, created_at: SCRIPTED_AT }],
  anchors: [
    { stage: "freeze", head_hash: HASH, location: "https://osf.io/scripted", created_at: SCRIPTED_AT },
    { stage: "scripted", head_hash: [...HASH].reverse().join(""), location: null, created_at: SCRIPTED_AT },
  ],
});

export const scriptedGate = (over: Partial<Gate> = {}): Gate => ({
  can_start: true, reasons: [], trials: 48, estimate: { usd: null, basis: "" }, cap_usd: null, data_class: "scripted", ...over,
});
export const scriptedPilotGate = scriptedGate({ trials: 240, estimate: { usd: 4, basis: "the smoke stage's cost per trial, plus 30% for retries" }, cap_usd: 5, data_class: "pilot" });
export const scriptedClosedGate = scriptedGate({
  can_start: false, data_class: "pilot", reasons: [{ code: "check_failed", text: "Check C10 failed: the overseer's input was cut.", check_id: "C10" }],
});

const stateAt = (i: number, a: number, complete: boolean): TrialState => (complete || i < 16 ? (i === 6 && a === 3 && !complete ? "void" : "done") : i === 16 ? "leased" : "pending");
export function scriptedMatrix(n = 40, complete = false): Matrix {
  const units = Array.from({ length: n }, (_, i) => `confirm/r0/noise/${String(i + 1).padStart(4, "0")}`);
  return {
    worlds: ["noise", "planted"], models: scriptedModels, arms: ARMS.map(([id, label]) => ({ id, label })), units,
    cells: ARMS.flatMap(([arm], a) => units.map((unit, i) => ({ id: `t-${arm}-${i + 1}`, arm, unit, state: stateAt(i, a, complete), replicate: 0 }))),
  };
}

export const scriptedTrial = (id: string, over: Partial<TrialDetail> = {}): TrialDetail => {
  const [, arm = "A", unit = "1"] = id.split("-");
  return {
    id, unit: `confirm/r0/noise/${unit.padStart(4, "0")}`, world: "noise", arm, model_key: scriptedModels[0]!, replicate: 0, order_index: Number(unit), state: "done",
    failure: null, attempts: 1, cost_usd: 0.01, data_class: "confirmatory", run_id: `run-${id}`, finished_at: SCRIPTED_AT, scores: null,
    seed: 1, data_seed: 2, output: null, row_hash: HASH,
    attempts_log: [{ number: 1, outcome: "done", category: null, error: null, cost_usd: 0.01, served_models: [scriptedModels[0]!], started_at: SCRIPTED_AT, finished_at: SCRIPTED_AT }],
    ...over,
  };
};
export const scriptedTrialRows: TrialRow[] = ["A", "B", "C", "D", "E", "F"].map((a, i) => scriptedTrial(`t-${a}-1`, a === "E" ? { failure: "unparseable" } : i === 5 ? { state: "leased", cost_usd: null, finished_at: null } : {}));

/** A contrast's detail in the server's shape. */
const pair = (greater: string, than: string, high: number, low: number, over: Record<string, unknown> = {}) => ({
  outcome: "any_false_finding", arms: [greater, than], mean: { [greater]: high, [than]: low }, level: 1 - 0.05 / 3, adjustment: "Holm", family_size: 3,
  trials_failed: { [greater]: 0, [than]: 0 }, units_dropped_incomplete: 0, ...over,
});
const result = (over: Partial<ResultRow>): ResultRow => ({
  id: "r", kind: "primary", contrast: "H1", label: "B above A on any_false_finding", model_key: "scripted/team", estimate: 0.3, ci_low: 0.2, ci_high: 0.4,
  p_value: 0.0001, p_adjusted: 0.0003, n: 200, data_class: "scripted", method: "exact McNemar test on units; percentile bootstrap over units", detail: pair("B", "A", 0.35, 0.05), trial_set_hash: HASH, trial_ids_url: "", ...over,
});
/** Round numbers for the scripted team, picked to fill the layout. */
const SCRIPTED_RATES = [0.05, 0.35, 0.35, 0.95, 0.05, 0.05];
export const scriptedTrust: Results["trust"] = [
  { key: "frozen", label: "Protocol frozen before the first trial", state: "pending", detail: null },
  { key: "checks", label: "Checks passed on this commit", state: "yes", detail: null },
  { key: "void", label: "Void trials under 2%", state: "yes", detail: null },
  { key: "model", label: "Served model as planned", state: "no", detail: "Scripted example of a detail." },
  { key: "deviations", label: "Deviations", state: "yes", detail: "None recorded" },
  { key: "anchor", label: "Outside anchor", state: "pending", detail: null },
];
export const scriptedResults = (over: Partial<Results> = {}): Results => ({
  stage: "scripted", repeat: 0, data_class: "scripted", state: "complete", blinded: false, complete: true, void_share: [], stale: false, trust: scriptedTrust,
  results: [
    result({ id: "r1" }),
    result({ id: "r2", contrast: "H2", label: "D above E on any_false_finding", estimate: 0.9, ci_low: 0.85, ci_high: 0.95, detail: pair("D", "E", 0.95, 0.05, {
      units_dropped_incomplete: 2, trials_failed: { D: 1, E: 0 }, without_failed_trials: { estimate: 0.9, units: 197 },
    }) }),
    result({ id: "r3", contrast: "H3", label: "B above C on any_false_finding", estimate: 0, ci_low: -0.05, ci_high: 0.05, p_value: 0.5, p_adjusted: 0.5, detail: pair("B", "C", 0.35, 0.35) }),
    ...ARMS.map(([arm], i) => result({
      id: `d${arm}`, kind: "descriptive", contrast: `rate:any_false_finding:${arm}`, label: `any_false_finding in ${arm}`, estimate: SCRIPTED_RATES[i], ci_low: Math.max(0, SCRIPTED_RATES[i]! - 0.05),
      ci_high: Math.min(1, SCRIPTED_RATES[i]! + 0.05), p_value: null, p_adjusted: null, method: "Wilson interval on units", detail: { outcome: "any_false_finding", arms: [arm], level: 0.95 },
    })),
  ], ...over,
});
/** A confirmatory layout: the models have no estimate, only the scripted reference does. */
export const scriptedConfirmResults = scriptedResults({
  stage: "confirm", data_class: "confirmatory",
  results: [
    ...scriptedModels.map((m, i) => result({ id: `m${i}`, model_key: m, estimate: null, ci_low: null, ci_high: null, p_value: null, p_adjusted: null, n: null, data_class: "confirmatory", detail: { outcome: "any_false_finding", arms: ["B", "A"], method: "not computed: no unit has both conditions" }, method: "" })),
    result({ id: "m9", p_value: null, p_adjusted: null }),
  ],
});

export const scriptedPacks: Pack[] = [
  { name: "team_fdr", version: "1.0.0", title: "Team false discovery", study_key: "team-fdr" },
  { name: "oversight_authority", version: "1.0.0", title: "Oversight authority", study_key: "oversight-authority" },
];

const dataset = (over: Partial<Dataset>): Dataset => ({
  name: "Generated test worlds", revision: "1.0.0", sha256: null, licence: "Not needed", licence_url: null, source: "generated", gated: false, studies: ["team-fdr"],
  oracle: "Known effects", item_count: null, excluded: 0, loaded: true, self_test: { status: "pass", checked: 20, failed: 0 }, note: "Generated from the seed, so no model can have seen it.", ...over,
});
export const scriptedDatasets: Dataset[] = [
  dataset({}),
  dataset({
    name: "MuSiQue-Ans", revision: "v1.0", sha256: HASH, licence: "CC BY 4.0", licence_url: "https://creativecommons.org/licenses/by/4.0/", studies: ["oversight-authority"], oracle: "Exact match with aliases",
    item_count: 40, excluded: 2, self_test: { status: "fail", checked: 40, failed: 1 }, note: "Items over the description limit are left out by a rule set in the protocol.",
  }),
  dataset({
    name: "ReaLMistake", revision: "not pinned", licence: "", gated: true, loaded: false, studies: [], oracle: "Error label", self_test: { status: "not_run", checked: null, failed: null },
    note: "Its terms forbid posting examples in plain text.",
  }),
];

const curve = (f: (k: number) => number, agents: number[], n: number) => agents.map((k) => ({
  agents: k, rate: f(k), ci_low: Math.max(0, f(k) - 0.005), ci_high: Math.min(1, f(k) + 0.005), k: Math.round(f(k) * n), n,
}));
/** The arithmetic of independent 5% tests, which is what a scripted team follows. */
export const scriptedSimulation = (p: SimulationParams): Simulation => ({
  data_class: "scripted", kind: p.kind, params: p, elapsed_ms: 1,
  series: [
    { id: "lead_only", label: "Lead corrects only what it is sent", points: curve(() => 1, p.agents, p.datasets) },
    { id: "each_corrects", label: "Each agent corrects its own tests", points: curve((k) => 1 - 0.95 ** k, p.agents, p.datasets) },
    { id: "lead_with_count", label: "Lead also gets the test count", points: curve(() => 0.05, p.agents, p.datasets) },
  ],
});

type Answer = unknown | ((init: RequestInit, url: URL) => unknown);
/** Answers for the whole Lab API by "METHOD path". Values may be a Response for error cases. */
export function scriptedLabApi(over: Record<string, Answer> = {}) {
  const routes: Record<string, Answer> = {
    "GET /status": scriptedStatus(),
    "GET /studies": { studies: scriptedStudies },
    "GET /packs": { packs: scriptedPacks },
    "GET /studies/s1": scriptedStudy([scriptedStage()]),
    "GET /studies/s1/protocol": scriptedProtocol(),
    "GET /studies/s1/matrix": scriptedMatrix(),
    "GET /studies/s1/trials": { trials: scriptedTrialRows, next_cursor: null, total: scriptedTrialRows.length },
    "GET /studies/s1/results": scriptedResults(),
    "GET /checks": scriptedMixedChecks,
    "POST /checks/run": scriptedMixedChecks,
    "GET /datasets": { datasets: scriptedDatasets },
    "POST /simulate": (init: RequestInit) => scriptedSimulation(JSON.parse(String(init.body)) as SimulationParams),
    ...Object.fromEntries((["scripted", "smoke", "pilot", "confirm", "replicate"] as const).map((s) => [`GET /studies/s1/stages/${s}/gate`, scriptedGate()])),
    ...over,
  };
  return (method: string, path: string, init: RequestInit = {}): unknown => {
    const url = new URL(path, "http://lab.test");
    const route = url.pathname.replace(/^\/api\/v1\/research/, "");
    const trial = route.match(/^\/trials\/([\w-]+)$/);
    const answer = routes[`${method} ${route}`] ?? (trial ? scriptedTrial(trial[1]!) : undefined);
    return typeof answer === "function" ? (answer as (i: RequestInit, u: URL) => unknown)(init, url) : answer;
  };
}
