// What a plan amounts to before anything runs: how many trials, on which data, for how much, and how
// small a difference it could show.

import { Link } from "react-router";

import { Badge, Callout, CardTitle } from "@/components/ui";
import { finite } from "@/features/insights/logic";
import { count, money, NONE, percent, plural, STAGE_LABEL, TASK_LABEL } from "@/features/lab/logic";
import type { PlanReport as Report, TaskKind } from "@/features/lab/types";

import { DataTable, Facts, Val } from "./parts";

const task = (w: string) => TASK_LABEL[w as TaskKind] ?? w.replace(/_/g, " ");
type Row = Report["datasets"][number];

function Place({ d }: { d: Row }) {
  return (
    <div className="flex flex-col items-start gap-0.5">
      {d.on_machine ? <span>yes{finite(d.available) && <span className="text-xs text-fg-muted tabular">, {plural(d.available, "item")}</span>}</span>
        : <span>no, <Link to="/lab/benchmarks" className="inline-flex items-center text-accent underline underline-offset-2 max-md:min-h-6">{d.gated ? "see how to get it" : "download it"}</Link></span>}
      {!d.pinned && <Badge tone="warning">no checksum named</Badge>}
      {d.problem && <span className="text-xs text-danger wrap-break-word">{d.problem}</span>}
    </div>
  );
}

const pairText = (p: string | string[]) => (Array.isArray(p) ? p.join(" with ") : p);

export function PlanReport({ report: r }: { report: Report }) {
  return (
    <div className="flex min-w-0 flex-col gap-4">
      {r.warnings.length > 0 && (
        <Callout tone="warning" title={plural(r.warnings.length, "warning")}><ul className="mt-1 flex list-disc flex-col gap-1 pl-4">{r.warnings.map((w) => <li key={w}>{w}</li>)}</ul></Callout>
      )}
      <Facts items={[
        { label: "Runs", value: <span className="tabular">{STAGE_LABEL[r.stage]} stage, {plural(r.rounds, "round")}</span> },
        { label: "Trials", value: <span className="tabular">{count(r.trials_per_round)} in each round, {count(r.trials_total)} in all ({plural(r.conditions, "condition")}, {plural(r.models, "model")})</span> },
        { label: "Model calls", value: <span className="tabular">{finite(r.calls.at_least) ? `At least ${count(r.calls.at_least)}` : "Not known yet"}{r.calls.basis && <span className="block text-xs text-fg-muted">{r.calls.basis}</span>}</span> },
        { label: "Estimate", value: <span className="tabular">{finite(r.estimate.usd) ? `About ${money(r.estimate.usd)}` : "None yet"}<span className="block text-xs text-fg-muted">{r.estimate.basis || (finite(r.estimate.usd) ? "" : "There is no basis for one until the smoke stage has measured what a trial costs.")}</span></span> },
        { label: "Caps, USD", value: <span className="tabular">Trial {money(r.caps.trial_usd)}, round {money(r.caps.round_usd)}, all rounds {money(r.caps.total_usd)}</span> },
        { label: "Correlations", value: <span className="tabular">{count(r.correlations.registered)} registered, {count(r.correlations.exploratory)} exploratory{(r.correlations.looks ?? 1) > 1 && `, each computed ${count(r.correlations.looks)} times: over everything and for each part it is split by`}{r.correlations.refused.length > 0 && <ul className="mt-1 text-xs text-fg-muted">{r.correlations.refused.map((x) => <li key={pairText(x.pair)}>{pairText(x.pair)}: refused. {x.why}</li>)}</ul>}</span> },
        { label: "Recorded", value: r.record.length ? r.record.map((m) => m.replace(/_/g, " ")).join(", ") : "Every measure" },
        ...(r.pilot_values.length ? [{ label: "Still to fill (PILOT)", value: <span className="font-mono text-xs break-all">{r.pilot_values.join(", ")}</span> }] : []),
      ]} />
      {r.datasets.length > 0 && (
        <section className="flex min-w-0 flex-col gap-2">
          <CardTitle as="h3">Datasets</CardTitle>
          <DataTable caption="Datasets of the plan" rows={r.datasets} rowKey={(d) => d.name} columns={[
            { head: "Dataset", cell: (d) => <><span className="font-medium break-all">{d.name}</span><span className="block text-xs text-fg-muted">{task(d.world)}</span></> },
            { head: "Units", align: "right", cell: (d) => count(d.units) },
            { head: "Trials", align: "right", wide: true, cell: (d) => count(d.trials) },
            { head: "On this server", cell: (d) => <Place d={d} /> },
          ]} />
        </section>
      )}
      {r.detectable.length > 0 && (
        <section className="flex min-w-0 flex-col gap-2">
          <CardTitle as="h3">Smallest difference it can show</CardTitle>
          <DataTable caption="Smallest difference the plan can show" rows={r.detectable} rowKey={(d) => d.contrast} columns={[
            { head: "Comparison", cell: (d) => <><span className="font-medium">{d.contrast}</span><span className="block text-xs text-fg-muted">{d.basis}</span></> },
            { head: "Difference", align: "right", cell: (d) => <Val none="not known">{!finite(d.difference) ? NONE : d.measure === "sd" ? `${Number(d.difference.toFixed(2))} standard deviations` : `${Number((d.difference * 100).toFixed(1))} pts`}</Val> },
            { head: "Units", align: "right", cell: (d) => count(d.units) },
            { head: "Power", align: "right", wide: true, cell: (d) => percent(d.power) },
            { head: "Alpha", align: "right", wide: true, cell: (d) => String(Number(d.alpha.toPrecision(3))) },
          ]} />
          <p className="text-xs text-fg-subtle">From one round. More rounds do not make it smaller, more units do.</p>
        </section>
      )}
    </div>
  );
}
