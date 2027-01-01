// Several rounds with one start: what they run, what all of them are likely to cost, and what they are
// good for. One round stays with StartControl.

import { Play } from "lucide-react";
import { useState } from "react";

import { Button, Callout, ErrorState, Skeleton } from "@/components/ui";
import { useDebouncedValue } from "@/components/ui/patterns";
import { finite } from "@/features/insights/logic";
import { confirmRoundsNote, count, plural, refusalReasons, ROUNDS_NOTE, roundsLabel, STAGE_NOUN } from "@/features/lab/logic";
import { useRoundsPreview, useStartRounds } from "@/features/lab/queries";
import type { RoundsRequest, StageName, Study } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { toast } from "@/stores/toast";

import { GateList } from "./GateList";
import { EstimateNote, newKey } from "./startParts";

export function RoundsControl({ study, stage, rounds, units, cap, roundCap }: {
  study: Study; stage: StageName; rounds: number; units: number | null; cap: number | null; roundCap: number | null;
}) {
  const request = (r: number, c: number | null, rc: number | null): RoundsRequest =>
    ({ stage, rounds: r, ...(units ? { units } : {}), ...(c != null ? { max_usd: c } : {}), ...(rc != null ? { round_usd: rc } : {}) });
  const settled = { rounds: useDebouncedValue(rounds), cap: useDebouncedValue(cap), roundCap: useDebouncedValue(roundCap) };
  const preview = useRoundsPreview(study.id, request(settled.rounds, settled.cap, settled.roundCap));
  const start = useStartRounds(study.id);
  const [key, setKey] = useState(newKey);
  if (preview.error && !preview.data) return <ErrorState error={preview.error} title="Could not check whether these rounds can start" onRetry={() => void preview.refetch()} />;
  if (!preview.data) return <div role="status" aria-label="Checking whether these rounds can start"><Skeleton className="h-9 w-64" /></div>;
  const p = preview.data;
  const body = request(rounds, cap, roundCap);
  // A refusal stands until the inputs it was given for change.
  const same = JSON.stringify({ ...start.variables, key: "" }) === JSON.stringify({ ...body, key: "" });
  const refused = same ? refusalReasons(start.error) : [];
  const reasons = refused.length ? refused : p.can_start ? [] : p.reasons.filter((r) => !(r.code === "cap_missing" && cap != null));
  const checking = preview.isPlaceholderData || settled.rounds !== rounds || settled.cap !== cap || settled.roundCap !== roundCap;
  const each = p.rounds[0]?.trials;
  const go = () => start.mutate({ ...body, key }, {
    onSuccess: () => { setKey(newKey()); toast({ tone: "success", title: `${plural(rounds, "round")} started`, body: "The first one runs now. The others follow by themselves." }); },
  });
  return (
    <div className="flex flex-col gap-2">
      <p className="max-w-prose text-sm text-fg-muted">
        <span className="font-medium text-fg tabular">{finite(p.trials_total) ? plural(p.trials_total, "trial") : `${count(p.trials_total)} trials`} in all</span>
        {finite(each) && p.rounds.every((r) => r.trials === each) && `, ${count(each)} in each round`}. <EstimateNote stage={stage} gate={p} limits="That is for all rounds together, and they stop before they pass the cap." />
      </p>
      {stage === "confirm" && <p className="max-w-prose text-sm">{confirmRoundsNote(rounds)}</p>}
      <p className="max-w-prose text-sm">{ROUNDS_NOTE}</p>
      {refused.length > 0 || (!p.can_start && (reasons.length > 0 || !p.reasons.length)) ? (
        <GateList title={`These rounds of the ${STAGE_NOUN[stage]} cannot start yet`} reasons={reasons} studyId={study.id} />
      ) : (
        <>
          {start.error && same && <Callout tone="danger" title="The rounds did not start">{errorMessage(start.error)}</Callout>}
          <div>
            <Button variant="primary" icon={Play} loading={start.isPending} disabled={checking} onClick={go} className="h-auto min-h-9 whitespace-normal! py-1.5 text-left">
              {roundsLabel(stage, rounds, p, cap)}
            </Button>
          </div>
        </>
      )}
    </div>
  );
}
