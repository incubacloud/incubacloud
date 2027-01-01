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
    # The mark the container's daily copy waits for, in this test's directory.
    export MARK="$TMP/mark"
    rm -f "$MARK"
    mkdir -p "$SRC"
    cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
echo "docker $*" >> "$CALLS"
while [ $# -gt 0 ] && [ "$1" != backup ]; do shift; done
shift
[ "$1" = sh ] || exit 0
exec "${@//\/tmp\/ic-restore-mark/$MARK}"
STUB
    printf '#!/bin/sh\n[ -e "$BUSY" ]\n' > "$TMP/bin/pgrep"
    printf '#!/bin/sh\necho "dup $*" >> "$CALLS"\neval "$RESTORES"\n' > "$TMP/bin/dup"
    cat > "$TMP/bin/psql" <<'STUB'
#!/bin/sh
echo "psql $*" >> "$CALLS"
case "$*" in *" -c "*) exit 0 ;; esac
for f; do :; done
[ -z "$(find "$MARK" -mmin -5 2>/dev/null)" ] || : > "$SRC/marked"
# A load of hours: the mark it began with is that old when it ends.
touch -d "6 hours ago" "$MARK"
cat "$f"
[ ! -e "$SRC/bad" ]
STUB
    printf '#!/bin/sh\necho "dropdb $*" >> "$CALLS"\n[ ! -e "$SRC/kept" ]\n' > "$TMP/bin/dropdb"
    printf '#!/bin/sh\necho "createdb $*" >> "$CALLS"\n' > "$TMP/bin/createdb"
    chmod +x "$TMP/bin/"*
}

# What the store gives back: the dump of its day, whole, with its date.
BACKUP='printf "of-the-backup\n--\n-- PostgreSQL database dump complete\n--\n" > "$SRC/prod.sql"; touch -d "3 days ago" "$SRC/prod.sql"'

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

@test "a backup without a complete dump of the database is refused before the drop" {
    for held in true 'echo half-of-it > "$SRC/prod.sql"; touch -d "3 days ago" "$SRC/prod.sql"'; do
        container "$held"
        run bash "$SCRIPT" restore "$DIR" prod now
        [ "$status" -eq 30 ]
        [[ "$output" == *"the backup holds no complete dump of the database prod"* ]]
        [ ! -e "$SRC/prod.sql.restored" ]
    done
    ! grep -q '^dropdb' "$CALLS"
}

@test "a duplicity that fails ends the restore with 1, not with the code of a missing dump" {
    # duplicity exits 30 on an unhandled error, the code of "no complete dump".
    container "$BACKUP; exit 30"
    run bash "$SCRIPT" restore "$DIR" prod now
    [ "$status" -eq 1 ]
    [[ "$output" != *"no complete dump"* ]]
    [ ! -e "$SRC/prod.sql.restored" ]
    ! grep -q '^dropdb' "$CALLS"
}

@test "a dump with what pg_dump writes after its closing line is complete" {
    container "$BACKUP; printf '\n\\\\unrestrict %063d\n' 0 >> \"\$SRC/prod.sql\"; touch -d '3 days ago' \"\$SRC/prod.sql\""
    run bash "$SCRIPT" restore "$DIR" prod now
    [ "$status" -eq 0 ]
    grep -q unrestrict "$SRC/prod.sql.restored"
}

@test "a restore that ends without a dump to load leaves no mark" {
    # A copy that ran meanwhile, no complete dump, and a duplicity that failed.
    for ends in "28 $BACKUP; : > \"\$BUSY\"" "30 true" "1 exit 30"; do
        container "${ends#* }"
        run bash "$SCRIPT" restore "$DIR" prod now
        [ "$status" -eq "${ends%% *}" ]
        [ ! -e "$MARK" ]
        rm -f "$BUSY"
    done
}

@test "a restore that brought its dump keeps the mark for the import" {
    container "$BACKUP"
    run bash "$SCRIPT" restore "$DIR" prod now
    [ "$status" -eq 0 ]
    [ -e "$MARK" ]
}

@test "the restore says that the daily copy waits, where the container's does" {
    container "$BACKUP"
    run bash "$SCRIPT" restore "$DIR" prod now
    [ "$status" -eq 0 ]
    [[ "$output" != *"the daily copy"* ]]
    JOB_100_WHEN="daily weekly" run bash "$SCRIPT" restore "$DIR" prod now
    [ "$status" -eq 0 ]
    [[ "$output" == *"[incubacloud] the daily copy of this instance waits while this restore runs"* ]]
}

