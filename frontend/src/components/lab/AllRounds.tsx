// The results of a whole series, round beside round. There is no estimate over all rounds and no p value
// for them together: more rounds of the same design are not a larger sample.

import { Download, ListChecks } from "lucide-react";
import { useState } from "react";

import { ForestPlot } from "@/components/insights/statsCharts";
import { Button, Callout, Card, EmptyState, SectionTitle } from "@/components/ui";
import { finite } from "@/features/insights/logic";
import {
  contrastTitle, corr, corrInterval, count, DATA_CLASS, domainOf, intervalText, isLiveSeries, isOneCondition, modelName, NONE, percent, plural, ROUNDS_NOTE, sentence, seriesTitle, signedPoints,
} from "@/features/lab/logic";
import { useCanWriteLab, useComputeRounds, useExportRounds, useRoundResults } from "@/features/lab/queries";
import type { Agreement, RoundContrast, RoundEstimate, Series, SeriesResults, Study } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { relTime } from "@/lib/format";
import { toast } from "@/stores/toast";

import { Closed } from "./ClosedResults";
import { LabChartCard } from "./LabChartCard";
import { Async, DataTable, Panel, Val } from "./parts";

/** More rows than this start folded: a hundred rounds make a very tall picture. */
const SHOWN = 12;

function OneContrast({ c, study, series, several }: { c: RoundContrast; study: Study; series: Series; several: boolean }) {
  const [all, setAll] = useState(false);
  const f = c.measure === "difference" ? signedPoints : percent;
  const title = `${sentence(contrastTitle(c))}${several ? `, ${modelName(c.model_key)}` : ""}, by round`;
  const rows = all ? c.rounds : c.rounds.slice(0, SHOWN);
  const interval = (r: RoundEstimate) => intervalText(r, f);
  const range = finite(c.low) && finite(c.high) ? [c.low, c.high] as [number, number] : null;
  const spread = range ? `Over ${plural(c.rounds.length, "round")} the estimate runs from ${f(range[0])} to ${f(range[1])}${finite(c.mean) ? `, on average ${f(c.mean)}` : ""}${finite(c.sd) ? `, standard deviation ${Number((c.sd * 100).toFixed(1))} pts` : ""}.` : "There is no estimate to compare yet.";
  return (
    <LabChartCard title={title} dataClass={c.rounds[0]?.data_class ?? "scripted"} rowClass={c.rounds.map((r) => r.data_class)}
      summary={`${spread}${range ? " The shaded band marks that range." : ""}${several ? "" : ` ${modelName(c.model_key)}.`}`}
      source={`Argus Lab, ${study.key}, ${seriesTitle(series).toLowerCase()}. ${spread} ${ROUNDS_NOTE}`}
      table={{ columns: ["Round", "Estimate", "Interval", "Units"], rows: c.rounds.map((r) => [`Round ${r.round}`, f(r.estimate), interval(r), count(r.n)]) }}>
      <ForestPlot rows={rows.map((r) => ({ label: `Round ${r.round}`, value: r.estimate, lo: r.ci_low, hi: r.ci_high, n: r.n ?? undefined, note: `${DATA_CLASS[r.data_class].label.toLowerCase()} data` }))}
        label={`${title}. Estimate and interval of each round.`} band={range} domain={c.measure === "difference" ? domainOf(c.rounds) : [0, 1]}
        reference={c.measure === "difference" ? 0 : undefined} format={f} missing={NONE} />
      {c.rounds.length > SHOWN && <div><Button size="sm" onClick={() => setAll((v) => !v)}>{all ? `Show the first ${SHOWN}` : `Show all ${c.rounds.length} rounds`}</Button></div>}
    </LabChartCard>
  );
}

/** The rates of single conditions over the rounds: a table per outcome, since a plot for each would hide the comparisons. */
function RatesByRound({ outcome, model, rows }: { outcome: string; model: string | null; rows: RoundContrast[] }) {
  const title = `${sentence(outcome)} in each condition, by round`;
  return (
    <Panel title={title} description={model ? `${model}.` : undefined}>
      <DataTable caption={title} rows={rows} rowKey={(c) => c.contrast} columns={[
        { head: "Condition", cell: (c) => c.contrast.split(":")[2] ?? c.label },
        { head: "Lowest", align: "right", cell: (c) => <Val>{percent(c.low)}</Val> },
        { head: "Highest", align: "right", cell: (c) => <Val>{percent(c.high)}</Val> },
        { head: "Average", align: "right", wide: true, cell: (c) => <Val>{percent(c.mean)}</Val> },
        { head: "Standard deviation", align: "right", wide: true, cell: (c) => <Val none="none">{finite(c.sd) ? `${Number((c.sd * 100).toFixed(1))} pts` : NONE}</Val> },
        { head: "Each round", wide: true, className: "min-w-64 text-xs text-fg-muted tabular", cell: (c) => c.rounds.map((r) => `${r.round}: ${percent(r.estimate)}`).join(", ") },
      ]} />
    </Panel>
  );
}

