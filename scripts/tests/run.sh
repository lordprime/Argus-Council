#!/usr/bin/env bash
# Tests for the deploy scripts (backup, update, rollback, restore) against a stub `docker`.
# Plain bash, no Docker needed (with the docker CLI, the rendered compose file is compared too):
#
#   ./scripts/tests/run.sh            # all tests
#   ./scripts/tests/run.sh rollback   # only tests whose name contains "rollback"
#
# Each test copies scripts/ into a fresh git checkout under a temp dir and puts stubs/ (docker,
# curl, sleep) first on PATH. The docker stub keeps the simulated images, containers and database
# in $STUB_STATE; see stubs/docker for the model.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
FILTER="${1:-}"
PASS=0 FAIL=0 FAILED=()
WORK="$(mktemp -d "${TMPDIR:-/tmp}/argus-deploy-tests.XXXXXX")"
if [ -n "${KEEP:-}" ]; then echo "keeping $WORK"; else trap 'rm -rf "$WORK"' EXIT; fi

# ---------------------------------------------------------------- fixture

# setup: a deployment running version v1 (migration head 1), database at revision 1.
setup() {
  T="$WORK/$1"
  R="$T/repo"
  export STUB_STATE="$T/state"
  mkdir -p "$R/deploy" "$R/backend" "$R/frontend" "$STUB_STATE"/{tags,ids,db,ct}
  cp -R "$REPO/scripts" "$R/"
  cp "$REPO/deploy/docker-compose.yml" "$R/deploy/"
  cp "$REPO/.gitignore" "$R/"
  cd "$T" || exit 1 # stray relative paths in a broken test land here, not in the checkout
  printf '%s\n' ARGUS_SECRET_KEY=x POSTGRES_PASSWORD=x REDIS_PASSWORD=x ARGUS_SANDBOX_TOKEN=x >"$R/deploy/.env"
  git -C "$R" init -q
  git -C "$R" add -A
  git -C "$R" -c user.name=t -c user.email=t@example.com commit -qm init
  printf 'head=1\nhealthy=1\n' >"$STUB_STATE/ids/sha256:v1-api"
  printf 'head=1\nhealthy=1\n' >"$STUB_STATE/ids/sha256:v1-web"
  echo sha256:v1-api >"$STUB_STATE/tags/argus-council_api_v1"
  echo sha256:v1-web >"$STUB_STATE/tags/argus-council_web_v1"
  echo sha256:v1-api >"$STUB_STATE/ct/api"
  echo sha256:v1-web >"$STUB_STATE/ct/web"
  echo healthy >"$STUB_STATE/ct/api.status"
  touch "$STUB_STATE/postgres_up"
  echo 1 >"$STUB_STATE/db/rev"
  echo d1 >"$STUB_STATE/db/data"
  echo 17 >"$STUB_STATE/db/pgmajor"   # PostgreSQL 17, kept at the root of the volume as up to 17
  echo root >"$STUB_STATE/db/layout"
  echo a1 >"$STUB_STATE/artifacts"
  echo v1 >"$R/deploy/.version"
  unset STUB_BUILD_HEAD STUB_BUILD_HEALTHY STUB_BUILD_FAIL STUB_PGDUMP_FAIL STUB_TAR_FAIL \
    STUB_FORCE_UNHEALTHY STUB_DOWNGRADE_FAIL STUB_MIGRATE_FAIL STUB_PULL_FAIL STUB_PULL_VERSION \
    STUB_PG_IMAGE_MAJOR STUB_PG_IMAGE_VERSION STUB_RETIRE_FAIL STUB_RESTORE_FAIL STUB_TMP_PG_FAIL \
    ARGUS_RELEASE_REPO ARGUS_BACKUP_DIR ARGUS_BACKUP_KEEP ARGUS_READY_TIMEOUT COMPOSE_PROFILES
  export ARGUS_READY_TIMEOUT=20 # a broken version is given up on after 20 polls, not 240
}

# run SCRIPT ARGS...: run a copied script with the stubs first on PATH; output goes to $T/out.
run() {
  local script="$1"; shift
  PATH="$HERE/stubs:$PATH" bash "$R/scripts/$script" "$@" >"$T/out" 2>&1 </dev/null
}

st() { cat "$STUB_STATE/$1" 2>/dev/null; }          # stub state value
running_api() { st ct/api; }
tag_id() { st "tags/$(printf '%s' "$1" | tr '/:' '__')"; }
count() { [ -f "$STUB_STATE/$1" ] && wc -l <"$STUB_STATE/$1" | tr -d ' ' || echo 0; }
stateval_in_test() { grep -E "^$1=" "$R/deploy/.rollback-state" 2>/dev/null | tail -n1 | cut -d= -f2-; }
dumps() { find "$R/backups" -name 'argus-db-*.dump' 2>/dev/null | sort; }

# ---------------------------------------------------------------- assertions

CUR="" CUR_OK=1
check() { # check DESCRIPTION COMMAND...
  local what="$1"; shift
  if ! "$@"; then
    CUR_OK=0
    printf '    FAIL: %s\n' "$what"
  fi
}
eq() { [ "$1" = "$2" ] || { printf '    expected [%s], got [%s]\n' "$2" "$1"; return 1; }; }
contains() { grep -qF -- "$2" "$1" || { printf '    [%s] not in %s\n' "$2" "${1##*/}"; return 1; }; }
lacks() { ! grep -qF -- "$2" "$1" || { printf '    [%s] unexpectedly in %s\n' "$2" "${1##*/}"; return 1; }; }
ok() { "$@"; }
fails() { ! "$@"; }

begin() {
  CUR="$1" CUR_OK=1
  case "$CUR" in *"$FILTER"*) ;; *) return 1 ;; esac
  printf '  %s\n' "$CUR"
  setup "$CUR"
}
end() {
  if [ "$CUR_OK" = 1 ]; then
    PASS=$((PASS + 1))
  else
    FAIL=$((FAIL + 1)) FAILED+=("$CUR")
    printf '    --- script output ---\n'
    sed 's/^/    | /' "$T/out" 2>/dev/null | tail -n 40
  fi
}

# ---------------------------------------------------------------- tests

echo "deploy script tests"

if begin backup_writes_verified_files_with_checksums; then
  check "backup.sh succeeds" ok run backup.sh
  dump="$(dumps | tail -n1)"
  check "a dump exists" test -s "$dump"
  check "the dump has a checksum file" test -f "$dump.sha256"
  check "the checksum matches" eq "$(cut -d' ' -f1 <"$dump.sha256")" "$(sha256sum "$dump" | cut -d' ' -f1)"
  check "sha256sum -c accepts it" ok bash -c "cd '$R/backups' && sha256sum -c --quiet '${dump##*/}.sha256'"
  tgz="${dump/argus-db-/argus-data-}"; tgz="${tgz%.dump}.tgz"
  check "the artifact tarball exists" test -s "$tgz"
  check "the tarball has a checksum file" test -f "$tgz.sha256"
  check "no .partial left" eq "$(find "$R/backups" -name '*.partial' | wc -l | tr -d ' ')" 0
  check "the dump path is printed last" eq "$(tail -n1 "$T/out")" "$dump"
  check "the lock is released" fails test -e "$R/deploy/.lock"
  end
fi

if begin backup_failed_pg_dump_leaves_no_dump; then
  run backup.sh
  first="$(dumps)"
  export STUB_PGDUMP_FAIL=1
  check "backup.sh fails" fails run backup.sh
  check "only the earlier dump remains" eq "$(dumps)" "$first"
  check "no .partial left" eq "$(find "$R/backups" -name '*.partial' | wc -l | tr -d ' ')" 0
  check "the error is reported" contains "$T/out" "pg_dump failed"
  end
fi

if begin backup_two_in_one_second_do_not_collide; then
  run backup.sh; run backup.sh
  check "two dumps" eq "$(dumps | wc -l | tr -d ' ')" 2
  end
fi

if begin backup_prunes_old_and_partial_files; then
  export ARGUS_BACKUP_KEEP=2
  mkdir -p "$R/backups"
  echo junk >"$R/backups/argus-db-20200101T000000Z.dump.partial"
  run backup.sh; run backup.sh; run backup.sh
  check "only 2 dumps kept" eq "$(dumps | wc -l | tr -d ' ')" 2
  check "pruned checksums removed too" eq "$(find "$R/backups" -name 'argus-db-*.sha256' | wc -l | tr -d ' ')" 2
  check "stale .partial removed" fails test -e "$R/backups/argus-db-20200101T000000Z.dump.partial"
  end
fi

if begin update_success_with_migration; then
  export STUB_BUILD_HEAD=2
  check "update.sh succeeds" ok run update.sh --no-pull
  next="$(cat "$R/deploy/.built-version")"
  check "the new version is recorded" eq "$(cat "$R/deploy/.version")" "$next"
  check "the new image runs" eq "$(running_api)" "$(tag_id "argus-council/api:$next")"
  check "the database migrated" eq "$(st db/rev)" 2
  prev="$(cat "$R/deploy/.previous-version")"
  case "$prev" in rollback-*) r=0 ;; *) r=1 ;; esac
  check "the previous version is a snapshot tag ($prev)" eq "$r" 0
  check "the snapshot points at the old image" eq "$(tag_id "argus-council/api:$prev")" sha256:v1-api
  check "the rollback state records the old revision" contains "$R/deploy/.rollback-state" "db_revision=1"
  check "the rollback state records the dump" contains "$R/deploy/.rollback-state" "db_dump=$(dumps | tail -n1)"
  end
fi

if begin update_failed_after_migration_restores_db_and_old_image; then
  echo d-before >"$STUB_STATE/db/data"
  export STUB_BUILD_HEAD=3 STUB_BUILD_HEALTHY=0
  check "update.sh fails" fails run update.sh --no-pull
  check "it says it rolled back" contains "$T/out" "update failed and was rolled back"
  check "the pre-update dump was restored" eq "$(count restores.log)" 1
  check "the database is back at revision 1" eq "$(st db/rev)" 1
  check "the data is the pre-update data" eq "$(st db/data)" d-before
  check "the old image runs again" eq "$(running_api)" sha256:v1-api
  check "and it is healthy" eq "$(st ct/api.status)" healthy
  check "the version file names the old images" eq "$(tag_id "argus-council/api:$(cat "$R/deploy/.version")")" sha256:v1-api
  check "no rollback state from the failed update" fails test -f "$R/deploy/.rollback-state"
  check "the API was stopped before the restore" contains "$STUB_STATE/calls.log" "stop api web"
  end
