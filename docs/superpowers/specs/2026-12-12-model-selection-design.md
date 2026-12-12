# Model selection that keeps itself current

Date: 2026-12-12. Status: draft for approval.

## Why

A run's chair seat was given `gpt-5`, which OpenAI shut down on 2026-12-11. The call failed with a
404 and the whole OpenAI provider showed "Error". The cause is structural: the auto council picks
models from a fixed suggestion list per provider (`argus/providers/catalog.py`), scored and priced
from fixed tables (`argus/providers/profiles.py`, `argus/providers/pricing.py`). Nothing checks
what a provider actually serves today or what it costs. Every model release or retirement needs a
code change, and until someone makes it, councils pick dead models and "cheapest" is a guess.

The user wants a model selection page that adjusts itself to the cheapest and the best-performing
models, without anyone editing lists.

## Goals

- Candidates come from each connected provider's **live model list**, so retired models drop out
  and new ones appear on their own.
- Prices come from a **public price feed** (OpenRouter's model catalog), refreshed daily, so
  "cheapest" uses real prices for new models.
- A model's score **blends** the built-in prior with how it actually did in the owner's runs
  (the Performance records), weighted by how much evidence there is.
- A **Models page** shows every runnable model with its price, score and their sources, the pick
  each strategy (quality / balanced / economy) makes for each role, and lets the owner pin a model
  to a role or exclude a model.

## Non-goals

- Billing is unchanged: `pricing.py` stays the only source of billed cost. The feed is used to
  compare models, never to charge. (Unknown models billing at 0 is a separate, existing issue.)
- No benchmark feed for quality scores; quality comes from priors plus the owner's own records.
- CLI agent seats (subscription accounts) keep their current suggested-model lists.

## Anti-goals

- A run must never fail because the feed, a model list or the records are unavailable: every
  layer falls back to the one below it (see Fallbacks).
- The feed must never send anything about the user: it is one anonymous GET of a public URL.
- The page must not hide where a number came from: every price and score shows its source.

## Approaches considered

1. **Live lists + public price feed (chosen).** Live lists fix the candidate pool; OpenRouter's
   public catalog (`GET https://openrouter.ai/api/v1/models`, no key) gives per-token prices for
   most hosted models. Cost: one outbound request a day, and mapping between catalog ids
   (`openai/gpt-6.2-sol`) and provider ids (`gpt-6.2-sol`). Can be turned off.
2. **Live lists only.** No new outbound call, but prices for new models stay name-based estimates
   until someone edits the tables: the same staleness that caused this bug.
3. **Ask a model to research current models and prices.** Rejected: unreliable, costs tokens.

The user picked approach 1, and the blended score (priors plus own records).

## Design

### 1. Model catalog service (`argus/services/model_catalog.py`, new)

One service the auto council, the runtime's cheaper-seat choice (`argus/runtime/models.py`,
`cheapest_strong`) and the API all use, so they agree on what is runnable and what it costs.
It replaces the per-call-site loops over `suggested_models`; `autocouncil.candidates` is extended to
read from it rather than duplicated.

For an owner it returns one entry per runnable (provider, model):

- provider name, kind, model id
- price: input and output USD per Mtok, `basis` in `listed` (pricing.py), `feed` (OpenRouter),
  `reference` (profiles.py table), `estimated` (name tier), `subscription`, `self_hosted`
- prior profile (reasoning, coding, writing, speed) and its source (`catalog` / `configured` /
  `heuristic`)
- measured adjustment and its evidence (seat records, runs)
- blended profile
- `available`: listed by the provider now (or `unknown` when the list could not be read)
- owner preferences: pinned roles, excluded

**Candidate pool per API-key provider config:**

- The provider's live list (`provider.list_models()`), cached per owner and provider for 10
  minutes (reuse the existing `llm.cache` key `("models", owner, name)` that
  `GET /providers/{name}/models` already uses).
- Keep only chat models: a listed model is a candidate when it is known to `pricing.py` or
  `profiles.py`, or priced by the feed (the feed lists only text-generation models), or is the
  config's `default_model`. Other listed ids (embeddings, speech, image, moderation) are shown on
  the page under "Other models" and never auto-picked.
- When the list cannot be read (error, timeout of 5 s, provider without a list endpoint), fall
  back to `default_model` plus the kind's `suggested_models`, marked `available: unknown`.
- System providers and self-hosted kinds behave as today, except that they also use the live list
  when one can be read.

### 2. Price feed

