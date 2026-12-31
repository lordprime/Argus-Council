import { CheckCircle2, CircleDashed, ListChecks, XCircle } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";

import { ForestPlot, type ForestRow } from "@/components/insights/statsCharts";
import { DataClassBadge } from "@/components/lab/DataClassBadge";
import { LabChartCard } from "@/components/lab/LabChartCard";
import { ExportButton } from "@/components/lab/ExportButton";
import { Async, Disclose, Panel } from "@/components/lab/parts";
import { StageMonitor, StagePicker, usePickedStage } from "@/components/lab/StageMonitor";
import { StartControl } from "@/components/lab/StartStage";
import { StudyPage } from "@/components/lab/StudyPage";
import { Badge, Button, Callout, Card, EmptyState, FormActions, TextArea } from "@/components/ui";
import { finite } from "@/features/insights/logic";
import {
  armMean, armsOf, count, coverage, groupResults, isRate, modelName, NONE, percent, pValue, rowNotes, sentence, shortHash, signedPoints, stageTitle, VOID_GLOSS,
} from "@/features/lab/logic";
import { useComputeResults, useResults, useUnblind } from "@/features/lab/queries";
import type { ResultRow, Results, StageInfo, Study, TrustItem } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { toast } from "@/stores/toast";

const VOID_LIMIT = 0.02;

// ------------------------------------------------------------------ closed during a confirmatory stage
function OpenEarly({ study, stage }: { study: Study; stage: StageInfo }) {
  const unblind = useUnblind(study.id);
  const [asking, setAsking] = useState(false);
  const [reason, setReason] = useState("");
  const [tried, setTried] = useState(false);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setTried(true);
    if (reason.trim()) unblind.mutate({ stage: stage.stage, reason: reason.trim() }, { onSuccess: () => toast({ tone: "info", title: "Results opened early", body: "A deviation was recorded." }) });
  };
  if (!asking) return <div><Button onClick={() => setAsking(true)}>Open results early</Button></div>;
  return (
    <form onSubmit={submit} noValidate className="flex max-w-2xl flex-col gap-3">
      <TextArea label="Why do they need to open now" value={reason} onChange={(e) => setReason(e.target.value)} required
        hint="This is recorded as a dated deviation and prints in the evidence bundle." error={tried && !reason.trim() ? "Give the reason." : undefined} />
      {unblind.error && <Callout tone="danger" title="The results stayed closed">{errorMessage(unblind.error)}</Callout>}
      <FormActions cancel={{ label: "Keep closed", onClick: () => setAsking(false) }}>
        <Button type="submit" variant="danger" loading={unblind.isPending}>Open and record a deviation</Button>
      </FormActions>
    </form>
  );
}

function Closed({ study, stage }: { study: Study; stage: StageInfo }) {
  return (
    <>
      <StageMonitor stage={stage} />
      <Panel title="Results are closed until the stage is complete"
        description="Watching estimates while trials still arrive makes it tempting to stop at a lucky moment, which would spoil the test.">
        <p className="text-sm tabular">{stage.state === "running" ? `${count(stage.planned - stage.done - stage.void)} trials to go.` : `The stage is stopped with ${count(stage.planned - stage.done - stage.void)} trials left. Continue it from the Trials tab.`}</p>
        <OpenEarly study={study} stage={stage} />
      </Panel>
    </>
  );
}

// ------------------------------------------------------------------ estimates
const intervalText = (r: ResultRow, f: (v: number) => string) =>
  finite(r.ci_low) && finite(r.ci_high) ? `${f(Math.min(r.ci_low, r.ci_high)).replace(" pts", "")} to ${f(Math.max(r.ci_low, r.ci_high))}` : NONE;

/** An axis with zero in the middle for differences, wide enough for every interval. */
function domainOf(rows: ResultRow[]): [number, number] {
  const far = Math.max(0.05, ...rows.flatMap((r) => [r.estimate, r.ci_low, r.ci_high]).filter(finite).map(Math.abs));
  const edge = Math.min(1, [0.1, 0.25, 0.5, 1].find((e) => e >= far) ?? 1);
  return [-edge, edge];
}