fi

if begin update_failed_after_an_earlier_update_keeps_its_rollback; then
  export STUB_BUILD_HEAD=2
  run update.sh --no-pull
  good="$(cat "$R/deploy/.built-version")"
  good_id="$(tag_id "argus-council/api:$good")"
  # Same commit again, so the broken build overwrites the tag "$good" (M13).
  export STUB_BUILD_HEAD=3 STUB_BUILD_HEALTHY=0
  check "the second update fails" fails run update.sh --no-pull
  check "the build reused the tag" eq "$(cat "$R/deploy/.built-version")" "$good"
  check "the good image runs at revision 2" eq "$(running_api):$(st ct/api.status):$(st db/rev)" "$good_id:healthy:2"
  check "the first update's record is back" contains "$R/deploy/.rollback-state" "db_revision=1"
  from="$(sed -n 's/^from=//p' "$R/deploy/.rollback-state")"
  check "its 'from' names the running images, not the overwritten tag" eq "$(tag_id "argus-council/api:$from")" "$good_id"
  unset STUB_BUILD_HEAD STUB_BUILD_HEALTHY
  check "--rollback still reaches v1" ok run update.sh --rollback
  check "v1 runs at revision 1" eq "$(running_api):$(st ct/api.status):$(st db/rev)" sha256:v1-api:healthy:1
  end
fi

if begin update_failed_without_migration_does_not_restore; then
  export STUB_BUILD_HEAD=1 STUB_BUILD_HEALTHY=0
  check "update.sh fails" fails run update.sh --no-pull
  check "no restore (schema unchanged)" eq "$(count restores.log)" 0
  check "the old image runs again" eq "$(running_api)" sha256:v1-api
  check "and it is healthy" eq "$(st ct/api.status)" healthy
  end
fi

if begin update_failed_no_backup_downgrades_with_new_image; then
  export STUB_BUILD_HEAD=2 STUB_BUILD_HEALTHY=0
  check "update.sh fails" fails run update.sh --no-pull --no-backup
  check "no backup taken" eq "$(dumps | wc -l | tr -d ' ')" 0
  check "alembic downgrade ran" eq "$(count downgrades.log)" 1
  check "with the new image" contains "$STUB_STATE/calls.log" "run --rm --no-deps -T -e ARGUS_RUN_MIGRATIONS=false api alembic downgrade 1"
  check "the database is back at revision 1" eq "$(st db/rev)" 1
  check "the old image runs and is healthy" eq "$(running_api):$(st ct/api.status)" sha256:v1-api:healthy
  end
fi

if begin update_failed_bad_dump_falls_back_to_downgrade; then
  export STUB_BUILD_HEAD=2 STUB_BUILD_HEALTHY=0
  # Corrupt the dump between the backup and the rollback: the build is the window.
  mkdir -p "$STUB_STATE"
  cat >"$T/corrupt-build" <<'EOF'
#!/usr/bin/env bash
for f in "$ROOT_UNDER_TEST"/backups/argus-db-*.dump; do echo garbage >>"$f"; done
exec "$REAL_STUB" "$@"
EOF
  mkdir -p "$T/bin"; cp "$T/corrupt-build" "$T/bin/docker"; chmod +x "$T/bin/docker"
  ROOT_UNDER_TEST="$R" REAL_STUB="$HERE/stubs/docker" PATH="$T/bin:$HERE/stubs:$PATH" \
    bash "$R/scripts/update.sh" --no-pull >"$T/out" 2>&1 </dev/null
  check "update.sh reports the rollback" contains "$T/out" "update failed and was rolled back"
  check "the corrupt dump was refused" contains "$T/out" "checksum mismatch"
  check "no restore from it" eq "$(count restores.log)" 0
  check "downgrade used instead" eq "$(count downgrades.log)" 1
  check "the database is back at revision 1" eq "$(st db/rev)" 1
  end
fi

if begin update_build_reusing_tag_rolls_back_to_old_image; then
  # Clean checkout, same commit: the build reuses the running tag and overwrites it (M13).
  sha="$(git -C "$R" rev-parse --short HEAD)"
  echo sha256:v1-api >"$STUB_STATE/tags/argus-council_api_$sha"
  echo sha256:v1-web >"$STUB_STATE/tags/argus-council_web_$sha"
  echo "$sha" >"$R/deploy/.version"
  export STUB_BUILD_HEAD=1 STUB_BUILD_HEALTHY=0
  check "update.sh fails" fails run update.sh --no-pull
  check "the build reused the tag" eq "$(cat "$R/deploy/.built-version")" "$sha"
  check "the tag was overwritten by the build" ok bash -c "grep -q built '$STUB_STATE/tags/argus-council_api_$sha'"
  check "but the old image runs again" eq "$(running_api)" sha256:v1-api
  check "and it is healthy" eq "$(st ct/api.status)" healthy
  end
fi

if begin update_with_prebuilt_images_and_their_rollback; then
  # What CI does against real containers: deploy existing images (no build) that migrate and fail.
  printf 'head=2\nhealthy=0\n' >"$STUB_STATE/ids/sha256:broken-api"
  echo sha256:broken-api >"$STUB_STATE/tags/argus-council_api_broken"
  echo sha256:v1-web >"$STUB_STATE/tags/argus-council_web_broken"
  export ARGUS_READY_TIMEOUT=5
  check "update.sh fails" fails run update.sh --no-pull --images broken
  check "nothing was built" fails test -f "$STUB_STATE/build_counter"
  check "the images were tagged as the version" eq "$(tag_id "argus-council/api:$(cat "$R/deploy/.built-version")")" sha256:broken-api
  check "the new version got 5s" contains "$T/out" "up to 5s"
  check "the dump was restored" eq "$(count restores.log)" 1
  check "the old image runs at revision 1" eq "$(running_api):$(st ct/api.status):$(st db/rev)" sha256:v1-api:healthy:1
  check "--images with a missing tag fails" fails run update.sh --no-pull --images missing
  check "with a clear error" contains "$T/out" "no image argus-council/api:missing"
  unset ARGUS_READY_TIMEOUT
  end
fi

if begin git_version_marks_untracked_files_dirty; then
  sha="$(git -C "$R" rev-parse --short HEAD)"
  v1="$(bash -c "source '$R/scripts/lib.sh'; git_version")"
  check "clean checkout: plain sha" eq "$v1" "$sha"
  echo new >"$R/scripts/new_migration.py"
  v2="$(bash -c "source '$R/scripts/lib.sh'; git_version")"
  case "$v2" in "$sha"-dirty-*) r=0 ;; *) r=1 ;; esac
  check "untracked file: dirty with a timestamp ($v2)" eq "$r" 0
  rm "$R/scripts/new_migration.py"
  echo "# edit" >>"$R/scripts/smoke.sh"
  v3="$(bash -c "source '$R/scripts/lib.sh'; git_version")"
  case "$v3" in "$sha"-dirty-*) r=0 ;; *) r=1 ;; esac
  check "modified file: dirty ($v3)" eq "$r" 0
  end
fi

if begin rollback_after_successful_update_downgrades_then_rolls_forward; then
  export STUB_BUILD_HEAD=2
  run update.sh --no-pull
  next="$(cat "$R/deploy/.built-version")"
  new_id="$(tag_id "argus-council/api:$next")"
  unset STUB_BUILD_HEAD
  check "--rollback succeeds" ok run update.sh --rollback
  check "schema downgraded to 1" eq "$(st db/rev)" 1
  check "by alembic downgrade (keeps data)" eq "$(count downgrades.log)" 1
  check "no restore" eq "$(count restores.log)" 0
  check "the old image runs" eq "$(running_api):$(st ct/api.status)" sha256:v1-api:healthy
  check "--rollback again rolls forward" ok run update.sh --rollback
  check "the new image runs" eq "$(running_api):$(st ct/api.status)" "$new_id:healthy"
  check "and migrated again" eq "$(st db/rev)" 2
  check "without another downgrade" eq "$(count downgrades.log)" 1
  end
fi

if begin rollback_restore_db_loads_pre_update_dump; then
  echo d-before >"$STUB_STATE/db/data"
  export STUB_BUILD_HEAD=2
  run update.sh --no-pull
  echo d-after-update >"$STUB_STATE/db/data"
  check "--rollback --restore-db succeeds" ok run update.sh --rollback --restore-db
  check "restored once" eq "$(count restores.log)" 1
  check "pre-update data" eq "$(st db/data)" d-before
  check "revision 1" eq "$(st db/rev)" 1
  check "the old image runs" eq "$(running_api):$(st ct/api.status)" sha256:v1-api:healthy
  end
fi

if begin rollback_is_idempotent_after_a_failed_rollback; then
  export STUB_BUILD_HEAD=2 STUB_BUILD_HEALTHY=0 STUB_FORCE_UNHEALTHY=1
  check "update.sh fails" fails run update.sh --no-pull
  check "it says the rollback is not healthy" contains "$T/out" "is not healthy either"
  check "the schema was reverted anyway" eq "$(st db/rev)" 1
  check "the rollback state is kept" contains "$R/deploy/.rollback-state" "db_revision=1"
  unset STUB_FORCE_UNHEALTHY
  check "--rollback --restore-db retries" ok run update.sh --rollback --restore-db
  check "the database is not restored a second time" eq "$(count restores.log)" 1
  check "it notices the schema is already right" contains "$T/out" "already at revision 1"
  check "the old image runs" eq "$(running_api):$(st ct/api.status)" sha256:v1-api:healthy
  end
fi

if begin update_refuses_when_backup_fails; then
  export STUB_PGDUMP_FAIL=1 STUB_BUILD_HEAD=2
  check "update.sh fails" fails run update.sh --no-pull
  check "it says why" contains "$T/out" "the backup failed: not updating"
  check "nothing was built" fails test -f "$STUB_STATE/build_counter"
  check "the old image still runs" eq "$(running_api):$(st db/rev)" sha256:v1-api:1
  end
fi

