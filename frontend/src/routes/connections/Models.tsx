import { Pin, RefreshCw } from "lucide-react";
import { useMemo, useState } from "react";

import { ConnectionsPage } from "@/components/connections/ConnectionsNav";
import {
  Badge, Button, Callout, Card, CardTitle, EmptyState, ErrorState, Segmented, SelectField, Skeleton, TextField, Toggle,
} from "@/components/ui";
import { isAdminUser, type SessionUser } from "@/features/admin/queries";
import { fmtUsd } from "@/features/insights/logic";
import {
  STRATEGIES, useModels, useRefreshFeed, useReplaceModel, useSetModelPreference,
  type ModelEntry, type ModelsResponse, type Pick, type PriceBasis, type Strategy,
} from "@/features/models/queries";
import { errorMessage } from "@/lib/api";
import { relTime } from "@/lib/format";
import { useSession } from "@/stores/session";
import { toast } from "@/stores/toast";

type Tone = "neutral" | "success" | "warning" | "danger" | "info";

const STRATEGY_LABEL: Record<Strategy, string> = { quality: "Quality", balanced: "Balanced", economy: "Economy" };
const BASIS: Record<PriceBasis, { label: string; tone: Tone; hint: string }> = {
  listed: { label: "Listed", tone: "success", hint: "Price the project bills with" },
  feed: { label: "Feed", tone: "info", hint: "From the OpenRouter price feed" },
  reference: { label: "Reference", tone: "neutral", hint: "From the built-in reference table" },
  estimated: { label: "Estimated", tone: "warning", hint: "Guessed from the model name" },
  subscription: { label: "Subscription", tone: "neutral", hint: "Covered by your vendor account" },
  self_hosted: { label: "Self-hosted", tone: "neutral", hint: "Runs on your own hardware" },
};
const DIMENSIONS = ["reasoning", "coding", "writing", "speed"] as const;

const finite = (n: unknown): n is number => typeof n === "number" && Number.isFinite(n);
/** Money for display: a missing, NaN or negative amount shows a dash instead of garbage. */
const money = (n: unknown) => (finite(n) && n >= 0 ? fmtUsd(n) : "—");
const score = (n: unknown) => (finite(n) ? String(Math.round(Math.min(100, Math.max(0, n)))) : "—");
const SCORE_SOURCE: Record<string, string> = {
  catalog: "built-in",
  configured: "your settings",
  heuristic: "guessed from the name",
};
/** Where the scores came from (the model's prior), plus how far the owner's own runs moved them. */
function scoreNote(m: ModelEntry) {
  const source = SCORE_SOURCE[m.prior?.source ?? ""] ?? "built-in";
  if (!finite(m.evidence) || m.evidence <= 0 || !finite(m.adjust)) return source;
  return `${source}, ${m.adjust >= 0 ? "+" : ""}${m.adjust.toFixed(1)} from ${m.evidence} runs`;
}

/** Utility of a model for a role under the current strategy; missing or odd values sort last. */
const utilityFor = (m: ModelEntry, role: string) => (finite(m.utility?.[role]) ? m.utility[role] : Number.NEGATIVE_INFINITY);