@test "the import marks itself while it loads, and again for the steps after it" {
    container
    echo of-the-backup > "$SRC/prod.sql.restored"
    touch -d "5 hours ago" "$MARK"
    run bash "$SCRIPT" import-sql "$DIR" prod
    [ "$status" -eq 0 ]
    [ -e "$SRC/marked" ]
    # The update of the modules runs next: the daily copy still waits, and
    # its time counts from the end of the load.
    [ -n "$(find "$MARK" -mmin -5)" ]
}

@test "an import that fails removes the mark" {
    container
    : > "$SRC/bad"
    echo of-the-backup > "$SRC/prod.sql.restored"
    touch -d "5 hours ago" "$MARK"
    run bash "$SCRIPT" import-sql "$DIR" prod
    [ "$status" -eq 1 ]
    [ -e "$SRC/marked" ]
    [ ! -e "$MARK" ]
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

@test "discard-dump removes the dump set apart and nothing else" {
    # A restore that ends before its import (the drop fails, or it is
    # stopped) must not leave the dump in $SRC: the next copies carry it.
    container "$BACKUP"
    run bash "$SCRIPT" restore "$DIR" prod now
    [ "$status" -eq 0 ]
    [ -e "$SRC/prod.sql.restored" ]
    echo of-today > "$SRC/prod.sql"
    echo of-another > "$SRC/other.sql.restored"
    run bash "$SCRIPT" discard-dump "$DIR" prod
    [ "$status" -eq 0 ]
    [ ! -e "$SRC/prod.sql.restored" ]
    [ "$(cat "$SRC/prod.sql")" = of-today ]
    [ -e "$SRC/other.sql.restored" ]
    # Nor the daily copy waiting.
    [ ! -e "$MARK" ]
}

@test "discard-dump fails when the backup container does not answer" {
    # The closing of a restore says then that the dump is still there.
    printf '#!/bin/sh\nexit 1\n' > "$TMP/bin/docker"
    run bash "$SCRIPT" discard-dump "$DIR" prod
    [ "$status" -eq 1 ]
}

@test "a dump discarded while the store still gives it back is not set apart" {
    # A stop kills the client of the exec; duplicity goes on in the
    # container, and ends after the discard.
    container "$BACKUP; bash '$SCRIPT' discard-dump '$DIR' prod"
    run bash "$SCRIPT" restore "$DIR" prod now
    [ "$status" -eq 1 ]
    [ ! -e "$SRC/prod.sql.restored" ]
    # The next restore is not held by it.
    container "$BACKUP"
    run bash "$SCRIPT" restore "$DIR" prod now
    [ "$status" -eq 0 ]
    [ -e "$SRC/prod.sql.restored" ]
}

@test "discard-dump has nothing to do when no dump was set apart" {
    container
    run bash "$SCRIPT" discard-dump "$DIR" prod
    [ "$status" -eq 0 ]
    run bash "$SCRIPT" discard-dump "$DIR"
    [ "$status" -eq 1 ]
}

# _locked: the last thing done was to leave the locked empty database.
_locked() {
    [ "$(tail -n 3 "$CALLS")" = "dropdb --if-exists prod
createdb prod
psql -v ON_ERROR_STOP=1 -d postgres -c ALTER DATABASE \"prod\" ALLOW_CONNECTIONS false" ]
}

@test "an import that fails leaves the locked empty database" {
    container
    echo of-the-backup > "$SRC/prod.sql.restored"
    : > "$SRC/bad"
    run bash "$SCRIPT" import-sql "$DIR" prod
    [ "$status" -eq 1 ]
    [ "${lines[-1]}" = "[incubacloud] left: none" ]
    _locked
}

@test "a database that cannot be created is left as the locked empty one, or said not to be" {
    container
    # The step's own createdb fails; the one that locks it does not.
    sed -i 's/^\[ "\$1" = sh \] || exit 0$/[ "$1" = sh ] || exit 3/' "$TMP/bin/docker"
    run bash "$SCRIPT" createdb "$DIR" prod
    [ "$status" -eq 3 ]
    [ "${lines[-1]}" = "[incubacloud] left: none" ]
    _locked
    : > "$SRC/kept"
    run bash "$SCRIPT" createdb "$DIR" prod
    [ "$status" -eq 3 ]
    [ "${lines[-1]}" = "[incubacloud] left: unknown" ]
}

@test "steps that end well leave the database open" {
    container
    echo of-the-backup > "$SRC/prod.sql.restored"
    run bash "$SCRIPT" createdb "$DIR" prod
    run bash "$SCRIPT" import-sql "$DIR" prod
    [ "$status" -eq 0 ]
    [[ "$output" != *"left:"* ]]
    ! grep -q ALLOW_CONNECTIONS "$CALLS"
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
