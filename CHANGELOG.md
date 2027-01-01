# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). The version lives in
`backend/pyproject.toml` (and its entry in `backend/uv.lock`); a release also bumps
`backend/argus/__init__.py`, `frontend/package.json` (and `package-lock.json`), the docs banner
(`overrides/main.html`), the tip on the docs home page (`docs/index.md`) and the `copyright` line in
`mkdocs.yml`, and runs `scripts/gen-openapi.sh`.

## [1.1.0] - 2027-01-01

A research release. It adds the Lab: registered experiments on councils, with results that can be traced
to stored trials. The Lab is optional and off by default. With its settings left alone Argus behaves as
1.0.0 does, which the Lab's first instrument check (C1) compares event by event. Migrations 0029 to 0031
apply on start; they only add columns and tables.

**The Lab ships without results from real models.** The repository has the instrument, the protocols as
drafts, and scripted teams with known behaviour. A number about a model exists only after you have run a
stage with your own models and keys, and every number says which kind of data it came from.

To switch it on, run `./scripts/deploy.sh --with lab`, or use `argus-lab` in `backend/` with nothing but a
database. Start with `docs/concepts/lab-study-guide.md`, which goes from installing it to writing up the
results, first with a scripted team and at no cost.

Not in this release:

- Results from language models, as said above, and frozen protocols: models and budgets are yours to name.
- The plan's third study, on open and sealed critique. It waits for the results of the first two.
- Checksums for MuSiQue-Ans, MMLU-Pro, HotpotQA, BoolQ and the two gated benchmarks, ReaLMistake and GPQA.
  Until your protocol names one, loading them is refused. `argus-lab datasets fetch` prints it after the
  download. Study 2's default protocol needs the first two; the example `study-2-many-datasets` needs none.
- An analysis that pools rounds into one estimate. Rounds are shown side by side with their spread.

### Added

- **The Lab** (`docs/concepts/lab.md`), installed with `./scripts/deploy.sh --with lab` or used from the
  command line with nothing but a database:
  - **Protocols.** A study is one manifest: question, models, conditions, units, tests, budget and the
    hash of every prompt. `argus-lab freeze` fixes it for good with the commit, image digest and
    dependency hash, and refuses while anything is open. A later change is a dated deviation. The
    database itself refuses to alter a frozen protocol, a deviation or an anchor.
  - **Trials.** The protocol and one seed give the same trial list, byte for byte, with the arms
    interleaved. A worker leases trials from the database, so an interrupted stage goes on where it
    stopped and several workers can share one. The most a trial may cost is held against the caps of
    the stage and the study before it starts. A failure of the model counts as a failure; a fault of the
    infrastructure is tried again and kept in the record.
  - **One plan file** (`docs/concepts/lab-plan-file.md`): a YAML file names the study, the benchmarks and how
    many items of each, the rounds, the spending cap, what to record and what to correlate. `argus-lab plan`
    checks it, points at the line of every problem, and says how many trials it makes and which difference
    it could find. `argus-lab go plan.yaml` runs it: save, download, check, run the rounds, compute and
    export. An interrupted `go` carries on where it stopped. It never freezes a protocol by itself.
  - **Rounds.** One start runs the whole design up to 100 times, each round with items and seeds of its own,
    under one cap for all of them and, if you like, one for each. Rounds can be stopped, continued and
    added. In a confirmatory series the first round is the confirmatory one and the others are replications.
    Rounds never make the sample larger: the Lab shows each of them, and how far the result moves.
  - **Results by benchmark**: every comparison inside each benchmark, and a permutation test of whether the
    effect differs between them.
  - **Correlations** between what was recorded, such as cost, tokens, turns, objections and success: Pearson
    or phi, Spearman, and repeated-measures correlation within items, each with a bootstrap interval, a
    permutation p value and a correction over its family. The points can be items, benchmarks, rounds,
    models or conditions. Only pairs that the frozen protocol names are registered. All others are
    exploratory and say how many were looked at. They are computed from stored trials, so a new question
    needs no new run.
  - **`argus-lab`**: `plan`, `go`, `rounds`, `correlate`, `run`, `status`, `check`, `freeze`, `results`,
    `score`, `export`, `datasets` and `worker`.
  - **Results** are computed from stored trials only: exact paired tests, Holm correction, bootstrap
    intervals at the level of the unit. A confirmatory stage stays closed until every trial has ended.
    Each row keeps the hash of its trials and its data class, so scripted output cannot pass as a model's.
  - **Instrument checks C1 to C13** test the Lab before it is trusted: parity with the base commit,
    oracles, leaks between trials, calibration against theory, model identity, record integrity and more.
    A stage that spends money starts only when its checks pass on the running commit.
  - **Study 1, team false discovery**, and **Study 1b, splitting work as an attack**, on generated data
    with scripted teams to compare models with; **Study 2, oversight authority**, which stops a run at an
    overseer's first objection and continues it several ways from the same prompt.
  - **24 benchmarks** (`docs/concepts/lab-datasets.md`), each pinned to a revision, 23 of them for Study 2: code
    (HumanEval+, MBPP+), questions about a text, arithmetic whose shown working is checked, knowledge and
    reasoning. `argus-lab datasets fetch` or a button on the Benchmarks page downloads the open ones and
    compares each file with its SHA-256. The page also lists the benchmarks that were left out, and why.
    ReaLMistake and GPQA are gated: you accept their terms and supply the file. Correct answers never reach a prompt, and hidden tests run in the
    sandbox. Two items that no answer can pass (HumanEval/32, Mbpp/255) are left out and listed.
  - **Lab pages** (`/lab`): studies, protocol, trial matrix, results beside what makes them trustworthy,
    rounds, correlations, the plan as a file, simulations, benchmarks and checks. **API** under `/api/v1/research` with the scope `lab:write`,
    webhook and inbox events `lab.stage.finished`, `lab.rounds.finished`, `lab.check.failed` and
    `lab.budget.reached`, and two
    read-only MCP tools, `lab_status` and `lab_results`.
  - **Evidence bundle**: a stage, or all rounds of it, as a zip with its own `verify.py`, which needs only
    Python. `recompute.py` and the R scripts compute the same numbers a second way, and the tables come as
    CSV and LaTeX.
- **`lab-worker`**, an optional container (compose profile `lab`) from the API image: 2 CPUs, 2 GB, one
  trial at a time (`ARGUS_LAB_CONCURRENCY`), no published port. With the Lab installed,
  `deploy.sh --smoke` also runs checks C1, C3 and C12 on scripted models. CI runs C1 to C5 on every pull
  request.
- **Sampling controls** on requests and seats: `seed`, `top_p` and `provider_params` (for example a
  vLLM server's `chat_template_kwargs`). Responses record the model the provider says it used, its
  fingerprint, and whether the seed was applied. Unset, the requests sent are the same bytes as before.
- **Oversight settings.** `oversight.intercept_mode: observe` logs what overseers think without the agent
  ever knowing; `on_exhausted`, `on_unreadable` and `on_error` decide what happens at the edges;
  `record_reviews` logs every review with its raw text; the overseers' input limits are settings. The
  defaults keep today's outcomes. See `docs/concepts/guardrails.md`.
- **Exposure log** (used by the Lab): the exact prompt of every model call, stored under its hash, with
  the notes, messages, claims and corrections that were in it, and the model that answered.
- **Runs know their kind and their executor** (`user` and `api` for everything you start). Lab runs stay
  out of the run list, Insights, performance records and model choice, and retention never deletes them.
- **The API image records its commit** (build argument `ARGUS_COMMIT`, set by `build.sh` and the release
  workflow).

### Changed

- **Docker Compose 2.24 or newer is required.** `docker-compose.yml` reads an optional `lab.env`; the
  scripts say so when Compose is older. Without that file the stack is configured exactly as in 1.0.0.
- The API image contains numpy, scipy and pyarrow for the Lab: about 130 MB more to download and 400 MB
  more on disk. The other images are unchanged.
- Dependency updates: the backend's minor group, Fraunces, Inter and JetBrains Mono 6, minimatch, and the
  frontend's minor group.

### Fixed

- **An API restart no longer fails the runs of another process.** On start, the API marked every active
  run in the database as failed; it now touches only its own.
- **The frontend installs from its lock file again.** `package-lock.json` had fallen out of step with
  `package.json`, so `npm ci` failed.
- Frontend tests set the width of the window themselves. Newer jsdom versions implement `matchMedia`, so
  the phone layout tests had been running against a wide window.

## [1.0.0] - 2026-12-11

A major upgrade. A full audit of the platform with its fixes, and new layers for agent memory,
retrieval, computation, data management, error handling and agent performance records.
Migrations 0025 to 0028 apply on start.

### Added

- **Model selection that keeps itself current.** Automatic councils now pick from each provider's
  live model list, so retired models drop out and new ones appear without a code change. Prices
  come from a daily fetch of OpenRouter's public price list (one anonymous request; set
  `ARGUS_MODEL_PRICE_FEED_URL=` empty to turn it off), and every price shows its source. A model's
  score blends its built-in prior with how it did in your Performance records. The new Models
  page (Connections, Models) shows each model's price and score, the pick each strategy makes for
  each role, and lets you pin a model to a role or exclude it. Saved councils that use a retired
  model are flagged, with a one-click replacement. See `docs/concepts/models.md`.
