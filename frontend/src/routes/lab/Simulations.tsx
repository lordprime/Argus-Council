import { RotateCcw } from "lucide-react";
import { useState, type FormEvent } from "react";

import { LabChartCard } from "@/components/lab/LabChartCard";
import { LabPage } from "@/components/lab/LabPage";
import { Panel } from "@/components/lab/parts";
import { SimulationChart } from "@/components/lab/SimulationChart";
import { Button, Card, ErrorState, Skeleton, TextField } from "@/components/ui";
import { count, parseAgents, percent } from "@/features/lab/logic";
import { useSimulation } from "@/features/lab/queries";
import type { Simulation, SimulationParams } from "@/features/lab/types";

const DEFAULTS: SimulationParams = { kind: "team_fdr", tests: 160, real_effects: 0, agents: [1, 2, 4, 8, 16], datasets: 20_000, seed: 20270102 };
/** The server's own limits, said beside the field instead of after a failed run. */
const LIMIT = { tests: 2000, datasets: 200_000, sizes: 8, cells: 64_000_000 };
type Field = "tests" | "real_effects" | "agents" | "datasets" | "seed";
type Draft = Record<Field, string>;
const toDraft = (p: SimulationParams): Draft => ({
  tests: String(p.tests), real_effects: String(p.real_effects), agents: p.agents.join(", "), datasets: String(p.datasets), seed: String(p.seed),
});

/** The inputs as parameters, or a message per field that cannot be used. */
function read(d: Draft): { params?: SimulationParams; errors: Partial<Draft> } {
  const errors: Partial<Draft> = {};
  const whole = (f: Field, min: number, max = Number.MAX_SAFE_INTEGER) => {
    const n = Number(d[f]);
    if (!d[f].trim() || !Number.isInteger(n) || n < min || n > max) {
      errors[f] = `Enter a whole number from ${min}${max < Number.MAX_SAFE_INTEGER ? ` to ${count(max)}` : ""}.`;
    }
    return n;
  };
  const tests = whole("tests", 1, LIMIT.tests);
  const real_effects = whole("real_effects", 0);
  const datasets = whole("datasets", 1, LIMIT.datasets);
  const seed = whole("seed", 0);
  const agents = parseAgents(d.agents);
  if (!agents) errors.agents = "Enter whole numbers from 1, with commas.";
  else if (agents.length > LIMIT.sizes) errors.agents = `Enter up to ${LIMIT.sizes} team sizes.`;
  else if (!errors.tests && agents.some((a) => a > tests)) errors.agents = "A team cannot have more agents than tests.";
  if (!errors.real_effects && !errors.tests && real_effects > tests) errors.real_effects = "This cannot be more than the tests.";
  if (!errors.datasets && !errors.tests && tests * datasets > LIMIT.cells) errors.datasets = `With ${count(tests)} tests, enter up to ${count(Math.floor(LIMIT.cells / tests))}.`;
  return Object.keys(errors).length || !agents ? { errors } : { params: { kind: "team_fdr", tests, real_effects, agents, datasets, seed }, errors };
}

function Chart({ sim, asked }: { sim: Simulation; asked: SimulationParams }) {
  const p = { ...asked, ...sim.params };
  const sizes = [...new Set(sim.series.flatMap((s) => s.points.map((x) => x.agents)))].sort((a, b) => a - b);
  const at = (id: string, a: number) => sim.series.find((s) => s.id === id)?.points.find((x) => x.agents === a);
  const setup = `${count(p.datasets)} datasets per team size, ${count(p.tests)} tests, ${count(p.real_effects)} real effects, seed ${p.seed}`;
  return (
    <LabChartCard title="Chance of at least one false finding" dataClass={sim.data_class} summary={`${setup}.`} source={`Argus Lab simulation. ${setup}.`}
      table={{
        columns: ["Agents", ...sim.series.map((s) => s.label)],
        rows: sizes.map((a) => [String(a), ...sim.series.map((s) => percent(at(s.id, a)?.rate))]),
      }}>
      {sizes.length ? <SimulationChart series={sim.series} tests={p.tests} label="Chance of at least one false finding by number of agents, scripted teams." />
        : <p className="text-sm text-fg-muted">The simulation returned no points. Try other team sizes.</p>}
      <p className="text-xs text-fg-subtle">
        Every agent tests at the 5% level. The lines differ only in who corrects for the number of tests, and for how many. Bars around a point show its 95% interval where it is wide enough to see.
      </p>
    </LabChartCard>
  );
}

export default function Simulations() {
  const [draft, setDraft] = useState(() => toDraft(DEFAULTS));
  const [params, setParams] = useState(DEFAULTS);
  const q = useSimulation(params);
  const { params: next, errors } = read(draft);
  const changed = JSON.stringify(next) !== JSON.stringify(params);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!next) return;
    if (changed) setParams(next);
    else void q.refetch();
  };
  const field = (f: Field, label: string, hint?: string) => (
    <TextField label={label} hint={hint} inputMode={f === "agents" ? "text" : "numeric"} value={draft[f]} error={errors[f]}
      onChange={(e) => setDraft((d) => ({ ...d, [f]: e.target.value }))} />
  );
  return (
    <LabPage title="Simulations" description="Scripted teams. No model, no cost, repeatable from the seed.">
      <div className="grid items-start gap-4 lg:grid-cols-[17rem_1fr]">
        <Panel title="Set up" description="Team false discovery: a team splits a set of tests and reports what it finds.">
          <form onSubmit={submit} noValidate className="grid grid-cols-2 items-start gap-3 lg:grid-cols-1">
            {field("tests", "Tests")}
            {field("real_effects", "Real effects", "0 means there is nothing to find.")}
            {field("agents", "Agents", "Team sizes, with commas.")}
            {field("datasets", "Datasets")}
            {field("seed", "Seed", "The same seed gives the same answer.")}
            <Button type="submit" variant="primary" icon={RotateCcw} loading={q.isFetching} disabled={!next} className="mt-6 lg:mt-0">Run again</Button>
            <p role="status" className="col-span-full text-xs text-fg-muted">{changed && next && !q.isFetching ? "The inputs changed. The chart still shows the last run." : ""}</p>
          </form>
        </Panel>
        <div className="min-w-0">
          {q.error && !q.isFetching ? <Card><ErrorState error={q.error} title="The simulation did not run" onRetry={() => void q.refetch()} /></Card>
            : q.data ? <Chart sim={q.data} asked={params} />
              : <Card as="div" className="p-4 space-y-3"><span role="status" className="sr-only">Running the simulation</span><Skeleton className="h-5 w-64" /><Skeleton className="h-80" /></Card>}
        </div>
      </div>
    </LabPage>
  );
}