if begin update_refuses_while_locked; then
  mkdir -p "$R/deploy/.lock"; echo $$ >"$R/deploy/.lock/pid"
  check "update.sh fails" fails run update.sh --no-pull
  check "because of the lock" contains "$T/out" "another update, backup or restore is running"
  echo 999999 >"$R/deploy/.lock/pid"
  check "a stale lock is taken over" ok run backup.sh
  end
fi

if begin restore_restores_db_and_artifacts; then
  run backup.sh
  echo d-later >"$STUB_STATE/db/data"; echo 2 >"$STUB_STATE/db/rev"; echo a-later >"$STUB_STATE/artifacts"
  printf 'head=2\nhealthy=1\n' >"$STUB_STATE/ids/sha256:v1-api"
  check "restore.sh --yes succeeds" ok run restore.sh --yes
  check "the dump was loaded at revision 1" contains "$T/out" "database at revision 1"
  check "then the running image (head 2) migrated it" eq "$(st db/data):$(st db/rev)" d1+m2:2
  check "artifacts restored" eq "$(st artifacts)" a1
  check "the schema is dropped and the dump loaded in one transaction" \
    ok bash -c "head -n2 '$STUB_STATE/last.sql' | tr '\n' ' ' | grep -q 'BEGIN; DROP SCHEMA IF EXISTS public CASCADE;' && tail -n1 '$STUB_STATE/last.sql' | grep -qx 'COMMIT;'"
  check "the API runs again" eq "$(st ct/api.status)" healthy
  end
fi

if begin restore_refuses_checksum_mismatch; then
  run backup.sh
  dump="$(dumps | tail -n1)"
  printf 'X' | dd of="$dump" bs=1 seek=12 conv=notrunc 2>/dev/null
  echo d-later >"$STUB_STATE/db/data"
  check "restore.sh fails" fails run restore.sh --yes
  check "because of the checksum" contains "$T/out" "checksum mismatch"
  check "the database is untouched" eq "$(st db/data)" d-later
  check "the API was not stopped" lacks "$STUB_STATE/calls.log" "stop api web"
  end
fi

if begin restore_refuses_truncated_dump_even_with_matching_checksum; then
  run backup.sh
  dump="$(dumps | tail -n1)"
  head -n2 "$dump" >"$dump.t" && mv "$dump.t" "$dump"
  printf '%s  %s\n' "$(sha256sum "$dump" | cut -d' ' -f1)" "${dump##*/}" >"$dump.sha256"
  echo d-later >"$STUB_STATE/db/data"
  check "restore.sh fails" fails run restore.sh --yes --db-only
  check "because the archive is truncated" contains "$T/out" "not a complete pg_dump archive"
  check "the database is untouched" eq "$(st db/data)" d-later
  end
fi

if begin restore_refuses_truncated_tarball; then
  run backup.sh
  dump="$(dumps | tail -n1)"
  tgz="${dump/argus-db-/argus-data-}"; tgz="${tgz%.dump}.tgz"
  head -c 20 "$tgz" >"$tgz.t" && mv "$tgz.t" "$tgz"
  printf '%s  %s\n' "$(sha256sum "$tgz" | cut -d' ' -f1)" "${tgz##*/}" >"$tgz.sha256"
  check "restore.sh fails" fails run restore.sh --yes
  check "because the tarball is truncated" contains "$T/out" "not a complete gzip tarball"
  check "--db-only still works" ok run restore.sh --yes --db-only
  end
fi

if begin restore_accepts_legacy_dump_without_checksum; then
  run backup.sh
  dump="$(dumps | tail -n1)"
  rm -f "$dump.sha256"
  echo d-later >"$STUB_STATE/db/data"
  check "restore.sh succeeds" ok run restore.sh --yes --db-only
  check "with a warning" contains "$T/out" "no checksum for"
  check "data restored" eq "$(st db/data)" d1
  end
fi

if begin restore_list_shows_checksum_state; then
  run backup.sh
  check "restore.sh --list succeeds" ok run restore.sh --list
  check "checksums ok" contains "$T/out" "db:ok data:ok"
  end
fi

if begin restore_restarts_api_when_the_restore_fails; then
  run backup.sh
  dump="$(dumps | tail -n1)"
  # A dump that passes verification but whose load fails: make psql see ROLLBACK by failing
  # the second pg_restore (the SQL conversion) only.
  mkdir -p "$T/bin"
  cat >"$T/bin/docker" <<'EOF'
#!/usr/bin/env bash
case "$*" in *"pg_restore --no-owner -f -"*) cat >/dev/null; echo "pg_restore: error" >&2; exit 1 ;; esac
exec "$REAL_STUB" "$@"
EOF
  chmod +x "$T/bin/docker"
  echo d-later >"$STUB_STATE/db/data"
  REAL_STUB="$HERE/stubs/docker" PATH="$T/bin:$HERE/stubs:$PATH" \
    bash "$R/scripts/restore.sh" --yes --db-only >"$T/out" 2>&1 </dev/null
  check "restore.sh failed" eq "$?" 1
  check "the transaction was rolled back" ok grep -qx 'ROLLBACK;' "$STUB_STATE/last.sql"
  check "the database is untouched" eq "$(st db/data)" d-later
  check "the API was started again" eq "$(st ct/api.status)" healthy
  end
fi

# ---------------------------------------------------------------- CLI agents (agent runner)

# login_stub: a docker wrapper that answers the user lookup with $STUB_UID and records the
# commands run in the runner container; everything else goes to the shared stub.
login_stub() {
  mkdir -p "$T/bin"
  cat >"$T/bin/docker" <<'EOF'
#!/usr/bin/env bash
case "$*" in
  *" exec -T postgres psql "*)
    cat >"$STUB_STATE/login.sql"; printf '%s\n' "docker $*" >>"$STUB_STATE/login.calls"
    [ -n "${STUB_UID:-}" ] && printf '%s\n' "$STUB_UID"
    exit 0 ;;
  *" exec "*" runner "*) printf '%s\n' "docker $*" >>"$STUB_STATE/runner.log"; exit 0 ;;
esac
exec "$REAL_STUB" "$@"
EOF
  chmod +x "$T/bin/docker"
}
run_login() {
  REAL_STUB="$HERE/stubs/docker" PATH="$T/bin:$HERE/stubs:$PATH" \
    bash "$R/scripts/agent-login.sh" "$@" >"$T/out" 2>&1 </dev/null
}
enable_cli_agents() { printf '%s\n' COMPOSE_PROFILES=cli-agents ARGUS_CLI_AGENTS_ENABLED=true >>"$R/deploy/.env"; }

if begin agent_login_runs_the_cli_in_the_users_own_home; then
  login_stub; enable_cli_agents
  export STUB_UID=0b5c2e4a-1d3f-4a6b-8c9d-0e1f2a3b4c5d
  check "agent-login.sh succeeds" ok run_login "Ada.Lovelace@example.com" claude
  check "the email is a psql variable" contains "$STUB_STATE/login.calls" "email=Ada.Lovelace@example.com"
  check "the SQL never contains the email" lacks "$STUB_STATE/login.sql" "Ada.Lovelace"
  check "the SQL uses psql quoting" contains "$STUB_STATE/login.sql" ":'email'"
  check "the user's home is created" contains "$STUB_STATE/runner.log" "runner mkdir -p -m 0700 /home/runner/users/$STUB_UID"
  check "the CLI runs with the user's HOME" contains "$STUB_STATE/runner.log" "-e HOME=/home/runner/users/$STUB_UID runner claude auth login"
  check "no shell is involved" lacks "$STUB_STATE/runner.log" "sh -c"
  run_login "$STUB_UID" codex --status
  check "status uses the CLI's own command" contains "$STUB_STATE/runner.log" "runner codex login status"
  run_login "$STUB_UID" gemini
  check "gemini prints its sign-in link" contains "$STUB_STATE/runner.log" "-e NO_BROWSER=true runner gemini"
  unset STUB_UID
  end
fi

if begin agent_login_refuses_bad_input_and_disabled_runner; then
  login_stub
  export STUB_UID=0b5c2e4a-1d3f-4a6b-8c9d-0e1f2a3b4c5d
  check "refused while CLI agents are off" fails run_login someone@example.com claude
  check "the reason is given" contains "$T/out" "CLI agents are not enabled"
  enable_cli_agents
  check "an unknown CLI is refused" fails run_login someone@example.com bash
  check "a malformed email is refused" fails run_login "x y@example.com" claude
  check "nothing ran in the runner" fails test -s "$STUB_STATE/runner.log"
  unset STUB_UID
  check "an unknown user is refused" fails run_login nobody@example.com claude
  check "the reason is given" contains "$T/out" "no Argus user"
  end
fi

if begin build_includes_the_runner_only_with_cli_agents; then
  check "build.sh succeeds" ok run build.sh --version v2
  check "no runner image without the profile" fails test -f "$STUB_STATE/tags/argus-council_runner_v2"
  enable_cli_agents
  check "build.sh succeeds" ok run build.sh --version v3
  check "the runner image is built" test -f "$STUB_STATE/tags/argus-council_runner_v3"
  check "from the runner Dockerfile" contains "$STUB_STATE/calls.log" "backend/docker/runner.Dockerfile"
  end
fi

if begin snapshot_keeps_the_runner_image_for_rollback; then
  enable_cli_agents
  printf 'head=1\nhealthy=1\n' >"$STUB_STATE/ids/sha256:v1-runner"
  echo sha256:v1-runner >"$STUB_STATE/tags/argus-council_runner_v1"
  echo sha256:v1-runner >"$STUB_STATE/ct/runner"
  tag="$(cd "$R" && PATH="$HERE/stubs:$PATH" bash -c 'source scripts/lib.sh; snapshot_images v1' 2>"$T/out")"
  check "a rollback tag is printed" ok grep -q '^rollback-' <<<"$tag"
  check "the runner is in the snapshot" eq "$(tag_id "argus-council/runner:$tag")" sha256:v1-runner
  check "the api is in the snapshot" eq "$(tag_id "argus-council/api:$tag")" sha256:v1-api
  end
fi

if begin update_migrates_as_its_own_step_before_starting; then
  export STUB_BUILD_HEAD=2
  check "update.sh succeeds" ok run update.sh --no-pull
  check "alembic upgrade ran once" eq "$(count upgrades.log)" 1
  check "the old API was stopped first" contains "$STUB_STATE/calls.log" "stop api"
  check "the revisions are logged" contains "$T/out" "database schema migrated 1 -> 2"
  check "the database migrated" eq "$(st db/rev)" 2
  end
