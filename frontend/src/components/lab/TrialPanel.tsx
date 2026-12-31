// One trial in place: what it was, how each attempt went, and the way to its full run.

import { ArrowUpRight, X } from "lucide-react";

import { Button, ButtonLink, StatusPill } from "@/components/ui";
import { count, modelName, money, NONE, scoreList, seedText, STATE_WORD, unitLabel } from "@/features/lab/logic";
import { useTrial } from "@/features/lab/queries";
import type { TrialDetail } from "@/features/lab/types";
import { relTime } from "@/lib/format";

import { DataClassBadge } from "./DataClassBadge";
import { Async, DataTable, Disclose, Facts, Hash, Panel, Val } from "./parts";

function Body({ t }: { t: TrialDetail }) {
  const scores = scoreList(t.scores);
  return (
    <>
      <Facts items={[
        { label: "State", value: <span className="inline-flex flex-wrap items-center gap-2"><StatusPill status={STATE_WORD[t.state]} />{t.failure && <span>Counted as a failure: {t.failure.replace(/_/g, " ")}</span>}</span> },
        { label: "Condition", value: t.arm },
        { label: "Model", value: <span className="break-all">{modelName(t.model_key)}</span> },
        { label: "Seeds", value: <span className="tabular">Trial {seedText(t.seed)}, data {seedText(t.data_seed)}</span> },
        { label: "Cost", value: <span className="tabular"><Val>{money(t.cost_usd)}</Val></span> },
        { label: "Row hash", value: <Hash value={t.row_hash} n={16} /> },
        {
          label: "Scores",
          value: scores.length ? <span className="flex flex-wrap gap-x-4">{scores.map((s) => <span key={s.metric}>{s.metric.replace(/_/g, " ")} <span className="tabular font-medium"><Val none="not defined for this trial">{count(s.value)}</Val></span></span>)}</span>
            : <span className="text-fg-muted">{t.state === "done" ? "Closed until the stage is complete." : t.state === "void" ? "None. A void trial has no answer to score." : "None yet."}</span>,
        },
      ]} />
      {t.attempts_log.length > 0 && (
        <DataTable caption="Attempts" rows={t.attempts_log} rowKey={(a) => String(a.number)} columns={[
          { head: "Attempt", cell: (a) => <span className="tabular">{a.number}</span> },
          { head: "Outcome", cell: (a) => <>{(a.outcome ?? NONE).replace(/_/g, " ")}{a.category && <span className="block text-xs text-fg-muted">{a.category.replace(/_/g, " ")}</span>}</> },
          { head: "Error", cell: (a) => a.error ? <span className="wrap-break-word">{a.error}</span> : <Val none="no error">{NONE}</Val> },
          { head: "Answered by", wide: true, cell: (a) => a.served_models.join(", ") || <Val>{NONE}</Val> },
          { head: "Cost", align: "right", cell: (a) => <Val>{money(a.cost_usd)}</Val> },
          { head: "Ended", wide: true, cell: (a) => (a.finished_at ? relTime(a.finished_at) : <Val>{NONE}</Val>) },
        ]} />
      )}
      {t.output && (
        <details className="group text-sm">
          <Disclose className="font-medium">Raw output</Disclose>
          <pre tabIndex={0} role="region" aria-label="Raw output" className="mt-2 max-h-80 overflow-auto rounded-md bg-surface-2 p-3 font-mono text-xs whitespace-pre-wrap wrap-break-word">{t.output}</pre>
        </details>
      )}
    </>
  );
}

export function TrialPanel({ trialId, onClose }: { trialId: string; onClose: () => void }) {
  const q = useTrial(trialId);
  const t = q.data;
  return (
    <Panel id="trial" title={t ? `Trial ${unitLabel(t.unit)}, condition ${t.arm}` : "Trial"}
      description={t && !t.run_id ? (t.data_class === "scripted" ? "Scripted trials do not start a council, so there is no run to open."
        : t.state === "done" ? "This trial kept no run to open. Its output is below." : `There is no run to open: the trial is ${STATE_WORD[t.state]}.`) : undefined}
      actions={<>
        {t && <DataClassBadge value={t.data_class} />}
        {t?.run_id && <ButtonLink size="sm" icon={ArrowUpRight} to={`/runs/${t.run_id}`}>Open run</ButtonLink>}
        <Button size="sm" variant="ghost" icon={X} onClick={onClose}>Close</Button>
      </>}>
      <Async q={q} what="the trial">{(d) => <Body t={d} />}</Async>
    </Panel>
  );
}
