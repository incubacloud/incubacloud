#!/usr/bin/env bats
# Tests for scripts/backup_download.sh.
#
# ``docker`` and ``zip`` are stubbed on PATH. What is exercised here is
# the logic that used to live in the executor's f-strings: which
# container each mode talks to, the duplicity flags, and the packaging.

setup() {
    SCRIPT="${BATS_TEST_DIRNAME}/../../scripts/backup_download.sh"
    TMP="$(mktemp -d)"
    export HOME="$TMP/home"
    DIR="$HOME/projects/inst"
    mkdir -p "$DIR"
    TMPDIR_ARG="$TMP/scratch"

    mkdir -p "$TMP/bin"
    cat > "$TMP/bin/zip" <<'STUB'
#!/usr/bin/env bash
echo "zip $*" >> "$CALLS"
STUB
    # ``compose ps --status running`` answers what RUNNING lists, a live
    # instance unless a test says otherwise; PS_FAIL makes it fail.
    # ``compose config --services`` answers what SERVICES lists;
    # CONFIG_FAIL makes it fail. A ``compose run ... bash -c <program>``
    # keeps its program in INNER, to be run here.
    cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
echo "docker $*" >> "$CALLS"
if [ "$1" = "compose" ] && [ "$2" = "ps" ]; then
    [ ! -e "$PS_FAIL" ] || exit 1
    cat "$RUNNING"
fi
if [ "$1" = "compose" ] && [ "$2" = "config" ]; then
    [ ! -e "$CONFIG_FAIL" ] || exit 1
    cat "$SERVICES"
fi
if [ "$1" = "compose" ] && [ "$2" = "run" ]; then
    prev=""
    for arg in "$@"; do
        [ "$prev" = "-c" ] && printf '%s' "$arg" > "$INNER"
        prev="$arg"
    done
fi
if [ "$1" = "info" ]; then
    printf '%s\n' "$DOCKER_ROOT"
fi
if [ "$1" = "compose" ] && [ "$2" = "exec" ] && [[ "$*" == *"du -sk"* ]]; then
    printf '%s\t/tmp/bkdl\n' "$DU_KB"
fi
if [ "$1" = "compose" ] && [ "$2" = "exec" ] && [ "$5" = "psql" ] && [[ "$*" == *"-d postgres"* ]]; then
    # Whether the database accepts connections, asked of ``pg_database``
    # (``datallowconn``): ``t`` unless DB_GONE answers none (no such
    # database), DB_LOCKED ``f`` (the empty one a failed restore left),
    # DB_ODD something else; DB_ASK_FAIL fails as a server that is down
    # does.
    cat > /dev/null
    [ ! -e "$DB_ASK_FAIL" ] || exit 2
    if [ -e "$DB_GONE" ]; then :
    elif [ -e "$DB_LOCKED" ]; then printf ' f\n'
    elif [ -e "$DB_ODD" ]; then printf ' 1\n'
    else printf ' t\n'; fi
    exit 0
fi
if [ "$1" = "compose" ] && [ "$2" = "exec" ] && [ "$5" = "psql" ]; then
    [ ! -e "$DB_SIZE_FAIL" ] || exit 1
    printf ' %s\n' "$DB_SIZE"
fi
if [ "$1" = "inspect" ]; then
    # The ids ``compose ps -q`` printed are the service names themselves.
    shift 3
    printf '%s\n' "$@"
fi
exit 0
STUB
    chmod +x "$TMP/bin/zip" "$TMP/bin/docker"
    export CALLS="$TMP/calls"
    : > "$CALLS"
    export RUNNING="$TMP/running"
    printf 'odoo\ndb\n' > "$RUNNING"
    export PS_FAIL="$TMP/ps_fail"
    export SERVICES="$TMP/services"
    printf 'odoo\ndb\nsmtp\n' > "$SERVICES"
    export CONFIG_FAIL="$TMP/config_fail"
    export INNER="$TMP/inner"
    # ``docker info`` names Docker's disk; ``du -sk`` in the backup
    # container answers DU_KB, and ``psql`` there DB_SIZE (DB_SIZE_FAIL
    # makes it fail).
    export DOCKER_ROOT="$TMP"
    export DU_KB=1
    export DB_SIZE=1024
    export DB_SIZE_FAIL="$TMP/db_size_fail"
    export DB_GONE="$TMP/db_gone"
    export DB_ASK_FAIL="$TMP/db_ask_fail"
    export DB_LOCKED="$TMP/db_locked"
    export DB_ODD="$TMP/db_odd"
    export PATH="$TMP/bin:$PATH"
}

# Stub, in $TMP/ctr, what the dump's wait runs inside the container:
# ``pg_isready`` exits with $1 every time, ``date +%s`` advances 30
# seconds a call from 1000, and ``sleep`` returns at once.
container_stubs() {
    mkdir -p "$TMP/ctr"
    printf '#!/usr/bin/env bash\nexit "$(cat "%s")"\n' "$TMP/pg_ready" > "$TMP/ctr/pg_isready"
    printf '#!/usr/bin/env bash\nnow="$(cat "%s")"\necho "$now"\necho $((now + 30)) > "%s"\n' \
        "$TMP/clock" "$TMP/clock" > "$TMP/ctr/date"
    printf '#!/usr/bin/env bash\nexit 0\n' > "$TMP/ctr/sleep"
    chmod +x "$TMP/ctr/pg_isready" "$TMP/ctr/date" "$TMP/ctr/sleep"
    echo 1000 > "$TMP/clock"
    echo "$1" > "$TMP/pg_ready"
}

teardown() {
    rm -rf "$TMP"
}

@test "a db-only live dump asks for no filestore" {
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip db
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"docker compose run --label traefik.enable=false --label sablier.enable=false --rm -e LOG_LEVEL=WARNING --no-deps -e WAIT_DB=false -e UNACCENT=false -v /tmp:/host-tmp odoo bash -c"* ]]
    [[ "$(cat "$CALLS")" == *" live-dump click-odoo-backupdb --no-filestore prod /host-tmp/out.zip"* ]]
}

@test "a live dump mounts only the archive's own directory" {
    # The job's drop directory, not the host's /tmp: the container saw
    # every other job's staging there, and wrote the dump where any
    # account could read it.
    drop="$TMP/job/out"
    run bash "$SCRIPT" live-dump "$DIR" prod "$drop/backup.zip" all
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *" -v $drop:/host-tmp odoo "* ]]
    [[ "$(cat "$CALLS")" != *"-v /tmp:/host-tmp"* ]]
    [[ "$(cat "$CALLS")" == *" /host-tmp/backup.zip"* ]]
}

@test "a live dump uses the series' tool the panel names" {
    IC_DB_TOOL=odoo-db run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *" live-dump odoo db dump prod /host-tmp/out.zip"* ]]
    [[ "$(cat "$CALLS")" != *"click-odoo"* ]]
}

@test "a live dump of an unknown scope runs nothing" {
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip filestore
    [ "$status" -ne 0 ]
    [[ "$output" == *"unknown scope: filestore"* ]]
    [[ "$(cat "$CALLS")" != *"docker compose run"* ]]
}

@test "an 'all' live dump includes the filestore" {
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"--filestore prod"* ]]
    [[ "$(cat "$CALLS")" != *"--no-filestore"* ]]
}

@test "a live dump's one-off container stays out of Traefik and Sablier" {
    # It inherits the service's labels: the proxy would send visitors to a
    # container that serves nothing while the dump runs, and Sablier would
    # hold a sleeping instance behind its waiting page.
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"run --label traefik.enable=false --label sablier.enable=false --rm "* ]]
}

