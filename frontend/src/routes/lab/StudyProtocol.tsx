import { ChevronRight, Lock, Pencil } from "lucide-react";
import { useState, type FormEvent } from "react";

import { FreezeDialog } from "@/components/lab/FreezeDialog";
import { ManifestValue, ManifestView } from "@/components/lab/ManifestView";
import { Async, DataTable, Facts, Hash, Panel } from "@/components/lab/parts";
import { PlanFile } from "@/components/lab/PlanFile";
import { Anchors, Deviations } from "@/components/lab/records";
import { StudyPage } from "@/components/lab/StudyPage";
import { Badge, Button, Callout, FormActions, TextArea, TextField } from "@/components/ui";
import { manifestErrors, money, plural } from "@/features/lab/logic";
import { useCanWriteLab, useProtocol, useSaveProtocol, useUpdateStudy } from "@/features/lab/queries";
import type { Protocol, Study } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { toast } from "@/stores/toast";

const day = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

function PilotList({ values }: { values: string[] }) {
  return (
    <ul aria-label="Values to fill" className="mt-1 flex flex-wrap gap-x-4 gap-y-0.5 font-mono text-xs">
      {values.map((v) => <li key={v} className="break-all">{v}</li>)}
    </ul>
  );
}

function ProtocolRecord({ study, protocol: p, onFreeze }: { study: Study; protocol: Protocol; onFreeze: () => void }) {
  const left = p.pilot_values.length;
  const canWrite = useCanWriteLab();
  return (
    <Panel title={p.frozen_at ? "Frozen protocol" : "Draft protocol"}
      description={p.frozen_at ? "This is what the confirmatory stage runs. It cannot be edited; a change is recorded as a deviation."
        : "Finish it with what the pilot shows, then freeze it. The confirmatory stage needs a frozen protocol."}
      actions={!p.frozen_at && left === 0 && canWrite && <Button variant="primary" icon={Lock} onClick={onFreeze}>Freeze protocol</Button>}>
      {!p.frozen_at && left > 0 && (
        <Callout tone="warning" title={`${plural(left, "value")} to fill before it can be frozen`}>
          The pilot supplies these. They are marked PILOT in the protocol.<PilotList values={p.pilot_values} />
        </Callout>
      )}
      <Facts items={[
        { label: "Version", value: `v${p.version}, ${p.frozen_at ? `frozen ${day(p.frozen_at)}` : "draft"}` },
        { label: "Study key", value: <span className="font-mono text-xs">{study.key}</span> },
        { label: "Protocol hash", value: p.sha256 ? <span className="font-mono text-xs break-all">{p.sha256}</span> : <span className="text-fg-muted">Set at the freeze</span> },
        ...(p.frozen_at ? [
          { label: "Code commit", value: <Hash value={p.commit} n={40} /> },
          { label: "Container image", value: <Hash value={p.image_digest} n={71} /> },
          { label: "Dependencies", value: <Hash value={p.deps_hash} n={16} /> },
          ...(p.anchor ? [{ label: "Anchor at the freeze", value: <span className="break-all">{p.anchor}</span> }] : []),
        ] : []),
      ].map((i) => ({ ...i, value: <span className="break-all">{i.value}</span> }))} />
    </Panel>
  );
}

function StudyCap({ study }: { study: Study }) {
  const save = useUpdateStudy(study.id);
  const [text, setText] = useState(study.cap_usd == null ? "" : String(study.cap_usd));
  const value = text.trim() ? Number(text) : null;
  const bad = value != null && !(Number.isFinite(value) && value > 0);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!bad) save.mutate({ cap_usd: value }, { onSuccess: () => toast({ tone: "success", title: value == null ? "Study cap removed" : `Study cap set to ${money(value)}` }) });
  };
  return (
    <Panel title="Study cap" description="The most this study may spend over all its stages. The worker sets aside the worst case before each trial, so it cannot overshoot.">
      <form onSubmit={submit} className="flex flex-wrap items-start gap-3">
        <TextField label="Cap, USD" inputMode="decimal" className="w-44" value={text} onChange={(e) => setText(e.target.value)} error={bad ? "Enter an amount above 0." : undefined} />
        <Button type="submit" className="mt-6" loading={save.isPending} disabled={bad || value === study.cap_usd}>Save cap</Button>
      </form>
      {save.error && <Callout tone="danger" title="The cap was not saved">{errorMessage(save.error)}</Callout>}
    </Panel>
  );
}

