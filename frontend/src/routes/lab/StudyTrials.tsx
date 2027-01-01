import { useQueryClient } from "@tanstack/react-query";
import { TableProperties } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";

import { Async, DataTable, Panel, Val } from "@/components/lab/parts";
import { RoundsPanel } from "@/components/lab/RoundsPanel";
import { StageMonitor, StagePicker, usePickedStage } from "@/components/lab/StageMonitor";
import { StartStage } from "@/components/lab/StartStage";
import { StudyPage } from "@/components/lab/StudyPage";
import { TrialMatrix } from "@/components/lab/TrialMatrix";
import { TrialPanel } from "@/components/lab/TrialPanel";
import { Button, Card, EmptyState, FilterBar, SelectField, StatusPill } from "@/components/ui";
import { count, isLiveSeries, modelName, money, runningStage, STATE_WORD, unitLabel } from "@/features/lab/logic";
import { trialQuery, useCanWriteLab, useMatrix, useSeries, useTrials } from "@/features/lab/queries";
import type { Matrix, StageInfo, Study, TrialRow } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { toast } from "@/stores/toast";

function MatrixCard({ study, stage, onOpen }: { study: Study; stage: StageInfo; onOpen: (id: string) => void }) {
  const [world, setWorld] = useState("");
  const [model, setModel] = useState("");
  const at = { stage: stage.stage, repeat: stage.repeat };
  const all = useMatrix(study.id, at);
  const first = all.data;
  const pick = { world: world || first?.worlds[0], model: model || first?.models[0] };
  // One world and one model at a time: the unfiltered answer only names the choices.
  const split = (first?.worlds.length ?? 0) > 1 || (first?.models.length ?? 0) > 1;
  const one = useMatrix(study.id, { ...at, ...pick }, Boolean(first) && split);
  const shown = split ? one : all;
  const title = `${pick.world ? `${pick.world.charAt(0).toUpperCase()}${pick.world.slice(1).replace(/_/g, " ")} world` : "Trials"}${pick.model ? `, ${modelName(pick.model)}` : ""}`;
  return (
    <Panel title={title} description="Which trials exist, run and finished. Outcomes are left out here on purpose: looking at them early invites stopping early."
      actions={first && (first.worlds.length > 1 || first.models.length > 1) && <>
        {first.worlds.length > 1 && (
          <SelectField label="World" value={pick.world} onChange={(e) => setWorld(e.target.value)} className="w-full sm:w-36">
            {first.worlds.map((w) => <option key={w} value={w}>{w}</option>)}
          </SelectField>
        )}
        {first.models.length > 1 && (
          <SelectField label="Model" value={pick.model} onChange={(e) => setModel(e.target.value)} className="w-full sm:w-56">
            {first.models.map((m) => <option key={m} value={m}>{modelName(m)}</option>)}
          </SelectField>
        )}
      </>}>
      <Async<Matrix> q={shown} what="the trial matrix" lines={6}>
        {(m) => m.units.length ? <TrialMatrix matrix={m} label={`Trials by condition and unit. ${title}`} onOpen={onOpen} />
          : <p className="text-sm text-fg-muted">No trials are planned here yet. They appear a moment after the stage starts.</p>}
      </Async>
    </Panel>
  );
}

