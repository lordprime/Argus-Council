# Model Selection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Auto councils and the runtime pick from each provider's live models, priced from a daily public feed and scored by priors blended with the owner's Performance records, with a Models page to see picks and pin or exclude models.

**Architecture:** Everything that chooses a model already goes through `argus.services.autocouncil.candidates` (the auto council, and the runtime via `argus.tools.spawn._pool` → `argus.runtime.models._choose`). That function is extended to read live lists, feed prices, blend adjustments and preferences; `Candidate` carries the extra data; `price_for` gains the feed layer. A new `PriceFeed` service owns the feed, a new `argus/services/model_catalog.py` builds the page's view, and a new `/api/v1/models` router serves it.

**Tech Stack:** FastAPI, SQLAlchemy async + Alembic, httpx, pytest; React + TanStack Query + Tailwind, vitest.

**Spec:** `docs/superpowers/specs/2026-12-12-model-selection-design.md` (read it with this plan).

## Global Constraints

- User rules: OOP, extend existing functions instead of adding parallel helpers, short human comments, tests cover good, bad, expected-error, unexpected and absurd inputs.
- Billing is untouched: `argus/providers/pricing.py` stays the only billed price.
- Price precedence: `listed` (pricing.py) > `feed` > `reference` > `estimated`; `subscription` and `self_hosted` unchanged.
- Feed: `GET https://openrouter.ai/api/v1/models`, setting `ARGUS_MODEL_PRICE_FEED_URL` (default that URL, empty = off), timeout 15 s, body cap 10 MB, refresh when older than 1 day, no key, no cookies.
- Live list cache: 10 minutes, the existing `llm.cache.key("models", str(owner_id), name)`; list timeout 5 s.
- Blend: `q` = mean of available shrunk rates `task_success_rate`, `citation_validity`, `1 - fabricated_citation_rate`, `claim_upheld_rate` × 100; adjustment `clamp((q - q̄) * 0.5, -15, 15)`; `q̄` over models with ≥ 5 seat records, none when fewer than 2 such models; weight `n / (n + 20)`; window 90 days; same adjustment on all four dimensions; clamp result to 0-100.
- Roles for pins: keys of `ROLE_NEEDS` only.
- Never fail a run because the feed, a list or the records are unavailable.
- Backend checks: `uv run ruff check`, `uv run ruff format --check`, `uv run pytest -q <files>` from `backend/`. Frontend: `npm run typecheck`, `npx eslint <files>`, `npx vitest run <files>` from `frontend/`.
- Do not commit; the coordinator commits.

## Review Focus

- OpenRouter returns prices as strings like `"0.0000025"`, sometimes `"-1"` or `"0"` (variable/free): only positive finite numbers are used.
- A provider whose list endpoint returns hundreds of ids (OpenAI: embeddings, tts, dall-e): only chat models become candidates.
- An owner with no Performance records, or one model only: every model keeps its prior (adjustment 0).
- A model pinned to a role and then excluded, or pinned and retired: never picked; the page flags it.
- The feed down at startup with no stored copy: prices fall back to reference/estimate and the page says "no prices yet".

---

### Task 1: Model-missing errors and current OpenAI models

**Files:**
- Modify: `backend/argus/providers/health.py`, `backend/argus/services/llm.py:328-330,394-397`, `backend/argus/providers/catalog.py:48`, `backend/argus/providers/profiles.py:60-100`
- Test: `backend/tests/test_provider_health.py` (extend if it exists, else create), `backend/tests/test_model_profiles.py` (extend or create)

**Interfaces:**
- Produces: `is_model_missing(exc: BaseException, model: str) -> bool` in `argus/providers/health.py`.

- [ ] **Step 1: Failing tests.** `is_model_missing` is True for `ProviderError(status=404)`, for `ProviderError(status=400)` whose message contains `model_not_found`, and for a 400 whose message contains the requested model id; False for 401, 429, 500, a 400 about something else, a non-ProviderError, an empty model string. A router test: a fake provider raising a 404 model error on `complete` leaves the provider's health unchanged (no `note_health` call / status stays `unknown`) and re-raises a `ProviderError` whose message is `"{model} is no longer offered by {provider}; pick another model on the Models page"`. Profiles: `profile_for("gpt-6.3-astra")` is `(94, 93, 90, 50)`, `gpt-6.2-sol` `(88, 87, 86, 70)`, `gpt-6.1-terra` `(80, 78, 82, 85)`, `gpt-6-luna` `(66, 64, 66, 95)`; `KINDS["openai"].suggested_models == ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6-luna")`.
- [ ] **Step 2:** Run them; expect failures.
- [ ] **Step 3:** Implement. In both `except ProviderError` branches of `LLMRouter`, check `is_model_missing(exc, request.model)` before `note_health`; when true skip health and raise the new `ProviderError` (keep `status`, `retryable=False`). Keep `gpt-5*` profile and reference entries.
- [ ] **Step 4:** Tests pass, plus `tests/test_provider*.py tests/test_autocouncil.py`.

