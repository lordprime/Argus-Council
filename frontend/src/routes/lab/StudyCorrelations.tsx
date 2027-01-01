import { Download, ChartScatter } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router";

import { Closed } from "@/components/lab/ClosedResults";
import { CorrelateForm } from "@/components/lab/CorrelateForm";
import { CorrelationMatrix } from "@/components/lab/CorrelationMatrix";
import { CorrelationScatter, type Pick } from "@/components/lab/CorrelationScatter";
import { DataClassBadge } from "@/components/lab/DataClassBadge";
import { LabChartCard } from "@/components/lab/LabChartCard";
import { Async, Panel } from "@/components/lab/parts";
import { StudyPage } from "@/components/lab/StudyPage";
import { Badge, Button, Callout, Card, EmptyState, SelectField } from "@/components/ui";
import {
  corr, corrInterval, correlationViews, count, DATA_CLASS, latestStage, METHOD_LABEL, NONE, plural, pValue, ROUNDS_NOTE, seriesTitle, shortHash, stageKey, stageTitle,
} from "@/features/lab/logic";
import { useCanWriteLab, useCorrelations, useExportCorrelations, useMeasures, useSeries, type ResultsAt, type StageAt } from "@/features/lab/queries";
import type { CorrelationFamily, CorrelationRow, Correlations, Measure, Series, StageInfo, Study } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import { toast } from "@/stores/toast";

function FamilyNote({ f }: { f: CorrelationFamily }) {
  return (
    <p className="max-w-prose text-sm">
      <span className="mr-2 inline-flex align-middle"><Badge tone={f.registered ? "accent" : "neutral"}>{f.registered ? "registered" : f.named ? "planned, not registered" : "exploratory"}</Badge></span>
      {f.text || `${f.registered ? "Named in the protocol before the freeze." : "Not registered in the protocol, so a lead and not a test."} ${f.correction === "none" ? "Not corrected." : `Corrected over ${plural(f.size, "correlation")}.`}`}
    </p>
  );
}

const pairName = (r: CorrelationRow) => `${r.x_label} with ${r.y_label}${r.split ? `, ${r.split.by} ${r.split.level}` : ""}`;

