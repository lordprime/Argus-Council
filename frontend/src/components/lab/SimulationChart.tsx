// Rate against team size, one line per way of handling the tests. Agents double from tick to tick, so
// the axis is spaced by powers of two. Each line is named at its end, with its last value; line style
// and marker shape tell the lines apart without colour.

import type { PointerEvent } from "react";

import { color, Explorer, Tooltip, useExplorer, useWidth, type Tone } from "@/components/insights/charts";
import { finite } from "@/features/insights/logic";
import { percent } from "@/features/lab/logic";
import type { SimulationSeries } from "@/features/lab/types";

const LOOK: { tone: Tone; dash?: string; shape: "circle" | "square" | "diamond" }[] = [
  { tone: "accent", shape: "circle" },
  { tone: "neutral", shape: "square" },
  { tone: "neutral", dash: "5 4", shape: "diamond" },
];
/** The line the simulation is about gets the accent; a series keeps its look whatever else is shown. */
const ORDER = ["each_corrects", "lead_only", "lead_with_count"];
const lookOf = (s: SimulationSeries, i: number) => LOOK[Math.max(0, ORDER.includes(s.id) ? ORDER.indexOf(s.id) : i) % LOOK.length]!;

function Marker({ shape, x, y, tone }: { shape: (typeof LOOK)[number]["shape"]; x: number; y: number; tone: Tone }) {
  const style = { fill: color(tone), stroke: "rgb(var(--surface))" };
  if (shape === "circle") return <circle cx={x} cy={y} r={4.5} strokeWidth={2} style={style} />;
  const r = shape === "square" ? 4 : 4.5;
  return <rect x={x - r} y={y - r} width={r * 2} height={r * 2} strokeWidth={2} style={style} transform={shape === "diamond" ? `rotate(45 ${x} ${y})` : undefined} />;
}

/** Breaks a label into lines of about `max` characters. */
export function wrapLabel(text: string, max: number): string[] {
  const lines: string[] = [];
  for (const word of text.split(" ")) {
    const last = lines[lines.length - 1];
    if (last != null && last.length + word.length + 1 <= max) lines[lines.length - 1] = `${last} ${word}`;
    else lines.push(word);
  }
  return lines;
}

/** Pushes overlapping label blocks apart, keeping their order and staying inside [lo, hi]. */
export function spread(items: { y: number; h: number }[], lo: number, hi: number): number[] {
  const order = items.map((_, i) => i).sort((a, b) => items[a]!.y - items[b]!.y);
  const out = items.map((i) => i.y);
  let floor = lo;
  for (const i of order) {
    out[i] = Math.max(out[i]!, floor + items[i]!.h / 2);
    floor = out[i]! + items[i]!.h / 2;
  }
  let ceil = hi;
  for (const i of [...order].reverse()) {
    out[i] = Math.min(out[i]!, ceil - items[i]!.h / 2);
    ceil = out[i]! - items[i]!.h / 2;
  }
  return out;
}

