// The datasets of one kind of task: what each holds, whether it is on this server, and how it gets here.

import { Check, Copy, Download, ExternalLink, Lock, RotateCw } from "lucide-react";
import { useState, type ReactNode } from "react";

import { Badge, Button, StatusPill } from "@/components/ui";
import { canDownload, count, fetchText, fileSize, isGenerated, isWebLink, NONE, plural, WITNESS_LABEL } from "@/features/lab/logic";
import { isFetching } from "@/features/lab/queries";
import type { Dataset, FetchJob } from "@/features/lab/types";
import { BREAKPOINT, useMediaQuery } from "@/lib/useMediaQuery";
import { toast } from "@/stores/toast";

import { DataTable, Hash, Val } from "./parts";

const LINK = "inline-flex items-center gap-1 max-md:min-h-6 text-accent underline underline-offset-2";

function SelfTest({ d }: { d: Dataset }) {
  const t = d.self_test;
  return (
    <div className="flex flex-col items-start gap-0.5">
      <StatusPill status={t.status} />
      {t.status !== "not_run" && <span className="text-xs text-fg-muted tabular">{t.failed ? `${count(t.failed)} of ${count(t.checked)} failed` : `${count(t.checked)} items checked`}</span>}
    </div>
  );
}

const Licence = ({ d }: { d: Dataset }) => d.licence_url
  ? <a href={d.licence_url} target="_blank" rel="noreferrer" className={LINK}>{d.licence || "Read the licence"}<span className="sr-only"> of {d.name} (opens in a new tab)</span></a>
  : <Val none="not recorded">{d.licence || NONE}</Val>;

const items = (d: Dataset) => (d.item_count == null ? NONE : count(d.item_count));

function CopyHash({ value, name }: { value: string; name: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      toast({ tone: "warning", title: "The checksum was not copied", body: "Select it and copy it by hand." });
    }
  };
  return (
    <span className="flex flex-col items-start gap-1">
      <span className="font-mono text-xs break-all">{value}</span>
      <Button size="sm" icon={copied ? Check : Copy} onClick={() => void copy()}>{copied ? "Copied" : "Copy checksum"}<span className="sr-only"> of {name}</span></Button>
      <span className="sr-only" aria-live="polite">{copied ? `Checksum of ${name} copied` : ""}</span>
    </span>
  );
}

