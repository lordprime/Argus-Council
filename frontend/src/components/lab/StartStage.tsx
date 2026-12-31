// Pick a stage, see what it runs and what it is likely to cost, then start it. The estimate is on the
// button. When something stands in the way, the reason takes the button's place.

import { Play } from "lucide-react";
import { useState } from "react";

import { Button, Callout, ErrorState, Segmented, Skeleton, TextField } from "@/components/ui";
import { useDebouncedValue } from "@/components/ui/patterns";
import { finite } from "@/features/insights/logic";
import { count, MAX_ROUNDS, nextStage, plural, refusalReasons, repeatFor, seriesOf, STAGE_JOB, STAGE_LABEL, STAGE_NOUN, STAGES, startLabel } from "@/features/lab/logic";
import { useGate, useStartStage } from "@/features/lab/queries";
import type { Series, StageName, Study } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { usd } from "@/lib/format";
import { toast } from "@/stores/toast";

import { GateList } from "./GateList";
import { Panel } from "./parts";
import { EstimateNote, newKey } from "./startParts";
import { RoundsControl } from "./StartRounds";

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

export function StartStage({ study, series = [] }: { study: Study; series?: Series[] }) {
  const suggested = nextStage(study.stages);
  const [picked, setPicked] = useState<StageName | null>(null);
  const stage = picked ?? suggested;
  const [unitsText, setUnits] = useState("");
  const [capText, setCap] = useState("");
  const [roundsText, setRounds] = useState("1");
  const [roundCapText, setRoundCap] = useState("");
  const units = useDebouncedValue(positive(unitsText, true));
  const cap = positive(capText, false);
  const roundCap = positive(roundCapText, false);
  const { resume, repeat } = repeatFor(study.stages, stage);
  // The protocol fixes the size of a confirmatory stage, and a stopped stage keeps its own.
  const sized = stage !== "confirm" && !resume;
  const typed = positive(roundsText, true);
  const badRounds = typed == null || typed > MAX_ROUNDS;
  const rounds = resume ? 1 : typed ?? 1;
  const many = rounds > 1;
  const paid = stage !== "scripted";
  // A stopped round of a series goes on there: started from here, the rounds after it would not run.
  const owner = resume ? seriesOf(series, stage, repeat) : undefined;
  return (
    <Panel title="Run a stage" description="Stages run in this order. Each one opens the next.">
      <Segmented label="Stage" hideLabel value={stage} onChange={setPicked}
        options={STAGES.map((s) => ({ value: s, label: STAGE_LABEL[s] }))} />
      <p className="text-sm max-w-prose">{STAGE_JOB[stage]}</p>
      {owner ? <p className="text-sm">This stage is part of {plural(owner.rounds, "round")} started together. Continue it under Rounds, so that the ones after it run as well.</p> : (
        <>
          <div className="grid gap-3 sm:grid-cols-[repeat(auto-fill,14rem)]">
            {!resume && (
              <TextField label="Rounds" inputMode="numeric" value={roundsText} onChange={(e) => setRounds(e.target.value)}
                hint="How many times the whole design runs." error={badRounds ? `Enter a whole number from 1 to ${MAX_ROUNDS}.` : undefined} />
            )}
            {sized && (
              <TextField label="Units per world" inputMode="numeric" value={unitsText} onChange={(e) => setUnits(e.target.value)}
                hint={many ? "In each round. Empty uses the protocol's number." : "Empty uses the protocol's number."}
                error={unitsText.trim() && positive(unitsText, true) == null ? "Enter a whole number above 0." : undefined} />
            )}
            {paid && (
              <TextField label={many ? "All rounds together, USD" : "Spending cap, USD"} inputMode="decimal" value={capText} onChange={(e) => setCap(e.target.value)}
                hint={study.cap_usd != null ? `Empty uses the protocol's cap. Study cap ${usd(study.cap_usd)}.` : "Empty uses the protocol's cap."}
                error={capText.trim() && cap == null ? "Enter an amount above 0." : undefined} />
            )}
            {paid && many && (
              <TextField label="Each round, USD (optional)" inputMode="decimal" value={roundCapText} onChange={(e) => setRoundCap(e.target.value)}
                hint="Empty uses the protocol's cap for a stage." error={roundCapText.trim() && roundCap == null ? "Enter an amount above 0." : undefined} />
            )}
          </div>
          {badRounds && !resume ? null : many
            ? <RoundsControl key={stage} study={study} stage={stage} rounds={rounds} units={sized ? units : null} cap={paid ? cap : null} roundCap={paid ? roundCap : null} />
            : <StartControl key={stage} study={study} stage={stage} units={sized ? units : null} cap={paid ? cap : null} />}
        </>
      )}
    </Panel>
  );
}
