// Insights -> Performance: how roles, models and providers do across runs, with the uncertainty
// shown. Rates carry Wilson intervals, means a run-clustered one, models a Bradley-Terry rating with
// a bootstrap interval, and the regression check says whether last week really differs from before.

import { Download, Gauge } from "lucide-react";
import { useState, type ReactNode } from "react";

import { ChartCard } from "@/components/insights/charts";
import { InsightsPage } from "@/components/insights/InsightsPage";
import { ForestPlot, ReliabilityDiagram, type ForestRow } from "@/components/insights/statsCharts";
import { Badge, Button, Callout, Card, CardTitle, EmptyState, ErrorState, FilterBar, SelectField, Skeleton } from "@/components/ui";
import { downloadText, finite, fmtNum, fmtUsd } from "@/features/insights/logic";
import {
  groupsCsv, intervalText, leaderboardCsv, numText, pctText, rateLabel, regressionsCsv, SMALL_N, sortRateNames,
} from "@/features/performance/logic";
import {
  useAggregates, useLeaderboard, useRegressions, WINDOWS,
  type AggGroup, type AggMean, type GroupBy, type LeaderEntity, type Regression,
} from "@/features/performance/queries";

const DOCS = "https://github.com/lordprime/Argus-Council/blob/main/docs/concepts/performance.md";
const GROUPS: GroupBy[] = ["role", "model", "provider", "council", "mode"];
const ENTITIES: LeaderEntity[] = ["model", "role", "member"];
const PREFERRED_METRIC = "claim_upheld_rate";

type QueryLike<T> = { data?: T; isLoading: boolean; error: unknown; refetch: () => unknown };

/** Skeleton while loading, an error with retry when there is nothing to show, otherwise the content. */
function Async<T>({ q, children }: { q: QueryLike<T>; children: (data: T) => ReactNode }) {
  if (q.isLoading && !q.data) return <Card as="div" className="p-3 space-y-2" aria-hidden><Skeleton className="h-8" /><Skeleton className="h-8" /><Skeleton className="h-8" /></Card>;
  if (!q.data) return <Card><ErrorState error={q.error} onRetry={() => void q.refetch()} /></Card>;
  return <>{children(q.data)}</>;
}

function Export({ name, csv, json }: { name: string; csv: () => string; json: () => unknown }) {
  const stamp = new Date().toISOString().slice(0, 10);
  return (
    <>
      <Button size="sm" icon={Download} aria-label={`CSV of ${name}`} onClick={() => downloadText(`argus-${name}-${stamp}.csv`, csv(), "text/csv")}>CSV</Button>
      <Button size="sm" icon={Download} aria-label={`JSON of ${name}`} onClick={() => downloadText(`argus-${name}-${stamp}.json`, JSON.stringify(json(), null, 2), "application/json")}>JSON</Button>
    </>
  );
}

