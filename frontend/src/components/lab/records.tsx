// The dated record around a protocol: deviations and outside anchors.

import { useState, type FormEvent } from "react";

import { Button, Callout, FormActions, SelectField, TextArea, TextField, Toggle } from "@/components/ui";
import { useLabStatus } from "@/features/lab/enabled";
import { asText, isRecord, shortHash, STAGE_LABEL } from "@/features/lab/logic";
import { useAddAnchor, useAddDeviation } from "@/features/lab/queries";
import type { Anchor, Deviation, Protocol, StageName } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { toast } from "@/stores/toast";

import { DataTable, Hash, Panel } from "./parts";

const day = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
const KIND: Record<string, string> = { change: "Change", unblind: "Results opened early" };

function changeText(change: unknown): string {
  if (!isRecord(change)) return asText(change);
  const entries = Object.entries(change);
  if (!entries.length) return "";
  return entries.map(([k, v]) => (k === "description" ? asText(v) : `${k.replace(/_/g, " ")}: ${asText(v)}`)).join("; ");
}

function DeviationForm({ studyId, protocol, onDone }: { studyId: string; protocol: Protocol; onDone: () => void }) {
  const add = useAddDeviation(studyId);
  // A protocol runs on the code it was frozen with. Other code needs a deviation that names its commit.
  const now = useLabStatus().data?.commit;
  const moved = Boolean(now && protocol.commit && now !== protocol.commit);
  const [allow, setAllow] = useState(false);
  const [change, setChange] = useState("");
  const [reason, setReason] = useState("");
  const [tried, setTried] = useState(false);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setTried(true);
    if (!change.trim() || !reason.trim()) return;
    add.mutate({ reason: reason.trim(), change: { description: change.trim(), ...(moved && allow ? { commit: now } : {}) } }, {
      onSuccess: () => { toast({ tone: "success", title: "Deviation recorded" }); onDone(); },
    });
  };
  return (
    <form onSubmit={submit} noValidate className="flex max-w-2xl flex-col gap-3">
      <TextArea label="What is different from the protocol" value={change} onChange={(e) => setChange(e.target.value)} required
        error={tried && !change.trim() ? "Say what is different." : undefined} />
      <TextArea label="Why" value={reason} onChange={(e) => setReason(e.target.value)} required error={tried && !reason.trim() ? "Give the reason." : undefined}
        hint="Both are dated, printed in the evidence bundle and cannot be edited later." />
      {moved && (
        <Toggle label="Allow the code now in use" checked={allow} onChange={setAllow}
          hint={`The protocol was frozen on commit ${shortHash(protocol.commit)}. The Lab now runs ${shortHash(now)}, and stages are refused until a deviation allows it.`} />
      )}
      {add.error && <Callout tone="danger" title="The deviation was not recorded">{errorMessage(add.error)}</Callout>}
      <FormActions cancel={{ onClick: onDone }}><Button type="submit" variant="primary" loading={add.isPending}>Record deviation</Button></FormActions>
    </form>
  );
}

export function Deviations({ protocol, studyId, editable }: { protocol: Protocol; studyId: string; editable?: boolean }) {
  const [adding, setAdding] = useState(false);
  return (
    <Panel title="Deviations" description="Dated changes to a frozen protocol, and early looks at its results. They print in the evidence bundle."
      actions={editable && protocol.frozen_at && !adding && <Button size="sm" onClick={() => setAdding(true)}>Record a deviation</Button>}>
      {adding && <DeviationForm studyId={studyId} protocol={protocol} onDone={() => setAdding(false)} />}
      {protocol.deviations.length === 0 ? (
        <p className="text-sm text-fg-muted">{protocol.frozen_at ? "None recorded." : "None. A draft can still be edited, so deviations start after the freeze."}</p>
      ) : (
        <DataTable<Deviation> caption="Deviations" rows={protocol.deviations} rowKey={(d) => d.id} columns={[
          { head: "Date", className: "md:whitespace-nowrap", cell: (d) => <time dateTime={d.created_at}>{day(d.created_at)}</time> },
          { head: "What", cell: (d) => <><span className="font-medium">{KIND[d.kind] ?? d.kind}</span><span className="block text-fg-muted wrap-break-word">{changeText(d.change)}</span></> },
          { head: "Why", cell: (d) => <span className="wrap-break-word">{d.reason}</span> },
        ]} />
      )}
    </Panel>
  );
}

