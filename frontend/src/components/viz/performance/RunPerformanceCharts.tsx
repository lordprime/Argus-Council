// The chart half of the Performance tab: one rate with intervals per seat, spend, speed, tools,
// cost against quality, and calibration. Each chart sits in a ChartCard so it has a table view.

import { useState } from "react";

import { BarChart, ChartCard, StackedColumns } from "@/components/insights/charts";
import { ForestPlot, ReliabilityDiagram, ScatterPlot } from "@/components/insights/statsCharts";
import { SelectField } from "@/components/ui";
import { finite, fmtNum, fmtUsd } from "@/features/insights/logic";
import { intervalText, numText, pctText, rateLabel, sortRateNames } from "@/features/performance/logic";
import type { SeatRecord } from "@/features/performance/queries";

import {
  costBars, EXTRA_COUNTS, forestRows, latencyBars, qualityPoints, seatName, statRateNames, TOKEN_KEYS, tokenColumns, TOOL_KEYS, toolColumns,
} from "./model";

const CALIBRATION_FIELDS: { key: "brier" | "log_loss" | "ece" | "auroc" | "overconfidence"; label: string }[] = [
  { key: "brier", label: "Brier" }, { key: "log_loss", label: "Log loss" }, { key: "ece", label: "ECE" },
  { key: "auroc", label: "AUROC" }, { key: "overconfidence", label: "Overconfidence" },
];

