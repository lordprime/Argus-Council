import { Download } from "lucide-react";
import { useRef, type ReactNode } from "react";

import { ChartCard, type TableData } from "@/components/insights/charts";
import { Button } from "@/components/ui";
import { downloadText } from "@/features/insights/logic";
import { DATA_CLASS } from "@/features/lab/logic";
import type { DataClass } from "@/features/lab/types";
import { toast } from "@/stores/toast";

import { DataClassBadge } from "./DataClassBadge";
import { chartFileName, chartSvg } from "./exportSvg";

/**
 * A ChartCard for the Lab. The data class shows beside the title in both views, fills its own column
 * of the table, and is drawn into the downloaded image.
 */
export function LabChartCard({ title, summary, source, dataClass, rowClass, table, children, className }: {
  title: string; summary: string; source: string; dataClass: DataClass;
  /** The class of each table row, where a scripted reference sits among model rows. */
  rowClass?: DataClass[]; table: TableData; children: ReactNode; className?: string;
}) {
  const plot = useRef<HTMLDivElement>(null);
  const meta = { title, source, dataClass };
  const save = () => {
    const svg = plot.current?.querySelector<SVGSVGElement>("svg[role='img']");
    if (svg) downloadText(chartFileName(meta), chartSvg(svg, meta), "image/svg+xml");
    else toast({ tone: "info", title: "Switch back to the chart to download its image" });
  };
  return (
    <ChartCard title={title} summary={summary} className={className}
      actions={<>
        <DataClassBadge value={dataClass} />
        <Button size="sm" variant="ghost" icon={Download} aria-label={`Download image of ${title}`} onClick={save}>Image</Button>
      </>}
      // Second, not last: a wide table scrolls, and the class has to stay in view.
      table={{
        columns: [table.columns[0]!, "Data class", ...table.columns.slice(1)],
        rows: table.rows.map(([first, ...rest], i) => [first!, DATA_CLASS[rowClass?.[i] ?? dataClass].label, ...rest]),
      }}>
      <div ref={plot} className="flex flex-col gap-3 min-w-0">{children}</div>
    </ChartCard>
  );
}
