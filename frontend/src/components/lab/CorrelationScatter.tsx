// The points behind one correlation. A number hides its shape; this shows it.

import { useState } from "react";

import { color, niceMax } from "@/components/insights/charts";
import { Marker, ScatterPlot, type MarkerShape, type ScatterPoint } from "@/components/insights/statsCharts";
import { SelectField } from "@/components/ui";
import { finite } from "@/features/insights/logic";
import { BASIS_NOUN, coarseStep, count, jitter, onlyZeroOne } from "@/features/lab/logic";
import { useCorrelationPoints, type StageAt } from "@/features/lab/queries";
import type { Basis, CorrelationPoints, DataClass, Measure, Study } from "@/features/lab/types";

import { LabChartCard } from "./LabChartCard";
import { Async } from "./parts";

const LOOKS: { fill: string; shape: MarkerShape }[] = [
  { fill: "rgb(var(--group-1))", shape: "circle" }, { fill: "rgb(var(--group-2))", shape: "square" }, { fill: "rgb(var(--group-3))", shape: "triangle" },
];
const OTHERS = { fill: color("neutral", 0.45), shape: "circle" as const };
const number = (v: number) => Number(v.toPrecision(3)).toLocaleString("en-US");
const short = (s: string) => (s.length > 44 ? `${s.slice(0, 43)}…` : s);

/** An axis for one measure. A yes or no measure gets room for its dots to spread, and names in place of numbers. */
function axis(values: number[], measure?: Measure) {
  const levels = measure?.levels, binary = onlyZeroOne(values) && measure?.kind !== "number"; // a count can be 0 or 1 by chance
  if (binary) {
    const [no = "no", yes = "yes"] = levels?.length === 2 ? levels : [];
    return { binary, step: 1, domain: [-0.35, 1.35] as [number, number], ticks: [0, 1], format: (v: number) => (v >= 0.5 ? yes : no) };
  }
  const lo = Math.min(0, ...values), hi = Math.max(0, ...values);
  const step = coarseStep(values) ?? 0;
  const domain: [number, number] = [lo < 0 ? -niceMax(-lo) : 0, hi > 0 ? niceMax(hi) : 1];
  const ticks = [domain[0], (domain[0] + domain[1]) / 2, domain[1]];
  if (step) { // room for the dots at the ends to spread
    domain[0] = Math.min(domain[0], lo - step * 0.2);
    domain[1] = Math.max(domain[1], hi + step * 0.2);
  }
  return { binary, step, domain, ticks, format: number };
}

function Plot({ data: d, study, dataClass, basis, measures, where }: { data: CorrelationPoints; study: Study; dataClass: DataClass; basis: Basis; measures: Measure[]; where: string }) {
  const [wanted, setWanted] = useState("");
  const raw = d.points.flatMap((p) => (finite(p.x) && finite(p.y) ? [{ label: p.label, x: p.x, y: p.y, group: p.group ?? "" }] : []));
  const groups = [...new Set(raw.map((p) => p.group))].filter(Boolean).sort();
  const many = groups.length > LOOKS.length; // more hues than this cannot be told apart, so one group stands out instead
  const chosen = many ? (groups.includes(wanted) ? wanted : groups[0]!) : "";
  const lookOf = (g: string) => (many ? (g === chosen ? LOOKS[0]! : OTHERS) : LOOKS[Math.max(0, groups.indexOf(g))]!);
  const about = (name: string) => measures.find((m) => m.name === name);
  const ax = axis(raw.map((p) => p.x), about(d.x)), ay = axis(raw.map((p) => p.y), about(d.y));
  const points: ScatterPoint[] = raw.map((p, i) => ({
    label: p.group ? `${p.label}, ${p.group}` : p.label, x: p.x + ax.step * jitter(i, 1), y: p.y + ay.step * jitter(i, 2), look: lookOf(p.group),
  }));
  if (many) points.sort((a, b) => Number(a.look === LOOKS[0]) - Number(b.look === LOOKS[0])); // the chosen group on top
  const legend = many ? [{ name: chosen, look: LOOKS[0]! }, { name: `the other ${groups.length - 1}`, look: OTHERS }] : groups.length > 1 ? groups.map((g) => ({ name: g, look: lookOf(g) })) : [];
  const spread = [ax.step && d.x_label, ay.step && d.y_label].filter(Boolean).join(" and ");
  const notes = `One dot is one ${BASIS_NOUN[basis]}.${d.shown < d.total ? ` Showing ${count(d.shown)} of ${count(d.total)}.` : ""}${spread ? ` ${spread} ${ax.step && ay.step ? "have" : "has"} only a few values, so the dots are moved a little at random to be seen.` : ""}`;
  const title = `${d.x_label} and ${d.y_label}`;
  return (
    <LabChartCard title={title} dataClass={dataClass} summary={notes}
      source={`Argus Lab, ${study.key}, ${where}. ${notes}${legend.length ? ` ${legend.map((l) => `${l.look === OTHERS ? "Grey" : l.look.shape.charAt(0).toUpperCase() + l.look.shape.slice(1)}: ${l.name}`).join(". ")}.` : ""}`}
      table={{ columns: [BASIS_NOUN[basis].charAt(0).toUpperCase() + BASIS_NOUN[basis].slice(1), d.x_label, d.y_label === d.x_label ? `${d.y_label} (up)` : d.y_label, "Group"], rows: raw.map((p) => [p.label, ax.format(p.x), ay.format(p.y), p.group || "-"]) }}>
      {many && (
        <SelectField label="Group to bring out" value={chosen} onChange={(e) => setWanted(e.target.value)} className="w-full sm:w-64">
          {groups.map((g) => <option key={g} value={g}>{g}</option>)}
        </SelectField>
      )}
      {legend.length > 0 && (
        <ul aria-label="Legend" className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-fg-muted">
          {legend.map((l) => (
            <li key={l.name} className="inline-flex items-center gap-1.5">
              <svg aria-hidden width="12" height="12"><Marker shape={l.look.shape} x={6} y={6} r={4.5} strokeWidth={0} style={{ fill: l.look.fill }} /></svg>{l.name}
            </li>
          ))}
        </ul>
      )}
      <ScatterPlot points={points} label={`${title}. ${notes}`} xLabel={short(d.x_label)} yLabel={short(d.y_label)} formatX={ax.format} formatY={ay.format}
        xDomain={ax.domain} yDomain={ay.domain} xTicks={ax.ticks} yTicks={ay.ticks} radius={points.length > 300 ? 3 : 4.5} height={300} />
    </LabChartCard>
  );
}

export interface Pick { x: string; y: string; points: Basis; split: { by: string; level: string } | null }

export function CorrelationScatter({ study, at, pick, dataClass, measures, where }: { study: Study; at: StageAt; pick: Pick; dataClass: DataClass; measures: Measure[]; where: string }) {
  const q = useCorrelationPoints(study.id, { ...at, x: pick.x, y: pick.y, points: pick.points, ...(pick.split ?? {}) });
  return <Async q={q} what="the points" lines={5}>{(d) => <Plot data={d} study={study} dataClass={dataClass} basis={pick.points} measures={measures} where={where} />}</Async>;
}