@test "a live dump's one-off does not log the programs it runs" {
    # Doodba's entrypoint logs at INFO, on stderr, the command it execs:
    # the whole text of the wait's and the room check's ``bash -c``. A
    # move's job log showed it while the dump went well, their ERROR lines
    # in red (8-dec-2026). WARNING keeps the entrypoint's warnings.
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"compose run "*"--rm -e LOG_LEVEL=WARNING "*" odoo bash -c"* ]]
    # A stopped database too: its dump runs the room check alone.
    : > "$CALLS"
    printf 'smtp\n' > "$RUNNING"
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"compose run "*"--rm -e LOG_LEVEL=WARNING "*" odoo "* ]]
}

@test "a live dump leaves a running database and what it needs alone" {
    # Without --no-deps Compose recreates any dependency whose definition
    # changed since the stack started: on 22-oct-2026 a nightly backup
    # recreated a staging's live db and started a gatekeeper its odoo was
    # not on.
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"--rm -e LOG_LEVEL=WARNING --no-deps -e WAIT_DB=false -e UNACCENT=false -v /tmp:/host-tmp odoo "* ]]
    [[ "$(cat "$CALLS")" != *"compose up"* ]]
}

@test "a live dump of a running database waits for it, a minute at most" {
    # Doodba's own wait has no deadline: a database that runs but does
    # not answer would hold the dump until the SSH timeout.
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all
    [ "$status" -eq 0 ]
    grep -q 'until pg_isready -q -t 5' "$INNER"
    grep -q 'deadline=\$((\$(date +%s) + 60))' "$INNER"
    container_stubs 2
    run env PATH="$TMP/ctr:$PATH" bash -c "$(cat "$INNER")" live-dump echo dumped
    [ "$status" -eq 1 ]
    [[ "$output" == *"ERROR: the running database did not answer within 60s"* ]]
    [[ "$output" != *"dumped"* ]]
}

@test "a running database that answers is dumped by the wait's exec" {
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all
    [ "$status" -eq 0 ]
    container_stubs 0
    run env PATH="$TMP/ctr:$PATH" bash -c "$(cat "$INNER")" live-dump echo dumped prod
    [ "$status" -eq 0 ]
    [ "$output" = "dumped prod" ]
}

@test "a live dump of a stopped database starts it, as before" {
    # A move dumps the source of a panel Sablier put to sleep; what it
    # depends on is started with it, a gatekeeper included, and doodba's
    # own wait for Postgres is the one that waits.
    printf 'smtp\n' > "$RUNNING"
    printf 'odoo\ndb\ngatekeeper\n' > "$SERVICES"
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all
    [ "$status" -eq 0 ]
    [[ "$output" == *"the database is not running: the dump starts it"* ]]
    [[ "$(cat "$CALLS")" == *"--rm -e LOG_LEVEL=WARNING -v /tmp:/host-tmp odoo click-odoo-backupdb "* ]]
    [[ "$(cat "$CALLS")" != *"--no-deps"* ]]
    [[ "$(cat "$CALLS")" != *"WAIT_DB"* ]]
    [[ "$(cat "$CALLS")" != *"compose config"* ]]
    [ ! -s "$INNER" ]
}

@test "a dump asked for a running database refuses a stopped one" {
    : > "$RUNNING"
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all running
    # Its own code, so the refusal can be told from a failed dump.
    [ "$status" -eq 25 ]
    [[ "$output" == *"ERROR: the database of $DIR is not running: a live dump does not start it"* ]]
    [[ "$(cat "$CALLS")" != *"compose run"* ]]
}

@test "a dump asked for a running database takes a running one" {
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all running
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"--rm -e LOG_LEVEL=WARNING --no-deps -e WAIT_DB=false -e UNACCENT=false -v /tmp:/host-tmp odoo "* ]]
}

@test "a live dump does not start a gatekeeper that is not running" {
    # 22-oct-2026: a staging whose files template v10 rewrote, never
    # rebuilt: its odoo is declared in a gatekeeper's namespace that
    # does not run, and the one-off would fail in docker's words.
    printf 'odoo\ndb\ngatekeeper\n' > "$SERVICES"
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all running
    [ "$status" -eq 1 ]
    [[ "$output" == *"the gatekeeper of $DIR is not running (not rebuilt under template v10?): a live dump does not start it"* ]]
    [[ "$(cat "$CALLS")" != *"compose run"* ]]
}

@test "a live dump runs in a gatekeeper that runs" {
    printf 'odoo\ndb\ngatekeeper\n' > "$SERVICES"
    printf 'odoo\ndb\ngatekeeper\n' > "$RUNNING"
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"--rm -e LOG_LEVEL=WARNING --no-deps -e WAIT_DB=false -e UNACCENT=false -v /tmp:/host-tmp odoo "* ]]
}

@test "a live dump that cannot read the compose runs nothing" {
    touch "$CONFIG_FAIL"
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all
    [ "$status" -eq 1 ]
    [[ "$output" == *"could not read the compose of $DIR"* ]]
    [[ "$(cat "$CALLS")" != *"compose run"* ]]
}

@test "a live dump that cannot read what runs runs nothing" {
    touch "$PS_FAIL"
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all
    [ "$status" -eq 1 ]
    [[ "$output" == *"could not read which services are running"* ]]
    [[ "$(cat "$CALLS")" != *"compose run"* ]]
}

@test "an unknown live-dump condition is refused" {
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip all awake
    [ "$status" -eq 1 ]
    [[ "$output" == *"unknown condition: awake"* ]]
    [[ "$(cat "$CALLS")" != *"compose run"* ]]
}

@test "a live dump never touches the backup container" {
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip db
    [[ "$(cat "$CALLS")" != *"exec -T backup"* ]]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
}

@test "an unknown live-dump scope is refused" {
    run bash "$SCRIPT" live-dump "$DIR" prod /tmp/out.zip sideways
    [ "$status" -eq 1 ]
    [[ "$output" == *"unknown scope"* ]]
}

@test "restore-sql pulls a single dump out of duplicity" {
    run bash "$SCRIPT" restore-sql "$DIR" prod latest /tmp/out.zip
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"docker compose exec -T backup sh -c"* ]]
    [[ "$(cat "$CALLS")" == *"dup restore --force"* ]]
    [[ "$(cat "$CALLS")" == *"--path-to-restore prod.sql"* ]]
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

@test "a restore from the store locks an archive directory of its own, and removes it" {
    # 1-jan-2027: with the container's, a download under way made the
    # night's copy fail, and a copy under way the download.
    container
    for op in restore-sql restore-full; do
        rm -f "$ARCHIVE"
        run bash "$SCRIPT" "$op" "$DIR" prod latest /tmp/out.zip
        [ "$status" -eq 0 ]
        [ "$(cat "$ARCHIVE")" = "$BOX/bkdl-archive" ]
        # Its temporary files too: the panel kills what a stopped job left
        # there, and could not tell them from the night's copy's.
        [ "$(cat "$ARCHIVE.tmp")" = "$BOX/bkdl-archive" ]
        [ ! -e "$BOX/bkdl-archive" ]
        # Where the backup is restored stays, for the package step.
        [ -d "$BOX/bkdl" ]
    done
}

@test "a restore that fails removes its archive directory and keeps its status" {
    container "exit 23"
    run bash "$SCRIPT" restore-full "$DIR" prod latest /tmp/out.zip
    [ "$status" -eq 23 ]
    [ "$(cat "$ARCHIVE")" = "$BOX/bkdl-archive" ]
    [ ! -e "$BOX/bkdl-archive" ]
}

