// Pick a stage, see what it runs and what it is likely to cost, then start it. The estimate is on the
// button. When something stands in the way, the reason takes the button's place.

import { Play } from "lucide-react";
import { useState } from "react";

import { Button, Callout, ErrorState, Segmented, Skeleton, TextField } from "@/components/ui";
import { useDebouncedValue } from "@/components/ui/patterns";
import { finite } from "@/features/insights/logic";
import { count, nextStage, plural, refusalReasons, repeatFor, STAGE_JOB, STAGE_LABEL, STAGE_NOUN, STAGES, startLabel } from "@/features/lab/logic";
import { useGate, useStartStage } from "@/features/lab/queries";
import type { Gate, StageName, Study } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { usd } from "@/lib/format";
import { toast } from "@/stores/toast";

import { GateList } from "./GateList";
import { Panel } from "./parts";

const newKey = () => (typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `lab-${Date.now()}-${Math.random().toString(36).slice(2)}`);

/** Why the button has no amount, or what the amount rests on. */
function EstimateNote({ stage, gate }: { stage: StageName; gate: Gate }) {
  if (stage === "scripted") return <>No language model is called, so this stage costs nothing.</>;
  if (!finite(gate.estimate.usd)) {
    return <>There is no basis for a cost estimate yet. {stage === "smoke" ? "This stage measures what one trial costs, and the cap limits what it can spend." : "Run the smoke stage first to measure what one trial costs."}</>;
  }
  return <>Estimate: {gate.estimate.basis || "from earlier trials of this study"}. The stage stops before it passes the cap.</>;
}

/** The gate, the note and the button (or the reasons) for one stage. */
export function StartControl({ study, stage, units, cap }: { study: Study; stage: StageName; units: number | null; cap: number | null }) {
  const { repeat, resume } = repeatFor(study.stages, stage);
  const settledCap = useDebouncedValue(cap);
  const gate = useGate(study.id, stage, units, repeat, settledCap);
  const start = useStartStage(study.id);
  const [key, setKey] = useState(newKey);
  if (gate.error && !gate.data) return <ErrorState error={gate.error} title="Could not check whether this stage can start" onRetry={() => void gate.refetch()} />;
  if (!gate.data) return <div role="status" aria-label="Checking whether this stage can start"><Skeleton className="h-9 w-64" /></div>;
  const g = gate.data;
  // A refusal stands until the inputs it was given for change.
  const same = start.variables?.units === (units ?? undefined) && start.variables?.max_usd === (cap ?? undefined);
  const refused = same ? refusalReasons(start.error) : [];
  const reasons = refused.length ? refused : g.can_start ? [] : g.reasons.filter((r) => !(r.code === "cap_missing" && cap != null));
  if (refused.length || (!g.can_start && (reasons.length || !g.reasons.length))) {
    return <GateList title={`The ${STAGE_NOUN[stage]} cannot start yet`} reasons={reasons} studyId={study.id} />;
  }
  const checking = gate.isPlaceholderData || settledCap !== cap;
  const limit = cap ?? g.cap_usd;
  const go = () => start.mutate(
    { stage, key, repeat, ...(units ? { units } : {}), ...(cap != null ? { max_usd: cap } : {}) },
    { onSuccess: () => { setKey(newKey()); toast({ tone: "success", title: `${STAGE_LABEL[stage]} stage started` }); } },
  );
  return (
    <div className="flex flex-col gap-2">
      <p className="text-sm text-fg-muted">
        <span className="text-fg font-medium tabular">{finite(g.trials) ? plural(g.trials, "trial") : `${count(g.trials)} trials`}</span>
        {repeat > 0 && !resume && `, as repeat ${repeat} with new seeds`}{resume && ", continuing where it stopped"}. <EstimateNote stage={stage} gate={g} />
      </p>
      {start.error && same && <Callout tone="danger" title="The stage did not start">{errorMessage(start.error)}</Callout>}
      <div>
        <Button variant="primary" icon={Play} loading={start.isPending} disabled={checking} onClick={go} className="h-auto min-h-9 whitespace-normal! py-1.5 text-left">
          {startLabel(stage, g, limit, resume)}
        </Button>
      </div>
    </div>
  );
}

const positive = (s: string, whole: boolean) => {
  const n = Number(s);
  return s.trim() && Number.isFinite(n) && n > 0 && (!whole || Number.isInteger(n)) ? n : null;
};

export function StartStage({ study }: { study: Study }) {
  const suggested = nextStage(study.stages);
  const [picked, setPicked] = useState<StageName | null>(null);
  const stage = picked ?? suggested;
  const [unitsText, setUnits] = useState("");
  const [capText, setCap] = useState("");
  const units = useDebouncedValue(positive(unitsText, true));
  const cap = positive(capText, false);
  const { resume } = repeatFor(study.stages, stage);
  // The protocol fixes the size of a confirmatory stage, and a stopped stage keeps its own.
  const sized = stage !== "confirm" && !resume;
  return (
    <Panel title="Run a stage" description="Stages run in this order. Each one opens the next.">
      <Segmented label="Stage" hideLabel value={stage} onChange={setPicked}
        options={STAGES.map((s) => ({ value: s, label: STAGE_LABEL[s] }))} />
      <p className="text-sm max-w-prose">{STAGE_JOB[stage]}</p>
      {(sized || stage !== "scripted") && (
        <div className="grid gap-3 sm:grid-cols-[14rem_14rem]">
          {sized && (
            <TextField label="Units per world" inputMode="numeric" value={unitsText} onChange={(e) => setUnits(e.target.value)}
              hint="Empty uses the protocol's number."
              error={unitsText.trim() && positive(unitsText, true) == null ? "Enter a whole number above 0." : undefined} />
          )}
          {stage !== "scripted" && (
            <TextField label="Spending cap, USD" inputMode="decimal" value={capText} onChange={(e) => setCap(e.target.value)}
              hint={study.cap_usd != null ? `Empty uses the protocol's cap. Study cap ${usd(study.cap_usd)}.` : "Empty uses the protocol's cap."}
              error={capText.trim() && cap == null ? "Enter an amount above 0." : undefined} />
          )}
        </div>
      )}
      <StartControl key={stage} study={study} stage={stage} units={sized ? units : null} cap={stage === "scripted" ? null : cap} />
    </Panel>
  );
}
