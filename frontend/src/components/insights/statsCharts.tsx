// Statistics charts in the style of charts.tsx: a forest plot (estimate with its interval), a scatter
// plot, and a reliability diagram. Same accessibility pattern as the others: an <svg role="img">
// with a one-sentence aria-label, a keyboard-steppable explorer, and (via ChartCard) a table view.
// Every input is treated as untrusted: null, NaN, reversed intervals and out-of-range values are
// drawn as best they can be and never throw.

import type { CSSProperties, PointerEvent } from "react";

import { finite } from "@/features/insights/logic";

import { clip, color, Explorer, niceMax, Tooltip, useExplorer, useWidth, type Tone } from "./charts";

const MUTED_TEXT = { fill: "rgb(var(--text-subtle))" } as const;
const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));
export const pct = (v: number) => `${Math.round(v * 100)}%`;

// ---------------------------------------------------------------- Forest plot
export interface ForestRow {
  label: string;
  value: number | null;
  lo: number | null;
  hi: number | null;
  n?: number;
  /** Drawn faded: too little data to lean on. */
  muted?: boolean;
  /** Stands for all the others together: a bolder name and a diamond in place of the dot. */
  strong?: boolean;
  /** Extra words for the tooltip and screen readers, for example "too few". */
  note?: string;
}

/** The interval ordered low to high, or null when either end is missing. */
export function orderedInterval(lo: unknown, hi: unknown): [number, number] | null {
  return finite(lo) && finite(hi) ? [Math.min(lo, hi), Math.max(lo, hi)] : null;
}