@test "a restore whose job ended meanwhile leaves nothing when it ends" {
    # A stop ends the client and not duplicity, which goes on writing where
    # the panel has just removed what there was.
    container 'rm -rf "$BOX/bkdl" "$BOX/bkdl-archive"; mkdir -p "$BOX/bkdl/late"'
    run bash "$SCRIPT" restore-full "$DIR" prod latest /tmp/out.zip
    [ "$status" -eq 0 ]
    [ ! -e "$BOX/bkdl" ]
}

@test "a restore that was cut leaves nothing the next one reads" {
    container
    mkdir -p "$BOX/bkdl" "$BOX/bkdl-archive"
    : > "$BOX/bkdl/old"
    : > "$BOX/bkdl-archive/old"
    export RESTORES='ls "$BOX/bkdl-archive" > "$TMP_SEEN"' TMP_SEEN="$TMP/seen"
    run bash "$SCRIPT" restore-full "$DIR" prod latest /tmp/out.zip
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/seen")" = signatures ]
    [ ! -e "$BOX/bkdl/old" ]
}

@test "a restore is refused while an earlier one still runs in the container" {
    # A stopped job's goes on there: two at once would mix in one place.
    container
    mkdir -p "$BOX/bkdl" "$BOX/bkdl-archive"
    : > "$BOX/bkdl/of-the-first"
    exec 8> "$BOX/bkdl.lock"
    flock -n 8
    run bash "$SCRIPT" restore-full "$DIR" prod latest /tmp/out.zip
    exec 8>&-
    [ "$status" -eq 1 ]
    [[ "$output" == *"ERROR: an earlier download of this instance is still running"* ]]
    [ -e "$BOX/bkdl/of-the-first" ]
    [ -d "$BOX/bkdl-archive" ]
    # Nothing was asked of the store.
    [ "$(grep -c '^dup ' "$CALLS")" -eq 0 ]
}

@test "restore-full restores the whole tree, unfiltered" {
    run bash "$SCRIPT" restore-full "$DIR" prod latest /tmp/out.zip
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"dup restore --force"* ]]
    [[ "$(cat "$CALLS")" != *"--path-to-restore"* ]]
}

@test "'latest' omits the --time flag" {
    run bash "$SCRIPT" restore-sql "$DIR" prod latest /tmp/out.zip
    [[ "$(cat "$CALLS")" != *"--time"* ]]
}

@test "an explicit timestamp becomes a --time flag" {
    run bash "$SCRIPT" restore-sql "$DIR" prod 2026-03-19T02:00:00 /tmp/out.zip
    [[ "$(cat "$CALLS")" == *"--time 2026-03-19T02:00:00"* ]]
}

@test "package-sql copies the dump out and zips it" {
    run bash "$SCRIPT" package-sql "$DIR" prod "$TMPDIR_ARG" /tmp/out.zip
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"docker compose cp backup:/tmp/bkdl/prod.sql $TMPDIR_ARG/dump.sql"* ]]
    [[ "$(cat "$CALLS")" == *"zip -q -r /tmp/out.zip dump.sql"* ]]
    [[ "$output" == *"packaged /tmp/out.zip ("* ]]
    [ ! -d "$TMPDIR_ARG" ]
}

@test "package-sql cleans the container scratch dir" {
    run bash "$SCRIPT" package-sql "$DIR" prod "$TMPDIR_ARG" /tmp/out.zip
    [[ "$(cat "$CALLS")" == *"docker compose exec -T backup rm -rf /tmp/bkdl"* ]]
}

@test "package-full renames the dump and adds the filestore" {
    # Stand in for what `docker compose cp` would have dropped there.
    mkdir -p "$TMPDIR_ARG/odoo/filestore/prod"
    : > "$TMPDIR_ARG/prod.sql"
    run bash "$SCRIPT" package-full "$DIR" prod "$TMPDIR_ARG" /tmp/out.zip
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"docker compose cp backup:/tmp/bkdl/. $TMPDIR_ARG/"* ]]
    [[ "$(cat "$CALLS")" == *"zip -q -r /tmp/out.zip dump.sql filestore"* ]]
    [[ "$output" == *"packaged /tmp/out.zip ("* ]]
    [ ! -d "$TMPDIR_ARG" ]
}

@test "package-full survives an instance with no filestore" {
    # The filestore copy is best-effort: an instance that has none must
    # still produce an archive with the dump in it.
    mkdir -p "$TMPDIR_ARG"
    : > "$TMPDIR_ARG/prod.sql"
    run bash "$SCRIPT" package-full "$DIR" prod "$TMPDIR_ARG" /tmp/out.zip
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"zip -q -r /tmp/out.zip dump.sql filestore"* ]]
}

@test "package-sql says how many files it packaged" {
    mkdir -p "$TMPDIR_ARG"
    : > "$TMPDIR_ARG/dump.sql"
    run bash "$SCRIPT" package-sql "$DIR" prod "$TMPDIR_ARG" /tmp/out.zip
    [ "$status" -eq 0 ]
    [[ "$output" == *"packaged /tmp/out.zip (1 file, "* ]]
}

@test "package-full says how many files it packaged, the dump's with them" {
    mkdir -p "$TMPDIR_ARG/odoo/filestore/prod/ab" "$TMPDIR_ARG/odoo/filestore/prod/cd"
    : > "$TMPDIR_ARG/prod.sql"
    : > "$TMPDIR_ARG/odoo/filestore/prod/ab/one"
    : > "$TMPDIR_ARG/odoo/filestore/prod/cd/two"
    run bash "$SCRIPT" package-full "$DIR" prod "$TMPDIR_ARG" /tmp/out.zip
    [ "$status" -eq 0 ]
    [[ "$output" == *"packaged /tmp/out.zip (3 files, "* ]]
}

@test "package-full with no filestore counts the dump alone" {
    mkdir -p "$TMPDIR_ARG"
    : > "$TMPDIR_ARG/prod.sql"
    run bash "$SCRIPT" package-full "$DIR" prod "$TMPDIR_ARG" /tmp/out.zip
    [ "$status" -eq 0 ]
    [[ "$output" == *"packaged /tmp/out.zip (1 file, "* ]]
}

@test "a tilde instance directory resolves against HOME" {
    run bash "$SCRIPT" restore-sql "~/projects/inst" prod latest /tmp/out.zip
    [ "$status" -eq 0 ]
}

@test "a missing instance directory fails loudly" {
    run bash "$SCRIPT" restore-sql "$HOME/projects/gone" prod latest /tmp/out.zip
    [ "$status" -eq 1 ]
    [[ "$output" == *"instance directory not found"* ]]
}

@test "an unknown operation is refused" {
    run bash "$SCRIPT" explode "$DIR" prod
    [ "$status" -eq 1 ]
    [[ "$output" == *"unknown operation"* ]]
}

# ── handover: the archive a chained restore picks up ─────────────────

@test "a handover moves the archive into a new directory of its own, 0700" {
    mkdir -p "$TMP/job/out"
    printf 'PK' > "$TMP/job/out/backup.zip"
    run bash "$SCRIPT" handover "$DIR" "$TMP/job/out/backup.zip" "$TMP/handoff-x"
    [ "$status" -eq 0 ]
    [ "$(stat -c %a "$TMP/handoff-x")" = 700 ]
    [ "$(cat "$TMP/handoff-x/archive.zip")" = PK ]
    [ ! -e "$TMP/job/out/backup.zip" ]
}

@test "a handover refuses a link where the archive should be" {
    mkdir -p "$TMP/job/out"
    printf 'key' > "$TMP/secret"
    ln -s "$TMP/secret" "$TMP/job/out/backup.zip"
    run bash "$SCRIPT" handover "$DIR" "$TMP/job/out/backup.zip" "$TMP/handoff-x"
    [ "$status" -ne 0 ]
    [ ! -e "$TMP/handoff-x" ]
}

