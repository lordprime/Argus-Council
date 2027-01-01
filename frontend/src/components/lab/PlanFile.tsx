// The whole study as one YAML file: which datasets, how many items and rounds, what to record and what
// to correlate. The text is checked while it is written, and the summary beside it says what it amounts to.

import { CheckCircle2, Download, Loader2, Upload } from "lucide-react";
import { useId, useRef, useState, type ChangeEvent } from "react";

import { Badge, Button, Callout, SelectField } from "@/components/ui";
import { useDebouncedValue } from "@/components/ui/patterns";
import { downloadText } from "@/features/insights/logic";
import { caretAt, planProblems, plural, sortProblems } from "@/features/lab/logic";
import { useCanWriteLab, useDownloadPlan, usePlan, usePlanCheck, usePlanExamples, useSavePlan } from "@/features/lab/queries";
import type { Plan, PlanProblem, Study } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { toast } from "@/stores/toast";

import { Async, Panel } from "./parts";
import { PlanEditor, type PlanEditorHandle } from "./PlanEditor";
import { PlanReport } from "./PlanReport";

const MAX_FILE = 1_000_000;

function Problems({ id, problems, onGo }: { id: string; problems: PlanProblem[]; onGo: (p: PlanProblem) => void }) {
  return (
    <div id={id} className="rounded-lg border border-border bg-danger-subtle p-3 text-sm">
      <p className="font-semibold">{plural(problems.length, "problem")} to fix</p>
      <ul className="mt-1 flex max-h-56 flex-col gap-1 overflow-y-auto">
        {problems.map((p, i) => (
          <li key={i} className="flex flex-wrap items-baseline gap-x-2">
            {p.line != null
              ? <button type="button" onClick={() => onGo(p)} className="min-h-6 font-medium text-accent underline underline-offset-2">Line {p.line}<span className="sr-only">: go to it</span></button>
              : <span className="font-medium">The file</span>}
            <span className="min-w-0 wrap-break-word">{p.path && <span className="font-mono text-xs">{p.path}: </span>}{p.text}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** A text that would take the place of the one in the editor, waiting for a yes. */
interface Offer { from: string; text: string }

function Editor({ study, plan }: { study: Study; plan: Plan }) {
  const canWrite = useCanWriteLab();
  const locked = Boolean(plan.frozen_at) || !canWrite;
  const [draft, setText] = useState(plan.text);
  // A plan saved elsewhere (the JSON editor, another window) shows here, unless there are changes to lose.
  const [base, setBase] = useState(plan.text);
  if (base !== plan.text) {
    setBase(plan.text);
    if (draft === base) setText(plan.text);
  }
  const text = locked ? plan.text : draft;
  const [offer, setOffer] = useState<Offer | null>(null);
  const [example, setExample] = useState("");
  const settled = useDebouncedValue(text, 500);
  const dirty = text !== plan.text;
  const check = usePlanCheck(study.id, settled, !locked && settled !== plan.text && Boolean(settled.trim()));
  const save = useSavePlan(study.id);
  const saved = useDownloadPlan(study.id);
  const examples = usePlanExamples(!locked).data?.filter((e) => e.study_key === study.key) ?? [];
  const editor = useRef<PlanEditorHandle>(null);
  const file = useRef<HTMLInputElement>(null);
  const listId = useId();

  const refused = save.variables === text ? planProblems(save.error) : [];
  const checked = dirty && settled !== plan.text ? check.data : undefined;
  const checking = dirty && (settled !== text || check.isPlaceholderData || (check.isFetching && !check.data));
  const problems = sortProblems(refused.length ? refused : checked?.problems ?? []);
  const report = dirty ? checked?.report : plan.report;
  const name = `${study.key}-plan.yaml`;

  const change = (next: string) => { setText(next); setOffer(null); };
  /** Nobody loses a text they wrote: replacing one asks first. */
  const replace = (next: Offer) => { if (!text.trim() || next.text === text) change(next.text); else setOffer(next); };
  const goTo = (p: PlanProblem) => editor.current?.goTo(caretAt(text, p.line!, p.column), p.line!);
  const upload = async (e: ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    e.target.value = ""; // the same file can be picked again after a change
    if (!f) return;
    if (f.size > MAX_FILE) return toast({ tone: "danger", title: "The file is too large", body: "A plan is a text file of a few pages." });
    replace({ from: f.name, text: await f.text() });
  };
  const download = () => dirty ? downloadText(name, text, "text/yaml")
    : saved.mutate(name, { onError: (e) => toast({ tone: "danger", title: "The plan was not downloaded", body: errorMessage(e) }) });

  return (
    <div className="flex min-w-0 flex-col gap-4">
      {!locked && (
        <div className="flex flex-wrap items-end gap-3">
          <SelectField label="Start from an example" value={example} disabled={!examples.length} className="w-full sm:w-72"
            onChange={(e) => { const x = examples.find((o) => o.name === e.target.value); setExample(""); if (x) replace({ from: x.title, text: x.text }); }}>
            <option value="">{examples.length ? "Pick one" : "None for this study"}</option>
            {examples.map((e) => <option key={e.name} value={e.name}>{e.title}</option>)}
          </SelectField>
          <input ref={file} type="file" accept=".yaml,.yml,text/yaml,application/yaml" className="sr-only" tabIndex={-1} aria-label="Plan file to upload" onChange={(e) => void upload(e)} />
          <Button icon={Upload} onClick={() => file.current?.click()}>Upload a file</Button>
          <Button icon={Download} loading={saved.isPending} onClick={download}>Download</Button>
        </div>
      )}
      {offer && (
        <Callout tone="warning" title={`Replace the text with ${offer.from}?`}>
          <p>What is in the editor now is lost{dirty ? ", with the changes that are not saved" : " from this page. The saved draft stays until you save"}.</p>
          <div className="mt-2 flex flex-wrap gap-2">
            <Button size="sm" variant="primary" onClick={() => change(offer.text)}>Replace the text</Button>
            <Button size="sm" onClick={() => setOffer(null)}>Keep my text</Button>
          </div>
        </Callout>
      )}
      <div className="grid min-w-0 items-start gap-4 xl:grid-cols-2">
        <div className="flex min-w-0 flex-col gap-3">
          <PlanEditor ref={editor} value={text} onChange={change} readOnly={locked} problemLines={new Set(problems.flatMap((p) => (p.line == null ? [] : [p.line])))} describedBy={problems.length ? listId : undefined} />
          <p role="status" className="flex min-h-5 items-center gap-1.5 text-xs text-fg-muted">
            {locked ? (plan.frozen_at ? "The protocol is frozen, so its plan cannot be changed." : "You can read this plan. Changing it needs an account that may write.")
              : !dirty ? "This is the saved draft."
                : checking ? <><Loader2 className="size-3.5 animate-spin" aria-hidden />Checking the text</>
                  : check.error && !refused.length ? <span className="text-danger">The text could not be checked. {errorMessage(check.error)}</span>
                    : problems.length ? `Not saved. ${plural(problems.length, "problem")} to fix.`
                      : <><CheckCircle2 className="size-3.5 text-success" aria-hidden />No problems found. Not saved yet.</>}
          </p>
          {problems.length > 0 && <Problems id={listId} problems={problems} onGo={goTo} />}
          {save.error && save.variables === text && !refused.length && <Callout tone="danger" title="The plan was not saved">{errorMessage(save.error)}</Callout>}
          <div className="flex flex-wrap gap-2">
            {locked ? <Button icon={Download} loading={saved.isPending} onClick={download}>Download</Button> : (
              <>
                <Button variant="primary" loading={save.isPending} disabled={!dirty || !text.trim()} onClick={() => save.mutate(text, { onSuccess: (p) => { setText(p.text); toast({ tone: "success", title: "Plan saved as the draft protocol" }); } })}>Save as draft</Button>
                {dirty && <Button variant="ghost" onClick={() => change(plan.text)}>Go back to the saved draft</Button>}
              </>
            )}
          </div>
        </div>
        <section aria-label="What the plan amounts to" className="min-w-0">
          <h3 className="mb-2 flex flex-wrap items-center gap-2 text-base font-semibold">What it amounts to{dirty && report && <Badge>not saved</Badge>}</h3>
          {report ? <PlanReport report={report} /> : <p className="text-sm text-fg-muted">{checking ? "Checking the text." : "The summary comes back once the problems are fixed."}</p>}
        </section>
      </div>
    </div>
  );
}

export function PlanFile({ study }: { study: Study }) {
  const q = usePlan(study.id);
  return (
    <Panel title="Plan file" description="The whole study in one YAML file: datasets, items, rounds, caps, what to record and what to correlate. Saving it makes the draft protocol.">
      <Async q={q} what="the plan file" lines={5}>
        {(plan) => <Editor study={study} plan={plan} />}
      </Async>
    </Panel>
  );
}
