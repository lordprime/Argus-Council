// Every pair of measures as one cell: its colour is the direction and strength, its number says it again,
// and a star with an outline marks a corrected p under 5%. The picture is an SVG so that it can be saved;
// a grid of buttons lies on top of it for the pointer, the keyboard and screen readers.

import { useId, useRef, useState, type KeyboardEvent } from "react";

import { clip, Tooltip, useWidth } from "@/components/insights/charts";
import { finite } from "@/features/insights/logic";
import { corr, correlationGrid, corrInterval, count, isMarked, METHOD_LABEL, pValue } from "@/features/lab/logic";
import type { CorrelationRow } from "@/features/lab/types";
import { cn } from "@/lib/cn";

const fillOf = (v: number) => `rgb(var(--corr-${v < 0 ? "neg" : "pos"}) / ${(0.08 + 0.92 * Math.min(1, Math.abs(v))).toFixed(2)})`;
const SUBTLE = { fill: "rgb(var(--text-subtle))" } as const;

/** All that a cell shows by colour and mark, in words. */
export function cellText(r: CorrelationRow | undefined): string {
  if (!r) return "not computed";
  if (r.refused) return `refused: ${r.refused}`;
  if (!finite(r.estimate)) return "no value";
  const iv = corrInterval(r);
  return `${corr(r.estimate)}, ${METHOD_LABEL[r.method].split(",")[0]}${iv === "-" ? "" : `, interval ${iv}`}${finite(r.p_adjusted) ? `, corrected p ${pValue(r.p_adjusted)}` : ""}, ${count(r.n)} units${isMarked(r) ? ", marked" : ""}`;
}

