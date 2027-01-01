// Scripted Lab fixtures. Every estimate here belongs to the scripted team; rows for models carry no
// estimate, and model names are placeholders, so nothing can be mistaken for a model's result.

import type {
  Agreement, Check, Checks, CorrelationPoints, CorrelationRow, Correlations, Dataset, FetchJob, Gate, LabStatus, Matrix, Measures, Pack, Plan, PlanCheck, PlanExample, PlanReport, Protocol,
  ResultRow, Results, RoundContrast, RoundsPreview, RoundsRequest, Series, SeriesResults, Simulation, SimulationParams, StageInfo, Study, StudySummary, TrialDetail, TrialRow, TrialState,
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
      id: `d${arm}`, kind: "rate", contrast: `rate:any_false_finding:${arm}`, label: `any_false_finding in ${arm}`, estimate: SCRIPTED_RATES[i], ci_low: Math.max(0, SCRIPTED_RATES[i]! - 0.05),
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
  name: "Generated test worlds", revision: "generated", sha256: null, licence: "Not needed", licence_url: null, source: "generated", gated: false, studies: ["team-fdr"],
  oracle: "Known effects", item_count: null, excluded: 0, loaded: true, self_test: { status: "pass", checked: 20, failed: 0 }, note: "Generated from the seed, so no model can have seen it.",
  world: null, witness: null, on_machine: true, bytes: null, fetchable: false, ...over,
});
const open = (name: string, over: Partial<Dataset>): Dataset => dataset({
  name, revision: "v1.0", sha256: HASH, licence: "CC BY 4.0", licence_url: "https://creativecommons.org/licenses/by/4.0/", source: "https://example.org/scripted", studies: ["oversight-authority"],
  oracle: "Exact match", item_count: null, on_machine: false, loaded: false, fetchable: true, self_test: { status: "not_run", checked: null, failed: null }, note: "A made-up entry for the tests.", ...over,
});
/** One dataset in every state the page knows. The names of the made-up ones say so. */
export const scriptedDatasets: Dataset[] = [
  dataset({}),
  open("scripted_code", { world: "executable", witness: "public_tests", oracle: "Hidden tests", on_machine: true, loaded: true, bytes: 1_250_000, item_count: 40, self_test: { status: "pass", checked: 40, failed: 0 } }),
  open("scripted_code_large", { world: "executable", witness: "public_tests", oracle: "Hidden tests" }),
  open("MuSiQue-Ans", {
    world: "grounded", witness: "quoted_span", oracle: "Exact match with aliases", on_machine: true, loaded: true, bytes: 21_000_000, item_count: 40, excluded: 2, self_test: { status: "fail", checked: 40, failed: 1 },
    note: "Items over the description limit are left out by a rule set in the protocol.",
  }),
  open("scripted_text_no_checksum", { world: "grounded", witness: "quoted_span", sha256: null }),
  open("scripted_numbers", { world: "worked", witness: "shown_working", oracle: "Same number" }),
  open("scripted_choice", { world: "no_witness", witness: "none", oracle: "Same letter" }),
  open("ReaLMistake", {
    revision: "not pinned", sha256: null, licence: "", licence_url: null, gated: true, fetchable: false, studies: [], oracle: "Error label", world: "no_witness", witness: "none",
    note: "Its terms forbid posting examples in plain text.",
  }),
];
export const scriptedJob = (name: string, over: Partial<FetchJob> = {}): FetchJob => ({
  name, state: "running", bytes: 2_000_000, total: 5_000_000, sha256: null, known: null, error: null, started_at: SCRIPTED_AT, finished_at: null, ...over,
});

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