/** Every rate with k/n and its interval, then the counts the table leaves out. */
export function AllMetrics({ records }: { records: SeatRecord[] }) {
  const names = sortRateNames(statRateNames(records));
  const rows = records.flatMap((r) => names.flatMap((n) => {
    const s = r.stats?.rates?.[n];
    return s ? [{ r, n, s }] : [];
  }));
  return (
    <section aria-labelledby="perf-all" className="flex flex-col gap-3">
      <h3 id="perf-all" className="text-sm font-semibold">All metrics</h3>
      {rows.length === 0 ? <p className="text-xs text-fg-subtle">Intervals are not available for this run, so only the counts below are shown.</p> : (
        <div tabIndex={0} role="region" aria-label="Every rate with its interval" className="relative overflow-x-auto max-h-96 overflow-y-auto rounded-lg border border-border">
          <table className="w-full text-sm">
            <caption className="sr-only">Every rate for every seat, with the counts behind it and its Wilson 95% interval.</caption>
            <thead className="bg-surface-2 text-left text-xs text-fg-subtle">
              <tr>{["Seat", "Metric", "k / n", "Rate", "95% interval"].map((h) => <th key={h} scope="col" className="px-3 py-2 font-medium whitespace-nowrap">{h}</th>)}</tr>
            </thead>
            <tbody className="divide-y divide-border">
              {rows.map(({ r, n, s }) => (
                <tr key={`${r.member_id}-${n}`}>
                  <th scope="row" className="px-3 py-1.5 text-left font-medium max-w-48 truncate">{seatName(r)}</th>
                  <td className="px-3 py-1.5">{rateLabel(n)}</td>
                  <td className="px-3 py-1.5 tabular whitespace-nowrap">{finite(s.k) && finite(s.n) ? `${s.k}/${s.n}` : "—"}</td>
                  <td className="px-3 py-1.5 tabular">{pctText(s.rate)}</td>
                  <td className="px-3 py-1.5 tabular whitespace-nowrap">{intervalText(s.lo, s.hi) || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div tabIndex={0} role="region" aria-label="Other counts" className="relative overflow-x-auto rounded-lg border border-border">
        <table className="w-full text-sm">
          <caption className="sr-only">Counts per seat that are not part of a rate above.</caption>
          <thead className="bg-surface-2 text-left text-xs text-fg-subtle">
            <tr>
              <th scope="col" className="px-3 py-2 font-medium">Seat</th>
              {EXTRA_COUNTS.map((c) => <th key={c.key} scope="col" className="px-3 py-2 font-medium whitespace-nowrap">{c.label}</th>)}
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {records.map((r) => (
              <tr key={r.member_id}>
                <th scope="row" className="px-3 py-1.5 text-left font-medium max-w-48 truncate">{seatName(r)}</th>
                {EXTRA_COUNTS.map((c) => <td key={c.key} className="px-3 py-1.5 tabular">{finite(r.counts?.[c.key]) ? r.counts[c.key] : "—"}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function SeatCharts({ records }: { records: SeatRecord[] }) {
  const metrics = sortRateNames(statRateNames(records));
  const [picked, setPicked] = useState("");
  const metric = metrics.includes(picked) ? picked : metrics[0];
  const forest = metric ? forestRows(records, metric) : [];
  const tokens = tokenColumns(records);
  const tools = toolColumns(records);
  const cost = costBars(records);
  const latency = latencyBars(records);
  const quality = qualityPoints(records);
  const calibrated = records.filter((r) => (r.stats?.calibration?.n ?? 0) > 0);

  return (
    <div className="grid gap-4 lg:grid-cols-2">
      {metric && (
        <ChartCard className="lg:col-span-2" title="Rate by seat"
          summary="Each dot is a seat's rate and the whisker is its Wilson 95% interval. Faded rows rest on fewer than 10 trials."
          actions={<SelectField label="Metric" value={metric} onChange={(e) => setPicked(e.target.value)} className="w-56">
            {metrics.map((m) => <option key={m} value={m}>{rateLabel(m)}</option>)}
          </SelectField>}
          table={{
            columns: ["Seat", "Rate", "95% interval", "Trials"],
            rows: forest.map((f) => [f.label, pctText(f.value), intervalText(f.lo, f.hi) || "—", f.n ?? "—"]),
          }}>
          <ForestPlot rows={forest} label={`${rateLabel(metric)} per seat with 95% intervals`} />
        </ChartCard>
      )}

      <ChartCard title="Tokens per seat" summary="Input, output and reasoning tokens."
        table={{ columns: ["Seat", "In", "Out", "Reasoning"], rows: tokens.map((c) => [c.label, c.values.in ?? 0, c.values.out ?? 0, c.values.reasoning ?? 0]) }}>
        <StackedColumns columns={tokens} keys={TOKEN_KEYS} label="Tokens per seat by kind" format={fmtNum} />
      </ChartCard>

      <ChartCard title="Tool outcomes per seat" summary="Tool calls by how they ended."
        table={{ columns: ["Seat", ...TOOL_KEYS.map((k) => k.label)], rows: tools.map((c) => [c.label, ...TOOL_KEYS.map((k) => c.values[k.key] ?? 0)]) }}>
        <StackedColumns columns={tools} keys={TOOL_KEYS} label="Tool calls per seat by outcome" />
      </ChartCard>

      <ChartCard title="Cost per seat" summary="What each seat spent in this run."
        table={{ columns: ["Seat", "Cost"], rows: cost.map((d) => [d.label, d.display]) }}>
        <BarChart data={cost} label="Cost per seat" />
      </ChartCard>

      <ChartCard title="Latency per turn" summary="Model time per turn, per seat."
        table={{ columns: ["Seat", "Latency per turn"], rows: latency.map((d) => [d.label, d.display]) }}>
        <BarChart data={latency} label="Latency per turn per seat" />
      </ChartCard>

      <ChartCard className="lg:col-span-2" title="Cost against quality"
        summary={`Each dot is a seat: what it spent against ${rateLabel(quality.metric).toLowerCase()}.`}
        table={{ columns: ["Seat", "Cost", rateLabel(quality.metric)], rows: quality.points.map((p) => [p.label, fmtUsd(p.x), pctText(p.y)]) }}>
        <ScatterPlot points={quality.points} label={`Cost against ${rateLabel(quality.metric).toLowerCase()} per seat`}
          xLabel="Cost" yLabel={rateLabel(quality.metric)} formatX={fmtUsd} formatY={pctText} yDomain={[0, 1]} />
      </ChartCard>

      {calibrated.length > 0 && (
        <ChartCard className="lg:col-span-2" title="Calibration"
          summary="Stated confidence against how often claims held. Dots on the dashed diagonal are well calibrated."
          table={{
            columns: ["Seat", "Claims", ...CALIBRATION_FIELDS.map((f) => f.label)],
            rows: calibrated.map((r) => [seatName(r), r.stats?.calibration?.n ?? 0, ...CALIBRATION_FIELDS.map((f) => numText(r.stats?.calibration?.[f.key]))]),
          }}>
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {calibrated.map((r) => {
              const cal = r.stats!.calibration!;
              return (
                <section key={r.member_id} aria-label={`Calibration of ${seatName(r)}`} className="flex flex-col gap-2 min-w-0">
                  <h3 className="text-sm font-semibold truncate" title={seatName(r)}>{seatName(r)}</h3>
                  <ReliabilityDiagram bins={cal.bins ?? []} label={`Reliability diagram for ${seatName(r)}`} />
                  <dl className="grid grid-cols-2 gap-x-3 text-xs">
                    {CALIBRATION_FIELDS.map((f) => (
                      <div key={f.key} className="flex justify-between gap-2">
                        <dt className="text-fg-subtle">{f.label}</dt><dd className="tabular">{numText(cal[f.key])}</dd>
                      </div>
                    ))}
                  </dl>
                </section>
              );
            })}
          </div>
        </ChartCard>
      )}
    </div>
  );
}
