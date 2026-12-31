// Mirrors backend/argus/api/schemas.py and the run event envelope (docs/design/ui-spec.md §6).

export type Mode = "general" | "research" | "coding" | "chat";
export type OutputFormat = "txt" | "md" | "latex" | "pdf" | "html" | "docx" | "json";
export type RunStatus = "queued" | "running" | "paused" | "completed" | "failed" | "cancelled" | "halted";

export interface User {
  id: string;
  email: string;
  display_name: string;
  is_admin: boolean;
  created_at: string;
  /** Two-factor authentication (TOTP) is on for this account. */
  mfa_enabled?: boolean;
}

export interface TokenPair {
  access_token: string;
  refresh_token: string;
  expires_in: number;
}

/** POST /auth/login answer when the account has two-factor authentication on. */
export interface MfaChallenge {
  mfa_required: true;
  mfa_token: string;
  expires_in: number;
}

export interface Member {
  id: string;
  name: string;
  role: string;
  provider: string;
  model: string;
  system_prompt: string;
  temperature: number | null;
  position: number;
  enabled: boolean;
  config: { tools?: string[]; overseer?: boolean; [k: string]: unknown };
  /** A helper spawned while the run works (`member.joined`); it leaves when its task ends. */
  ephemeral?: boolean;
  /** The member that spawned this helper. */
  parent_id?: string | null;
}

export interface Council {
  id: string;
  name: string;
  description: string;
  mode: Mode;
  min_size: number;
  max_size: number;
  guardrails: Record<string, unknown>;
  parent_id: string | null;
  created_at: string;
  updated_at: string;
  members: Member[];
}

export interface RoleInfo {
  key: string;
  title: string;
  description: string;
  overseer: boolean;
  default_tools: string[];
}

export interface Run {
  id: string;
  council_id: string | null;
  parent_run_id: string | null;
  topic: string;
  description: string;
  mode: Mode;
  status: RunStatus;
  outputs: OutputFormat[];
  guardrails: Guardrails;
  usage: { usd?: number; tokens_in?: number; tokens_out?: number; steps?: number; llm_calls?: number; runtime_s?: number };
  error: string | null;
  last_seq: number;
  /** The halted, failed or cancelled run this one resumes. */
  resumed_from_id?: string | null;
  /** Approval requests on a live run waiting for the user (runs list only). */
  pending_approvals?: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  /** Set while the run is archived (hidden from the default list). */
  archived_at?: string | null;
  /** Set while the run is in the trash (purged automatically after the retention period). */
  trashed_at?: string | null;
}

export interface RunDetail extends Run {
  result: string;
  council_snapshot: { council_id: string | null; name: string; members: Member[] };
}

export interface Guardrails {
  budget: { usd: number | null; tokens: number | null; buffer_usd?: number; buffer_tokens?: number };
  max_steps: number;
  max_runtime_minutes: number;
  max_parallel_agents: number;
  max_agent_iterations: number;
  tools: { allow: string[]; deny: string[] };
  skills: { allow: string[]; deny: string[] };
  network: { allow_domains: string[]; block_private_ips: boolean };
  approval_required: string[];
  content_policy: { preset: "off" | "standard" | "strict"; blocked_topics: string[] };
  sandbox: { root: string; read_only_paths: string[]; max_file_mb: number };
  oversight: {
    intercept_mode: "observe" | "annotate" | "hold" | "block";
    monitor_sensitivity: "off" | "low" | "medium" | "high";
    loop_threshold: number;
    max_corrections_per_thought: number;
  };
  /** Approve every request except limit raises without asking (absent on runs from before it existed). */
  auto_mode?: boolean;
  extensions?: {
    enabled: boolean;
    /** Grant limit raises without asking, within `limits` and `max_extensions`. */
    auto_approve: boolean;
    limits: string[];
    factor: number;
    max_extensions: number;
  };
  /** How the council argues and concludes (claims, challenges, positions, co-signing). */
  debate?: {
    enabled: boolean;
    devils_advocate: boolean;
    rounds: number;
    converge_rounds: number;
    consensus: number;
    max_challenges: number;
    max_nudges: number;
    /** Light moves on the newest cheap strong model of the seat's provider, or on the seat's own. */
    light_model?: "latest_cheapest" | "seat";
    light_min_reasoning?: number;
  };
  /** Runtime helpers that members spawn while they work. */
  spawn?: { enabled: boolean; max_agents: number; max_depth: number; max_live: number };
  /** The council knowledge graph and graph-based context. */
  graph?: { enabled: boolean; digest_chars: number; council_recall: number; prompt_cache: boolean; inherit_board?: boolean };
  /** How each agent's history is kept small: the compressor and budget pressure. */
  context?: {
    condense?: boolean;
    budget_chars?: number;
    compressor?: "latest_cheapest" | "seat";
    compressor_min_reasoning?: number;
    pressure_start?: number;
  };
}

