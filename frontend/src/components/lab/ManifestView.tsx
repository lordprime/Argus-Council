// The protocol manifest as something to read. Known parts get a table; anything this version of the
// page does not know is shown as written, so nothing in the protocol is hidden.

import { PencilLine } from "lucide-react";
import type { ReactNode } from "react";

import { Badge, CardTitle } from "@/components/ui";
import { isRecord, NONE } from "@/features/lab/logic";

import { DataTable, Facts, Val, type Column } from "./parts";

const isPilot = (v: unknown) => v === "PILOT" || v === "sha256:PILOT";
const HEAD: Record<string, string> = { oracle: "Scored by", handoff: "What the lead receives" };
const words = (s: string) => { const t = s.replace(/_/g, " "); return HEAD[s] ?? t.charAt(0).toUpperCase() + t.slice(1); };

/** One value: PILOT is marked as still to fill, nested values are written compactly. */
export function ManifestValue({ value }: { value: unknown }): ReactNode {
  if (isPilot(value)) return <Badge tone="warning"><PencilLine className="size-3" aria-hidden />to fill</Badge>;
  if (value == null) return <Val none="not set">{NONE}</Val>;
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value === "string" || typeof value === "number") return <span className="wrap-break-word">{String(value)}</span>;
  if (Array.isArray(value)) return value.length ? value.map((v, i) => <span key={i}>{i > 0 && ", "}<ManifestValue value={v} /></span>) : <Val none="empty">{NONE}</Val>;
  const entries = Object.entries(value as object);
  if (!entries.length) return <Val none="none">{NONE}</Val>;
  return <span className="flex flex-wrap gap-x-3">{entries.map(([k, v]) => <span key={k} className="min-w-0"><span className="text-fg-subtle">{k.replace(/_/g, " ")}</span> <ManifestValue value={v} /></span>)}</span>;
}

type Row = Record<string, unknown> & { $id: string };

/** On a phone the table scrolls; without a least width a long value wraps to a tall, thin cell. */
const width = (chars: number) => (chars > 24 ? "min-w-64" : chars > 12 ? "min-w-36" : undefined);

/** Rows of like objects as a table, one column per field any of them has. */
function Records({ caption, first, rows, drop = [] }: { caption: string; first: string; rows: Row[]; drop?: string[] }) {
  const fields = [...new Set(rows.flatMap((r) => Object.keys(r)))].filter((k) => k !== "$id" && !drop.includes(k));
  const used = fields.filter((k) => rows.some((r) => r[k] != null && !(isRecord(r[k]) && !Object.keys(r[k]).length)));
  const columns: Column<Row>[] = [
    { head: first, cell: (r) => <span className="font-medium">{r.$id}</span> },
    ...used.map((k) => ({ head: words(k), className: width(Math.max(...rows.map((r) => String(r[k] ?? "").length))), cell: (r: Row) => <ManifestValue value={r[k]} /> })),
  ];
  return <DataTable caption={caption} columns={columns} rows={rows} rowKey={(r) => r.$id} />;
}

const keyed = (v: unknown): Row[] => (isRecord(v) ? Object.entries(v).map(([k, x]) => ({ ...(isRecord(x) ? x : { value: x }), $id: k })) : []);
const listed = (v: unknown, name: (x: Record<string, unknown>, i: number) => string): Row[] =>
  (Array.isArray(v) ? v.filter(isRecord) : []).map((x, i) => ({ ...x, $id: name(x, i) }));

const TESTS: Record<string, string> = {
  mcnemar_exact: "Exact McNemar test (paired yes or no)", paired_permutation: "Paired permutation test", tost: "Two one-sided tests (no difference)",
};
const contrasts = (v: unknown) => listed(v, (c, i) => String(c.id ?? i + 1)).map((c) => ({
  $id: c.$id,
  claim: `${String(c.greater)} higher than ${String(c.than)}`,
  outcome: typeof c.outcome === "string" ? c.outcome.replace(/_/g, " ") : c.outcome,
  test: TESTS[String(c.test)] ?? c.test,
  sided: c.sided === "one" ? "one-sided" : c.sided === "two" ? "two-sided" : c.sided,
  margin: c.margin,
}));