fi

if begin update_failed_migration_rolls_back; then
  echo d-before >"$STUB_STATE/db/data"
  export STUB_BUILD_HEAD=2 STUB_MIGRATE_FAIL=1
  check "update.sh fails" fails run update.sh --no-pull
  check "the failure is reported" contains "$T/out" "database migrations failed"
  check "it says it rolled back" contains "$T/out" "update failed and was rolled back"
  check "the database is at revision 1" eq "$(st db/rev)" 1
  check "the old image runs again" eq "$(running_api)" sha256:v1-api
  check "and it is healthy" eq "$(st ct/api.status)" healthy
  end
fi

if begin deploy_local_on_existing_deployment_updates_with_backup_and_migrations; then
  export STUB_BUILD_HEAD=2
  check "deploy.sh --local succeeds" ok run deploy.sh --local
  check "it built this checkout" contains "$STUB_STATE/calls.log" "docker build"
  check "nothing was pulled from the registry" lacks "$STUB_STATE/calls.log" "pull -q"
  check "it took the update path" contains "$T/out" "existing deployment (v1): updating"
  check "a backup was taken" eq "$(dumps | wc -l | tr -d ' ')" 1
  check "alembic upgrade ran" eq "$(count upgrades.log)" 1
  check "the database migrated" eq "$(st db/rev)" 2
  next="$(cat "$R/deploy/.built-version")"
  check "the new version is recorded" eq "$(cat "$R/deploy/.version")" "$next"
  check "the new image runs" eq "$(running_api)" "$(tag_id "argus-council/api:$next")"
  check "the code was not pulled" lacks "$T/out" "pulling the latest code"
  end
fi

if begin deploy_local_fresh_install_migrates_then_starts; then
  rm -f "$R/deploy/.version" "$STUB_STATE/ct/api" "$STUB_STATE/ct/web"
  echo 0 >"$STUB_STATE/db/rev"
  export STUB_BUILD_HEAD=3
  check "deploy.sh --local succeeds" ok run deploy.sh --local
  check "alembic upgrade ran" eq "$(count upgrades.log)" 1
  check "the database is at the new head" eq "$(st db/rev)" 3
  check "the revisions are logged" contains "$T/out" "database schema migrated base -> 3"
  next="$(cat "$R/deploy/.built-version")"
  check "the version is recorded" eq "$(cat "$R/deploy/.version")" "$next"
  check "the lock is released" fails test -e "$R/deploy/.lock"
  end
fi

if begin deploy_fresh_install_stops_when_migrations_fail; then
  rm -f "$R/deploy/.version" "$STUB_STATE/ct/api" "$STUB_STATE/ct/web"
  echo 0 >"$STUB_STATE/db/rev"
  export STUB_BUILD_HEAD=3 STUB_MIGRATE_FAIL=1
  check "deploy.sh --local fails" fails run deploy.sh --local
  check "it says nothing was started" contains "$T/out" "nothing was started"
  check "no version is recorded" fails test -f "$R/deploy/.version"
  end
fi

if begin release_update_pulls_the_published_images_instead_of_building; then
  export STUB_BUILD_HEAD=2
  check "update.sh --release succeeds" ok run update.sh --release v0.1.4
  check "the api was pulled from the registry" contains "$STUB_STATE/calls.log" "pull -q ghcr.io/lordprime/argus-council/api:0.1.4"
  check "the web image was pulled" contains "$STUB_STATE/calls.log" "pull -q ghcr.io/lordprime/argus-council/web:0.1.4"
  check "nothing was built" lacks "$STUB_STATE/calls.log" "docker build"
  check "the code was not pulled" lacks "$T/out" "pulling the latest code"
  check "the release version is recorded" eq "$(cat "$R/deploy/.version")" 0.1.4
  check "the pulled image runs" eq "$(running_api)" "$(tag_id ghcr.io/lordprime/argus-council/api:0.1.4)"
  check "under the local name" eq "$(tag_id argus-council/api:0.1.4)" "$(running_api)"
  check "the database migrated" eq "$(st db/rev)" 2
  check "a rollback target was kept" ok test -n "$(stateval_in_test version)"
  check "--rollback returns to v1" ok run update.sh --rollback
  check "the old image runs again" eq "$(running_api)" sha256:v1-api
  end
fi

if begin release_latest_records_the_version_it_carries; then
  export STUB_PULL_VERSION=0.1.5 ARGUS_RELEASE_REPO=registry.example/acme/argus
  check "update.sh --release latest succeeds" ok run update.sh --release latest
  check "it pulled from ARGUS_RELEASE_REPO" contains "$STUB_STATE/calls.log" "pull -q registry.example/acme/argus/api:latest"
  check "the label's version is recorded, not latest" eq "$(cat "$R/deploy/.version")" 0.1.5
  end
fi

if begin release_pull_failure_changes_nothing; then
  export STUB_PULL_FAIL=1
  check "update.sh --release fails" fails run update.sh --release 9.9.9
  check "with a clear error" contains "$T/out" "pulling ghcr.io/lordprime/argus-council/api:9.9.9 failed 3 times"
  check "the old image still runs" eq "$(running_api)" sha256:v1-api
  check "the version is unchanged" eq "$(cat "$R/deploy/.version")" v1
  end
fi

if begin deploy_fresh_install_from_a_release; then
  rm -f "$R/deploy/.version" "$STUB_STATE/ct/api" "$STUB_STATE/ct/web"
  echo 0 >"$STUB_STATE/db/rev"
  export STUB_BUILD_HEAD=3
  check "deploy.sh --release succeeds" ok run deploy.sh --release 0.1.4
  check "nothing was built" lacks "$STUB_STATE/calls.log" "docker build"
  check "the database is at the release's head" eq "$(st db/rev)" 3
  check "the release version is recorded" eq "$(cat "$R/deploy/.version")" 0.1.4
  check "--release with --no-build is refused" fails run deploy.sh --release 0.1.4 --no-build
  end
fi

if begin deploy_defaults_to_the_published_release; then
  export STUB_BUILD_HEAD=2 STUB_PULL_VERSION=0.1.5
  check "deploy.sh succeeds" ok run deploy.sh
  check "it says it deploys the release" contains "$T/out" "deploying the published release latest"
  check "latest was pulled from the registry" contains "$STUB_STATE/calls.log" "pull -q ghcr.io/lordprime/argus-council/api:latest"
  check "nothing was built" lacks "$STUB_STATE/calls.log" "docker build"
  check "the release's version is recorded" eq "$(cat "$R/deploy/.version")" 0.1.5
  end
fi

if begin deploy_default_follows_argus_version_in_env; then
  export STUB_BUILD_HEAD=2
  echo ARGUS_VERSION=0.1.4 >>"$R/deploy/.env"
  check "deploy.sh succeeds" ok run deploy.sh
  check "the pinned release was pulled" contains "$STUB_STATE/calls.log" "pull -q ghcr.io/lordprime/argus-council/api:0.1.4"
  check "the pinned version is recorded" eq "$(cat "$R/deploy/.version")" 0.1.4
  end
fi

# ---------------------------------------------------------------- live browser (browser profile)

if begin build_includes_the_browser_only_with_the_browser_profile; then
  check "build.sh succeeds" ok run build.sh --version v2
  check "no browser image without the profile" fails test -f "$STUB_STATE/tags/argus-council_browser_v2"
  printf '%s\n' COMPOSE_PROFILES=cli-agents,browser >>"$R/deploy/.env"
  check "build.sh succeeds" ok run build.sh --version v3
  check "the browser image is built" test -f "$STUB_STATE/tags/argus-council_browser_v3"
  check "from the browser Dockerfile" contains "$STUB_STATE/calls.log" "backend/docker/browser.Dockerfile"
  check "with the runner too (both profiles)" test -f "$STUB_STATE/tags/argus-council_runner_v3"
  check "build.sh browser builds only it" ok run build.sh --version v4 browser
  check "the browser image is tagged v4" test -f "$STUB_STATE/tags/argus-council_browser_v4"
  check "and nothing else" fails test -f "$STUB_STATE/tags/argus-council_api_v4"
  end
fi

if begin deploy_local_builds_the_browser_with_the_profile; then
  export STUB_BUILD_HEAD=2 COMPOSE_PROFILES=browser
  check "deploy.sh --local succeeds" ok run deploy.sh --local
  next="$(cat "$R/deploy/.built-version")"
  check "the browser image is built" test -f "$STUB_STATE/tags/argus-council_browser_$next"
  check "from the browser Dockerfile" contains "$STUB_STATE/calls.log" "-f $R/backend/docker/browser.Dockerfile"
  check "in the backend context" contains "$STUB_STATE/calls.log" "argus-council/browser:latest $R/backend"
  check "nothing was pulled from the registry" lacks "$STUB_STATE/calls.log" "pull -q"
  end
fi

if begin deploy_release_pulls_the_browser_with_the_profile; then
  export STUB_BUILD_HEAD=2 COMPOSE_PROFILES=browser
  echo ARGUS_VERSION=0.1.4 >>"$R/deploy/.env"
  check "deploy.sh succeeds" ok run deploy.sh
  check "the browser image was pulled" contains "$STUB_STATE/calls.log" "pull -q ghcr.io/lordprime/argus-council/browser:0.1.4"
  check "under the local name" eq "$(tag_id argus-council/browser:0.1.4)" "$(tag_id ghcr.io/lordprime/argus-council/browser:0.1.4)"
  check "nothing was built" lacks "$STUB_STATE/calls.log" "docker build"
  end
fi

if begin release_without_the_profile_pulls_no_browser; then
  export STUB_BUILD_HEAD=2
  check "update.sh --release succeeds" ok run update.sh --release 0.1.4
  check "the api was pulled" contains "$STUB_STATE/calls.log" "pull -q ghcr.io/lordprime/argus-council/api:0.1.4"
  check "no browser image was pulled" lacks "$STUB_STATE/calls.log" "pull -q ghcr.io/lordprime/argus-council/browser"
  end
fi

