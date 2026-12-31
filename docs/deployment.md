# Deployment and Operations

Argus Council ships as a Docker Compose stack (`deploy/docker-compose.yml`) driven by a few
scripts. Each script prints its options with `--help`. This page covers deploying, updating,
rolling back, backing up and restoring, data retention and observability.

```mermaid
flowchart TB
    B[build.sh<br/>images tagged with the commit] --> D[deploy.sh<br/>env, secrets, start, wait]
    D --> RUN((running stack))
    RUN --> U[update.sh<br/>pull, back up, build, restart]
    U -->|healthy| RUN
    U -->|not healthy| RB[automatic rollback<br/>to the previous images]
    RB --> RUN
    RUN --> RO[update.sh --rollback]
    RO --> RUN
    U -.-> BK[(backups/<br/>argus-db-ts.dump<br/>argus-data-ts.tgz<br/>+ .sha256)]
    BS[backup.sh] -.-> BK
    BK -.-> RS[restore.sh]
    RS --> RUN
```

## Deploy

```bash
./scripts/deploy.sh             # pull the published release (ARGUS_VERSION, default latest), migrate, start
./scripts/deploy.sh --local     # build the images from this checkout instead (unreleased code)
./scripts/deploy.sh --release 0.1.4  # pull that release, whatever ARGUS_VERSION says
./scripts/deploy.sh --pull      # git pull first (scripts, compose file, and what --local builds)
./scripts/deploy.sh --smoke     # also run the end-to-end smoke test afterwards (and three Lab checks)
./scripts/deploy.sh --no-build  # start the images already on this host (see build.sh)
./scripts/deploy.sh --no-backup # existing deployment: skip the pre-update backup
./scripts/deploy.sh --ca FILE   # with --local: trust an extra CA while building
./scripts/deploy.sh --with browser,cli-agents,lab  # install optional features (see below)
./scripts/deploy.sh --without browser          # remove one; its volumes are kept
```

By default `deploy.sh` runs a published release: it pulls the images for `ARGUS_VERSION` in
`deploy/.env` (`latest` unless you pin it) from `ARGUS_RELEASE_REPO`. A checkout that is ahead of
the last release therefore still runs that release; to run the code you have checked out, add
`--local`, which builds the images from it (the same as `build.sh`).

`deploy.sh` handles installs and updates alike. On a fresh install it pulls or builds, applies all database
migrations (`alembic upgrade head`) as their own step, and only then starts the stack; if a migration
fails nothing is started. On an existing deployment (`deploy/.version` exists) it hands over to
`update.sh`, below: backup, build, migrate, restart, automatic rollback.

