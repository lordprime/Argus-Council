import { Activity, Database, ShieldCheck, FlaskConical } from "lucide-react";
import type { ReactNode } from "react";

import { Page, PageHeader, type SectionLink } from "@/components/ui";
import { isLabOff, useLabStatus } from "@/features/lab/enabled";

import { LabNav } from "./LabNav";
import { LabOff } from "./parts";

const TABS: SectionLink[] = [
  { to: "/lab", label: "Studies", icon: FlaskConical },
  { to: "/lab/simulations", label: "Simulations", icon: Activity },
  { to: "/lab/benchmarks", label: "Benchmarks", icon: Database },
  { to: "/lab/checks", label: "Checks", icon: ShieldCheck },
];

/** Page frame for the Lab, in the shared section order: eyebrow, h1, section tabs, content. */
export function LabPage({ title, description, badge, actions, children }: {
  title: string; description: ReactNode; badge?: ReactNode; actions?: ReactNode; children: ReactNode;
}) {
  const status = useLabStatus();
  const off = isLabOff(status.error) || status.data?.enabled === false;
  return (
    <Page>
      <PageHeader eyebrow="Lab" title={title} badge={badge} description={description} actions={off ? undefined : actions} />
      <LabNav label="Lab" links={TABS} />
      <div className="flex flex-col gap-4 min-w-0">{off ? <LabOff /> : children}</div>
    </Page>
  );
}