type Group = ReturnType<typeof groupResults>[number];
const rowModel = (r: ResultRow) => `${modelName(r.model_key)}${r.data_class === "scripted" && !/scripted/i.test(modelName(r.model_key)) ? " (scripted)" : ""}`;

/** Links from a number to the trials it was computed from. */
function trialsHref(study: Study, res: Results, r: ResultRow, arm?: string) {
  const q = new URLSearchParams({ stage: res.stage, repeat: String(res.repeat), model: r.model_key, ...(arm ? { arm } : {}), list: "1" });
  return `/lab/studies/${study.id}/trials?${q}`;
}
const LINK = "inline-flex min-h-6 items-center text-accent underline underline-offset-2";

/** One comparison of two conditions: a row per model, and the same for a null result as for any other. */
function Contrast({ group, study, res }: { group: Group; study: Study; res: Results }) {
  const { rows } = group;
  const arms = armsOf(rows);
  const { head, note } = coverage(rows);
  const forest: ForestRow[] = rows.map((r) => ({
    label: rowModel(r), value: r.estimate, lo: r.ci_low, hi: r.ci_high, n: r.n ?? undefined,
    note: finite(r.p_adjusted) ? `corrected p ${pValue(r.p_adjusted)}` : undefined,
  }));
  return (
    <LabChartCard title={group.label} dataClass={res.data_class} rowClass={rows.map((r) => r.data_class)}
      summary={`${arms.length === 3 ? "Share of units, less the share in which the two placebos differ from each other," : `Difference${arms.length === 2 ? `, ${arms[0]} minus ${arms[1]},` : " between the two conditions"}`} with its ${head}. The dashed line marks no difference. ${note}`.trim()}
      source={`Argus Lab, ${study.key}, ${stageTitle(res).toLowerCase()} stage, trial set ${shortHash(rows[0]?.trial_set_hash)}`}
      table={{
        columns: ["Model", ...arms, "Difference", head, "p", "Corrected p", "Units"],
        rows: rows.map((r) => [rowModel(r), ...arms.map((a) => percent(armMean(r, a))), signedPoints(r.estimate), intervalText(r, signedPoints), pValue(r.p_value), pValue(r.p_adjusted), count(r.n)]),
      }}>
      <ForestPlot rows={forest} label={`${group.label}. Estimate and interval for each model.`} domain={domainOf(rows)} reference={0} format={signedPoints} missing={NONE} />
      <ul className="divide-y divide-border border-t border-border text-xs text-fg-muted">
        {rows.map((r) => (
          <li key={r.id} className="flex flex-col gap-0.5 py-2">
            <span className="flex flex-wrap items-center gap-x-2">
              <span className="font-medium text-fg">{rowModel(r)}</span>
              {r.data_class !== res.data_class && <DataClassBadge value={r.data_class} />}
              {finite(r.estimate) ? (
                <span className="tabular">
                  {arms.some((a) => armMean(r, a) != null) && `${arms.map((a) => `${a} ${percent(armMean(r, a))}`).join(", ")}. `}
                  {finite(r.p_value) ? `p ${pValue(r.p_value)}${finite(r.p_adjusted) ? `, corrected ${pValue(r.p_adjusted)}` : ""}.` : "No test for this row."}
                </span>
              ) : <span>No estimate.</span>}
              <Link className={LINK} to={trialsHref(study, res, r)}>Open its trials<span className="sr-only">: the trials behind {rowModel(r)}, {group.label}</span></Link>
            </span>
            {rowNotes(r, signedPoints).map((n) => <span key={n} className="max-w-prose">{n}</span>)}
          </li>
        ))}
      </ul>
      <Method rows={rows} />
    </LabChartCard>
  );
}

