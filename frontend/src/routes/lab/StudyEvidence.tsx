import { Download } from "lucide-react";
import { useState } from "react";

import { CheckTable } from "@/components/lab/CheckTable";
import { DataClassBadge } from "@/components/lab/DataClassBadge";
import { Async, Hash, Panel } from "@/components/lab/parts";
import { Anchors, Deviations } from "@/components/lab/records";
import { StudyPage } from "@/components/lab/StudyPage";
import { Button, ButtonLink, Callout, SelectField } from "@/components/ui";
import { latestStage, stageKey, stageTitle } from "@/features/lab/logic";
import { useChecks, useExportBundle, useProtocol } from "@/features/lab/queries";
import type { Study } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";

function ExportCard({ study }: { study: Study }) {
  const save = useExportBundle(study.id);
  const [picked, setPicked] = useState("");
  const stage = study.stages.find((s) => stageKey(s) === picked) ?? latestStage(study.stages);
  return (
    <Panel title="Evidence bundle"
      description="The protocol, every trial and score, prompts and outputs, checks and results, with a script that verifies the files using only Python.">
      {!stage ? <p className="text-sm text-fg-muted">There is nothing to export until a stage has run.</p> : (
        <div className="flex flex-wrap items-end gap-3">
          <SelectField label="Stage" value={stageKey(stage)} onChange={(e) => setPicked(e.target.value)} className="w-full sm:w-60">
            {study.stages.map((s) => <option key={stageKey(s)} value={stageKey(s)}>{stageTitle(s)}</option>)}
          </SelectField>
          <Button icon={Download} loading={save.isPending}
            onClick={() => save.mutate({ stage: stage.stage, repeat: stage.repeat, name: `${study.key}-${stage.stage}-r${stage.repeat}-${stage.data_class}.zip` })}>
            Export bundle
          </Button>
          <span className="inline-flex min-h-9 items-center"><DataClassBadge value={stage.data_class} /></span>
        </div>
      )}
      {stage && stage.state !== "complete" && <p className="text-xs text-fg-muted">This stage is not complete. The bundle says so and leaves the missing trials out.</p>}
      {save.error && <Callout tone="danger" title="The bundle was not exported">{errorMessage(save.error)}</Callout>}
    </Panel>
  );
}

function EvidenceTab({ study }: { study: Study }) {
  const protocol = useProtocol(study.id);
  const checks = useChecks(study.id);
  return (
    <>
      <ExportCard study={study} />
      <Async q={checks} what="the checks" lines={5}>
        {(c) => (
          <Panel title="Checks for this commit" description={<>They test the Lab, not the models. Code <Hash value={c.commit} n={12} />.</>}
            actions={<ButtonLink size="sm" to={`/lab/checks?study=${encodeURIComponent(study.id)}`}>Open checks</ButtonLink>}>
            <CheckTable checks={c.checks} compact />
          </Panel>
        )}
      </Async>
      <Async q={protocol} what="the anchors and deviations">
        {(p) => <><Anchors protocol={p} studyId={study.id} editable /><Deviations protocol={p} studyId={study.id} /></>}
      </Async>
    </>
  );
}

export default function StudyEvidence() {
  return <StudyPage>{(study) => <EvidenceTab study={study} />}</StudyPage>;
}