@test "a handover refuses a path something else holds" {
    mkdir -p "$TMP/job/out"
    printf 'PK' > "$TMP/job/out/backup.zip"
    ln -s "$TMP" "$TMP/handoff-x"
    run bash "$SCRIPT" handover "$DIR" "$TMP/job/out/backup.zip" "$TMP/handoff-x"
    [ "$status" -ne 0 ]
    [ -L "$TMP/handoff-x" ]
    [ -e "$TMP/job/out/backup.zip" ]
    rm -f "$TMP/handoff-x"
    printf 'other' > "$TMP/handoff-x"
    run bash "$SCRIPT" handover "$DIR" "$TMP/job/out/backup.zip" "$TMP/handoff-x"
    [ "$status" -ne 0 ]
    [ "$(cat "$TMP/handoff-x")" = other ]
}

@test "a handover replaces what an earlier attempt of the job left" {
    mkdir -p "$TMP/job/out" "$TMP/handoff-x"
    printf 'old' > "$TMP/handoff-x/archive.zip"
    printf 'PK' > "$TMP/job/out/backup.zip"
    run bash "$SCRIPT" handover "$DIR" "$TMP/job/out/backup.zip" "$TMP/handoff-x"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/handoff-x/archive.zip")" = PK ]
    [ "$(stat -c %a "$TMP/handoff-x")" = 700 ]
}

@test "a handover never prints where the handoff is" {
    # Named with the panel's secret so no other account knows it in
    # advance; the job log is read by others than the host's account.
    mkdir -p "$TMP/job/out"
    printf 'PK' > "$TMP/job/out/backup.zip"
    run bash "$SCRIPT" handover "$DIR" "$TMP/job/out/backup.zip" "$TMP/handoff-secretname"
    [ "$status" -eq 0 ]
    [[ "$output" != *secretname* ]]
    printf 'PK' > "$TMP/job/out/backup.zip"
    run bash "$SCRIPT" handover "$DIR" "$TMP/job/out/backup.zip" "$TMP/handoff-secretname"
    [ "$status" -eq 0 ]
    [[ "$output" != *secretname* ]]
    rm -rf "$TMP/handoff-secretname"
    ln -s "$TMP" "$TMP/handoff-secretname"
    run bash "$SCRIPT" handover "$DIR" "$TMP/job/out/backup.zip" "$TMP/handoff-secretname"
    [ "$status" -ne 0 ]
    [[ "$output" != *secretname* ]]
}

# ── room: nothing is written that would not leave the reserve free ────

@test "a package that leaves the reserve free goes ahead" {
    IC_RESERVE_BYTES=0 run bash "$SCRIPT" package-sql "$DIR" prod "$TMPDIR_ARG" /tmp/out.zip
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"docker compose exec -T backup du -sk /tmp/bkdl"* ]]
    [[ "$(cat "$CALLS")" == *"zip -q -r /tmp/out.zip dump.sql"* ]]
}

@test "a package the free disk cannot take is refused before any copy" {
    # 18-nov-2026: a download wrote the archive and its copies wherever
    # they landed, however little was free there.
    DU_KB=$(( 64 * 1024 * 1024 )) IC_RESERVE_BYTES=$(( 1 << 60 )) \
        run bash "$SCRIPT" package-full "$DIR" prod "$TMPDIR_ARG" /tmp/out.zip
    [ "$status" -eq 26 ]
    [[ "$output" == *"ERROR: Not enough free disk on the server for the backup of prod: it takes about 64.0 GiB"* ]]
    [[ "$output" == *"Nothing was downloaded"* ]]
    [[ "$(cat "$CALLS")" != *"docker compose cp"* ]]
    [[ "$(cat "$CALLS")" != *"zip "* ]]
}

@test "a package asked for no reserve measures nothing, as before" {
    run bash "$SCRIPT" package-sql "$DIR" prod "$TMPDIR_ARG" /tmp/out.zip
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" != *"du -sk"* ]]
    [[ "$(cat "$CALLS")" != *"docker info"* ]]
}

@test "a reserve that is not a number runs nothing" {
    IC_RESERVE_BYTES=5G run bash "$SCRIPT" package-sql "$DIR" prod "$TMPDIR_ARG" /tmp/out.zip
    [ "$status" -eq 1 ]
    [[ "$output" == *"IC_RESERVE_BYTES is not a number of bytes"* ]]
    [[ "$(cat "$CALLS")" != *"docker compose cp"* ]]
}

@test "package-full moves the filestore rather than copying it" {
    mkdir -p "$TMPDIR_ARG/odoo/filestore/prod/ab"
    : > "$TMPDIR_ARG/prod.sql"
    printf 'x' > "$TMPDIR_ARG/odoo/filestore/prod/ab/file"
    run bash -x "$SCRIPT" package-full "$DIR" prod "$TMPDIR_ARG" /tmp/out.zip
    [ "$status" -eq 0 ]
    [[ "$output" == *"mv odoo/filestore/prod filestore"* ]]
    [[ "$output" != *"cp -R"* ]]
}

# Stub, in $TMP/ctr, what the room check runs in the dump's container:
# ``psql`` prints $1 as the database's size.
room_stubs() {
    mkdir -p "$TMP/ctr"
    printf '#!/usr/bin/env bash\necho %s\n' "$1" > "$TMP/ctr/psql"
    chmod +x "$TMP/ctr/psql"
}

@test "a live dump measures the database in its container, after the wait" {
    mkdir -p "$TMP/job"
    IC_RESERVE_BYTES=0 run bash "$SCRIPT" live-dump "$DIR" prod "$TMP/job/out.zip" all
    [ "$status" -eq 0 ]
    # The wait's program runs the room check's, which runs the dump.
    [[ "$(cat "$CALLS")" == *" live-dump bash -c "* ]]
    [[ "$(cat "$CALLS")" == *" room prod all "*" 0 click-odoo-backupdb --filestore prod /host-tmp/out.zip"* ]]
    grep -q 'pg_database_size(current_database())' "$INNER"
}

@test "a live dump the free disk cannot take is refused in its container" {
    mkdir -p "$TMP/job"
    IC_RESERVE_BYTES=0 run bash "$SCRIPT" live-dump "$DIR" prod "$TMP/job/out.zip" db
    [ "$status" -eq 0 ]
    disks="$(stat -c %d "$TMP/job") $(df -B1 --output=avail "$TMP/job" | tail -n 1 | tr -d ' ')"
    room_stubs $(( 1 << 40 ))
    run env PATH="$TMP/ctr:$PATH" bash -c "$(cat "$INNER")" room prod db $disks $disks 0 echo dumped
    [ "$status" -eq 26 ]
    [[ "$output" == *"Not enough free disk on the server for the backup of prod: it takes about 1024.0 GiB"* ]]
    [[ "$output" != *"dumped"* ]]
    room_stubs 1024
    run env PATH="$TMP/ctr:$PATH" bash -c "$(cat "$INNER")" room prod db $disks $disks 0 echo dumped
    [ "$status" -eq 0 ]
    [ "$output" = "dumped" ]
}

@test "a live dump whose database cannot be measured dumps nothing" {
    IC_RESERVE_BYTES=0 run bash "$SCRIPT" live-dump "$DIR" prod "$TMP/out.zip" db
    room_stubs ""
    run env PATH="$TMP/ctr:$PATH" bash -c "$(cat "$INNER")" room prod db 1 1 1 1 0 echo DUMP-RAN
    [ "$status" -eq 1 ]
    [[ "$output" == *"could not measure the database prod"* ]]
    [[ "$output" != *"DUMP-RAN"* ]]
}