export function SimulationChart({ series, tests, label }: { series: SimulationSeries[]; tests: number; label: string }) {
  const [ref, w] = useWidth<HTMLDivElement>();
  const agents = [...new Set(series.flatMap((s) => s.points.map((p) => p.agents)))].sort((a, b) => a - b);
  const ex = useExplorer(agents.length);
  const narrow = w < 480;
  const LINE = 15, T = 14, B = 40, L = 42;
  const R = narrow ? 96 : 184;
  const height = narrow ? 300 : 340;
  const lo = Math.log2(agents[0] ?? 1), hi = Math.log2(agents[agents.length - 1] ?? 2);
  const x = (a: number) => (hi > lo ? L + ((Math.log2(a) - lo) / (hi - lo)) * (w - L - R) : L + (w - L - R) / 2);
  const y = (v: number) => T + (1 - Math.min(1, Math.max(0, v))) * (height - T - B);
  const at = (s: SimulationSeries, a: number) => s.points.find((p) => p.agents === a);

  const ends = series.flatMap((s, i) => {
    const p = [...s.points].filter((q) => finite(q.rate)).sort((a, b) => b.agents - a.agents)[0];
    if (!p) return [];
    const lines = wrapLabel(s.label, narrow ? 13 : 22);
    return [{ s, look: lookOf(s, i), p, lines, h: (lines.length + 1) * LINE }];
  });
  const labelY = spread(ends.map((e) => ({ y: y(e.p.rate!), h: e.h + 4 })), 0, height - B + 22);

  // Ticks that would collide are left out; the axis keeps its first and last.
  const ticks: number[] = [];
  for (const a of agents) if (!ticks.length || x(a) - x(ticks[ticks.length - 1]!) > 22) ticks.push(a);

  const active = ex.i != null ? agents[ex.i] : undefined;
  const read = (a: number) => series.map((s) => {
    const p = at(s, a);
    const iv = p && finite(p.ci_low) && finite(p.ci_high) ? `, interval ${percent(p.ci_low)} to ${percent(p.ci_high)}` : "";
    return `${s.label} ${p && finite(p.rate) ? percent(p.rate) : "no value"}${iv}`;
  });
  const pick = (e: PointerEvent<HTMLDivElement>) => {
    const px = e.clientX - e.currentTarget.getBoundingClientRect().left;
    let best: number | null = null;
    agents.forEach((a, i) => { if (best == null || Math.abs(x(a) - px) < Math.abs(x(agents[best]!) - px)) best = i; });
    ex.setI(best);
  };
  return (
    <div ref={ref} className="relative w-full">
      <svg role="img" aria-label={label} width={w} height={height} className="block max-w-full">
        {[0, 0.25, 0.5, 0.75, 1].map((t) => (
          <g key={t}>
            <line x1={L} x2={w - R} y1={y(t)} y2={y(t)} style={{ stroke: "rgb(var(--border))" }} />
            <text x={L - 8} y={y(t)} textAnchor="end" dominantBaseline="central" className="text-2xs tabular" style={{ fill: "rgb(var(--text-subtle))" }}>{percent(t)}</text>
          </g>
        ))}
        {ticks.map((a) => (
          <g key={a}>
            <line x1={x(a)} x2={x(a)} y1={y(0)} y2={y(0) + 4} style={{ stroke: "rgb(var(--border-strong))" }} />
            <text x={x(a)} y={y(0) + 16} textAnchor="middle" className="text-2xs tabular" style={{ fill: "rgb(var(--text-subtle))" }}>{a}</text>
          </g>
        ))}
        <text x={(L + w - R) / 2} y={height - 5} textAnchor="middle" className="text-xs" style={{ fill: "rgb(var(--text-muted))" }}>
          {narrow ? `Agents sharing ${tests} tests` : `Agents sharing ${tests} tests (each step doubles)`}
        </text>
        {active != null && <line x1={x(active)} x2={x(active)} y1={T} y2={y(0)} style={{ stroke: "rgb(var(--border-strong))" }} />}
        {ends.map(({ s, look, p, lines, h }, i) => {
          const pts = s.points.filter((q) => finite(q.rate)).sort((a, b) => a.agents - b.agents);
          const top = labelY[i]! - h / 2 + LINE * 0.8;
          const lx = w - R + 14;
          return (
            <g key={s.id}>
              <polyline points={pts.map((q) => `${x(q.agents).toFixed(1)},${y(q.rate!).toFixed(1)}`).join(" ")} fill="none" strokeWidth={2} strokeLinejoin="round"
                strokeDasharray={look.dash} style={{ stroke: color(look.tone) }} />
              {pts.map((q) => finite(q.ci_low) && finite(q.ci_high) && Math.abs(y(q.ci_low) - y(q.ci_high)) > 12 && (
                <line key={`ci${q.agents}`} x1={x(q.agents)} x2={x(q.agents)} y1={y(q.ci_low)} y2={y(q.ci_high)} strokeWidth={1.5} style={{ stroke: color(look.tone) }} />
              ))}
              {pts.map((q) => <Marker key={q.agents} shape={look.shape} tone={look.tone} x={x(q.agents)} y={y(q.rate!)} />)}
              <line x1={x(p.agents) + 7} x2={lx - 3} y1={y(p.rate!)} y2={labelY[i]!} style={{ stroke: "rgb(var(--border-strong))" }} />
              {lines.map((l, li) => <text key={li} x={lx} y={top + li * LINE} className="text-xs" style={{ fill: "rgb(var(--text-muted))" }}>{l}</text>)}
              <text x={lx} y={top + lines.length * LINE} className="text-xs font-semibold tabular" style={{ fill: "rgb(var(--text))" }}>
                {narrow ? percent(p.rate) : `${percent(p.rate)} at ${p.agents} ${p.agents === 1 ? "agent" : "agents"}`}
              </text>
            </g>
          );
        })}
      </svg>
      <Explorer label={`${label} Explore team sizes`} n={agents.length} i={ex.i}
        valueText={active != null ? `${active} agents: ${read(active).join("; ")}` : "Use arrow keys to read each team size"}
        onKeyDown={ex.onKeyDown} onFocus={ex.onFocus} onBlur={ex.onBlur} onPointerMove={pick} onPointerLeave={() => ex.setI(null)} />
      {active != null && (
        <Tooltip x={x(active)} y={T + 90} width={w}>
          <p className="font-semibold tabular">{active} {active === 1 ? "agent" : "agents"}</p>
          {series.map((s) => <p key={s.id} className="flex justify-between gap-2"><span className="text-fg-muted">{s.label}</span><span className="tabular font-semibold">{percent(at(s, active)?.rate)}</span></p>)}
        </Tooltip>
      )}
    </div>
  );
}