if begin snapshot_keeps_the_browser_image_for_rollback; then
  printf '%s\n' COMPOSE_PROFILES=browser >>"$R/deploy/.env"
  printf 'head=1\nhealthy=1\n' >"$STUB_STATE/ids/sha256:v1-browser"
  echo sha256:v1-browser >"$STUB_STATE/tags/argus-council_browser_v1"
  echo sha256:v1-browser >"$STUB_STATE/ct/browser"
  tag="$(cd "$R" && PATH="$HERE/stubs:$PATH" bash -c 'source scripts/lib.sh; snapshot_images v1' 2>"$T/out")"
  check "a rollback tag is printed" ok grep -q '^rollback-' <<<"$tag"
  check "the browser is in the snapshot" eq "$(tag_id "argus-council/browser:$tag")" sha256:v1-browser
  check "the api is in the snapshot" eq "$(tag_id "argus-council/api:$tag")" sha256:v1-api
  end
fi

if begin snapshot_without_a_browser_image_still_keeps_the_rest; then
  printf '%s\n' COMPOSE_PROFILES=browser >>"$R/deploy/.env"
  tag="$(cd "$R" && PATH="$HERE/stubs:$PATH" bash -c 'source scripts/lib.sh; snapshot_images v1' 2>"$T/out")"
  check "a rollback tag is printed" ok grep -q '^rollback-' <<<"$tag"
  check "the api is in the snapshot" eq "$(tag_id "argus-council/api:$tag")" sha256:v1-api
  check "it warns about the browser" contains "$T/out" "no browser image to keep for a rollback"
  end
fi

if begin deploy_generates_the_browser_token; then
  export STUB_BUILD_HEAD=2
  check "deploy.sh succeeds" ok run deploy.sh --release 0.1.4
  token="$(grep -E '^ARGUS_BROWSER_TOKEN=' "$R/deploy/.env" | tail -n1 | cut -d= -f2-)"
  check "a browser token was generated" eq "${#token}" 64
  end
fi

if begin deploy_refuses_conflicting_options; then
  check "--local with --release is refused" fails run deploy.sh --local --release 0.1.4
  check "with a clear error" contains "$T/out" "pick one"
  check "--local with --no-build is refused" fails run deploy.sh --local --no-build
  check "--ca without --local is refused" fails run deploy.sh --ca /dev/null
  check "with a clear error" contains "$T/out" "--ca only applies to --local builds"
  check "nothing changed" eq "$(cat "$R/deploy/.version")" v1
  end
fi

# ---------------------------------------------------------------- feature switches (--with/--without)

env_of() { grep -E "^$1=" "$R/deploy/.env" | tail -n1 | cut -d= -f2-; } # a value in deploy/.env
env_lines() { grep -cE "^$1=" "$R/deploy/.env"; }
in_lib() { (cd "$R" && PATH="$HERE/stubs:$PATH" bash -c "source scripts/lib.sh; $1"); }
# features_running: the browser, egress and runner containers exist, with their settings filled.
features_running() {
  printf '%s\n' COMPOSE_PROFILES=custom,browser,cli-agents ARGUS_BROWSER_URL=unix:/run/argus-browser/browser.sock \
    ARGUS_BROWSER_TOKEN=browser-token ARGUS_CLI_AGENTS_ENABLED=true ARGUS_RUNNER_TOKEN=runner-token >>"$R/deploy/.env"
  local svc
  for svc in browser egress runner; do echo "sha256:v1-$svc" >"$STUB_STATE/ct/$svc"; done
}

if begin deploy_with_installs_features_and_fills_their_settings; then
  export STUB_BUILD_HEAD=2
  echo COMPOSE_PROFILES=custom >>"$R/deploy/.env"
  check "deploy.sh --with succeeds" ok run deploy.sh --release 0.1.4 --with browser --with cli-agents,browser
  check "the profiles are added after the others, once each" eq "$(env_of COMPOSE_PROFILES)" custom,browser,cli-agents
  check "one COMPOSE_PROFILES line" eq "$(env_lines COMPOSE_PROFILES)" 1
  check "the browser URL is filled" eq "$(env_of ARGUS_BROWSER_URL)" unix:/run/argus-browser/browser.sock
  token="$(env_of ARGUS_BROWSER_TOKEN)"; check "a browser token" eq "${#token}" 64
  check "CLI agents are enabled" eq "$(env_of ARGUS_CLI_AGENTS_ENABLED)" true
  token="$(env_of ARGUS_RUNNER_TOKEN)"; check "a runner token" eq "${#token}" 64
  check "the browser image was pulled" contains "$STUB_STATE/calls.log" "pull -q ghcr.io/lordprime/argus-council/browser:0.1.4"
  check "the runner image was pulled" contains "$STUB_STATE/calls.log" "pull -q ghcr.io/lordprime/argus-council/runner:0.1.4"
  check "nothing was removed" lacks "$STUB_STATE/calls.log" "rm -s -f"
  check "the change is logged" contains "$T/out" "COMPOSE_PROFILES=custom,browser,cli-agents (was custom)"
  check "deploy/.env stays private" eq "$(stat -c %a "$R/deploy/.env")" 600
  end
fi

if begin deploy_without_removes_features_and_their_containers; then
  export STUB_BUILD_HEAD=2
  features_running
  check "deploy.sh --without browser succeeds" ok run deploy.sh --release 0.1.4 --without browser
  check "browser is dropped, the rest kept in order" eq "$(env_of COMPOSE_PROFILES)" custom,cli-agents
  check "the browser URL is cleared" eq "$(env_of ARGUS_BROWSER_URL)" ""
  check "its token is kept" eq "$(env_of ARGUS_BROWSER_TOKEN)" browser-token
  check "browser and egress were removed together" contains "$STUB_STATE/calls.log" "--profile browser rm -s -f browser egress"
  check "the browser container is gone" fails test -e "$STUB_STATE/ct/browser"
  check "the egress container is gone" fails test -e "$STUB_STATE/ct/egress"
  check "the runner still runs" test -e "$STUB_STATE/ct/runner"
  check "CLI agents stay enabled" eq "$(env_of ARGUS_CLI_AGENTS_ENABLED)" true
  check "the update itself went through" eq "$(cat "$R/deploy/.version")" 0.1.4
  check "deploy.sh --without cli-agents succeeds" ok run deploy.sh --release 0.1.4 --without cli-agents
  check "only the other profile is left" eq "$(env_of COMPOSE_PROFILES)" custom
  check "CLI agents are disabled" eq "$(env_of ARGUS_CLI_AGENTS_ENABLED)" false
  check "the runner token (and sign-ins) are kept" eq "$(env_of ARGUS_RUNNER_TOKEN)" runner-token
  check "the runner was removed" contains "$STUB_STATE/calls.log" "--profile cli-agents rm -s -f runner"
  check "its container is gone" fails test -e "$STUB_STATE/ct/runner"
  check "no volume was removed" lacks "$STUB_STATE/calls.log" "volume rm"
  check "nor with rm -v" lacks "$STUB_STATE/calls.log" "rm -s -f -v"
  check "browser and egress were removed only once" eq "$(grep -c 'rm -s -f browser' "$STUB_STATE/calls.log")" 1
  end
fi

if begin deploy_fresh_install_with_features; then
  rm -f "$R/deploy/.version" "$R/deploy/.env" "$STUB_STATE/ct/api" "$STUB_STATE/ct/web"
  cp "$REPO/deploy/.env.example" "$R/deploy/"
  echo 0 >"$STUB_STATE/db/rev"
  export STUB_BUILD_HEAD=3
  check "deploy.sh --with succeeds on a fresh host" ok run deploy.sh --release 0.1.4 --with cli-agents
  check "the profile is set" eq "$(env_of COMPOSE_PROFILES)" cli-agents
  check "CLI agents are enabled" eq "$(env_of ARGUS_CLI_AGENTS_ENABLED)" true
  check "the browser stays off" eq "$(env_of ARGUS_BROWSER_URL)" ""
  check "one line per setting" eq "$(env_lines ARGUS_CLI_AGENTS_ENABLED):$(env_lines ARGUS_RUNNER_TOKEN)" 1:1
  check "the version is recorded" eq "$(cat "$R/deploy/.version")" 0.1.4
  end
fi

if begin deploy_refuses_bad_feature_options; then
  cp "$R/deploy/.env" "$T/env-before"
  check "an unknown feature is refused" fails run deploy.sh --with browser,chrome
  check "with a clear error" contains "$T/out" "unknown feature: chrome"
  check "a missing list is refused" fails run deploy.sh --with
  check "a feature in both lists is refused" fails run deploy.sh --with browser --without browser,cli-agents
  check "with a clear error" contains "$T/out" "browser is in both --with and --without"
  export COMPOSE_PROFILES=cli-agents
  check "COMPOSE_PROFILES in the environment is refused with --with" fails run deploy.sh --with browser
  check "with a clear error" contains "$T/out" "COMPOSE_PROFILES is set in the environment ('cli-agents')"
  check "and with --without" fails run deploy.sh --without cli-agents
  unset COMPOSE_PROFILES
  check "deploy/.env is untouched" ok cmp -s "$T/env-before" "$R/deploy/.env"
  check "docker was never called" fails test -e "$STUB_STATE/calls.log"
  check "nothing changed" eq "$(cat "$R/deploy/.version")" v1
  end
fi