function View({ study, res, series, measures, where }: { study: Study; res: Correlations; series?: Series; measures: Measure[]; where: string }) {
  const views = correlationViews(res.rows, res.families);
  const [key, setKey] = useState("");
  const [cell, setCell] = useState<[string, string] | null>(null);
  const [round, setRound] = useState(0);
  const view = views.find((v) => v.key === key) ?? views[0]!;
  const family = res.families.find((f) => f.id === view.rows[0]!.family_id);
  const refused = view.rows.filter((r) => r.refused).length;
  const perRound = view.rows.some((r) => r.rounds?.length);
  const first = view.rows.find((r) => !r.refused) ?? view.rows[0]!;
  const inView = cell && view.rows.some((r) => [r.x, r.y].sort().join("|") === [...cell].sort().join("|"));
  const [x, y] = inView ? cell : [first.x, first.y];
  const row = view.rows.find((r) => [r.x, r.y].sort().join("|") === [x, y].sort().join("|"))!;
  const wideMatrix = new Set(view.rows.flatMap((r) => [r.x, r.y])).size > 8; // its cells need the page's whole width
  const pick: Pick = { x, y, points: row.points, split: row.split };
  // The points of a series come one round at a time: dots of several rounds would read as one larger sample.
  const member = series?.members.find((m) => m.round === round) ?? series?.members[0];
  const at: StageAt = member ? { stage: member.stage, repeat: member.repeat } : { stage: res.stage, repeat: res.repeat ?? 0 };
  const options = views.map((v, i) => ({ key: v.key, text: `${v.label} (${plural(new Set(v.rows.map((r) => [r.x, r.y].sort().join("|"))).size, "pair")})${views.findIndex((o) => o.label === v.label) < i ? `, set ${i + 1}` : ""}` }));
  return (
    <>
      <div className="flex flex-col gap-2">
        {views.length > 1 && (
          <SelectField label="Showing" value={view.key} onChange={(e) => setKey(e.target.value)} className="w-full sm:w-[30rem]">
            {options.map((o) => <option key={o.key} value={o.key}>{o.text}</option>)}
          </SelectField>
        )}
        {family && <FamilyNote f={family} />}
        {refused > 0 && <p className="text-sm text-fg-muted">{plural(refused, "pair")} refused. The reason is on the cell and in the table.</p>}
      </div>
      <div className={cn("grid min-w-0 grid-cols-[minmax(0,1fr)] items-start gap-4", !wideMatrix && "xl:grid-cols-[repeat(2,minmax(0,1fr))]")}>
        <LabChartCard title={`Correlations: ${view.label.charAt(0).toLowerCase()}${view.label.slice(1)}`} dataClass={res.data_class} rowClass={view.rows.map((r) => r.data_class)}
          summary={`Between -1 and 1; near 0 the two do not move together. Choose a cell to see its points.${series ? " The cells show the first round that has the pair; the table lists each round." : ""}${view.ranks ? " Computed on ranks, so one far value cannot make it." : ""}`}
          source={`Argus Lab, ${study.key}, ${where}. ${family ? `${family.registered ? "Registered" : "Exploratory"}, ${family.correction === "none" ? "not corrected" : `corrected over ${family.size}`}. ` : ""}A correlation does not show cause. Trial set ${shortHash(first.trial_set_hash)}`}
          table={{
            columns: ["Pair", "Method", "Units", "Correlation", "Interval", "p", "Corrected p", "Standing", "Refused because", ...(perRound ? ["Each round"] : [])],
            rows: view.rows.map((r) => [
              pairName(r), METHOD_LABEL[r.method].split(",")[0]!, count(r.n), corr(r.estimate), corrInterval(r), pValue(r.p_value), pValue(r.p_adjusted), r.registered ? "registered" : "exploratory", r.refused ?? NONE,
              ...(perRound ? [r.rounds?.map((q) => `${q.round}: ${corr(q.estimate)}`).join(", ") || NONE] : []),
            ]),
          }}>
          <CorrelationMatrix rows={view.rows} label={`Correlations between ${plural(new Set(view.rows.flatMap((r) => [r.x, r.y])).size, "measure")}. ${view.label}.`} picked={[x, y]} onPick={(a, b) => setCell([a, b])} />
        </LabChartCard>
        <div className="flex min-w-0 flex-col gap-3">
          {row.refused ? (
            <Panel title={`${row.x_label} and ${row.y_label}`}><p className="text-sm">There is no correlation for this pair. {row.refused}</p></Panel>
          ) : (
            <>
              {series && series.members.length > 1 && (
                <SelectField label="Points of" value={String(member?.round ?? 1)} onChange={(e) => setRound(Number(e.target.value))} className="w-full sm:w-60" hint="One round at a time.">
                  {series.members.map((m) => <option key={m.round} value={m.round}>Round {m.round}</option>)}
                </SelectField>
              )}
              <CorrelationScatter study={study} at={at} pick={pick} dataClass={member?.data_class ?? res.data_class} measures={measures} where={member ? `${where}, round ${member.round}` : where} />
            </>
          )}
        </div>
      </div>
    </>
  );
}

function Export({ study, at, name }: { study: Study; at: ResultsAt; name: string }) {
  const save = useExportCorrelations(study.id);
  return (
    <Button icon={Download} loading={save.isPending} onClick={() => save.mutate({ at, name }, { onError: (e) => toast({ tone: "danger", title: "The correlations were not exported", body: errorMessage(e) }) })}>
      Export correlations
    </Button>
  );
}

