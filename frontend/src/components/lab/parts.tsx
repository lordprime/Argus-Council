// Small shared parts of the Lab pages.

import { ChevronRight, FlaskConicalOff } from "lucide-react";
import type { ReactNode } from "react";

import { Card, CardTitle, EmptyState, ErrorState, Skeleton } from "@/components/ui";
import { NONE } from "@/features/lab/logic";
import { cn } from "@/lib/cn";

type QueryLike<T> = { data?: T; error: unknown; refetch: () => unknown };

/** Skeleton while loading, an error with retry when there is nothing to show, otherwise the content. */
export function Async<T>({ q, children, lines = 3, what }: { q: QueryLike<T>; children: (data: T) => ReactNode; lines?: number; what: string }) {
  if (q.data !== undefined) return <>{children(q.data)}</>;
  if (q.error) return <Card><ErrorState error={q.error} title={`Could not load ${what}`} onRetry={() => void q.refetch()} /></Card>;
  return (
    <Card as="div" className="p-4 space-y-3">
      <span className="sr-only" role="status">Loading {what}</span>
      {Array.from({ length: lines }, (_, i) => <Skeleton key={i} className={i ? "h-8" : "h-5 w-48"} />)}
    </Card>
  );
}

export const LabOff = () => (
  <Card as="div">
    <EmptyState icon={FlaskConicalOff} title="The Lab is not switched on"
      body="It has to be installed on the server and turned on in Settings, under Features. If you followed a link to a study, it may also have been removed or belong to someone else." />
  </Card>
);

/** A value, or the mark for one that does not exist yet with words for screen readers. */
export function Val({ children, none = "no value yet" }: { children: string; none?: string }) {
  if (children !== NONE) return <>{children}</>;
  return <><span aria-hidden className="text-fg-subtle">{NONE}</span><span className="sr-only">{none}</span></>;
}

/** A headline number in a card. The Lab's counts and costs all use this one size. */
export function StatCard({ title, hint, children }: { title: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <Card as="article" aria-label={title} className="flex min-w-0 flex-col gap-1.5 p-4">
      <h2 className="text-sm font-medium text-fg-muted">{title}</h2>
      <div className="flex flex-col gap-1.5 min-w-0">{children}</div>
      {hint && <p className="text-xs text-fg-subtle">{hint}</p>}
    </Card>
  );
}

/** A titled card with an optional description and actions, as on the Insights pages. */
export function Panel({ title, description, actions, children, className, id }: {
  title: string; description?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; id?: string;
}) {
  return (
    <Card id={id} className={cn("flex min-w-0 flex-col gap-3 p-4", className)} aria-label={title}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1 basis-60">
          <CardTitle as="h2">{title}</CardTitle>
          {description && <div className="text-xs text-fg-subtle max-w-prose">{description}</div>}
        </div>
        {actions && <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">{actions}</div>}
      </div>
      {children}
    </Card>
  );
}

/** The line that opens a `<details className="group">`: an arrow says that it opens. */
export function Disclose({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <summary className={cn("flex w-fit min-h-6 cursor-pointer items-center gap-1", className)}>
      <ChevronRight className="size-3.5 shrink-0 text-fg-subtle transition-transform group-open:rotate-90" aria-hidden />{children}
    </summary>
  );
}

/** Label and value pairs, one per row, with hairlines between them. */
export function Facts({ items, className }: { items: { label: string; value: ReactNode }[]; className?: string }) {
  return (
    <dl className={cn("divide-y divide-border text-sm", className)}>
      {items.map((i) => (
        <div key={i.label} className="grid gap-x-4 py-2 sm:grid-cols-[11rem_1fr]">
          <dt className="text-fg-muted">{i.label}</dt>
          <dd className="min-w-0 wrap-break-word">{i.value}</dd>
        </div>
      ))}
    </dl>
  );
}

export interface Column<T> {
  head: string;
  cell: (row: T) => ReactNode;
  align?: "right";
  /** Drop the column on phones, where its value moves under the first cell or is not needed. */
  wide?: boolean;
  className?: string;
}

/** The app's table look. The first column is the row header. */
export function DataTable<T>({ caption, columns, rows, rowKey, rowProps }: {
  caption: string; columns: Column<T>[]; rows: T[]; rowKey: (row: T) => string; rowProps?: (row: T) => { id?: string; className?: string };
}) {
  return (
    <div tabIndex={0} role="region" aria-label={`${caption} table`} className="relative overflow-x-auto">
      <table className="w-full text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead className="bg-surface-2 text-left text-xs text-fg-subtle">
          <tr>
            {columns.map((c) => (
              <th key={c.head} scope="col" className={cn("px-3 py-2 font-medium whitespace-nowrap", c.align && "text-right", c.wide && "hidden md:table-cell")}>{c.head}</th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {rows.map((r) => {
            const p = rowProps?.(r);
            return (
              <tr key={rowKey(r)} id={p?.id} className={cn("hover:bg-surface-2", p?.className)}>
                {columns.map((c, ci) => {
                  const cls = cn("px-3 py-2 align-top", c.align && "text-right tabular whitespace-nowrap", c.wide && "hidden md:table-cell", c.className);
                  return ci === 0
                    ? <th key={c.head} scope="row" className={cn(cls, "text-left font-normal")}>{c.cell(r)}</th>
                    : <td key={c.head} className={cls}>{c.cell(r)}</td>;
                })}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export const Hash = ({ value, n = 12 }: { value: string | null | undefined; n?: number }) =>
  value ? <span className="font-mono text-xs" title={value}>{value.slice(0, n)}</span> : <Val>{NONE}</Val>;