/** A live run's auto mode (POST /runs/{id}/auto-mode, `run.auto_mode` event). */
export interface AutoMode {
  /** Approvals other than limit raises. */
  tools: boolean;
  /** Limit raises (steps, per-agent turns, runtime, tokens). */
  extensions: boolean;
}

export interface Actor {
  kind: "agent" | "user" | "system" | "remote";
  member_id?: string;
  role?: string;
  name?: string;
  overseer?: boolean;
  protocol?: string;
}

export interface RunEvent<T = Record<string, unknown>> {
  v: number;
  seq: number;
  id: string;
  run_id: string;
  council_id?: string;
  ts: string;
  type: string;
  actor: Actor;
  step_id?: string;
  causation_id?: string;
  ephemeral?: boolean;
  data: T;
}

export interface ArtifactInfo {
  path: string;
  version: number;
  size: number;
  kind: string;
  mime: string;
  created_by: string;
  updated_at: string;
}

/** One vendor CLI (claude, codex, gemini, ...) run as an account-authenticated council agent. */
export interface CliAgentInfo {
  cli: string;
  /** Provider name to use on a seat: "claude-cli", "codex-cli", "gemini-cli". */
  provider: string;
  label: string;
  enabled: boolean;
  version: string | null;
  installed: boolean | null;
  /** null: unknown (runner unreachable or nothing to check). */
  logged_in: boolean | null;
  login_method: string | null;
  login_verified: boolean;
  status_detail: string;
  has_api_key: boolean;
  key_hint: string | null;
  key_env: string;
  /** Harness CLIs (qwen, opencode, goose): which model providers a key can be for; empty: one kind of key. */
  key_providers?: string[];
  key_provider?: string | null;
  login_command: string;
  cli_login_command: string | null;
  /** How the in-app sign-in works for this CLI; null: no sign-in Argus can run (API key only). */
  login_flow: "device_code" | "paste_code" | null;
  /** Sign-in methods to choose from (e.g. Kiro: builder_id, google, github); empty: just one. */
  login_methods: string[];
  suggested_models: string[];
}

export type CliLoginStatus = "none" | "starting" | "waiting" | "verifying" | "succeeded" | "failed" | "cancelled" | "expired";

/** A sign-in in progress for the current user and one CLI. Only what the user has to act on. */
export interface CliLoginState {
  cli: string;
  state: CliLoginStatus;
  flow: "device_code" | "paste_code" | null;
  method: string | null;
  verification_url: string | null;
  user_code: string | null;
  needs_code: boolean;
  /** The CLI rejected the last code and showed a new link. */
  retry: boolean;
  /** Unix seconds. */
  expires_at: number | null;
  error: string | null;
  message: string;
}

export interface CliAgentsOverview {
  enabled: boolean;
  /** The server allows CLI agents but an admin switched them off (Settings → Features). */
  turned_off?: boolean;
  allow_subscription: boolean;
  runner_error: string | null;
  notice: string;
  clis: CliAgentInfo[];
}

export interface CliSessionInfo {
  id: string;
  cli: string;
  session_id: string;
  label: string;
  run_id: string | null;
  member_id: string | null;
  created_at: string;
  last_used_at: string;
}

