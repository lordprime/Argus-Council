// TanStack Query hooks for the Lab (/api/v1/research).

import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect } from "react";

import type { SessionUser } from "@/features/admin/queries";
import { api, request, V1 } from "@/lib/api";
import { useSession } from "@/stores/session";
import { toast } from "@/stores/toast";

import { labStatusKey } from "./enabled";
import { isLiveSeries } from "./logic";
import type {
  Checks, CorrelateRequest, CorrelationPoints, Correlations, Dataset, FetchJob, Gate, Matrix, Measures, Pack, Plan, PlanCheck, PlanExample, Protocol, Results,
  RoundsPreview, RoundsRequest, Series, SeriesResults, Simulation, SimulationParams, StageInfo, StageName, Study, StudySummary, TrialDetail, TrialPage,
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
  fetches: ["lab", "dataset-fetches"] as const,
  rounds: (id: string) => ["lab", "study", id, "rounds"] as const,
  roundResults: (id: string, series: string) => ["lab", "study", id, "rounds", series, "results"] as const,
  measures: (id: string, at: StageAt & { series_id?: string }) => ["lab", "study", id, "measures", at] as const,
  correlations: (id: string, at: ResultsAt) => ["lab", "study", id, "correlations", at] as const,
  plan: (id: string) => ["lab", "study", id, "plan"] as const,
  simulation: (p: SimulationParams) => ["lab", "simulation", p] as const,
};

export interface StageAt { stage: StageName; repeat: number }
/** One stage, or all rounds of a series. */
export type ResultsAt = StageAt | { series_id: string };
export interface TrialFilter { stage?: string; repeat?: number; arm?: string; model?: string; world?: string; state?: string }

const qs = (f: object) => {
  const p = new URLSearchParams(Object.entries(f).filter(([, v]) => v != null && v !== "").map(([k, v]) => [k, String(v)]));
  return p.size ? `?${p}` : "";
};
const id = encodeURIComponent;

/** A browser session holds every scope, so the only account that cannot change the Lab is a viewer. */
export const useCanWriteLab = () => useSession((s) => (s.user as SessionUser | null)?.role !== "viewer");

/** Fetches a file with the session's token and hands it to the browser under `name`. */
async function saveFile(path: string, name: string) {
  const resp = await request<Response>(path, { raw: true });
  const url = URL.createObjectURL(await resp.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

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
    mutationFn: ({ stage, repeat, name }: { stage: StageName; repeat: number; name: string }) =>
      saveFile(`${LAB}/studies/${id(studyId)}/export${qs({ stage, repeat })}`, name),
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

// ------------------------------------------------------------------ fetching datasets
export const FETCH_POLL_MS = 1500;
export const isFetching = (j: FetchJob) => j.state === "waiting" || j.state === "running";

/** The server's downloads, looked at often while one runs. The list of datasets follows when one ends. */
export function useFetchJobs() {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: labKeys.fetches,
    queryFn: () => api.get<{ jobs: FetchJob[] }>(`${LAB}/datasets/fetch`).then((r) => r.jobs),
    refetchInterval: (s) => (s.state.data?.some(isFetching) ? FETCH_POLL_MS : false),
  });
  const ended = (q.data ?? []).filter((j) => !isFetching(j)).map((j) => `${j.name}:${j.state}:${j.finished_at ?? ""}`).sort().join(" ");
  useEffect(() => { if (ended) void qc.invalidateQueries({ queryKey: labKeys.datasets }); }, [qc, ended]);
  return q;
}

/** One dataset by name, or every open one that a study still misses. */
export function useFetchDatasets() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (what: { names: string[] } | { studyId: string }) => {
      if ("studyId" in what) return (await api.post<{ jobs: FetchJob[] }>(`${LAB}/studies/${id(what.studyId)}/datasets/fetch`)).jobs;
      const jobs: FetchJob[] = [];
      for (const name of what.names) jobs.push(...(await api.post<{ jobs: FetchJob[] }>(`${LAB}/datasets/${id(name)}/fetch`)).jobs);
      return jobs;
    },
    onSuccess: (jobs) => {
      qc.setQueryData<FetchJob[]>(labKeys.fetches, (old = []) => [...old.filter((o) => !jobs.some((j) => j.name === o.name)), ...jobs]);
    },
    onSettled: () => qc.invalidateQueries({ queryKey: labKeys.fetches }),
  });
}

// ------------------------------------------------------------------ rounds
/** A study's series, newest first. A round that starts or ends also changes the study's list of stages. */
export function useSeries(studyId: string) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: labKeys.rounds(studyId),
    queryFn: () => api.get<{ series: Series[] }>(`${LAB}/studies/${id(studyId)}/rounds`).then((r) => r.series),
    refetchInterval: (s) => (s.state.data?.some(isLiveSeries) ? RUNNING_POLL_MS : false),
  });
  const stages = (q.data ?? []).flatMap((s) => s.members.map((m) => `${m.stage}.${m.repeat}.${m.state}`)).join(" ");
  useEffect(() => {
    if (!stages) return;
    const known = qc.getQueryData<Study>(labKeys.study(studyId))?.stages.map((s) => `${s.stage}.${s.repeat}.${s.state}`);
    if (known && stages.split(" ").some((s) => !known.includes(s))) void qc.invalidateQueries({ queryKey: labKeys.study(studyId), exact: true });
  }, [qc, studyId, stages]);
  return q;
}

