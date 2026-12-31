// Which stage a tab shows, and how far that stage is: progress, cost, failures and voids. Safe to look
// at while a confirmatory stage runs, because none of it says how the conditions compare.

import type { ReactNode } from "react";
import { useSearchParams } from "react-router";

import { SelectField, StatusPill } from "@/components/ui";
import { count, latestStage, stageKey, stageTitle, VOID_GLOSS } from "@/features/lab/logic";
import type { StageInfo, Study } from "@/features/lab/types";

import { CostMeter } from "./CostMeter";
import { DataClassBadge } from "./DataClassBadge";
import { StatCard } from "./parts";

/** The stage in the address (`?stage=pilot&repeat=1`), or the running or latest one. */
export function usePickedStage(study: Study): [StageInfo | undefined, (key: string) => void] {
  const [params, setParams] = useSearchParams();
  const wanted = `${params.get("stage")}.${params.get("repeat") ?? 0}`;
  const picked = study.stages.find((s) => stageKey(s) === wanted) ?? latestStage(study.stages);
  const pick = (key: string) => {
    const [stage = "", repeat = "0"] = key.split(".");
    setParams({ stage, repeat }, { replace: true });
  };
  return [picked, pick];
}

export function StagePicker({ study, stage, onPick, actions }: { study: Study; stage: StageInfo; onPick: (key: string) => void; actions?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-end gap-3">
      <SelectField label="Stage" value={stageKey(stage)} onChange={(e) => onPick(e.target.value)} className="w-full sm:w-60">
        {study.stages.map((s) => <option key={stageKey(s)} value={stageKey(s)}>{stageTitle(s)}</option>)}
      </SelectField>
      <span className="flex min-h-9 flex-wrap items-center gap-2">{/* A running stage is already named in the page header. */}
        {stage.state !== "running" && <StatusPill status={stage.state} />}<DataClassBadge value={stage.data_class} className="inline-flex" /></span>
      {actions && <div className="sm:ml-auto">{actions}</div>}
    </div>
  );
}

export function StageMonitor({ stage: s }: { stage: StageInfo }) {
  const share = s.planned ? Math.round((s.done / s.planned) * 100) : 0;
  return (
    <div className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
      <StatCard title="Progress" hint={`${count(s.leased)} running, ${count(s.pending)} waiting`}>
        <p className="text-lg tabular">{count(s.done)}<span className="text-sm font-normal text-fg-muted"> of {count(s.planned)} trials</span></p>
        <div role="progressbar" aria-label="Trials done" aria-valuemin={0} aria-valuemax={s.planned} aria-valuenow={s.done} className="h-1 w-full rounded-full bg-surface-3 overflow-hidden">
          <div className="h-full bg-accent" style={{ width: `${share}%` }} />
        </div>
      </StatCard>
      <StatCard title="Cost"><CostMeter label="Stage cost" spent={s.cost_usd} cap={s.cap_usd} /></StatCard>
      <StatCard title="Failed" hint="Refusals, unreadable answers and trials that ran out of budget. They count as failures in the result.">
        <p className="text-lg tabular">{count(s.failed)}</p>
      </StatCard>
      <StatCard title="Void" hint={VOID_GLOSS}>
        <p className="text-lg tabular">{count(s.void)}<span className="text-sm font-normal text-fg-muted"> of {count(s.planned)}</span></p>
      </StatCard>
    </div>
  );
}
