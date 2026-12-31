// The series of a study: rounds that were started together, how far each one is, and what can be done
// with the rest of them. Like the stage monitor it says nothing about how the conditions compare.

import { Plus } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";

import { Button, Callout, Dialog, StatusPill, TextArea, TextField } from "@/components/ui";
import { finite } from "@/features/insights/logic";
import { count, isLiveSeries, MAX_ROUNDS, money, plural, ROUNDS_NOTE, roundsLeft, seriesTitle, stageTitle } from "@/features/lab/logic";
import { useAddRounds, useCanWriteLab, useResumeRounds, useStopRounds } from "@/features/lab/queries";
import type { Series, Study } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { toast } from "@/stores/toast";

import { CostMeter } from "./CostMeter";
import { DataClassBadge } from "./DataClassBadge";
import { DataTable, Panel, Val } from "./parts";

const amount = (s: string) => { const n = Number(s); return s.trim() && Number.isFinite(n) && n > 0 ? n : null; };

function AddRounds({ study, series: s, open, onOpenChange }: { study: Study; series: Series; open: boolean; onOpenChange: (open: boolean) => void }) {
  const add = useAddRounds(study.id);
  const [number, setNumber] = useState("1");
  const [cap, setCap] = useState("");
  const [reason, setReason] = useState("");
  const [tried, setTried] = useState(false);
  const frozen = Boolean(study.protocol.frozen_at) && (s.stage === "confirm" || s.stage === "replicate");
  const room = MAX_ROUNDS - s.rounds;
  const n = Number(number);
  const badNumber = !(Number.isInteger(n) && n >= 1 && n <= room);
  const badCap = Boolean(cap.trim()) && amount(cap) == null;
  const close = (next: boolean) => {
    if (!next) { setTried(false); add.reset(); }
    onOpenChange(next);
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    setTried(true);
    if (badNumber || badCap || (frozen && !reason.trim())) return;
    const extra = amount(cap);
    // The server takes the new cap for all rounds, not what is added to it.
    add.mutate({ seriesId: s.id, rounds: n, ...(extra != null ? { max_usd: Math.round(((s.cap_usd ?? 0) + extra) * 100) / 100 } : {}), ...(reason.trim() ? { reason: reason.trim() } : {}) }, {
      onSuccess: () => { toast({ tone: "success", title: `${plural(n, "round")} added` }); close(false); },
    });
  };
  return (
    <Dialog open={open} onOpenChange={close} title="Add rounds"
      description={s.stage === "confirm" ? "The registered test stays round 1. Rounds that you add are replications." : ROUNDS_NOTE}>
      <form onSubmit={submit} noValidate className="flex flex-col gap-4">
        <TextField label="How many" inputMode="numeric" value={number} onChange={(e) => setNumber(e.target.value)} hint={`There are ${s.rounds} now, and ${MAX_ROUNDS} at most.`}
          error={badNumber ? `Enter a whole number from 1 to ${room}.` : undefined} />
        {s.stage !== "scripted" && (
          <TextField label={finite(s.cap_usd) ? "Extra cap, USD (optional)" : "Cap for all rounds, USD (optional)"} inputMode="decimal" value={cap} onChange={(e) => setCap(e.target.value)}
            hint={finite(s.cap_usd) ? `Added to the ${money(s.cap_usd)} for all rounds.` : "All rounds together have no cap now."} error={badCap ? "Enter an amount above 0." : undefined} />
        )}
        <TextArea label={frozen ? "Why" : "Why (optional)"} value={reason} onChange={(e) => setReason(e.target.value)} required={frozen}
          hint={frozen ? "The protocol is frozen, so this is recorded as a dated deviation and prints in the evidence bundle." : undefined}
          error={tried && frozen && !reason.trim() ? "Give the reason." : undefined} />
        {add.error && <Callout tone="danger" title="The rounds were not added">{errorMessage(add.error)}</Callout>}
        <div className="flex justify-end gap-2">
          <Button type="button" onClick={() => close(false)}>Cancel</Button>
          <Button type="submit" variant="primary" loading={add.isPending}>Add rounds</Button>
        </div>
      </form>
    </Dialog>
  );
}