export const useRoundsPreview = (studyId: string, body: RoundsRequest) =>
  useQuery({
    queryKey: [...labKeys.study(studyId), "rounds-preview", body],
    queryFn: () => api.post<RoundsPreview>(`${LAB}/studies/${id(studyId)}/rounds/preview`, body),
    placeholderData: keepPreviousData,
  });

export function useStartRounds(studyId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ key, ...body }: RoundsRequest & { key: string }) =>
      request<Series>(`${LAB}/studies/${id(studyId)}/rounds`, { method: "POST", json: body, headers: { "Idempotency-Key": key } }),
    onSettled: () => refreshStudy(qc, studyId),
  });
}

function useSeriesChange<T>(studyId: string, path: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ seriesId, ...body }: { seriesId: string } & T) => api.post<Series>(`${LAB}/rounds/${id(seriesId)}/${path}`, body),
    onSuccess: () => refreshStudy(qc, studyId),
  });
}
export const useStopRounds = (studyId: string) => useSeriesChange<{ after_round: boolean }>(studyId, "stop");
export const useResumeRounds = (studyId: string) => useSeriesChange<{ max_usd?: number }>(studyId, "resume");
export const useAddRounds = (studyId: string) => useSeriesChange<{ rounds: number; max_usd?: number; reason?: string }>(studyId, "add");

export const useRoundResults = (studyId: string, seriesId: string, enabled = true) =>
  useQuery({
    queryKey: labKeys.roundResults(studyId, seriesId),
    queryFn: () => api.get<SeriesResults>(`${LAB}/rounds/${id(seriesId)}/results`),
    enabled,
  });

export function useComputeRounds(studyId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (seriesId: string) => api.post<SeriesResults>(`${LAB}/rounds/${id(seriesId)}/results/compute`),
    onSuccess: (r, seriesId) => qc.setQueryData(labKeys.roundResults(studyId, seriesId), r),
  });
}

export const useExportRounds = () =>
  useMutation({ mutationFn: ({ seriesId, name }: { seriesId: string; name: string }) => saveFile(`${LAB}/rounds/${id(seriesId)}/export`, name) });

// ------------------------------------------------------------------ correlations
export const useMeasures = (studyId: string, at: StageAt, series_id?: string) =>
  useQuery({
    queryKey: labKeys.measures(studyId, { ...at, series_id }),
    queryFn: () => api.get<Measures>(`${LAB}/studies/${id(studyId)}/correlations/measures${qs({ ...at, series_id })}`),
  });

export const useCorrelations = (studyId: string, at: ResultsAt) =>
  useQuery({
    queryKey: labKeys.correlations(studyId, at),
    queryFn: () => api.get<Correlations>(`${LAB}/studies/${id(studyId)}/correlations${qs(at)}`),
  });

export function useCorrelate(studyId: string, at: ResultsAt) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CorrelateRequest) => api.post<Correlations>(`${LAB}/studies/${id(studyId)}/correlations/compute`, body),
    // The answer may hold only the family just computed, so the stored whole is read again.
    onSuccess: () => qc.invalidateQueries({ queryKey: labKeys.correlations(studyId, at) }),
  });
}

export interface PointsFilter extends StageAt { x: string; y: string; points: string; by?: string; level?: string }
export const useCorrelationPoints = (studyId: string, f: PointsFilter) =>
  useQuery({
    queryKey: [...labKeys.study(studyId), "correlation-points", f],
    queryFn: () => api.get<CorrelationPoints>(`${LAB}/studies/${id(studyId)}/correlations/points${qs(f)}`),
    placeholderData: keepPreviousData,
  });

export const useExportCorrelations = (studyId: string) =>
  useMutation({ mutationFn: ({ at, name }: { at: ResultsAt; name: string }) => saveFile(`${LAB}/studies/${id(studyId)}/correlations/export${qs(at)}`, name) });

// ------------------------------------------------------------------ the plan file
export const usePlan = (studyId: string) =>
  useQuery({ queryKey: labKeys.plan(studyId), queryFn: () => api.get<Plan>(`${LAB}/studies/${id(studyId)}/plan`) });

/** Asked again for each settled text, and only for one that is not the saved plan. */
export const usePlanCheck = (studyId: string, text: string, enabled: boolean) =>
  useQuery({
    queryKey: [...labKeys.study(studyId), "plan-check", text],
    queryFn: () => api.post<PlanCheck>(`${LAB}/studies/${id(studyId)}/plan/validate`, { text }),
    placeholderData: keepPreviousData,
    enabled,
    gcTime: 60_000,
  });

export function useSavePlan(studyId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (text: string) => api.put<Plan>(`${LAB}/studies/${id(studyId)}/plan`, { text }),
    onSuccess: (plan) => {
      qc.setQueryData(labKeys.plan(studyId), plan);
      refreshStudy(qc, studyId);
    },
  });
}

export const useDownloadPlan = (studyId: string) =>
  useMutation({ mutationFn: (name: string) => saveFile(`${LAB}/studies/${id(studyId)}/plan.yaml`, name) });

export const usePlanExamples = (enabled: boolean) =>
  useQuery({
    queryKey: ["lab", "plan-examples"], queryFn: () => api.get<{ examples: PlanExample[] }>(`${LAB}/plan-examples`).then((r) => r.examples), enabled, staleTime: 300_000,
  });
