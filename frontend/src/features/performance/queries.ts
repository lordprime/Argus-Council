// A finished run's per-seat performance records (GET/POST /api/v1/performance/runs/{id}).

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, V1 } from "@/lib/api";

export interface SeatRecord {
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
}

export const performanceKey = (runId: string) => ["performance", "run", runId] as const;

export function useRunPerformance(runId: string, enabled: boolean) {
  return useQuery({
    queryKey: performanceKey(runId),
    queryFn: () => api.get<RunPerformance>(`${V1}/performance/runs/${runId}`),
    enabled,
  });
}

/** Extract the run's records again; refreshes the stored view on success. */
export function useRecomputePerformance(runId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<{ run_id: string; metrics_version: number | string; records: number }>(`${V1}/performance/runs/${runId}/recompute`),
    onSuccess: () => qc.invalidateQueries({ queryKey: performanceKey(runId) }),
  });
}