function Block({ title, children, note }: { title: string; children: ReactNode; note?: ReactNode }) {
  return (
    <section className="flex flex-col gap-2 min-w-0">
      <CardTitle as="h3">{title}</CardTitle>
      {note && <p className="text-xs text-fg-subtle">{note}</p>}
      {children}
    </section>
  );
}

/** How often a trial is run, in words; any other shape is shown as written. */
function Replicates({ value }: { value: unknown }) {
  const v = isRecord(value) ? value : {};
  const extra = v.variance_subset;
  if (typeof v.default !== "number" || (extra != null && !isRecord(extra))) return <ManifestValue value={value} />;
  return <>{v.default === 1 ? "Once" : `${v.default} times`}{extra && `. ${String(extra.units)} units per world run ${String(extra.times)} times, to measure how much a repeat changes`}.</>;
}

const KNOWN = new Set(["schema", "study", "pack", "base_commit", "master_seed", "question", "models", "worlds", "units", "stages", "replicates", "conditions",
  "outcomes", "primary", "secondary", "void_rules", "budget", "clean_room", "prompts"]);

export function ManifestView({ manifest: m }: { manifest: Record<string, unknown> }) {
  const primary = isRecord(m.primary) ? m.primary : {};
  const secondary = contrasts(m.secondary);
  const rest = Object.entries(m).filter(([k, v]) => !KNOWN.has(k) && !(isRecord(v) && !Object.keys(v).length));
  return (
    <div className="flex flex-col gap-6">
      {typeof m.question === "string" && <p className="max-w-prose text-md">{m.question}</p>}
      <Block title="Conditions" note="Every unit runs once under each of these.">
        <Records caption="Conditions" first="Condition" rows={keyed(m.conditions)} />
      </Block>
      <Block title="Primary hypotheses" note={
        <>Tested at {String(primary.alpha ?? NONE)}{primary.correction === "holm" ? ", with the Holm correction for testing several at once" : ""}{primary.per_model ? ", separately for each model" : ""}.</>
      }>
        <Records caption="Primary hypotheses" first="Hypothesis" rows={contrasts(primary.contrasts)} />
      </Block>
      {secondary.length > 0 && <Block title="Secondary comparisons"><Records caption="Secondary comparisons" first="Comparison" rows={secondary} /></Block>}
      <Block title="Models"><Records caption="Models" first="Model" drop={["provider", "model"]} rows={listed(m.models, (x, i) => (isPilot(x.model) ? `Model ${i + 1}, to fill` : `${String(x.provider)}/${String(x.model)}`))} /></Block>
      <Block title="Worlds" note="A world is a kind of test data with a known answer."><Records caption="Worlds" first="World" rows={keyed(m.worlds)} /></Block>
      <Block title="Outcomes"><Records caption="Outcomes" first="Outcome" rows={keyed(m.outcomes).map((r) => ({ ...r, $id: r.$id.replace(/_/g, " ") }))} /></Block>
      <Block title="Size, budget and rules">
        <Facts items={[
          { label: "Units per world", value: <ManifestValue value={isRecord(m.units) ? m.units.per_world : m.units} /> },
          ...(m.stages ? [{ label: "Units in other stages", value: <ManifestValue value={m.stages} /> }] : []),
          ...(m.replicates ? [{ label: "Repeats of a trial", value: <Replicates value={m.replicates} /> }] : []),
          ...(isRecord(m.budget) ? [
            { label: "Cap per trial, USD", value: <ManifestValue value={m.budget.trial_usd} /> },
            { label: "Cap per stage, USD", value: <ManifestValue value={m.budget.stage_usd} /> },
            ...(m.budget.total_usd != null ? [{ label: "Cap for all rounds, USD", value: <ManifestValue value={m.budget.total_usd} /> }] : []),
          ] : [{ label: "Budget", value: <ManifestValue value={m.budget} /> }]),
          { label: "Void rules", value: <ManifestValue value={m.void_rules} /> },
          { label: "Master seed", value: <span className="tabular"><ManifestValue value={m.master_seed} /></span> },
          { label: "Study pack", value: <ManifestValue value={isRecord(m.pack) ? `${String(m.pack.name)} ${String(m.pack.version)}` : m.pack} /> },
          { label: "Base commit", value: <span className="font-mono text-xs break-all"><ManifestValue value={m.base_commit} /></span> },
          ...rest.map(([k, v]) => ({ label: words(k), value: <ManifestValue value={v} /> })),
        ]} />
      </Block>
    </div>
  );
}