@test "on two disks each keeps the reserve" {
    source_fns() {
        eval "$(sed -n '/^gib() {/,/^}/p;/^bkdl_fits() {/,/^}/p' "$SCRIPT")"
    }
    source_fns
    # The archive's disk short of its reserve.
    run bkdl_fits 1 $(( 6 << 30 )) 2 $(( 100 << 30 )) $(( 5 << 30 )) 2 0 $(( 1 << 30 )) "x"
    [ "$status" -eq 1 ]
    [[ "$output" == *"needs 7.0 GiB free"* ]]
    run bkdl_fits 1 $(( 7 << 30 )) 2 $(( 100 << 30 )) $(( 5 << 30 )) 2 0 $(( 1 << 30 )) "x"
    [ "$status" -eq 0 ]
    # Docker's disk short of its own.
    run bkdl_fits 1 $(( 100 << 30 )) 2 $(( 5 << 30 )) $(( 5 << 30 )) 1 1 $(( 1 << 30 )) "x"
    [ "$status" -eq 1 ]
    [[ "$output" == *"for x, on the disk of the instances"* ]]
    # One disk: both copies and the reserve there.
    run bkdl_fits 1 $(( 7 << 30 )) 1 $(( 7 << 30 )) $(( 5 << 30 )) 1 1 $(( 1 << 30 )) "x"
    [ "$status" -eq 0 ]
    run bkdl_fits 1 $(( 7 << 30 )) 1 $(( 6 << 30 )) $(( 5 << 30 )) 1 1 $(( 1 << 30 )) "x"
    [ "$status" -eq 1 ]
}

# ── room: a restore from the store, before the store sends anything ───

@test "a restore from the store the free disk can take goes ahead" {
    mkdir -p "$TMP/job"
    IC_RESERVE_BYTES=0 run bash "$SCRIPT" restore-full "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 0 ]
    # The database and its files, measured in the backup container, then
    # the restore.
    [[ "$(cat "$CALLS")" == *"docker compose exec -T backup psql -tA -d prod -c SELECT pg_database_size(current_database())"* ]]
    [[ "$(cat "$CALLS")" == *'d="$SRC/odoo/filestore/$1"'*" files prod"* ]]
    [[ "$(cat "$CALLS")" == *"dup restore --force"* ]]
    # It is first asked of ``pg_database`` whether the database accepts
    # connections, stopping at a failed query.
    [[ "$(cat "$CALLS")" == *"docker compose exec -T backup psql -tA -d postgres -v ON_ERROR_STOP=1 -v n=prod"* ]]
    [ "$(grep -n 'pg_database_size' "$CALLS" | cut -d: -f1)" -lt "$(grep -n 'dup restore' "$CALLS" | cut -d: -f1)" ]
}

@test "a restore from the store the free disk cannot take restores nothing" {
    # 19-nov-2026: the store wrote the whole backup on Docker's disk,
    # however little was free there; only its packaging measured.
    mkdir -p "$TMP/job"
    for op in restore-sql restore-full; do
        : > "$CALLS"
        DB_SIZE=$(( 64 << 30 )) IC_RESERVE_BYTES=$(( 1 << 60 )) \
            run bash "$SCRIPT" "$op" "$DIR" prod latest "$TMP/job/backup.zip"
        [ "$status" -eq 26 ]
        [[ "$output" == *"ERROR: Not enough free disk on the server for the backup of prod: it takes about 64.0 GiB"* ]]
        [[ "$(cat "$CALLS")" != *"dup restore"* ]]
        [[ "$(cat "$CALLS")" != *"rm -rf /tmp/bkdl"* ]]
    done
}

@test "a restore from the store counts the restore and its packaging" {
    # One disk: the backup on Docker's, then its copy and the archive
    # where the package lands, and the reserve. ``df`` says 20 GiB free.
    mkdir -p "$TMP/job"
    printf '#!/usr/bin/env bash\necho Avail\necho %s\n' $(( 20 << 30 )) > "$TMP/bin/df"
    chmod +x "$TMP/bin/df"
    DB_SIZE=$(( 5 << 30 )) IC_RESERVE_BYTES=$(( 5 << 30 )) \
        run bash "$SCRIPT" restore-sql "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 0 ]
    : > "$CALLS"
    DB_SIZE=$(( (5 << 30) + 1 )) IC_RESERVE_BYTES=$(( 5 << 30 )) \
        run bash "$SCRIPT" restore-sql "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 26 ]
    [[ "$output" == *"the download needs 20.0 GiB free"* ]]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
}

@test "a restore from the store counts the copies its caller makes after it" {
    # The neutralized copy loads and dumps the backup on Docker's disk: four
    # copies there, two where the package lands, and the reserve.
    mkdir -p "$TMP/job"
    printf '#!/usr/bin/env bash\necho Avail\necho %s\n' $(( 35 << 30 )) > "$TMP/bin/df"
    chmod +x "$TMP/bin/df"
    DU_KB=0 IC_DOCKER_COPIES=4 DB_SIZE=$(( 5 << 30 )) IC_RESERVE_BYTES=$(( 5 << 30 )) \
        run bash "$SCRIPT" restore-full "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 0 ]
    : > "$CALLS"
    DU_KB=0 IC_DOCKER_COPIES=4 DB_SIZE=$(( (5 << 30) + 1 )) IC_RESERVE_BYTES=$(( 5 << 30 )) \
        run bash "$SCRIPT" restore-full "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 26 ]
    [[ "$output" == *"the download needs 35.0 GiB free"* ]]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
    IC_DOCKER_COPIES=many run bash "$SCRIPT" restore-full "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 1 ]
}

@test "a restore whose database cannot be measured restores nothing" {
    mkdir -p "$TMP/job"
    : > "$DB_SIZE_FAIL"
    IC_RESERVE_BYTES=0 run bash "$SCRIPT" restore-sql "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 1 ]
    [[ "$output" == *"could not measure the database prod: nothing was restored"* ]]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
    rm -f "$DB_SIZE_FAIL"
    DB_SIZE=many IC_RESERVE_BYTES=0 run bash "$SCRIPT" restore-sql "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 1 ]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
}

# ── room: a database that is not there, or is the empty one a failed restore left ────────────────────────────

@test "a restore of a database that is gone counts the size the panel last read" {
    mkdir -p "$TMP/job"
    : > "$DB_GONE"
    printf '#!/usr/bin/env bash\necho Avail\necho %s\n' $(( 20 << 30 )) > "$TMP/bin/df"
    chmod +x "$TMP/bin/df"
    # One disk: the backup on Docker's, its copy and the archive where the
    # package lands, and the reserve.
    IC_LAST_DB_BYTES=$(( 5 << 30 )) IC_RESERVE_BYTES=$(( 5 << 30 )) \
        run bash "$SCRIPT" restore-sql "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"dup restore"* ]]
    [[ "$(cat "$CALLS")" != *"pg_database_size"* ]]
    : > "$CALLS"
    IC_LAST_DB_BYTES=$(( (5 << 30) + 1 )) IC_RESERVE_BYTES=$(( 5 << 30 )) \
        run bash "$SCRIPT" restore-sql "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 26 ]
    [[ "$output" == *"the download needs 20.0 GiB free"* ]]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
}

