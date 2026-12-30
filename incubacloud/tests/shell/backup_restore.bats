#!/usr/bin/env bats
# Tests for scripts/backup_restore.sh — the container-side steps of the
# production restore flow. ``docker`` is stubbed to record its argv.

setup() {
    SCRIPT="${BATS_TEST_DIRNAME}/../../scripts/backup_restore.sh"
    TMP="$(mktemp -d)"
    export HOME="$TMP/home"
    DIR="$HOME/projects/inst"
    mkdir -p "$DIR"

    mkdir -p "$TMP/bin"
    cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
echo "docker $*" >> "$CALLS"
STUB
    chmod +x "$TMP/bin/docker"
    export CALLS="$TMP/calls"
    : > "$CALLS"
    export PATH="$TMP/bin:$PATH"
}

teardown() {
    rm -rf "$TMP"
}

# The backup container of the stubs: ``docker compose exec -T backup sh
# -c <program> ...`` runs the program here, with its store and its
# database stubbed. RESTORES is what the store gives back, run by ``dup
# restore``; a file BUSY makes ``pgrep`` find a copy running.
container() {
    export SRC="$TMP/src" DST=file:///store BUSY="$TMP/busy" RESTORES="${1:-true}"
    mkdir -p "$SRC"
    cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
echo "docker $*" >> "$CALLS"
while [ $# -gt 0 ] && [ "$1" != backup ]; do shift; done
shift
[ "$1" = sh ] || exit 0
exec "$@"
STUB
    printf '#!/bin/sh\n[ -e "$BUSY" ]\n' > "$TMP/bin/pgrep"
    printf '#!/bin/sh\necho "dup $*" >> "$CALLS"\neval "$RESTORES"\n' > "$TMP/bin/dup"
    printf '#!/bin/sh\necho "psql $*" >> "$CALLS"\nfor f; do :; done\ncat "$f"\n[ ! -e "$SRC/bad" ]\n' > "$TMP/bin/psql"
    chmod +x "$TMP/bin/"*
}

# What the store gives back: the dump of its day, with its date.
BACKUP='echo of-the-backup > "$SRC/prod.sql"; touch -d "3 days ago" "$SRC/prod.sql"'

@test "restore drives duplicity in the backup container" {
    container "$BACKUP"
    run bash "$SCRIPT" restore "$DIR" prod 2026-03-19T02:00:00
    [ "$status" -eq 0 ]
    grep -qx "dup restore --time 2026-03-19T02:00:00 --force file:///store $SRC" "$CALLS"
}

@test "the database loaded is the backup's, whatever the cron dumps meanwhile" {
    container "$BACKUP"
    run bash "$SCRIPT" restore "$DIR" prod now
    [ "$status" -eq 0 ]
    # The container's own nightly dump, into the file it always writes.
    echo of-today > "$SRC/prod.sql"
    run bash "$SCRIPT" import-sql "$DIR" prod
    [ "$status" -eq 0 ]
    [[ "$output" == *"of-the-backup"* ]]
    [[ "$output" != *"of-today"* ]]
    [ "$(cat "$SRC/prod.sql")" = of-today ]
    [ ! -e "$SRC/prod.sql.restored" ]
}

@test "a restore while a backup runs is refused and brings nothing" {
    container "$BACKUP"
    : > "$BUSY"
    for op in "refuse-busy $DIR" "restore $DIR prod now"; do
        # shellcheck disable=SC2086  # the operation and its arguments
        run bash "$SCRIPT" $op
        [ "$status" -eq 28 ]
        [[ "$output" == *"a backup of this instance is running: nothing was restored"* ]]
    done
    ! grep -q '^dup' "$CALLS"
    rm "$BUSY"
    run bash "$SCRIPT" refuse-busy "$DIR"
    [ "$status" -eq 0 ]
}

@test "a backup that ran during the restore refuses it before the drop" {
    # Still running when the store has given the backup back.
    container "$BACKUP; : > \"\$BUSY\""
    run bash "$SCRIPT" restore "$DIR" prod now
    [ "$status" -eq 28 ]
    [[ "$output" == *"ran during the restore: the database was not touched"* ]]
    rm "$BUSY"
    # Or already over: the dump there is of today.
    container "$BACKUP; sleep 0.1; echo of-today > \"\$SRC/prod.sql\""
    run bash "$SCRIPT" restore "$DIR" prod now
    [ "$status" -eq 28 ]
    [ ! -e "$SRC/prod.sql.restored" ]
}

@test "a backup without the database's dump is refused before the drop" {
    container true
    run bash "$SCRIPT" restore "$DIR" prod now
    [ "$status" -eq 1 ]
    [[ "$output" == *"the backup holds no dump of the database prod"* ]]
}

@test "dropdb tolerates an absent database" {
    run bash "$SCRIPT" dropdb "$DIR" prod
    [ "$status" -eq 0 ]
    [ "$(cat "$CALLS")" = "docker compose exec -T backup dropdb --if-exists prod" ]
}

@test "createdb creates the named database" {
    run bash "$SCRIPT" createdb "$DIR" prod
    [ "$(cat "$CALLS")" = "docker compose exec -T backup createdb prod" ]
}

@test "import-sql fails on the first error, not silently" {
    # psql returns 0 on a partial import unless ON_ERROR_STOP is set,
    # which would report a broken restore as success.
    container
    echo of-the-backup > "$SRC/prod.sql.restored"
    run bash "$SCRIPT" import-sql "$DIR" prod
    [ "$status" -eq 0 ]
    grep -qx "psql -v ON_ERROR_STOP=1 -d prod -f $SRC/prod.sql.restored" "$CALLS"
    echo of-the-backup > "$SRC/prod.sql.restored"
    : > "$SRC/bad"
    run bash "$SCRIPT" import-sql "$DIR" prod
    [ "$status" -ne 0 ]
    [ ! -e "$SRC/prod.sql.restored" ]
}

@test "a missing instance directory fails loudly" {
    run bash "$SCRIPT" restore "$HOME/projects/gone" latest
    [ "$status" -eq 1 ]
    [[ "$output" == *"instance directory not found"* ]]
}

@test "an unknown operation is refused" {
    run bash "$SCRIPT" explode "$DIR" arg
    [ "$status" -eq 1 ]
    [[ "$output" == *"unknown operation"* ]]
}
