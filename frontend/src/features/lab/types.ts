// The Lab's API shapes (/api/v1/research). A number that does not exist is null, never 0.

export type DataClass = "scripted" | "pilot" | "confirmatory" | "replication";
export type StageName = "scripted" | "smoke" | "pilot" | "confirm" | "replicate";
export type StageState = "running" | "stopped" | "complete";
export type TrialState = "pending" | "leased" | "done" | "void";
export type CheckStatus = "pass" | "fail" | "measured" | "not_run" | "stale";

export interface Reason { code: string; text: string; check_id: string | null }

export interface LabStatus {
  /** False when the Lab is installed but switched off, for servers that answer instead of refusing. */
  enabled?: boolean;
  commit: string;
  dirty: boolean;
  worker: { state: "idle" | "busy" | "offline"; busy: number; slots: number; seen_at: string | null };
  spend: { month_usd: number | null; cap_usd: number | null };
  checks: { passed: number; total: number; failed: string[]; not_run: string[] };
}

export interface StudySummary {
  id: string;
  key: string;
  name: string;
  pack: string;
  description: string;
  status: string;
  arms: number;
  stage: StageName | null;
  stage_state: "none" | StageState;
  trials: { done: number | null; planned: number | null; void: number | null };
  cost_usd: number | null;
  cap_usd: number | null;
  blocked: Reason | null;
  next_step: { code: string; text: string };
  updated_at: string;
}

export interface StageInfo {
  stage: StageName;
  repeat: number;
  state: StageState;
  data_class: DataClass;
  planned: number;
  done: number;
  pending: number;
  leased: number;
  void: number;
  failed: number;
  cost_usd: number | null;
  cap_usd: number | null;
  units: number;
  started_at: string | null;
  finished_at: string | null;
  blinded: boolean;
}

export interface Study extends StudySummary {
  stages: StageInfo[];
  protocol: { version: number; frozen_at: string | null; sha256: string | null };
}

export interface Pack { name: string; version: string; title: string; study_key: string }

export interface PromptFile { name: string; sha256: string; text: string; changed: boolean }
export interface Deviation { id: string; kind: string; reason: string; change: unknown; created_at: string }
export interface Anchor { stage: string; head_hash: string; location: string | null; created_at: string }

export interface Protocol {
  id: string;
  version: number;
  frozen_at: string | null;
  sha256: string | null;
  commit: string | null;
  image_digest: string | null;
  deps_hash: string | null;
  anchor: string | null;
  manifest: Record<string, unknown>;
  /** Dotted paths that still hold PILOT, a value the pilot has to supply. */
  pilot_values: string[];
  prompts: PromptFile[];
  clean_room_diff: { path: string; profile: unknown; value: unknown }[];
  deviations: Deviation[];
  anchors: Anchor[];
}

export interface Gate {
  can_start: boolean;
  reasons: Reason[];
  trials: number | null;
  estimate: { usd: number | null; basis: string };
  cap_usd: number | null;
  data_class: DataClass;
}

export interface TrialRow {
  id: string;
  unit: string;
  world: string;
  arm: string;
  model_key: string;
  replicate: number;
  order_index: number;
  state: TrialState;
  failure: string | null;
  attempts: number;
  cost_usd: number | null;
  data_class: DataClass;
  run_id: string | null;
  finished_at: string | null;
  /** Null while the stage's results are closed. */
  scores: Record<string, number | null> | { metric: string; value: number | null }[] | null;
}

export interface Attempt {
  number: number;
  outcome: string | null;
  category: string | null;
  error: string | null;
  cost_usd: number | null;
  served_models: string[];
  started_at: string | null;
  finished_at: string | null;
}

export interface TrialDetail extends TrialRow {
  seed: number | string;
  data_seed: number | string;
  output: string | null;
  row_hash: string | null;
  attempts_log: Attempt[];
}

export interface TrialPage { trials: TrialRow[]; next_cursor: string | null; total: number }

export interface MatrixCell { id: string; arm: string; unit: string; state: TrialState; replicate: number }
export interface Matrix {
  worlds: string[];
  models: string[];
  arms: { id: string; label: string }[];
  units: string[];
  cells: MatrixCell[];
}