@test "a restore with files of a database that is gone counts the larger of the files it finds and the panel's" {
    mkdir -p "$TMP/job"
    : > "$DB_GONE"
    printf '#!/usr/bin/env bash\necho Avail\necho %s\n' $(( 20 << 30 )) > "$TMP/bin/df"
    chmod +x "$TMP/bin/df"
    # 2 GiB of database and 3 GiB of files: 5 GiB, as above.
    DU_KB=0 IC_LAST_DB_BYTES=$(( 2 << 30 )) IC_LAST_FILES_BYTES=$(( 3 << 30 )) \
        IC_RESERVE_BYTES=$(( 5 << 30 )) \
        run bash "$SCRIPT" restore-full "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 0 ]
    : > "$CALLS"
    DU_KB=0 IC_LAST_DB_BYTES=$(( 2 << 30 )) IC_LAST_FILES_BYTES=$(( (3 << 30) + 1024 )) \
        IC_RESERVE_BYTES=$(( 5 << 30 )) \
        run bash "$SCRIPT" restore-full "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 26 ]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
    # The files still there count too, when they are the larger.
    : > "$CALLS"
    DU_KB=$(( 3 * 1024 * 1024 + 1 )) IC_LAST_DB_BYTES=$(( 2 << 30 )) IC_LAST_FILES_BYTES=0 \
        IC_RESERVE_BYTES=$(( 5 << 30 )) \
        run bash "$SCRIPT" restore-full "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 26 ]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
}

@test "a restore of a database that is gone, with no size the panel read, restores nothing" {
    mkdir -p "$TMP/job"
    : > "$DB_GONE"
    : > "$CALLS"
    IC_RESERVE_BYTES=0 run bash "$SCRIPT" restore-sql "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 26 ]
    [[ "$output" == *"the database prod is not on the server, or a failed restore left it empty, and the panel has no earlier reading of its size. Nothing was downloaded."* ]]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
    # With files asked for, the size of the files is needed too.
    IC_LAST_DB_BYTES=1 IC_RESERVE_BYTES=0 \
        run bash "$SCRIPT" restore-full "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 26 ]
    [[ "$output" == *"no earlier reading of the size of its files"* ]]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
}

@test "a restore of the empty database a failed restore left counts the size the panel last read" {
    mkdir -p "$TMP/job"
    : > "$DB_LOCKED"
    printf '#!/usr/bin/env bash\necho Avail\necho %s\n' $(( 20 << 30 )) > "$TMP/bin/df"
    chmod +x "$TMP/bin/df"
    # The locked database would measure as an empty one: not asked its size.
    for op in restore-sql restore-full; do
        : > "$CALLS"
        DU_KB=0 IC_LAST_DB_BYTES=$(( 2 << 30 )) IC_LAST_FILES_BYTES=$(( 3 << 30 )) \
            IC_RESERVE_BYTES=$(( 5 << 30 )) \
            run bash "$SCRIPT" "$op" "$DIR" prod latest "$TMP/job/backup.zip"
        [ "$status" -eq 0 ]
        [[ "$(cat "$CALLS")" == *"dup restore"* ]]
        [[ "$(cat "$CALLS")" != *"pg_database_size"* ]]
    done
    # The size the panel read is what is counted, not the empty database's.
    : > "$CALLS"
    IC_LAST_DB_BYTES=$(( (5 << 30) + 1 )) IC_RESERVE_BYTES=$(( 5 << 30 )) \
        run bash "$SCRIPT" restore-sql "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 26 ]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
}

@test "a restore of the empty database a failed restore left, with no size the panel read, restores nothing" {
    mkdir -p "$TMP/job"
    : > "$DB_LOCKED"
    IC_RESERVE_BYTES=0 run bash "$SCRIPT" restore-sql "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 26 ]
    [[ "$output" == *"the database prod is not on the server, or a failed restore left it empty, and the panel has no earlier reading of its size. Nothing was downloaded."* ]]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
    [[ "$(cat "$CALLS")" != *"pg_database_size"* ]]
    IC_LAST_DB_BYTES=1 IC_RESERVE_BYTES=0 \
        run bash "$SCRIPT" restore-full "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 26 ]
    [[ "$output" == *"no earlier reading of the size of its files"* ]]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
}

@test "a restore whose answer about the database is neither t nor f nor empty restores nothing" {
    mkdir -p "$TMP/job"
    : > "$DB_ODD"
    IC_LAST_DB_BYTES=1 IC_RESERVE_BYTES=0 \
        run bash "$SCRIPT" restore-sql "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 1 ]
    [[ "$output" == *"could not tell whether the database prod exists: nothing was restored"* ]]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
}

@test "what a restore of a gone database gave back is still refused, and removed, when it does not fit" {
    mkdir -p "$TMP/job"
    : > "$DB_GONE"
    IC_LAST_DB_BYTES=1 IC_RESERVE_BYTES=0 \
        run bash "$SCRIPT" restore-sql "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"dup restore"* ]]
    : > "$CALLS"
    DU_KB=$(( 64 * 1024 * 1024 )) IC_RESERVE_BYTES=$(( 1 << 60 )) \
        run bash "$SCRIPT" package-sql "$DIR" prod "$TMPDIR_ARG" "$TMP/job/backup.zip"
    [ "$status" -eq 26 ]
    [[ "$(cat "$CALLS")" == *"docker compose exec -T backup rm -rf /tmp/bkdl"* ]]
    [[ "$(cat "$CALLS")" != *"zip "* ]]
}

@test "a restore whose server cannot be asked whether the database exists restores nothing" {
    mkdir -p "$TMP/job"
    : > "$DB_ASK_FAIL"
    IC_LAST_DB_BYTES=1 IC_RESERVE_BYTES=0 \
        run bash "$SCRIPT" restore-sql "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 1 ]
    [[ "$output" == *"could not tell whether the database prod exists: nothing was restored"* ]]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
}

@test "a database that exists is measured, whatever size the panel read" {
    mkdir -p "$TMP/job"
    DB_SIZE=$(( 64 << 30 )) IC_LAST_DB_BYTES=1 IC_RESERVE_BYTES=$(( 1 << 60 )) \
        run bash "$SCRIPT" restore-sql "$DIR" prod latest "$TMP/job/backup.zip"
    [ "$status" -eq 26 ]
    [[ "$output" == *"it takes about 64.0 GiB"* ]]
    [[ "$(cat "$CALLS")" == *"-d postgres"* ]]
    [[ "$(cat "$CALLS")" != *"dup restore"* ]]
}

@test "a restore from the store asked for no reserve measures nothing, as before" {
    run bash "$SCRIPT" restore-full "$DIR" prod latest /tmp/out.zip
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" != *"psql"* ]]
    [[ "$(cat "$CALLS")" != *"docker info"* ]]
}

@test "a package refused for want of room removes what the store gave back" {
    DU_KB=$(( 64 * 1024 * 1024 )) IC_RESERVE_BYTES=$(( 1 << 60 )) \
        run bash "$SCRIPT" package-sql "$DIR" prod "$TMPDIR_ARG" /tmp/out.zip
    [ "$status" -eq 26 ]
    [[ "$(cat "$CALLS")" == *"docker compose exec -T backup rm -rf /tmp/bkdl"* ]]
    [[ "$(cat "$CALLS")" != *"zip "* ]]
}

# ── serve and unserve: the instance's server serves a backup ─────────

