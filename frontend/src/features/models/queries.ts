// Model catalog reads and changes (GET/PUT /api/v1/models, feed refresh, retired-model replace).

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, V1 } from "@/lib/api";
import { keys } from "@/lib/queries";

export type Strategy = "quality" | "balanced" | "economy";
export const STRATEGIES: Strategy[] = ["quality", "balanced", "economy"];

export type PriceBasis = "listed" | "feed" | "reference" | "estimated" | "subscription" | "self_hosted";

export interface ModelEntry {
  provider: string;
  kind: string;
  model: string;
  price: { input: number; output: number; basis: PriceBasis };
  prior: { reasoning: number; coding: number; writing: number; speed: number; source: string };
  score: { reasoning: number; coding: number; writing: number; speed: number };
  /** Auto-council utility per role under the requested strategy (higher is better). */
  utility?: Record<string, number>;
  /** Points the owner's runs moved the score, and how many seat records back it. */
  adjust: number;
  evidence: number;
  available: "yes" | "no" | "unknown";
  excluded: boolean;
  pinned_roles: string[];
}

export interface Pick { provider: string; model: string; seat_usd: number; pinned: boolean }
export type RolePicks = Record<Strategy, Pick | null>;

export interface RetiredUse {
  council_id: string;
  council_name: string;
  member_id: string;
  member_name: string;
  role: string;
  provider: string;
  model: string;
}

export interface ModelsResponse {
  strategy: Strategy;
  models: ModelEntry[];
  other_models: { provider: string; model: string }[];
  picks: Record<string, RolePicks>;
  roles: string[];
  feed: { enabled: boolean; source: string | null; fetched_at: string | null; entries: number };
  retired_in_councils: RetiredUse[];
}

export interface PreferencePatch { provider: string; model: string; excluded: boolean; pinned_roles: string[] }

const MODELS_KEY = ["models"] as const;

export const useModels = (strategy: Strategy) =>
  useQuery({
    queryKey: [...MODELS_KEY, strategy],
    queryFn: () => api.get<ModelsResponse>(`${V1}/models?strategy=${strategy}`),
    placeholderData: keepPreviousData,
    retry: false,
  });

/** Every change here can alter picks and saved councils, so both caches refresh together. */
function useCatalogMutation<TVars, TData>(fn: (v: TVars) => Promise<TData>) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: MODELS_KEY });
      void qc.invalidateQueries({ queryKey: keys.councils });
    },
  });
}

export const useSetModelPreference = () =>
  useCatalogMutation((p: PreferencePatch) => api.put<ModelEntry>(`${V1}/models/preferences`, p));

export const useRefreshFeed = () =>
  useCatalogMutation(() => api.post<{ fetched_at: string; entries: number }>(`${V1}/models/feed/refresh`));

export const useReplaceModel = () =>
  useCatalogMutation(({ councilId, memberId, strategy }: { councilId: string; memberId: string; strategy: Strategy }) =>
    api.post(`${V1}/councils/${encodeURIComponent(councilId)}/members/${encodeURIComponent(memberId)}/replace-model`, { strategy }));