/** The rate or share of each condition by itself, for one outcome. */
function Rates({ group, study, res }: { group: Group; study: Study; res: Results }) {
  const { rows } = group;
  const several = new Set(rows.map((r) => r.model_key)).size > 1;
  // One condition alone, or a rate the study defines on several: then the page links to all of its trials.
  const armOf = (r: ResultRow) => (r.kind === "rate" || r.kind === "share" ? String((r.detail?.arms as unknown[] | undefined)?.[0] ?? r.label) : "All conditions");
  const name = (r: ResultRow) => (several ? `${armOf(r)}, ${rowModel(r)}` : armOf(r));
  const { head } = coverage(rows);
  return (
    <LabChartCard title={group.label} dataClass={res.data_class} rowClass={rows.map((r) => r.data_class)}
      summary={`${rows[0]!.kind === "trigger_rate" || rows[0]!.kind === "noise_floor" ? "Share of units" : "Each condition alone"}, with its ${head}. ${several ? "" : `${rowModel(rows[0]!)}. `}To compare two conditions, read the comparisons above.`}
      source={`Argus Lab, ${study.key}, ${stageTitle(res).toLowerCase()} stage, trial set ${shortHash(rows[0]?.trial_set_hash)}`}
      table={{ columns: ["Condition", "Value", head, "Units"], rows: rows.map((r) => [name(r), percent(r.estimate), intervalText(r, percent), count(r.n)]) }}>
      <ForestPlot rows={rows.map((r) => ({ label: name(r), value: r.estimate, lo: r.ci_low, hi: r.ci_high, n: r.n ?? undefined }))}
        label={`${group.label}. Value and interval for each condition.`} domain={[0, 1]} format={percent} missing={NONE} />
      <p className="flex flex-wrap items-center gap-x-3 text-xs text-fg-muted">Open the trials of{rows.map((r) => <Link key={r.id} className={LINK} to={trialsHref(study, res, r, armOf(r) === "All conditions" ? undefined : armOf(r))}>{name(r)}</Link>)}</p>
      <Method rows={rows} />
    </LabChartCard>
  );
}

function Method({ rows }: { rows: ResultRow[] }) {
  const text = [...new Set(rows.map((r) => r.method).filter(Boolean))].join("; ");
  return (
    <details className="group text-xs text-fg-subtle">
      <Disclose>Method and trial set</Disclose>
      <p className="mt-1 max-w-prose">{text && `${sentence(text)}. `}Trial set <span className="font-mono break-all">{shortHash(rows[0]?.trial_set_hash)}</span>, the hash of the trials these numbers were computed from.</p>
    </details>
  );
}

const TRUST = {
  yes: { icon: CheckCircle2, tone: "success", word: "yes" },
  no: { icon: XCircle, tone: "danger", word: "no" },
  pending: { icon: CircleDashed, tone: "neutral", word: "pending" },
} as const;

function Trust({ items }: { items: TrustItem[] }) {
  return (
    <Panel title="Can this result be trusted?" description="Read this with the estimate. A number is only as good as the way it was made.">
      <ul className="divide-y divide-border">
        {items.map((t) => {
          const s = TRUST[t.state];
          return (
            <li key={t.key} className="flex items-start justify-between gap-3 py-2 text-sm">
              <span className="min-w-0">{t.label}{t.detail && <span className="block text-xs text-fg-muted wrap-break-word">{t.detail}</span>}</span>
              <Badge tone={s.tone}><s.icon className="size-3" aria-hidden />{s.word}</Badge>
            </li>
          );
        })}
      </ul>
    </Panel>
  );
}