function AgreementTable({ rows, sameItems }: { rows: Agreement[]; sameItems: boolean }) {
  const several = new Set(rows.map((r) => r.model_key)).size > 1;
  return (
    <Panel title="Agreement between rounds"
      description="Whether the same item comes out the same way each time: 1 means always, 0 means no more than chance would give. This is the intraclass correlation (ICC).">
      {!sameItems && <p className="text-sm">Each round drew its own items, so no item can be compared with itself.</p>}
      {rows.length > 0 && (
        <DataTable caption="Agreement between rounds" rows={rows} rowKey={(r) => `${r.outcome}|${r.condition}|${r.model_key}`} columns={[
          { head: "Outcome", cell: (r) => <>{r.outcome.replace(/_/g, " ")}{several && <span className="block text-xs text-fg-muted break-all">{modelName(r.model_key)}</span>}{r.note && <span className="block text-xs text-fg-muted md:hidden">{r.note}</span>}</> },
          { head: "Condition", cell: (r) => r.condition },
          { head: "ICC", align: "right", cell: (r) => <Val none="none, see the note">{corr(r.icc)}</Val> },
          { head: "95% interval", align: "right", cell: (r) => <Val none="none">{corrInterval(r)}</Val> },
          { head: "Units", align: "right", wide: true, cell: (r) => count(r.units) },
          { head: "Rounds", align: "right", wide: true, cell: (r) => count(r.rounds) },
          { head: "Note", wide: true, className: "min-w-48", cell: (r) => r.note ?? <Val none="no note">{NONE}</Val> },
        ]} />
      )}
    </Panel>
  );
}

function Rounds({ study, series, res }: { study: Study; series: Series; res: SeriesResults }) {
  const compute = useComputeRounds(study.id);
  const canWrite = useCanWriteLab();
  const run = () => compute.mutate(series.id, { onError: (e) => toast({ tone: "danger", title: "The rounds were not compared", body: errorMessage(e) }) });
  if (!res.contrasts.length) {
    const some = series.members.some((m) => m.state === "complete");
    return (
      <Card as="div">
        <EmptyState icon={ListChecks} title={some ? "Not compared yet" : "No finished round yet"}
          body={some ? "The rounds are stored. Comparing them reads each round's results and measures how far they move." : "Rounds can be compared once two of them have finished."}
          action={some && canWrite && <Button variant="primary" loading={compute.isPending} onClick={run}>Compare the rounds</Button>} />
      </Card>
    );
  }
  const several = new Set(res.contrasts.map((c) => c.model_key)).size > 1;
  const main = res.contrasts.filter((c) => c.kind === "primary");
  const rest = res.contrasts.filter((c) => c.kind !== "primary" && !isOneCondition(c.contrast));
  const rates = new Map<string, RoundContrast[]>();
  for (const c of res.contrasts) if (isOneCondition(c.contrast)) rates.set(`${c.outcome}|${c.model_key}`, [...(rates.get(`${c.outcome}|${c.model_key}`) ?? []), c]);
  const cards = (list: RoundContrast[]) => (
    <div className="grid items-start gap-4 lg:grid-cols-2">
      {list.map((c) => <OneContrast key={`${c.kind}|${c.contrast}|${c.model_key}`} c={c} study={study} series={series} several={several} />)}
    </div>
  );
  return (
    <>
      {res.stale && (
        <Callout tone="warning" title="A round changed after this was computed" action={canWrite && <Button size="sm" loading={compute.isPending} onClick={run}>Compare again</Button>}>
          The numbers below describe the earlier rounds.
        </Callout>
      )}
      <p className="max-w-prose text-sm">{ROUNDS_NOTE} So there is no estimate and no p value for all rounds together.{res.computed_at && <span className="text-fg-muted"> Computed {relTime(res.computed_at)}.</span>}</p>
      {main.length > 0 && cards(main)}
      <AgreementTable rows={res.agreement} sameItems={res.same_items} />
      {rest.length > 0 && <><SectionTitle flush>Other results by round</SectionTitle>{cards(rest)}</>}
      {[...rates].map(([key, rows]) => <RatesByRound key={key} outcome={rows[0]!.outcome} model={several ? modelName(rows[0]!.model_key) : null} rows={rows} />)}
    </>
  );
}

export function ExportRounds({ study, series }: { study: Study; series: Series }) {
  const save = useExportRounds();
  const kind = series.members[0]?.data_class ?? "none";
  return (
    <Button icon={Download} loading={save.isPending}
      onClick={() => save.mutate({ seriesId: series.id, name: `${study.key}-${series.stage}-${series.rounds}-rounds-${kind}.zip` }, { onError: (e) => toast({ tone: "danger", title: "The rounds were not exported", body: errorMessage(e) }) })}>
      Export all rounds
    </Button>
  );
}

/** The confirmatory round that still runs, if any: the whole series is closed with it. */
const closedBy = (series: Series) => series.members.find((m) => m.blinded);

export function AllRounds({ study, series }: { study: Study; series: Series }) {
  const closed = closedBy(series);
  const q = useRoundResults(study.id, series.id, !closed);
  const shut = closed ?? (q.data?.blinded ? series.members[0] : undefined);
  if (shut) return <Closed study={study} stage={shut} />;
  return (
    <>
      {isLiveSeries(series) && <p className="text-sm text-fg-muted">Rounds are still running. This shows the ones that have finished.</p>}
      <Async q={q} what="the results of all rounds" lines={6}>{(res) => <Rounds study={study} series={series} res={res} />}</Async>
    </>
  );
}