function TrialTable({ study, stage, onOpen }: { study: Study; stage: StageInfo; onOpen: (id: string) => void }) {
  const [params, setParams] = useSearchParams();
  const get = (k: string) => params.get(k) ?? "";
  const set = (k: string, v: string) => setParams((p) => { if (v) p.set(k, v); else p.delete(k); return p; }, { replace: true });
  const matrix = useMatrix(study.id, { stage: stage.stage, repeat: stage.repeat });
  const q = useTrials(study.id, { stage: stage.stage, repeat: stage.repeat, arm: get("arm"), model: get("model"), state: get("state") });
  const rows = q.data?.pages.flatMap((p) => p.trials) ?? [];
  const total = q.data?.pages[0]?.total ?? 0;
  const filtered = Boolean(get("arm") || get("model") || get("state"));
  const heading = useRef<HTMLDivElement>(null);
  // A result links here with its model picked: bring the list it asked for into view.
  const focusList = params.get("list") === "1";
  useEffect(() => { if (focusList) heading.current?.scrollIntoView({ block: "start" }); }, [focusList]);
  return (
    <div ref={heading} className="scroll-mt-16">
      <Panel title="All trials" description="In the order they run. Conditions are interleaved, so a change at the provider reaches all of them alike.">
        <FilterBar label="Filter trials" canClear={filtered} onClear={() => setParams({ stage: stage.stage, repeat: String(stage.repeat) }, { replace: true })}>
          <SelectField label="Condition" value={get("arm")} onChange={(e) => set("arm", e.target.value)} className="w-full sm:w-48">
            <option value="">All</option>
            {matrix.data?.arms.map((a) => <option key={a.id} value={a.id}>{a.id === a.label ? a.id : `${a.id}: ${a.label}`}</option>)}
          </SelectField>
          <SelectField label="Model" value={get("model")} onChange={(e) => set("model", e.target.value)} className="w-full sm:w-56">
            <option value="">All</option>
            {matrix.data?.models.map((m) => <option key={m} value={m}>{modelName(m)}</option>)}
          </SelectField>
          <SelectField label="State" value={get("state")} onChange={(e) => set("state", e.target.value)} className="w-full sm:w-36">
            <option value="">All</option>
            {(["done", "leased", "pending", "void"] as const).map((s) => <option key={s} value={s}>{STATE_WORD[s]}</option>)}
          </SelectField>
        </FilterBar>
        <Async q={{ data: q.data, error: q.error, refetch: q.refetch }} what="the trials" lines={6}>
          {() => rows.length === 0 ? <p className="text-sm text-fg-muted">{filtered ? "No trials match these filters." : "No trials yet."}</p> : (
            <>
              <DataTable<TrialRow> caption="Trials" rows={rows} rowKey={(t) => t.id} columns={[
                { head: "Trial", cell: (t) => (
                  <button type="button" onClick={() => onOpen(t.id)} className="inline-flex min-h-6 items-center text-left font-mono text-xs text-accent underline underline-offset-2">
                    {unitLabel(t.unit)}{t.replicate > 0 && `, repeat ${t.replicate}`}<span className="sr-only">, condition {t.arm}</span>
                  </button>
                ) },
                { head: "Condition", cell: (t) => t.arm },
                { head: "Model", wide: true, cell: (t) => <span className="break-all">{modelName(t.model_key)}</span> },
                { head: "State", cell: (t) => <span className="inline-flex flex-wrap items-center gap-1.5"><StatusPill status={STATE_WORD[t.state]} />{t.failure && <span className="text-xs text-fg-muted">failed: {t.failure.replace(/_/g, " ")}</span>}</span> },
                { head: "Attempts", wide: true, align: "right", cell: (t) => count(t.attempts) },
                { head: "Cost", wide: true, align: "right", cell: (t) => <Val>{money(t.cost_usd)}</Val> },
              ]} />
              <div className="flex flex-wrap items-center gap-3 text-xs text-fg-subtle">
                <span className="tabular">{count(rows.length)} of {count(total)} trials</span>
                {q.hasNextPage && <Button size="sm" loading={q.isFetchingNextPage} onClick={() => void q.fetchNextPage()}>Show more</Button>}
              </div>
            </>
          )}
        </Async>
      </Panel>
    </div>
  );
}

function TrialsTab({ study }: { study: Study }) {
  const [stage, pick] = usePickedStage(study);
  const [open, setOpen] = useState<string | null>(null);
  const qc = useQueryClient();
  const navigate = useNavigate();
  const detail = useRef<HTMLDivElement>(null);
  const running = runningStage(study);
  const canWrite = useCanWriteLab();
  const series = useSeries(study.id).data ?? [];
  // Between two rounds no stage runs for a moment, and nothing else can start then either.
  const busy = Boolean(running) || series.some(isLiveSeries);

  /** A trial with a run opens as that run. One without (scripted, waiting, void) is described in place. */
  const openTrial = async (trialId: string) => {
    try {
      const t = await qc.fetchQuery({ ...trialQuery(trialId), staleTime: 5000 });
      if (t.run_id) void navigate(`/runs/${t.run_id}`);
      else setOpen(trialId);
    } catch (e) {
      toast({ tone: "danger", title: "The trial did not open", body: errorMessage(e) });
    }
  };
  useEffect(() => {
    if (!open) return;
    detail.current?.scrollIntoView({ block: "nearest" });
    detail.current?.focus({ preventScroll: true });
  }, [open]);

  if (!stage) {
    return (
      <>
        {canWrite && <StartStage study={study} />}
        <Card as="div">
          <EmptyState icon={TableProperties} title="No trials yet" body="Start with the scripted stage. It runs the whole design with known behaviour, so mistakes in the design show up before they cost anything." />
        </Card>
      </>
    );
  }
  return (
    <>
      <StagePicker study={study} stage={stage} onPick={pick} />
      <StageMonitor stage={stage} />
      <RoundsPanel study={study} series={series} />
      {stage.blinded && stage.state === "running" && (
        <p className="text-sm text-fg-muted">Estimates open when the stage is complete. Until then this page shows progress, cost and failures.</p>
      )}
      <MatrixCard key={`${stage.stage}.${stage.repeat}`} study={study} stage={stage} onOpen={(id) => void openTrial(id)} />
      {open && <div ref={detail} tabIndex={-1} className="scroll-mt-16 rounded-lg"><TrialPanel trialId={open} onClose={() => setOpen(null)} /></div>}
      {!busy && canWrite && <StartStage study={study} series={series} />}
      <TrialTable study={study} stage={stage} onOpen={(id) => void openTrial(id)} />
    </>
  );
}

export default function StudyTrials() {
  return <StudyPage>{(study) => <TrialsTab study={study} />}</StudyPage>;
}