# serve_fixture: a handoff of this account's with its archive, a file of
# labels, a file of the address, and a ``docker`` that records its
# arguments. RUN_FAIL makes ``run`` fail quoting its arguments on two
# lines, as Docker's errors quote a mount and end with a hint; EXEC_FAIL
# keeps the file from answering; KILL_FAIL has ``kill`` find no
# container. ``curl`` answers the proxy's way to the file server: it
# fails the number of times ROUTE_MISSES holds, then prints what
# ROUTE_BODY holds (the generation's first part); ``sleep`` returns at
# once, recorded.
serve_fixture() {
    HANDOFF="$TMP/.incubacloud-handoff-0123456789abcdef"
    mkdir -m 700 "$HANDOFF"
    printf 'PK' > "$HANDOFF/archive.zip"
    chmod 0644 "$HANDOFF/archive.zip"
    LABELS="$TMP/labels"
    printf 'traefik.enable=true\n' > "$LABELS"
    CRED="$(printf 'c%.0s' {1..64})"
    ADDRESS="/.incubacloud/dl/0123456789abcdef/$CRED/archive.zip"
    PATHFILE="$TMP/download.path"
    printf '%s\n' "$ADDRESS" > "$PATHFILE"
    chmod 0600 "$PATHFILE"
    NAME="ic-dl-0123456789abcdef"
    IMAGE="nginxinc/nginx-unprivileged:stable-alpine@sha256:$(printf 'f%.0s' {1..64})"
    cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
echo "docker $*" >> "$CALLS"
case "$1" in
    run) if [ -e "$RUN_FAIL" ]; then
             printf 'docker: Error response from daemon: %s\nSee '"'"'docker run --help'"'"'.\n' "$*" >&2
             exit 125
         fi
         echo 0123abcd ;;
    exec) [ ! -e "$EXEC_FAIL" ] || exit 1 ;;
    kill) [ ! -e "$KILL_FAIL" ] || exit 1 ;;
esac
exit 0
STUB
    cat > "$TMP/bin/curl" <<'STUB'
#!/usr/bin/env bash
echo "curl $*" >> "$CALLS"
n="$(cat "$ROUTE_MISSES")"
if [ "$n" -gt 0 ]; then
    echo $((n - 1)) > "$ROUTE_MISSES"
    exit 22
fi
cat "$ROUTE_BODY"
STUB
    printf '#!/usr/bin/env bash\necho "sleep $*" >> "$CALLS"\n' > "$TMP/bin/sleep"
    chmod +x "$TMP/bin/docker" "$TMP/bin/sleep" "$TMP/bin/curl"
    export RUN_FAIL="$TMP/run_fail" EXEC_FAIL="$TMP/exec_fail" KILL_FAIL="$TMP/kill_fail"
    export ROUTE_MISSES="$TMP/route_misses" ROUTE_BODY="$TMP/route_body"
    echo 0 > "$ROUTE_MISSES"
    printf '0123456789abcdef\n' > "$ROUTE_BODY"
}

# serve: run ``serve`` on the fixture, for two hours and six of grace.
serve() {
    run bash "$SCRIPT" serve "$HANDOFF" "$NAME" "$IMAGE" "$PATHFILE" 7200 21600 "$LABELS"
}

@test "serve starts the pinned image as this account, read only, with no capability" {
    serve_fixture
    serve
    [ "$status" -eq 0 ]
    calls="$(cat "$CALLS")"
    [[ "$calls" == *"docker run -d --rm --init --name $NAME "* ]]
    [[ "$calls" == *"--network inverseproxy_shared "* ]]
    [[ "$calls" == *"--user $(id -u):$(id -g) --read-only --tmpfs /tmp:size=16m,mode=1777 "* ]]
    [[ "$calls" == *"--cap-drop ALL --security-opt no-new-privileges "* ]]
    [[ "$calls" == *"--memory 128m --pids-limit 64 --log-driver none "* ]]
    [[ "$calls" == *"--label-file $LABELS "* ]]
    [[ "$calls" == *"-v $HANDOFF/nginx.conf:/etc/nginx/nginx.conf:ro -v $HANDOFF:/srv/dl:ro "* ]]
    [[ "$calls" == *"$IMAGE timeout -s QUIT -k 21600 7200 nginx -g daemon off;"* ]]
    [[ "$calls" == *"docker exec $NAME wget -q --spider http://127.0.0.1:8081/archive.zip"* ]]
    [ "$(stat -c %a "$HANDOFF/archive.zip")" = 400 ]
    [ "$(stat -c %a "$HANDOFF/nginx.conf")" = 400 ]
    grep -qF "location = $ADDRESS {" "$HANDOFF/nginx.conf"
    grep -qF 'alias /srv/dl/archive.zip;' "$HANDOFF/nginx.conf"
    grep -qF 'listen 127.0.0.1:8081;' "$HANDOFF/nginx.conf"
    grep -q 'location / {' "$HANDOFF/nginx.conf"
    grep -q 'max_ranges 1;' "$HANDOFF/nginx.conf"
    grep -qF 'location = /.incubacloud/dl/0123456789abcdef/ready {' "$HANDOFF/nginx.conf"
    grep -qF 'return 200 "0123456789abcdef\n";' "$HANDOFF/nginx.conf"
    [[ "$output" == *"the file server answers"* ]]
    [[ "$output" != *"$HANDOFF"* ]]
    [[ "$output" != *"$CRED"* ]]
}

@test "serve puts the credential in no command, mount nor label" {
    serve_fixture
    serve
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" != *"$CRED"* ]]
    grep -q '^curl ' "$CALLS"
    [ "$(grep '^curl ' "$CALLS" | grep -c "$CRED")" -eq 0 ]
    [ "$(grep -c "$CRED" "$HANDOFF/nginx.conf")" -eq 1 ]
}

@test "serve refuses an address the panel does not make, or another generation's" {
    serve_fixture
    for address in \
            "/.incubacloud/dl/$CRED/archive.zip" \
            "/.incubacloud/dl/fedcba9876543210/$CRED/archive.zip" \
            "/.incubacloud/dl/0123456789abcdef/$CRED/archive.zip; }" \
            "/.incubacloud/dl/0123456789abcdef/$CRED/other.zip" \
            ""; do
        printf '%s\n' "$address" > "$PATHFILE"
        serve
        [ "$status" -eq 1 ]
        [[ "$output" == *"the file's address is not one the panel makes"* ]]
        [[ "$output" != *"$CRED"* ]]
    done
    rm "$PATHFILE"
    printf '%s\n' "$ADDRESS" > "$TMP/real.path"
    ln -s "$TMP/real.path" "$PATHFILE"
    serve
    [ "$status" -eq 1 ]
    [[ "$output" == *"no file of the address"* ]]
    [[ "$(cat "$CALLS")" != *"docker run"* ]]
}

@test "serve waits until the proxy routes to the file server" {
    serve_fixture
    echo 2 > "$ROUTE_MISSES"
    serve
    [ "$status" -eq 0 ]
    [[ "$output" == *"the proxy routes to it"* ]]
    [ "$(grep -cF 'curl -fsS --max-time 2 http://127.0.0.1:8082/.incubacloud/dl/0123456789abcdef/ready' "$CALLS")" -eq 3 ]
    [ "$(grep -c '^sleep 1$' "$CALLS")" -eq 2 ]
    [[ "$(cat "$CALLS")" != *"docker rm"* ]]
}

@test "serve whose proxy never routes to it removes the container and ends with 27" {
    serve_fixture
    echo 100 > "$ROUTE_MISSES"
    IC_ROUTER_WAIT=4 serve
    [ "$status" -eq 27 ]
    [ "$(grep -c '^curl ' "$CALLS")" -eq 4 ]
    [[ "$(cat "$CALLS")" == *"docker rm -f $NAME"* ]]
    [[ "$output" == *"the proxy did not route to the file server within 4s: it was removed"* ]]
    [[ "$output" != *"the proxy routes to it"* ]]
    [[ "$output" != *"$CRED"* ]]
    [[ "$output" != *"$HANDOFF"* ]]
    # A configuration the proxy reloaded for someone else's change, or
    # anything else that answers there, is not this file server.
    : > "$CALLS"
    echo 0 > "$ROUTE_MISSES"
    printf 'fedcba9876543210\n' > "$ROUTE_BODY"
    IC_ROUTER_WAIT=4 serve
    [ "$status" -eq 27 ]
    [ "$(grep -c '^curl ' "$CALLS")" -eq 4 ]
    [[ "$(cat "$CALLS")" == *"docker rm -f $NAME"* ]]
}

