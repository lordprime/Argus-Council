import { FileText, ListChecks, ChartScatter, ScrollText, Square, TableProperties } from "lucide-react";
import type { ReactNode } from "react";
import { useParams } from "react-router";

import { Button, Page, PageHeader, Skeleton, StatusPill, type SectionLink } from "@/components/ui";
import { isLabOff } from "@/features/lab/enabled";
import { runningStage, shortHash, stageKey, stageTitle } from "@/features/lab/logic";
import { useStageProgress } from "@/features/lab/progress";
import { useCanWriteLab, useStopStage, useStudy } from "@/features/lab/queries";
import type { Study } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { toast } from "@/stores/toast";

import { LabNav } from "./LabNav";
import { Async, LabOff } from "./parts";

const tabs = (id: string): SectionLink[] => [
  { to: `/lab/studies/${id}/protocol`, label: "Protocol", icon: FileText },
  { to: `/lab/studies/${id}/trials`, label: "Trials", icon: TableProperties },
  { to: `/lab/studies/${id}/results`, label: "Results", icon: ListChecks },
  { to: `/lab/studies/${id}/correlations`, label: "Correlations", icon: ChartScatter },
  { to: `/lab/studies/${id}/evidence`, label: "Evidence", icon: ScrollText },
];

function StopButton({ study }: { study: Study }) {
  const stop = useStopStage(study.id);
  return (
    <Button icon={Square} loading={stop.isPending}
      onClick={() => stop.mutate(undefined, { onError: (e) => toast({ tone: "danger", title: "The stage did not stop", body: errorMessage(e) }) })}>
      Stop {stageTitle(runningStage(study)!).toLowerCase()} stage
    </Button>
  );
}

const protocolLine = ({ protocol: p }: Study) =>
  p.frozen_at ? `Protocol v${p.version}, frozen, hash ${shortHash(p.sha256)}` : `Protocol v${p.version}, draft`;

/** Page frame shared by a study's tabs: header with the stage and Stop, then the tabs. */
export function StudyPage({ children }: { children: (study: Study) => ReactNode }) {
  const { studyId = "" } = useParams();
  const q = useStudy(studyId);
  const study = q.data;
  const running = study && runningStage(study);
  const canWrite = useCanWriteLab();
  useStageProgress(studyId, running ? stageKey(running) : null);
  return (
    <Page>
      <PageHeader eyebrow="Lab study" title={study?.name ?? (q.error ? "Study" : <Skeleton className="h-7 w-56" />)}
        badge={running ? <StatusPill status="running" /> : study?.blocked ? <StatusPill status="blocked" /> : undefined}
        description={study && `${running ? `${stageTitle(running)} stage. ` : ""}${protocolLine(study)}`}
        actions={running && canWrite && <StopButton study={study} />} />
      <LabNav label="Study" links={tabs(studyId)} />
      <div className="flex flex-col gap-4 min-w-0">
        {isLabOff(q.error) && !study ? <LabOff /> : <Async q={q} what="the study">{children}</Async>}
      </div>
    </Page>
  );
}