function Estimates({ study, stage, res }: { study: Study; stage: StageInfo; res: Results }) {
  const compute = useComputeResults(study.id);
  const run = () => compute.mutate({ stage: res.stage, repeat: res.repeat }, { onError: (e) => toast({ tone: "danger", title: "The results were not computed", body: errorMessage(e) }) });
  const models = new Set(res.void_share.map((v) => v.model_key)).size;
  const voids = res.void_share.filter((v) => finite(v.share) && v.share > VOID_LIMIT);
  const groups = groupResults(res.results);
  const of = (test: (g: Group) => boolean) => groups.filter(test).map((g) => {
    const Chart = isRate(g) ? Rates : Contrast;
    return <Chart key={`${g.kind}:${g.contrast}`} group={g} study={study} res={res} />;
  });
  const main = (g: Group) => g.kind === "primary";
  const lead = groups.some(main) ? main : () => true;
  const more = groups.some((g) => !lead(g));
  if (!groups.length) {
    return (
      <Card as="div">
        <EmptyState icon={ListChecks} title={stage.done ? "Not computed yet" : "No finished trials yet"}
          body={stage.done ? "The trials are stored. Computing reads them and writes one row per comparison." : "Results can be computed once trials finish."}
          action={stage.done > 0 && <Button variant="primary" loading={compute.isPending} onClick={run}>Compute results</Button>} />
      </Card>
    );
  }
  return (
    <>
      {voids.length > 0 && (
        <Callout tone="warning" title={`Over 2% of trials are void in ${voids.length === 1 ? "one condition" : `${voids.length} conditions`}`}>
          {voids.map((v) => `${v.condition}${models > 1 && v.model_key ? `, ${modelName(v.model_key)}` : ""}: ${percent(v.share)}`).join(", ")}. {VOID_GLOSS}
        </Callout>
      )}
      {!res.complete && (
        <Callout tone="warning" title="Part of the stage is missing">These estimates use {count(stage.done)} of {count(stage.planned)} trials. Missing trials are not filled in.</Callout>
      )}
      {res.stale && (
        <Callout tone="warning" title="The trials changed after this was computed" action={<Button size="sm" loading={compute.isPending} onClick={run}>Compute again</Button>}>
          The numbers below describe the earlier set of trials.
        </Callout>
      )}
      <div className="grid items-start gap-4 lg:grid-cols-2">
        <div className="flex min-w-0 flex-col gap-4">{of(lead)}</div>
        <div className="min-w-0 lg:sticky lg:top-16"><Trust items={res.trust} /></div>
      </div>
      {more && <div className="grid items-start gap-4 lg:grid-cols-2">{of((g) => !lead(g))}</div>}
    </>
  );
}

function NoModelResults({ study }: { study: Study }) {
  return (
    <Panel title="No model results yet" description="The next step is the scripted stage: the full design with known behaviour. It gives the baseline that models are compared with.">
      <StartControl study={study} stage="scripted" units={null} cap={null} />
    </Panel>
  );
}

function ResultsTab({ study }: { study: Study }) {
  const [stage, pick] = usePickedStage(study);
  // While a stage's results are closed the page does not even ask for them.
  const closed = Boolean(stage?.blinded);
  const q = useResults(study.id, closed ? undefined : stage?.stage, stage?.repeat ?? 0);
  if (!stage) return <NoModelResults study={study} />;
  return (
    <>
      <StagePicker study={study} stage={stage} onPick={pick} actions={!closed && <ExportButton study={study} stage={stage} />} />
      {closed ? <Closed study={study} stage={stage} /> : (
        <Async q={q} what="the results" lines={6}>
          {(res) => (res.blinded ? <Closed study={study} stage={stage} /> : <Estimates study={study} stage={stage} res={res} />)}
        </Async>
      )}
      {!closed && study.stages.every((s) => s.data_class === "scripted") && stage.state === "complete" && (
        <p className="text-sm text-fg-muted">No model results yet: everything here comes from scripted teams. <Link to={`/lab/studies/${study.id}/trials`} className="text-accent underline underline-offset-2">Run the smoke stage</Link> to measure the cost of a trial with a model.</p>
      )}
    </>
  );
}

export default function StudyResults() {
  return <StudyPage>{(study) => <ResultsTab study={study} />}</StudyPage>;
}
