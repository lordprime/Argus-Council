// Which trials of a stage exist, run and finished: one row per condition, one column per unit. It
// shows completeness and gaps only. Nothing in it says how a trial turned out, on purpose.
//
// Keyboard: one cell is in the tab order; arrow keys, Home and End move, Ctrl+Home and Ctrl+End go to
// the corners, Enter opens the trial. On a phone the same trials are a list per condition.

import { ChevronRight } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";

import { Button, SelectField } from "@/components/ui";
import { plural, STATE_WORD, unitLabel } from "@/features/lab/logic";
import type { Matrix, MatrixCell, TrialState } from "@/features/lab/types";
import { cn } from "@/lib/cn";
import { BREAKPOINT, useMediaQuery } from "@/lib/useMediaQuery";

const STRIPES = "repeating-linear-gradient(135deg, rgb(var(--text-muted)) 0 1.5px, transparent 1.5px 5px)";
const CELL: Record<TrialState, { className: string; style?: CSSProperties }> = {
  done: { className: "bg-accent border-accent" },
  leased: { className: "bg-surface border-2 border-accent" },
  pending: { className: "bg-surface-3 border-transparent" },
  void: { className: "bg-surface border-border-strong", style: { backgroundImage: STRIPES } },
};
const STATES: TrialState[] = ["done", "leased", "pending", "void"];
/** Columns shown at once; a larger stage is paged so the page stays quick. */
const PAGE = 120;

export function StateSwatch({ state }: { state: TrialState }) {
  return <span aria-hidden className={cn("inline-block h-3 w-3.5 shrink-0 rounded-sm border", CELL[state].className)} style={CELL[state].style} />;
}

export function MatrixLegend() {
  return (
    <ul aria-label="Legend" className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-fg-muted">
      {STATES.map((s) => <li key={s} className="inline-flex items-center gap-1.5"><StateSwatch state={s} />{STATE_WORD[s]}</li>)}
    </ul>
  );
}

const tally = (cells: (MatrixCell | undefined)[]) =>
  STATES.map((s) => ({ state: s, n: cells.filter((c) => (c?.state ?? "pending") === s).length })).filter((t) => t.n > 0);
const cellName = (arm: string, unit: string, c: MatrixCell | undefined) =>
  `Condition ${arm}, ${unitLabel(unit)}, ${c ? STATE_WORD[c.state] : "not planned"}`;

interface Props { matrix: Matrix; label: string; onOpen: (trialId: string) => void }

export function TrialMatrix({ matrix, label, onOpen }: Props) {
  const wide = useMediaQuery(BREAKPOINT.md);
  const repeats = useMemo(() => [...new Set(matrix.cells.map((c) => c.replicate))].sort((a, b) => a - b), [matrix.cells]);
  const [repeat, setRepeat] = useState(0);
  const [page, setPage] = useState(0);
  const byKey = useMemo(() => new Map(matrix.cells.filter((c) => c.replicate === repeat).map((c) => [`${c.arm}|${c.unit}`, c])), [matrix.cells, repeat]);
  const pages = Math.max(1, Math.ceil(matrix.units.length / PAGE));
  const at = Math.min(page, pages - 1);
  const units = matrix.units.slice(at * PAGE, (at + 1) * PAGE);
  const cell = (arm: string, unit: string) => byKey.get(`${arm}|${unit}`);
  return (
    <div className="flex flex-col gap-3 min-w-0">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <MatrixLegend />
        <div className="flex flex-wrap items-end gap-3">
          {repeats.length > 1 && (
            <SelectField label="Repeat of the same trial" value={String(repeat)} className="w-48" onChange={(e) => setRepeat(Number(e.target.value))}>
              {repeats.map((r) => <option key={r} value={r}>{r === 0 ? "First run" : `Repeat ${r}`}</option>)}
            </SelectField>
          )}
          {pages > 1 && (
            <div className="flex items-center gap-2 text-xs text-fg-muted">
              <Button size="sm" disabled={at === 0} onClick={() => setPage(at - 1)}>Previous</Button>
              <span className="tabular" aria-live="polite">Units {at * PAGE + 1} to {at * PAGE + units.length} of {matrix.units.length}</span>
              <Button size="sm" disabled={at === pages - 1} onClick={() => setPage(at + 1)}>Next</Button>
            </div>
          )}
        </div>
      </div>
      {wide ? <Grid matrix={matrix} units={units} cell={cell} label={label} onOpen={onOpen} />
        : <ConditionList matrix={matrix} units={units} cell={cell} label={label} onOpen={onOpen} />}
    </div>
  );
}

type ViewProps = Props & { units: string[]; cell: (arm: string, unit: string) => MatrixCell | undefined };