/** How far a download is. Without a total the bar only says that it moves. */
function Progress({ job }: { job: FetchJob }) {
  const known = job.total != null && job.total > 0;
  const share = known ? Math.min(100, Math.round((job.bytes / job.total!) * 100)) : 0;
  return (
    <div className="flex w-full max-w-56 flex-col gap-1 pt-1.5">
      <div role="progressbar" aria-label={`Download of ${job.name}`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={known ? share : undefined} aria-valuetext={fetchText(job)}
        className="h-1.5 w-full overflow-hidden rounded-full bg-surface-3">
        <div className={known ? "h-full bg-accent" : "h-full w-1/3 animate-pulse rounded-full bg-accent"} style={known ? { width: `${share}%` } : undefined} />
      </div>
      <span className="text-xs text-fg-muted tabular">{fetchText(job)}</span>
    </div>
  );
}

/** What a person has to do for a dataset the server cannot fetch alone. */
function ByHand({ d, job }: { d: Dataset; job?: FetchJob }) {
  const link = isWebLink(d.source) ? d.source : d.licence_url;
  return (
    <div className="flex max-w-xs flex-col gap-1 text-xs text-fg-muted">
      <p>
        {d.gated ? "Its owners want each user to accept the terms. Do that at the source with your own account, download the files, then give them to the server:"
          : "The server knows no address to fetch it from. Download the file yourself, then give it to the server:"}
      </p>
      <code className="font-mono text-2xs break-all text-fg">argus-lab datasets pin {d.name} --file PATH</code>
      {job?.state === "by_hand" && job.error && <p>{job.error}</p>}
      {link && <a href={link} target="_blank" rel="noreferrer" className={LINK}>Open the source<ExternalLink className="size-3" aria-hidden /><span className="sr-only"> of {d.name} (opens in a new tab)</span></a>}
    </div>
  );
}

function OnServer({ d, job, canWrite, busy, onFetch }: { d: Dataset; job?: FetchJob; canWrite: boolean; busy: boolean; onFetch: (name: string) => void }) {
  if (job && isFetching(job)) return <Progress job={job} />;
  if (isGenerated(d)) return <span className="text-xs text-fg-muted">Nothing to download</span>;
  if (d.on_machine) {
    const first = !d.sha256 && job?.sha256 && job.known == null ? job.sha256 : null;
    return (
      <div className="flex max-w-xs flex-col items-start gap-1">
        <Badge tone="success"><Check className="size-3" aria-hidden />on this server</Badge>
        {d.bytes != null && <span className="text-xs text-fg-muted tabular">{fileSize(d.bytes)}</span>}
        {d.sha256 ? <span className="text-xs text-fg-muted">Checksum known: <Hash value={d.sha256} n={12} /></span> : first && (
          <>
            <span className="text-xs text-fg-muted">First seen here, with this checksum:</span>
            <CopyHash value={first} name={d.name} />
            <span className="text-xs text-fg-muted">The protocol must name this checksum before a stage runs.</span>
          </>
        )}
        {!d.sha256 && !first && d.bytes != null && (
          <>
            <span className="text-xs text-fg-muted">No checksum is known. The protocol must name it before a stage runs.</span>
            {canWrite && <Button size="sm" disabled={busy} onClick={() => onFetch(d.name)}>Compute it<span className="sr-only">: checksum of {d.name}</span></Button>}
          </>
        )}
      </div>
    );
  }
  const failed = job?.state === "failed";
  const offer = canDownload(d, job);
  return (
    <div className="flex max-w-xs flex-col items-start gap-1.5">
      <Badge>not on this server</Badge>
      {failed && <p role="alert" className="text-xs text-danger wrap-break-word">The download failed. {job.error ?? "The server gave no reason."}</p>}
      {offer && canWrite && (
        <Button size="sm" icon={failed ? RotateCw : Download} disabled={busy} onClick={() => onFetch(d.name)}>{failed ? "Try again" : "Download"}<span className="sr-only">: {d.name}</span></Button>
      )}
      {offer && !d.sha256 && <span className="text-xs text-fg-muted">No checksum is known yet. The download computes one.</span>}
      {(d.gated || !d.fetchable || job?.state === "by_hand") && <ByHand d={d} job={job} />}
    </div>
  );
}

function Name({ d, server }: { d: Dataset; server?: ReactNode }) {
  return (
    <div className="min-w-0">
      <p className="flex flex-wrap items-center gap-2"><span className="font-medium break-all">{d.name}</span>
        {d.gated && <Badge tone="warning"><Lock className="size-3" aria-hidden />gated</Badge>}
      </p>
      <p className="mt-0.5 max-w-prose text-xs text-fg-muted wrap-break-word">{d.note}</p>
      <p className="mt-0.5 text-xs text-fg-subtle">Version <span className="font-mono break-all">{d.revision}</span>{d.studies.length > 0 && `, used by ${d.studies.join(", ")}`}</p>
      <div className="mt-2 flex flex-col gap-1 text-xs md:hidden">
        <span className="text-fg-muted">Licence <Licence d={d} /></span>
        <span className="text-fg-muted">Scored by {d.oracle}{d.witness && `, ${WITNESS_LABEL[d.witness]}`}</span>
        {d.item_count != null && <span className="text-fg-muted tabular">{plural(d.item_count, "item")}{d.excluded > 0 && `, ${count(d.excluded)} left out by rule`}</span>}
        <span className="inline-flex flex-wrap items-center gap-2 text-fg-muted">Scorer test <SelfTest d={d} /></span>
        {server && <div className="mt-1">{server}</div>}
      </div>
    </div>
  );
}

export function DatasetTable({ caption, datasets, jobs, canWrite, busy, onFetch }: {
  caption: string; datasets: Dataset[]; jobs: FetchJob[]; canWrite: boolean; busy: boolean; onFetch: (name: string) => void;
}) {
  const wide = useMediaQuery(BREAKPOINT.md);
  const server = (d: Dataset) => <OnServer d={d} job={jobs.find((j) => j.name === d.name)} canWrite={canWrite} busy={busy} onFetch={onFetch} />;
  return (
    <DataTable caption={caption} rows={datasets} rowKey={(d) => `${d.name}@${d.revision}`} columns={[
      { head: "Dataset", cell: (d) => <Name d={d} server={wide ? undefined : server(d)} /> },
      { head: "Licence", wide: true, className: "min-w-24", cell: (d) => <Licence d={d} /> },
      { head: "Scored by", wide: true, cell: (d) => <>{d.oracle}{d.witness && <span className="block text-xs text-fg-subtle">{WITNESS_LABEL[d.witness]}</span>}</> },
      { head: "Items", wide: true, align: "right", cell: (d) => <><Val none="not counted yet">{items(d)}</Val>{d.excluded > 0 && <span className="block text-xs text-fg-subtle">{count(d.excluded)} left out by rule</span>}</> },
      { head: "On this server", wide: true, className: "min-w-52", cell: (d) => wide && server(d) },
      { head: "Scorer test", wide: true, cell: (d) => <SelfTest d={d} /> },
    ]} />
  );
}