@test "serve refuses a link, a link for an archive, another directory or a floating image" {
    serve_fixture
    ln -s "$HANDOFF" "$TMP/.incubacloud-handoff-link"
    run bash "$SCRIPT" serve "$TMP/.incubacloud-handoff-link" "$NAME" "$IMAGE" "$PATHFILE" 7200 21600 "$LABELS"
    [ "$status" -eq 1 ]
    mkdir -m 700 "$TMP/elsewhere"
    run bash "$SCRIPT" serve "$TMP/elsewhere" "$NAME" "$IMAGE" "$PATHFILE" 7200 21600 "$LABELS"
    [ "$status" -eq 1 ]
    run bash "$SCRIPT" serve "$HANDOFF" "$NAME" nginxinc/nginx-unprivileged:stable-alpine "$PATHFILE" 7200 21600 "$LABELS"
    [ "$status" -eq 1 ]
    mv "$HANDOFF/archive.zip" "$TMP/real.zip"
    ln -s "$TMP/real.zip" "$HANDOFF/archive.zip"
    serve
    [ "$status" -eq 1 ]
    [[ "$output" == *"no regular archive to serve"* ]]
    [[ "$(cat "$CALLS")" != *"docker run"* ]]
}

@test "serve whose file never answers removes the container and ends with 27" {
    serve_fixture
    : > "$EXEC_FAIL"
    IC_SERVE_WAIT=3 serve
    [ "$status" -eq 27 ]
    [ "$(grep -c "docker exec $NAME" "$CALLS")" -eq 3 ]
    [[ "$(cat "$CALLS")" == *"docker rm -f $NAME"* ]]
    [[ "$output" == *"the file server did not answer within 3s"* ]]
    [[ "$output" != *"$CRED"* ]]
}

@test "serve whose container does not start says so without the paths" {
    serve_fixture
    : > "$RUN_FAIL"
    serve
    [ "$status" -eq 27 ]
    [[ "$output" == *"the file server did not start: docker: Error response from daemon"* ]]
    # One line: Docker's closing hint does not take the job log's last.
    [ "${#lines[@]}" -eq 1 ]
    [[ "${lines[0]}" == *"Error response from daemon"*"See 'docker run --help'."* ]]
    [[ "$output" != *"$CRED"* ]]
    [[ "$output" != *"$HANDOFF"* ]]
    [[ "$(cat "$CALLS")" != *"docker exec"* ]]
}

@test "unserve stops the server with QUIT and removes the directory" {
    serve_fixture
    run bash "$SCRIPT" unserve "$NAME" "$HANDOFF"
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"docker kill -s QUIT $NAME"* ]]
    [ ! -e "$HANDOFF" ]
}

@test "unserve with the container gone, or the directory, does as well" {
    serve_fixture
    : > "$KILL_FAIL"
    run bash "$SCRIPT" unserve "$NAME" "$HANDOFF"
    [ "$status" -eq 0 ]
    [[ "$output" == *"no file server was running"* ]]
    [ ! -e "$HANDOFF" ]
    run bash "$SCRIPT" unserve "$NAME" "$HANDOFF"
    [ "$status" -eq 0 ]
    [[ "$output" == *"already gone"* ]]
}

@test "unserve puts the archive back when the panel keeps it instead" {
    serve_fixture
    mkdir -p "$TMP/job"
    run bash "$SCRIPT" unserve "$NAME" "$HANDOFF" "$TMP/job/backup.zip"
    [ "$status" -eq 0 ]
    [ "$(cat "$TMP/job/backup.zip")" = PK ]
    [ ! -e "$HANDOFF" ]
}

@test "unserve with something where the archive goes back removes nothing" {
    serve_fixture
    mkdir -p "$TMP/job"
    printf 'half' > "$TMP/job/backup.zip"
    run bash "$SCRIPT" unserve "$NAME" "$HANDOFF" "$TMP/job/backup.zip"
    [ "$status" -eq 1 ]
    [[ "$output" == *"something is where the archive goes back: nothing removed"* ]]
    [[ "$output" != *"$HANDOFF"* ]]
    [[ "$output" != *"$TMP/job"* ]]
    [ "$(cat "$TMP/job/backup.zip")" = half ]
    [ -d "$HANDOFF" ]
    [ "$(cat "$HANDOFF/archive.zip")" = PK ]
}

@test "unserve keeps both when something takes the archive's place during the move" {
    serve_fixture
    mkdir -p "$TMP/job"
    real_mv="$(command -v mv)"
    cat > "$TMP/bin/mv" <<STUB
#!/bin/bash
printf 'late' > "$TMP/job/backup.zip"
exec "$real_mv" "\$@"
STUB
    chmod +x "$TMP/bin/mv"
    run bash "$SCRIPT" unserve "$NAME" "$HANDOFF" "$TMP/job/backup.zip"
    rm -f "$TMP/bin/mv"
    [ "$status" -eq 1 ]
    [[ "$output" == *"something took the archive's place while it went back: nothing removed"* ]]
    [[ "$output" != *"$HANDOFF"* ]]
    [[ "$output" != *"$TMP/job"* ]]
    [ "$(cat "$TMP/job/backup.zip")" = late ]
    [ -d "$HANDOFF" ]
    [ "$(cat "$HANDOFF/archive.zip")" = PK ]
}

@test "unserve refuses another directory and a link" {
    serve_fixture
    mkdir "$TMP/elsewhere"
    run bash "$SCRIPT" unserve "$NAME" "$TMP/elsewhere"
    [ "$status" -eq 1 ]
    [ -d "$TMP/elsewhere" ]
    ln -s "$TMP/elsewhere" "$TMP/.incubacloud-handoff-link"
    run bash "$SCRIPT" unserve "$NAME" "$TMP/.incubacloud-handoff-link"
    [ "$status" -eq 1 ]
    [ -d "$TMP/elsewhere" ]
}

@test "serve refuses a time that is not a number, though the other is" {
    serve_fixture
    run bash "$SCRIPT" serve "$HANDOFF" "$NAME" "$IMAGE" "$PATHFILE" "" 21600 "$LABELS"
    [ "$status" -eq 1 ]
    run bash "$SCRIPT" serve "$HANDOFF" "$NAME" "$IMAGE" "$PATHFILE" 7200 "" "$LABELS"
    [ "$status" -eq 1 ]
    [[ "$output" == *"the times are not numbers of seconds"* ]]
    [[ "$(cat "$CALLS")" != *"docker run"* ]]
}

@test "serve and unserve refuse a handoff's directory that is not absolute" {
    serve_fixture
    cd "$TMP"
    run bash "$SCRIPT" serve "$(basename "$HANDOFF")" "$NAME" "$IMAGE" "$PATHFILE" 7200 21600 "$LABELS"
    [ "$status" -eq 1 ]
    [[ "$(cat "$CALLS")" != *"docker run"* ]]
    run bash "$SCRIPT" unserve "$NAME" "$(basename "$HANDOFF")"
    [ "$status" -eq 1 ]
    [ -d "$HANDOFF" ]
}

@test "unserve refuses a place for the archive that is not absolute" {
    serve_fixture
    run bash "$SCRIPT" unserve "$NAME" "$HANDOFF" "job/backup.zip"
    [ "$status" -eq 1 ]
    [[ "$output" == *"not absolute"* ]]
    [[ "$(cat "$CALLS")" != *"docker kill"* ]]
    [ -f "$HANDOFF/archive.zip" ]
}