function Open({ study, stage, series, at }: { study: Study; stage: StageInfo; series?: Series; at: ResultsAt }) {
  const canWrite = useCanWriteLab();
  const measures = useMeasures(study.id, { stage: stage.stage, repeat: stage.repeat }, "series_id" in at ? at.series_id : undefined);
  const q = useCorrelations(study.id, at);
  const results = useRef<HTMLDivElement>(null);
  const [asked, setAsked] = useState(0);
  // The form is taller than a phone: bring what it computed into view.
  useEffect(() => { if (asked) results.current?.scrollIntoView({ block: "nearest" }); }, [asked, q.dataUpdatedAt]);
  if (q.data?.blinded) return <Closed study={study} stage={stage} />;
  const where = series ? seriesTitle(series).toLowerCase() : `${stageTitle(stage).toLowerCase()} stage`;
  return (
    <>
      {canWrite && <Async q={measures} what="the measures" lines={4}>
        {(m) => m.measures.length < 2 ? <Panel title="Correlate measures"><p className="text-sm text-fg-muted">There is nothing to correlate yet. Trials have to finish and be scored first.</p></Panel>
          : <CorrelateForm study={study} stage={series?.stage ?? stage.stage} at={at} data={m} onDone={() => setAsked((n) => n + 1)} />}
      </Async>}
      <div ref={results} className="flex min-w-0 scroll-mt-16 flex-col gap-4">
        <Async q={q} what="the correlations" lines={6}>
          {(res) => !res.rows.length ? (
            <Card as="div"><EmptyState icon={ChartScatter} title="No correlations computed yet" body={canWrite ? "Pick measures above, or compute the ones that the protocol plans." : "They appear here once someone computes them."} /></Card>
          ) : (
            <>
              {res.stale && <Callout tone="warning" title="The trials changed after this was computed">The numbers below describe the earlier set of trials. Ask for them again to bring them up to date.</Callout>}
              <View key={JSON.stringify(at)} study={study} res={res} series={series} measures={measures.data?.measures ?? []} where={where} />
            </>
          )}
        </Async>
      </div>
    </>
  );
}

function CorrelationsTab({ study }: { study: Study }) {
  const [params, setParams] = useSearchParams();
  const list = useSeries(study.id).data ?? [];
  const series = list.find((s) => s.id === params.get("rounds") && s.members.length > 0);
  const wanted = `${params.get("stage")}.${params.get("repeat") ?? 0}`;
  const stage = series ? series.members.find((m) => m.blinded) ?? series.members[0]! : study.stages.find((s) => stageKey(s) === wanted) ?? latestStage(study.stages);
  const note = <p className="max-w-prose text-sm">A correlation does not show cause. What a condition does is answered by the comparisons on the Results tab.</p>;
  if (!stage) {
    return <>{note}<Card as="div"><EmptyState icon={ChartScatter} title="No trials yet" body="Correlations are computed from finished trials. Run the scripted stage first, on the Trials tab." /></Card></>;
  }
  const at: ResultsAt = series ? { series_id: series.id } : { stage: stage.stage, repeat: stage.repeat };
  const pick = (value: string) => {
    if (value.startsWith("rounds:")) return setParams({ rounds: value.slice(7) }, { replace: true });
    const [s = "", repeat = "0"] = value.split(".");
    setParams({ stage: s, repeat }, { replace: true });
  };
  return (
    <>
      <div className="flex flex-wrap items-end gap-3">
        <SelectField label="Stage or rounds" value={series ? `rounds:${series.id}` : stageKey(stage)} onChange={(e) => pick(e.target.value)} className="w-full sm:w-72">
          <optgroup label="One stage">{study.stages.map((s) => <option key={stageKey(s)} value={stageKey(s)}>{stageTitle(s)}</option>)}</optgroup>
          {list.some((s) => s.members.length) && <optgroup label="All rounds of a series">{list.filter((s) => s.members.length).map((s) => <option key={s.id} value={`rounds:${s.id}`}>{seriesTitle(s)}</option>)}</optgroup>}
        </SelectField>
        <span className="flex min-h-9 items-center"><DataClassBadge value={stage.data_class} /></span>
        {!stage.blinded && <div className="sm:ml-auto"><Export study={study} at={at} name={`${study.key}-${series ? `${series.stage}-${series.rounds}-rounds` : `${stage.stage}-r${stage.repeat}`}-correlations-${DATA_CLASS[stage.data_class].label.toLowerCase()}.zip`} /></div>}
      </div>
      {note}
      {series && <p className="max-w-prose text-sm text-fg-muted">{ROUNDS_NOTE} Each round is computed by itself.</p>}
      {stage.blinded ? <Closed study={study} stage={stage} /> : <Open key={JSON.stringify(at)} study={study} stage={stage} series={series} at={at} />}
    </>
  );
}

export default function StudyCorrelations() {
  return <StudyPage>{(study) => <CorrelationsTab study={study} />}</StudyPage>;
}
