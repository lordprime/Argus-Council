// A run's per-seat performance records (GET/POST /api/v1/performance/runs/{id}).

import { useEffect, useRef } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type { CalibrationBin } from "@/components/insights/statsCharts";
import { api, V1 } from "@/lib/api";

/** A rate with its Wilson 95% interval (the run endpoint's `stats`). */
export interface RateStat {
  k: number;
  n: number;
  rate: number | null;
  lo: number | null;
  hi: number | null;
  higher_is_better: boolean | null;
}

export interface SeatCalibration {
  n: number;
  brier: number | null;
  log_loss: number | null;
  overconfidence: number | null;
  ece: number | null;
  auroc: number | null;
  bins: CalibrationBin[];
}

export interface SeatStats { rates: Record<string, RateStat>; calibration?: SeatCalibration }

export interface SeatRecord {
  /** Null for provisional records, which are not stored. */
  id?: string | null;
  member_id: string;
  member_name: string;
  role: string;
  provider: string;
  model: string;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number;
  latency_ms: number;
  counts: Record<string, number>;
  scores: Record<string, number | null>;
  context?: Record<string, unknown>;
  /** Intervals and calibration for this one seat. Missing on older backends. */
  stats?: SeatStats;
}

/** One settled challenge: `result` 1 means seat a won, 0 means seat b won. */
export interface PairOutcome {
  kind: string;
  source_key: string;
  a_member_id: string;
  a_role: string;
  a_model: string;
  b_member_id: string;
  b_role: string;
  b_model: string;
  result: number;
}

export interface RunPerformance {
  run_id: string;
  metrics_version: number | string;
  records: SeatRecord[];
  outcomes: PairOutcome[];
  /** True while the run is live: derived from its events so far, nothing stored. Missing on older backends. */
  provisional?: boolean;
}

export const performanceKey = (runId: string) => ["performance", "run", runId] as const;

const LIVE_POLL_MS = 5000;

export function useRunPerformance(runId: string, live: boolean) {
  const q = useQuery({
    queryKey: performanceKey(runId),
    queryFn: () => api.get<RunPerformance>(`${V1}/performance/runs/${runId}`),
    placeholderData: keepPreviousData,
    refetchInterval: live ? LIVE_POLL_MS : false,
    refetchIntervalInBackground: false,
  });
  // The moment a live run ends, swap the provisional records for the stored ones. The backend stores
  // them before it marks the run finished, so a single refetch is enough.
  const wasLive = useRef(live);
  const { refetch } = q;
  useEffect(() => {
    if (wasLive.current && !live) void refetch();
    wasLive.current = live;
  }, [live, refetch]);
  return q;
}

/** Extract the run's records again; refreshes the stored view on success. */
export function useRecomputePerformance(runId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<{ run_id: string; metrics_version: number | string; records: number }>(`${V1}/performance/runs/${runId}/recompute`),
    onSuccess: () => qc.invalidateQueries({ queryKey: performanceKey(runId) }),
  });
}

// ---------------------------------------------------------------- Across runs (Insights -> Performance)
export type GroupBy = "role" | "model" | "provider" | "council" | "mode";

export interface AggRate { k: number; n: number; rate: number | null; lo: number | null; hi: number | null; shrunk: number | null; sufficient: boolean }
export interface AggMean { n: number; total: number; mean: number | null; se: number | null; lo: number | null; hi: number | null; sufficient: boolean }
export interface AggCalibration {
  n: number; pairs_kept: number; brier: number | null; brier_se: number | null; log_loss: number | null;
  overconfidence: number | null; ece: number | null; ace: number | null; auroc: number | null; sufficient: boolean;
  bins?: CalibrationBin[];
}
export interface AggGroup {
  key: string; label: string; runs: number; seat_records: number;
  rates: Record<string, AggRate>; means: Record<string, AggMean>;
  ratios: Record<string, { num: number; den: number; value: number | null }>;
  calibration: AggCalibration; counts: Record<string, number>;
}
export interface Aggregates {
  group_by: string; since: string; until: string; metrics_version: number; records: number; truncated: boolean;
  groups: AggGroup[]; metrics: Record<string, unknown>;
}

export type LeaderEntity = "model" | "role" | "member";
export interface LeaderEntry {
  entity: string; rating: number | null; lo: number | null; hi: number | null; rank: number | null;
  comparisons: number; runs: number; wins: number; win_rate: number | null; win_rate_lo: number | null; win_rate_hi: number | null;
  provisional: boolean;
}
export interface Leaderboard {
  entity: string; kind: string | null; since: string; metrics_version: number; outcomes: number; truncated: boolean;
  min_comparisons: number; min_runs: number; entries: LeaderEntry[];
}

export interface Side { k?: number | null; n: number; value: number | null }
export interface Regression {
  key: string; label: string; metric: string; kind: "rate" | "distribution"; higher_is_better: boolean | null;
  recent: Side; baseline: Side; effect: number | null; lo: number | null; hi: number | null;
  p: number | null; p_adjusted: number | null; tested: boolean; regressed: boolean; improved: boolean;
}
export interface Regressions {
  group_by: string; recent_since: string; baseline_since: string; until: string; metrics_version: number; truncated: boolean;
  min_recent: number; min_baseline: number; alpha: number; results: Regression[];
}

export const WINDOWS = [7, 30, 90, 365] as const;
const STALE_MS = 30_000;

export function useAggregates(groupBy: GroupBy, days: number) {
  return useQuery({
    queryKey: ["performance", "aggregates", groupBy, days],
    queryFn: () => api.get<Aggregates>(`${V1}/performance/aggregates?group_by=${groupBy}&days=${days}`),
    placeholderData: keepPreviousData, staleTime: STALE_MS,
  });
}

export function useLeaderboard(entity: LeaderEntity, days: number) {
  return useQuery({
    queryKey: ["performance", "leaderboard", entity, days],
    queryFn: () => api.get<Leaderboard>(`${V1}/performance/leaderboard?entity=${entity}&days=${days}`),
    placeholderData: keepPreviousData, staleTime: STALE_MS,
  });
}

/** The last week against the 30 days before it, per group. */
export function useRegressions(groupBy: GroupBy, recentDays = 7, baselineDays = 30) {
  return useQuery({
    queryKey: ["performance", "regressions", groupBy, recentDays, baselineDays],
    queryFn: () => api.get<Regressions>(`${V1}/performance/regressions?group_by=${groupBy}&recent_days=${recentDays}&baseline_days=${baselineDays}`),
    placeholderData: keepPreviousData, staleTime: STALE_MS,
  });
}