if begin sync_feature_env_is_idempotent_and_keeps_tokens; then
  printf '%s\n' COMPOSE_PROFILES=browser,cli-agents ARGUS_BROWSER_TOKEN=keep-me ARGUS_CLI_AGENTS_ENABLED=false \
    ARGUS_BROWSER_URL= >>"$R/deploy/.env"
  in_lib sync_feature_env >"$T/out" 2>&1
  check "the browser URL is filled" eq "$(env_of ARGUS_BROWSER_URL)" unix:/run/argus-browser/browser.sock
  check "one ARGUS_BROWSER_URL line" eq "$(env_lines ARGUS_BROWSER_URL)" 1
  check "the existing browser token is kept" eq "$(env_of ARGUS_BROWSER_TOKEN)" keep-me
  check "CLI agents flipped to true" eq "$(env_of ARGUS_CLI_AGENTS_ENABLED)" true
  token="$(env_of ARGUS_RUNNER_TOKEN)"; check "a runner token was appended" eq "${#token}" 64
  check "each change is logged" contains "$T/out" "setting ARGUS_CLI_AGENTS_ENABLED=true"
  cp "$R/deploy/.env" "$T/env-once"
  in_lib sync_feature_env >"$T/out" 2>&1
  check "a second run changes nothing" ok cmp -s "$T/env-once" "$R/deploy/.env"
  check "and logs nothing" eq "$(wc -c <"$T/out" | tr -d ' ')" 0
  sed -i 's/^COMPOSE_PROFILES=.*/COMPOSE_PROFILES=/' "$R/deploy/.env"
  sed -i '/^ARGUS_RUNNER_TOKEN=/d' "$R/deploy/.env"
  in_lib sync_feature_env >"$T/out" 2>&1
  check "off: the browser URL is cleared" eq "$(env_of ARGUS_BROWSER_URL)" ""
  check "off: CLI agents disabled" eq "$(env_of ARGUS_CLI_AGENTS_ENABLED)" false
  check "off: the browser token is untouched" eq "$(env_of ARGUS_BROWSER_TOKEN)" keep-me
  check "off: no runner token is generated" eq "$(env_lines ARGUS_RUNNER_TOKEN)" 0
  in_lib 'set_envval ODD "a|b&c\\d/e:f=g"; set_envval NEW x'
  check "set_envval keeps / | & \\ : = as they are" eq "$(env_of ODD)" 'a|b&c\d/e:f=g'
  check "set_envval appends a missing key" eq "$(env_of NEW)" x
  check "set_envval leaves other lines alone" eq "$(env_of ARGUS_SECRET_KEY)" x
  check "and no temp file behind" eq "$(find "$R/deploy" -name '.env.*' | wc -l | tr -d ' ')" 0
  end
fi

if begin update_honours_hand_edited_profiles; then
  export STUB_BUILD_HEAD=2
  echo COMPOSE_PROFILES=browser >>"$R/deploy/.env"
  check "update.sh succeeds" ok run update.sh --no-pull
  check "the browser URL is filled" eq "$(env_of ARGUS_BROWSER_URL)" unix:/run/argus-browser/browser.sock
  token="$(env_of ARGUS_BROWSER_TOKEN)"; check "a browser token was generated" eq "${#token}" 64
  check "the browser image was built" test -f "$STUB_STATE/tags/argus-council_browser_$(cat "$R/deploy/.built-version")"
  check "no runner token for CLI agents that are off" eq "$(env_lines ARGUS_RUNNER_TOKEN)" 0
  check "nothing to remove: no rm" lacks "$STUB_STATE/calls.log" "rm -s -f"
  for svc in browser egress; do echo "sha256:v1-$svc" >"$STUB_STATE/ct/$svc"; done
  sed -i 's/^COMPOSE_PROFILES=.*/COMPOSE_PROFILES=/' "$R/deploy/.env"
  check "update.sh succeeds again" ok run update.sh --no-pull
  check "the browser URL is cleared" eq "$(env_of ARGUS_BROWSER_URL)" ""
  check "the token is kept" eq "$(env_of ARGUS_BROWSER_TOKEN)" "$token"
  check "browser and egress were removed" contains "$STUB_STATE/calls.log" "rm -s -f browser egress"
  check "the browser container is gone" fails test -e "$STUB_STATE/ct/browser"
  check "the egress container is gone" fails test -e "$STUB_STATE/ct/egress"
  end
fi

if begin failed_update_keeps_the_containers_of_a_removed_feature; then
  export STUB_BUILD_HEAD=2 STUB_BUILD_HEALTHY=0
  features_running
  sed -i 's/^COMPOSE_PROFILES=.*/COMPOSE_PROFILES=custom/' "$R/deploy/.env"
  check "update.sh fails and rolls back" fails run update.sh --no-pull
  check "nothing was removed" lacks "$STUB_STATE/calls.log" "rm -s -f"
  check "the browser container is still there" test -e "$STUB_STATE/ct/browser"
  end
fi

# ---------------------------------------------------------------- the Lab (lab profile)

# rendered FILE ARGS...: what Compose makes of a compose file (`config` needs no daemon). Without the
# image tags, which the weekly dependency updates move.
rendered() {
  local f="$1"; shift
  (cd "$(dirname "$f")" && env -u COMPOSE_PROFILES docker compose -f "$f" --env-file "$T/render.env" "$@") \
    | sed -E 's/^( *image: .*):[^:]*$/\1/'
}
render_setup() {
  printf '%s\n' POSTGRES_PASSWORD=p REDIS_PASSWORD=r ARGUS_SECRET_KEY=s ARGUS_SANDBOX_TOKEN=t >"$T/render.env"
  mkdir -p "$T/before" && cp "$HERE/fixtures/compose-without-lab.yml" "$T/before/docker-compose.yml"
}
if docker compose version >/dev/null 2>&1; then
  if begin compose_without_the_lab_profile_is_what_it_was; then
    # fixtures/compose-without-lab.yml is deploy/docker-compose.yml of 1.0.0. A later change that is
    # meant for every install goes into the fixture too; one made for the Lab must not show here.
    render_setup
    rendered "$T/before/docker-compose.yml" config >"$T/before.yml" 2>"$T/out"
    rendered "$R/deploy/docker-compose.yml" config >"$T/after.yml" 2>>"$T/out"
    check "Compose rendered it" test -s "$T/before.yml"
    check "byte for byte the same" ok diff "$T/before.yml" "$T/after.yml"
    check "also with the other features on" ok diff \
      <(rendered "$T/before/docker-compose.yml" --profile browser --profile cli-agents config) \
      <(rendered "$R/deploy/docker-compose.yml" --profile browser --profile cli-agents config)
    # Nor does the example .env change it: a fresh install starts from that file.
    grep -vE '^(ARGUS_SECRET_KEY|POSTGRES_PASSWORD|REDIS_PASSWORD|ARGUS_SANDBOX_TOKEN)=' "$REPO/deploy/.env.example" >>"$T/render.env"
    rendered "$R/deploy/docker-compose.yml" config >"$T/after.yml" 2>>"$T/out"
    check "no trace of the Lab with the example .env" lacks "$T/after.yml" LAB
    check "nor of its worker" lacks "$T/after.yml" lab-worker
    end
  fi

  if begin compose_lab_profile_adds_one_hardened_worker; then
    render_setup
    rendered "$R/deploy/docker-compose.yml" config --services | sort >"$T/without"
    rendered "$R/deploy/docker-compose.yml" --profile lab config --services | sort >"$T/with"
    check "one service more" eq "$(comm -13 "$T/without" "$T/with")" lab-worker
    printf 'ARGUS_LAB_ENABLED=true\n' >"$R/deploy/lab.env"
    rendered "$R/deploy/docker-compose.yml" --profile lab config --format json >"$T/lab.json" 2>"$T/out"
    q() { python3 -c 'import json,sys; s = json.load(open(sys.argv[1]))["services"]; w, a = s["lab-worker"], s["api"]; print(eval(sys.argv[2]))' "$T/lab.json" "$1"; }
    check "it runs the worker" eq "$(q 'w["command"]')" "['argus-lab', 'worker']"
    check "2 CPUs and 2 GB" eq "$(q 'w["deploy"]["resources"]["limits"]["cpus"], int(w["deploy"]["resources"]["limits"]["memory"])')" "(2, 2147483648)"
    check "no published port" eq "$(q '"ports" in w or "expose" in w')" False
    check "hardened like the API" eq \
      "$(q 'all(w[k] == a[k] for k in ("restart", "init", "security_opt", "cap_drop", "logging", "read_only"))')" True
    check "no capability added, its own user kept" eq "$(q '"cap_add" in w or "user" in w or "privileged" in w')" False
    check "one trial at a time" eq "$(q 'w["environment"]["ARGUS_LAB_CONCURRENCY"]')" 1
    check "the API migrates, not the worker" eq "$(q 'w["environment"]["ARGUS_RUN_MIGRATIONS"]')" false
    check "it waits for the database, the sandbox and the migrated API" eq \
      "$(q 'sorted(k for k, v in w["depends_on"].items() if v["condition"] == "service_healthy")')" "['api', 'postgres', 'redis', 'sandbox']"
    check "it reaches the sandbox and the data" eq "$(q 'sorted(v["target"] for v in w["volumes"])')" "['/data', '/run/argus-sandbox']"
    check "it has a health check of its own" contains "$T/lab.json" argus.research.alive
    check "it has time to hand a trial back" eq "$(q 'w["stop_grace_period"]')" 45s
    check "it holds no admin password" eq "$(q 'w["environment"]["ARGUS_BOOTSTRAP_ADMIN_PASSWORD"] == ""')" True
    check "lab.env switches the API on" eq "$(q 'a["environment"]["ARGUS_LAB_ENABLED"]')" true
    end
  fi
else
  echo "  skipped: the rendered compose file (needs docker compose)"
fi

if begin old_compose_is_refused_with_a_reason; then
  # It cannot read the optional env_file, and says so only as "must be a string".
  export STUB_COMPOSE_VERSION=v2.23.3
  check "backup.sh fails" fails run backup.sh
  check "with a clear error" contains "$T/out" "Docker Compose 2.23 is too old"
  for v in v2.24.0 5.8.1 v2.40.3-desktop.1; do
    export STUB_COMPOSE_VERSION="$v"
    check "$v is fine" ok run backup.sh
  done
  unset STUB_COMPOSE_VERSION
  end
fi

if begin release_pins_every_image_of_the_compose_file; then
  n="$(grep -c 'ARGUS_IMAGE_REPO:-ghcr' "$R/deploy/docker-compose.yml")"
  : >"$T/out"
  check "release.yml expects $n images" eq "$(grep -cE -- "-eq $n \]" "$REPO/.github/workflows/release.yml")" 2
  end
fi

