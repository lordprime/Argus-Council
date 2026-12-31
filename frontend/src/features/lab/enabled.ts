// Whether the Lab is installed and switched on. This is the only part of the Lab the app shell loads:
// everything else sits behind lazy routes.

import { useQuery } from "@tanstack/react-query";

import { api, ApiError, V1 } from "@/lib/api";

import type { LabStatus, Study } from "./types";

export const labStatusKey = ["lab", "status"] as const;

/** Every Lab route answers 404 while the feature is off. */
export const isLabOff = (error: unknown) => error instanceof ApiError && error.status === 404;

export function useLabStatus() {
  return useQuery({
    queryKey: labStatusKey,
    queryFn: () => api.get<LabStatus>(`${V1}/research/status`),
    staleTime: 60_000,
    refetchInterval: (q) => (q.state.data?.worker?.state === "busy" ? 10_000 : false),
  });
}

/** True only once the server has said so: an outage or an old server never shows a dead menu item. */
export function useLabEnabled(): boolean {
  const { data } = useLabStatus();
  return Boolean(data && typeof data === "object" && data.checks && data.enabled !== false);
}

/** The study's name for the breadcrumb, from the study the page itself loads. */
export function useLabStudyName(studyId: string): string | undefined {
  return useQuery({ queryKey: ["lab", "study", studyId], queryFn: () => api.get<Study>(`${V1}/research/studies/${encodeURIComponent(studyId)}`) }).data?.name;
}
