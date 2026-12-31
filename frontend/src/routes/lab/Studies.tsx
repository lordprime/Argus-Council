import { FlaskConical, Plus } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";

import { CostMeter } from "@/components/lab/CostMeter";
import { LabPage } from "@/components/lab/LabPage";
import { Async, DataTable, Panel, StatCard, Val } from "@/components/lab/parts";
import { Badge, Button, Callout, Card, EmptyState, ErrorState, FormActions, SelectField, Skeleton, StatusPill, TextField } from "@/components/ui";
import { useLabStatus } from "@/features/lab/enabled";
import { count, money, nextStepHref, STAGE_LABEL } from "@/features/lab/logic";
import { useCanWriteLab, useCreateStudy, usePacks, useStudies } from "@/features/lab/queries";
import type { LabStatus, StudySummary } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { relTime } from "@/lib/format";

const WORKER: Record<LabStatus["worker"]["state"], string> = { idle: "Idle", busy: "Running", offline: "Offline" };

function StatusCards() {
  const { data, error, refetch } = useLabStatus();
  if (!data && error) return <Card><ErrorState error={error} title="Could not load the Lab's status" onRetry={() => void refetch()} /></Card>;
  if (!data) return <div aria-hidden className="grid gap-4 md:grid-cols-3">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-28" />)}</div>;
  const { worker, checks, spend } = data;
  return (
    <div className="grid gap-4 md:grid-cols-3">
      <StatCard title="Worker"
        hint={worker.state === "offline" ? <>Stages wait until it is back.{worker.seen_at && ` Last seen ${relTime(worker.seen_at)}.`}</> : "Runs the trials, apart from normal runs."}>
        <p className="text-lg">{WORKER[worker.state]}{worker.state !== "offline" && <span className="text-sm font-normal text-fg-muted">, {worker.busy} of {worker.slots} {worker.slots === 1 ? "slot" : "slots"} in use</span>}</p>
      </StatCard>
      <StatCard title="Spent this month"><CostMeter label="Lab spend this month" spent={spend.month_usd} cap={spend.cap_usd} /></StatCard>
      <StatCard title="Instrument checks" hint={checks.failed.length ? `Failed: ${checks.failed.join(", ")}` : checks.not_run.length ? `${checks.not_run.length} not run on this commit yet` : "All answered on this commit"}>
        <p className="text-lg tabular">
          <Link to="/lab/checks" className="underline decoration-border-strong underline-offset-4 hover:decoration-current">{checks.passed} of {checks.total} pass</Link>
        </p>
      </StatCard>
    </div>
  );
}

/** The stage a study is in, as an icon and a word: draft, blocked, or the stage and how it stands. */
function StageCell({ s }: { s: StudySummary }) {
  if (s.blocked) return <StatusPill status="blocked" />;
  if (!s.stage || s.stage_state === "none") return <StatusPill status="draft" />;
  return <span className="inline-flex flex-wrap items-center gap-1.5"><span className="text-sm">{STAGE_LABEL[s.stage]}</span><StatusPill status={s.stage_state} /></span>;
}

const trialsText = (s: StudySummary) => (s.trials.planned == null ? count(null) : `${count(s.trials.done)} of ${count(s.trials.planned)}`);
const NextStep = ({ s }: { s: StudySummary }) => (
  <Link to={nextStepHref(s)} className="inline-flex items-center max-md:min-h-6 text-accent underline underline-offset-2">{s.blocked ? s.blocked.text : s.next_step.text}</Link>
);