function Grid({ matrix, units, cell, label, onOpen }: ViewProps) {
  const [pos, setPos] = useState({ r: 0, c: 0 });
  const grid = useRef<HTMLDivElement>(null);
  const moved = useRef(false);
  const rows = matrix.arms.length, cols = units.length;
  const cur = { r: Math.min(pos.r, rows - 1), c: Math.min(pos.c, cols - 1) };
  useEffect(() => {
    if (!moved.current) return;
    moved.current = false;
    grid.current?.querySelector<HTMLElement>("[data-current='true']")?.focus();
  }, [cur.r, cur.c]);
  const go = (r: number, c: number) => {
    const next = { r: Math.min(rows - 1, Math.max(0, r)), c: Math.min(cols - 1, Math.max(0, c)) };
    if (next.r === cur.r && next.c === cur.c) return;
    moved.current = true;
    setPos(next);
  };
  const onKeyDown = (e: KeyboardEvent) => {
    const { r, c } = cur;
    if (e.key === "ArrowRight") go(r, c + 1);
    else if (e.key === "ArrowLeft") go(r, c - 1);
    else if (e.key === "ArrowDown") go(r + 1, c);
    else if (e.key === "ArrowUp") go(r - 1, c);
    else if (e.key === "Home") go(e.ctrlKey ? 0 : r, 0);
    else if (e.key === "End") go(e.ctrlKey ? rows - 1 : r, cols - 1);
    else return;
    e.preventDefault();
  };
  return (
    <div className="flex flex-col gap-2 min-w-0">
      <div className="overflow-x-auto p-1 -m-1">
        <div ref={grid} role="grid" tabIndex={-1} aria-label={label} aria-rowcount={rows} aria-colcount={cols + 1} onKeyDown={onKeyDown}
          className="flex w-max min-w-full flex-col gap-1 outline-hidden">
          {matrix.arms.map((arm, r) => (
            <div key={arm.id} role="row" aria-rowindex={r + 1} className="flex items-center gap-3">
              <span role="rowheader" title={arm.label} className="sticky left-0 z-sticky flex h-6 w-32 lg:w-44 shrink-0 items-center gap-2 bg-surface pr-2 text-sm">
                <span className="min-w-3.5 font-semibold">{arm.id}</span>
                {arm.label !== arm.id && <span className="truncate text-xs text-fg-muted">{arm.label}</span>}
              </span>
              <div role="presentation" className={cn("grid flex-1", cols > 60 ? "gap-px" : "gap-0.5")} style={{ gridTemplateColumns: `repeat(${cols}, minmax(7px, 1fr))`, maxWidth: cols * 26 }}>
                {units.map((unit, c) => {
                  const t = cell(arm.id, unit);
                  const current = r === cur.r && c === cur.c;
                  const look = CELL[t?.state ?? "pending"];
                  return (
                    <span key={unit} role="gridcell" aria-colindex={c + 2} className="flex">
                      <button type="button" data-current={current} tabIndex={current ? 0 : -1} disabled={!t && !current} aria-disabled={!t || undefined}
                        aria-label={cellName(arm.id, unit, t)} title={cellName(arm.id, unit, t)}
                        onFocus={() => { if (!current) setPos({ r, c }); }} onClick={() => t && onOpen(t.id)}
                        className={cn("h-5 w-full rounded-sm border focus-visible:relative focus-visible:z-sticky focus-visible:shadow-[0_0_0_2px_rgb(var(--surface))]! focus-visible:outline-fg! focus-visible:outline-offset-2!", t ? look.className : "border-transparent bg-transparent")}
                        style={t ? look.style : undefined} />
                    </span>
                  );
                })}
              </div>
            </div>
          ))}
        </div>
      </div>
      <p className="text-xs text-fg-subtle">One column per unit. Arrow keys move between trials and Enter opens one.</p>
    </div>
  );
}

function ConditionList({ matrix, units, cell, label, onOpen }: ViewProps) {
  return (
    <ul aria-label={label} className="divide-y divide-border border-y border-border">
      {matrix.arms.map((arm) => {
        const cells = units.map((u) => cell(arm.id, u));
        const counts = tally(cells);
        return (
          <li key={arm.id}>
            <details className="group">
              <summary className="flex min-h-11 cursor-pointer flex-col gap-1.5 py-2.5">
                <span className="flex items-center justify-between gap-2 text-sm">
                  <span><span className="font-semibold">{arm.id}</span>{arm.label !== arm.id && <span className="text-fg-muted"> {arm.label}</span>}</span>
                  <ChevronRight className="size-4 shrink-0 text-fg-subtle transition-transform group-open:rotate-90" aria-hidden />
                </span>
                <span className="flex h-2 w-full gap-0.5 overflow-hidden" aria-hidden>
                  {counts.map((t) => <span key={t.state} className={cn("rounded-sm border", CELL[t.state].className)} style={{ ...CELL[t.state].style, flexGrow: t.n }} />)}
                </span>
                <span className="flex flex-wrap gap-x-3 text-xs text-fg-muted tabular">
                  {counts.map((t) => <span key={t.state}>{t.n} {STATE_WORD[t.state]}</span>)}
                </span>
              </summary>
              <ul className="pb-2">
                {units.map((u, i) => {
                  const t = cells[i];
                  return t && (
                    <li key={u}>
                      <button type="button" onClick={() => onOpen(t.id)} aria-label={cellName(arm.id, u, t)}
                        className="flex min-h-11 w-full items-center gap-2 rounded-md px-2 text-left text-sm hover:bg-surface-2">
                        <StateSwatch state={t.state} /><span className="font-mono text-xs">{unitLabel(u)}</span>
                        <span className="ml-auto text-xs text-fg-muted">{STATE_WORD[t.state]}</span>
                      </button>
                    </li>
                  );
                })}
              </ul>
              <p className="sr-only">{plural(cells.length, "trial")}</p>
            </details>
          </li>
        );
      })}
    </ul>
  );
}