- Source: `GET https://openrouter.ai/api/v1/models`, read `data[].id` and
  `data[].pricing.prompt` / `pricing.completion` (USD per token, strings) and convert to USD/Mtok.
  Skip entries with missing, zero or negative prices, and any whose id contains `:free`.
- Stored in a new global table `model_prices` (catalog id, input, output, fetched_at; no owner: the
  feed is public), replaced as a whole in one transaction on each successful fetch, so a restart
  does not lose it and a failed fetch keeps the last good copy. Several API workers may refresh at
  the same time; the replace is idempotent, so no lock is needed beyond skipping a fetch when the
  stored copy is younger than a day.
- Refreshed by a background task once a day and at startup when the stored copy is older than a
  day; also on demand from the Models page (admin only). Fetch timeout 15 s, response capped at
  10 MB, plain HTTPS GET with the API's generic user agent, no cookies, no key.
- Setting `ARGUS_MODEL_PRICE_FEED_URL`, default the OpenRouter URL; empty turns the feed off.
  Operators whose egress forbids it leave it empty and get approach 2's behaviour.
- **Id mapping** from provider kind to catalog prefix: `openai` → `openai/`, `anthropic` →
  `anthropic/`, `gemini` → `google/`, `mistral` → `mistralai/`, `deepseek` → `deepseek/`, `xai` →
  `x-ai/`; the `openrouter` kind uses its ids as they are. Anthropic's catalog ids use dots
  (`claude-sonnet-5.5`) where the API uses hyphens (`claude-sonnet-5-5`): normalise both sides by
  lower-casing and treating `.` and `-` the same before matching. Kinds with no mapping (groq,
  self-hosted, mock) get no feed price. Dated snapshots (`gpt-6.2-sol-2026-09-01`) match their
  undated catalog id when the dated one is not listed.
- **Price precedence:** `pricing.py` (prices the project vouches for and bills with) > feed >
  `profiles.py` reference table > name-tier estimate. Self-hosted and subscription keep their
  bases.

### 3. Blended score

The prior stays as today (`profile_for`: catalog table, `ARGUS_MODEL_PROFILES`, then the name
heuristic). The measured part comes from the owner's Performance records over the last 90 days,
grouped by `provider/model` (the existing `aggregate.load_records` with `group_by="model"` and
`aggregate.summarise`):

- Measured quality `q` (0-100) for a model is the mean of the available shrunk rates
  `task_success_rate`, `citation_validity`, `1 - fabricated_citation_rate`, `claim_upheld_rate`
  (each 0-1, times 100). Rates without data are left out of the mean; a model with none has no `q`.
- Its adjustment is `clamp((q - q̄) * 0.5, -15, +15)`, where `q̄` is the owner's mean `q` across
  their models, so the records move a model relative to the owner's other models rather than on
  an absolute scale. `q̄` counts only models with at least 5 seat records; with fewer than two
  such models there is nothing to compare against and every model keeps its prior (my call).
- Weighted by evidence: `w = n / (n + 20)`, with `n` the model's seat records. The blended score
  on every dimension is `prior + w * adjustment`, clamped to 0-100. One run barely moves it;
  a hundred move it most of the way.
- The adjustment is the same on all four dimensions (the records do not say which dimension a
  failure came from). Per-role measurement is left for later, when there is enough data.
- Computed when the catalog is read and cached per owner for 10 minutes; recording a run does not
  invalidate it (a few minutes of lag is fine).

### 4. Preferences

New table `model_preferences` (owner_id, provider, model, excluded bool, pinned_roles list of
role names), unique on (owner_id, provider, model).

- **Excluded:** never picked by the auto council or by `cheapest_strong`; still listed on the page.
- **Pinned to a role:** roles are the fixed set in `ROLE_NEEDS` (chair, analyst, critic, writer,
  monitor, …), stored as a list of those names and validated against it. A seat with a custom role
  falls back to the default need today (`role_need`), so it takes no pin (my call). The auto council
  uses a pinned model for seats of that role whatever the strategy, as long as it is available
  and not excluded. If two models are pinned to the same role, the higher blended score wins. A
  pinned model that is no longer available is skipped and the page flags it.