- **Agent performance records.** Every finished run (completed, failed or cancelled) records one
  entry per council seat, taken from the run's events with no model calls: participation, tokens,
  cost and latency; task and tool outcomes with error types; claims, citation coverage and
  citation validity (a cited URL must have been read or seen in the run, so fabricated citations
  are counted); challenges raised, received, upheld and conceded; calibration of stated confidence
  against the council's verdict (Brier, log loss, ECE, ACE, AUROC); stance changes, including
  changes toward the majority; votes (abstained, with the result, pivotal); oversight interventions,
  guardrail violations and provider failures; and a blame guess for failed runs. Numerators and
  denominators are stored so totals aggregate exactly, and every record carries its metrics
  version. Formulas and their sources are in `docs/concepts/performance.md`.
- **`/api/v1/performance`**: a run's records and `POST .../recompute`; aggregates per role, model or
  council with Wilson intervals, shrunk rates and run-clustered errors; a Bradley-Terry leaderboard
  with seeded bootstrap intervals (unrated below 20 comparisons from 5 runs); and a recent-versus-
  baseline regression check (Newcombe, two-proportion and Mann-Whitney tests, Holm-adjusted).
- **Performance tab in the run workspace**, next to Gantt, Heatmap and Route: each seat's task, tool,
  citation, claim and challenge rates with the counts behind them, Brier score, cost, tokens and
  latency per turn, and a grid of who won challenges against whom. While a run is going the tab
  refreshes every few seconds with provisional scores (`GET /performance/runs/{id}` computes them from
  the events so far and stores nothing, marked `provisional: true`); a finished run shows its stored
  records, and one with none offers to compute them.
- **Performance results you can publish.** Every seat's rates carry Wilson 95% intervals and its
  calibration (Brier, log loss, ECE, AUROC, overconfidence, reliability bins), computed on read for
  finished and live runs. The run's Performance tab adds a forest plot per metric, token, cost,
  latency and tool-outcome charts, cost against quality, a reliability diagram per seat, a challenge
  heatmap, an all-metrics view, a small-sample warning, and CSV and JSON export. A new
  **Insights → Performance** page shows results across runs: rates by role, model, provider, council
  or mode with Wilson intervals and shrunk values, clustered means, calibration, the Bradley-Terry
  leaderboard with bootstrap intervals, and regressions with Holm-adjusted p-values, each exportable,
  with a methods note naming every formula.
- **Agent scratchpad (short-term memory).** `scratchpad_write` and `scratchpad_read` give each member
  private working notes for one run, shown in every turn so they survive condensing. Old notes fold
  into one-line headlines when the scratchpad is full (guardrails `memory.scratchpad_entries`,
  `memory.scratchpad_chars`).
- **Long-term memory kinds**: episodic, semantic and procedural, with importance, expiry and
  supersession. `PATCH /memory/{id}`, and `kind` and `active` filters on `GET /memory`.