function DataTable({ title, caption, head, rows }: { title: string; caption: string; head: string[]; rows: ReactNode[][] }) {
  return (
    <div tabIndex={0} role="region" aria-label={title} className="relative overflow-x-auto">
      <table className="w-full text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead className="bg-surface-2 text-left text-xs text-fg-subtle">
          <tr>{head.map((h) => <th key={h} scope="col" className="px-3 py-2 font-medium whitespace-nowrap">{h}</th>)}</tr>
        </thead>
        <tbody className="divide-y divide-border">
          {rows.map((r, ri) => (
            <tr key={ri} className="hover:bg-surface-2">
              {r.map((c, ci) => ci === 0
                ? <th key={ci} scope="row" className="px-3 py-2 text-left font-medium max-w-56 truncate">{c}</th>
                : <td key={ci} className="px-3 py-2 tabular whitespace-nowrap">{c}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const orDash = (s: string) => s || "—";
const pText = (p: number | null) => (!finite(p) ? "—" : p < 0.001 ? "<0.001" : p.toFixed(3));

function meanText(name: string, m: AggMean | undefined) {
  if (!m || !finite(m.mean)) return "—";
  const f = (v: number) => (name === "cost_usd" ? fmtUsd(v) : fmtNum(Math.round(v * 100) / 100));
  const iv = finite(m.lo) && finite(m.hi) ? ` [${f(Math.min(m.lo, m.hi))}–${f(Math.max(m.lo, m.hi))}]` : "";
  return `${f(m.mean)}${iv}`;
}

const meanNames = (groups: AggGroup[]) => [...new Set(groups.flatMap((g) => Object.keys(g.means ?? {})))];

const sideText = (r: Regression, s: Regression["recent"]) => {
  if (!finite(s.value)) return "—";
  const v = r.kind === "rate" ? pctText(s.value) : r.metric === "cost_usd" ? fmtUsd(s.value) : fmtNum(Math.round(s.value));
  return `${v} (n=${s.n})`;
};

function effectText(r: Regression) {
  if (!finite(r.effect)) return "—";
  if (r.kind !== "rate") return `r = ${r.effect.toFixed(2)}`;
  const pts = (v: number) => `${v > 0 ? "+" : ""}${(v * 100).toFixed(1)}`;
  return `${pts(r.effect)} pts${finite(r.lo) && finite(r.hi) ? ` [${pts(Math.min(r.lo, r.hi))} to ${pts(Math.max(r.lo, r.hi))}]` : ""}`;
}

function status(r: Regression) {
  if (r.regressed) return <Badge tone="danger">Regressed</Badge>;
  if (r.improved) return <Badge tone="success">Improved</Badge>;
  return r.tested ? <Badge>No change</Badge> : <Badge tone="warning">Too few</Badge>;
}

function groupRows(groups: AggGroup[], metric: string): ForestRow[] {
  return groups.map((g) => {
    const r = g.rates?.[metric];
    const muted = r?.sufficient === false;
    const shrunk = finite(r?.shrunk) ? `shrunk ${pctText(r.shrunk)}` : "";
    return {
      label: muted ? `${g.label} (too few)` : g.label, value: r?.rate ?? null, lo: r?.lo ?? null, hi: r?.hi ?? null, n: r?.n, muted,
      note: [muted ? "too few trials" : "", shrunk].filter(Boolean).join(", ") || undefined,
    };
  });
}

function leaderRows(entries: { entity: string; rating: number | null; lo: number | null; hi: number | null; comparisons: number; provisional: boolean }[]): ForestRow[] {
  return entries.map((e) => ({
    label: e.provisional ? `${e.entity} (provisional)` : e.entity, value: e.rating, lo: e.lo, hi: e.hi, n: e.comparisons,
    muted: e.provisional, note: e.provisional ? "provisional" : undefined,
  }));
}

/** A tidy axis around every rating and interval, with the 1000 reference inside it. */
function ratingDomain(rows: ForestRow[]): [number, number] {
  const all = rows.flatMap((r) => [r.value, r.lo, r.hi]).filter(finite).concat(1000);
  return [Math.floor(Math.min(...all) / 50) * 50, Math.ceil(Math.max(...all) / 50) * 50];
}

export default function Performance() {
  const [groupBy, setGroupBy] = useState<GroupBy>("model");
  const [days, setDays] = useState<number>(30);
  const [picked, setPicked] = useState("");
  const [entity, setEntity] = useState<LeaderEntity>("model");
  const agg = useAggregates(groupBy, days);
  const board = useLeaderboard(entity, days);
  const regs = useRegressions(groupBy);

  const groups = agg.data?.groups ?? [];
  const metrics = sortRateNames(groups.flatMap((g) => Object.keys(g.rates ?? {})));
  const metric = metrics.includes(picked) ? picked : metrics.includes(PREFERRED_METRIC) ? PREFERRED_METRIC : metrics[0];
  const truncated = [agg.data?.truncated, board.data?.truncated, regs.data?.truncated].some(Boolean);

  return (
    <InsightsPage title="Performance"
      description="How roles, models and providers perform across runs, with the uncertainty shown."
      meta={agg.data ? <><Badge>{agg.data.records} seat records</Badge><Badge>Metrics v{agg.data.metrics_version}</Badge></> : undefined}>
      <FilterBar label="Performance filters">
        <SelectField label="Group by" value={groupBy} className="w-full sm:w-40" onChange={(e) => setGroupBy(e.target.value as GroupBy)}>
          {GROUPS.map((g) => <option key={g} value={g}>{g}</option>)}
        </SelectField>
        <SelectField label="Window" value={String(days)} className="w-full sm:w-40" onChange={(e) => setDays(Number(e.target.value))}>
          {WINDOWS.map((d) => <option key={d} value={d}>Last {d} days</option>)}
        </SelectField>
        <SelectField label="Metric" value={metric ?? ""} disabled={!metrics.length} className="w-full sm:w-64" onChange={(e) => setPicked(e.target.value)}>
          {metrics.length ? metrics.map((m) => <option key={m} value={m}>{rateLabel(m)}</option>) : <option value="">No rates yet</option>}
        </SelectField>
      </FilterBar>

      {truncated && (
        <Callout tone="warning" title="Results are truncated">
          The window holds more records than one request returns, so these numbers cover only part of it. Pick a shorter window for the full picture.
        </Callout>
      )}

      <Async q={agg}>
        {(a) => a.groups.length === 0 ? (
          <Card as="div"><EmptyState icon={Gauge} title="No performance records in this window" body="Scores are stored when a run finishes. Try a longer window." /></Card>
        ) : (
          <>
            <ChartCard title={metric ? rateLabel(metric) : "Rate"}
              summary="Each dot is the group's rate and the whisker its Wilson 95% interval. Faded rows have too few trials to lean on."
              actions={<Export name="groups" csv={() => groupsCsv(a.groups)} json={() => a} />}
              table={{
                columns: ["Group", "Rate", "95% interval", "Shrunk", "k / n", "Runs", "Enough data"],
                rows: a.groups.map((g) => {
                  const r = g.rates?.[metric ?? ""];
                  return [g.label, pctText(r?.rate), orDash(intervalText(r?.lo, r?.hi)), pctText(r?.shrunk), r ? `${r.k}/${r.n}` : "—", g.runs, r?.sufficient ? "yes" : "too few"];
                }),
              }}>
              {metric
                ? <ForestPlot rows={groupRows(a.groups, metric)} label={`${rateLabel(metric)} by ${a.group_by} with 95% intervals`} />
                : <p className="text-sm text-fg-subtle">No rates were reported for these groups.</p>}
              <p className="text-xs text-fg-subtle">Groups with fewer than {SMALL_N} trials are marked "too few". Shrunk values pull small groups toward the overall rate and are what the ordering uses.</p>
            </ChartCard>

            <Card className="p-4 flex flex-col gap-3 min-w-0">
              <CardTitle as="h2">Averages per seat per run</CardTitle>
              <p className="text-xs text-fg-subtle">Mean with a 95% interval whose standard error is clustered by run, so seats in one run are not counted as independent.</p>
              <DataTable title="Averages" caption="Mean per seat per run for each group, with a run-clustered 95% interval."
                head={["Group", "Runs", ...meanNames(a.groups).map(rateLabel)]}
                rows={a.groups.map((g) => [g.label, g.runs, ...meanNames(a.groups).map((m) => meanText(m, g.means?.[m]))])} />
            </Card>

            <ChartCard title="Calibration"
              summary="How well stated confidence matches what happened. Lower Brier, log loss and ECE are better; AUROC of 0.5 is chance."
              table={{
                columns: ["Group", "Claims", "Brier", "Log loss", "ECE", "ACE", "AUROC", "Overconfidence"],
                rows: a.groups.map((g) => [g.label, g.calibration?.n ?? 0, numText(g.calibration?.brier), numText(g.calibration?.log_loss), numText(g.calibration?.ece),
                  numText(g.calibration?.ace), numText(g.calibration?.auroc), numText(g.calibration?.overconfidence)]),
              }}>
              <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
                {a.groups.filter((g) => g.calibration?.bins?.length).map((g) => (
                  <section key={g.key} aria-label={`Calibration of ${g.label}`} className="flex flex-col gap-2 min-w-0">
                    <h3 className="text-sm font-semibold truncate" title={g.label}>
                      {g.label}{g.calibration.sufficient ? "" : " (too few)"}
                    </h3>
                    <ReliabilityDiagram bins={g.calibration.bins ?? []} label={`Reliability diagram for ${g.label}`} />
                  </section>
                ))}
              </div>
              {!a.groups.some((g) => g.calibration?.bins?.length) && <p className="text-sm text-fg-subtle">No group has calibration bins yet. The table view lists the scores.</p>}
            </ChartCard>
          </>
        )}
      </Async>

      <Async q={board}>
        {(b) => {
          const rows = leaderRows(b.entries);
          return (
            <ChartCard title={`Ratings by ${entity}`}
              summary={`Bradley-Terry rating from settled challenges, with a bootstrap 95% interval that resamples whole runs. Ranked once an entity has at least ${b.min_comparisons} comparisons across ${b.min_runs} runs; the rest are provisional and faded.`}
              actions={<>
                <SelectField label="Rank" value={entity} className="w-32" onChange={(e) => setEntity(e.target.value as LeaderEntity)}>
                  {ENTITIES.map((x) => <option key={x} value={x}>{x}</option>)}
                </SelectField>
                <Export name="leaderboard" csv={() => leaderboardCsv(b)} json={() => b} />
              </>}
              table={{
                columns: ["Entity", "Rank", "Rating", "95% interval", "Comparisons", "Runs", "Win rate"],
                rows: b.entries.map((e) => [e.entity, e.rank ?? "—", finite(e.rating) ? Math.round(e.rating) : "—",
                  finite(e.lo) && finite(e.hi) ? `[${Math.round(e.lo)}–${Math.round(e.hi)}]` : "—", e.comparisons, e.runs,
                  `${pctText(e.win_rate)} ${intervalText(e.win_rate_lo, e.win_rate_hi)}`.trim()]),
              }}>
              {rows.length ? (
                <ForestPlot rows={rows} domain={ratingDomain(rows)} reference={1000} format={(v) => String(Math.round(v))} label={`${entity} ratings with bootstrap 95% intervals`} />
              ) : <p className="text-sm text-fg-subtle">No challenges have settled in this window, so there is nothing to rank yet.</p>}
            </ChartCard>
          );
        }}
      </Async>

      <Async q={regs}>
        {(r) => (
          <Card className="p-4 flex flex-col gap-3 min-w-0">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="min-w-0 flex-1">
                <CardTitle as="h2">Regressions</CardTitle>
                <p className="text-xs text-fg-subtle">
                  The last 7 days against the 30 before, per {r.group_by}. A change counts only when its Holm-adjusted p is below {r.alpha}; groups with fewer
                  than {r.min_recent} recent or {r.min_baseline} baseline trials are not tested.
                </p>
              </div>
              <div className="flex items-center gap-2"><Export name="regressions" csv={() => regressionsCsv(r)} json={() => r} /></div>
            </div>
            {r.results.length === 0 ? <p className="text-sm text-fg-subtle">Nothing to compare yet.</p> : (
              <DataTable title="Regressions" caption="Recent against baseline for each group and metric, with the effect, its interval and both p-values."
                head={["Group", "Metric", "Recent", "Baseline", "Effect (95% interval)", "p", "Holm p", "Result"]}
                rows={r.results.map((x) => [x.label, rateLabel(x.metric), sideText(x, x.recent), sideText(x, x.baseline), effectText(x), pText(x.p), pText(x.p_adjusted), status(x)])} />
            )}
          </Card>
        )}
      </Async>

      <Card className="p-4 flex flex-col gap-1 text-xs text-fg-muted">
        <CardTitle as="h2">Methods</CardTitle>
        <p>
          Rates show a Wilson 95% interval and a Jeffreys-shrunk value for ordering. Means use a run-clustered standard error. Calibration reports Brier score,
          log loss, expected and adaptive calibration error (ECE, ACE) and AUROC. Models are rated with Bradley-Terry and a bootstrap that resamples runs.
          Regressions compare rates with a Newcombe interval and cost or latency with Mann-Whitney, with Holm correction across the table.
          {" "}<a href={DOCS} target="_blank" rel="noreferrer" className="text-accent hover:underline">Read the full definitions<span className="sr-only"> (opens in a new tab)</span></a>.
        </p>
      </Card>
    </InsightsPage>
  );
}