if begin deploy_with_lab_installs_it; then
  export STUB_BUILD_HEAD=2
  check "deploy.sh --with lab succeeds" ok run deploy.sh --release 0.1.4 --with lab
  check "the profile is set" eq "$(env_of COMPOSE_PROFILES)" lab
  check "lab.env turns it on" contains "$R/deploy/lab.env" ARGUS_LAB_ENABLED=true
  check "and names the image that runs" contains "$R/deploy/lab.env" \
    "ARGUS_IMAGE_DIGEST=$(tag_id argus-council/api:0.1.4)"
  check "lab.env is private" eq "$(stat -c %a "$R/deploy/lab.env")" 600
  check "it is no change to the checkout" eq "$(git -C "$R" status --porcelain)" ""
  check "no image of its own is pulled" eq "$(grep -c 'pull -q' "$STUB_STATE/calls.log")" 2
  check "the migrations ran as a step before the start" ok bash -c \
    "grep -nE 'alembic upgrade head|compose .* up -d --no-build --remove-orphans' '$STUB_STATE/calls.log' | head -n1 | grep -q alembic"
  check "nothing was removed" lacks "$STUB_STATE/calls.log" "rm -s -f"
  cp "$R/deploy/lab.env" "$T/lab-once"
  check "the same again" ok run deploy.sh --no-build --with lab
  check "changes nothing" ok cmp -s "$T/lab-once" "$R/deploy/lab.env"
  end
fi

if begin deploy_with_lab_on_a_fresh_host; then
  rm -f "$R/deploy/.version" "$R/deploy/.env" "$STUB_STATE/ct/api" "$STUB_STATE/ct/web"
  cp "$REPO/deploy/.env.example" "$R/deploy/"
  echo 0 >"$STUB_STATE/db/rev"
  export STUB_BUILD_HEAD=3
  check "deploy.sh --with lab succeeds" ok run deploy.sh --release 0.1.4 --with lab
  check "lab.env turns it on" contains "$R/deploy/lab.env" ARGUS_LAB_ENABLED=true
  check "and names the image" contains "$R/deploy/lab.env" "ARGUS_IMAGE_DIGEST=sha256:"
  check "the other features stay off" eq "$(env_of ARGUS_BROWSER_URL):$(env_of ARGUS_CLI_AGENTS_ENABLED)" :false
  end
fi

if begin deploy_without_lab_removes_it_and_keeps_its_data; then
  export STUB_BUILD_HEAD=2
  printf '%s\n' COMPOSE_PROFILES=custom,lab >>"$R/deploy/.env"
  printf 'ARGUS_LAB_ENABLED=true\n' >"$R/deploy/lab.env"
  echo sha256:v1-api >"$STUB_STATE/ct/lab-worker"
  check "deploy.sh --without lab succeeds" ok run deploy.sh --release 0.1.4 --without lab
  check "the other profile stays" eq "$(env_of COMPOSE_PROFILES)" custom
  check "lab.env is gone, so the API is off too" fails test -e "$R/deploy/lab.env"
  check "the worker was stopped before the migrations" ok bash -c \
    "grep -nE 'stop lab-worker|alembic upgrade head' '$STUB_STATE/calls.log' | head -n1 | grep -q lab-worker"
  check "its container was removed" contains "$STUB_STATE/calls.log" "--profile lab rm -s -f lab-worker"
  check "no volume was" lacks "$STUB_STATE/calls.log" "volume rm"
  end
fi

if begin plain_deploy_knows_nothing_of_the_lab; then
  export STUB_BUILD_HEAD=2
  check "deploy.sh succeeds" ok run deploy.sh --release 0.1.4
  check "no lab.env" fails test -e "$R/deploy/lab.env"
  check "no check runs" lacks "$STUB_STATE/calls.log" argus-lab
  check "the worker is neither started nor stopped" lacks "$STUB_STATE/calls.log" "stop lab-worker"
  end
fi

if begin smoke_runs_the_lab_checks_where_the_lab_is_installed; then
  export STUB_BUILD_HEAD=2
  printf '#!/bin/sh\necho "smoke: OK"\n' >"$R/scripts/smoke.sh"; chmod +x "$R/scripts/smoke.sh"
  check "without the Lab: the smoke test alone" ok run deploy.sh --release 0.1.4 --smoke
  check "no check runs" lacks "$STUB_STATE/calls.log" argus-lab
  check "with the Lab it passes" ok run deploy.sh --release 0.1.4 --with lab --smoke
  check "after the smoke test" contains "$T/out" "smoke: OK"
  check "C1, C3 and C12 ran in the worker" contains "$STUB_STATE/calls.log" "exec -T lab-worker argus-lab check --ids C1 C3 C12"
  check "their results are shown" contains "$T/out" "C12 pass"
  export STUB_LAB_CHECK=fail
  check "a failed check fails the deployment" fails run deploy.sh --release 0.1.4 --smoke
  check "and is named" contains "$T/out" "did not pass: C1 C3 C12"
  export STUB_LAB_CHECK="not run"
  check "so does one that did not run" fails run deploy.sh --release 0.1.4 --smoke
  unset STUB_LAB_CHECK
  export STUB_LAB_CHECK_2="not run"
  check "or one that passed for one study only" fails run deploy.sh --release 0.1.4 --smoke
  check "and only that one is named" contains "$T/out" "did not pass: C12"
  unset STUB_LAB_CHECK_2
  end
fi

if begin update_and_restore_stop_the_worker_first; then
  export STUB_BUILD_HEAD=2
  echo COMPOSE_PROFILES=lab >>"$R/deploy/.env"
  echo sha256:v1-api >"$STUB_STATE/ct/lab-worker"
  check "update.sh succeeds" ok run update.sh --no-pull
  check "a hand-edited profile fills lab.env" contains "$R/deploy/lab.env" ARGUS_LAB_ENABLED=true
  check "the worker stopped before the API and the migrations" eq \
    "$(grep -oE 'stop lab-worker|stop api|alembic upgrade head' "$STUB_STATE/calls.log" | tr '\n' ,)" \
    "stop lab-worker,stop api,alembic upgrade head,"
  : >"$STUB_STATE/calls.log"
  run backup.sh
  check "restore.sh succeeds" ok run restore.sh --yes
  check "the worker stopped before the database was replaced" ok bash -c \
    "grep -nE 'stop lab-worker|pg_restore --no-owner' '$STUB_STATE/calls.log' | head -n1 | grep -q lab-worker"
  check "and started again" contains "$STUB_STATE/calls.log" "up -d --no-build api web lab-worker"
  end
fi

if begin rollback_names_the_image_it_goes_back_to; then
  export STUB_BUILD_HEAD=2 STUB_BUILD_HEALTHY=0
  echo COMPOSE_PROFILES=lab >>"$R/deploy/.env"
  check "update.sh fails and rolls back" fails run update.sh --no-pull
  check "lab.env names the old image" contains "$R/deploy/lab.env" ARGUS_IMAGE_DIGEST=sha256:v1-api
  end
fi

if begin build_tells_the_api_image_its_commit; then
  sha="$(git -C "$R" rev-parse HEAD)"
  check "build.sh succeeds" ok run build.sh --version v2
  check "the API image gets the commit" contains "$STUB_STATE/calls.log" "--build-arg ARGUS_COMMIT=$sha -t argus-council/api:v2"
  check "no other image does" eq "$(grep -c 'build-arg' "$STUB_STATE/calls.log")" 1
  echo "# edit" >>"$R/scripts/smoke.sh"
  check "build.sh succeeds" ok run build.sh --version v3
  check "changed files are never passed off as the commit" contains "$STUB_STATE/calls.log" "ARGUS_COMMIT=$sha-dirty"
  end
fi

# ---------------------------------------------------------------- PostgreSQL major versions

retired() { find "$STUB_STATE/retired" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | sort; }

if begin update_moves_postgres_17_data_to_19_by_dump_and_restore; then
  export STUB_PG_IMAGE_MAJOR=19 STUB_BUILD_HEAD=2
  check "update.sh succeeds" ok run update.sh --no-pull
  check "the database is on PostgreSQL 19" eq "$(st db/pgmajor)" 19
  check "in the 18+ layout" eq "$(st db/layout)" versioned
  check "the data came across, then migrated" eq "$(st db/data)" d1+m2
  check "the schema migrated" eq "$(st db/rev)" 2
  check "one old cluster was kept" eq "$(retired | wc -l | tr -d ' ')" 1
  old="$(retired | head -n1)"
  check "it is the PostgreSQL 17 cluster ($old)" eq "$(cat "$old/pgmajor")" 17
  check "with its data as it was" eq "$(cat "$old/data")" d1
  check "it is named for its version" contains <(echo "$old") "/pg17-retired-"
  check "the dump came from a temporary 17 server on the old mount, without a network" \
    contains "$STUB_STATE/calls.log" "--name argus-postgres17-upgrade --network none --user 70:70 -v argus_pgdata:/var/lib/postgresql/data postgres:17-alpine"
  check "the temporary server is gone" eq "$(find "$STUB_STATE/tmp" -type f 2>/dev/null | wc -l | tr -d ' ')" 0
  check "the upgrade record is cleared" fails test -e "$STUB_STATE/pg_pending"
  check "the pre-update and upgrade dumps are both kept" eq "$(dumps | wc -l | tr -d ' ')" 2
  check "both have checksums" eq "$(find "$R/backups" -name 'argus-db-*.dump.sha256' | wc -l | tr -d ' ')" 2
  check "it says what it is doing" contains "$T/out" "the database is on PostgreSQL 17 and the image runs 19"
  check "it says where the old data is" contains "$T/out" "kept the PostgreSQL 17 data in the pgdata volume as pg17-retired-"
  check "it reports the result" contains "$T/out" "the database is on PostgreSQL 19"
  check "the new API runs" eq "$(st ct/api.status)" healthy
  check "the lock is released" fails test -e "$R/deploy/.lock"
  end
fi

if begin update_on_the_same_postgres_version_touches_nothing; then
  export STUB_BUILD_HEAD=2
  check "update.sh succeeds" ok run update.sh --no-pull
  check "no temporary server was started" lacks "$STUB_STATE/calls.log" "argus-postgres17-upgrade"
  check "nothing was retired" eq "$(retired | wc -l | tr -d ' ')" 0
  check "the cluster is still the 17 one" eq "$(st db/pgmajor)/$(st db/layout)" 17/root
  check "only the pre-update dump" eq "$(dumps | wc -l | tr -d ' ')" 1
  check "no upgrade is mentioned" lacks "$T/out" "moving it over"
  end
fi

