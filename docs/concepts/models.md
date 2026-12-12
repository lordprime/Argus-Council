# Model Selection

Argus picks models for automatic councils and for cheaper "light" calls. It does this from what
your providers offer today, not from a list written into the code. A model that a provider retires
drops out of the pool. A new model appears on its own.

This page covers where the pool, the prices and the scores come from, how you can steer the
picks, and what happens when a model goes away. The pool, the scores and the picks are shown on the
[Models page](#the-models-page).

Explicit choices are never touched. A council whose members you set by hand, or a run that names a
model, keeps that model. Everything here shapes only automatic picks.

## Where the pool comes from

For each provider that has an API key, Argus asks the provider for its model list and keeps the
result for 10 minutes. A listed model is a candidate when:

- it is known to the built-in price or profile tables, or
- the price feed prices it (the feed lists only text models), or
- it is the provider's default model.

Other listed ids, such as embeddings, speech, image and moderation models, show on the Models page
under **Other models**. They are never picked automatically.

If the list cannot be read (an error, a 5 second timeout, or a provider with no list endpoint),
Argus falls back to the default model plus the suggested models for that kind of provider. These
are marked as availability unknown, and nothing is flagged as retired while the list is unknown.

CLI agent seats (subscription accounts) keep their own suggested-model lists.

## Prices

Every price on the page shows where it came from. Argus uses the first source that has the model:

1. **Listed.** The built-in price table. These are the prices the project vouches for.
2. **Feed.** The public price feed (see below).
3. **Reference.** The reference prices in the built-in profile table, or your own from
   `ARGUS_MODEL_PROFILES`.
4. **Estimated.** A guess from the model's name tier.

Subscription and self-hosted models keep their own bases, **Subscription** and **Self-hosted**.

Prices are used to compare models and to plan budgets. Billing is unchanged: the cost of a run is
still worked out from the built-in table and `ARGUS_MODEL_PRICING` only. A feed price never charges
anyone.

### The price feed

Argus reads OpenRouter's public model catalog, `https://openrouter.ai/api/v1/models`. This is one
anonymous GET request a day. It sends no key, no cookies and nothing about you or your runs. The
response is capped at 10 MB and the request times out after 15 seconds.

- The prices are stored in the database, so a restart does not lose them. A new copy replaces the
  old one only when a fetch succeeds. If a fetch fails, the last good copy stays in use.
- Argus fetches at startup when the stored copy is more than a day old, then once a day. An admin
  can refresh it at any time from the Models page.
- Entries with a missing, zero or negative price, and `:free` entries, are skipped.
- Catalog ids are matched to provider ids by the provider kind: `openai/`, `anthropic/`,
  `google/` (Gemini), `mistralai/`, `deepseek/` and `x-ai/` (xAI). OpenRouter keeps its own ids.
  Case, dots and hyphens are treated alike, so `claude-sonnet-5.5` matches `claude-sonnet-5-5`.
  A dated snapshot such as `gpt-6.2-sol-2026-09-01` matches its undated catalog id when the dated
  one is not listed. Kinds with no mapping, such as Groq and self-hosted servers, get no feed price.

To turn the feed off, set `ARGUS_MODEL_PRICE_FEED_URL=` to an empty value. No price is taken from
the feed then, even if an old copy is still stored; prices come from the other three sources, and
the page shows "Price feed off". Use this where outbound requests are
not allowed.

## Scores

A model's score has four dimensions: reasoning, coding, writing and speed, each from 0 to 100.
It blends a built-in **prior** with how the model did in your own runs.

The prior comes from the built-in profile table, then `ARGUS_MODEL_PROFILES`, then a guess from the
model's name. A guessed score never goes above 85 on any dimension, so a model that only has a
big-sounding name cannot outrank a built-in flagship. Your records can still move it. The measured part comes from your [performance records](performance.md) over the
last 90 days, grouped by `provider/model`.

For each model with records, Argus takes the mean of the shrunk rates of task success, citation
validity, `1 - fabricated citation rate` and claims upheld, each times 100. A rate with no data is
left out. Call the result `q`.

```
q       = mean of the available rates × 100
q̄       = mean of q over your models that have at least 5 seat records
adjust  = clamp((q − q̄) × 0.5, −15, +15)
weight  = n / (n + 20)              n = the model's seat records
score   = clamp(prior + weight × adjust, 0, 100)
```

Points to know:

- The records move a model relative to your other models, not on an absolute scale.
- With fewer than two models that have 5 or more seat records, there is nothing to compare, and
  every model keeps its prior.
- One run barely moves a score. With 20 records the weight is one half, and with a hundred it is
  about 0.83.
- The same adjustment applies to all four dimensions, because records do not say which dimension a
  failure came from.
- The blend is cached per account for 10 minutes. A finished run can take a few minutes to show up.

The page shows the source of each score: "built-in", "your settings" or "guessed from the name",
followed by the run adjustment, for example "built-in, +4 from 37 runs".

## How picks are made

For each role, Argus ranks the pool by how well a model fits the role's needs and by the cost of
the seat, weighted by the strategy:

- **Quality** weighs competence most.
- **Balanced** weighs competence and cost together.
- **Economy** weighs cost most.

The Models page runs the same code as the auto council, so the picks it shows are the picks a run
would make. See [Automatic councils and models](councils.md#automatic-councils-and-models) for
how a plan is built and fitted to a budget.

## Pins and exclusions

You can steer picks from the Models page.

- **Exclude** a model and it is never picked automatically, either for a seat or for a cheaper
  light call. It stays on the page.
- **Pin** a model to one or more roles. The auto council uses a pinned model for seats of that role
  whatever the strategy, as long as it is available and not excluded. If two models are pinned to
  the same role, the one with the higher blended score wins. A pinned (or excluded) model that the
  provider no longer lists stays on the page as **Unavailable**, is never picked, and its pin or
  exclusion can still be cleared.
- A custom role (one outside the built-in roles) takes no pin.

Pins and budgets:

- A pin replaces the strategy's choice, not the budget. If the pinned model does not fit the run's
  budget, the usual budget step treats it like any other choice, and the plan's notes say so.
- A pin on a provider the council does not otherwise use is fine. The seat uses that provider.
- The cheaper-model choice for light calls still applies to a pinned seat, but it never picks an
  excluded model.

## Retired models

A saved council can name a model that the provider no longer lists. Runs do not swap models
silently. Instead:

- The Models page shows a **Retired in councils** warning for each such seat, with a one-click
  **Replace** button. It sets the seat to the pick the chosen strategy makes for that role.
- Only seats on an API-key provider are checked, and only against a list that was read
  successfully. If a provider's list cannot be read, nothing from it is flagged. CLI agent seats
  are never flagged, because their lists are only suggestions.
- A seat's model counts as listed when its undated or normalised form is, so an alias, a dated
  release or Ollama's `name:latest` is not reported as gone.

If a run still calls a model that has been shut down, only that seat fails. The seat's error says
so, for example "gpt-5 is no longer offered by openai; pick another model on the Models page". The
provider's health is not marked as Error. Argus treats an HTTP 404, or an HTTP 400 whose code is
`model_not_found` or whose message names the requested model, as a missing model. This applies to
every provider kind.

## The Models page

Open **Connections → Models**.

- **Header.** A switch for the strategy (Quality, Balanced, Economy) and the feed status, such as
  "Prices updated 3 h ago from OpenRouter". Admins also get a **Refresh** button. It reads "Price
  feed off" when the feed is disabled and "No prices yet" before the first fetch.
- **Picks.** One row per role, with the model each strategy picks and its estimated cost per run.
  Pinned picks are marked.
- **Models.** Every runnable model, with its price and the basis of that price, its four scores
  and where they came from, whether the provider currently lists it, and actions to pin it to a
  role or exclude it. You can filter by provider, search by text, and show excluded models. The
  table sorts by the chosen strategy's fit for a role, chair by default.
- **Other models.** Collapsed. The listed models that are not chat models or have no price.
- **Retired in councils.** Shown only when a saved council uses a model that is gone.

## API

All routes are under `/api/v1`.

| Method and path | Who | What it does |
| --- | --- | --- |
| `GET /models?strategy=balanced` | Any signed-in user or key | The model entries (price, basis, prior, score, adjustment, evidence, availability, pins, exclusion and per-role utility), other models, picks per role and strategy, the roles, feed status and retired models in saved councils. `strategy` is `quality`, `balanced` or `economy` |
| `PUT /models/preferences` | Scope `providers:write` | Sets `{provider, model, excluded, pinned_roles}` for one model and returns its entry. An unknown role gives 422, a model with no provider of yours gives 404, and an empty pin list with `excluded: false` removes the preference, even for a model its provider no longer lists |
| `POST /models/feed/refresh` | Admin | Fetches the price feed now and returns `fetched_at` and `entries`. Gives 409 when the feed is off |
| `POST /councils/{id}/members/{member_id}/replace-model` | Scope `councils:write`, owner only | Body `{strategy}`. Sets the member's provider and model to that strategy's pick for its role |

Preferences belong to your account. Other users' councils and preferences are not visible.

## Caveats

- Scores built from your records are only as good as those records. Read the
  [caveats on the performance page](performance.md#caveats) first.
- Built-in priors are defaults, not benchmarks. Your records correct them over time.
- Feed prices come from a third party and can be wrong or late. They guide the choice, and the
  provider's own price list stays the final word.
