#!/usr/bin/env bats
# Tests for scripts/backup_neutralized.sh.
#
# ``docker`` and ``zip`` are stubbed on PATH, so what is exercised here
# is the shell logic that used to live inside the executor's f-strings:
# which container each step talks to, the duplicity flags, the
# neutralize flags, the pg_dump branch and the root cleanup.

setup() {
    SCRIPT="${BATS_TEST_DIRNAME}/../../scripts/backup_neutralized.sh"
    TMP="$(mktemp -d)"
    export HOME="$TMP/home"
    DIR="$HOME/projects/inst"
    mkdir -p "$DIR"
    HOST_TMP="$TMP/hosttmp"

    mkdir -p "$TMP/bin"
    for tool in docker zip; do
        cat > "$TMP/bin/$tool" <<STUB
#!/usr/bin/env bash
echo "$tool \$*" >> "\$CALLS"
STUB
        chmod +x "$TMP/bin/$tool"
    done
    export CALLS="$TMP/calls"
    : > "$CALLS"
    export PATH="$TMP/bin:$PATH"
}

teardown() {
    rm -rf "$TMP"
}

@test "prod source restore drives duplicity in the backup container" {
    run bash "$SCRIPT" prepare-src-prod "$DIR" 42 prod latest "$HOST_TMP"
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"docker compose exec -T backup sh -c"* ]]
    [[ "$(cat "$CALLS")" == *"dup restore --force"* ]]
    [[ "$(cat "$CALLS")" == *"--path-to-restore prod.sql"* ]]
}

@test "prod source restore leaves \$DST for the container to expand" {
    run bash "$SCRIPT" prepare-src-prod "$DIR" 42 prod latest "$HOST_TMP"
    [[ "$(cat "$CALLS")" == *'"$DST"'* ]]
}

# The backup container: its ``sh -c <program>`` runs here, its ``/tmp`` in
# BOX, with ``dup`` stubbed. ARCHIVE gets the archive directory ``dup`` was
# given, and whether it was there, and ARCHIVE.tmp where its temporary
# files go; RESTORES is what the store does.
container() {
    export BOX="$TMP/box" ARCHIVE="$TMP/archive" DST=file:///store
    export RESTORES="${1:-true}"
    mkdir -p "$BOX"
    cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
echo "docker $*" >> "$CALLS"
[ "$2" = exec ] || exit 0
while [ $# -gt 0 ] && [ "$1" != backup ]; do shift; done
shift
exec "${@//\/tmp\/bk/$BOX/bk}"
STUB
    cat > "$TMP/bin/dup" <<'STUB'
#!/usr/bin/env bash
echo "dup $*" >> "$CALLS"
while [ $# -gt 0 ] && [ "$1" != --archive-dir ]; do shift; done
[ -d "${2:-}" ] && echo "$2" > "$ARCHIVE" && : > "$2/signatures"
echo "${TMPDIR:-}" > "$ARCHIVE.tmp"
eval "$RESTORES"
STUB
    chmod +x "$TMP/bin/docker" "$TMP/bin/dup"
}

@test "prod source restore locks an archive directory of its own, in the job's" {
    container
    run bash "$SCRIPT" prepare-src-prod "$DIR" 42 prod latest "$HOST_TMP"
    [ "$status" -eq 0 ]
    [ "$(cat "$ARCHIVE")" = "$BOX/bkneu-42/archive" ]
    [ "$(cat "$ARCHIVE.tmp")" = "$BOX/bkneu-42/archive" ]
    [ ! -e "$BOX/bkneu-42" ]
}

@test "a stopped odoo is refused with docker's own message" {
    cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
echo "docker $*" >> "$CALLS"
echo 'service "odoo" is not running' >&2
exit 1
STUB
    run bash "$SCRIPT" check-odoo "$DIR" 42
    [ "$status" -eq 1 ]
    [ "$output" = 'service "odoo" is not running' ]
    [ "$(cat "$CALLS")" = "docker compose exec -T odoo true" ]
}

@test "a running odoo passes the check" {
    run bash "$SCRIPT" check-odoo "$DIR" 42
    [ "$status" -eq 0 ]
    [ -z "$output" ]
}

@test "'latest' means no --time flag" {
    run bash "$SCRIPT" prepare-src-prod "$DIR" 42 prod latest "$HOST_TMP"
    [[ "$(cat "$CALLS")" != *"--time"* ]]
}

@test "an explicit timestamp becomes a --time flag" {
    run bash "$SCRIPT" prepare-src-prod "$DIR" 42 prod 12h_ago "$HOST_TMP"
    [[ "$(cat "$CALLS")" == *"--time 12h_ago"* ]]
}

@test "prod repackages the dump as a zip the odoo container can restore" {
    run bash "$SCRIPT" prepare-src-prod "$DIR" 42 prod latest "$HOST_TMP"
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"zip -q -r src.zip dump.sql"* ]]
    [[ "$(cat "$CALLS")" == *"odoo:/tmp/bkneu-src-42.zip"* ]]
}

# sized <free bytes>: a server with <free bytes> on its one disk, whose
# database takes DB_SIZE.
sized() {
    cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
echo "docker $*" >> "$CALLS"
case "$*" in
    info*) echo "$HOME" ;;
    *"psql -tA -d postgres"*) cat > /dev/null; echo t ;;
    *pg_database_size*) echo "$DB_SIZE" ;;
esac
STUB
    printf '#!/usr/bin/env bash\necho Avail\necho %s\n' "$1" > "$TMP/bin/df"
    chmod +x "$TMP/bin/docker" "$TMP/bin/df"
}

