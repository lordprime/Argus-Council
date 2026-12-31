import { Lock } from "lucide-react";
import { useState } from "react";

import { Button, Callout, Dialog, TextField } from "@/components/ui";
import { refusalReasons } from "@/features/lab/logic";
import { useFreeze } from "@/features/lab/queries";
import type { Protocol, Study } from "@/features/lab/types";
import { errorMessage } from "@/lib/api";
import { toast } from "@/stores/toast";

import { GateList } from "./GateList";

const PERMANENT = [
  "The question, the hypotheses and how they are tested",
  "The models, conditions, worlds and number of units",
  "The text of every prompt, by its hash",
  "The rules for void trials and the budget",
  "The code version, container image and dependencies in use now",
];

/** The Lab's only modal. A freeze cannot be undone, so it asks for the study's key. */
export function FreezeDialog({ study, protocol, open, onOpenChange }: { study: Study; protocol: Protocol; open: boolean; onOpenChange: (open: boolean) => void }) {
  const freeze = useFreeze(study.id);
  const [typed, setTyped] = useState("");
  const [anchor, setAnchor] = useState("");
  const reasons = refusalReasons(freeze.error);
  const close = (next: boolean) => {
    if (!next) { setTyped(""); freeze.reset(); }
    onOpenChange(next);
  };
  const submit = () => freeze.mutate({ confirm_key: typed.trim(), ...(anchor.trim() ? { anchor: anchor.trim() } : {}) }, {
    onSuccess: () => { toast({ tone: "success", title: "Protocol frozen", body: "Post its hash outside before the first trial." }); close(false); },
  });
  return (
    <Dialog open={open} onOpenChange={close} title={`Freeze protocol v${protocol.version}?`}
      description="After this the protocol cannot be edited. A later change needs a dated deviation."
      footer={<>
        <Button onClick={() => close(false)}>Cancel</Button>
        <Button variant="primary" icon={Lock} loading={freeze.isPending} disabled={typed.trim() !== study.key} onClick={submit}>Freeze protocol</Button>
      </>}>
      <div className="flex flex-col gap-4 text-sm">
        <div>
          <p className="font-medium">What becomes permanent</p>
          <ul className="mt-1 list-disc pl-5 text-fg-muted">{PERMANENT.map((p) => <li key={p}>{p}</li>)}</ul>
        </div>
        <TextField label={`Type ${study.key} to confirm`} value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck={false} autoCapitalize="off" />
        <TextField label="Outside anchor (optional)" value={anchor} onChange={(e) => setAnchor(e.target.value)} hint="If you already posted the draft somewhere, paste the link. You can also add it later under Evidence." />
        {reasons.length > 0 ? <GateList title="The protocol cannot be frozen yet" reasons={reasons} studyId={study.id} inProtocol />
          : freeze.error && <Callout tone="danger" title="The protocol was not frozen">{errorMessage(freeze.error)}</Callout>}
      </div>
    </Dialog>
  );
}
