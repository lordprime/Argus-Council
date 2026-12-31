import { CheckCircle2, CircleDashed, ListChecks, XCircle } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";

import { ForestPlot, type ForestRow } from "@/components/insights/statsCharts";
import { DataClassBadge } from "@/components/lab/DataClassBadge";
import { LabChartCard } from "@/components/lab/LabChartCard";
import { Async, Panel } from "@/components/lab/parts";
import { StageMonitor, StagePicker, usePickedStage } from "@/components/lab/StageMonitor";
import { StartControl } from "@/components/lab/StartStage";
import { StudyPage } from "@/components/lab/StudyPage";
import { Badge, Button, Callout, Card, EmptyState, FormActions, TextArea } from "@/components/ui";
import { finite } from "@/features/insights/logic";
import { count, groupResults, isRate, modelName, NONE, percent, pValue, shortHash, signedPoints, stageTitle, VOID_GLOSS } from "@/features/lab/logic";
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
  finite(r.ci_low) && finite(r.ci_high) ? `${f(Math.min(r.ci_low, r.ci_high))} to ${f(Math.max(r.ci_low, r.ci_high))}` : NONE;

/** An axis with zero in the middle for differences, wide enough for every interval. */
function domainOf(rows: ResultRow[], rate: boolean): [number, number] {
  if (rate) return [0, 1];
  const far = Math.max(0.05, ...rows.flatMap((r) => [r.estimate, r.ci_low, r.ci_high]).filter(finite).map(Math.abs));
  const edge = Math.min(1, [0.1, 0.25, 0.5, 1].find((e) => e >= far) ?? 1);
  return [-edge, edge];
}

function Contrast({ group, study, res }: { group: ReturnType<typeof groupResults>[number]; study: Study; res: Results }) {
  const rate = isRate(group);
  const fmt = rate ? percent : signedPoints;
  const rows: ForestRow[] = group.rows.map((r) => ({
    label: r.data_class === "scripted" && !/scripted/i.test(modelName(r.model_key)) ? `${modelName(r.model_key)} (scripted)` : modelName(r.model_key),
    value: r.estimate, lo: r.ci_low, hi: r.ci_high, n: r.n ?? undefined,
    note: finite(r.p_adjusted) ? `corrected p ${pValue(r.p_adjusted)}` : undefined,
  }));
  const methods = [...new Set(group.rows.map((r) => r.method).filter(Boolean))].join("; ");
  const title = group.label || group.contrast;
  return (
    <LabChartCard title={title} dataClass={res.data_class} rowClass={group.rows.map((r) => r.data_class)}
      summary={rate ? "Share of units with a 95% interval, one row per model." : "Difference between the two conditions, with a 95% interval, one row per model. The dashed line marks no difference."}
      source={`Argus Lab, ${study.key}, ${stageTitle(res).toLowerCase()} stage, trial set ${shortHash(group.rows[0]?.trial_set_hash)}`}
      table={{
        columns: ["Model", rate ? "Rate" : "Difference", "95% interval", "p", "Corrected p", "Units"],
        rows: group.rows.map((r) => [modelName(r.model_key), finite(r.estimate) ? fmt(r.estimate) : NONE, intervalText(r, fmt), pValue(r.p_value), pValue(r.p_adjusted), count(r.n)]),
      }}>
      <ForestPlot rows={rows} label={`${title}. Estimate and 95% interval for each model.`} domain={domainOf(group.rows, rate)} reference={rate ? undefined : 0} format={fmt} missing={NONE} />
      <ul className="flex flex-col gap-1 text-xs text-fg-muted">
        {group.rows.map((r) => (
          <li key={r.id} className="flex flex-wrap items-center gap-x-2">
            {finite(r.p_adjusted) || finite(r.p_value) ? <span className="tabular">p {pValue(r.p_value)}{finite(r.p_adjusted) && `, corrected ${pValue(r.p_adjusted)}`}</span> : <span>No test for this row.</span>}
            <Link className="inline-flex min-h-6 items-center text-accent underline underline-offset-2"
              to={`/lab/studies/${study.id}/trials?${new URLSearchParams({ stage: res.stage, repeat: String(res.repeat), model: r.model_key, list: "1" })}`}>
              Open the trials behind {modelName(r.model_key)}
            </Link>
            {r.data_class !== res.data_class && <DataClassBadge value={r.data_class} />}
          </li>
        ))}
      </ul>
      <p className="text-xs text-fg-subtle">{methods && `${methods}. `}Trial set <span className="font-mono">{shortHash(group.rows[0]?.trial_set_hash)}</span></p>
    </LabChartCard>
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
  const voids = res.void_share.filter((v) => finite(v.share) && v.share > VOID_LIMIT);
  const groups = groupResults(res.results);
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
          {voids.map((v) => `${v.condition}: ${percent(v.share)}`).join(", ")}. {VOID_GLOSS}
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
        <div className="flex min-w-0 flex-col gap-4">{groups.map((g) => <Contrast key={`${g.kind}:${g.contrast}`} group={g} study={study} res={res} />)}</div>
        <div className="min-w-0 lg:sticky lg:top-16"><Trust items={res.trust} /></div>
      </div>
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
      <StagePicker study={study} stage={stage} onPick={pick} />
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