### Task 2: Price feed

**Files:**
- Create: `backend/argus/services/price_feed.py`, `backend/alembic/versions/20261212_0028_model_selection.py`
- Modify: `backend/argus/db/models.py` (two models), `backend/argus/core/config.py` (setting), `backend/argus/main.py:181-186` (start the loop like retention), `backend/argus/providers/profiles.py:176` (`price_for`)
- Test: `backend/tests/test_price_feed.py`

**Interfaces:**
- Produces:
  - ORM `ModelPrice` (table `model_prices`: `catalog_id` str PK ≤ 200, `input` float, `output` float, `fetched_at` tz datetime) and `ModelPreference` (table `model_preferences`: `id` uuid PK, `owner_id` FK users cascade, `provider` str ≤ 64, `model` str ≤ 200, `excluded` bool default false, `pinned_roles` JSON list default `[]`, `updated_at`; unique `(owner_id, provider, model)`). Migration revision `"0028"`, down `"0027"`.
  - Settings field `model_price_feed_url: str = "https://openrouter.ai/api/v1/models"`.
  - `normalise_model_id(model_id: str) -> str`: lower-case, strip a provider prefix up to the last `/`, `.` → `-`.
  - `FEED_PREFIX: dict[str, str]` = `{"openai": "openai/", "anthropic": "anthropic/", "gemini": "google/", "mistral": "mistralai/", "deepseek": "deepseek/", "xai": "x-ai/"}`; kind `openrouter` matches ids as they are.
  - `parse_feed(payload: object) -> dict[str, tuple[float, float]]`: catalog id → (input, output) USD per Mtok.
  - `class PriceFeed(sessionmaker, settings, *, http_transport=None)` with `async load() -> None` (DB → memory), `async refresh(force: bool = False) -> int` (count stored; skips when stored copy is < 1 day old unless forced; failure logs and keeps old copy, returns 0), `async loop() -> None` (refresh then sleep a day, like `RetentionService.loop`), `lookup(kind: str, model: str) -> CallPrice | None` (basis `"feed"`), `status() -> dict` with `enabled`, `source`, `fetched_at`, `entries`. App attribute `app.state.price_feed`.
  - `CostBasis` gains `"feed"`; `price_for(model, *, auth="api_key", self_hosted=False, feed: CallPrice | None = None)` returns `feed` right after the `listed` check.

- [ ] **Step 1: Failing tests** with an `httpx.MockTransport`: good payload (`{"data":[{"id":"openai/gpt-6.2-sol","pricing":{"prompt":"0.0000025","completion":"0.00001"}}]}` → `(2.5, 10.0)`); skips `:free` ids, `"0"`, `"-1"`, non-numeric, missing pricing, non-dict entries, `data` not a list; payload over 10 MB rejected; HTTP 500 and timeout keep the previous copy; refresh within a day is skipped unless forced; empty URL setting → `status()["enabled"] is False` and no request made. `lookup`: `("openai","gpt-6.2-sol")`, dated `"gpt-6.2-sol-2026-09-01"` falls back to the undated id, `("anthropic","claude-sonnet-5-5")` matches `"anthropic/claude-sonnet-5.5"`, `("openrouter","openai/gpt-6.2-sol")` matches as is, `("groq", ...)` and `("mock", ...)` → None. `price_for` precedence: a listed model ignores `feed`; an unlisted one returns the feed price with basis `"feed"`.
- [ ] **Step 2:** Run; expect failures.
- [ ] **Step 3:** Implement; migration creates both tables; `main.py` starts `price_feed.loop()` in `app.state.periodic` when enabled and calls `load()` at startup.
- [ ] **Step 4:** Tests pass; `uv run alembic upgrade head` against a scratch SQLite DB succeeds (`ARGUS_DATABASE_URL=sqlite+aiosqlite:///<scratch>/m.db`).

### Task 3: Candidates from live lists, feed prices, blend and preferences

**Files:**
- Modify: `backend/argus/services/autocouncil.py:140-156` (`Candidate`), `:259-296` (`candidates`), `:324-370` (`assign_models` pins)
- Create: `backend/argus/services/model_catalog.py` (blend + page view)
- Test: `backend/tests/test_model_catalog.py`, extend `backend/tests/test_autocouncil.py`