// ------------------------------------------------------------------ rounds
export const scriptedPreview = (body: RoundsRequest): RoundsPreview => ({
  can_start: true, reasons: [], trials_total: 48 * body.rounds, estimate: { usd: null, basis: "" }, cap_usd: null,
  rounds: Array.from({ length: body.rounds }, (_, i) => ({
    number: i + 1, stage: body.stage === "confirm" && i ? "replicate" : body.stage, repeat: i, data_class: body.stage === "scripted" ? "scripted" : body.stage === "confirm" ? (i ? "replication" : "confirmatory") : "pilot", trials: 48,
  })),
});
const member = (round: number, over: Partial<StageInfo> = {}): Series["members"][number] => ({ ...scriptedStage({ repeat: round - 1 }), round, ...over });
export const scriptedSeries = (over: Partial<Series> = {}): Series => ({
  id: "q1", stage: "scripted", rounds: 5, added_rounds: 0, state: "running", note: null, units: 4, cap_usd: null, spent_usd: 0, started_at: SCRIPTED_AT, finished_at: null, same_items: false,
  members: [member(1), member(2), member(3, { state: "running", done: 20, pending: 27, leased: 1, finished_at: null })], ...over,
});
export const scriptedSeriesDone = scriptedSeries({ rounds: 3, state: "complete", finished_at: SCRIPTED_AT, members: [member(1), member(2), member(3)] });
/** A confirmatory round and its replications; no estimate is given for any of them. */
export const scriptedSeriesConfirm = scriptedSeries({
  id: "q2", stage: "confirm", rounds: 4, state: "stopped", note: "Stopped: the cap for all rounds is reached.", cap_usd: 10, spent_usd: 9.9, same_items: false,
  members: [member(1, { stage: "confirm", data_class: "confirmatory", cost_usd: 5 }), member(2, { stage: "replicate", repeat: 0, data_class: "replication", state: "stopped", done: 40, pending: 8, cost_usd: 4.9 })],
});

const ROUND_VALUES = [0.3, 0.25, 0.35];
const perRound = (values: (number | null)[], half: number) => values.map((v, i) => ({
  round: i + 1, stage: "scripted" as const, repeat: i, data_class: "scripted" as const, estimate: v, ci_low: v == null ? null : v - half, ci_high: v == null ? null : v + half, n: v == null ? null : 200,
}));
const roundContrast = (over: Partial<RoundContrast>): RoundContrast => ({
  contrast: "H1", label: "B above A on any_false_finding", kind: "primary", outcome: "any_false_finding", model_key: "scripted/team", measure: "difference",
  rounds: perRound(ROUND_VALUES, 0.1), mean: 0.3, low: 0.25, high: 0.35, sd: 0.05, ...over,
});
const agreement = (over: Partial<Agreement>): Agreement => ({ outcome: "any_false_finding", condition: "B", model_key: "scripted/team", icc: 0.4, ci_low: 0.2, ci_high: 0.6, units: 200, rounds: 3, note: null, ...over });
export const scriptedSeriesResults = (over: Partial<SeriesResults> = {}): SeriesResults => ({
  series_id: "q1", computed_at: SCRIPTED_AT, stale: false, blinded: false, same_items: true,
  contrasts: [
    roundContrast({}),
    roundContrast({ contrast: "H3", label: "B above C on any_false_finding", rounds: perRound([0, 0.05, -0.05], 0.05), mean: 0, low: -0.05, high: 0.05 }),
    roundContrast({ contrast: "net:F", label: "Net value of F over A", kind: "descriptive" }),
    roundContrast({ contrast: "rate:any_false_finding:B", label: "any_false_finding in B", kind: "descriptive", measure: "rate", rounds: perRound([0.35, 0.3, 0.4], 0.05), mean: 0.35, low: 0.3, high: 0.4 }),
  ],
  agreement: [agreement({}), agreement({ condition: "F", icc: null, ci_low: null, ci_high: null, note: "Every item came out the same in every round, so there is nothing to compare." })], ...over,
});

/** The rows a contrast gets when it is also computed on each dataset. */
export const scriptedDatasetRows: ResultRow[] = [
  ...["scripted_code", "MuSiQue-Ans", "scripted_numbers"].map((d, i) => result({
    id: `b${i}`, kind: "by_dataset", contrast: `H1@${d}`, estimate: [0.4, 0.3, 0.05][i]!, ci_low: [0.25, 0.1, -0.15][i]!, ci_high: [0.55, 0.5, 0.25][i]!, p_value: null, p_adjusted: null, n: 40, detail: { of: "H1", dataset: d, level: 0.95 },
  })),
  ...["scripted_code", "MuSiQue-Ans", "scripted_numbers"].flatMap((d, i) => ["A", "B"].map((arm) => result({
    id: `br${i}${arm}`, kind: "by_dataset", contrast: `rate:any_false_finding:${arm}@${d}`, label: `any_false_finding in ${arm}, ${d} only`, estimate: arm === "A" ? 0.05 : 0.35, ci_low: 0, ci_high: 0.5,
    p_value: null, p_adjusted: null, n: 40, detail: { of: `rate:any_false_finding:${arm}`, dataset: d, level: 0.95 },
  }))),
  result({ id: "bh", kind: "heterogeneity", contrast: "H1@datasets", estimate: null, ci_low: null, ci_high: null, p_value: 0.02, p_adjusted: null, detail: { of: "H1", datasets: 3 } }),
];