export function ForestPlot({ rows, label, domain = [0, 1], reference, band, format = pct, tone = "accent", missing = "—" }: {
  rows: ForestRow[]; label: string; domain?: [number, number]; reference?: number; format?: (v: number) => string; tone?: Tone;
  /** What a row without an estimate shows. */
  missing?: string;
  /** Shades the plot between two values, for example the lowest and highest estimate of several rounds. */
  band?: [number, number] | null;
}) {
  const [ref, w] = useWidth<HTMLDivElement>();
  const ex = useExplorer(rows.length);
  const [d0, d1] = domain[1] > domain[0] ? domain : [domain[0], domain[0] + 1];
  const stacked = w < 440;
  const ROW = stacked ? 40 : 28, AXIS = 20, VALUE_W = 56;
  const labelW = stacked ? 0 : Math.min(170, Math.round(w * 0.3));
  const pl = labelW + 8, pr = Math.max(pl + 40, w - VALUE_W - 6);
  const x = (v: number) => pl + ((clamp(v, d0, d1) - d0) / (d1 - d0)) * (pr - pl);
  const H = rows.length * ROW + AXIS;
  const ticks = [d0, (d0 + d1) / 2, d1];
  const active = ex.i != null ? rows[ex.i] : undefined;
  const detail = (r: ForestRow) => {
    const iv = orderedInterval(r.lo, r.hi);
    return `${finite(r.value) ? format(r.value) : "no estimate"}${iv ? `, interval ${format(iv[0])} to ${format(iv[1])}` : ""}`
      + `${finite(r.n) ? `, n ${r.n}` : ""}${r.note ? `, ${r.note}` : ""}`;
  };
  const pick = (e: PointerEvent<HTMLDivElement>) => {
    const idx = Math.floor((e.clientY - e.currentTarget.getBoundingClientRect().top) / ROW);
    ex.setI(idx >= 0 && idx < rows.length ? idx : null);
  };
  return (
    <div ref={ref} className="relative w-full">
      <svg role="img" aria-label={label} width={w} height={H} className="block max-w-full">
        {band && <rect x={x(band[0])} width={Math.max(2, x(band[1]) - x(band[0]))} y={0} height={rows.length * ROW} style={{ fill: "rgb(var(--surface-3))" }} />}
        {ticks.map((t) => (
          <g key={t}>
            <line x1={x(t)} x2={x(t)} y1={0} y2={rows.length * ROW} style={{ stroke: "rgb(var(--border))" }} />
            {/* A long label on the first tick starts at the plot's edge instead of running off it. */}
            <text x={x(t) - format(t).length * 3 < 0 ? 0 : x(t)} y={rows.length * ROW + 13} textAnchor={x(t) - format(t).length * 3 < 0 ? "start" : "middle"}
              className="text-2xs tabular" style={MUTED_TEXT}>{format(t)}</text>
          </g>
        ))}
        {finite(reference) && reference >= d0 && reference <= d1 && (
          <line x1={x(reference)} x2={x(reference)} y1={0} y2={rows.length * ROW} strokeDasharray="4 3" style={{ stroke: "rgb(var(--border-strong))" }} />
        )}
        {rows.map((r, i) => {
          const y = i * ROW;
          const cy = stacked ? y + 28 : y + ROW / 2;
          const iv = orderedInterval(r.lo, r.hi);
          const op = (ex.i == null || ex.i === i ? 1 : 0.5) * (r.muted ? 0.45 : 1);
          return (
            <g key={`${r.label}-${i}`} opacity={op}>
              <text x={0} y={stacked ? y + 9 : cy} dominantBaseline="central" className={r.strong ? "text-xs font-semibold" : "text-xs"} style={{ fill: r.strong ? "rgb(var(--text))" : "rgb(var(--text-muted))" }}>
                {clip(r.label, Math.floor((stacked ? w : labelW) / 6.6))}
              </text>
              {iv && (
                <g style={{ stroke: color(tone) }} strokeWidth={2}>
                  <line x1={x(iv[0])} x2={x(iv[1])} y1={cy} y2={cy} />
                  <line x1={x(iv[0])} x2={x(iv[0])} y1={cy - 4} y2={cy + 4} />
                  <line x1={x(iv[1])} x2={x(iv[1])} y1={cy - 4} y2={cy + 4} />
                </g>
              )}
              {finite(r.value) && r.strong && <rect x={x(r.value) - 4.5} y={cy - 4.5} width={9} height={9} transform={`rotate(45 ${x(r.value)} ${cy})`} strokeWidth={2} style={{ fill: color(tone), stroke: "rgb(var(--surface))" }} />}
              {finite(r.value) && !r.strong && <circle cx={x(r.value)} cy={cy} r={4.5} strokeWidth={2} style={{ fill: color(tone), stroke: "rgb(var(--surface))" }} />}
              <text x={w - 2} y={cy} textAnchor="end" dominantBaseline="central" className="text-xs font-semibold tabular" style={{ fill: "rgb(var(--text))" }}>
                {finite(r.value) ? format(r.value) : missing}
              </text>
            </g>
          );
        })}
      </svg>
      <Explorer label={`${label} — explore rows`} n={rows.length} i={ex.i}
        valueText={active ? `${active.label}: ${detail(active)}` : "Use arrow keys to read each row"}
        onKeyDown={ex.onKeyDown} onFocus={ex.onFocus} onBlur={ex.onBlur} onPointerMove={pick} onPointerLeave={() => ex.setI(null)} />
      {active && ex.i != null && (
        <Tooltip x={finite(active.value) ? x(active.value) : pl} y={ex.i * ROW} width={w}>
          <p className="font-semibold break-all">{active.label}</p>
          <p className="tabular">{detail(active)}</p>
        </Tooltip>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- Scatter plot
export type MarkerShape = "circle" | "square" | "triangle";
export interface ScatterPoint {
  label: string;
  x: number;
  y: number;
  /** Scales the dot (for example a bin's sample size). */
  size?: number;
  /** A group's own colour and shape, in place of the plot's tone. */
  look?: { fill: string; shape: MarkerShape };
}

/** One dot, in a shape that tells its group apart without colour. */
export function Marker({ shape, x, y, r, style, strokeWidth }: { shape: MarkerShape; x: number; y: number; r: number; style: CSSProperties; strokeWidth: number }) {
  if (shape === "square") return <rect x={x - r * 0.9} y={y - r * 0.9} width={r * 1.8} height={r * 1.8} strokeWidth={strokeWidth} style={style} />;
  if (shape === "triangle") return <path d={`M${x} ${y - r * 1.15}L${x + r * 1.1} ${y + r * 0.85}L${x - r * 1.1} ${y + r * 0.85}Z`} strokeWidth={strokeWidth} style={style} />;
  return <circle cx={x} cy={y} r={r} strokeWidth={strokeWidth} style={style} />;
}

export function ScatterPlot({ points, label, xLabel, yLabel, formatX = String, formatY = String, xDomain, yDomain, xTicks, yTicks, diagonal = false, height = 260, tone = "accent", radius: base = 5 }: {
  points: ScatterPoint[]; label: string; xLabel: string; yLabel: string;
  formatX?: (v: number) => string; formatY?: (v: number) => string;
  xDomain?: [number, number]; yDomain?: [number, number];
  /** Where the axis is labelled; its ends and middle otherwise. */
  xTicks?: number[]; yTicks?: number[];
  /** Draw y = x (the line a perfectly calibrated forecaster sits on). */
  diagonal?: boolean; height?: number; tone?: Tone;
  /** Of a dot without a size. Smaller where there are many. */
  radius?: number;
}) {
  const [ref, w] = useWidth<HTMLDivElement>();
  const pts = points.filter((p) => finite(p.x) && finite(p.y));
  const ex = useExplorer(pts.length);
  const L = 48, R = 14, T = 10, B = 38;
  const dx = xDomain ?? [0, niceMax(Math.max(0, ...pts.map((p) => p.x)))];
  const dy = yDomain ?? [0, niceMax(Math.max(0, ...pts.map((p) => p.y)))];
  const x = (v: number) => L + ((clamp(v, dx[0], dx[1]) - dx[0]) / (dx[1] - dx[0] || 1)) * (w - L - R);
  const y = (v: number) => T + (1 - (clamp(v, dy[0], dy[1]) - dy[0]) / (dy[1] - dy[0] || 1)) * (height - T - B);
  const maxSize = Math.max(0, ...pts.map((p) => (finite(p.size) ? p.size : 0)));
  const radius = (p: ScatterPoint) => (finite(p.size) && maxSize > 0 ? 4 + 7 * Math.sqrt(Math.max(0, p.size) / maxSize) : base);
  const mid = (d: [number, number]) => (d[0] + d[1]) / 2;
  const active = ex.i != null ? pts[ex.i] : undefined;
  const pick = (e: PointerEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left, py = e.clientY - r.top;
    let best = -1, bestD = 28 * 28;
    pts.forEach((p, i) => {
      const d = (x(p.x) - px) ** 2 + (y(p.y) - py) ** 2;
      if (d < bestD) { best = i; bestD = d; }
    });
    ex.setI(best >= 0 ? best : null);
  };
  const lo = Math.max(dx[0], dy[0]), hi = Math.min(dx[1], dy[1]);
  return (
    <div ref={ref} className="relative w-full">
      <svg role="img" aria-label={label} width={w} height={height} className="block max-w-full">
        {(yTicks ?? [dy[0], mid(dy), dy[1]]).map((t) => (
          <g key={`y${t}`}>
            <line x1={L} x2={w - R} y1={y(t)} y2={y(t)} style={{ stroke: "rgb(var(--border))" }} />
            <text x={L - 6} y={y(t)} textAnchor="end" dominantBaseline="central" className="text-2xs tabular" style={MUTED_TEXT}>{formatY(t)}</text>
          </g>
        ))}
        {(xTicks ?? [dx[0], mid(dx), dx[1]]).map((t) => (
          <text key={`x${t}`} x={x(t)} y={height - 20} textAnchor="middle" className="text-2xs tabular" style={MUTED_TEXT}>{formatX(t)}</text>
        ))}
        <text x={(L + w - R) / 2} y={height - 5} textAnchor="middle" className="text-xs" style={{ fill: "rgb(var(--text-muted))" }}>{xLabel}</text>
        <text transform={`translate(11 ${(T + height - B) / 2}) rotate(-90)`} textAnchor="middle" className="text-xs" style={{ fill: "rgb(var(--text-muted))" }}>{yLabel}</text>
        {diagonal && hi > lo && (
          <line x1={x(lo)} y1={y(lo)} x2={x(hi)} y2={y(hi)} strokeDasharray="4 3" style={{ stroke: "rgb(var(--border-strong))" }} />
        )}
        {!pts.length && <text x={(L + w - R) / 2} y={(T + height - B) / 2} textAnchor="middle" className="text-xs" style={MUTED_TEXT}>No points to plot</text>}
        {pts.map((p, i) => p.look ? (
          // A ring in the surface's colour keeps dots that overlap apart.
          <Marker key={`${p.label}-${i}`} shape={p.look.shape} x={x(p.x)} y={y(p.y)} r={radius(p)} strokeWidth={1} style={{ fill: p.look.fill, stroke: "rgb(var(--surface))" }} />
        ) : (
          <circle key={`${p.label}-${i}`} cx={x(p.x)} cy={y(p.y)} r={radius(p)} strokeWidth={2}
            style={{ fill: color(tone, ex.i == null || ex.i === i ? 0.85 : 0.35), stroke: color(tone) }} />
        ))}
        {active?.look && <circle cx={x(active.x)} cy={y(active.y)} r={radius(active) + 3} fill="none" strokeWidth={2} style={{ stroke: "rgb(var(--text))" }} />}
      </svg>
      <Explorer label={`${label} — explore points`} n={pts.length} i={ex.i}
        valueText={active ? `${active.label}: ${xLabel} ${formatX(active.x)}, ${yLabel} ${formatY(active.y)}` : "Use arrow keys to read each point"}
        onKeyDown={ex.onKeyDown} onFocus={ex.onFocus} onBlur={ex.onBlur} onPointerMove={pick} onPointerLeave={() => ex.setI(null)} />
      {active && ex.i != null && (
        <Tooltip x={x(active.x)} y={y(active.y) - radius(active)} width={w}>
          <p className="font-semibold break-all">{active.label}</p>
          <p className="tabular text-fg-muted">{xLabel} {formatX(active.x)}</p>
          <p className="tabular text-fg-muted">{yLabel} {formatY(active.y)}</p>
        </Tooltip>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- Reliability diagram
export interface CalibrationBin { lo: number | null; hi: number | null; n: number; mean_p: number | null; mean_y: number | null }

/** Stated confidence against how often the claim held. Dots on the dashed diagonal are well calibrated; bigger dots hold more claims. */
export function ReliabilityDiagram({ bins, label, height = 240 }: { bins: CalibrationBin[]; label: string; height?: number }) {
  const points = bins.flatMap((b, i) => finite(b.mean_p) && finite(b.mean_y) && finite(b.n) && b.n > 0
    ? [{
      label: finite(b.lo) && finite(b.hi) ? `Bin ${pct(b.lo)}–${pct(b.hi)} (${b.n} claims)` : `Bin ${i + 1} (${b.n} claims)`,
      x: b.mean_p, y: b.mean_y, size: b.n,
    }] : []);
  return (
    <ScatterPlot points={points} label={label} xLabel="Stated confidence" yLabel="Share upheld" formatX={pct} formatY={pct}
      xDomain={[0, 1]} yDomain={[0, 1]} diagonal height={height} />
  );
}