export interface ProviderKind {
  key: string;
  label: string;
  protocol: string;
  default_base_url: string | null;
  requires_api_key: boolean;
  self_hosted: boolean;
  suggested_models: string[];
}

export interface ProviderConfig {
  id: string;
  name: string;
  kind: string;
  base_url: string | null;
  default_model: string | null;
  enabled: boolean;
  options: Record<string, unknown>;
  has_api_key: boolean;
  created_at: string;
  updated_at: string;
}

export interface SkillSummary {
  name: string;
  description: string;
  version: string;
  allowed_tools: string[];
  files: string[];
  source: string;
  enabled: boolean;
  builtin: boolean;
  shadows_builtin: boolean;
}

export interface SkillDetail extends SkillSummary {
  skill_md: string;
  file_contents: Record<string, string>;
}

export interface ApiKeyInfo {
  id: string;
  name: string;
  prefix: string;
  scopes: string[];
  created_at: string;
  last_used_at: string | null;
  expires_at: string | null;
  revoked: boolean;
}

export interface McpServerInfo {
  id: string;
  name: string;
  transport: "http" | "stdio";
  url: string | null;
  command: string[];
  header_names: string[];
  tool_allow: string[];
  risk: string[];
  enabled: boolean;
  tools: { name: string; description: string }[];
  created_at: string;
  updated_at: string;
}

export interface RemoteAgentInfo {
  id: string;
  name: string;
  protocol: "a2a";
  url: string;
  description: string;
  enabled: boolean;
  has_token: boolean;
  card: Record<string, unknown>;
  created_at: string;
}

/** `skill.loaded` payload; the trace fields are absent in older runs. */
export interface SkillLoadedData {
  skill_id: string;
  name: string;
  member_id: string;
  version: string;
  tool_call_id?: string;
  /** Where the loaded instructions were saved; null when they were not (read-only workspace, too large). */
  artifact_path?: string | null;
  sha256?: string;
  bytes?: number;
  files?: string[];
  expected_tools?: string[];
}

/** `skill.read` payload: a member read one file of a skill. */
export interface SkillReadData {
  name: string;
  version: string;
  member_id: string;
  tool_call_id?: string;
  path: string;
  artifact_path?: string | null;
  sha256?: string;
  bytes?: number;
}

export interface LedgerEntry {
  seq: number;
  ts: string;
  /** "http": an agent's outbound web request (web_fetch, web_search, market and news tools). */
  /** skill: a member loading a skill or reading one of its files (direction internal, peer name@version). */
  /** acp: historic rows only (ACP was removed; old ledger entries remain). */
  protocol: "mcp" | "a2a" | "acp" | "http" | "skill" | "browser";
  /** internal: between the members of one council (A2A inside Argus). */
  direction: "inbound" | "outbound" | "internal";
  peer: string;
  method: string;
  status: string;
  latency_ms: number;
  run_id: string | null;
  request_sha256: string;
  response_sha256: string;
  hash: string;
  prev_hash: string;
  detail: Record<string, unknown>;
}

// ------------------------------------------------------------------ Feature switches (admin)
// GET /api/v1/admin/features, PATCH /api/v1/admin/features/{key} (docs/superpowers/specs/2026-11-10-feature-switches-design.md).
export type FeatureKey = "browser" | "cli_agents" | "lab";
/** Installed (server side, once) and reachable over its health check, installed but not answering, or not installed. */
export type FeatureStatus = "reachable" | "unreachable" | "not_installed";

export interface FeatureOut {
  key: FeatureKey;
  /** "Live browser" / "CLI agents". */
  label: string;
  installed: boolean;
  status: FeatureStatus;
  /** The stored in-app switch (on when never set). */
  enabled: boolean;
  /** Installed and enabled. */
  active: boolean;
  /** The command an operator runs on the server to install it, e.g. ./scripts/deploy.sh --with browser. */
  install_command: string;
  updated_at: string | null;
  /** Email of the admin who last changed the switch. */
  updated_by: string | null;
}