function Actions({ study, series: s }: { study: Study; series: Series }) {
  const stop = useStopRounds(study.id);
  const resume = useResumeRounds(study.id);
  const [adding, setAdding] = useState(false);
  const [cap, setCap] = useState("");
  const failed = (title: string) => ({ onError: (e: unknown) => toast({ tone: "danger" as const, title, body: errorMessage(e) }) });
  const halt = (after_round: boolean) => stop.mutate({ seriesId: s.id, after_round }, {
    ...failed("The rounds did not stop"),
    onSuccess: () => toast({ tone: "info", title: after_round ? "Stopping after this round" : "Rounds stopped", body: "Finished trials are kept. You can continue from here." }),
  });
  // Where the money ran out, going on needs more of it.
  const spent = finite(s.cap_usd) && finite(s.spent_usd) && s.spent_usd >= s.cap_usd * 0.95;
  const askCap = s.state === "stopped" && s.stage !== "scripted" && (spent || Boolean(resume.error));
  const goOn = () => { const usd = amount(cap); resume.mutate({ seriesId: s.id, ...(askCap && usd != null ? { max_usd: usd } : {}) }); };
  return (
    <div className="flex flex-col gap-3">
      {askCap && (
        <TextField label="New cap for all rounds, USD" inputMode="decimal" className="w-full sm:w-56" value={cap} onChange={(e) => setCap(e.target.value)}
          hint={finite(s.cap_usd) ? `It is ${money(s.cap_usd)} now. Empty keeps it.` : "Empty keeps it as it is."} error={cap.trim() && amount(cap) == null ? "Enter an amount above 0." : undefined} />
      )}
      {resume.error && <Callout tone="danger" title="The rounds did not continue">{errorMessage(resume.error)}</Callout>}
      <div className="flex flex-wrap gap-2">
        {s.state === "running" && <Button size="sm" loading={stop.isPending && stop.variables?.after_round} disabled={stop.isPending} onClick={() => halt(true)}>Stop after this round</Button>}
        {isLiveSeries(s) && <Button size="sm" loading={stop.isPending && !stop.variables?.after_round} disabled={stop.isPending} onClick={() => halt(false)}>Stop now</Button>}
        {(s.state === "stopped" || s.state === "stopping") && <Button size="sm" variant={s.state === "stopped" ? "primary" : "secondary"} loading={resume.isPending} onClick={goOn}>Continue</Button>}
        {s.rounds < MAX_ROUNDS && <Button size="sm" variant="ghost" icon={Plus} onClick={() => setAdding(true)}>Add rounds</Button>}
      </div>
      <AddRounds study={study} series={s} open={adding} onOpenChange={setAdding} />
    </div>
  );
}

function OneSeries({ study, series: s }: { study: Study; series: Series }) {
  const canWrite = useCanWriteLab();
  const done = s.members.filter((m) => m.state === "complete").length;
  const left = roundsLeft(s);
  return (
    <section aria-label={seriesTitle(s)} className="flex flex-col gap-3 border-t border-border pt-4 first-of-type:border-t-0 first-of-type:pt-0">
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="min-w-0">
          <h3 className="flex flex-wrap items-center gap-2 text-sm font-semibold">{seriesTitle(s)}<StatusPill status={s.state} /></h3>
          <p className="text-xs text-fg-muted tabular">
            {done} of {s.rounds} finished{s.added_rounds > 0 && `, ${s.added_rounds} of them added later`}. {s.same_items ? "Every round has the same items." : "Each round draws its own items."}
          </p>
          {s.note && <p className="mt-1 max-w-prose text-sm">{s.note}</p>}
        </div>
        {s.stage !== "scripted" && <div className="w-full sm:w-48"><CostMeter size="sm" label={`Cost of ${seriesTitle(s)}`} spent={s.spent_usd} cap={s.cap_usd} /></div>}
      </div>
      {s.members.length > 0 && (
        <DataTable caption={`Rounds of ${seriesTitle(s)}`} rows={s.members} rowKey={(m) => String(m.round)} columns={[
          { head: "Round", cell: (m) => <><Link to={`/lab/studies/${study.id}/trials?stage=${m.stage}&repeat=${m.repeat}`} className="inline-flex min-h-6 items-center text-accent underline underline-offset-2">Round {m.round}</Link><span className="block text-xs text-fg-subtle">{stageTitle(m)}</span>
            <span className="mt-0.5 flex flex-wrap items-center gap-2 text-xs text-fg-muted tabular md:hidden"><DataClassBadge value={m.data_class} />{m.cost_usd != null && m.stage !== "scripted" && money(m.cost_usd)}</span></> },
          { head: "State", cell: (m) => <StatusPill status={m.state} /> },
          { head: "Trials done", align: "right", cell: (m) => <>{count(m.done)} of {count(m.planned)}{m.void > 0 && <span className="block text-xs text-fg-subtle">{count(m.void)} void</span>}</> },
          { head: "Cost", align: "right", wide: true, cell: (m) => <Val>{money(m.cost_usd)}</Val> },
          { head: "Data", wide: true, cell: (m) => <DataClassBadge value={m.data_class} /> },
        ]} />
      )}
      {left && <p className="text-xs text-fg-muted">{left}</p>}
      {canWrite && <Actions study={study} series={s} />}
    </section>
  );
}

export function RoundsPanel({ study, series }: { study: Study; series: Series[] }) {
  if (!series.length) return null;
  return (
    <Panel title="Rounds" description={ROUNDS_NOTE}>
      {series.map((s) => <OneSeries key={s.id} study={study} series={s} />)}
    </Panel>
  );
}
