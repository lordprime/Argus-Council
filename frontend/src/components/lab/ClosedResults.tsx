// Results stay closed while a confirmatory stage runs. Opening them early needs a reason, which is recorded.

import { useState, type FormEvent } from "react";

import { Button, Callout, FormActions, TextArea } from "@/components/ui";
import { count } from "@/features/lab/logic";
import { useCanWriteLab, useUnblind } from "@/features/lab/queries";
import type { StageInfo, Study } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { toast } from "@/stores/toast";

import { Panel } from "./parts";
import { StageMonitor } from "./StageMonitor";

function OpenEarly({ study, stage }: { study: Study; stage: StageInfo }) {
  const unblind = useUnblind(study.id);
  const [asking, setAsking] = useState(false);
  const [reason, setReason] = useState("");
  const [tried, setTried] = useState(false);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setTried(true);
    if (reason.trim()) unblind.mutate({ stage: stage.stage, reason: reason.trim() }, { onSuccess: () => toast({ tone: "info", title: "Results opened early", body: "A deviation was recorded." }) });
  };
  if (!asking) return <div><Button onClick={() => setAsking(true)}>Open results early</Button></div>;
  return (
    <form onSubmit={submit} noValidate className="flex max-w-2xl flex-col gap-3">
      <TextArea label="Why do they need to open now" value={reason} onChange={(e) => setReason(e.target.value)} required
        hint="This is recorded as a dated deviation and prints in the evidence bundle." error={tried && !reason.trim() ? "Give the reason." : undefined} />
      {unblind.error && <Callout tone="danger" title="The results stayed closed">{errorMessage(unblind.error)}</Callout>}
      <FormActions cancel={{ label: "Keep closed", onClick: () => setAsking(false) }}>
        <Button type="submit" variant="danger" loading={unblind.isPending}>Open and record a deviation</Button>
      </FormActions>
    </form>
  );
}

/** What a tab with outcomes shows while a confirmatory stage runs: how far it is, and the way to open it early. */
export function Closed({ study, stage }: { study: Study; stage: StageInfo }) {
  const canWrite = useCanWriteLab();
  return (
    <>
      <StageMonitor stage={stage} />
      <Panel title="Results are closed until the stage is complete"
        description="Watching estimates while trials still arrive makes it tempting to stop at a lucky moment, which would spoil the test.">
        <p className="text-sm tabular">{stage.state === "running" ? `${count(stage.planned - stage.done - stage.void)} trials to go.` : `The stage is stopped with ${count(stage.planned - stage.done - stage.void)} trials left. Continue it from the Trials tab.`}</p>
        {canWrite && <OpenEarly study={study} stage={stage} />}
      </Panel>
    </>
  );
}
