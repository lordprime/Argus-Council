// TanStack Query hooks for the Lab (/api/v1/research).

import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";

import { api, request, V1 } from "@/lib/api";
import { toast } from "@/stores/toast";

import { labStatusKey } from "./enabled";
import type {
  Checks, Dataset, Gate, Matrix, Pack, Protocol, Results, Simulation, SimulationParams, StageInfo, StageName, Study, StudySummary, TrialDetail, TrialPage,
} from "./types";

const LAB = `${V1}/research`;
const RUNNING_POLL_MS = 10_000;

export const labKeys = {
  studies: ["lab", "studies"] as const,
  packs: ["lab", "packs"] as const,
  study: (id: string) => ["lab", "study", id] as const,
  protocol: (id: string) => ["lab", "study", id, "protocol"] as const,
  gate: (id: string, stage: string, units: number | null, repeat: number, cap: number | null) => ["lab", "study", id, "gate", stage, units, repeat, cap] as const,
  matrix: (id: string, f: TrialFilter) => ["lab", "study", id, "matrix", f] as const,
  trials: (id: string, f: TrialFilter) => ["lab", "study", id, "trials", f] as const,
  trial: (id: string) => ["lab", "trial", id] as const,
  results: (id: string, stage: string, repeat: number) => ["lab", "study", id, "results", stage, repeat] as const,
  checks: (studyId?: string) => ["lab", "checks", studyId ?? ""] as const,
  datasets: ["lab", "datasets"] as const,
  simulation: (p: SimulationParams) => ["lab", "simulation", p] as const,
};

export interface TrialFilter { stage?: string; repeat?: number; arm?: string; model?: string; world?: string; state?: string }

const qs = (f: object) => {
  const p = new URLSearchParams(Object.entries(f).filter(([, v]) => v != null && v !== "").map(([k, v]) => [k, String(v)]));
  return p.size ? `?${p}` : "";
};
const id = encodeURIComponent;

// ------------------------------------------------------------------ studies
export const useStudies = () =>
  useQuery({
    queryKey: labKeys.studies,
    queryFn: () => api.get<{ studies: StudySummary[] }>(`${LAB}/studies`).then((r) => r.studies),
    refetchInterval: (q) => (q.state.data?.some((s) => s.stage_state === "running") ? RUNNING_POLL_MS : false),
  });

export const usePacks = (enabled: boolean) =>
  useQuery({ queryKey: labKeys.packs, queryFn: () => api.get<{ packs: Pack[] }>(`${LAB}/packs`).then((r) => r.packs), enabled, staleTime: 300_000 });

export const useStudy = (studyId: string) =>
  useQuery({
    queryKey: labKeys.study(studyId),
    queryFn: () => api.get<Study>(`${LAB}/studies/${id(studyId)}`),
    refetchInterval: (q) => (q.state.data?.stages.some((s) => s.state === "running") ? RUNNING_POLL_MS : false),
  });

export function useCreateStudy() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { pack: string; name?: string }) => api.post<StudySummary>(`${LAB}/studies`, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: labKeys.studies }),
  });
}

/** Anything that changes a study changes its pages, its row in the list and the month's spend. */
function refreshStudy(qc: QueryClient, studyId: string) {
  void qc.invalidateQueries({ queryKey: labKeys.study(studyId) });
  void qc.invalidateQueries({ queryKey: labKeys.studies });
  void qc.invalidateQueries({ queryKey: labStatusKey });
}

export function useUpdateStudy(studyId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (patch: { name?: string; description?: string; cap_usd?: number | null }) => api.patch<Study>(`${LAB}/studies/${id(studyId)}`, patch),
    onSuccess: () => refreshStudy(qc, studyId),
  });
}

// ------------------------------------------------------------------ protocol
export const useProtocol = (studyId: string) =>
  useQuery({ queryKey: labKeys.protocol(studyId), queryFn: () => api.get<Protocol>(`${LAB}/studies/${id(studyId)}/protocol`) });

function useProtocolChange<T>(studyId: string, send: (body: T) => Promise<unknown>) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: send, onSuccess: () => refreshStudy(qc, studyId) });
}
export const useSaveProtocol = (studyId: string) =>
  useProtocolChange(studyId, (manifest: Record<string, unknown>) => api.put<Protocol>(`${LAB}/studies/${id(studyId)}/protocol`, { manifest }));
export const useFreeze = (studyId: string) =>
  useProtocolChange(studyId, (body: { confirm_key: string; anchor?: string }) => api.post<Protocol>(`${LAB}/studies/${id(studyId)}/freeze`, body));
export const useAddDeviation = (studyId: string) =>
  useProtocolChange(studyId, (body: { reason: string; change: Record<string, unknown> }) => api.post(`${LAB}/studies/${id(studyId)}/deviations`, body));
export const useAddAnchor = (studyId: string) =>
  useProtocolChange(studyId, (body: { stage: string; location: string }) => api.post(`${LAB}/studies/${id(studyId)}/anchors`, body));

// ------------------------------------------------------------------ stages
export const useGate = (studyId: string, stage: StageName, units: number | null, repeat: number, cap: number | null) =>
  useQuery({
    queryKey: labKeys.gate(studyId, stage, units, repeat, cap),
    queryFn: () => api.get<Gate>(`${LAB}/studies/${id(studyId)}/stages/${stage}/gate${qs({ units, repeat, max_usd: cap })}`),
    placeholderData: keepPreviousData,
  });