- **Run episodes** (guardrail `memory.episodic`, off by default): each completed top-level run is
  remembered as one episodic note of its council (the question and the outcome's headline).
- **Knowledge search pipeline**: RM3 query expansion, Reciprocal Rank Fusion, near-duplicate removal
  (SimHash and term overlap) and MMR diversification, with per-hit scores and provenance and a
  `pipeline` summary. Agents get it by default; the REST search keeps plain BM25 order unless
  `expand`, `dedup` or `diversify` is set. Large scopes are prefiltered in the database and still
  ranked as a full scan would rank them.
- **Computation tools** `calculate` (a whitelisted arithmetic evaluator with bounded results),
  `statistics` (summary statistics, quantiles, correlation, linear regression, Wilson intervals)
  and `unit_convert`, granted to the working roles.
- **Error categories** on failed tool calls, provider fallbacks and run errors (`error_category`:
  provider, timeout, validation, permission, not found, guardrail, tool bug and others).
- A `before_id` cursor for notifications, alongside `before`.

### Security

- **The JavaScript page renderer holds WebSockets to the egress rules.** Browser routing never sees
  WebSocket handshakes, so a rendered page could open sockets to private or cloud-metadata
  addresses. Every socket now passes the same private-address rule as other requests and refused
  sockets are closed; on a Playwright older than 1.48 the page is not rendered and the plainly
  fetched copy is used.
- **Skill frontmatter refuses YAML anchors and aliases.** `yaml.safe_load` still expands them, so a
  few hundred bytes of nested aliases (a "billion laughs" document) in a `SKILL.md` grew into
  gigabytes once stringified, on the event loop, through `POST /skills/validate` (open to read-only
  keys), `POST /skills`, `PUT /skills/{name}` and imports. `name`, `description` and `version` must
  be text, and `metadata` is capped at 16,000 characters.
- **`fs_search` can no longer stall the API with a catastrophic regular expression.** Agent-chosen
  patterns run on the `regex` engine (now a direct dependency) in a worker thread with a 5-second
  budget for the whole scan; `re` held the GIL for an entire match, so a pattern such as `(a+)+$`
  blocked every run on the server.
- **Single-use values are redeemed atomically.** Stream tickets are read and deleted in one step
  (`GETDEL` on Redis), so one ticket can no longer open two streams. An MFA challenge is marked
  spent with an atomic counter, and a recovery code is claimed before it is consumed, so two
  concurrent verifications of one challenge or one code cannot both pass.
- **Webhook deliveries have a total deadline** (20 s per attempt, 8 s for a test ping). httpx
  timeouts apply per read, so a receiver that dripped a byte every few seconds held an attempt, and
  the worker's lock, indefinitely. Deliveries now run outside the claim lock, and a claim's lease
  (180 s) outlasts a whole batch, so a slow batch is no longer claimed and delivered twice.

### Changed

- Dependencies: cryptography 51.0.1, FastAPI 0.165.2, pydantic-settings 2.16.4, pypdf 7.3.1,
  regex 2026.12.6, reportlab 5.1.3, Playwright 1.65.3 and the provider SDK; Radix UI, TanStack
  Query, lucide-react, Vite, Playwright, testing-library and globals 17 in the frontend; setup-uv
  10.4.2 and setup-node 7.2.0 in the workflows.
- **CI no longer runs the Docker Compose smoke test** or the backup, update, rollback and restore
  end-to-end script that needed the same stack; they made every push slow. The image builds, image
  smoke tests and Trivy scans still run, and `scripts/tests/e2e.sh` can still be run by hand.
- Graph nodes from earlier runs load without their full text; `graph_read` fetches it when asked.
- Failed overseer reviews and failed automatic exports appear on the run timeline
  (`oversight.failed`, `export.failed`).
- `GET /memory` lists newest first by `(updated_at, id)` and accepts `before`/`before_id`; a full
  page returns `next_before`/`next_before_id`.
- Size caps on stored request fields: seat configuration, provider options, A2A metadata,
  intervention targets, guardrails, MCP server headers and lists, and memory tags.
- `memory_search` ranks by relevance, recency (half-lives per kind), importance and use, drops weak
  matches, diversifies results and counts each recall. A write with an existing key updates that
  note instead of adding a copy.
- `knowledge_search` returns 8 passages by default (20 at most).
- Skills keep their newest 20 versions.
- Account export includes performance records.
- Migrations 0025 to 0027: memory item fields and a unique key scope, the `agent_performance` and
  `performance_outcomes` tables, and at most one research library per owner (extra libraries are
  kept as ordinary knowledge bases).

### Fixed

- **A retired model no longer marks the whole provider as Error.** A call to a model the provider
  no longer offers (such as `gpt-5`, shut down by OpenAI on 2026-12-11) now fails only that seat,
  with a message that names the model and points to the Models page. OpenAI's suggested models are
  now `gpt-6.3-astra`, `gpt-6.2-sol` and `gpt-6-luna`.
- **The run page no longer scrolls far past its end.** The timeline's scroll box was not
  positioned, so its screen-reader-only labels (such as the devil's advocate's secret note) were
  placed against the page instead and stretched it by the length of the whole timeline: a long run
  left thousands of pixels of empty page below the workspace.
- **The live browser no longer reads pages before they have shown their content.** After `open`,
  `click`, `back` and `forward` it waits up to 5 seconds for the network to go quiet before taking
  the snapshot and screenshot. Bing, for one, loads its results page twice and shows the results
  only in the second load, so agents saw a blank results page and an empty snapshot.
- **A provider failure outside a plan step no longer fails the run and loses its work.** Planning
  falls back to the mode's default plan, the final synthesis falls back to the council's work so
  far, and the debate's compile falls back to the writer; each records a `phase.degraded` event.
- **A voter that fails, is blocked or answers without a ballot abstains** instead of being counted
  as an approval (or failing the run). `vote.opened` lists an `abstain` option and `vote.closed`
  counts abstentions in its tally; abstentions are left out of the majority.
- **The debate votes on every live claim, newest kept** (up to 30, conceded claims left out). It
  used to vote on the 20 *oldest*, so claims made while deliberating never reached the conclusion.
- A challenger can no longer reject a challenge the target has not answered yet.
- **Parallel writes to one workspace path no longer collide.** Each path has a lock across reading
  the newest version and inserting the next, where two writers used to insert the same version and
  one failed on the unique constraint.
- **The loop detector tracks each task separately and lets interleaved work through.** It was keyed
  by member only and counted any three identical actions in its window, so a coder that ran the
  tests, edited, and ran the tests again was blocked, as was the same opening call in three
  separate tasks. A loop is now the same action several times in a row, or a full window that
  alternates between two actions.
- **One oversized tool result can no longer make a step unrecoverable.** A result is kept within a
  third of the context budget, head and tail with a note in between (loaded skills are exempt); a
  result larger than the window used to be resent whole on every overflow retry.
- When every route of a completion fails, a context overflow on the primary route is the error
  raised (so the agent compacts and retries) instead of an unrelated error from the last fallback.
- A run that is cancelled or halted while a nested ask, delegation or helper runs stops at once:
  the tool no longer reports it to the model as an ordinary failure, and a halt is recorded once.
- **Knowledge-graph writes survive a transient database error.** A failed batch is re-queued (three
  times, then given up with a durable `graph.write_failed` event); it used to be dropped silently.
- Concurrent `spawn_agents` calls can no longer exceed `spawn.max_live` or `spawn.max_agents`.
- **Search across a very large knowledge scope is deterministic:** the newest 50,000 chunks are
  ranked (it was an arbitrary, plan-dependent subset), and the result says when it was truncated.
- Fetching one URL twice at once no longer leaves duplicate library documents that broke every later
  capture of that URL; existing duplicates are cleaned up on the next capture.
- **Search tokenizes every script.** Words with accents, Cyrillic, Greek, Arabic and other scripts
  are indexed whole (NFKC, casefolded), and Chinese, Japanese and Korean text as character bigrams;
  the tokenizer was ASCII-only, so such documents could not be found. ASCII text tokenizes exactly
  as before, and the ASCII fragments the old tokenizer produced are still emitted, so knowledge
  indexed earlier keeps matching without re-indexing.
- `GET /memory?q=` filters in the database before the limit; it filtered the newest `limit` notes
  afterwards, so older matches were never returned.
- A skill archive whose only `SKILL.md` is macOS metadata (`__MACOSX/`, `._*`) is rejected with a
  400 instead of failing with a 500.
- Concurrent `memory_write` calls with one key no longer create duplicate notes.
- A2A `message/send` with malformed metadata answers `INVALID_PARAMS` instead of a 500.
- A webhook update with `"events": null` no longer clears the hook's event list.
- Notification pages no longer skip or repeat items that share a timestamp.
- Two runs creating the research library at once no longer fail, and ledger verification reads the
  ledger in batches instead of loading it whole.
- Corrections and overseer notes reach the step or answer they were meant for, once, when a member
  works on several at a time.
- A model answer that breaks off or is cancelled part-way is charged to the run's budget, as an
  estimate (`thought.partial_usage`).
- Steps stopped mid-run end with `step.status` `cancelled`, and a step that fails with an
  unexpected error names its member and error category on `step.status` and on the run's `error`
  event.
- A run with many helpers no longer keeps their overseer notes, loop history and corrections after
  they leave.
- A known secret that contains another is redacted whole.
- `DELETE /runs/{id}` answers 409 for a sub-run instead of leaving its parent's references
  dangling; deleting the parent still removes its sub-runs.
- Validation errors raised while handling a request return a 422 `validation_error` envelope
  instead of a 500, and over-long council provider or model names return 422 instead of failing in
  the database.

## [0.1.6] - 2026-12-04

The database moves to PostgreSQL 19, and `update.sh` moves existing data across by itself. The run
page no longer crashes when a council's co-signing ends with an amendment, React Router moves to 8
to close two high-severity advisories, and the dependencies are brought up to date.

**Before updating:** run `git pull --ff-only`, then `./scripts/update.sh --no-pull`. An
`update.sh` started from 0.1.5 keeps running its own copy after pulling, and that copy cannot
upgrade PostgreSQL; if that already happened, your data is untouched, and running
`./scripts/update.sh --no-pull` finishes the upgrade. Without the scripts, follow the manual steps
under *Upgrading PostgreSQL* in the deployment guide.

### Security

- **React Router 8.5.3** (was 7.18.4). 7.18.4 is affected by GHSA-2rq8-3rm6-2w8f (unbounded
  route-manifest path expansion during server rendering) and GHSA-qhgm-jj2j-75wj (prototype
  pollution in the vendored turbo-stream deserializer), which failed the `npm audit` step in CI.
  Argus renders in the browser only and uses the same data-router API, so nothing else changes.
- Development tooling: minimatch 11.0.10 (was 11.0.4), through the existing override for
  typescript-eslint, for GHSA advisories on quadratic compile time for long wildcard patterns
  (fixed in 11.0.7) and `minimatch.escape()` output that matches more or less than its input
  (fixed in 11.0.8). cross-spawn 7.1.2 (was 7.0.6, pulled in by ESLint), for command and argument
  injection when spawning batch files on Windows (fixed in 7.1.0). Neither ships in the web image,
  and `npm audit` now finds nothing in development dependencies either.
- The API, runner and browser images are built without replaying their runtime stage from the
  CI cache, in CI and in releases, as the web image already was. That stage installs pending
  Debian security updates, and a cached copy kept zlib 1:1.2.13.dfsg-1 (CVE-2026-85091, a heap
  buffer overflow in `gz_vacate()`) after bookworm-security shipped 1:1.2.13.dfsg-1+deb12u1, which
  failed the CI image scan. Earlier stages, such as the Python dependencies, stay cached.

### Changed

- **PostgreSQL 19** (was 17). From 18, the official image keeps its cluster in
  `/var/lib/postgresql/<major>/docker` and refuses to start while it finds data elsewhere, so the
  `pgdata` volume is now mounted at `/var/lib/postgresql` instead of `/var/lib/postgresql/data`.
  CI tests against 19 too.
- `update.sh`, and `deploy.sh` over an existing volume, move the database to a newer PostgreSQL
  major version when the compose file's image is one. A temporary server of the old version dumps
  it, without a network, into `backups/`. The old cluster is kept in the volume as
  `pg<old>-retired-<time>`, and the dump is restored into the new version before migrations run.
  This works whether or not the old server is still running. A failure before the old cluster
  is moved leaves it untouched. An interrupted upgrade is finished by the next run, which never
  loads the dump over a database that was already restored. Going back a major version is refused.
  See *Upgrading PostgreSQL* in the deployment guide.
- The deploy scripts wait for PostgreSQL over TCP, so they no longer mistake the temporary server
  the image runs while initialising a new volume for the real one.
- **ESLint 10** (was 9.39). `eslint-plugin-jsx-a11y` 6.10.2, its latest release, still declares
  ESLint up to 9 as its peer, so `frontend/package.json` overrides that peer to the installed ESLint.
  Its rules were checked to still run under ESLint 10.
- `@testing-library/jest-dom` 8.0.0 (was 7.0.1).
- Backend dependencies: anthropic 2.14.0, httpx 0.29.0, redis 8.2.0, pypdf 7.2.0, trafilatura 2.4.0
  and reportlab 5.1.2. Development: fakeredis 2.41.0.
- Frontend dependencies: vite 8.4.0, vitest 5.1.2, jsdom 31.0.1, `@tanstack/react-query` 5.108.4,
  lucide-react 1.84.0, typescript-eslint 8.74.0, postcss 8.5.34, `@types/react` 19.3.3 and
  `@types/node` 26.6.11.
- Docs: mkdocs-material 9.8.2. CI: `github/codeql-action` 4.39.5.

### Fixed

- The run page crashed with "Unexpected Application Error" (React error #31) once a council's
  co-signing ended with an amendment. The server sends each amendment as a passage and its
  replacement, but the Conclusion card in the Debate view rendered it as if it were plain text.
  The card now shows the passage struck through and the replacement under it, and the run store
  drops any amendment or reason that is not text, so an unexpected shape cannot break the page.

## [0.1.5] - 2026-11-29

A maintenance and security release: the API and web images pick up security fixes, the web UI moves
to Tailwind CSS 4 and TypeScript 7, the runner moves to Mistral Vibe 3.1.5, and the dependencies are
brought up to date. Nothing changes in how Argus looks or behaves.

### Security

- The API, browser and runner images now install pending Debian security updates when they are
  built, instead of waiting for the upstream `python:3.12-slim-bookworm` image to be rebuilt. This
  fixes CVE-2025-6020 (linux-pam) and CVE-2026-124851 (zstd), which failed the CI image scan of the
  API image and the release scan of the browser image.
- The web image is built on `nginx-unprivileged:mainline-alpine` (nginx 1.31.7) instead of
  `stable-alpine`. The stable image was still on nginx 1.30.6, with CVE-2026-113425,
  CVE-2026-121810, CVE-2026-123007 and CVE-2026-123633 (critical) and CVE-2026-118899 and
  CVE-2026-123634 (high) open.
- Backend: dnspython 2.9.2 (CVE-2026-128089, excessive memory and CPU on crafted WKS records),
  soupsieve 4.0 (CVE-2026-126190, polynomial-time descendant-combinator matching) and
  opentelemetry-api 1.45.2 (CVE-2026-126360, quadratic-time `traceparent` parsing).
- **Mistral Vibe 3.1.5** in the runner image (was 3.1.0). This closes the Dependabot alerts on
  `backend/docker/runner/vibe-requirements.txt`: soupsieve moves from 2.9.2 to 4.0
  (CVE-2026-126190), and opentelemetry-api from 1.45.1 to 1.45.2 (CVE-2026-126360).
  `mistral-vibe` 3.1.5 still pins opentelemetry 1.45.1 exactly, so Argus overrides the whole
  OpenTelemetry family to the 1.45.2 / 0.66b2 patch release in the new
  `backend/docker/runner/vibe-overrides.txt`. The family moves together and its packages still
  match each other; only Vibe's own pins are bypassed, which the image's `pip --no-deps` install
  allows. Vibe's telemetry and tracing are off in Argus anyway.

### Changed

- **Tailwind CSS 4** (was 3.4). The theme moved out of `frontend/tailwind.config.ts`, which is gone,
  into the `@theme` blocks at the top of `frontend/src/styles/index.css`. PostCSS now uses
  `@tailwindcss/postcss`, and `autoprefixer` is removed because Tailwind 4 adds vendor prefixes
  itself. Classes use their v4 names, for example `wrap-break-word` for `break-words`,
  `outline-hidden` for `outline-none` and `pointer-coarse:` for `[@media(pointer:coarse)]:`.
  Colours, fonts, shadows and durations are `@theme inline`, so utilities still read the tokens in
  `tokens.css` directly and follow `data-theme` and `data-palette`. Three v3 defaults are kept so
  the UI looks the same: the border colour, the placeholder colour and the pointer cursor on buttons.
- **TypeScript 7** (was 5.9). `tsc`, which runs the type check and the build, is now the native
  TypeScript 7.0 compiler. typescript-eslint cannot load TypeScript 7 yet, so `frontend/package.json`
  follows the side-by-side setup from the TypeScript 7 release notes: `@typescript/native` is an
  alias for `typescript@7.0.2` and provides `tsc`, and `typescript` is an alias for
  `@typescript/typescript6` so ESLint keeps working. `baseUrl` is dropped from `tsconfig.json`
  (TypeScript 7 removed it); the `@/*` path is now relative.
- The ACP client used for Kiro CLI reports the app's own version (`argus.__version__`) instead of a
  hard-coded one.
- Backend dependencies: fastapi 0.165.0, anthropic 2.12.0, playwright 1.65.2 (it no longer pulls in
  `pyee`), pypdf 7.0.0, pydantic-settings 2.16.3, PyYAML 6.0.4, python-multipart 0.0.34, markdown-it-py 4.3.0 and
  websockets 17.4. Development: pytest 9.2.0, pytest-asyncio 1.5.0, ruff 0.17.6 and mypy 2.4.1.
- Frontend dependencies: jsdom 31.0.0, vite 8.3.8, vitest 5.1.1, `@vitejs/plugin-react` 6.3.0,
  `@tanstack/react-query` 5.108.2, lucide-react 1.77.0, zustand 5.1.0, playwright 1.65.1,
  typescript-eslint 8.73.0, axe-core 4.14.1, postcss 8.5.33, `@testing-library/user-event` 14.6.13
  and `@types/node` 26.6.6.
- The Vibe seat's lockdown was checked again against the 3.1.5 source, and the runner follows the
  changes since 3.1.0:
  - Vibe 3.1.4 split the agent from the approval policy. The runner now passes
    `--agent default --approval-policy ask` instead of `--agent ask`, which is only a compatibility
    alias now. Naming both means neither the user's config nor Vibe's remote GrowthBook rollout
    chooses them.
  - `VIBE_ENABLE_PR_MONITORING=false`. Since 3.1.1 Vibe watches pull requests by default, running
    `gh` and `glab` itself, outside its tool system.
  - `VIBE_EXPERIMENTAL_ENABLE_REMOTE_PLUGINS=false`. The 3.1.5 remote plugins are off by default,
    and the runner keeps them off.
  - Unchanged and confirmed: `--disabled-tools '*'` is still final and also covers the new
    provided tools (`enter_worktree`, `list_projects`, `move_to_project`, the goal tools). Hooks
    (including the new `session_start`, `session_end` and `notification` hooks) load only from
    `$VIBE_HOME`, a trusted project or a plugin, so none run. The new default "Session API" engine
    carries the same tool modes. `run_typescript` reaches tools only through the same per-call
    admission. The `export.json` and streaming formats are the same.
  - The parser maps the three new `export.json` error codes: `usage_limit` (`quota`),
    `credential_unavailable` (`unavailable`) and `pricing_unavailable` (`invalid`). Denied tool
    calls, which 3.1.1 and later list in the export's `warnings`, become turn warnings.
- 3.1.5 brings in `mistralai-vibe-harness` 0.1.22, a separate wheel under a proprietary licence.
  Vibe imports it only for its "target runtime", which 3.1.5 refuses to run, so turns still run on
  the Apache-2.0 harness bundled in `mistral-vibe`.
- CI: `astral-sh/setup-uv` 10.4.0 and `github/codeql-action` 4.39.4. The test site in the browser
  integration test (`deploy/docker-compose.browser-test.yml`) runs on Python 3.15.

## [0.1.4] - 2026-11-10

### Added

- **Six more CLI agents.** Seats can now also run on **GitHub Copilot CLI** (`copilot-cli`),
  **Kiro CLI** (`kiro-cli`), **Qwen Code** (`qwen-cli`), **opencode** (`opencode-cli`), **Goose**
  (`goose-cli`) and **Mistral Vibe** (`vibe-cli`). They work like Claude Code, Codex and the Gemini
  CLI:
  - each CLI's own tools are turned off, by flags, environment, or a root-owned policy file in the
    runner image that users cannot override;
  - the runner stops any turn where a CLI reports tools of its own;
  - sessions are resumed, and usage limits trigger the seat's fallback.

  How each one signs in:
  - Copilot, Kiro and opencode sign in from Connections > CLI agents with device codes:
    - Kiro with AWS Builder ID, Google or GitHub;
    - opencode with GitHub Copilot or ChatGPT.
  - Qwen Code, Goose and Vibe use per-user API keys. For Qwen Code, opencode and Goose you also
    choose which model provider the key is for (migration 0023 adds `cli_credentials.provider`).

  The new CLIs are off until an operator lists them in `ARGUS_CLI_AGENTS_ALLOWED`. The runner
  image pins:
  - `@github/copilot` 1.0.108, `@qwen-code/qwen-code` 0.27.1 and `opencode-ai` 1.19.5;
  - Kiro CLI 3.1.0 and Goose 1.57.0, by SHA-256;
  - `mistral-vibe` 3.1.0, hash-pinned.

  Cursor CLI, Amazon Q Developer CLI, Charm Crush and Amp were evaluated and left out (see
  docs/cli-agents.md).
- **Sign CLI agents in from the web UI.** Connections > CLI agents has **Sign in** and **Sign out**
  for Claude Code, Codex and the Gemini CLI.
  - The runner starts the CLI's own login in your runner HOME. The page shows only the vendor link
    and one-time code the CLI prints, and passes a pasted authorization code straight to the CLI.
  - Tokens stay in the runner as before. Argus never contacts the vendors' sign-in services or reads
    the login.
  - Only you can sign in your own CLIs: interactive sessions only, rate-limited, audited.
  - No sign-in when `ARGUS_CLI_AGENTS_ALLOW_SUBSCRIPTION=false`.
  - `./scripts/agent-login.sh` remains for operators.
- **Live browser.** Agents can browse the web read-only in a real browser, and you can watch each
  agent's browser live in the run view. Install it with `./scripts/deploy.sh --with browser`.
  The browser runs in its own container on an internal network, and its only way out is a new
  `egress` proxy that refuses private, loopback and link-local addresses. A new **Browser** view
  keeps a screenshot of each page opened (up to 50 per agent), and browser use is recorded in the
  ledger as protocol `browser`. Form submissions and downloads are blocked; the threat model
  (TM-13) lists what is left. Councils created before the browser was available (before 0.1.4) do
  not get `browse` automatically, since saved seats keep their tools: add `browse` to the **Tools**
  of each seat that should browse, in the council's seat editor.
  Chrome's own calls to Google services (search preconnect, network time, autofill, captive
  portal checks) are turned off by switches and a managed policy in the image, so egress sees only
  the pages agents open. `ARGUS_BROWSER_LOG_LEVEL=DEBUG` logs the browser's per-page CDP trace.
- **Skill trace.** See which agent loaded or read which skill, exactly what it received, and the
  tool calls made with it. Skill use is recorded in the ledger.
- **Feature switches.** Install the live browser and CLI agents with one command,
  `./scripts/deploy.sh --with browser,cli-agents`, and remove them with `--without` (containers
  stopped and removed, volumes such as users' CLI sign-ins kept). Admins then turn each one on or
  off in **Settings → Features**, at any time and without a restart; the switch is stored in the
  database, on by default, and recorded in the audit log. The server settings stay the ceiling.
  Switching a feature off applies from its next use, in running runs too: `browse` is refused, and
  a CLI seat's turn is refused so its fallback route takes over. Each card shows whether the
  feature is installed and its service answers, and the command to install it when it is not. New
  admin endpoints `GET /api/v1/admin/features` and `PATCH /api/v1/admin/features/{key}`; a
  migration adds the `feature_switches` table.

### Security

- The `egress` proxy (used only by the browser) resolves each host itself, refuses non-public
  addresses and serves only ports 80 and 443. It cannot be told to allow private addresses.

### Changed

- ACP removed. It was merged into A2A; connect remote agents over A2A. Saved ACP remote agents are deleted on upgrade; external ACP clients must move to A2A or MCP.
- Updating a remote agent now rejects unknown fields (HTTP 422) instead of ignoring them.
- `scripts/deploy.sh` now deploys the published release by default (`ARGUS_VERSION` in
  `deploy/.env`, `latest` unless pinned) instead of building the checkout. Add `--local` to build
  and run the code you have checked out, as plain `deploy.sh` did before.
- `deploy.sh` and `update.sh` now set `ARGUS_BROWSER_URL`, `ARGUS_BROWSER_TOKEN`,
  `ARGUS_CLI_AGENTS_ENABLED` and `ARGUS_RUNNER_TOKEN` in `deploy/.env` from `COMPOSE_PROFILES`
  and log each change: the compose profile is the only server-side switch. With
  `COMPOSE_PROFILES` set in the environment, `--with` and `--without` refuse to run.

### Removed

- ACP (the Agent Communication Protocol): the `/acp` routes, the ACP client and ACP remote agents.
  Migration 0022 deletes saved ACP remote agents (logging their names) and drops
  `remote_agents.agent_name`. Older ledger entries with protocol `acp` are kept and shown as
  *ACP (removed)*.

## [0.1.3] - 2026-11-06

### Added

- **Resume a stopped run where it stopped.**
  - *Resume where it stopped* on a halted, failed or cancelled run, or `POST /runs/{id}/continue`,
    starts a new run (`resumed_from_id`) with the same council, outputs and knowledge, optionally
    with changed guardrails.
  - Every agent task the old run finished (plan, steps, report stages, votes) is replayed from its
    recorded answer, with no model call and no step counted. Only unfinished work calls a model.
  - Citations keep their numbers. Notes and workspace files carry over.
  - Each finished task is now recorded as `task.completed`. For older runs, the plan and finished
    steps are recovered from their events, and the report is built again.
  - Before this, the only way on was *Start a follow-up run*, which began again from planning.
- **Budget reserve.**
  - `budget.buffer_usd` / `budget.buffer_tokens` is spending approved in advance. The run draws it,
    without asking, when it reaches its budget, instead of halting. This works even with limit
    extensions off.
  - The report pipeline counts the reserve, so it no longer drops stages to fit the base budget.
  - Set it in the guardrails editor or Home's run settings (remembered per browser).
  - On a live run, the **Budget** control or `POST /runs/{id}/budget` raises the budget now
    (`add_usd`, `add_tokens`) or sets the reserve (`buffer_usd`, `buffer_tokens`).
- The run timeline shows a resumed run's origin, a drawn reserve and budget changes at every
  density.
- **Council members talk to each other, and to you, over A2A.**
  - Every seat gets the communication tools, whatever its role's tool list says (the run's
    `tools.allow` / `tools.deny` still apply): `send_message`, `message_group`, `broadcast`,
    `publish` / `subscribe` (topics), `ask_agent`, `delegate_task`, `request_review`,
    `reply_to_user`, and the board's `notes_write` / `notes_read`. They cover eight forms: direct,
    request, broadcast, group, delegate, topic, board and review.
  - `ask_agent`, `delegate_task` and `request_review` run the recipient on the request at once and
    bring its answer back. A run allows 40 of them, nested at most two deep. A review's verdict is
    also posted to the board.
  - Every member sees the shared board on every turn, and each finished step is posted to it.
    Messages from teammates arrive at the recipient's next turn.
  - Every exchange is an A2A `Message` (a delegation also an A2A `Task`), each member has an A2A
    agent card (`argus://runs/{run}/agents/{member}`, in-process transport), and each exchange is
    recorded in the ledger (protocol `a2a`, direction `internal`) and on the timeline as
    `a2a.message` / `a2a.task` events.
  - The run timeline shows each exchange as a row, and the map and heatmap draw it as an A2A edge.
  - Your messages during a run are A2A messages with role `user`. Addressed members get them at
    their next turn and keep them in their instructions for the rest of the run. They answer with
    `reply_to_user`, shown as *Ben replied to you*.
  - `POST /runs/{id}/a2a` takes an A2A `message/send` message (`metadata.to`: a member's name or
    role; omitted, the whole council) and returns the recorded message.
- **The council debates and concludes together.** See [the design](https://lordprime.github.io/Argus-Council/design/parallel-council/).
  - **Debate over A2A.** Members make claims with evidence and a confidence (`make_claim`), and
    challenge a claim or a teammate (`challenge`), demanding proof, a counterexample or a
    clarification. The challenged member must defend, concede or revise
    (`respond_to_challenge`), and the challenger accepts or rejects the answer
    (`resolve_challenge`).
    - A defence of a proof demand that brings no evidence is marked *unsupported* and stays open.
    - A member cannot finish its work while challenges against it are open: it is sent back up to
      `debate.max_nudges` times.
    - A review that asks for a revision opens a challenge.
    - Every move is an A2A message with a `data` part. Each one is recorded in the ledger and on
      the timeline as `debate.*` events.
  - **A collective conclusion.** After the work come four phases. Every non-overseer member is a
    debater and a co-author.
    - *Deliberate*: rounds in which all debaters challenge at once, then answer at once.
    - *Converge*: every debater states a position, endorsing or objecting to each claim. Agreement
      is computed in code against `debate.consensus` (two thirds by default), and the debaters
      revise while claims stay contested.
    - *Compile*: a scribe (the writer seat, or else the chair) assembles only what was agreed,
      shows contested claims with both sides, records dissent, and adds *How the council reached
      this*.
    - *Co-sign*: every author signs, amends or blocks, with a quorum. Amendments that the consensus
      endorses are applied.
    - Co-signing replaces the vote, in report mode too, where the report's byline lists the
      council. `debate.enabled: false` restores one synthesis and a majority vote.
  - **Debate cost.** The debate saves without cutting rounds, participants or the threshold:
    - Light moves (a challenge, a position, a signature, an amendment vote) read a digest. They run
      as one call without tools, on the newest cheap model of the seat's own provider that still
      scores at least `debate.light_min_reasoning` (70) for reasoning. That is Claude Haiku 5.5 for
      a Claude seat, with the seat's model as the fallback.
    - Answers to challenges, which keep the read-only tools to fetch proof, and the compiled text
      stay on the seat's model.
    - A debater shown nothing new since its last challenge is not asked again.
    - Each phase reports its cost as `debate.cost`, and the Debate view shows the total.
    - `debate.light_model: "seat"` keeps every move on the seat's model.
  - **A secret devil's advocate.** At the start of a run, one debater (never an overseer or the
    chair) is picked at random in code to argue the other side and demand proof. The pick needs at
    least two debaters, and is skipped and recorded otherwise.
    - Only you know who it is. The run records `council.role_assigned` with `secret: true`, and the
      UI shows the badge with a private marker.
    - No agent is told. The stance never reaches a roster, agent card, board, inbox, digest, the
      graph or the deliverable.
    - Giveaway phrases are removed from everything the advocate says, writes or thinks into a
      shared place: messages, notes, claims, tool arguments, the live view and graph nodes.
    - A resumed run keeps the same advocate.
  - **The Debate tab.** It shows the phase and round, the numbered claims with their status and
    evidence, each challenge as a thread, a table of members' positions on the key claims, and the
    conclusion's signatures. From any claim or challenge you can message the member.
- **Truly parallel by default.**
  - Eight agents work at once (`max_parallel_agents` was 4).
  - The read-only tools and council (A2A) tools an agent calls in one turn run concurrently, and
    their results come back in call order. A turn with a writing, shell or approval-gated tool
    keeps the calls in order.
  - Every member sees what its teammates are doing right now: a *Working now* section with the tail
    of each teammate's latest thought (`member.live`).
- **Runtime helpers.** Any member can bring in helpers while it works with `spawn_agents`, waiting
  for them or collecting them later with `await_agents`.
  - A helper is a council member for as long as it lives. It is an A2A task with its own agent card.
    It sees the board, can make claims and challenge others while it works, can spawn helpers of
    its own, and can be held, corrected or messaged like a seat. It takes no position and does not
    co-sign: the conclusion belongs to the seated council.
  - The model is chosen for the role from the council's providers.
  - Helpers run in parallel through the run's slots. The limits are in `guardrails.spawn`
    (`max_agents` 8, `max_depth` 2, `max_live` 6).
  - The chair can add plan steps mid-run (`add_step`), and they start as soon as their
    dependencies are done.
  - Cancelling the run cancels its helpers. Resume replays both helpers and added steps.
- **Graph context: fewer tokens, and a council that remembers.** Each council keeps a knowledge
  graph (tables `graph_nodes` and `graph_edges`, migration `0021`).
  - The graph holds claims, evidence, results, entities, decisions and open questions, linked by
    supports, refutes, cites and derived-from edges.
  - It is built from the run's events with no model calls.
  - Instead of pasting up to 24k characters of earlier steps, a step gets a digest of each
    dependency: its summary and claims, with ids. Members read detail on demand with `graph_read`,
    search with `graph_query` and link nodes with `graph_link`.
  - The board is rendered from the graph.
  - A new run starts from *what this council already knows*: the nodes from its earlier runs that
    best match the topic.
  - On a two-step offline run, the dependent step's context fell from 8,247 to 1,792 characters.
    Each step reports its saving as `context.saved`, shown in the run header.
  - On Anthropic models, the stable part of the system prompt and the tools are sent with
    `cache_control`, so turns after the first read them from the prompt cache.
  - `guardrails.graph` turns this off or tunes it.
- **Shared knowledge between runs.**
  - A new run inherits the board of the latest earlier run of the same council, or of your runs
    without a council. That's the newest 40 notes, marked *(earlier run)* and credited to their
    authors, and the run after inherits them again. `graph.inherit_board: false` turns this off.
  - Every note on the board is recorded as a `board.note` event.
  - Agents are told about all the knowledge they can search: the linked knowledge bases (searched
    first), every other knowledge base you added, and the research library. Before, they were told
    only about the linked ones.
- **A compressor, and budget pressure.**
  - Older turns are summarised on the cheapest model of the seat's provider that scores at least
    `context.compressor_min_reasoning` (70) for reasoning, instead of the seat's own model.
  - Once a run has used `context.pressure_start` (60%) of its token ceiling, every agent's history
    budget shrinks, down to 40% at the ceiling, so turns cost less as the run nears it. The ceiling
    counts the limit, the raises still allowed and the reserve: 5,000,000 tokens by default.
  - The run records `context.pressure` once per tenth of the ceiling.
- **Recovery from context overflow.** When a model refuses a prompt as too long, the agent halves
  its history budget, summarises and tries again, up to twice, as Claude Code does
  (`context.compacted`). Before, the step failed, and with it often the run.
- **See how each agent reasons.** Thought cards gain a *Reasoning* section above the answer. It
  updates live, collapses once the answer arrives, and shows the token count.
  - `oversight.reasoning`:
    - `auto` (the default) records what the model returns, at no extra cost;
    - `on` asks Claude (adaptive thinking, summarized) and Gemini 2.5 (thoughts) for a readable
      summary;
    - `off` records none.
  - Reasoning is streamed as `thought.reasoning.delta` and kept on `thought.completed`.
  - It is shown only to you, never to another agent, and the secret advocate's reasoning is
    concealed like the rest.
- **Readable JSON replies.** Plans render as numbered step lists. Debate moves, co-signatures,
  votes and reviews render as labelled rows with chips, and other JSON as a collapsible tree, each
  with *View raw* and *Copy JSON*.
- **Auto mode.** With `guardrails.auto_mode` on, agents never stop to ask. Each approval request is
  still recorded, as `approval.requested` then `approval.resolved {"decision": "approved",
  "by": "auto"}`, and the workspace shows it as *Auto-approved*. `guardrails.extensions.auto_approve`
  does the same for raising the step, per-agent turn, runtime and token limits. It stays within
  `extensions.limits` and `max_extensions`, and only raises spend when `budget.usd` is listed. Both
  switches are on Home's run settings (remembered per browser) and in the council guardrails
  editor. `POST /runs/{id}/auto-mode` and an **Auto mode** control next to Pause change them on a
  live run; turning one on approves the requests already waiting that it covers. Hard blocks
  (`tools.deny`, destructive shell, content and network policy) are unchanged. Sub-councils
  inherit auto mode.
- **Palettes.** Settings → Appearance, the header theme menu and the command palette offer six
  palettes, each in light and dark: Wine (default), Indigo (the original look), Graphite, Forest,
  Ocean and Ember. `scripts/check-contrast.py` checks every palette against WCAG AA.
- The protocol ledger also records the agents' outbound web requests: `web_fetch`, `web_search`
  and the market and news tools, as protocol `http`. The live stream gets a `protocol.call` event
  for each request. The ledger page has an HTTP filter. Before this, the ledger stayed empty for
  anyone without MCP servers or remote agents.
- `web_fetch` reads PDFs (up to 15 MB). It can render JavaScript-only pages in headless Chromium
  when `ARGUS_WEB_FETCH_RENDER_JS=true` and the optional `browser` extra (Playwright) is installed.
- **Released images on the GitHub Container Registry.**
  - Every release publishes `ghcr.io/lordprime/argus-council/{api,web,runner}` as `<version>`,
    `<major>.<minor>` and `latest`. They are scanned with Trivy before they are pushed.
  - `deploy/docker-compose.yml` runs those images by default, so a server needs only that file and
    an `.env`: no checkout and no build. Each GitHub release attaches the compose file with its
    version pinned, and the `.env` example.
  - A release starts from a pushed `v*` tag, or from *Actions → Release → Run workflow* with a
    version (it creates the tag at `ref`, or with *move_tag* moves an existing one for a
    re-release). The version must match `backend/pyproject.toml` and `frontend/package.json`.
  - `deploy.sh --release <version>` and `update.sh --release <version>` pull a release instead of
    building, with the usual backup, migration step and automatic rollback.
  - Building from source still works: the scripts build local `argus-council/*` images as before,
    and `deploy/docker-compose.build.yml` adds the build sections back for plain Compose.

### Changed

- The schema gains `runs.resumed_from_id` (migration 0020).
- `notes_write` posts to the council board, which is shown to every member on every turn; before,
  notes were seen only through `notes_read`.
- Ledger entries can have direction `internal` (between members of one council), shown as
  *Council* in the ledger browser.
- **The Insights dashboard is rebuilt.**
  - Each headline number shows its change against the previous window of the same length.
  - Runs per day are stacked by outcome, next to a *Right now* panel of live runs and the ones
    waiting for your approval.
  - Spend over time sits beside spend by model.
  - *Tool reliability* is now a table: error rate, calls, average time, and each tool's most
    common error.
  - It also has a model and provider health table, oversight with the auto-approved share, the
    run mix, top failures, guardrail violations, and the costliest runs.
  - `GET /insights` adds `previous_totals`, a per-hour or per-day `series` (computed on the
    server, no longer from the newest 200 runs), each tool's `top_errors` and
    `oversight.approvals_auto`.
  - Charts follow one set of rules: status colours mean status and nothing else, gridlines are
    solid, bars are thin, and headline numbers are set in the sans face.
- The runs list includes `pending_approvals` for live runs, so Home's *Needs you* and the
  dashboard can tell which runs are waiting for an answer.
- **Home is a home page.** The composer leads, and its configuration folds into one *Run settings*
  row that summarises the choices. Runs waiting for you come first. A side rail shows the last
  7 days, tools above 20% errors, and whether model providers are answering.
- `web_fetch` extracts article text with trafilatura and sends ordinary browser request headers.
  It retries timeouts, 429 and 502–504 responses twice, with backoff, honouring `Retry-After` up
  to 5 s. On 401/403/404/410/429/451 or a bot-check page it falls back to the Internet Archive's
  closest snapshot. That goes through the same SSRF checks and only when the run's domain policy
  allows archive.org. Bot checks are reported, never bypassed. Every error says what to do next:
  for a 404, for example, search for the real address instead of guessing URLs.
- `knowledge_read` finds a document by id, exact file name, the `knowledge base/file` form that
  `knowledge_search` cites (with or without `#chunk`), base name, title, or a close match.
  Knowledge base names match regardless of case. A miss lists the closest file names.
- `artifact_read` accepts `./`, `/workspace/` and `workspace/` prefixes, any case, a unique base
  name or a close match. A miss lists the workspace's files.
- Failed tool calls end with a `Recovery:` line when the tool gave no guidance: the schema for bad
  arguments, "look it up first" for missing names, the available tools for an unknown tool.
  Read-only built-in tools get one automatic retry after a timeout or dropped connection.
- The interface: badges and menu labels are in sentence case instead of all caps, status badges
  are square instead of pills, and the Insights KPI cards drop their tinted icon circles.

### Fixed

- **Resuming a run with linked knowledge works.** The old run's links are stored as strings and were
  compared with the database's UUIDs, so every such resume failed: with "Knowledge base not found"
  on Postgres, and an internal error on SQLite. They are normalised now, and a knowledge base deleted
  since is left out instead of refusing the resume.
- **A resumed run gets its whole board back.** Before, it rebuilt only the notes written with
  `notes_write`, and lost the step results, reviews and helpers' results posted to the board.
- **Runs halted before this release resume too.**
  - Their board is rebuilt from their A2A board posts (or, for older runs still, their
    `notes_write` calls).
  - Their saved guardrails take the new settings' defaults.
  - A run that failed to resume with "Knowledge base not found" can simply be resumed again.
- **Claude 5-family turns no longer fail on a stale thinking block.**
  - On Claude Opus 5.5, Sonnet 5.5, Haiku 5.5 and Fable 5.1, a thinking block is bound to the
    conversation that produced it. A council member's prompt carries the live board and its history
    is compacted, so for accounts the API enforces (created on or after 2026-08-31), a turn could
    fail with "bound to a different conversation".
  - After the first such 400, the provider retries once with
    `thinking.block_binding.prefix_mismatch_behavior: "drop_block"` (beta
    `thinking-binding-controls-2026-08-01`), and keeps sending it for that provider. Stale blocks
    are dropped and the turn goes on.
  - Accounts that aren't enforced send their requests unchanged.
- **PDF exports no longer fail with `internal_error`.** Two problems in a row caused it:
  - A table cell, callout or quote taller than one page made reportlab raise `LayoutError` on
    every render attempt. Those rows now split across pages.
  - The renderer's last fallback, the plain exporter, then crashed on the report's in-page links
    (`#executive-summary` in the table of contents). Only absolute links (`http`, `https`,
    `mailto`) become clickable now, and the others stay as text.
  - The last fallback can no longer fail; at worst it keeps the words as plain paragraphs. If an
    export still cannot be rendered, `POST /runs/{id}/exports` answers `422 export_failed` with the
    reason, instead of a bare 500.
- Section tabs (Connections, Settings, Insights) no longer show a stray vertical scrollbar at
  their right edge.

## [0.1.2] - 2026-11-05

### Security

- `SKILL.md` frontmatter is split with a line scan instead of a regular expression that backtracked
  quadratically: a file opening with `---` followed by many `\n ` pairs kept a worker busy for
  minutes at the 400,000-character limit (CodeQL `py/polynomial-redos`).
- Skill validation errors and the agent runner's error events return a message written for the
  caller instead of the exception's text (CodeQL `py/stack-trace-exposure`). An invalid YAML
  frontmatter error names the problem and its line and column, and no longer quotes the input back.
- API keys are hashed with PBKDF2-SHA256 instead of plain SHA-256 (CodeQL
  `py/weak-sensitive-data-hashing`). Existing keys keep working: migration 0019 marks them
  `sha256` in the new `api_keys.hash_scheme` column, and each is re-hashed with PBKDF2 on its first
  use. The SHA-256 fallback goes once no `sha256` rows remain.
- Every URL fetched by `web_fetch`, the live data tools and knowledge-base URL imports, and every
  redirect they follow, must be a plain `http(s)` URL: a host name or IP literal, an optional port,
  and no user info, whitespace, control characters or backslashes. Those are where Python's and
  httpx's URL parsers can disagree about the host (CodeQL `py/full-ssrf`).
- `minimatch` 11.0.4 replaces 10.2.6 under `typescript-eslint` through an npm override, fixing a
  denial of service through glob-pattern amplification (GHSA-g3hv-75wg-m249). `npm audit` reports
  no vulnerabilities.

- The web image's runtime stage is never taken from the build cache (CI and `scripts/build.sh`), so
  its `apk upgrade` always installs current Alpine fixes. A cached layer had kept libexpat 2.9.0
  (CVE-2026-113351, CVE-2026-117610, CVE-2026-118370, all fixed in 2.10.0), which failed the Trivy
  scan in CI's docker job.

### Changed

- The CodeQL workflow pins `actions/checkout` and `github/codeql-action` to commit SHAs, like every
  other workflow.

## [0.1.0] - 2026-11-03

### Added

- **Backend foundation**: FastAPI API, PostgreSQL with Alembic migrations, Redis cache with an
  in-memory fallback, Argon2id passwords, JWT access tokens with rotating refresh tokens, scoped API
  keys, councils, Docker images and CI.
- **Multi-provider LLM layer**: Anthropic (official SDK), OpenAI, Gemini, Mistral, Groq,
  OpenRouter, DeepSeek, xAI, Together, Ollama, vLLM, LM Studio, llama.cpp, custom
  OpenAI-compatible endpoints and an offline mock provider, with routing, fallbacks, caching and
  cost accounting; provider health checks and masked key hints.
- **Council runtime**: planning, parallel execution, a thought bus with interception and
  correction, guardrails, approvals with argument editing, votes, an append-only event log and live
  Server-Sent Events with resumption.
- **Agent protocols**: MCP server and client, A2A, ACP, and a per-user hash-chained protocol ledger
  with verification; live `protocol.call` events; MCP trust levels, per-tool approval and a
  remote-agent approval flag; MCP discovery and A2A/ACP refreshes ledgered.
- **Modes and outputs**: a coding sandbox container with no network route, research tools with
  numbered sources, chat; exports to txt, md, html, LaTeX, PDF, DOCX and JSON.
- **Skills**: `SKILL.md` packages loaded on demand, six built-in skills, an eight-skill marketplace,
  import and export, and version history with restore.
- **CLI agents**: council seats on the vendors' official CLIs (Claude Code, Codex CLI, Gemini CLI),
  signed in with the owner's own account or a per-user CLI API key, run by an opt-in `runner`
  container with every built-in CLI tool off; vendor sessions kept per seat, hybrid councils with
  per-seat fallback chains, subscription usage reported apart from API spend, and
  `scripts/agent-login.sh`. Off unless `ARGUS_CLI_AGENTS_ENABLED=true`.
- **Sub-councils**: the `subcouncil` tool with clamped guardrails, budget charge-back, a depth
  limit and a live relay into the parent's stream.
- **Knowledge**: knowledge bases with BM25 search and citations, and council-scoped memory.
- **API integration**: signed webhooks with retries, idempotent run creation, write scopes on
  every router and protocol write path, run templates with variables, and in-app notifications.
- **Roles**: admin, member and viewer, with admin user management.
- **Observability**: Prometheus metrics, an audit log and run insights.
- **Data**: scheduled retention for runs, events and audit rows, account export and deletion.
- **Web UI**: run composer, command palette, live run workspace with Timeline, Map, Gantt, Heatmap
  and Route views and replay, council builder, skills library and editor, knowledge, templates,
  connections and ledger browser, insights, audit log, and settings for profile, API keys,
  webhooks, data and users.
- **Operations**: `deploy.sh`, `update.sh` (backup and automatic rollback), `restore.sh`,
  `build.sh` and `smoke.sh`.
- **Reviews**: implementation, design consistency and UI specification reports in `docs/`, and a
  security audit and threat model in `docs/security/` with a `SECURITY.md` reporting policy.
- **Reliability**: runs always reach a final status (database blips, restarts, start failures,
  cancels racing starts), transient provider errors are retried, live streams end on shutdown,
  sub-councils have their own timeout and share the parent's budget, protocol calls no longer hold
  database connections, and a Redis outage degrades instead of failing every request. One JSON
  error envelope with a request id, bounded Prometheus labels, failure-mode metrics and alert rules
  in `deploy/prometheus/`.
- **Data**: a durable, bounded webhook outbox; PDF uploads to the knowledge base; a server-side
  ledger purpose filter; account export and deletion that cover everything a user owns; insights
  that count sub-council spend once.
- **Security**: SSRF and DNS-rebinding guards on every outbound connection, a sandbox with no
  network that is reached over a Unix socket, server-side logout and session revocation, login
  throttling that cannot be bypassed with forwarded headers, admin changes restricted to sessions
  or full-scope keys, optional TOTP two-factor sign-in with recovery codes, a separate uid for every
  sandbox execution, capped peer response bodies, and a smoke test that no longer leaves a known
  admin account behind.
- **Operations**: `backup.sh` with verified, checksummed backups; `update.sh` rollback that
  restores or downgrades the schema; immutable rollback image tags; a stub-docker test harness and
  a real backup, update, rollback and restore run in CI.
- **Web UI consistency**: shared page widths, headers, breadcrumbs, filters, form actions and
  segmented controls; a More tab on phones; the run inspector and council rail on small screens;
  field-level sign-in errors; a session that survives rate limits and outages at startup; one
  toolbar across the run views; 24 px and 44 px touch targets; accessibility fixes.
- **Brand and documentation**: the Argus Council mark and lockups (`docs/brand/`, generated by
  `tools/build_brand.py`), a README with Mermaid diagrams, a MkDocs Material documentation site
  published to GitHub Pages with a generated API reference, a wiki mirror, contributor files,
  issue and pull request templates, and Dependabot.
- **Auto councils**: the composer can compose the council for the task (*Council: Auto*). A planner
  model reads the topic and picks the roles, how many of each and a focus per seat, always with a
  chair and an overseer; with no model reachable a keyword planner does it instead. Preview the
  council before starting, or let the server plan when the run starts (`RunIn.auto_council`,
  `POST /runs/plan`, explicit `RunIn.seats`).
- **Auto models per seat** (*Model: Auto*): every seat gets a model from the providers you have
  connected (`RunIn.auto_models`), chosen by **competence for the role against expected cost**. Each
  role states the competences it needs (reasoning, coding, writing, speed), a floor and how many
  input and output tokens a seat uses over a run; each model has a competence profile and a price per
  input and output token (billing price, public list price, or a flagged name-based estimate; free
  for subscription CLI accounts and self-hosted endpoints). A strategy (`model_strategy`: `quality`,
  `balanced`, `economy`) sets the trade-off, and the council is fitted to the run's dollar budget by
  the cheapest downgrades first and, for an auto council, by shedding optional seats. The planner is
  told what seats cost, the plan preview shows each seat's competence and expected spend and the
  total, and `ARGUS_MODEL_PROFILES` overrides competence and reference prices.
- **Competence-aware step assignment**: a step the chair's plan does not assign goes to the member
  most competent for that kind of work, net of load and cost (no more round robin); a role held by
  several members goes to the least loaded. Sub-councils pick a model per child seat from the parent
  council's models within the child's budget.
- **Structured reports** for research and general runs ([Reports](https://lordprime.github.io/Argus-Council/concepts/reports/)): a
  pipeline of specialised agents (architect, data analyst, parallel section authors, editor, reviewer,
  revisers) builds `report.json` with an outline check-in (validator, independent reviewer and,
  with `guardrails.report.human_checkins`, you), analyst-only chart data, a review loop of autofix,
  a deterministic validator (structure, data shapes, citations, provenance of numbers, placeholders)
  and a reviewer agent that revises flagged sections until the report passes (rolling back any
  revision that scores worse), budget-aware fallbacks at every stage, and a quality-assurance
  appendix. Rendered to PDF (cover, linked contents, lists of figures and tables, bookmarks, KPI
  cards, vector charts, risk matrix), self-contained HTML (inline SVG charts with data tables, dark
  mode), DOCX (charts as images), LaTeX (pgfplots), Markdown (Mermaid), text (ASCII charts) and JSON;
  every export is read back and checked, and retried more conservatively when it fails
  (`guardrails.report`: `depth`, `max_review_rounds`, `pass_score`, `human_checkins`).

- **Research library**: every page agents read is captured, with its source URL and the run that
  read it, into a per-user knowledge base that every later run searches. Deduplicated by URL and
  capped, evicting the least recently used sources (`ARGUS_KNOWLEDGE_CAPTURE_ENABLED`).
- **Knowledge without files**: add pasted text or a page fetched from a URL to any knowledge base
  (`POST /knowledge-bases/{id}/documents/text` and `/url`).
- **Linked knowledge**: attach knowledge bases to a run before it starts (`knowledge_base_ids`) or
  while it runs (`POST /runs/{id}/knowledge`); agents are told about them from their next turn.
- **Run archive and trash**: archive runs out of the main list, move runs to a restorable trash,
  empty it, and purge it automatically after `ARGUS_RETENTION_TRASH_DAYS` (30).
- **Council map levels**: oversight, council, and tools sit on separate boards at separate levels
  (sub-councils and you on boards of their own), and conduits are routed in gutters, through gaps
  and along spines with their own lanes instead of cutting across platforms.

- **Live web data**: `market_data` (quotes and daily history for stocks, indices, FX, crypto and
  futures, from the Yahoo Finance chart API with a Stooq fallback) and `news_search` (Google News,
  by recency and region). Both are keyless, so they work without a search provider, run under the
  same network checks as `web_fetch` and record every data URL as a source with its retrieval time.
  `web_fetch` also reads CSV, TSV, RSS and Atom documents.
- **New roles**: `scout` (live web and news gathering), `market_analyst` (live market data),
  `fact_checker` (verifies figures and claims against live sources) and `data_analyst` (works over
  spreadsheets in full). Auto councils pick them from the topic; the research roster's second
  researcher is now a scout.
- **Spreadsheets in knowledge bases**: `.csv`, `.tsv` and `.xlsx` uploads, every sheet stored row by
  row with each cell labelled by its column and chunked on row boundaries. `knowledge_read` reads a
  whole document or sheet in order, so agents can compute over full tables.
- **Raising limits instead of halting**: a run that reaches its step, per-agent iteration, runtime or
  token limit asks you in the approval queue to raise it (`guardrails.extensions`); approve and it
  carries on, reject and it halts as before. Waiting does not count toward the runtime.
- **Context condensation**: an agent whose history outgrows `guardrails.context.budget_chars`, after
  old tool outputs are trimmed, has the middle of it summarised into its task by its own model.

### Changed

- `deploy.sh` is the single install-and-update command: it runs every pending migration as an
  explicit step (also in `update.sh`, before the new API starts), with `--pull` to update.
- The offline `mock` provider is no longer offered anywhere unless `ARGUS_ENABLE_MOCK_PROVIDER` is
  set (it stays on for the test suite).
- Skill descriptions may be up to 20,000 words; agents see a summary in their skill index and the
  full text when they load the skill. Loaded skills are never trimmed from an agent's context.

### Fixed

- PDF reports print the rupee sign and other non-Latin-1 characters instead of black boxes: reports
  and charts embed DejaVu Sans (shipped with the backend) in place of the standard Helvetica and
  Courier. KPI cards shrink a long value to fit and break a range after its dash, never mid-number.
- `pypdf` 6.21.4 fixes three denial-of-service issues in PDF parsing (CVE-2026-119203,
  CVE-2026-119204, CVE-2026-119205) that failed the image scan.
- OpenAI's reasoning models (GPT-5, o-series) work: the official API is sent `max_completion_tokens`
  instead of `max_tokens`, and no `temperature` for models that only take the default. Any
  OpenAI-compatible endpoint that rejects either parameter with a 400 is retried once with the
  adjusted request, and the adjustment is remembered for that model.
- Guardrail warnings no longer look like failures: only events that blocked or halted something are
  red; warnings and redactions are amber. Each one is a one-line summary that expands to the rule,
  limit, what was observed, the tool, the source page and, for flagged instruction-like text, the
  matched phrase with the text around it. Such warnings now count as medium in Insights and as
  status, not errors, in the communications heatmap.
- Sandbox commands that leave a background process holding stdout or stderr open (`cmd &`) no
  longer hang until the timeout and report a kill: once the command exits, background processes
  get a one-second grace to finish writing, then everything the run started is stopped. This was
  the cause of the failing CI compose smoke test.
- Test connection works for every provider, not only Anthropic: it no longer needs a default model,
  and any model id can be tested. Hosted kinds now suggest models.
- `notes_write` (and other list arguments) accept a comma-separated or JSON-encoded string, which
  models often send, instead of failing with "Input should be a valid list".

[1.1.0]: https://github.com/lordprime/Argus-Council/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/lordprime/Argus-Council/compare/v0.1.6...v1.0.0
[0.1.6]: https://github.com/lordprime/Argus-Council/compare/v0.1.5...v0.1.6
[0.1.5]: https://github.com/lordprime/Argus-Council/compare/v0.1.4...v0.1.5
[0.1.4]: https://github.com/lordprime/Argus-Council/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/lordprime/Argus-Council/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/lordprime/Argus-Council/compare/v0.1.0...v0.1.2
[0.1.0]: https://github.com/lordprime/Argus-Council/releases/tag/v0.1.0