On first run `deploy.sh` copies `deploy/.env.example` to `deploy/.env` and generates any empty
secret (`ARGUS_SECRET_KEY`, `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `ARGUS_SANDBOX_TOKEN`). It waits
until the web container answers and the API reports ready through it, then records the running
version in `deploy/.version`.

### Optional features

The live browser (`browser`), [CLI agents](cli-agents.md) (`cli-agents`) and
[the Lab](concepts/lab.md) (`lab`) are not installed by default. Install them with `--with` and remove them with `--without`. Both take a comma-separated
list and can be repeated:

```bash
./scripts/deploy.sh --with browser,cli-agents   # install two of them
./scripts/deploy.sh --with browser              # install the live browser only
./scripts/deploy.sh --without cli-agents        # remove CLI agents
```

`--with` and `--without` add or remove the names in `COMPOSE_PROFILES` in `deploy/.env`, keeping
any other profiles, then deploy as usual. Any other name is refused.

The compose profile is the only server-side switch. On every run, `deploy.sh` and `update.sh` fill
in the matching settings from `COMPOSE_PROFILES` and log each change they make, so a hand edit of
`COMPOSE_PROFILES` works too:

| Profile | On | Off |
| --- | --- | --- |
| `browser` | `ARGUS_BROWSER_URL=unix:/run/argus-browser/browser.sock` if empty; `ARGUS_BROWSER_TOKEN` generated if empty | `ARGUS_BROWSER_URL=` (empty) |
| `cli-agents` | `ARGUS_CLI_AGENTS_ENABLED=true`; `ARGUS_RUNNER_TOKEN` generated if empty | `ARGUS_CLI_AGENTS_ENABLED=false` |
| `lab` | `deploy/lab.env` with `ARGUS_LAB_ENABLED=true` and `ARGUS_IMAGE_DIGEST` | `deploy/lab.env` removed |

The tokens of a feature that is off are left alone. You no longer set these settings by hand.

Removing a feature stops and removes its containers (`browser` and `egress`, `runner`, or
`lab-worker`) once the rest of the stack is up. Their volumes are kept, including users' CLI sign-ins in
the runner, and so are the Lab's studies in the database, so `--with` brings the feature back as it was.

`COMPOSE_PROFILES` set in the environment overrides `deploy/.env`, so `--with` and `--without`
would have no effect: the script refuses to run and says so. Unset it in the environment, or change
it there instead.

Installing is a server step: the web app has no Docker access. Once a feature is installed, an
admin turns it on or off in **Settings → Features**, at any time and without a restart; see
[Configuration](configuration.md#optional-features). For a feature that is not installed, that
page shows the command to run on the server.

### The live browser

The live browser (the `browse` tool and the run's Browser view) is installed with
`./scripts/deploy.sh --with browser` ([above](#optional-features)). Without `ARGUS_BROWSER_URL` the
API has no `browse` tool and agents keep using `web_fetch`, even if the containers run. See
[Configuration](configuration.md#live-browser) for the settings and
[Security](security-overview.md#the-live-browser) for what it can and cannot do.

* **Two containers.** `browser` (Chrome and agent-browser, behind a token) and `egress` (the proxy
  that is its only way out). The default `docker compose up` does not start them.
* **Image.** `deploy.sh` pulls the published `browser` image with the others; `deploy.sh --local`
  (and `build.sh`) builds it from `backend/docker/browser.Dockerfile` when the profile is on. It is
  built for amd64 only (Chrome for Testing has no arm64 build), so the profile does not run on
  arm64 hosts.
* **Docker 26 or newer is advised.** On older engines the embedded DNS resolver can forward
  queries from internal networks, which would give a compromised browser a way to send data out
  through DNS lookups.
* **Releases.** The release workflow builds and scans the browser image too. Trivy may fail a
  release on a CVE in a Chrome library; refresh the pinned Chrome version in the Dockerfile (do
  this regularly anyway: renderer bugs are fixed in Chrome releases) and release again.
* **Integration test.** `./scripts/tests/browser-integration.sh` runs the real thing on a Docker
  host: it builds the `browser` and `api` images, starts `browser`, `egress` and two local test
  sites under their own compose project (`argus-browser-test`, its own networks and volumes, so a
  deployed stack is not touched), and runs `backend/tests/integration/test_browser_real.py`
  against them. The sites are local: `site.argus.test` (a public-range address on a network only
  `egress` shares, served over http and https with a throwaway CA that only the test browser
  trusts) and `canary.argus.test` (a private address `egress` could route to, which must never be
  reached). It proves that a page loads and can be read and followed, that form submissions
  (including through a service worker, and from inside a cross-site iframe, which must still load
  and run) never reach the site, that a download leaves no file, that
  write actions are refused by the service and by agent-browser's policy, that the private canary
  and loopback services in the browser container are unreachable, and that frames stream. Expect a
  few minutes, most of it the first image build. Options: `--no-build` uses images
  already built, `--keep` leaves the stack up (and prints the command that removes it), and
  arguments after `--` go to pytest. After the tests it also fails if egress let Chrome reach any
  Google service (`google.com`, `gstatic.com`, `googleapis.com`): only the test sites belong in
  its log. It removes the stack, volumes and temp directory on exit, and prints the browser and
  egress logs when it fails; the browser service logs at DEBUG here, so they include the CDP
  guard's trace of every target and command. It needs `uv`, Docker with Compose v2 and internet access only to pull base images and build, and is not part of the normal
  test run.

### The Lab

`./scripts/deploy.sh --with lab` installs [the Lab](concepts/lab.md). It needs a release after 1.0.0, or
`--local`.

* **One container.** `lab-worker` runs the API image with the command `argus-lab worker`. It takes trials
  from the database and runs them with the same code as the API, in its own process: 2 CPUs, 2 GB, one
  trial at a time (`ARGUS_LAB_CONCURRENCY`), hardened like the API, no published port. It is on the
  `frontend` network for its way out to the model providers, and hidden tests of coding tasks run in the
  sandbox. The default `docker compose up` does not start it.
* **`deploy/lab.env`.** The compose file adds this file's settings to the API and the worker when it
  exists. Without it, `docker compose config` is what it was before the Lab. An optional `env_file` needs
  Docker Compose 2.24 or newer, for every install.
* **Order.** Migrations are applied before the worker starts. `update.sh` and `restore.sh` stop it before
  they touch the schema or the data. It has 45 seconds to stop: it finishes its trial or hands it back.
* **Health.** The worker reports to the database every ten seconds. The container is healthy while its
  last report is under a minute old; **Settings → Features** shows the same.
* **Smoke test.** With the Lab installed, `--smoke` also runs its checks C1 (default parity), C3 (leak
  canary) and C12 (assignment), on scripted models and at no cost. The deployment script fails if one of
  them does not pass.
* **Image size.** The API image carries numpy, scipy and pyarrow for the Lab, whether it is installed or
  not: about 130 MB more to download and 400 MB more on disk. The runner and browser images do not.
* **Updates.** Checks count for one commit, so they have to run again after every update. Finish a
  confirmatory stage before you update: on other code it goes on only with a recorded deviation.

Without the scripts, set `COMPOSE_PROFILES=lab` in `.env` and create `lab.env` beside the compose file:

```bash
echo ARGUS_LAB_ENABLED=true > lab.env
docker compose --env-file .env up -d
```

### Building images

To build images only:

```bash
./scripts/build.sh                     # tag with the current commit and :latest
./scripts/build.sh --version 1.2.0     # explicit tag
./scripts/build.sh --ca corp-ca.crt    # trust an extra CA during the build (egress proxies)
./scripts/build.sh --no-cache --pull web
```

Builds retry up to three times, because base-image pulls fail transiently.

### Released images

Every release publishes `ghcr.io/lordprime/argus-council/api`, `.../web` and `.../runner`, tagged
`<version>`, `<major>.<minor>` and, for the highest stable version, `latest`.
`deploy/docker-compose.yml` runs those images by default (`ARGUS_IMAGE_REPO`, `ARGUS_VERSION`), so
plain `docker compose up -d` with an `.env` needs no checkout and no build; see
[Getting started](getting-started.md#deploy-a-release-no-build). Pin `ARGUS_VERSION` rather than
relying on `latest`.

The scripts keep working on local images named `argus-council/<service>:<version>`.
`build.sh --release 0.1.4` (and `deploy.sh` / `update.sh --release`) pulls the release from
`ARGUS_RELEASE_REPO` (default `ghcr.io/lordprime/argus-council`) and tags it so, instead of
building; `--release latest` records the version the image carries, so a rollback finds the same
images again. To build with plain Compose instead, add the build sections:

```bash
ARGUS_IMAGE_REPO=argus-council docker compose -f deploy/docker-compose.yml \
  -f deploy/docker-compose.build.yml --env-file deploy/.env up -d --build
```

### Cutting a release

`.github/workflows/release.yml` builds the images from the release commit, scans `api`, `web` and
`browser` with Trivy, pushes them, and creates the GitHub release with notes from `CHANGELOG.md` and two
assets: `docker-compose.yml` pinned to the version, and `env.example`. Bump the version files first
(see the top of `CHANGELOG.md`); the workflow refuses a version that `backend/pyproject.toml` and
`frontend/package.json` do not carry. Then either:

* push a tag: `git tag v0.1.4 && git push origin v0.1.4`; or
* run it by hand: *Actions → Release → Run workflow*, with the version and the `ref` to release
  (default `main`). A new tag is created at `ref`. If the tag exists, its commit is released again,
  or, with *move_tag* ticked, the tag is moved to `ref` and the notes are refreshed (a re-release).

`<major>.<minor>` and `latest` only move forward: releasing an older version again leaves them on
the newer one. Pre-releases (`0.2.0-rc.1`) get only their own tag. Servers pull without logging
in only if the packages are public: after the first release, check each one (*Package settings →
Change visibility*); a new package can start out private.

### Exposing it

By default the web container listens on all interfaces at port 8080 and the API only on
`127.0.0.1:8000`. Put a TLS-terminating reverse proxy in front of port 8080 for anything beyond a
trusted network, set `ARGUS_CORS_ORIGINS` to your public origin, and close registration
(`ARGUS_ALLOW_REGISTRATION=false`) once your accounts exist.

## Update and roll back

```bash
./scripts/update.sh                          # git pull, back up, build, restart, wait until ready
./scripts/update.sh --no-pull                # deploy the code already checked out
./scripts/update.sh --no-backup              # skip the backup (a rollback then uses alembic downgrade)
./scripts/update.sh --images TAG             # deploy images already built as TAG instead of building
./scripts/update.sh --release 0.1.4          # deploy a published release (no build, no git pull)
./scripts/update.sh --rollback               # go back to the version that ran before the last update
./scripts/update.sh --rollback --restore-db  # ...and load the pre-update backup instead of downgrading
```

`update.sh` refuses to pull over local changes. Before it builds, it tags the images that are
running as `rollback-<time>`, records the database's Alembic revision, takes a backup and writes
`deploy/.rollback-state`, so a rollback still works if the script is interrupted. It then stops the
old API and applies every pending migration with the new images as a separate step (the log shows
the revision before and after), starts the new version, and gives it `ARGUS_READY_TIMEOUT` seconds
(default 240) to become ready. A failed migration rolls back the same way as an unhealthy start.

If it does not, the update rolls back by itself: the API and web containers are stopped, the
pre-update backup is restored when the schema changed (or, with no usable backup, the schema is
downgraded with `alembic downgrade` using the newer image), and the snapshot images are started
again. Re-running a rollback is safe.

`--rollback` downgrades the schema and keeps data written since the update. `--restore-db` loads
the pre-update dump instead, which loses that data. A second `--rollback` rolls forward again.

Version tags include `-dirty-<time>` when the working tree has uncommitted or untracked changes,
so a rebuild never overwrites the image a rollback would return to. The newest three snapshot tags
are kept, plus any tag still in use. `update.sh`, `backup.sh` and `restore.sh` take a lock, so
they never run at the same time.

### Upgrading PostgreSQL

A new major version of PostgreSQL cannot start on data written by an older one. When the compose
file's `postgres` image is newer than the data in the `pgdata` volume, `update.sh` (and `deploy.sh`
over an existing volume) moves the database across before migrating:

1. A temporary server of the old version starts on the volume, without a network, and takes a
   `pg_dump` into `backups/` with a `.sha256` file, read back completely like any backup.
2. The old cluster is moved to `pg<old>-retired-<time>` inside the volume. It is kept, not deleted,
   and the new image no longer looks there.
3. The new version initialises the volume and the dump is restored into it in one transaction.

A failure before step 2 leaves the old data untouched. If the run stops after step 2, the volume
records the dump in progress, and the next `update.sh` restores it, unless a restore already went
through. Going back to an older major version is refused. A rollback after the upgrade keeps the
new PostgreSQL version and only puts the schema back. Once the new version has run for a while,
you can delete the retired cluster to free the space:

```bash
docker run --rm --user 70:70 -v argus_pgdata:/v postgres:19-alpine sh -c 'ls -d /v/pg*-retired*'
docker run --rm --user 70:70 -v argus_pgdata:/v postgres:19-alpine rm -rf /v/pg17-retired-<time>
```

**0.1.6 moves from PostgreSQL 17 to 19.** From PostgreSQL 18, the image keeps its data in
`/var/lib/postgresql/<major>/docker`, so `pgdata` is now mounted at `/var/lib/postgresql` (it was
`/var/lib/postgresql/data`). Update the checkout first and then run the new script: an
`update.sh` started from 0.1.5 keeps running its own copy after `git pull`, and that copy knows
nothing of the upgrade.

```bash
git pull --ff-only
./scripts/update.sh --no-pull
```

If you already ran `./scripts/update.sh` from 0.1.5, PostgreSQL 19 refuses to start on the 17
data and the update fails. Your data is untouched; run `./scripts/update.sh --no-pull` and it
completes the upgrade.

Without the scripts (only the released compose file and `.env`), do the same steps by hand while
0.1.5 still runs:

```bash
dc() { docker compose -f docker-compose.yml --env-file .env "$@"; }
dc exec -T postgres pg_dump -U argus -d argus -Fc >argus-pg17.dump  # 1. dump with the 17 server
dc down                                                               # stop the stack, keep volumes
docker run --rm --user 70:70 -v argus_pgdata:/v postgres:19-alpine sh -c 'cd /v && mkdir pg17-retired &&
  for f in * .[!.]*; do if [ -e "$f" ] && [ "$f" != pg17-retired ]; then mv "$f" pg17-retired/; fi; done'
# 2. switch to the 0.1.6 docker-compose.yml, then let 19 initialise the volume (3.):
dc up -d postgres
until dc exec -T postgres pg_isready -h 127.0.0.1 -U argus -d argus; do sleep 2; done
dc exec -T postgres pg_restore -U argus -d argus --no-owner <argus-pg17.dump
dc up -d                                                              # the API migrates and starts
```

## Back up and restore

```bash
./scripts/backup.sh                      # back up now; prints the new dump's path (cron-safe)
./scripts/restore.sh --list              # list the backups and whether their checksums match
./scripts/restore.sh                     # restore the newest backup (asks for confirmation)
./scripts/restore.sh 20261027T120000Z    # restore the backup with this timestamp
./scripts/restore.sh path/to/argus-db-<ts>.dump
./scripts/restore.sh --db-only ...       # leave the artifact volume as it is
./scripts/restore.sh --yes ...           # do not ask for confirmation (for automation)
```

`backup.sh`, and `update.sh` before every update, write a pair of files to `backups/` (or
`ARGUS_BACKUP_DIR`): a tarball of the artifact volume `argus-data-<timestamp>.tgz` and a `pg_dump`
custom-format dump `argus-db-<timestamp>.dump`, each with a `.sha256` file. Each file is written
as `.partial`, read back completely (`gzip -t`, `pg_restore` of the whole archive) and only then
renamed, so an interrupted or failed backup never looks valid. The newest `ARGUS_BACKUP_KEEP`
backups (default 14) are kept.

`restore.sh` checks every file against its `.sha256` and reads it to the end before it changes
anything, and refuses a truncated or altered backup; backups from before checksums existed restore
with a warning. The `api`, `web` and `lab-worker` containers are stopped while the database is replaced (the
`public` schema is dropped and the dump loaded in one transaction, committed only if `pg_restore`
succeeded) and started again afterwards, also when the restore fails. The artifact tarball, when
present, replaces the contents of the artifact volume.

Both files together hold all of [the Lab](concepts/lab.md): studies, trials, prompts and outputs are in
the database, downloaded benchmark files in the artifact volume. After a restore,
`argus-lab check --ids C11` recomputes the hash of every trial.

!!! tip "Back up on a schedule"
    `update.sh` backs up before every update, but nothing backs up in between. Run
    `./scripts/backup.sh` from cron, and copy `backups/` off the host.

## Data retention

The API prunes old data in small batches every `ARGUS_RETENTION_INTERVAL_S` seconds (hourly by
default). `0` days keeps data forever.

| Setting | Default | Deletes |
| --- | --- | --- |
| `ARGUS_RETENTION_RUN_DAYS` | `0` | Finished top-level runs with their sub-runs, events, artifacts and blob files |
| `ARGUS_RETENTION_EVENT_DAYS` | `0` | Only the event log of finished runs; the run, result and artifacts stay |
| `ARGUS_RETENTION_AUDIT_DAYS` | `365` | Audit rows |
| `ARGUS_RETENTION_LEDGER_DAYS` | `0` | Ledger entries. Keep `0`: pruning breaks verification permanently |
| `ARGUS_RETENTION_TRASH_DAYS` | `30` | Runs moved to the trash this many days ago, like `RUN_DAYS` deletes them |

Runs of [the Lab](concepts/lab.md) are never deleted by these settings: they are the evidence behind a
study's results.

Blob directories whose run no longer exists are swept as well. Admins can see the policy and the
last pass under *Settings, Data and privacy*, or with `GET /api/v1/admin/retention`, and run a pass
now with `POST /api/v1/admin/retention/run` (`{"dry_run": true}` only counts what would go).

### Account export and deletion

Every user can download everything they own as a zip with `POST /api/v1/me/export` (up to
`ARGUS_EXPORT_MAX_BYTES`); secrets such as encrypted credentials, password and key hashes and
webhook secrets are never included. `DELETE /api/v1/me` with the account password deletes the
account and its data. The last active admin cannot delete their account until another admin
exists.

## Observability

| Signal | Where |
| --- | --- |
| Health | `GET /health/live`, `GET /health/ready` (database and cache) |
| Metrics | `GET /metrics` (Prometheus): HTTP traffic and latency; runs started, finished and active; LLM calls, tokens, cost and latency per provider and model; tool calls and latency; intercepts; guardrail violations; approvals; protocol calls. Set `ARGUS_METRICS_TOKEN` to scrape it in production |
| Audit log | Every state-changing request (actor, action, target, IP, user agent, outcome), including failed sign-ins; secrets are never stored. `GET /api/v1/audit`, admins add `?all=true`; the UI at `/insights/audit` exports CSV |
| Insights | `GET /api/v1/insights?days=30`: success rate, spend and latency per model, tool error rates, intercepts by reason, guardrail violations, top failure reasons. The UI at `/insights` |
| Logs | JSON logs with request ids (`ARGUS_LOG_JSON=true`); every response carries `X-Request-ID`. Docker rotates container logs at 10 MB, five files |

`/metrics` is served by the API container only; the web container does not proxy it. With the
default `ARGUS_API_BIND=127.0.0.1`, scrape it from the Docker host, or publish the API port on an
interface your Prometheus can reach.

```yaml
# prometheus.yml
scrape_configs:
  - job_name: argus
    metrics_path: /metrics
    authorization:
      credentials: <ARGUS_METRICS_TOKEN>
    static_configs:
      - targets: ["127.0.0.1:8000"]
```
