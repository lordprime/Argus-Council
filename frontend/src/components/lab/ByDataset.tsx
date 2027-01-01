// Each contrast on every benchmark by itself. The split is there to be looked at; the registered test
// is the one over all of them.

import { ForestPlot, type ForestRow } from "@/components/insights/statsCharts";
import { Card, SectionTitle } from "@/components/ui";
import { finite } from "@/features/insights/logic";
import {
  count, coverage, datasetOf, datasetSplits, domainOf, heterogeneityText, intervalText, modelName, NONE, percent, pValue, rateSplits, rowModel, sentence, shortHash, signedPoints, stageTitle,
  type DatasetSplit, type RateSplit,
} from "@/features/lab/logic";
import type { ResultRow, Results, Study } from "@/features/lab/types";

import { LabChartCard } from "./LabChartCard";
import { DataTable, Disclose, Val } from "./parts";

const ALL = "All datasets";

function Split({ split: s, study, res, several }: { split: DatasetSplit; study: Study; res: Results; several: boolean }) {
  const rows: ResultRow[] = [...s.rows, ...(s.overall ? [s.overall] : [])];
  const name = (r: ResultRow) => (r === s.overall ? ALL : datasetOf(r));
  const { head } = coverage(s.rows);
  const widened = s.overall && coverage([s.overall]).note ? " Its interval is widened to hold for all main comparisons at once; those of the single datasets are not." : "";
  const verdict = heterogeneityText(s.test);
  const forest: ForestRow[] = rows.map((r) => ({ label: name(r), value: r.estimate, lo: r.ci_low, hi: r.ci_high, n: r.n ?? undefined, strong: r === s.overall }));
  const title = `${s.label}, by dataset${several ? `, ${modelName(s.model)}` : ""}`;
  return (
    <LabChartCard title={title} dataClass={res.data_class} rowClass={rows.map((r) => r.data_class)}
      summary={`${verdict} This split is descriptive. The dashed line marks no difference, and the diamond is the result over all datasets.${widened}${several ? "" : ` ${rowModel(rows[0]!)}.`}`}
      source={`Argus Lab, ${study.key}, ${stageTitle(res).toLowerCase()} stage, by dataset. ${verdict} Trial set ${shortHash(rows[0]?.trial_set_hash)}`}
      table={{ columns: ["Dataset", "Difference", s.overall ? "Interval" : head, "p, not corrected", "Units"], rows: rows.map((r) => [name(r), signedPoints(r.estimate), intervalText(r, signedPoints), pValue(r.p_value), count(r.n)]) }}>
      <ForestPlot rows={forest} label={`${title}. Estimate and interval for each dataset and for all of them.`} domain={domainOf(rows)} reference={0} format={signedPoints} missing={NONE} />
    </LabChartCard>
  );
}

/** Rates on each dataset stay folded: with many datasets and conditions they are a long read. */
function Rates({ split: s, several }: { split: RateSplit; several: boolean }) {
  const title = `${sentence(s.outcome)}, each condition on each dataset${several ? `, ${modelName(s.model)}` : ""}`;
  return (
    <details className="group text-sm">
      <Disclose className="font-medium">{title}</Disclose>
      <Card as="div" className="mt-2 overflow-hidden">
        <DataTable caption={title} rows={s.datasets} rowKey={(d) => d} columns={[
          { head: "Dataset", cell: (d) => <span className="break-all">{d}</span> },
          ...s.conditions.map((c) => ({ head: c, align: "right" as const, cell: (d: string) => {
            const r = s.at(d, c);
            return <><Val none="no value">{percent(r?.estimate)}</Val><span className="block text-xs text-fg-subtle">{r && finite(r.ci_low) ? intervalText(r, percent) : ""}</span></>;
          } })),
        ]} />
      </Card>
    </details>
  );
}

export function ByDataset({ study, res }: { study: Study; res: Results }) {
  const splits = datasetSplits(res.results);
  const rates = rateSplits(res.results);
  if (!splits.length && !rates.length) return null;
  const several = new Set([...splits, ...rates].map((s) => s.model)).size > 1;
  return (
    <section aria-labelledby="by-dataset" className="mt-2 flex min-w-0 flex-col gap-3">
      <SectionTitle id="by-dataset" flush description="How much each result depends on the benchmark it was measured on.">By dataset</SectionTitle>
      <div className="grid items-start gap-4 lg:grid-cols-2">
        {splits.map((s) => <Split key={`${s.contrast}|${s.model}`} split={s} study={study} res={res} several={several} />)}
      </div>
      {rates.map((r) => <Rates key={`${r.outcome}|${r.model}`} split={r} several={several} />)}
    </section>
  );
}
