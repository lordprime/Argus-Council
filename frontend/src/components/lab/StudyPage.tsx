import { FileText, ListChecks, ScrollText, Square, TableProperties } from "lucide-react";
import type { ReactNode } from "react";
import { useLocation, useNavigate, useParams } from "react-router";

import { Button, Page, PageHeader, SectionNav, SelectField, Skeleton, StatusPill, type SectionLink } from "@/components/ui";
import { isLabOff } from "@/features/lab/enabled";
import { runningStage, shortHash, stageTitle } from "@/features/lab/logic";
import { useStageProgress } from "@/features/lab/progress";
import { useStopStage, useStudy } from "@/features/lab/queries";
import type { Study } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { BREAKPOINT, useMediaQuery } from "@/lib/useMediaQuery";
import { toast } from "@/stores/toast";

import { Async, LabOff } from "./parts";

const tabs = (id: string): SectionLink[] => [
  { to: `/lab/studies/${id}/protocol`, label: "Protocol", icon: FileText },
  { to: `/lab/studies/${id}/trials`, label: "Trials", icon: TableProperties },
  { to: `/lab/studies/${id}/results`, label: "Results", icon: ListChecks },
  { to: `/lab/studies/${id}/evidence`, label: "Evidence", icon: ScrollText },
];

/** Tabs, or a select on phones where four of them would scroll out of sight. */
function StudyNav({ id }: { id: string }) {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const wide = useMediaQuery(BREAKPOINT.sm);
  const links = tabs(id);
  if (wide) return <SectionNav label="Study" links={links} />;
  return (
    <nav aria-label="Study" className="mb-6">
      <SelectField label="Section" value={links.find((l) => l.to === pathname)?.to ?? links[0]!.to} onChange={(e) => void navigate(e.target.value)}>
        {links.map((l) => <option key={l.to} value={l.to}>{l.label}</option>)}
      </SelectField>
    </nav>
  );
}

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

/** Page frame shared by a study's four tabs: header with the stage and Stop, then the tabs. */
export function StudyPage({ children }: { children: (study: Study) => ReactNode }) {
  const { studyId = "" } = useParams();
  const q = useStudy(studyId);
  const study = q.data;
  const running = study && runningStage(study);
  useStageProgress(studyId, Boolean(running));
  return (
    <Page>
      <PageHeader eyebrow="Lab study" title={study?.name ?? (q.error ? "Study" : <Skeleton className="h-7 w-56" />)}
        badge={running ? <StatusPill status="running" /> : study?.blocked ? <StatusPill status="blocked" /> : undefined}
        description={study && `${running ? `${stageTitle(running)} stage. ` : ""}${protocolLine(study)}`}
        actions={running && <StopButton study={study} />} />
      <StudyNav id={studyId} />
      <div className="flex flex-col gap-4 min-w-0">
        {isLabOff(q.error) && !study ? <LabOff /> : <Async q={q} what="the study">{children}</Async>}
      </div>
    </Page>
  );
}
