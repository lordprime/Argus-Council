// What kind of data a number comes from. The server sets the class from the provider in use; the
// interface repeats it wherever a number is shown, tabulated or exported.

import { ClipboardCheck, Cpu, FlaskConical, Repeat2, type LucideIcon } from "lucide-react";

import { Badge } from "@/components/ui";
import { DATA_CLASS } from "@/features/lab/logic";
import type { DataClass } from "@/features/lab/types";

const LOOK: Record<DataClass, { tone: "info" | "neutral" | "accent"; icon: LucideIcon }> = {
  scripted: { tone: "info", icon: Cpu },
  pilot: { tone: "neutral", icon: FlaskConical },
  confirmatory: { tone: "accent", icon: ClipboardCheck },
  replication: { tone: "accent", icon: Repeat2 },
};

export function DataClassBadge({ value, className }: { value: DataClass; className?: string }) {
  const { tone, icon: Icon } = LOOK[value];
  return (
    <span title={DATA_CLASS[value].gloss} data-testid="data-class" className={className}>
      <Badge tone={tone}><Icon className="size-3" aria-hidden />{DATA_CLASS[value].label} data</Badge>
    </span>
  );
}