export function useStartStage(studyId: string) {
  const qc = useQueryClient();
  return useMutation({
    /** `key` stays the same when a start is retried, so a lost answer never starts a stage twice. */
    mutationFn: ({ stage, key, ...body }: { stage: StageName; key: string; units?: number; repeat?: number; max_usd?: number }) =>
      request<StageInfo>(`${LAB}/studies/${id(studyId)}/stages/${stage}/start`, { method: "POST", json: body, headers: { "Idempotency-Key": key } }),
    onSuccess: () => refreshStudy(qc, studyId),
    onError: () => refreshStudy(qc, studyId),
  });
}

export function useStopStage(studyId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<StageInfo>(`${LAB}/studies/${id(studyId)}/stop`),
    onSuccess: () => {
      refreshStudy(qc, studyId);
      toast({ tone: "info", title: "Stage stopped", body: "Finished trials are kept. You can continue from here." });
    },
  });
}

// ------------------------------------------------------------------ trials
export const useMatrix = (studyId: string, f: TrialFilter, enabled = true) =>
  useQuery({
    queryKey: labKeys.matrix(studyId, f),
    queryFn: () => api.get<Matrix>(`${LAB}/studies/${id(studyId)}/matrix${qs(f)}`),
    placeholderData: keepPreviousData,
    enabled,
  });

export const useTrials = (studyId: string, f: TrialFilter, enabled = true) =>
  useInfiniteQuery({
    queryKey: labKeys.trials(studyId, f),
    queryFn: ({ pageParam }) => api.get<TrialPage>(`${LAB}/studies/${id(studyId)}/trials${qs({ ...f, limit: 25, cursor: pageParam })}`),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor || undefined,
    placeholderData: keepPreviousData,
    enabled,
  });

export const trialQuery = (trialId: string) => ({
  queryKey: labKeys.trial(trialId),
  queryFn: () => api.get<TrialDetail>(`${LAB}/trials/${id(trialId)}`),
});
export const useTrial = (trialId: string) => useQuery(trialQuery(trialId));

// ------------------------------------------------------------------ results
export const useResults = (studyId: string, stage: StageName | undefined, repeat: number) =>
  useQuery({
    queryKey: labKeys.results(studyId, stage ?? "", repeat),
    queryFn: () => api.get<Results>(`${LAB}/studies/${id(studyId)}/results${qs({ stage, repeat })}`),
    enabled: Boolean(stage),
  });

export function useComputeResults(studyId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { stage: StageName; repeat?: number }) => api.post(`${LAB}/studies/${id(studyId)}/results/compute`, body),
    onSuccess: () => refreshStudy(qc, studyId),
  });
}

export function useUnblind(studyId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { stage: StageName; reason: string }) => api.post(`${LAB}/studies/${id(studyId)}/unblind`, body),
    onSuccess: () => refreshStudy(qc, studyId),
  });
}

/** The evidence bundle as a file. The browser names it after the study, stage and data class. */
export function useExportBundle(studyId: string) {
  return useMutation({
    mutationFn: async ({ stage, repeat, name }: { stage: StageName; repeat: number; name: string }) => {
      const resp = await request<Response>(`${LAB}/studies/${id(studyId)}/export${qs({ stage, repeat })}`, { raw: true });
      const url = URL.createObjectURL(await resp.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = name;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 0);
    },
  });
}

// ------------------------------------------------------------------ checks, datasets, simulations
/** Checks asked for but not finished: the server answers before a long run ends, so keep looking. */
export interface PendingChecks { ids: string[]; since: number }
const CHECK_POLL_MS = 3000;
const CHECK_WAIT_MS = 10 * 60_000;

export const checksPending = (data: Checks | undefined, p: PendingChecks | null): string[] =>
  p && data ? data.checks.filter((c) => p.ids.includes(c.id) && (!c.ran_at || Date.parse(c.ran_at) < p.since)).map((c) => c.id) : [];

export const useChecks = (studyId?: string, pending: PendingChecks | null = null) =>
  useQuery({
    queryKey: labKeys.checks(studyId),
    queryFn: () => api.get<Checks>(`${LAB}/checks${qs({ study_id: studyId })}`),
    refetchInterval: (q) => (pending && Date.now() - pending.since < CHECK_WAIT_MS && checksPending(q.state.data, pending).length ? CHECK_POLL_MS : false),
  });

export function useRunChecks(studyId?: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (ids?: string[]) => api.post<Checks>(`${LAB}/checks/run`, { ...(ids ? { ids } : {}), ...(studyId ? { study_id: studyId } : {}) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["lab"] }), // gates and trust depend on the checks
  });
}

export const useDatasets = () =>
  useQuery({ queryKey: labKeys.datasets, queryFn: () => api.get<{ datasets: Dataset[] }>(`${LAB}/datasets`).then((r) => r.datasets) });

/** A seeded simulation gives the same answer each time, so an answer never goes stale by itself. */
export const useSimulation = (p: SimulationParams) =>
  useQuery({
    queryKey: labKeys.simulation(p),
    queryFn: () => api.post<Simulation>(`${LAB}/simulate`, p),
    staleTime: Infinity,
    placeholderData: keepPreviousData,
  });