export function CorrelationMatrix({ rows, label, picked, onPick }: { rows: CorrelationRow[]; label: string; picked: [string, string] | null; onPick: (x: string, y: string) => void }) {
  const [ref, w] = useWidth<HTMLDivElement>();
  const uid = useId().replace(/[^\w-]/g, "");
  const { names, at } = correlationGrid(rows);
  const n = names.length;
  const longest = Math.max(4, ...names.map((m) => m.label.length + 3));
  const labelW = Math.min(longest * 6.3 + 8, Math.max(104, Math.round(w * 0.32)));
  const cell = Math.min(60, Math.max(38, Math.floor((w - labelW) / Math.max(1, n - 1))));
  const TOP = 2, LEGEND = 74;
  const gridW = labelW + (n - 1) * cell;
  const W = Math.max(gridW, 300);
  const H = TOP + n * cell + LEGEND;
  // One tab stop: the cell last used, or the first one.
  const [spot, setSpot] = useState<[number, number]>([1, 0]);
  const [over, setOver] = useState<[number, number] | null>(null);
  const buttons = useRef(new Map<string, HTMLButtonElement>());
  const [row, col] = [Math.min(spot[0], n - 1), Math.min(spot[1], Math.min(spot[0], n - 1) - 1)];
  const move = (e: KeyboardEvent, i: number, j: number) => {
    const to: Record<string, [number, number]> = {
      ArrowRight: [i, Math.min(i - 1, j + 1)], ArrowLeft: [i, Math.max(0, j - 1)], ArrowDown: [Math.min(n - 1, i + 1), j], ArrowUp: [Math.max(j + 1, i - 1), j],
      Home: e.ctrlKey ? [1, 0] : [i, 0], End: e.ctrlKey ? [n - 1, n - 2] : [i, i - 1],
    };
    const next = to[e.key];
    if (e.key === "Escape") setOver(null);
    if (!next) return;
    e.preventDefault();
    setSpot(next);
    buttons.current.get(next.join("."))?.focus();
  };
  const x = (j: number) => labelW + j * cell, y = (i: number) => TOP + i * cell;
  const hatch = `hatch-${uid}`, scale = `scale-${uid}`;
  const ly = TOP + n * cell + 18;
  const tip = over && { r: at(names[over[0]]!.name, names[over[1]]!.name), a: names[over[0]]!.label, b: names[over[1]]!.label };
  const isPicked = (i: number, j: number) => picked != null && [names[i]!.name, names[j]!.name].sort().join("|") === [...picked].sort().join("|");
  return (
    <div ref={ref} className="relative w-full min-w-0">
      <div className="overflow-x-auto pb-1" onScroll={() => setOver(null)}>
        <div className="relative" style={{ width: W, height: H }}>
          <svg role="img" aria-label={label} width={W} height={H} className="block">
            <defs>
              <pattern id={hatch} patternUnits="userSpaceOnUse" width="6" height="6" patternTransform="rotate(45)">
                <rect width="6" height="6" style={{ fill: "rgb(var(--surface))" }} />
                <line x1="0" y1="0" x2="0" y2="6" strokeWidth="2.5" style={{ stroke: "rgb(var(--border-strong))" }} />
              </pattern>
              <linearGradient id={scale} x1="0" x2="1" y1="0" y2="0">
                {[-1, -0.5, -0.001, 0.001, 0.5, 1].map((v) => <stop key={v} offset={`${((v + 1) / 2) * 100}%`} style={{ stopColor: fillOf(v) }} />)}
              </linearGradient>
            </defs>
            {names.slice(0, n - 1).map((m, j) => (
              // The half above the diagonal is empty, so a column's name has room to its right.
              <text key={m.name} x={x(j) + 3} y={y(j + 1) - 6} className="text-2xs tabular" style={SUBTLE}>{clip(`${j + 1} ${m.label}`, Math.max(2, Math.floor((W - x(j) - 3) / 6)))}</text>
            ))}
            {names.map((m, i) => (
              <g key={m.name}>
                <text x={0} y={y(i) + cell / 2} dominantBaseline="central" className="text-xs" style={{ fill: "rgb(var(--text-muted))" }}>
                  {clip(`${i + 1} ${m.label}`, Math.floor((labelW - 6) / 6.3))}
                </text>
                {names.slice(0, i).map((o, j) => {
                  const r = at(m.name, o.name);
                  const has = r && !r.refused && finite(r.estimate);
                  return (
                    <g key={o.name}>
                      <rect x={x(j) + 1} y={y(i) + 1} width={cell - 2} height={cell - 2} rx={3} strokeWidth={1}
                        style={{ fill: has ? fillOf(r.estimate!) : r ? `url(#${hatch})` : "none", stroke: "rgb(var(--border))" }} />
                      {has && isMarked(r) && <rect x={x(j) + 2.5} y={y(i) + 2.5} width={cell - 5} height={cell - 5} rx={2} fill="none" strokeWidth={1.5} style={{ stroke: "rgb(var(--text))" }} />}
                      {has && (
                        <text x={x(j) + cell / 2} y={y(i) + cell / 2} textAnchor="middle" dominantBaseline="central" className={cn("tabular", cell < 46 ? "text-2xs" : "text-xs", isMarked(r) && "font-semibold")}
                          style={{ fill: "rgb(var(--text))" }}>{corr(r.estimate)}{isMarked(r) ? "*" : ""}</text>
                      )}
                      {isPicked(i, j) && <rect data-page-only x={x(j) - 1} y={y(i) - 1} width={cell + 2} height={cell + 2} rx={4} fill="none" strokeWidth={2.5} style={{ stroke: "rgb(var(--accent))" }} />}
                    </g>
                  );
                })}
              </g>
            ))}
            <rect x={0} y={ly} width={140} height={10} rx={2} strokeWidth={1} style={{ fill: `url(#${scale})`, stroke: "rgb(var(--border))" }} />
            {[-1, 0, 1].map((v) => <text key={v} x={((v + 1) / 2) * 140} y={ly + 23} textAnchor={v < 0 ? "start" : v > 0 ? "end" : "middle"} className="text-2xs tabular" style={SUBTLE}>{v}</text>)}
            <rect x={160} y={ly} width={14} height={10} rx={2} strokeWidth={1.5} style={{ fill: "none", stroke: "rgb(var(--text))" }} />
            <text x={180} y={ly + 9} className="text-2xs" style={SUBTLE}>* corrected p &lt; 0.05</text>
            <rect x={160} y={ly + 18} width={14} height={10} rx={2} strokeWidth={1} style={{ fill: `url(#${hatch})`, stroke: "rgb(var(--border))" }} />
            <text x={180} y={ly + 27} className="text-2xs" style={SUBTLE}>refused, see why</text>
            <text x={0} y={ly + 46} className="text-2xs" style={SUBTLE}>The number before a name is its row and its column.</text>
          </svg>
          <div role="grid" aria-label={`${label} Arrow keys move, Enter shows the pair as dots.`} className="absolute inset-0">
            {names.map((m, i) => (
              <div role="row" key={m.name}>
                <span role="rowheader" className="sr-only">{m.label}</span>
                {names.slice(0, i).map((o, j) => (
                  <span role="gridcell" key={o.name} className="absolute" style={{ left: x(j), top: y(i), width: cell, height: cell }}>
                    <button type="button" ref={(el) => { if (el) buttons.current.set(`${i}.${j}`, el); else buttons.current.delete(`${i}.${j}`); }}
                      tabIndex={i === row && j === col ? 0 : -1} aria-pressed={isPicked(i, j)}
                      aria-label={`${m.label} with ${o.label}: ${cellText(at(m.name, o.name))}`}
                      onKeyDown={(e) => move(e, i, j)} onFocus={() => { setSpot([i, j]); setOver([i, j]); }} onBlur={() => setOver(null)}
                      onPointerEnter={() => setOver([i, j])} onPointerLeave={() => setOver(null)} onClick={() => onPick(o.name, m.name)}
                      className="size-full rounded-sm focus-visible:outline-solid focus-visible:outline-2 focus-visible:outline-offset-1" />
                  </span>
                ))}
              </div>
            ))}
          </div>
          {tip && over && (
            <Tooltip x={x(over[1]) + cell / 2} y={y(over[0])} width={W}>
              <p className="font-semibold wrap-break-word">{tip.a} with {tip.b}</p>
              <p className="tabular">{cellText(tip.r)}</p>
            </Tooltip>
          )}
        </div>
      </div>
    </div>
  );
}