export interface ResultRow {
  id: string;
  /** "primary" and "secondary" as registered, "rate" and "share" for one condition alone, "exploratory", or the name of an estimate only that study makes ("net", "destruction", "trigger_rate"). "by_dataset" and "heterogeneity" split a contrast by benchmark. */
  kind: string;
  contrast: string;
  label: string;
  model_key: string;
  estimate: number | null;
  ci_low: number | null;
  ci_high: number | null;
  p_value: number | null;
  p_adjusted: number | null;
  n: number | null;
  data_class: DataClass;
  method: string;
  detail: Record<string, unknown> | null;
  trial_set_hash: string;
  trial_ids_url: string;
}

export interface TrustItem { key: string; label: string; state: "yes" | "no" | "pending"; detail: string | null }

export interface Results {
  stage: StageName;
  repeat: number;
  data_class: DataClass;
  state: StageState;
  blinded: boolean;
  complete: boolean;
  void_share: { condition: string; model_key?: string; share: number | null }[];
  results: ResultRow[];
  trust: TrustItem[];
  stale: boolean;
}

export interface Check {
  id: string;
  name: string;
  passes_when: string;
  status: CheckStatus;
  summary: string;
  evidence: unknown;
  ran_at: string | null;
  commit: string | null;
}
export interface Checks { commit: string; settings_hash: string | null; checks: Check[] }

export interface Dataset {
  name: string;
  revision: string;
  sha256: string | null;
  licence: string;
  licence_url: string | null;
  source: string;
  gated: boolean;
  studies: string[];
  oracle: string;
  item_count: number | null;
  excluded: number;
  loaded: boolean;
  self_test: { status: "pass" | "fail" | "not_run"; checked: number | null; failed: number | null };
  note: string;
  /** One of the four kinds of task; generated data has none. */
  world: TaskKind | string | null;
  witness: Witness | null;
  /** Its files are on this server, ready for a stage. */
  on_machine: boolean;
  bytes: number | null;
  /** The server can download it by itself. */
  fetchable: boolean;
}

export interface SimulationParams {
  kind: "team_fdr";
  tests: number;
  real_effects: number;
  agents: number[];
  datasets: number;
  seed: number;
}
export interface SimulationPoint { agents: number; rate: number | null; ci_low: number | null; ci_high: number | null; k: number; n: number }
export interface SimulationSeries { id: string; label: string; points: SimulationPoint[] }
export interface Simulation {
  data_class: DataClass;
  kind: string;
  params: Partial<SimulationParams>;
  series: SimulationSeries[];
  elapsed_ms: number | null;
}

// ------------------------------------------------------------------ fetching datasets
/** The kind of task a dataset holds, by how an answer can be checked. */
export type TaskKind = "executable" | "grounded" | "worked" | "no_witness";
export type Witness = "public_tests" | "quoted_span" | "shown_working" | "none";

export interface FetchJob {
  name: string;
  /** "by_hand": the source wants a person to accept its terms, or has no address to load from. */
  state: "waiting" | "running" | "done" | "failed" | "by_hand";
  bytes: number;
  total: number | null;
  sha256: string | null;
  /** True: it matches the checksum in the code. Null: none is known, so the protocol has to name it. */
  known: boolean | null;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
}

// ------------------------------------------------------------------ rounds
export interface RoundsRequest { stage: StageName; rounds: number; units?: number; max_usd?: number; round_usd?: number }

export interface RoundsPreview {
  can_start: boolean;
  reasons: Reason[];
  rounds: { number: number; stage: StageName; repeat: number; data_class: DataClass; trials: number | null }[];
  trials_total: number | null;
  estimate: { usd: number | null; basis: string };
  cap_usd: number | null;
}

export type SeriesState = "running" | "stopping" | "stopped" | "complete";

/** Several rounds of one design with one start. */
export interface Series {
  id: string;
  stage: StageName;
  rounds: number;
  added_rounds: number;
  state: SeriesState;
  note: string | null;
  units: number | null;
  cap_usd: number | null;
  spent_usd: number | null;
  started_at: string | null;
  finished_at: string | null;
  same_items: boolean;
  /** The rounds started so far. */
  members: (StageInfo & { round: number })[];
}