- **Pins and budgets** (my call): a pin replaces the strategy's choice, not the budget. If the
  pinned model does not fit the run's budget, the existing budget step (`_fit_budget`,
  `shed_for_budget`) treats it like any other choice and the plan's notes say so. A pin on a
  provider the council does not otherwise use is fine: the seat simply uses that provider.
  `cheapest_strong` (cheaper models for light moves on the seat's own provider) still applies to
  a pinned seat, since it changes only light calls, and it never picks an excluded model.
- Explicit choices are untouched: a council with members set by hand, or a run that names a model,
  keeps that model. Preferences shape only automatic picks.

### 5. Retired models in saved councils

A council saved with a model the provider no longer lists (like `gpt-5`) shows a warning on the
Models page ("used by council X, no longer offered") with a one-click "replace with this
strategy's pick for that role". Runs do not swap models silently. Only a model missing from a list
that was read successfully counts as retired; when a provider's list cannot be read
(`available: unknown`) nothing is flagged.

### 6. API (`argus/api/v1/models.py`, new; scope `providers:write` for changes)

- `GET /api/v1/models?strategy=balanced` → `{ models: [...entries], other_models: [...],
  picks: { role: { quality, balanced, economy } }, feed: { enabled, source, fetched_at, entries },
  retired_in_councils: [...] }`. `picks` uses the same `ranked`/`assign_models` code the auto
  council runs, so the page shows exactly what a run would do.
- `PUT /api/v1/models/preferences` with `{ provider, model, excluded, pinned_roles }`.
- `POST /api/v1/models/feed/refresh` (`AdminPrincipal`, `argus/api/deps.py`) → refetch now,
  returns the new `fetched_at` and count.
- `POST /api/v1/councils/{id}/members/{member_id}/replace-model` with `{ strategy }` for the
  retired-model fix, scope `councils:write`, owner's councils only.
- `GET /api/v1/models` needs only an authenticated principal (it reads the owner's providers).

### 7. Models page (`/connections/models`, new tab in Connections)

- Header: strategy switch (Quality / Balanced / Economy), feed status ("Prices updated 3 h ago
  from OpenRouter · Refresh"; "Price feed off" when disabled).
- **Picks** card: one row per role (chair, analyst, critic, writer, monitor, and the rest of
  `ROLE_NEEDS`), the model each strategy picks and its estimated cost per run, which is the
  existing `fit().seat_usd` (the role's typical calls and tokens times the price). Pinned picks are
  marked.
- **Models** table: provider, model, input/output price with a basis badge (Listed, Feed,
  Reference, Estimated, Subscription, Self-hosted), score per dimension with a source note
  ("built-in, +4 from 37 runs"), availability, and actions (Pin to role…, Exclude / Include).
  Filters: provider, text search, show excluded. Sorted by the current strategy's utility for a
  chosen role, default chair.
- **Other models** (collapsed): listed by providers but not chat models or not priced.
- **Retired in councils** callout when any saved council uses a model that is gone.
- Follows the existing Connections page patterns (`Providers.tsx`): `PageHeader`, cards, accessible
  table with caption and scroll region, empty and error states.

### 7a. Immediate fix shipped with this work

- OpenAI `suggested_models` becomes `gpt-6.3-astra`, `gpt-6.2-sol`, `gpt-6-luna` (fallback when the
  live list cannot be read).
- Priors added to `profiles.py` (defaults, not benchmarks; my call, to be corrected by records):
  `gpt-6.3-astra` 94/93/90/50, `gpt-6.2-sol` 88/87/86/70, `gpt-6.1-terra` 80/78/82/85,
  `gpt-6-luna` 66/64/66/95. `gpt-5*` entries stay for old records.
- A failed call whose error is "model not found" marks the **seat** failed with a clear message ("gpt-5 is no longer offered by openai;
  pick another model on the Models page") instead of marking the provider's health as Error.
  Detection, for every provider kind: HTTP 404, or 400 whose error code is `model_not_found` or
  whose message contains the requested model id. One check in `argus/providers/health.py`
  (`classify_error` gains a `model_missing` outcome), not per-provider string tables (my call).

## Fallbacks (in order)

Price: pricing.py → feed (last good copy) → reference → estimate.
Candidates: live list (10 min cache) → default model + suggestions.
Score: prior + weighted records → prior alone.
Picks: preferences → strategy ranking → the existing fallback route.

## Testing

Unit tests for id mapping and normalisation, price precedence, feed parsing (good, malformed,
empty, huge, free and zero-priced entries, network failure keeping the last copy), candidate
filtering (chat vs other models, list failure fallback), blend maths (no records, few, many,
extreme rates, single model), preferences (exclude, pin, conflicting pins, pinned but
unavailable), retired-model detection and replacement, the API (auth, scopes, other owners), and
the page (states, filters, pin/exclude flows, accessibility with axe). No test calls the real
feed; it is stubbed with an httpx mock transport as `features.py` does.

## Left to the builder

Table and migration details, the background task's scheduling hook (reuse the retention
scheduler's pattern), cache keys, component structure of the page, and exact copy.