// ------------------------------------------------------------------ correlations
const MEASURES: [string, string, "number" | "binary"][] = [
  ["any_false_finding", "Any false finding", "binary"], ["recall", "Real effects found", "number"], ["turns", "Turns taken", "number"], ["calls", "Tool calls", "number"],
  ["corrections", "Corrections made", "number"], ["cost_usd", "Cost of the trial", "number"],
];
export const scriptedMeasures: Measures = {
  measures: [
    ...MEASURES.map(([name, label, kind]) => ({ name, label, kind, levels: [], units: 48, constant: false })),
    { name: "dataset", label: "Dataset", kind: "category", levels: ["MuSiQue-Ans", "scripted_code", "scripted_numbers"], units: 48, constant: false },
    { name: "flags", label: "Flags raised", kind: "number", levels: [], units: 48, constant: true },
  ],
  points: [
    { id: "item", label: "One item", n: 48, available: true, why: null }, { id: "condition", label: "One condition", n: 6, available: true, why: null },
    { id: "dataset", label: "One dataset", n: 3, available: false, why: "There are 3, and a correlation needs at least 5." },
  ],
  datasets: ["MuSiQue-Ans", "scripted_code", "scripted_numbers"], models: ["scripted/team"], conditions: ARMS.map(([id]) => id),
};
/** Round values chosen to fill every kind of cell: strong, weak, negative, marked and refused. */
const PAIR_VALUES = [0.6, -0.5, 0.1, 0, -0.9, 0.3, null, 0.2, -0.1, 0.8, -0.3, 0.4, 0.05, -0.7, 0.5];
const correlationRow = (over: Partial<CorrelationRow>): CorrelationRow => ({
  id: "c", family_id: "f2", x: "turns", y: "calls", x_label: "Turns taken", y_label: "Tool calls", method: "pearson", points: "item", within: false, split: null, estimate: 0.3, ci_low: 0.1, ci_high: 0.5,
  p_value: 0.01, p_adjusted: 0.04, n: 48, refused: null, registered: false, data_class: "scripted", rounds: null, trial_set_hash: HASH, ...over,
});
const explored = (method: "pearson" | "spearman"): CorrelationRow[] => MEASURES.flatMap(([x, x_label, kx], i) => MEASURES.slice(i + 1).map(([y, y_label], j) => {
  const v = PAIR_VALUES[(i * (11 - i)) / 2 + j]!;
  const strong = v != null && Math.abs(v) >= 0.5;
  return correlationRow({
    id: `${method}-${x}-${y}`, x, y, x_label, y_label, method: method === "spearman" ? method : kx === "binary" ? "point_biserial" : "pearson", estimate: v, ci_low: v == null ? null : Math.max(-1, v - 0.2), ci_high: v == null ? null : Math.min(1, v + 0.2),
    p_value: v == null ? null : strong ? 0.001 : 0.4, p_adjusted: v == null ? null : strong ? 0.01 : 0.6, refused: v == null ? "Only 3 items have both values, and at least 5 are needed." : null,
  });
}));
export const scriptedCorrelations = (over: Partial<Correlations> = {}): Correlations => ({
  stage: "scripted", repeat: 0, series_id: null, data_class: "scripted", blinded: false, stale: false,
  families: [
    { id: "f2", registered: false, named: false, correction: "benjamini_hochberg", size: 30, computed_at: SCRIPTED_AT, text: "Exploratory: 30 correlations, asked for and not registered in the protocol. Corrected over all of them (Benjamini-Hochberg)." },
    { id: "f1", registered: true, named: true, correction: "holm", size: 1, computed_at: SCRIPTED_AT, text: "Registered: named in the protocol before it was frozen. 1 correlation, corrected together (Holm)." },
  ],
  rows: [...explored("pearson"), ...explored("spearman"), correlationRow({ id: "reg", family_id: "f1", registered: true })], ...over,
});
export const scriptedPoints = (x: string, y: string, over: Partial<CorrelationPoints> = {}): CorrelationPoints => {
  const label = (n: string) => MEASURES.find((m) => m[0] === n)?.[1] ?? n;
  const value = (n: string, i: number) => (n === "any_false_finding" ? i % 2 : ((i * 7) % 13) + (n.length % 3));
  return {
    x, y, x_label: label(x), y_label: label(y), shown: 48, total: 48,
    points: Array.from({ length: 48 }, (_, i) => ({ label: `noise/${String(i + 1).padStart(4, "0")}`, x: value(x, i), y: value(y, i), group: ["MuSiQue-Ans", "scripted_code", "scripted_numbers"][i % 3]! })), ...over,
  };
};

