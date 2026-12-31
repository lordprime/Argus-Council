import { Badge, Button, StatusPill } from "@/components/ui";
import { asText, isRecord } from "@/features/lab/logic";
import type { Check } from "@/features/lab/types";
import { relTime } from "@/lib/format";

import { DataTable, Facts, Hash, type Column } from "./parts";

function Evidence({ value }: { value: unknown }) {
  if (value == null || (isRecord(value) && !Object.keys(value).length)) return null;
  return (
    <details className="mt-1 text-xs">
      <summary className="inline-flex min-h-6 cursor-pointer items-center text-accent">Evidence</summary>
      {isRecord(value) ? <Facts className="max-w-prose" items={Object.entries(value).map(([k, v]) => ({ label: k.replace(/_/g, " "), value: <span className="font-mono text-xs break-all">{asText(v)}</span> }))} />
        : <p className="font-mono wrap-break-word">{asText(value)}</p>}
    </details>
  );
}

function Finding({ c, evidence = true }: { c: Check; evidence?: boolean }) {
  return (
    <div>
      <span className="wrap-break-word">{c.summary || <span className="text-fg-muted">Nothing recorded on this commit.</span>}</span>
      {c.ran_at && <span className="block text-xs text-fg-subtle">{relTime(c.ran_at)}{c.commit && <> on <Hash value={c.commit} n={8} /></>}</span>}
      {evidence && <Evidence value={c.evidence} />}
    </div>
  );
}

/** Checks C1 to C13. `highlight` marks the one a blocked stage linked to. */
export function CheckTable({ checks, highlight, onRun, running = [], compact }: {
  checks: Check[]; highlight?: string; onRun?: (id: string) => void; running?: string[]; compact?: boolean;
}) {
  const columns: Column<Check>[] = [
    {
      head: "Check", cell: (c) => (
        <div>
          <span className="inline-flex flex-wrap items-center gap-2"><span className="font-mono text-xs text-fg-subtle">{c.id}</span><span className="font-medium">{c.name}</span>{highlight === c.id && <Badge tone="accent">linked here</Badge>}</span>
          {!compact && <p className="mt-0.5 max-w-prose text-xs text-fg-muted">{c.passes_when}</p>}
          {!compact && <div className="mt-2 md:hidden"><Finding c={c} /></div>}
        </div>
      ),
    },
    { head: "Status", cell: (c) => running.includes(c.id) ? <StatusPill status="running" /> : <StatusPill status={c.status} /> },
    {
      head: "What it found", wide: true, className: "min-w-48", cell: (c) => <Finding c={c} evidence={!compact} />,
    },
  ];
  if (onRun) {
    columns.push({
      head: "Run", align: "right", wide: true,
      cell: (c) => <Button size="sm" disabled={running.includes(c.id)} aria-label={`Run check ${c.id}, ${c.name}`} onClick={() => onRun(c.id)}>Run</Button>,
    });
  }
  return (
    <DataTable caption="Instrument checks" rows={checks} rowKey={(c) => c.id} columns={columns}
      rowProps={(c) => ({ id: compact ? undefined : c.id, className: highlight === c.id ? "bg-accent-subtle scroll-mt-16" : "scroll-mt-16" })} />
  );
}
