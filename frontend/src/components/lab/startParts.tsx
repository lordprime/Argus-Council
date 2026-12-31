// What starting one stage and starting several rounds have in common.

import { finite } from "@/features/insights/logic";
import type { Gate, StageName } from "@/features/lab/types";

export const newKey = () => (typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `lab-${Date.now()}-${Math.random().toString(36).slice(2)}`);

/** Why the button has no amount, or what the amount rests on. */
export function EstimateNote({ stage, gate, limits = "The stage stops before it passes the cap." }: { stage: StageName; gate: Pick<Gate, "estimate">; limits?: string }) {
  if (stage === "scripted") return <>No language model is called, so this stage costs nothing.</>;
  if (!finite(gate.estimate.usd)) {
    return <>There is no basis for a cost estimate yet. {stage === "smoke" ? "This stage measures what one trial costs, and the cap limits what it can spend." : "Run the smoke stage first to measure what one trial costs."}</>;
  }
  return <>Estimate: {gate.estimate.basis || "from earlier trials of this study"}. {limits}</>;
}
