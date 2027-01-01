import { Database, Download } from "lucide-react";
import { useState } from "react";

import { DatasetTable } from "@/components/lab/DatasetTable";
import { LabPage } from "@/components/lab/LabPage";
import { Async, Panel } from "@/components/lab/parts";
import { Button, Card, EmptyState, FilterBar, SelectField } from "@/components/ui";
import { canDownload, isGenerated, plural, TASK_GLOSS, TASK_LABEL, TASKS } from "@/features/lab/logic";
import { isFetching, useCanWriteLab, useDatasets, useFetchDatasets, useFetchJobs, useStudies } from "@/features/lab/queries";
import type { Dataset, FetchJob } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { toast } from "@/stores/toast";

/** Study 2 of the plan, the one that runs on benchmarks. */
const STUDY_2 = "oversight-authority";

function DownloadAll({ datasets, jobs, fetchAll }: { datasets: Dataset[]; jobs: FetchJob[]; fetchAll: ReturnType<typeof useFetchDatasets> }) {
  const studies = useStudies();
  const missing = datasets.filter((d) => d.studies.includes(STUDY_2) && canDownload(d, jobs.find((j) => j.name === d.name)));
  const going = jobs.filter(isFetching).length;
  const study = studies.data?.find((s) => s.key === STUDY_2);
  if (!missing.length) return going ? <p role="status" className="text-sm text-fg-muted">{plural(going, "download")} left</p> : null;
  const run = () => fetchAll.mutate(study ? { studyId: study.id } : { names: missing.map((d) => d.name) }, {
    onError: (e) => toast({ tone: "danger", title: "The downloads did not start", body: errorMessage(e) }),
  });
  return (
    <Button variant="primary" icon={Download} loading={fetchAll.isPending} disabled={going > 0 || (!studies.data && !studies.error)} onClick={run}
      className="h-auto min-h-9 whitespace-normal! py-1.5 text-left">
      {going > 0 ? `${plural(going, "download")} left` : `Download all open ones for Study 2 (${missing.length})`}
    </Button>
  );
}

const isHere = (d: Dataset) => d.on_machine || isGenerated(d);

function List({ datasets }: { datasets: Dataset[] }) {
  const jobs = useFetchJobs().data ?? [];
  const canWrite = useCanWriteLab();
  const fetchOne = useFetchDatasets();
  const fetchAll = useFetchDatasets();
  const [task, setTask] = useState("");
  const [place, setPlace] = useState("");
  const kind = (d: Dataset) => TASKS.find((t) => t === d.world) ?? "other";
  const shown = datasets.filter((d) => (!task || kind(d) === task) && (!place || isHere(d) === (place === "here")));
  const groups = [...TASKS, "other" as const].map((k) => ({ k, rows: shown.filter((d) => kind(d) === k) })).filter((g) => g.rows.length);
  const here = datasets.filter(isHere).length;
  return (
    <>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <FilterBar label="Filter datasets" className="max-sm:w-full" canClear={Boolean(task || place)} onClear={() => { setTask(""); setPlace(""); }}>
          <SelectField label="Kind of task" value={task} onChange={(e) => setTask(e.target.value)} className="w-full sm:w-64">
            <option value="">All</option>
            {TASKS.map((t) => <option key={t} value={t}>{TASK_LABEL[t]}</option>)}
            {datasets.some((d) => kind(d) === "other") && <option value="other">Generated, no benchmark</option>}
          </SelectField>
          <SelectField label="On this server" value={place} onChange={(e) => setPlace(e.target.value)} className="w-full sm:w-44">
            <option value="">All</option>
            <option value="here">On this server</option>
            <option value="missing">Not here yet</option>
          </SelectField>
        </FilterBar>
        {canWrite && <DownloadAll datasets={datasets} jobs={jobs} fetchAll={fetchAll} />}
      </div>
      <p className="text-sm text-fg-muted tabular">{here} of {plural(datasets.length, "dataset")} on this server.</p>
      {groups.length === 0 && <Card as="div" className="p-4 text-sm text-fg-muted">No datasets match these filters.</Card>}
      {groups.map(({ k, rows }) => (
        <Panel key={k} title={k === "other" ? "Generated, no benchmark" : TASK_LABEL[k]} description={k === "other" ? "Made new from the seed for each trial. There is nothing to download." : TASK_GLOSS[k]}>
          <DatasetTable caption={`Datasets: ${k === "other" ? "generated" : TASK_LABEL[k].toLowerCase()}`} datasets={rows} jobs={jobs} canWrite={canWrite} busy={fetchOne.isPending}
            onFetch={(name) => fetchOne.mutate({ names: [name] }, { onError: (e) => toast({ tone: "danger", title: "The download did not start", body: errorMessage(e) }) })} />
        </Panel>
      ))}
      <p className="text-xs text-fg-subtle max-w-prose">
        The scorer test marks every correct answer and a damaged copy of it: the first must score 1 and the second 0. A gated dataset may not be passed on, so exports carry its item numbers and hashes only.
        Public benchmarks may be in a model&apos;s training data. Comparing conditions on the same items still holds; the absolute score does not.
      </p>
    </>
  );
}

export default function Benchmarks() {
  const q = useDatasets();
  return (
    <LabPage title="Benchmarks" description="The test data the studies use, each pinned to a version, and whether its scorer gives known answers the right mark.">
      <Async q={q} what="the datasets" lines={5}>
        {(list) => list.length === 0 ? (
          <Card as="div"><EmptyState icon={Database} title="No datasets registered" body="Study packs register the data they need. Install a pack to see its data here." /></Card>
        ) : <List datasets={list} />}
      </Async>
    </LabPage>
  );
}