@test "a production's dump the free disk cannot take is refused before the store sends it" {
    # The copies the executor says on Docker's disk, two where the dump is
    # packaged and the reserve, as an exact download counts them.
    sized $(( 30 << 30 ))
    export IC_DOCKER_COPIES=3 IC_RESERVE_BYTES=$(( 5 << 30 ))
    DB_SIZE=$(( 5 << 30 )) run bash "$SCRIPT" prepare-src-prod "$DIR" 42 prod latest "$HOST_TMP"
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"dup restore --force"* ]]
    : > "$CALLS"
    DB_SIZE=$(( (5 << 30) + 1 )) run bash "$SCRIPT" prepare-src-prod "$DIR" 42 prod latest "$HOST_TMP"
    [ "$status" -eq 26 ]
    [[ "$output" == *"ERROR: Not enough free disk on the server for the backup of prod: it takes about 5.0 GiB, and the download needs 30.0 GiB free"* ]]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
}

@test "a whole backup already packaged is handed to the odoo container" {
    # Its files with it: the dump alone gave a ZIP named full without them.
    : > "$TMP/src.zip"
    run bash "$SCRIPT" load-src "$DIR" 42 "$TMP/src.zip"
    [ "$status" -eq 0 ]
    [ "$(cat "$CALLS")" = "docker compose cp $TMP/src.zip odoo:/tmp/bkneu-src-42.zip" ]
    [ ! -e "$TMP/src.zip" ]
}

@test "non-prod dumps the live database instead" {
    run bash "$SCRIPT" prepare-src-live "$DIR" 42 prod "$HOST_TMP"
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"docker compose exec -T odoo click-odoo-backupdb --filestore prod /tmp/bkneu-src-42.zip"* ]]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
    [ -d "$HOST_TMP" ]
}

@test "the neutralize step forces a neutralized restore, as a copy" {
    run bash "$SCRIPT" restore-neutralize "$DIR" 42 __ic_neutral_42
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"click-odoo-restoredb --neutralize --copy --force __ic_neutral_42 /tmp/bkneu-src-42.zip"* ]]
}

@test "the filestore redump uses the series' dump tool" {
    run bash "$SCRIPT" redump-full "$DIR" 42 __ic_neutral_42 /tmp/out.zip
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"click-odoo-backupdb --filestore __ic_neutral_42 /tmp/bkneu-out-42.zip"* ]]
    [[ "$(cat "$CALLS")" == *"docker compose cp odoo:/tmp/bkneu-out-42.zip /tmp/out.zip"* ]]
}

@test "every database step follows the tool the panel names" {
    export IC_DB_TOOL=odoo-db
    run bash "$SCRIPT" prepare-src-live "$DIR" 42 prod "$HOST_TMP"
    [ "$status" -eq 0 ]
    run bash "$SCRIPT" restore-neutralize "$DIR" 42 __ic_neutral_42
    [ "$status" -eq 0 ]
    run bash "$SCRIPT" redump-full "$DIR" 42 __ic_neutral_42 /tmp/out.zip
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"docker compose exec -T odoo odoo db dump prod /tmp/bkneu-src-42.zip"* ]]
    [[ "$(cat "$CALLS")" == *"docker compose exec -T odoo odoo db load --neutralize --force __ic_neutral_42 /tmp/bkneu-src-42.zip"* ]]
    [[ "$(cat "$CALLS")" == *"docker compose exec -T odoo odoo db dump __ic_neutral_42 /tmp/bkneu-out-42.zip"* ]]
    [[ "$(cat "$CALLS")" != *"click-odoo"* ]]
}

@test "the SQL-only redump uses pg_dump and zips it" {
    mkdir -p "$HOST_TMP"
    run bash "$SCRIPT" redump-sql "$DIR" 42 __ic_neutral_42 "$HOST_TMP" /tmp/out.zip
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"pg_dump --no-owner --no-privileges --dbname=__ic_neutral_42"* ]]
    [[ "$(cat "$CALLS")" == *"zip -q -r /tmp/out.zip dump.sql"* ]]
    [[ "$output" == *"packaged /tmp/out.zip ("* ]]
    [[ "$(cat "$CALLS")" != *"click-odoo-backupdb"* ]]
}

@test "cleanup drops the temp DB as root and removes the host scratch dir" {
    mkdir -p "$HOST_TMP"
    run bash "$SCRIPT" cleanup "$DIR" 42 __ic_neutral_42 "$HOST_TMP"
    [ "$status" -eq 0 ]
    # docker compose cp lands the source ZIP owned by root, so the
    # cleanup rm needs --user root or it fails with EPERM.
    [[ "$(cat "$CALLS")" == *"docker compose exec --user root -T odoo sh -c"* ]]
    [[ "$(cat "$CALLS")" == *"dropdb --if-exists __ic_neutral_42"* ]]
    [[ "$(cat "$CALLS")" == *"rm -rf /var/lib/odoo/filestore/__ic_neutral_42"* ]]
    [ ! -d "$HOST_TMP" ]
}

@test "a tilde instance directory resolves against HOME" {
    run bash "$SCRIPT" restore-neutralize "~/projects/inst" 42 __ic_neutral_42
    [ "$status" -eq 0 ]
}

@test "a missing instance directory fails loudly" {
    run bash "$SCRIPT" restore-neutralize "$HOME/projects/gone" 42 db
    [ "$status" -eq 1 ]
    [[ "$output" == *"instance directory not found"* ]]
}

@test "an unknown operation is refused" {
    run bash "$SCRIPT" explode "$DIR" 42
    [ "$status" -eq 1 ]
    [[ "$output" == *"unknown operation"* ]]
}
