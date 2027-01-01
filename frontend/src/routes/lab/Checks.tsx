import { Play } from "lucide-react";
import { useEffect, useState } from "react";
import { useLocation, useSearchParams } from "react-router";

import { CheckTable } from "@/components/lab/CheckTable";
import { LabPage } from "@/components/lab/LabPage";
import { Async, Hash } from "@/components/lab/parts";
import { Button, Callout, Card, SelectField } from "@/components/ui";
import { plural } from "@/features/lab/logic";
import { checksPending, useCanWriteLab, useChecks, useRunChecks, useStudies, type PendingChecks } from "@/features/lab/queries";
import type { Checks as ChecksData } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";

function Verdict({ data }: { data: ChecksData }) {
  const by = (s: string) => data.checks.filter((c) => c.status === s);
  const failed = by("fail"), open = data.checks.filter((c) => c.status === "not_run" || c.status === "stale");
  const answered = data.checks.length - failed.length - open.length;
  return (
    <p className="text-sm text-fg-muted">
      <span className="font-medium text-fg tabular">{answered} of {data.checks.length} answered</span> on commit <Hash value={data.commit} />
      {data.settings_hash && <>, settings <Hash value={data.settings_hash} /></>}.
      {failed.length > 0 && ` ${plural(failed.length, "check")} failed.`}
      {open.length > 0 && ` ${plural(open.length, "check")} still to run here.`}
    </p>
  );
}

export default function Checks() {
  const [params, setParams] = useSearchParams();
  const studyId = params.get("study") ?? "";
  const { hash } = useLocation();
  const target = decodeURIComponent(hash.slice(1));
  const [pending, setPending] = useState<PendingChecks | null>(null);
  const q = useChecks(studyId || undefined, pending);
  const studies = useStudies();
  const run = useRunChecks(studyId || undefined);
  const waiting = checksPending(q.data, pending);
  const start = (ids?: string[]) => {
    const since = Date.now() - 2000; // allows for a small difference between the two clocks
    setPending({ ids: ids ?? q.data?.checks.map((c) => c.id) ?? [], since });
    run.mutate(ids, { onError: () => setPending(null) });
  };
  const ready = Boolean(q.data);
  const canWrite = useCanWriteLab();
  // A blocked stage links to its check: bring it into view and move focus there once it exists.
  useEffect(() => {
    const row = ready && target ? document.getElementById(target) : null;
    if (!row) return;
    row.scrollIntoView({ block: "center" });
    row.setAttribute("tabindex", "-1");
    row.focus({ preventScroll: true });
  }, [ready, target]);
  return (
    <LabPage title="Checks" description="Can this instrument be trusted today? These test the Lab, not the models. A stage starts only when its checks pass on the code and settings in use."
      actions={ready && canWrite && <Button variant="primary" icon={Play} loading={run.isPending || waiting.length > 0} onClick={() => start()}>Run all checks</Button>}>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <SelectField label="Settings of" value={studyId} className="w-full sm:w-64"
          onChange={(e) => setParams(e.target.value ? { study: e.target.value } : {}, { replace: true })}>
          <option value="">The Lab itself</option>
          {studies.data?.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </SelectField>
        {q.data && <Verdict data={q.data} />}
      </div>
      {run.error && <Callout tone="danger" title="The checks did not start">{errorMessage(run.error)}</Callout>}
      <Async q={q} what="the checks" lines={8}>
        {(d) => <Card as="div" className="overflow-hidden"><CheckTable checks={d.checks} highlight={target || undefined} running={waiting} onRun={canWrite ? (id) => start([id]) : undefined} /></Card>}
      </Async>
      <p className="text-xs text-fg-subtle max-w-prose">
        &quot;Measured&quot; means the check reports a number and has no pass mark. &quot;Out of date&quot; means it ran on other code or settings.
      </p>
    </LabPage>
  );
}