const anchorStage = (s: string) => (s === "freeze" ? "Freeze" : STAGE_LABEL[s as StageName] ?? s);
const isWebLink = (s: string) => /^https?:\/\//i.test(s);

function AnchorForm({ studyId, open }: { studyId: string; open: Anchor[] }) {
  const add = useAddAnchor(studyId);
  const [picked, setPicked] = useState("");
  const [location, setLocation] = useState("");
  const [tried, setTried] = useState(false);
  const stage = open.some((a) => a.stage === picked) ? picked : open[0]!.stage;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setTried(true);
    if (!location.trim()) return;
    add.mutate({ stage, location: location.trim() }, {
      onSuccess: () => { setLocation(""); setTried(false); toast({ tone: "success", title: "Anchor saved" }); },
    });
  };
  return (
    <form onSubmit={submit} noValidate className="flex flex-col gap-3">
      <div className="grid gap-3 sm:grid-cols-[12rem_1fr]">
        <SelectField label="Hash of" value={stage} onChange={(e) => setPicked(e.target.value)}>
          {open.map((a) => <option key={a.stage} value={a.stage}>{anchorStage(a.stage)}</option>)}
        </SelectField>
        <TextField label="Where you posted it" value={location} onChange={(e) => setLocation(e.target.value)} placeholder="https://osf.io/..."
          hint="An OSF or Zenodo link, or the name of a signed git tag." error={tried && !location.trim() ? "Paste the link or the tag name." : undefined} />
      </div>
      {add.error && <Callout tone="danger" title="The anchor was not saved">{errorMessage(add.error)}</Callout>}
      <div><Button type="submit" loading={add.isPending}>Save anchor</Button></div>
    </form>
  );
}

export function Anchors({ protocol, studyId, editable }: { protocol: Protocol; studyId: string; editable?: boolean }) {
  const waiting = protocol.anchors.filter((a) => !a.location);
  return (
    <Panel title="Outside anchors"
      description="A hash of the record, posted somewhere you do not control. Without it, nobody can tell whether the database was rebuilt later.">
      {protocol.anchors.length === 0 ? (
        <p className="text-sm text-fg-muted">Nothing to post yet. The freeze and the end of each stage each give a hash.</p>
      ) : (
        <DataTable<Anchor> caption="Outside anchors" rows={protocol.anchors} rowKey={(a) => `${a.stage}-${a.head_hash}`} columns={[
          { head: "Hash of", cell: (a) => <>{anchorStage(a.stage)}<time dateTime={a.created_at} className="block text-xs text-fg-muted whitespace-nowrap">{day(a.created_at)}</time>
            {/* Phones: a 64-character hash needs the row's full width to be readable. */}
            {editable && <span className="mt-1 block font-mono text-xs break-all md:hidden">{a.head_hash}</span>}</> },
          { head: "Hash", wide: editable, cell: (a) => editable ? <span className="font-mono text-xs break-all">{a.head_hash}</span> : <Hash value={a.head_hash} n={16} /> },
          {
            head: "Posted at", className: "min-w-32", cell: (a) => !a.location ? <span className="text-fg-muted">Not posted yet</span>
              : isWebLink(a.location) ? <a href={a.location} target="_blank" rel="noreferrer" className="text-accent underline underline-offset-2 break-all">{a.location}<span className="sr-only"> (opens in a new tab)</span></a>
                : <span className="font-mono text-xs break-all">{a.location}</span>,
          },
        ]} />
      )}
      {editable && waiting.length > 0 && <AnchorForm studyId={studyId} open={waiting} />}
    </Panel>
  );
}