function Editor({ studyId, protocol, onDone }: { studyId: string; protocol: Protocol; onDone: () => void }) {
  const save = useSaveProtocol(studyId);
  const [text, setText] = useState(() => JSON.stringify(protocol.manifest, null, 2));
  const [syntax, setSyntax] = useState<string | null>(null);
  const errors = manifestErrors(save.error);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.reset();
    let manifest: unknown;
    try {
      manifest = JSON.parse(text);
    } catch (err) {
      setSyntax(`This is not valid JSON. ${errorMessage(err)}`);
      return;
    }
    if (typeof manifest !== "object" || manifest === null || Array.isArray(manifest)) {
      setSyntax("The protocol has to be one JSON object.");
      return;
    }
    setSyntax(null);
    save.mutate(manifest as Record<string, unknown>, { onSuccess: () => { toast({ tone: "success", title: "Protocol saved" }); onDone(); } });
  };
  return (
    <form onSubmit={submit} noValidate className="flex flex-col gap-3">
      {errors.length > 0 ? (
        <Callout tone="danger" title={`${plural(errors.length, "value")} not accepted`}>
          <ul className="mt-1 flex flex-col gap-1">{errors.map((e, i) => <li key={i}><span className="font-mono text-xs text-fg">{e.path || "protocol"}</span>: {e.message}</li>)}</ul>
        </Callout>
      ) : save.error && <Callout tone="danger" title="The protocol was not saved">{errorMessage(save.error)}</Callout>}
      <TextArea label="Protocol as JSON" value={text} onChange={(e) => { setText(e.target.value); setSyntax(null); }} spellCheck={false} rows={28}
        className="[&_textarea]:font-mono [&_textarea]:text-xs [&_textarea]:leading-5" error={syntax ?? undefined}
        hint={protocol.pilot_values.length ? `Still to fill: ${protocol.pilot_values.join(", ")}` : "Every value is filled."} />
      <FormActions sticky cancel={{ onClick: onDone }}><Button type="submit" variant="primary" loading={save.isPending}>Save protocol</Button></FormActions>
    </form>
  );
}

function Prompts({ protocol }: { protocol: Protocol }) {
  return (
    <Panel title="Prompts" description="The exact text sent to the models. Its hash is part of the protocol, so an edited file blocks the confirmatory stage.">
      {protocol.prompts.length === 0 ? <p className="text-sm text-fg-muted">This study has no prompt files.</p> : (
        <ul className="divide-y divide-border border-y border-border">
          {protocol.prompts.map((p) => (
            <li key={p.name}>
              <details className="group">
                <summary className="flex min-h-10 cursor-pointer flex-wrap items-center gap-x-3 gap-y-1 py-2 text-sm">
                  <ChevronRight className="size-3.5 shrink-0 text-fg-subtle transition-transform group-open:rotate-90" aria-hidden />
                  <span className="font-medium">{p.name}</span>
                  <Hash value={p.sha256} n={16} />
                  {p.changed && <Badge tone="warning">changed since the protocol recorded it</Badge>}
                </summary>
                <pre tabIndex={0} role="region" aria-label={`Prompt ${p.name}`} className="mb-3 max-h-80 overflow-auto rounded-md bg-surface-2 p-3 font-mono text-xs whitespace-pre-wrap wrap-break-word">{p.text}</pre>
              </details>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

function CleanRoom({ protocol }: { protocol: Protocol }) {
  return (
    <Panel title="Clean-room differences" description="Trials run with memory, web access, helpers and other extras switched off. This lists what the study switches differently.">
      {protocol.clean_room_diff.length === 0 ? <p className="text-sm text-fg-muted">None. Every trial uses the standard clean-room settings.</p> : (
        <DataTable caption="Clean-room differences" rows={protocol.clean_room_diff} rowKey={(d) => d.path} columns={[
          { head: "Setting", cell: (d) => <span className="font-mono text-xs break-all">{d.path}</span> },
          { head: "Standard", cell: (d) => <ManifestValue value={d.profile} /> },
          { head: "This study", cell: (d) => <span className="font-medium"><ManifestValue value={d.value} /></span> },
        ]} />
      )}
    </Panel>
  );
}

function Content({ study, protocol }: { study: Study; protocol: Protocol }) {
  const [editing, setEditing] = useState(false);
  const [freezing, setFreezing] = useState(false);
  const draft = !protocol.frozen_at;
  const canWrite = useCanWriteLab();
  return (
    <>
      <ProtocolRecord study={study} protocol={protocol} onFreeze={() => setFreezing(true)} />
      <PlanFile study={study} />
      <Panel title={editing ? "Edit protocol" : "Design"}
        actions={draft && canWrite && !editing && <span className="hidden md:inline"><Button size="sm" icon={Pencil} onClick={() => setEditing(true)}>Edit protocol</Button></span>}>
        {draft && canWrite && <p className="text-sm text-fg-muted md:hidden">Editing the protocol as JSON needs a larger screen. You can read it here, or change the plan file above.</p>}
        {editing && <div className="hidden md:block"><Editor studyId={study.id} protocol={protocol} onDone={() => setEditing(false)} /></div>}
        <div className={editing ? "md:hidden" : undefined}><ManifestView manifest={protocol.manifest} /></div>
      </Panel>
      <Prompts protocol={protocol} />
      <CleanRoom protocol={protocol} />
      {canWrite && <StudyCap key={String(study.cap_usd)} study={study} />}
      <Deviations protocol={protocol} studyId={study.id} editable={canWrite} />
      <Anchors protocol={protocol} studyId={study.id} />
      <FreezeDialog study={study} protocol={protocol} open={freezing} onOpenChange={setFreezing} />
    </>
  );
}

function ProtocolTab({ study }: { study: Study }) {
  const q = useProtocol(study.id);
  return <Async q={q} what="the protocol" lines={5}>{(protocol) => <Content study={study} protocol={protocol} />}</Async>;
}

export default function StudyProtocol() {
  return <StudyPage>{(study) => <ProtocolTab study={study} />}</StudyPage>;
}
