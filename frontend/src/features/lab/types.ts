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
  /** "primary" and "secondary" as registered, "rate" and "share" for one condition alone, "exploratory", or the name of an estimate only that study makes ("net", "destruction", "trigger_rate"). */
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
