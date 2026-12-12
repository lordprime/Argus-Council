// Run Performance: the per-seat records the backend stores once a run finishes, plus who won the
// challenges between seats. Scores only exist for finished runs; a finished run with none can compute them.

import { Gauge, RefreshCw } from "lucide-react";

import { Badge, Button, Card, EmptyState, ErrorState, Skeleton } from "@/components/ui";
import { useRecomputePerformance, useRunPerformance } from "@/features/performance/queries";
import { cn } from "@/lib/cn";
import { errorMessage } from "@/lib/api";
import { isTerminal, type RunState } from "@/stores/run";
import { toast } from "@/stores/toast";

import { VizPane } from "../VizToolbar";
import { buildOutcomeGrid, cellFor, COLUMNS, type CellTone } from "./model";

const TONE_CLASS: Record<CellTone, string> = {
  success: "text-success", warning: "text-warning", danger: "text-danger", neutral: "",
};

export default function RunPerformance({ run }: { run: RunState }) {
  const finished = isTerminal(run.status);
  const q = useRunPerformance(run.runId, finished);
  const recompute = useRecomputePerformance(run.runId);
  const compute = () =>
    recompute.mutate(undefined, { onError: (e) => toast({ tone: "danger", title: "Could not compute scores", body: errorMessage(e) }) });

  if (!finished) {
    return <VizPane labelledBy="perf-title"><h2 id="perf-title" className="sr-only">Performance</h2>
      <EmptyState icon={Gauge} title="Scores appear when the run finishes." /></VizPane>;
  }
  if (q.isLoading) return <VizPane labelledBy="perf-title"><h2 id="perf-title" className="sr-only">Performance</h2><Skeleton className="h-64" /></VizPane>;
  if (q.error || !q.data) {
    return <VizPane labelledBy="perf-title"><h2 id="perf-title" className="sr-only">Performance</h2>
      <ErrorState error={q.error} onRetry={() => void q.refetch()} /></VizPane>;
  }

  const { records, outcomes, metrics_version: version } = q.data;
  if (!records.length) {
    return (
      <VizPane labelledBy="perf-title"><h2 id="perf-title" className="sr-only">Performance</h2>
        <EmptyState icon={Gauge} title="No scores yet" body="This run finished without stored performance records."
          action={<Button variant="primary" loading={recompute.isPending} onClick={compute}>Compute scores</Button>} />
      </VizPane>
    );
  }
  const grid = buildOutcomeGrid(records, outcomes);

  return (
    <VizPane labelledBy="perf-title">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="perf-title" className="text-base font-semibold">Performance</h2>
        <Badge>Metrics v{version}</Badge>
        <Button size="sm" className="ml-auto" icon={RefreshCw} loading={recompute.isPending} onClick={compute}>Recompute</Button>
      </div>

      <Card as="div" className="overflow-hidden">
        <div tabIndex={0} role="region" aria-label="Seat performance" className="relative overflow-x-auto">
          <table className="w-full text-sm">
            <caption className="sr-only">Performance of each seat in this run. Rates show the share and the counts behind it.</caption>
            <thead className="bg-surface-2 text-left text-xs text-fg-subtle">
              <tr>
                {["Seat", "Role", "Model"].map((h) => <th key={h} scope="col" className="px-3 py-2 font-medium whitespace-nowrap">{h}</th>)}
                {COLUMNS.map((c) => <th key={c.key} scope="col" className="px-3 py-2 font-medium whitespace-nowrap">{c.label}</th>)}
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {records.map((r) => (
                <tr key={r.member_id} className="hover:bg-surface-2">
                  <th scope="row" className="px-3 py-2 text-left font-medium max-w-48 truncate" title={r.member_name}>{r.member_name || r.member_id}</th>
                  <td className="px-3 py-2 text-xs whitespace-nowrap">{r.role}</td>
                  <td className="px-3 py-2 font-mono text-xs max-w-48 truncate" title={`${r.provider}/${r.model}`}>{r.model}</td>
                  {COLUMNS.map((c) => {
                    const cell = cellFor(r, c);
                    return <td key={c.key} title={cell.title} className={cn("px-3 py-2 tabular whitespace-nowrap", TONE_CLASS[cell.tone])}>{cell.text}</td>;
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      {grid.members.length > 0 && (
        <section aria-labelledby="perf-outcomes" className="flex flex-col gap-2">
          <h3 id="perf-outcomes" className="text-sm font-semibold">Challenge outcomes</h3>
          <Card as="div" className="overflow-hidden">
            <div tabIndex={0} role="region" aria-label="Challenge outcomes" className="relative overflow-x-auto">
              <table className="w-full text-sm">
                <caption className="sr-only">Challenges won and lost. Each row is the challenger and each column the seat it challenged.</caption>
                <thead className="bg-surface-2 text-xs text-fg-subtle">
                  <tr>
                    <th scope="col" className="px-3 py-2 text-left font-medium">Challenger \ Target</th>
                    {grid.members.map((m) => <th key={m.id} scope="col" className="px-3 py-2 font-medium max-w-32 truncate" title={m.name}>{m.name}</th>)}
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {grid.members.map((a) => (
                    <tr key={a.id}>
                      <th scope="row" className="px-3 py-2 text-left font-medium max-w-48 truncate" title={a.name}>{a.name}</th>
                      {grid.members.map((b) => {
                        const c = grid.cells.get(`${a.id}|${b.id}`);
                        return (
                          <td key={b.id} className="px-3 py-2 text-center tabular whitespace-nowrap">
                            {c ? <span aria-label={`${a.name} won ${c.won}, lost ${c.lost} against ${b.name}`}>
                              <span className="text-success">{c.won}W</span> / <span className="text-danger">{c.lost}L</span>
                            </span> : <span className="text-fg-subtle">—</span>}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
        </section>
      )}
    </VizPane>
  );
}