if begin update_recovers_after_postgres_19_refused_the_old_data; then
  # An update made with the 0.1.5 scripts pulled the new compose file and then ran the old script
  # (bash keeps reading the file it started), which knows nothing of the upgrade: postgres 19
  # refused the 17 data, so the database is down and the API crash-loops.
  rm -f "$STUB_STATE/postgres_up"
  echo crashed >"$STUB_STATE/ct/api.status"
  export STUB_PG_IMAGE_MAJOR=19 STUB_BUILD_HEAD=2
  check "update.sh succeeds" ok run update.sh --no-pull
  check "there was no running database to back up first" contains "$T/out" "no running database: skipping backup"
  check "the upgrade made its own dump" eq "$(dumps | wc -l | tr -d ' ')" 1
  check "the database is on PostgreSQL 19" eq "$(st db/pgmajor)" 19
  check "with the data, migrated" eq "$(st db/data)" d1+m2
  check "the new API runs" eq "$(st ct/api.status)" healthy
  end
fi

if begin update_without_backup_still_dumps_for_the_upgrade; then
  export STUB_PG_IMAGE_MAJOR=19 STUB_BUILD_HEAD=2
  check "update.sh --no-backup succeeds" ok run update.sh --no-pull --no-backup
  check "the upgrade's dump exists" eq "$(dumps | wc -l | tr -d ' ')" 1
  check "the data came across" eq "$(st db/data)" d1+m2
  end
fi

if begin update_refuses_to_go_back_a_postgres_version; then
  export STUB_PG_IMAGE_MAJOR=16 STUB_BUILD_HEAD=2
  check "update.sh fails" fails run update.sh --no-pull
  check "it says why" contains "$T/out" "going back a major version is not supported"
  check "the 17 cluster is untouched" eq "$(st db/pgmajor)/$(st db/layout)/$(st db/data)" 17/root/d1
  check "nothing was retired" eq "$(retired | wc -l | tr -d ' ')" 0
  check "no temporary server was started" lacks "$STUB_STATE/calls.log" "--name argus-postgres"
  end
fi

if begin update_upgrade_dump_failure_leaves_the_old_data_untouched; then
  export STUB_PG_IMAGE_MAJOR=19 STUB_BUILD_HEAD=2 STUB_PGDUMP_FAIL=1
  check "update.sh fails" fails run update.sh --no-pull --no-backup
  check "it says the data is untouched" contains "$T/out" "could not dump the PostgreSQL 17 database; its data in the pgdata volume is untouched"
  check "the 17 cluster is untouched" eq "$(st db/pgmajor)/$(st db/layout)/$(st db/data)" 17/root/d1
  check "nothing was retired" eq "$(retired | wc -l | tr -d ' ')" 0
  check "no upgrade is recorded" fails test -e "$STUB_STATE/pg_pending"
  check "the temporary server is gone" eq "$(find "$STUB_STATE/tmp" -type f 2>/dev/null | wc -l | tr -d ' ')" 0
  check "no partial dump is left" eq "$(find "$R/backups" -name '*.partial' 2>/dev/null | wc -l | tr -d ' ')" 0
  end
fi

if begin update_upgrade_stops_when_the_old_server_does_not_start; then
  export STUB_PG_IMAGE_MAJOR=19 STUB_BUILD_HEAD=2 STUB_TMP_PG_FAIL=1
  check "update.sh fails" fails run update.sh --no-pull
  check "it says the data is untouched" contains "$T/out" "could not dump the PostgreSQL 17 database; its data in the pgdata volume is untouched"
  check "the 17 cluster is untouched" eq "$(st db/pgmajor)/$(st db/layout)/$(st db/data)" 17/root/d1
  check "nothing was retired" eq "$(retired | wc -l | tr -d ' ')" 0
  check "the temporary container was removed" contains "$STUB_STATE/calls.log" "docker rm -f argus-postgres17-upgrade"
  end
fi

if begin update_moves_an_18_cluster_kept_in_the_new_layout; then
  # 18 already keeps its cluster in 18/docker: the temporary server mounts the volume where 18+ does.
  echo 18 >"$STUB_STATE/db/pgmajor"; echo versioned >"$STUB_STATE/db/layout"
  export STUB_PG_IMAGE_MAJOR=19 STUB_BUILD_HEAD=2
  check "update.sh succeeds" ok run update.sh --no-pull
  check "the temporary 18 server used the 18+ mount" \
    contains "$STUB_STATE/calls.log" "-v argus_pgdata:/var/lib/postgresql postgres:18-alpine"
  check "the database is on PostgreSQL 19" eq "$(st db/pgmajor)" 19
  check "the data came across" eq "$(st db/data)" d1+m2
  check "the 18 cluster was kept" eq "$(cat "$(retired | head -n1)/pgmajor")" 18
  end
fi

if begin update_upgrade_retire_failure_keeps_the_old_data_and_the_dump; then
  export STUB_PG_IMAGE_MAJOR=19 STUB_BUILD_HEAD=2 STUB_RETIRE_FAIL=1
  check "update.sh fails" fails run update.sh --no-pull
  check "it names the dump" contains "$T/out" "could not move the PostgreSQL 17 data aside; the dump is $R/backups/argus-db-"
  check "the 17 cluster is untouched" eq "$(st db/pgmajor)/$(st db/layout)/$(st db/data)" 17/root/d1
  check "the dumps are kept" eq "$(dumps | wc -l | tr -d ' ')" 2
  end
fi

if begin update_upgrade_interrupted_after_the_move_resumes_on_the_next_run; then
  export STUB_PG_IMAGE_MAJOR=19 STUB_BUILD_HEAD=2 STUB_RESTORE_FAIL=1
  check "the first update fails" fails run update.sh --no-pull
  check "it says how to retry" contains "$T/out" "run the update again to retry"
  check "the old cluster was kept" eq "$(cat "$(retired | head -n1)/data")" d1
  check "the upgrade is recorded as unfinished" test -s "$STUB_STATE/pg_pending"
  check "PostgreSQL 19 runs on an empty database" eq "$(st db/pgmajor)/$(st db/rev)" 19/0
  pending="$(st pg_pending)"
  check "the record names the upgrade's dump" test -s "$pending"
  unset STUB_RESTORE_FAIL
  check "the next update succeeds" ok run update.sh --no-pull
  check "it finishes the earlier move" contains "$T/out" "finishing the interrupted move to PostgreSQL 19 from $pending"
  check "the data came across" eq "$(st db/data)" d1+m2
  check "the record is cleared" fails test -e "$STUB_STATE/pg_pending"
  check "still only one old cluster" eq "$(retired | wc -l | tr -d ' ')" 1
  check "the new API runs" eq "$(st ct/api.status)" healthy
  end
fi

if begin upgrade_record_left_after_a_restore_never_loads_the_dump_again; then
  # The restore went through and the app has run since; only clearing the record failed.
  echo 19 >"$STUB_STATE/db/pgmajor"; echo versioned >"$STUB_STATE/db/layout"
  echo 2 >"$STUB_STATE/db/rev"; echo live >"$STUB_STATE/db/data"
  echo "$R/backups/argus-db-old.dump" >"$STUB_STATE/pg_pending"
  export STUB_PG_IMAGE_MAJOR=19 STUB_BUILD_HEAD=2
  check "update.sh succeeds" ok run update.sh --no-pull
  check "the live data is kept" eq "$(st db/data)" live
  check "no restore happened" eq "$(count restores.log)" 0
  check "the record is cleared" fails test -e "$STUB_STATE/pg_pending"
  end
fi

if begin update_stops_when_the_postgres_image_version_is_unreadable; then
  export STUB_PG_IMAGE_MAJOR=19 STUB_PG_IMAGE_VERSION="" STUB_BUILD_HEAD=2
  check "update.sh fails" fails run update.sh --no-pull
  check "it says why" contains "$T/out" "cannot tell which PostgreSQL version the postgres image runs"
  check "the 17 cluster is untouched" eq "$(st db/pgmajor)/$(st db/data)" 17/d1
  export STUB_PG_IMAGE_VERSION="19beta1; rm -rf /"
  check "a malformed version also stops it" fails run update.sh --no-pull
  check "still untouched" eq "$(st db/pgmajor)/$(st db/data)" 17/d1
  end
fi

if begin rollback_after_a_postgres_upgrade_keeps_postgres_19; then
  export STUB_PG_IMAGE_MAJOR=19 STUB_BUILD_HEAD=2
  check "update.sh succeeds" ok run update.sh --no-pull
  check "update.sh --rollback succeeds" ok run update.sh --rollback
  check "the old API runs" eq "$(running_api)" sha256:v1-api
  check "the schema went back" eq "$(st db/rev)" 1
  check "the database stays on PostgreSQL 19" eq "$(st db/pgmajor)" 19
  check "no second move" eq "$(retired | wc -l | tr -d ' ')" 1
  end
fi

if begin deploy_fresh_install_initialises_postgres_19; then
  rm -f "$R/deploy/.version" "$STUB_STATE/ct/api" "$STUB_STATE/ct/web" "$STUB_STATE/postgres_up" \
    "$STUB_STATE/db/pgmajor" "$STUB_STATE/db/layout"
  echo 0 >"$STUB_STATE/db/rev"; : >"$STUB_STATE/db/data"
  export STUB_PG_IMAGE_MAJOR=19 STUB_BUILD_HEAD=3
  check "deploy.sh --local succeeds" ok run deploy.sh --local
  check "the volume holds a PostgreSQL 19 cluster" eq "$(st db/pgmajor)/$(st db/layout)" 19/versioned
  check "migrated to the head" eq "$(st db/rev)" 3
  check "no upgrade ran" lacks "$STUB_STATE/calls.log" "--name argus-postgres"
  check "nothing was retired" eq "$(retired | wc -l | tr -d ' ')" 0
  end
fi

if begin deploy_fresh_install_over_a_leftover_postgres_17_volume_upgrades_it; then
  rm -f "$R/deploy/.version" "$STUB_STATE/ct/api" "$STUB_STATE/ct/web"
  export STUB_PG_IMAGE_MAJOR=19 STUB_BUILD_HEAD=3
  check "deploy.sh --local succeeds" ok run deploy.sh --local
  check "the data came across, then migrated" eq "$(st db/pgmajor)/$(st db/data)" 19/d1+m3
  check "the 17 cluster was kept" eq "$(retired | wc -l | tr -d ' ')" 1
  end
fi

echo
printf '%d passed, %d failed\n' "$PASS" "$FAIL"
if [ "$FAIL" -gt 0 ]; then
  printf '  failed: %s\n' "${FAILED[@]}"
  exit 1
fi