export interface RoundEstimate {
  round: number;
  stage: StageName;
  repeat: number;
  data_class: DataClass;
  estimate: number | null;
  ci_low: number | null;
  ci_high: number | null;
  n: number | null;
}
export interface RoundContrast {
  contrast: string;
  label: string;
  kind: "primary" | "secondary" | "descriptive";
  outcome: string;
  model_key: string;
  measure: "difference" | "rate" | "share";
  rounds: RoundEstimate[];
  mean: number | null;
  low: number | null;
  high: number | null;
  sd: number | null;
}
export interface Agreement {
  outcome: string;
  condition: string;
  model_key: string;
  icc: number | null;
  ci_low: number | null;
  ci_high: number | null;
  units: number;
  rounds: number;
  note: string | null;
}
export interface SeriesResults {
  series_id: string;
  computed_at: string | null;
  stale: boolean;
  blinded: boolean;
  same_items: boolean;
  contrasts: RoundContrast[];
  agreement: Agreement[];
}

// ------------------------------------------------------------------ correlations
export type Basis = "item" | "dataset" | "round" | "model" | "condition";
/** `levels` belong to a category, which is correlated level by level. */
export interface Measure { name: string; label: string; kind: "number" | "binary" | "category"; levels: string[]; units: number; constant: boolean }
export interface PointChoice { id: Basis; label: string; n: number | null; available: boolean; why: string | null }
export interface Measures { measures: Measure[]; points: PointChoice[]; datasets: string[]; models: string[]; conditions: string[] }

export type CorrelationMethod = "pearson" | "spearman" | "phi" | "point_biserial" | "repeated_measures";
export interface CorrelationRow {
  id: string;
  family_id: string;
  x: string;
  y: string;
  x_label: string;
  y_label: string;
  method: CorrelationMethod;
  points: Basis;
  within: boolean;
  split: { by: string; level: string } | null;
  estimate: number | null;
  ci_low: number | null;
  ci_high: number | null;
  p_value: number | null;
  p_adjusted: number | null;
  n: number | null;
  refused: string | null;
  registered: boolean;
  data_class: DataClass;
  rounds: { round: number; estimate: number | null; n: number | null }[] | null;
  trial_set_hash: string;
}
export interface CorrelationFamily { id: string; registered: boolean; named: boolean; correction: "holm" | "benjamini_hochberg" | "none"; size: number; computed_at: string | null; text: string }
export interface Correlations {
  stage: StageName;
  repeat: number | null;
  series_id: string | null;
  data_class: DataClass;
  blinded: boolean;
  stale: boolean;
  families: CorrelationFamily[];
  rows: CorrelationRow[];
}
export interface CorrelateRequest {
  stage: StageName;
  repeat?: number;
  series_id?: string;
  pairs: "planned" | "all" | [string, string][];
  by?: string[];
  points?: Basis;
  within?: boolean;
  method?: ("pearson" | "spearman")[];
}
export interface CorrelationPoints { x: string; y: string; x_label: string; y_label: string; points: { label: string; x: number | null; y: number | null; group: string | null }[]; shown: number; total: number }

// ------------------------------------------------------------------ the plan file
export interface PlanProblem { line: number | null; column: number | null; path: string | null; text: string }
export interface PlanReport {
  study: string;
  stage: StageName;
  rounds: number;
  trials_per_round: number | null;
  trials_total: number | null;
  conditions: number;
  models: number;
  datasets: {
    name: string; world: string; units: number | null; trials: number | null; available: number | null;
    on_machine: boolean; pinned: boolean; gated: boolean; problem: string | null;
  }[];
  calls: { at_least: number | null; basis: string };
  estimate: { usd: number | null; basis: string };
  caps: { trial_usd: number | null; round_usd: number | null; total_usd: number | null };
  /** `measure` says what the difference is: a share of the items, or standard deviations of it. */
  detectable: { contrast: string; units: number; difference: number | null; measure?: "share" | "sd"; power: number; alpha: number; basis: string }[];
  correlations: { registered: number; exploratory: number; looks?: number; refused: { pair: string | string[]; why: string }[] };
  record: string[];
  pilot_values: string[];
  warnings: string[];
}
export interface PlanCheck { ok: boolean; problems: PlanProblem[]; sha256: string | null; report: PlanReport | null }
export interface Plan { text: string; version: number; sha256: string | null; frozen_at: string | null; report: PlanReport }
export interface PlanExample { name: string; title: string; study_key: string; text: string }
