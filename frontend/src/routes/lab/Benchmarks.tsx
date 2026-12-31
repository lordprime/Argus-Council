import { Database, Lock } from "lucide-react";

import { LabPage } from "@/components/lab/LabPage";
import { Async, DataTable, Hash, Val } from "@/components/lab/parts";
import { Badge, Card, EmptyState, StatusPill } from "@/components/ui";
import { count, NONE, plural } from "@/features/lab/logic";
import { useDatasets } from "@/features/lab/queries";
import type { Dataset } from "@/features/lab/types";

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
  ? <a href={d.licence_url} target="_blank" rel="noreferrer" className="inline-flex items-center max-md:min-h-6 text-accent underline underline-offset-2">{d.licence || "Read the licence"}<span className="sr-only"> of {d.name} (opens in a new tab)</span></a>
  : <Val none="not recorded">{d.licence || NONE}</Val>;

const items = (d: Dataset) => (d.item_count == null ? NONE : count(d.item_count));

function Name({ d }: { d: Dataset }) {
  return (
    <div className="min-w-0">
      <p className="flex flex-wrap items-center gap-2"><span className="font-medium">{d.name}</span>
        {d.gated && <Badge tone="warning"><Lock className="size-3" aria-hidden />gated</Badge>}
        {!d.loaded && <Badge>not loaded</Badge>}
      </p>
      <p className="mt-0.5 max-w-prose text-xs text-fg-muted wrap-break-word">{d.note}</p>
      {d.studies.length > 0 && <p className="mt-0.5 text-xs text-fg-subtle">Used by {d.studies.join(", ")}</p>}
      <div className="mt-2 flex flex-col gap-1 text-xs md:hidden">
        <span className="text-fg-muted">Version <span className="font-mono">{d.revision}</span></span>
        <span className="text-fg-muted">Licence <Licence d={d} /></span>
        <span className="text-fg-muted">Scored by {d.oracle}</span>
        {d.item_count != null && <span className="text-fg-muted tabular">{plural(d.item_count, "item")}{d.excluded > 0 && `, ${count(d.excluded)} left out by rule`}</span>}
      </div>
    </div>
  );
}

export default function Benchmarks() {
  const q = useDatasets();
  return (
    <LabPage title="Benchmarks" description="The test data the studies use, each pinned to a version, and whether its scorer gives known answers the right mark.">
      <Async q={q} what="the datasets" lines={5}>
        {(list) => list.length === 0 ? (
          <Card as="div"><EmptyState icon={Database} title="No datasets registered" body="Study packs register the data they need. Install a pack to see its data here." /></Card>
        ) : (
          <>
            <Card as="div" className="overflow-hidden">
              <DataTable caption="Datasets" rows={list} rowKey={(d) => `${d.name}@${d.revision}`} columns={[
                { head: "Dataset", cell: (d) => <Name d={d} /> },
                { head: "Version", wide: true, cell: (d) => <div className="flex flex-col"><span className="font-mono text-xs break-all">{d.revision}</span>{d.sha256 && <span className="text-xs text-fg-subtle">checksum <Hash value={d.sha256} n={8} /></span>}</div> },
                { head: "Licence", wide: true, cell: (d) => <Licence d={d} /> },
                { head: "Scored by", wide: true, cell: (d) => d.oracle },
                { head: "Items", wide: true, align: "right", cell: (d) => <><Val none="not loaded">{items(d)}</Val>{d.excluded > 0 && <span className="block text-xs text-fg-subtle">{count(d.excluded)} left out by rule</span>}</> },
                { head: "Scorer test", cell: (d) => <SelfTest d={d} /> },
              ]} />
            </Card>
            <p className="text-xs text-fg-subtle max-w-prose">
              The scorer test marks every correct answer and a damaged copy of it: the first must score 1 and the second 0. A gated dataset may not be passed on, so exports carry its item numbers and hashes only.
              Public benchmarks may be in a model&apos;s training data. Comparing conditions on the same items still holds; the absolute score does not.
            </p>
          </>
        )}
      </Async>
    </LabPage>
  );
}
