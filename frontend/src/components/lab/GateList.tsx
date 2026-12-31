// Why a stage or a freeze cannot go ahead. It takes the button's place, so there is one warning and
// it sits where the action would be.

import { AlertTriangle, ArrowRight } from "lucide-react";
import { Link } from "react-router";

import { checkHref, fixedInProtocol, reasonText } from "@/features/lab/logic";
import type { Reason } from "@/features/lab/types";

const LINK = "inline-flex min-h-6 items-center gap-1 font-medium text-accent underline underline-offset-2";

/** `inProtocol` is set where the list already stands on the Protocol tab. */
export function GateList({ title, reasons, studyId, inProtocol }: { title: string; reasons: Reason[]; studyId: string; inProtocol?: boolean }) {
  return (
    <div role="status" className="rounded-lg border border-border bg-warning-subtle p-3 text-sm">
      <p className="flex items-center gap-2 font-semibold">
        <AlertTriangle className="size-4 shrink-0 text-warning" aria-hidden />{title}
      </p>
      <ul className="mt-1.5 flex flex-col gap-1.5 pl-6">
        {(reasons.length ? reasons : [{ code: "unknown", text: "The server gave no reason. Reload the page to ask again.", check_id: null }]).map((r) => (
          <li key={`${r.code}-${r.check_id ?? r.text}`} className="flex flex-wrap items-center gap-x-3 gap-y-0.5">
            <span className="min-w-0 wrap-break-word">{reasonText(r)}</span>
            {!r.check_id && !inProtocol && fixedInProtocol(r) && (
              <Link to={`/lab/studies/${studyId}/protocol`} className={LINK}>Open the protocol<ArrowRight className="size-3.5" aria-hidden /></Link>
            )}
            {r.check_id && (
              <Link to={checkHref(r.check_id, studyId)} className={LINK}>
                Open check {r.check_id}<ArrowRight className="size-3.5" aria-hidden />
              </Link>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
