import { AlertTriangle } from "lucide-react";

import { finite } from "@/features/insights/logic";
import { money } from "@/features/lab/logic";
import { cn } from "@/lib/cn";

/** Spend against its cap, with the bar only once there is a cap to measure against. */
export function CostMeter({ spent, cap, label, size = "md" }: {
  spent: number | null; cap: number | null;
  /** Names the meter for assistive tech, for example "Study cost". */
  label: string;
  size?: "sm" | "md";
}) {
  const known = finite(spent) && finite(cap) && cap > 0;
  const share = known ? Math.min(100, Math.round((spent / cap) * 100)) : 0;
  const tone = share >= 90 ? "bg-danger" : share >= 70 ? "bg-warning" : "bg-accent";
  return (
    <div className="flex flex-col gap-1.5 min-w-0">
      <p className={cn("tabular inline-flex flex-wrap items-baseline gap-x-1", size === "md" ? "text-lg" : "text-sm")}>
        <span>{money(spent)}</span>
        <span className="text-sm font-normal text-fg-muted">{finite(cap) ? `of cap ${money(cap)}` : "no cap set"}</span>
        {share >= 70 && <AlertTriangle className={cn("size-3.5 self-center", share >= 90 ? "text-danger" : "text-warning")} aria-hidden />}
      </p>
      {known && (
        <div role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={share}
          aria-valuetext={`${money(spent)} of ${money(cap)}, ${share} percent`} className="h-1 w-full rounded-full bg-surface-3 overflow-hidden">
          <div className={cn("h-full", tone)} style={{ width: `${share}%` }} />
        </div>
      )}
    </div>
  );
}
