// Run Performance: per-seat records plus who won the challenges between seats. A live run shows
// provisional records the backend derives from its events so far; a finished run shows the stored
// ones, and one with none can compute them.

import { Download, Gauge, RefreshCw } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";

import { HeatGrid } from "@/components/insights/charts";
import { Badge, Button, Callout, Card, EmptyState, ErrorState, Skeleton, Toggle } from "@/components/ui";
import { downloadText } from "@/features/insights/logic";
import { seatsCsv } from "@/features/performance/logic";
import { useRecomputePerformance, useRunPerformance } from "@/features/performance/queries";
import { cn } from "@/lib/cn";
import { errorMessage } from "@/lib/api";
import { isTerminal, type RunState } from "@/stores/run";
import { toast } from "@/stores/toast";

import { VizPane } from "../VizToolbar";
import { buildOutcomeGrid, cellFor, COLUMNS, hasSmallSample, type CellTone } from "./model";
import { AllMetrics, SeatCharts } from "./RunPerformanceCharts";

const TONE_CLASS: Record<CellTone, string> = {
  success: "text-success", warning: "text-warning", danger: "text-danger", neutral: "",
};

export default function RunPerformance({ run }: { run: RunState }) {
  const live = !isTerminal(run.status);
  const [allMetrics, setAllMetrics] = useState(false);
  const q = useRunPerformance(run.runId, live);
  const recompute = useRecomputePerformance(run.runId);
  const compute = () =>
    recompute.mutate(undefined, { onError: (e) => toast({ tone: "danger", title: "Could not compute scores", body: errorMessage(e) }) });

  if (q.isLoading && !q.data) return <VizPane labelledBy="perf-title"><h2 id="perf-title" className="sr-only">Performance</h2><Skeleton className="h-64" /></VizPane>;
  if (!q.data) {
    return <VizPane labelledBy="perf-title"><h2 id="perf-title" className="sr-only">Performance</h2>
      <ErrorState error={q.error} onRetry={() => void q.refetch()} /></VizPane>;
  }

  const { records, outcomes, metrics_version: version } = q.data;
  if (!records.length) {
    if (live) {
      return <VizPane labelledBy="perf-title"><h2 id="perf-title" className="sr-only">Performance</h2>
        <EmptyState icon={Gauge} title="No seat activity yet" body="Scores appear here as seats work." /></VizPane>;
    }
    return (
      <VizPane labelledBy="perf-title"><h2 id="perf-title" className="sr-only">Performance</h2>
        <EmptyState icon={Gauge} title="No scores yet" body="This run finished without stored performance records."
          action={<Button variant="primary" loading={recompute.isPending} onClick={compute}>Compute scores</Button>} />
      </VizPane>
    );
  }
  const grid = buildOutcomeGrid(records, outcomes);
  const wins = grid.members.map((a) => grid.members.map((b) => grid.cells.get(`${a.id}|${b.id}`)?.won ?? 0));

  return (
    <VizPane labelledBy="perf-title">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="perf-title" className="text-base font-semibold">Performance</h2>
        <Badge>Metrics v{version}</Badge>
        {live && <Badge tone="info"><span title="Rates change as claims are settled and votes come in.">Live · provisional</span></Badge>}
        {q.error && <span role="status" className="text-xs text-warning">Could not refresh; showing the last scores.</span>}
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <Toggle label="All metrics" checked={allMetrics} onChange={setAllMetrics} />
          <Button size="sm" icon={Download} onClick={() => downloadText(`argus-performance-${run.runId}.csv`, seatsCsv(records), "text/csv")}>Download CSV</Button>
          <Button size="sm" icon={Download} onClick={() => downloadText(`argus-performance-${run.runId}.json`, JSON.stringify(q.data, null, 2), "application/json")}>Download JSON</Button>
          {!live && <Button size="sm" icon={RefreshCw} loading={recompute.isPending} onClick={compute}>Recompute</Button>}
        </div>
      </div>

      {hasSmallSample(records) && (
        <Callout tone="warning" title="Small sample"
          action={<Link to="/insights/performance" className="self-center text-sm font-medium text-accent hover:underline whitespace-nowrap pr-1">Open Insights → Performance</Link>}>
          Single-run numbers are descriptive; use Insights → Performance for estimates across runs.
        </Callout>
      )}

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

      {allMetrics && <AllMetrics records={records} />}

      <SeatCharts records={records} />

      {grid.members.length > 0 && (
        <section aria-labelledby="perf-outcomes" className="flex flex-col gap-2">
          <h3 id="perf-outcomes" className="text-sm font-semibold">Challenge outcomes</h3>
          <Card className="p-4">
            <HeatGrid rows={grid.members.map((m) => m.name)} cols={grid.members.map((m) => m.name)} values={wins}
              label="Challenges won by each challenger (row) against each target (column)" tone="accent" />
          </Card>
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
