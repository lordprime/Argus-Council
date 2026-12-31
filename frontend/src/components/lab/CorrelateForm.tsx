// Which measures to correlate, over what points, and how the trials are split.

import { useId, useState } from "react";

import { Button, Callout, Chip, Segmented, SelectField, Toggle } from "@/components/ui";
import { isRecord, pairsOf, plural } from "@/features/lab/logic";
import { useCorrelate, useProtocol, type ResultsAt } from "@/features/lab/queries";
import type { Basis, CorrelateRequest, Measures, StageName, Study } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";

import { Panel } from "./parts";

/** The server takes no more pairs than this at once; for more there is "everything". */
const MAX_PAIRS = 200;
const KIND = { number: "number", binary: "yes or no" } as const;

/** How many correlations the protocol names: the registered ones, and whether it asks to explore more. */
function plannedOf(manifest: Record<string, unknown> | undefined): { registered: number; explore: boolean } {
  const c = isRecord(manifest?.correlate) ? manifest.correlate : {};
  return { registered: Array.isArray(c.registered) ? c.registered.length : 0, explore: c.explore != null && !(Array.isArray(c.explore) && !c.explore.length) };
}

export function CorrelateForm({ study, stage, at, data, onDone }: { study: Study; stage: StageName; at: ResultsAt; data: Measures; onDone: () => void }) {
  const uid = useId();
  const compute = useCorrelate(study.id, at);
  const planned = plannedOf(useProtocol(study.id).data?.manifest);
  const [chosen, setChosen] = useState<string[]>([]);
  const [by, setBy] = useState<string[]>([]);
  const [points, setPoints] = useState<Basis>("item");
  const [within, setWithin] = useState(false);
  const [method, setMethod] = useState<"both" | "pearson" | "spearman">("both");
  const [asked, setAsked] = useState<"chosen" | "all" | "planned" | null>(null);
  const splits = ([["dataset", data.datasets.length], ["model", data.models.length], ["condition", data.conditions.length], ["round", "series_id" in at ? 2 : 0]] as [string, number][]).filter(([, n]) => n > 1).map(([k]) => k);
  const usable = data.measures.filter((m) => !m.constant);
  const list = data.measures.filter((m) => chosen.includes(m.name) && !m.constant).map((m) => m.name);
  const pairs = pairsOf(list).length;
  const flip = <T,>(set: T[], v: T) => (set.includes(v) ? set.filter((x) => x !== v) : [...set, v]);
  const closed = data.points.filter((p) => !p.available);
  const run = (what: "chosen" | "all" | "planned") => {
    setAsked(what);
    const base = { stage, ...("series_id" in at ? { series_id: at.series_id } : { repeat: at.repeat }) };
    // The planned ones are fixed by the protocol, so none of the choices below apply to them.
    const body: CorrelateRequest = what === "planned" ? { ...base, pairs: "planned" } : {
      ...base, pairs: what === "all" ? "all" : pairsOf(list), points, within, ...(by.length ? { by } : {}), ...(within ? {} : { method: method === "both" ? ["pearson", "spearman"] : [method] }),
    };
    compute.mutate(body, { onSuccess: onDone });
  };
    return (
    <Panel title="Correlate measures" description="Every trial records these. Pick two or more, or take all of them.">
      <fieldset className="min-w-0">
        <legend className="mb-1 text-sm font-medium">Measures</legend>
        <div className="grid gap-x-4 sm:grid-cols-2 lg:grid-cols-3">
          {data.measures.map((m) => (
            <div key={m.name} className="flex min-h-8 items-start gap-2 py-1 text-sm">
              <input id={`${uid}-${m.name}`} type="checkbox" aria-describedby={`${uid}-${m.name}-kind`} className="mt-0.5 size-4 shrink-0 accent-[rgb(var(--accent))]" checked={chosen.includes(m.name) && !m.constant} disabled={m.constant} onChange={() => setChosen((c) => flip(c, m.name))} />
              <div className="min-w-0"><label htmlFor={`${uid}-${m.name}`} className={cn("cursor-pointer", m.constant && "cursor-not-allowed text-fg-muted")}>{m.label}</label>
                <p id={`${uid}-${m.name}-kind`} className="text-xs text-fg-subtle">{m.constant ? "the same value in every trial, so nothing can go with it" : `${m.kind === "category" ? `each of its ${m.levels.length} values against the rest` : KIND[m.kind]}, ${plural(m.units, "unit")}`}</p></div>
            </div>
          ))}
        </div>
      </fieldset>
      <div className="flex flex-wrap items-start gap-x-6 gap-y-3">
        <SelectField label="One point is" value={points} onChange={(e) => setPoints(e.target.value as Basis)} className="w-full sm:w-72"
          hint={closed.length ? closed.map((p) => `${p.label} is not possible. ${p.why ?? "There are too few."}`).join(" ") : undefined}>
          {data.points.map((p) => <option key={p.id} value={p.id} disabled={!p.available}>{p.label}{p.n != null ? ` (${p.n})` : ""}</option>)}
        </SelectField>
        {!within && <Segmented label="Method" size="sm" value={method} onChange={setMethod} options={[{ value: "both", label: "Both" }, { value: "pearson", label: "Pearson" }, { value: "spearman", label: "Spearman" }]} />}
        {splits.length > 0 && (
          <fieldset className="min-w-0">
            <legend className="mb-1 text-sm font-medium">Split by</legend>
            <div className="flex flex-wrap gap-2">{splits.map((s) => <Chip key={s} pressed={by.includes(s)} onPressedChange={() => setBy((b) => flip(b, s))}>{s}</Chip>)}</div>
          </fieldset>
        )}
      </div>
      <Toggle label="Within items" checked={within} onChange={setWithin}
        hint="Compares the trials of the same item with each other, so that hard and easy items do not make up the correlation (repeated measures)." />
      {compute.error && <Callout tone="danger" title="The correlations were not computed">{errorMessage(compute.error)}</Callout>}
      <div className="flex flex-col gap-2">
        <div className="flex flex-wrap gap-2">
          <Button variant="primary" loading={compute.isPending && asked === "chosen"} disabled={list.length < 2 || pairs > MAX_PAIRS || compute.isPending} onClick={() => run("chosen")}>Correlate these</Button>
          <Button loading={compute.isPending && asked === "all"} disabled={usable.length < 2 || compute.isPending} onClick={() => run("all")}>Correlate everything</Button>
          <Button loading={compute.isPending && asked === "planned"} disabled={compute.isPending || (!planned.registered && !planned.explore)} onClick={() => run("planned")}>Compute the planned ones</Button>
        </div>
        <p className="max-w-prose text-xs text-fg-muted">
          {list.length < 2 ? "Pick at least two measures to correlate these." : pairs > MAX_PAIRS ? `${plural(pairs, "pair")} are more than the ${MAX_PAIRS} that can be asked for by name. Pick fewer measures, or correlate everything.` : `${plural(pairs, "pair")} chosen.`} What you ask for here is exploratory, and its p values are corrected over all pairs asked for.{" "}
          {planned.registered ? `The protocol registers ${plural(planned.registered, "pair")}.` : planned.explore ? "The protocol registers no pair, and plans to explore." : "The protocol plans none."}
        </p>
      </div>
    </Panel>
  );
}