function StudyTable({ studies }: { studies: StudySummary[] }) {
  return (
    <Card as="div" className="overflow-hidden">
      <DataTable caption="Studies" rows={studies} rowKey={(s) => s.id} columns={[
        {
          head: "Study", cell: (s) => (
            <div className="min-w-0">
              <Link to={`/lab/studies/${s.id}/${s.stage ? "trials" : "protocol"}`} className="inline-flex items-center max-md:min-h-6 font-medium hover:underline underline-offset-2">{s.name}</Link>
              <p className="text-xs text-fg-muted max-w-prose">{s.description}</p>
              {/* Phones: the other columns fold in here, so a row never scrolls sideways. */}
              <div className="mt-2 flex flex-col gap-1.5 md:hidden">
                <span className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-fg-muted tabular">
                  <StageCell s={s} />{s.trials.planned != null && <span>{trialsText(s)} trials</span>}{s.cost_usd != null && <span>{money(s.cost_usd)}</span>}
                </span>
                <span className="text-sm"><NextStep s={s} /></span>
              </div>
            </div>
          ),
        },
        { head: "Stage", wide: true, className: "whitespace-nowrap", cell: (s) => <StageCell s={s} /> },
        { head: "Trials", wide: true, align: "right", cell: (s) => <Val>{trialsText(s)}</Val> },
        { head: "Cost", wide: true, align: "right", cell: (s) => <Val>{money(s.cost_usd)}</Val> },
        { head: "Next step", wide: true, className: "min-w-48", cell: (s) => <NextStep s={s} /> },
      ]} />
    </Card>
  );
}

function NewStudy({ onClose }: { onClose: () => void }) {
  const packs = usePacks(true);
  const create = useCreateStudy();
  const navigate = useNavigate();
  const [pack, setPack] = useState("");
  const [name, setName] = useState("");
  const submit = (packName: string) => (e: FormEvent) => {
    e.preventDefault();
    create.mutate({ pack: packName, ...(name.trim() ? { name: name.trim() } : {}) }, { onSuccess: (s) => void navigate(`/lab/studies/${s.id}/protocol`) });
  };
  return (
    <Panel title="New study" description="A study pack holds the design: its conditions, its test data and how it is scored. You get a draft protocol to finish.">
      <Async q={packs} what="the study packs" lines={2}>
        {(list) => {
          const chosen = list.find((p) => p.name === pack) ?? list[0];
          if (!chosen) return <p className="text-sm text-fg-muted">No study packs are installed on this server.</p>;
          return (
            <form onSubmit={submit(chosen.name)} className="flex flex-col gap-4">
              <div className="grid gap-3 sm:grid-cols-2 max-w-3xl">
                <SelectField label="Study pack" value={chosen.name} onChange={(e) => setPack(e.target.value)} hint={`Version ${chosen.version}, key ${chosen.study_key}`}>
                  {list.map((p) => <option key={p.name} value={p.name}>{p.title}</option>)}
                </SelectField>
                <TextField label="Name (optional)" value={name} onChange={(e) => setName(e.target.value)} placeholder={chosen.title} maxLength={200} />
              </div>
              {create.error && <Callout tone="danger" title="The study was not created">{errorMessage(create.error)}</Callout>}
              <FormActions cancel={{ onClick: onClose }}><Button type="submit" variant="primary" loading={create.isPending}>Create study</Button></FormActions>
            </form>
          );
        }}
      </Async>
    </Panel>
  );
}

export default function Studies() {
  const q = useStudies();
  const status = useLabStatus();
  const [adding, setAdding] = useState(false);
  const canWrite = useCanWriteLab();
  const add = canWrite && <Button variant="primary" icon={Plus} onClick={() => setAdding(true)}>New study</Button>;
  return (
    <LabPage title="Studies" description="Experiments with a protocol, a budget and a record."
      badge={status.data?.dirty ? <Badge tone="warning">uncommitted code</Badge> : undefined}
      actions={!adding && q.data?.length ? add : undefined}>
      <StatusCards />
      {adding && <NewStudy onClose={() => setAdding(false)} />}
      <Async q={q} what="the studies">
        {(studies) => studies.length ? <StudyTable studies={studies} /> : !adding && (
          <Card as="div">
            <EmptyState icon={FlaskConical} title="No studies yet"
              body="A study starts from a pack, runs on scripted teams first at no cost, and only then asks a language model." action={add} />
          </Card>
        )}
      </Async>
    </LabPage>
  );
}