// ------------------------------------------------------------------ the plan file
export const scriptedPlanText = `# A scripted plan, for the tests
schema: 1
study: team-fdr
question: Do agent teams report false discoveries when each agent tests correctly?
units:
  per_world: 40        # items in each round
rounds:
  count: 5
  stage: scripted
budget:
  trial_usd: PILOT
  stage_usd: PILOT
record: [any_false_finding, recall, turns, calls]
correlate:
  registered:
    - [turns, any_false_finding]
  explore: all
  by: [dataset]
  points: item
`;
export const scriptedReport = (over: Partial<PlanReport> = {}): PlanReport => ({
  study: "team-fdr", stage: "scripted", rounds: 5, trials_per_round: 48, trials_total: 240, conditions: 6, models: 1,
  datasets: [
    { name: "scripted_code", world: "executable", units: 20, trials: 120, available: 40, on_machine: true, pinned: true, gated: false, problem: null },
    { name: "scripted_text_no_checksum", world: "grounded", units: 20, trials: 120, available: null, on_machine: false, pinned: false, gated: false, problem: "Not on this server yet." },
  ],
  calls: { at_least: 480, basis: "One call for each agent and trial, without retries." }, estimate: { usd: null, basis: "" }, caps: { trial_usd: null, round_usd: null, total_usd: null },
  detectable: [{ contrast: "H1", units: 40, difference: 0.25, power: 0.8, alpha: 0.05 / 3, basis: "Exact McNemar test, if the two conditions disagree on a third of the items." }],
  correlations: { registered: 1, exploratory: 5, refused: [{ pair: ["flags", "turns"], why: "flags is not recorded by this plan." }] }, record: ["any_false_finding", "recall", "turns", "calls"],
  pilot_values: ["budget.trial_usd", "budget.stage_usd"], warnings: ["Two datasets give fewer than 30 items each, so a result for one of them alone says little."], ...over,
});
export const scriptedPlan = (over: Partial<Plan> = {}): Plan => ({ text: scriptedPlanText, version: 1, sha256: HASH, frozen_at: null, report: scriptedReport(), ...over });
export const scriptedPlanCheck = (over: Partial<PlanCheck> = {}): PlanCheck => ({ ok: true, problems: [], sha256: HASH, report: scriptedReport(), ...over });
export const scriptedExamples: PlanExample[] = [
  { name: "team-small", title: "Small scripted trial run", study_key: "team-fdr", text: "# scripted example\nstudy: team-fdr\nrounds: 2\n" },
  { name: "oversight-many", title: "Many datasets", study_key: "oversight-authority", text: "study: oversight-authority\n" },
];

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
    "GET /datasets/fetch": { jobs: [] },
    "GET /studies/s1/rounds": { series: [] },
    "POST /studies/s1/rounds/preview": (init: RequestInit) => scriptedPreview(JSON.parse(String(init.body)) as RoundsRequest),
    "GET /rounds/q1/results": scriptedSeriesResults(),
    "GET /studies/s1/correlations/measures": scriptedMeasures,
    "GET /studies/s1/correlations": scriptedCorrelations(),
    "GET /studies/s1/correlations/points": (_init: RequestInit, url: URL) => scriptedPoints(url.searchParams.get("x")!, url.searchParams.get("y")!),
    "GET /studies/s1/plan": scriptedPlan(),
    "POST /studies/s1/plan/validate": scriptedPlanCheck(),
    "GET /plan-examples": { examples: scriptedExamples },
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