**Interfaces:**
- Consumes: `PriceFeed.lookup`, `price_for(feed=...)`, `ModelPreference`, `aggregate.load_records`/`aggregate.summarise` (`argus/evaluation/aggregate.py`, group key `f"{provider}/{model}"`).
- Produces:
  - `Candidate` new fields (all defaulted, frozen dataclass): `kind: str = ""`, `feed_price: CallPrice | None = None`, `adjust: float = 0.0`, `evidence: int = 0`, `available: Literal["yes","unknown"] = "unknown"`, `pinned_roles: tuple[str, ...] = ()`. `price` passes `feed=self.feed_price`; `profile` returns the prior with `adjust` added to every dimension, clamped 0-100, source unchanged.
  - `measured_adjustments(db, owner_id) -> dict[str, tuple[float, int]]` in `model_catalog.py`: `"provider/model"` → (weighted adjustment already multiplied by `n/(n+20)`, n).
  - `candidates(db, llm, owner_id, preferred=None, *, feed: PriceFeed | None = None, include_excluded: bool = False) -> list[Candidate]` (same name, extended): API-key configs use the live list (5 s timeout, cached) filtered to chat models (known to pricing/profiles, priced by the feed, or the config's default model), `available="yes"`; on failure the old default + suggestions with `available="unknown"`. Excluded models are dropped unless `include_excluded`. `feed` defaults to `llm.price_feed` when the router has one (set `app.state.llm.price_feed = app.state.price_feed` in `main.py`).
  - `assign_models(...)`: before ranking a seat, if any candidate in the pool has the seat's role in `pinned_roles`, the seat takes the pinned one with the highest blended competence for that role; the note `"{seat.name}: pinned to {model}"` is added; budget logic runs unchanged afterwards.
- [ ] **Step 1: Failing tests.** Blend: no records → `{}`; one model with records → adjustment 0; two models with n ≥ 5 and q 90 vs 70 → +5 and -5 before weighting, weights `n/(n+20)`; a model with n < 5 gets an adjustment but is not in `q̄`; extreme q (0 and 100) clamps at ±15; rates missing → left out of the mean. Candidates with a fake provider: list `["gpt-6.2-sol","text-embedding-3-large","tts-1","my-default"]` with config default `my-default` → candidates `gpt-6.2-sol` (feed priced) and `my-default`, not the others; list raising → defaults + suggestions with `available="unknown"`; list timing out (sleep > 5 s, patched timeout) → same fallback; excluded model absent, present with `include_excluded=True`. Pins: a pinned chair model wins over a better unpinned one in every strategy; two pins on chair → higher competence wins; pinned model absent from pool → normal ranking; custom role `"historian"` ignores pins. The runtime chooser (`argus.runtime.models._choose` via `_pool`) never returns an excluded model.
- [ ] **Step 2:** Run; expect failures.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Tests pass, plus `tests/test_autocouncil.py tests/test_spawn*.py tests/test_runtime*models*.py` (whichever exist).

### Task 4: Models API and retired-model replacement

**Files:**
- Create: `backend/argus/api/v1/models.py`, include it where the other v1 routers are registered
- Modify: `backend/argus/services/model_catalog.py` (view builder)
- Test: `backend/tests/test_models_api.py`

**Interfaces:**
- Consumes: Task 3 `candidates(..., include_excluded=True)`, `ranked`, `fit`, `ROLE_NEEDS`, `PriceFeed.status/refresh`.
- Produces the HTTP contract the frontend codes against:
  - `GET /api/v1/models?strategy=balanced` (any authenticated principal) →
    ```json
    {"strategy":"balanced",
     "models":[{"provider":"openai","kind":"openai","model":"gpt-6.2-sol",
       "price":{"input":2.5,"output":10.0,"basis":"feed"},
       "prior":{"reasoning":88,"coding":87,"writing":86,"speed":70,"source":"catalog"},
       "score":{"reasoning":90.1,"coding":89.1,"writing":88.1,"speed":72.1},
       "adjust":2.1,"evidence":37,"available":"yes","excluded":false,"pinned_roles":["chair"],
       "utility":{"chair":71.3,"analyst":69.0}}],
     "other_models":[{"provider":"openai","model":"tts-1"}],
     "picks":{"chair":{"quality":{"provider":"openai","model":"gpt-6.3-astra","seat_usd":0.41,"pinned":false},
                       "balanced":{...},"economy":{...}}},
     "roles":["chair","analyst","critic","writer","monitor"],
     "feed":{"enabled":true,"source":"https://openrouter.ai/api/v1/models","fetched_at":"2026-12-12T08:00:00Z","entries":312},
     "retired_in_councils":[{"council_id":"…","council_name":"…","member_id":"…","member_name":"Chair","role":"chair","provider":"openai","model":"gpt-5"}]}
    ```
    `roles` is `list(ROLE_NEEDS)`; a pick is `null` when the pool is empty.
    `utility` maps every role in `roles` to `fit(role, candidate, strategy=<requested strategy>).utility` (the same number the auto council ranks by), so the page can sort by it.
  - `PUT /api/v1/models/preferences` body `{"provider","model","excluded":bool,"pinned_roles":[...]}` (scope `providers:write`) → the updated model entry; unknown role → 422; a model the owner has no provider for → 404; empty `pinned_roles` and `excluded:false` deletes the row.
  - `POST /api/v1/models/feed/refresh` (`AdminPrincipal`) → `{"fetched_at":…, "entries":int}`; feed disabled → 409.
  - `POST /api/v1/councils/{council_id}/members/{member_id}/replace-model` body `{"strategy":"balanced"}` (scope `councils:write`, owner only) → the updated member; sets provider and model to that strategy's pick for the member's role.
- [ ] **Step 1: Failing tests** for each endpoint: shape above with a mock provider and stub feed; another owner's council → 404; non-admin refresh → 403; invalid strategy → 422; retired detection lists only members whose provider list was read and lacks the model (list failing → not listed).
- [ ] **Step 2–4:** Run, implement, pass; also run `tests/test_auth.py` for scope coverage.

### Task 5: Models page

**Files:**
- Create: `frontend/src/routes/connections/Models.tsx`, `frontend/src/features/models/queries.ts`
- Modify: `frontend/src/app/router.tsx:103-107` (route `connections/models`, crumb "Models"), the Connections section tabs (find where `Providers`/`CLI agents` tabs are listed and add "Models")
- Test: `frontend/src/test/models-page.test.tsx`

**Interfaces:**
- Consumes: Task 4's HTTP contract exactly.
- Produces: `useModels(strategy)`, `useSetModelPreference()`, `useRefreshFeed()`, `useReplaceModel()` (invalidate `["models"]` and the councils query on success).

Page per spec §7, following `routes/connections/Providers.tsx` patterns (`PageHeader`, `Card`, accessible tables with caption and `relative overflow-x-auto` scroll region, `EmptyState`, `ErrorState`, `Skeleton`, `Segmented` for the strategy switch):
- Header: strategy switch Quality / Balanced / Economy; feed line "Prices updated {relTime} from OpenRouter" + Refresh (admins only), "Price feed off" when disabled, "No prices yet" when `fetched_at` null.
- Picks card: row per `roles` entry; columns Quality, Balanced, Economy; each cell `model` + `fmtUsd(seat_usd)` per run, "Pinned" badge.
- Models table: Provider, Model, Price (`$in / $out` per Mtok + basis badge: Listed, Feed, Reference, Estimated, Subscription, Self-hosted), Reasoning, Coding, Writing, Speed (blended, title shows prior and "+2.1 from 37 runs" / "built-in"), Status ("Unavailable" when `available` is not `"yes"`), actions: "Pin to role…" (menu of roles, toggles), "Exclude"/"Include". Filters: provider select, search, "Show excluded" toggle.
- Retired callout listing `retired_in_councils` with "Replace with {strategy} pick" per row.
- Other models: collapsed `<details>` list.
- [ ] **Step 1: Failing tests** (mock api like `insights.test.tsx`): renders picks and rows with formatted prices and basis badges; strategy switch refetches with `?strategy=economy`; exclude calls PUT with `excluded:true`; pin menu sends `pinned_roles`; refresh button hidden for non-admins; feed off and no-prices states; empty models → EmptyState; error → ErrorState with retry; retired callout replace calls the endpoint; absurd data (null pick, unknown basis, negative/NaN prices, very long model ids) does not crash; axe passes.
- [ ] **Step 2–4:** Run, implement, pass; `npm run typecheck`, eslint on changed files.

### Task 6: Docs, changelog, full suites

**Files:** `CHANGELOG.md` (1.0.0 → Added and Fixed), `docs/concepts/` (new `models.md` or a section in an existing providers page; add to `mkdocs.yml` nav if a new page), `docs/configuration.md` (`ARGUS_MODEL_PRICE_FEED_URL` row).
- [ ] Run the full backend and frontend suites; investigate any failure (known environment failures: three shell-executor tests in `tests/test_exports_and_tools.py`).

## Execution order

Tasks 1 → 2 → 3 → 4 are sequential (each consumes the previous). Task 5 depends only on Task 4's contract above, so it runs in parallel with Tasks 1-4. Task 6 last.