// ------------------------------------------------------------------ header
function FeedLine({ feed, isAdmin }: { feed?: ModelsResponse["feed"]; isAdmin: boolean }) {
  const refresh = useRefreshFeed();
  if (!feed) return null;
  const stamp = feed.fetched_at && !Number.isNaN(Date.parse(feed.fetched_at)) ? feed.fetched_at : null;
  const run = () =>
    refresh.mutate(undefined, {
      onSuccess: (r) => toast({ tone: "success", title: "Prices refreshed", body: `${r.entries} models priced.` }),
      onError: (e) => toast({ tone: "danger", title: "Could not refresh prices", body: errorMessage(e) }),
    });
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm text-fg-muted">
      {!feed.enabled ? <span>Price feed off</span>
        : !stamp ? <span>No prices yet</span>
        : <span>Prices updated <time dateTime={stamp} title={new Date(stamp).toLocaleString()}>{relTime(stamp)}</time> from OpenRouter</span>}
      {isAdmin && feed.enabled && (
        <Button size="sm" variant="ghost" icon={RefreshCw} loading={refresh.isPending} onClick={run}>Refresh prices</Button>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ picks
function PickCell({ pick }: { pick: Pick | null | undefined }) {
  if (!pick) return <span className="text-fg-subtle">No pick</span>;
  return (
    <div className="flex flex-col gap-0.5 min-w-0">
      <span className="font-mono text-xs break-all">{pick.model}</span>
      <span className="text-xs text-fg-subtle">{`${pick.provider}${finite(pick.seat_usd) ? ` · ${money(pick.seat_usd)} per run` : ""}`}</span>
      {pick.pinned && <Badge tone="info" className="self-start"><Pin className="size-3" aria-hidden />Pinned</Badge>}
    </div>
  );
}

function PicksCard({ data }: { data: ModelsResponse }) {
  const roles = data.roles ?? [];
  if (!roles.length) return null;
  return (
    <Card className="p-4 flex flex-col gap-3">
      <CardTitle as="h2">Picks by role</CardTitle>
      <p className="text-sm text-fg-muted">What an auto council would choose for each role under each strategy, with the estimated cost of that seat per run.</p>
      <div tabIndex={0} role="region" aria-label="Picks by role" className="relative overflow-x-auto">
        <table className="w-full text-sm">
          <caption className="sr-only">Picks by role: the model each strategy chooses and its estimated cost per run.</caption>
          <thead>
            <tr className="text-left text-xs text-fg-subtle">
              <th scope="col" className="py-2 pr-3 font-medium">Role</th>
              {STRATEGIES.map((s) => <th key={s} scope="col" className="py-2 pr-3 font-medium">{STRATEGY_LABEL[s]}</th>)}
            </tr>
          </thead>
          <tbody>
            {roles.map((role) => (
              <tr key={role} className="border-t border-border align-top">
                <th scope="row" className="py-2 pr-3 text-left font-medium">{role}</th>
                {STRATEGIES.map((s) => <td key={s} className="py-2 pr-3"><PickCell pick={data.picks?.[role]?.[s]} /></td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

// ------------------------------------------------------------------ models table
/** A disclosure with one checkbox per role; each tick saves straight away. */
function PinMenu({ m, roles, onSave, busy }: { m: ModelEntry; roles: string[]; onSave: (pinned: string[]) => void; busy: boolean }) {
  const [open, setOpen] = useState(false);
  const pinned = m.pinned_roles ?? [];
  const toggle = (role: string) => onSave(pinned.includes(role) ? pinned.filter((r) => r !== role) : [...pinned, role]);
  return (
    <div className="flex flex-col gap-1">
      <Button size="sm" variant="ghost" icon={Pin} aria-expanded={open} onClick={() => setOpen(!open)}>Pin to role…</Button>
      {open && (
        <fieldset disabled={busy} className="flex flex-col gap-1 rounded-md border border-border p-2">
          <legend className="sr-only">Pin {m.model} to roles</legend>
          {roles.map((role) => (
            <label key={role} className="flex items-center gap-2 text-xs">
              <input type="checkbox" checked={pinned.includes(role)} onChange={() => toggle(role)} />
              {role}
            </label>
          ))}
        </fieldset>
      )}
    </div>
  );
}

function ModelRow({ m, roles }: { m: ModelEntry; roles: string[] }) {
  const save = useSetModelPreference();
  const basis = BASIS[m.price?.basis];
  const send = (patch: { excluded?: boolean; pinned_roles?: string[] }) =>
    save.mutate({
      provider: m.provider, model: m.model, excluded: m.excluded, pinned_roles: m.pinned_roles ?? [], ...patch,
    }, { onError: (e) => toast({ tone: "danger", title: `Could not update ${m.model}`, body: errorMessage(e) }) });
  return (
    <tr className="border-t border-border align-top">
      <td className="py-2 pr-3">{m.provider}</td>
      <td className="py-2 pr-3 max-w-[22rem]">
        <span className="font-mono text-xs break-all">{m.model}</span>
        {m.excluded && <Badge className="ml-1">Excluded</Badge>}
        <p className="text-xs text-fg-subtle">Scores: {scoreNote(m)}</p>
        {(m.pinned_roles ?? []).length > 0 && <p className="text-xs text-fg-subtle">Pinned: {m.pinned_roles.join(", ")}</p>}
      </td>
      <td className="py-2 pr-3 whitespace-nowrap">
        <span className="tabular">{m.price ? `${money(m.price.input)} / ${money(m.price.output)}` : "—"}</span>{" "}
        <Badge tone={basis?.tone ?? "neutral"}><span title={basis?.hint}>{basis?.label ?? "Unknown"}</span></Badge>
      </td>
      {DIMENSIONS.map((d) => (
        <td key={d} className="py-2 pr-3 tabular">{score(m.score?.[d])}</td>
      ))}
      <td className="py-2 pr-3">
        {m.available === "yes" ? <Badge tone="success">Available</Badge>
          : m.available === "unknown" ? <Badge>Not checked</Badge>
          : <Badge tone="warning">Unavailable</Badge>}
      </td>
      <td className="py-2">
        <div className="flex flex-wrap items-start gap-1">
          <PinMenu m={m} roles={roles} busy={save.isPending} onSave={(pinned_roles) => send({ pinned_roles })} />
          <Button size="sm" variant="ghost" loading={save.isPending} onClick={() => send({ excluded: !m.excluded })}>
            {m.excluded ? "Include" : "Exclude"}
          </Button>
        </div>
      </td>
    </tr>
  );
}

function ModelsCard({ data }: { data: ModelsResponse }) {
  const [provider, setProvider] = useState("");
  const [query, setQuery] = useState("");
  const [showExcluded, setShowExcluded] = useState(false);
  const roles = data.roles ?? [];
  const [chosenRole, setRole] = useState("chair");
  const role = roles.includes(chosenRole) ? chosenRole : (roles[0] ?? "");
  const all = useMemo(() => data.models ?? [], [data.models]);
  const providers = useMemo(() => [...new Set(all.map((m) => m.provider))].sort(), [all]);
  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    return all
      .filter((m) => (showExcluded || !m.excluded) && (!provider || m.provider === provider) && (!q || m.model.toLowerCase().includes(q)))
      .sort((a, b) => utilityFor(b, role) - utilityFor(a, role) || 0);
  }, [all, provider, query, showExcluded, role]);

  return (
    <Card className="p-4 flex flex-col gap-3">
      <CardTitle as="h2">Models</CardTitle>
      <div className="flex flex-wrap items-end gap-3">
        <SelectField label="Provider" value={provider} onChange={(e) => setProvider(e.target.value)}>
          <option value="">All providers</option>
          {providers.map((p) => <option key={p} value={p}>{p}</option>)}
        </SelectField>
        <SelectField label="Sort by role fit" value={role} onChange={(e) => setRole(e.target.value)}>
          {roles.map((r) => <option key={r} value={r}>{r}</option>)}
        </SelectField>
        <TextField label="Search models" type="search" value={query} onChange={(e) => setQuery(e.target.value)} />
        <Toggle label="Show excluded" checked={showExcluded} onChange={setShowExcluded} />
      </div>
      {rows.length === 0 ? (
        <p className="text-sm text-fg-muted py-6 text-center">No models match these filters.</p>
      ) : (
        <div tabIndex={0} role="region" aria-label="Models" className="relative overflow-x-auto">
          <table className="w-full text-sm">
            <caption className="sr-only">Models you can run: price per million tokens, scores out of 100, availability and actions. Each row notes where its scores came from.</caption>
            <thead>
              <tr className="text-left text-xs text-fg-subtle">
                {["Provider", "Model", "Price per Mtok (in / out)", "Reasoning", "Coding", "Writing", "Speed", "Status", "Actions"].map((h) => (
                  <th key={h} scope="col" className="py-2 pr-3 font-medium">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>{rows.map((m, i) => <ModelRow key={`${m.provider}/${m.model}/${i}`} m={m} roles={roles} />)}</tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

// ------------------------------------------------------------------ retired + other
function RetiredCallout({ data, strategy }: { data: ModelsResponse; strategy: Strategy }) {
  const replace = useReplaceModel();
  const items = data.retired_in_councils ?? [];
  if (!items.length) return null;
  return (
    <Callout tone="warning" title="Saved councils use models that are no longer offered">
      <ul className="mt-1 flex flex-col gap-2">
        {items.map((r) => (
          <li key={`${r.council_id}/${r.member_id}`} className="flex flex-wrap items-center gap-2">
            <span><code className="font-mono text-xs break-all">{r.model}</code> ({r.provider}) in {r.council_name}, {r.member_name} ({r.role})</span>
            <Button size="sm" loading={replace.isPending && replace.variables?.memberId === r.member_id}
              aria-label={`Replace with ${strategy} pick for ${r.member_name} in ${r.council_name}`}
              onClick={() => replace.mutate({ councilId: r.council_id, memberId: r.member_id, strategy }, {
                onSuccess: () => toast({ tone: "success", title: `Replaced ${r.model}` }),
                onError: (e) => toast({ tone: "danger", title: "Could not replace the model", body: errorMessage(e) }),
              })}>
              Replace with {strategy} pick
            </Button>
          </li>
        ))}
      </ul>
    </Callout>
  );
}

function OtherModels({ data }: { data: ModelsResponse }) {
  const other = data.other_models ?? [];
  if (!other.length) return null;
  return (
    <details className="rounded-lg border border-border p-3 text-sm">
      <summary className="cursor-pointer font-medium">Other models ({other.length})</summary>
      <p className="text-xs text-fg-subtle mt-1">Listed by your providers but not chat models, or not priced. They are never picked automatically.</p>
      <ul className="mt-2 flex flex-wrap gap-1">
        {other.map((o, i) => <li key={`${o.provider}/${o.model}/${i}`}><Badge className="font-mono"><span className="break-all">{o.provider}/{o.model}</span></Badge></li>)}
      </ul>
    </details>
  );
}

// ------------------------------------------------------------------ page
export default function Models() {
  const { user } = useSession();
  const isAdmin = isAdminUser(user as SessionUser | null);
  const [strategy, setStrategy] = useState<Strategy>("balanced");
  const q = useModels(strategy);
  const data = q.data;

  return (
    <ConnectionsPage title="Models"
      description="What each model costs and how it scores, and which one an auto council would pick for each role."
      actions={<Segmented label="Strategy" size="sm" value={strategy} onChange={setStrategy}
        options={STRATEGIES.map((s) => ({ value: s, label: STRATEGY_LABEL[s] }))} />}>
      {q.isLoading ? (
        <div className="flex flex-col gap-3"><Skeleton className="h-10 w-72" /><Skeleton className="h-48 w-full" /><Skeleton className="h-64 w-full" /></div>
      ) : !data ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : (
        <div className="flex flex-col gap-4">
          <FeedLine feed={data.feed} isAdmin={isAdmin} />
          <RetiredCallout data={data} strategy={strategy} />
          {(data.models ?? []).length === 0 ? (
            <Card><EmptyState title="No models yet" body="Connect a provider and its models will show up here." /></Card>
          ) : (
            <>
              <PicksCard data={data} />
              <ModelsCard data={data} />
            </>
          )}
          <OtherModels data={data} />
        </div>
      )}
    </ConnectionsPage>
  );
}
