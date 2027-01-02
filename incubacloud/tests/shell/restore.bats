#!/usr/bin/env bats
# Tests for scripts/restore.sh — restore a doodba DB from an uploaded
# zip. ``docker`` and ``sudo`` are stubbed to record their argv.

setup() {
    SCRIPT="${BATS_TEST_DIRNAME}/../../scripts/restore.sh"
    TMP="$(mktemp -d)"
    export HOME="$TMP/home"
    DIR="$HOME/projects/inst"
    mkdir -p "$DIR"
    ZIP="$TMP/restore.zip"
    : > "$ZIP"

    mkdir -p "$TMP/bin"
    export CALLS="$TMP/calls"
    : > "$CALLS"
    export STUB_DIR="$TMP"
    # docker: id -u prints a fake container UID; everything else records.
    # The database's oid answers OID_BEFORE on its first read, with
    # ALLOW_BEFORE (t by default) for whether it takes connections, and
    # OID_AFTER on the next ones, which AFTER_FAILS fails; ALLOWCONN is
    # what ensure-connect's probe reads, PROBE_FAILS fails it; LOAD_OUTPUT and LOAD_STATUS are what the
    # load prints and ends with, SQL_FAILS fails the panel's SQL
    # neutralization, DROP_FAILS the removal of a database. CHECK_OUTPUT
    # and CHECK_STATUS are what the check of the archive answers (the
    # program itself: check_archive.bats), CHECK_STARTED makes it last.
    # The backup container runs with BACKUP_RUNS, its restore's mark at MARK;
    # a load leaves ``marked`` when it finds a fresh one, and ages it, as
    # hours do; the check of the archive does the same with ``read_marked``.
    # DB_LOG is the file the log of the database server is read from once the
    # load began, after the line of what the load's psql runs first, which
    # LOG_ROTATED leaves out; LOG_FAILS is the daemon that keeps none, NO_DB a
    # server without a container; a load writes what its psql reads first to
    # ``psqlrc``; MODULES is what the count of Odoo's modules answers (41 by
    # default, empty without the table), MODULES_FAILS fails it.
    export MARK="$TMP/mark"
    cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
echo "docker $*" >> "$CALLS"
case "$*" in
    "compose ps -a -q db") [ -n "${NO_DB:-}" ] || echo db0 ;;
    "logs --since "*" db0")
        [ -z "${LOG_FAILS:-}" ] || { echo 'Error response from daemon: configured logging driver does not support reading' >&2; exit 1; }
        [ -n "${LOG_ROTATED:-}" ] || printf '2027-01-01 17:12:46.098 GMT [158] %s\n' \
            'ERROR:  42703: column "incubacloud_load_check" does not exist at character 8' \
            'STATEMENT:  SELECT incubacloud_load_check;' >&2
        [ -z "${DB_LOG:-}" ] || cat "$DB_LOG" >&2 ;;
    *"FROM public.ir_module_module"*)
        [ -z "${MODULES_FAILS:-}" ] || { echo 'psql: error: connection refused' >&2; exit 2; }
        [ -z "${MODULES-41}" ] || echo "${MODULES-41}" ;;
    *" exec -T backup "*)
        [ -n "${BACKUP_RUNS:-}" ] || { echo 'service "backup" is not running' >&2; exit 1; }
        while [ "$1" != backup ]; do shift; done
        shift
        exec "${@//\/tmp\/ic-restore-mark/$MARK}" ;;
    *" odoo python -c "*)
        if [ -n "$(find "$MARK" -mmin -5 2>/dev/null)" ]; then
            : > "$STUB_DIR/read_marked"
            touch -d "6 hours ago" "$MARK"
        fi
        if [ -n "${CHECK_STARTED:-}" ]; then
            : > "$CHECK_STARTED"
            /bin/sleep 30
        fi
        printf '%b\n' "${CHECK_OUTPUT-archive-check: ok}"
        exit "${CHECK_STATUS:-0}" ;;
    *"SELECT datallowconn FROM pg_database"*)
        [ -z "${PROBE_FAILS:-}" ] || { echo 'psql: error: connection refused' >&2; exit 2; }
        [ -z "${ALLOWCONN:-}" ] || echo "$ALLOWCONN" ;;
    *"FROM pg_database WHERE datname"*)
        [ -z "${OID_FAILS:-}" ] || { echo 'psql: error: connection refused' >&2; exit 2; }
        if [ -e "$STUB_DIR/oid_read" ]; then
            [ -z "${AFTER_FAILS:-}" ] || exit 2
            [ -z "${OID_AFTER-200}" ] || echo "${OID_AFTER-200}|t"
        else
            : > "$STUB_DIR/oid_read"
            [ -z "${OID_BEFORE-100}" ] || echo "${OID_BEFORE-100}|${ALLOW_BEFORE:-t}"
        fi ;;
    *"dropdb"*) [ -z "${DROP_FAILS:-}" ] || exit 1 ;;
    *"click-odoo-restoredb"*|*" db load "*)
        if [ -n "$(find "$MARK" -mmin -5 2>/dev/null)" ]; then
            : > "$STUB_DIR/marked"
            touch -d "6 hours ago" "$MARK"
        fi
        for arg in "$@"; do
            # What the container's shell does before it runs the loader.
            [ "${before:-}" != -c ] || /bin/sh -c "$arg" sh \
                sh -c 'cat "$PSQLRC" > "$STUB_DIR/psqlrc"; rm "$PSQLRC"'
            before="$arg"
        done
        if [ -n "${LOAD_STARTED:-}" ]; then
            : > "$LOAD_STARTED"
            /bin/sleep 30
        fi
        [ -z "${LOAD_OUTPUT:-}" ] || printf '%s\n' "$LOAD_OUTPUT" >&2
        exit "${LOAD_STATUS:-0}" ;;
    *"UPDATE ir_cron SET active = false"*)
        [ -z "${SQL_FAILS:-}" ] || { echo 'ERROR:  column "state" does not exist' >&2; exit 1; } ;;
    *"id -u"*) echo "1234" ;;
    *"name = 'incubacloud_connect'"*) [ -n "${CONNECT_STATE:-}" ] && echo "$CONNECT_STATE" ;;
    *"to_regclass('public.ir_config_parameter')"*)
        [ -z "${QUERY_FAILS:-}" ] || { echo 'psql: error: connection refused' >&2; exit 2; }
        echo "${HAS_PARAMS:-t}" ;;
    *"SELECT 1 FROM ir_config_parameter WHERE key = 'database.is_neutralized'"*)
        [ -z "${FLAG_FAILS:-}" ] || { echo 'ERROR: canceling statement' >&2; exit 1; }
        if [ -n "${NEUTRALIZED:-}" ]; then echo "$NEUTRALIZED"; fi ;;
esac
STUB
    # sudo: record and run nothing (chown/chmod would need real perms).
    cat > "$TMP/bin/sudo" <<'STUB'
#!/usr/bin/env bash
echo "sudo $*" >> "$CALLS"
STUB
    chmod +x "$TMP/bin/docker" "$TMP/bin/sudo"
    export PATH="$TMP/bin:$PATH"
}

teardown() {
    rm -rf "$TMP"
}

@test "verify-file discovers the odoo UID and hands the zip over to it" {
    run bash "$SCRIPT" verify-file "$DIR" "$ZIP"
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *'docker compose run --label traefik.enable=false --label sablier.enable=false --rm --entrypoint= odoo id -u'* ]]
    [[ "$(cat "$CALLS")" == *"sudo chown 1234:1234 $ZIP"* ]]
    [[ "$(cat "$CALLS")" == *"sudo chmod 600 $ZIP"* ]]
}

@test "verify-file chowns before it chmods" {
    run bash "$SCRIPT" verify-file "$DIR" "$ZIP"
    chown_line="$(grep -n 'chown' "$CALLS" | head -1 | cut -d: -f1)"
    chmod_line="$(grep -n 'chmod' "$CALLS" | head -1 | cut -d: -f1)"
    [ "$chown_line" -lt "$chmod_line" ]
}

@test "verify-file fails loudly when the upload is missing" {
    run bash "$SCRIPT" verify-file "$DIR" "$TMP/gone.zip"
    [ "$status" -eq 1 ]
    [[ "$output" == *"backup file not found"* ]]
}

@test "verify-file never hands a link over to the odoo user" {
    # sudo chown follows a link: an uploaded "archive" pointing at a file
    # of the host's would give that file to the container's user.
    printf 'root:x:0:0' > "$TMP/hostfile"
    ln -s "$TMP/hostfile" "$TMP/link.zip"
    run bash "$SCRIPT" verify-file "$DIR" "$TMP/link.zip"
    [ "$status" -ne 0 ]
    [[ "$(cat "$CALLS")" != *"sudo chown"* ]]
    [[ "$(cat "$CALLS")" != *"sudo chmod"* ]]
}

@test "verify-file reads the archive in the odoo container once it is readable there" {
    run bash "$SCRIPT" verify-file "$DIR" "$ZIP"
    [ "$status" -eq 0 ]
    [[ "$output" == *"the archive can be loaded"* ]]
    calls="$(cat "$CALLS")"
    [[ "$calls" == *"--entrypoint= -v $ZIP:/mnt/restore.zip:ro odoo python -c "* ]]
    chmod_line="$(grep -n 'sudo chmod' "$CALLS" | head -1 | cut -d: -f1)"
    check_line="$(grep -n 'odoo python -c' "$CALLS" | head -1 | cut -d: -f1)"
    [ "$chmod_line" -lt "$check_line" ]
}

@test "verify-file hands the check the version of PostgreSQL the instance runs and its database, and no tool" {
    run bash "$SCRIPT" verify-file "$DIR" "$ZIP" copy 17 acme
    [ "$status" -eq 0 ]
    [ "$(grep -c '^PY$' "$CALLS")" -eq 0 ]
    grep -q '^verdict("ok") 17 acme$' "$CALLS"
    : > "$CALLS"
    IC_DB_TOOL=odoo-db run bash "$SCRIPT" verify-file "$DIR" "$ZIP"
    [ "$status" -eq 0 ]
    grep -q '^verdict("ok")  $' "$CALLS"
}

@test "verify-file exits 71 naming why the archive cannot be loaded" {
    CHECK_OUTPUT='archive-check: web-page\r' CHECK_STATUS=3 \
        run bash "$SCRIPT" verify-file "$DIR" "$ZIP"
    [ "$status" -eq 71 ]
    [ "${lines[-1]}" = "[incubacloud] archive refused: web-page" ]
    CHECK_OUTPUT="the archive: 'Bad CRC-32'\\narchive-check: damaged" CHECK_STATUS=3 \
        run bash "$SCRIPT" verify-file "$DIR" "$ZIP"
    [ "$status" -eq 71 ]
    [[ "$output" == *"the archive: 'Bad CRC-32'"* ]]
    [ "${lines[-1]}" = "[incubacloud] archive refused: damaged" ]
}

@test "verify-file does not take a check that failed for a good archive" {
    for said in "" "archive-check: ok"; do
        CHECK_OUTPUT="$said" CHECK_STATUS=1 run bash "$SCRIPT" verify-file "$DIR" "$ZIP"
        [ "$status" -eq 1 ]
        [[ "$output" == *"could not be checked: nothing was restored"* ]]
    done
    CHECK_OUTPUT="" CHECK_STATUS=0 run bash "$SCRIPT" verify-file "$DIR" "$ZIP"
    [ "$status" -eq 1 ]
}

@test "verify-file does not read the archive of a move" {
    run bash "$SCRIPT" verify-file "$DIR" "$ZIP" move
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"sudo chmod 600 $ZIP"* ]]
    [[ "$(cat "$CALLS")" != *"odoo python -c"* ]]
    run bash "$SCRIPT" verify-file "$DIR" "$ZIP" copy
    [[ "$(cat "$CALLS")" == *"odoo python -c"* ]]
}

@test "verify-file stopped while it reads the archive removes the check's container" {
    export CHECK_STARTED="$TMP/check.started"
    setsid bash "$SCRIPT" verify-file "$DIR" "$ZIP" >"$TMP/out" 2>&1 </dev/null &
    pid=$!
    _wait_for "$CHECK_STARTED"
    pkill -TERM -s "$pid"
    status=0
    wait "$pid" || status=$?
    [ "$status" -eq 143 ]
    grep -q 'docker rm -f incubacloud-check-' "$CALLS"
    ! grep -q 'can be loaded' "$TMP/out"
}

@test "verify-file aborts if the container UID cannot be discovered" {
    cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
:
STUB
    chmod +x "$TMP/bin/docker"
    run bash "$SCRIPT" verify-file "$DIR" "$ZIP"
    [ "$status" -eq 1 ]
    [[ "$output" == *"could not discover the odoo container UID"* ]]
}

@test "restore-db mounts the zip read-only and copies over the DB" {
    run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP"
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"docker compose run --label traefik.enable=false --label sablier.enable=false --rm -v $ZIP:/mnt/restore.zip:ro --name incubacloud-restore-"*" odoo sh -c "*" sh click-odoo-restoredb --copy --force prod /mnt/restore.zip"* ]]
}

@test "restore-db does not neutralize unless asked" {
    run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP"
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" != *"--neutralize"* ]]
}

@test "restore-db neutralizes when the 4th argument is 1" {
    run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 1
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"click-odoo-restoredb --neutralize --copy --force prod /mnt/restore.zip"* ]]
}

@test "restore-db loads with the series' tool the panel names" {
    IC_DB_TOOL=odoo-db run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 1
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"docker compose run --label traefik.enable=false --label sablier.enable=false --rm -v $ZIP:/mnt/restore.zip:ro --name incubacloud-restore-"*" odoo sh -c "*" sh odoo db load --neutralize --force prod /mnt/restore.zip"* ]]
    [[ "$(cat "$CALLS")" != *"click-odoo"* ]]
}

@test "restore-db loads a move as moved, keeping the database's secret" {
    run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 0 move
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *" sh click-odoo-restoredb --move --force prod /mnt/restore.zip"* ]]
    [[ "$(cat "$CALLS")" != *"--copy"* ]]
}

@test "restore-db treats an explicit 0 as no neutralization" {
    run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 0
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" != *"--neutralize"* ]]
}

@test "restore-db drops the list of paused crons a neutralized copy brings" {
    # A dump taken while production's update had its crons paused carries
    # cron_guard.sh's list; the update of the copy would switch them on.
    run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 1
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"odoo psql -v ON_ERROR_STOP=1 -d prod -c DROP TABLE IF EXISTS incubacloud_cron_pause"* ]]
    load="$(grep -n 'restoredb' "$CALLS" | head -1 | cut -d: -f1)"
    drop="$(grep -n 'incubacloud_cron_pause' "$CALLS" | head -1 | cut -d: -f1)"
    [ "$load" -lt "$drop" ]
}

@test "restore-db keeps the list of a copy that is not neutralized" {
    run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 0
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" != *"incubacloud_cron_pause"* ]]
}

# What click-odoo-restoredb prints when a module's neutralize.sql fails.
NEUTRALIZE_TRACEBACK='Traceback (most recent call last):
  File "/opt/odoo/odoo/modules/neutralize.py", line 28, in neutralize_database
    cursor.execute(query)
psycopg2.errors.UndefinedColumn: column "printer_id" of relation "res_users" does not exist
LINE 2: UPDATE res_users SET printer_id = NULL;'

@test "restore-db drops the copy whose neutralization failed, and says why" {
    # Loaded under the instance's name and not neutralized: a Start or a
    # rebuild would have served production's data with its crons and mail.
    LOAD_OUTPUT="$NEUTRALIZE_TRACEBACK" LOAD_STATUS=1 \
        run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 1
    [ "$status" -eq 76 ]
    [[ "$output" == *'[incubacloud] ERROR: Neutralization failed (column "printer_id" of relation "res_users" does not exist); the instance was left without a database. Restore again.'* ]]
    [[ "$(cat "$CALLS")" == *"dropdb --if-exists"*" prod"* ]]
    [[ "$(cat "$CALLS")" == *"/var/lib/odoo/filestore/"* ]]
    [[ "$(cat "$CALLS")" != *"incubacloud_cron_pause"* ]]
    load="$(grep -n 'restoredb' "$CALLS" | head -1 | cut -d: -f1)"
    drop="$(grep -n 'dropdb' "$CALLS" | head -1 | cut -d: -f1)"
    [ "$load" -lt "$drop" ]
}

@test "restore-db prints the reason of a failed neutralization on stdout, for the step's result" {
    # A step run apart hands the panel its stdout alone.
    LOAD_OUTPUT="$NEUTRALIZE_TRACEBACK" LOAD_STATUS=1 \
        bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 1 >"$TMP/stdout" 2>/dev/null || true
    grep -q '^\[incubacloud\] ERROR: Neutralization failed (column "printer_id"' "$TMP/stdout"
}

@test "restore-db drops what a failed load of a copy to neutralize left in the database's place" {
    LOAD_OUTPUT="Couldn't restore database" LOAD_STATUS=1 \
        run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 1
    [ "$status" -eq 76 ]
    [[ "$output" == *"ERROR: The archive could not be loaded; the instance was left without a database. Restore again."* ]]
    [[ "$(cat "$CALLS")" == *"dropdb --if-exists"* ]]
}

@test "restore-db drops a copy loaded where there was no database" {
    OID_BEFORE="" LOAD_OUTPUT="$NEUTRALIZE_TRACEBACK" LOAD_STATUS=1 \
        run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 1
    [ "$status" -eq 76 ]
    [[ "$(cat "$CALLS")" == *"dropdb --if-exists"* ]]
}

@test "restore-db leaves the instance's database alone when the load failed before replacing it" {
    # The same database as before the load: nothing of the copy is in it.
    OID_BEFORE=100 OID_AFTER=100 LOAD_OUTPUT="Error: Path is not readable" LOAD_STATUS=2 \
        run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 1
    [ "$status" -eq 76 ]
    [[ "$output" == *"ERROR: The archive could not be loaded; the instance's database was left as it was."* ]]
    [[ "$(cat "$CALLS")" != *"dropdb"* ]]
    [[ "$(cat "$CALLS")" != *"/var/lib/odoo/filestore/"* ]]
}

@test "restore-db says so loudly when the copy that failed to neutralize cannot be removed" {
    DROP_FAILS=1 LOAD_OUTPUT="$NEUTRALIZE_TRACEBACK" LOAD_STATUS=1 \
        run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 1
    [ "$status" -eq 76 ]
    [[ "$output" == *"ERROR: Neutralization failed (column \"printer_id\" of relation \"res_users\" does not exist), and the copy could not be removed: the database prod holds it, not neutralized. Odoo was left stopped: do not start it; restore again."* ]]
}

@test "restore-db drops the copy the panel's SQL could not neutralize" {
    IC_NEUTRALIZE=sql SQL_FAILS=1 run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 1
    [ "$status" -eq 76 ]
    [[ "$output" == *'ERROR: Neutralization failed (column "state" does not exist); the instance was left without a database. Restore again.'* ]]
    [[ "$(cat "$CALLS")" == *"dropdb --if-exists"* ]]
    [[ "$(cat "$CALLS")" != *"incubacloud_cron_pause"* ]]
}

@test "restore-db reads which database is there before it loads a copy to neutralize" {
    run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 1
    [ "$status" -eq 0 ]
    read_line="$(grep -n 'FROM pg_database' "$CALLS" | head -1 | cut -d: -f1)"
    load="$(grep -n 'restoredb' "$CALLS" | head -1 | cut -d: -f1)"
    [ -n "$read_line" ]
    [ "$read_line" -lt "$load" ]
    [[ "$(cat "$CALLS")" != *"dropdb"* ]]
}

@test "restore-db loads nothing when it cannot read which database is there" {
    OID_FAILS=1 run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 1
    [ "$status" -ne 0 ]
    [[ "$(cat "$CALLS")" != *"restoredb"* ]]
    [[ "$(cat "$CALLS")" != *"dropdb"* ]]
}

@test "restore-db leaves the locked empty database when a copy it does not neutralize fails to load" {
    # Half loaded, or none at all on a series whose load drops it first:
    # neither is for a Start to serve or to create anew.
    for tool in click-odoo odoo-db; do
        for after in 200 ""; do
            rm -f "$STUB_DIR/oid_read"
            : > "$CALLS"
            IC_DB_TOOL="$tool" OID_AFTER="$after" LOAD_STATUS=1 \
                LOAD_OUTPUT='ERROR:  type "vector" does not exist' \
                run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 0
            [ "$status" -eq 76 ]
            [ "${lines[-2]}" = "[incubacloud] left: none" ]
            [ "${lines[-1]}" = '[incubacloud] ERROR: The archive could not be loaded (type "vector" does not exist); the instance was left without a database. Restore again.' ]
            [[ "$(cat "$CALLS")" == *"dropdb --if-exists"*"createdb"*"ALLOW_CONNECTIONS false"*" prod"* ]]
        done
    done
}

@test "restore-db leaves a production's own database when the load failed before replacing it" {
    OID_BEFORE=100 OID_AFTER=100 LOAD_STATUS=2 \
        run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 0
    [ "$status" -eq 76 ]
    [ "${lines[-2]}" = "[incubacloud] left: intact" ]
    [[ "${lines[-1]}" == *"the instance's database was left as it was."* ]]
    [[ "$(cat "$CALLS")" != *"dropdb"* ]]
    [[ "$(cat "$CALLS")" != *"/var/lib/odoo/filestore/"* ]]
}

@test "restore-db drops nothing it cannot tell from the instance's own database" {
    # Without neutralizing it may be production's, intact.
    AFTER_FAILS=1 LOAD_STATUS=1 run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 0
    [ "$status" -eq 76 ]
    [ "${lines[-2]}" = "[incubacloud] left: unknown" ]
    [[ "${lines[-1]}" == *"do not start it; restore again."* ]]
    [[ "$output" != *"not neutralized"* ]]
    [[ "$(cat "$CALLS")" != *"dropdb"* ]]
    # A copy to neutralize is dropped all the same.
    rm -f "$STUB_DIR/oid_read"
    AFTER_FAILS=1 LOAD_STATUS=1 run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 1
    [ "$status" -eq 76 ]
    [ "${lines[-2]}" = "[incubacloud] left: none" ]
    [[ "$(cat "$CALLS")" == *"dropdb --if-exists"* ]]
}

@test "restore-db says it does not know what is left when the database cannot be replaced" {
    for neutralize in 0 1; do
        rm -f "$STUB_DIR/oid_read"
        DROP_FAILS=1 LOAD_STATUS=1 run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" "$neutralize"
        [ "$status" -eq 76 ]
        [ "${lines[-2]}" = "[incubacloud] left: unknown" ]
        [[ "${lines[-1]}" == *"do not start it; restore again."* ]]
    done
}

@test "restore-db only reads on a copy it does not neutralize once it is loaded" {
    IC_NEUTRALIZE=sql run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 0
    [ "$status" -eq 0 ]
    after="$(sed -n '/click-odoo-restoredb/,$p' "$CALLS" | tail -n +2)"
    [ "$(grep -c '^docker ' <<< "$after")" -eq 3 ]
    grep -q '^docker compose ps -a -q db$' <<< "$after"
    grep -q '^docker logs --since 20.*Z db0$' <<< "$after"
    grep -q 'FROM public.ir_module_module' <<< "$after"
    [[ "$output" != *"left:"* ]]
}

# _db_log <statement> [error]: add a statement of the load that failed to
# what the database server logs meanwhile.
_db_log() {
    export DB_LOG="$TMP/db.log"
    printf '2027-01-01 17:12:47.098 GMT [158] ERROR:  42704: %s\n2027-01-01 17:12:47.098 GMT [158] STATEMENT:  %s\n' \
        "${2:-something went wrong}" "$1" >> "$DB_LOG"
}

# _restore <neutralize> [copy|move]: load once more, from a clean slate.
_restore() {
    rm -f "$STUB_DIR/oid_read"
    : > "$CALLS"
    run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" "$1" "${2:-copy}"
}

@test "restore-db marks the sessions of the load, and keeps what a statement that fails would undo" {
    for how in "0 copy" "1 copy" "0 move"; do
        rm -f "$STUB_DIR/psqlrc"
        # shellcheck disable=SC2086  # the two arguments
        _restore $how
        [ "$status" -eq 0 ]
        load="$(grep -B 3 'restoredb' "$CALLS")"
        # Their errors are written with a code, which another session's lack.
        [[ "$load" == *" -e PGOPTIONS=-c log_error_verbosity=verbose "* ]]
        # And psql goes on after one inside a transaction of the dump's.
        [ "$(cat "$STUB_DIR/psqlrc")" = '\set ON_ERROR_ROLLBACK on
SELECT incubacloud_load_check;' ]
        # Nothing but the load is run so.
        [ "$(grep -c 'PGOPTIONS' "$CALLS")" -eq 1 ]
        [ "$(grep -c 'PSQLRC=' "$CALLS")" -eq 1 ]
    done
}

@test "restore-db refuses a copy that did not load whole, names what failed and keeps none of it" {
    # Odoo loads with psql, without ON_ERROR_STOP and its output thrown
    # away: it ends well whatever statement failed.
    _db_log 'CREATE EXTENSION IF NOT EXISTS ic_sola WITH SCHEMA public;' 'extension "ic_sola" is not available'
    _db_log 'COPY public.ic_sola_ref (id, t) FROM stdin;' 'relation "public.ic_sola_ref" does not exist'
    _db_log 'GRANT SELECT ON TABLE public.t TO lector;' 'role "lector" does not exist'
    for neutralizer in odoo sql; do
        for neutralize in 0 1; do
            IC_NEUTRALIZE="$neutralizer" _restore "$neutralize"
            [ "$status" -eq 76 ]
            [ "$(tail -n 6 <<< "$output")" = '[incubacloud] load ignored: 1 (privileges 1)
[incubacloud] load failed: CREATE EXTENSION IF NOT EXISTS ic_sola: extension "ic_sola" is not available
[incubacloud] load failed: COPY public.ic_sola_ref
[incubacloud] load refused: disk=ok; odoo=ok; log=ok; failed=2
[incubacloud] left: none
[incubacloud] ERROR: The archive was not loaded whole; the instance was left without a database. Restore again.' ]
            # The empty database that takes no connections, in its place.
            [[ "$(cat "$CALLS")" == *"/var/lib/odoo/filestore/"*"dropdb --if-exists"*"createdb"*"ALLOW_CONNECTIONS false"* ]]
            # Nothing was neutralized on what is not to be kept.
            [[ "$(cat "$CALLS")" != *"UPDATE ir_cron SET active = false"* ]]
            [[ "$(cat "$CALLS")" != *"incubacloud_cron_pause"* ]]
        done
    done
}

@test "restore-db refuses a copy with a table that was there already" {
    _db_log 'CREATE TABLE public.ir_cron (' 'relation "ir_cron" already exists'
    _restore 0
    [ "$status" -eq 76 ]
    [[ "$output" == *"load failed: CREATE TABLE public.ir_cron: "* ]]
}

@test "restore-db of a move that did not load whole fails and removes nothing" {
    _db_log 'CREATE TABLE public.mapa (' 'type "x" does not exist'
    _restore 0 move
    [ "$status" -eq 76 ]
    [ "$(tail -n 3 <<< "$output")" = '[incubacloud] load failed: CREATE TABLE public.mapa: type "x" does not exist
[incubacloud] load refused: disk=ok; odoo=ok; log=ok; failed=1
[incubacloud] ERROR: The archive was not loaded whole.' ]
    [[ "$output" != *"left:"* ]]
    [[ "$(cat "$CALLS")" != *"dropdb"* ]]
    [[ "$(cat "$CALLS")" != *"/var/lib/odoo/filestore/"* ]]
}

@test "restore-db ends well when only statements of the list failed, or none" {
    for log in none list; do
        [ "$log" = none ] || _db_log 'CREATE EXTENSION unaccent' 'extension "unaccent" already exists'
        for how in "0 copy" "1 copy" "0 move"; do
            # shellcheck disable=SC2086  # the two arguments
            _restore $how
            [ "$status" -eq 0 ]
            [[ "$output" != *"load refused"* ]]
            [[ "$(cat "$CALLS")" != *"dropdb"* ]]
        done
    done
    [[ "$output" == *"[incubacloud] load ignored: 1 (existing 1)"* ]]
}

@test "restore-db ignores the creation of the database it loads, and of no other" {
    _db_log 'CREATE DATABASE prod WITH TEMPLATE = template0;' 'database "prod" already exists'
    for how in "0 copy" "0 move"; do
        # shellcheck disable=SC2086  # the two arguments
        _restore $how
        [ "$status" -eq 0 ]
    done
    _db_log 'CREATE DATABASE otra WITH TEMPLATE = template0;' 'permission denied to create database'
    for how in "0 copy" "0 move"; do
        # shellcheck disable=SC2086  # the two arguments
        _restore $how
        [ "$status" -eq 76 ]
        [[ "$output" == *"load failed: CREATE DATABASE otra: permission denied"* ]]
    done
}

@test "restore-db refuses a database without Odoo's modules, or with none" {
    for modules in "" 0; do
        for how in "0 copy" "1 copy" "0 move"; do
            # shellcheck disable=SC2086  # the two arguments
            MODULES="$modules" _restore $how
            [ "$status" -eq 76 ]
            [[ "$output" == *"[incubacloud] load refused: disk=ok; odoo=none; log=ok; failed=0"* ]]
        done
    done
}

@test "restore-db refuses what it cannot check was loaded whole" {
    # docker compose logs ends well, with nothing, for a container that is
    # gone or whose driver keeps no log: it would pass for a good load.
    for fails in LOG_FAILS NO_DB MODULES_FAILS; do
        for how in "0 copy" "1 copy" "0 move"; do
            export "$fails=1"
            # shellcheck disable=SC2086  # the two arguments
            _restore $how
            [ "$status" -eq 76 ]
            case "$fails" in
                MODULES_FAILS) [[ "$output" == *"load refused: disk=ok; odoo=unread; log=ok; failed=0"* ]] ;;
                *) [[ "$output" == *"load refused: disk=ok; odoo=ok; log=unread; failed=0"* ]] ;;
            esac
            unset "$fails"
        done
    done
}

@test "restore-db refuses a copy when the log of its load is not whole" {
    export LOG_ROTATED=1
    for how in "0 copy" "1 copy" "0 move"; do
        # shellcheck disable=SC2086  # the two arguments
        _restore $how
        [ "$status" -eq 76 ]
        [[ "$output" == *"[incubacloud] load refused: disk=ok; odoo=ok; log=unread; failed=0"* ]]
    done
    # What it does say failed is named.
    _db_log 'CREATE TABLE public.mapa (' 'type "x" does not exist'
    _restore 0
    [ "$status" -eq 76 ]
    [[ "$output" == *"[incubacloud] load failed: CREATE TABLE public.mapa: "*"[incubacloud] load refused: disk=ok; odoo=ok; log=ok; failed=1"* ]]
}

@test "restore-db keeps a copy when it is another session that failed meanwhile" {
    export DB_LOG="$TMP/db.log"
    printf '2027-01-01 17:12:47.098 GMT [178] %s\n' \
        'ERROR:  canceling statement due to statement timeout' 'STATEMENT:  SELECT' > "$DB_LOG"
    for how in "0 copy" "1 copy" "0 move"; do
        # shellcheck disable=SC2086  # the two arguments
        _restore $how
        [ "$status" -eq 0 ]
        [[ "$output" == *"[incubacloud] load ignored: 1 (other sessions 1)"* ]]
        [[ "$output" != *"load refused"* ]]
        [[ "$(cat "$CALLS")" != *"dropdb"* ]]
    done
}

@test "restore-db refuses a copy whose disk filled up, whatever failed for it" {
    _db_log "COMMENT ON TABLE public.b IS 'b';" 'could not extend file "base/1/2": No space left on device'
    for how in "0 copy" "1 copy" "0 move"; do
        # shellcheck disable=SC2086  # the two arguments
        _restore $how
        [ "$status" -eq 76 ]
        [[ "$output" == *"[incubacloud] load refused: disk=full; odoo=ok; log=ok; failed=0"* ]]
    done
}

@test "restore-db says that the disk filled up when the load itself failed" {
    # Odoo may fail for it with an error of its own.
    _db_log 'COPY public.res_groups (id) FROM stdin;' 'could not extend file "base/1/2": No space left on device'
    export LOAD_STATUS=1 LOAD_OUTPUT='Record does not exist or has been deleted'
    for neutralize in 0 1; do
        _restore "$neutralize"
        [ "$status" -eq 76 ]
        [ "$(tail -n 3 <<< "$output")" = '[incubacloud] load refused: disk=full
[incubacloud] left: none
[incubacloud] ERROR: The archive could not be loaded; the instance was left without a database. Restore again.' ]
        [[ "$output" != *"load failed: "* ]]
    done
    _restore 0 move
    [ "$status" -eq 1 ]
    [ "${lines[-1]}" = "[incubacloud] load refused: disk=full" ]
    # In the loader's own output alone.
    unset DB_LOG
    export LOAD_OUTPUT='OSError: [Errno 28] No space left on device'
    _restore 0
    [ "$status" -eq 76 ]
    [[ "$output" == *"[incubacloud] load refused: disk=full"* ]]
    _restore 0 move
    [ "$status" -eq 1 ]
    [ "${lines[-1]}" = "[incubacloud] load refused: disk=full" ]
}

@test "restore-db of a load that failed for anything else ends as it did" {
    _db_log 'UPDATE res_users SET printer_id = NULL;' 'column "printer_id" does not exist'
    export LOAD_STATUS=1 LOAD_OUTPUT="$NEUTRALIZE_TRACEBACK"
    for fails in "" LOG_FAILS; do
        [ -z "$fails" ] || export "$fails=1"
        for how in "0 copy" "1 copy" "0 move"; do
            # shellcheck disable=SC2086  # the two arguments
            _restore $how
            [ "$status" -ne 0 ]
            [[ "$output" != *"load refused"* ]]
            [[ "$output" != *"load failed"* ]]
            [[ "$output" != *"load ignored"* ]]
        done
    done
}

@test "restore-db reads the log from the beginning of the load, before it writes on the copy" {
    IC_NEUTRALIZE=sql _restore 1
    [ "$status" -eq 0 ]
    since="$(sed -n 's/^docker logs --since \(.*\) db0$/\1/p' "$CALLS")"
    [[ "$since" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{9}Z$ ]]
    [ "$(( $(date +%s) - $(date -d "$since" +%s) ))" -lt 60 ]
    read_line="$(grep -n '^docker logs' "$CALLS" | cut -d: -f1)"
    load="$(grep -n 'restoredb' "$CALLS" | head -1 | cut -d: -f1)"
    neutral="$(grep -n 'UPDATE ir_cron SET active = false' "$CALLS" | head -1 | cut -d: -f1)"
    drop="$(grep -n 'incubacloud_cron_pause' "$CALLS" | head -1 | cut -d: -f1)"
    [ "$load" -lt "$read_line" ]
    [ "$read_line" -lt "$neutral" ]
    [ "$neutral" -lt "$drop" ]
}

@test "restore-db refused lets the daily copy run and leaves no file of its own" {
    mkdir "$TMP/tmp"
    export TMPDIR="$TMP/tmp" BACKUP_RUNS=1
    _db_log 'CREATE TABLE public.mapa (' 'type "x" does not exist'
    for how in "0 copy" "1 copy" "0 move"; do
        # shellcheck disable=SC2086  # the two arguments
        _restore $how
        [ "$status" -eq 76 ]
        [ ! -e "$MARK" ]
        [ -z "$(ls "$TMP/tmp")" ]
    done
}

@test "restore-db refuses a database name that is not an identifier" {
    run bash "$SCRIPT" restore-db "$DIR" "prod'x" "$ZIP" 1
    [ "$status" -ne 0 ]
    [[ "$(cat "$CALLS")" != *"restoredb"* ]]
}

@test "drop-copy drops the database and its filestore" {
    # What the panel runs when a load to neutralize never ended.
    run bash "$SCRIPT" drop-copy "$DIR" prod
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"rm -rf \"/var/lib/odoo/filestore/\$1\""*"pg_terminate_backend"*"dropdb --if-exists \"\$1\""*"sh prod"* ]]
}

@test "drop-copy leaves an empty database of the same name, which Odoo neither creates nor initializes" {
    # Without one, a Start had Odoo create the database and install base
    # with its default admin password, on the instance's public address.
    run bash "$SCRIPT" drop-copy "$DIR" prod
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"dropdb --if-exists \"\$1\" && createdb \"\$1\""* ]]
}

@test "drop-copy locks the empty database against every connection" {
    # Odoo before 13.0 initializes a database it connects to and finds
    # empty: none of any series may connect to it.
    run bash "$SCRIPT" drop-copy "$DIR" prod
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"createdb \"\$1\" && psql -v ON_ERROR_STOP=1 -d postgres -c \"ALTER DATABASE \\\"\$1\\\" ALLOW_CONNECTIONS false\""* ]]
}

@test "restore-db drops the locked empty database a failed restore left before it loads" {
    # Odoo's own drop (--force) leaves a database that takes no
    # connections, and the load then finds it there.
    for neutralize in 0 1; do
        rm -f "$STUB_DIR/oid_read"
        : > "$CALLS"
        ALLOW_BEFORE=f run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" "$neutralize"
        [ "$status" -eq 0 ]
        drop="$(grep -n 'odoo dropdb prod' "$CALLS" | head -1 | cut -d: -f1)"
        load="$(grep -n 'restoredb' "$CALLS" | head -1 | cut -d: -f1)"
        [ -n "$drop" ]
        [ "$drop" -lt "$load" ]
    done
}

@test "restore-db leaves a database that takes connections to the load" {
    for neutralize in 0 1; do
        rm -f "$STUB_DIR/oid_read"
        : > "$CALLS"
        run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" "$neutralize"
        [ "$status" -eq 0 ]
        [[ "$(cat "$CALLS")" != *"dropdb"* ]]
    done
}

@test "restore-db loads nothing when it cannot read whether the database is locked" {
    OID_FAILS=1 run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 0
    [ "$status" -ne 0 ]
    [[ "$(cat "$CALLS")" != *"restoredb"* ]]
}

@test "restore-db of a move reads nothing before its load" {
    # The cut a moving customer waits through; a new stack holds no
    # locked database.
    run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 0 move
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" != *"pg_database"* ]]
}

@test "restore-db of a move that fails ends as its load does, and drops nothing" {
    LOAD_OUTPUT="Couldn't restore database" LOAD_STATUS=1 \
        run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 0 move
    [ "$status" -eq 1 ]
    [[ "$(cat "$CALLS")" != *"pg_database"* ]]
    [[ "$(cat "$CALLS")" != *"dropdb"* ]]
    [[ "$output" != *"left:"* ]]
}

@test "restore-db leaves an empty database in place of the copy it drops" {
    LOAD_OUTPUT="$NEUTRALIZE_TRACEBACK" LOAD_STATUS=1 \
        run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 1
    [ "$status" -eq 76 ]
    [[ "$(cat "$CALLS")" == *"createdb"* ]]
}

@test "restore.sh starts its one-offs through the library's helpers" {
    # The one-off rule (tests/oneoff_rules.py): out of Traefik and Sablier.
    ! grep -n 'docker compose run' "$SCRIPT"
}

@test "drop-copy fails when the database cannot be dropped" {
    DROP_FAILS=1 run bash "$SCRIPT" drop-copy "$DIR" prod
    [ "$status" -ne 0 ]
}

@test "drop-copy refuses a database name that is not an identifier" {
    run bash "$SCRIPT" drop-copy "$DIR" "prod;x"
    [ "$status" -ne 0 ]
    [[ "$(cat "$CALLS")" != *"dropdb"* ]]
}

_wait_for() {
    for _ in $(seq 100); do
        [ -e "$1" ] && return 0
        /bin/sleep 0.05
    done
    return 1
}

# _stopped_while_loading <neutralize>: a stop that comes during the load.
_stopped_while_loading() {
    # Run as detached_step.sh runs a step: a session of its own. compose
    # run leaves on the TERM, and the load would go on in its container.
    export LOAD_STARTED="$TMP/load.started"
    setsid bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" "$1" \
        >"$TMP/out" 2>&1 </dev/null &
    pid=$!
    _wait_for "$LOAD_STARTED"
    pkill -TERM -s "$pid"
    status=0
    wait "$pid" || status=$?
    [ "$status" -eq 143 ]
    rm_line="$(grep -n 'docker rm -f incubacloud-restore-' "$CALLS" | head -1 | cut -d: -f1)"
    drop_line="$(grep -n 'dropdb' "$CALLS" | head -1 | cut -d: -f1)"
    [ -n "$rm_line" ]
    [ -n "$drop_line" ]
    [ "$rm_line" -lt "$drop_line" ]
    grep -q 'ERROR: The restore was stopped; the instance was left without a database. Restore again.' "$TMP/out"
}

@test "restore-db stopped while it loads a copy to neutralize removes the load's container, then the copy" {
    _stopped_while_loading 1
}

@test "restore-db stopped while it loads a copy it does not neutralize does the same" {
    _stopped_while_loading 0
}

# _fresh: the mark is there, touched now: the daily copy waits.
_fresh() {
    [ -n "$(find "$MARK" -mmin -5 2>/dev/null)" ]
}

@test "restore-db holds the daily copy while it loads, and for the steps after it" {
    # The nightly dump of a database half loaded was kept as a good copy.
    for neutralize in 0 1; do
        rm -f "$STUB_DIR/oid_read" "$STUB_DIR/marked" "$MARK"
        BACKUP_RUNS=1 run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" "$neutralize"
        [ "$status" -eq 0 ]
        [ -e "$STUB_DIR/marked" ]
        # The update of the modules runs next, and its time counts from now.
        _fresh
    done
    BACKUP_RUNS=1 run bash "$SCRIPT" release-daily-copy "$DIR"
    [ "$status" -eq 0 ]
    [ ! -e "$MARK" ]
}

@test "restore-db lets the daily copy run when its load or its neutralization fails" {
    for after in 200 100 ""; do
        for neutralize in 0 1; do
            rm -f "$STUB_DIR/oid_read" "$STUB_DIR/marked"
            BACKUP_RUNS=1 OID_AFTER="$after" LOAD_STATUS=1 \
                run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" "$neutralize"
            [ "$status" -eq 76 ]
            [ -e "$STUB_DIR/marked" ]
            [ ! -e "$MARK" ]
        done
    done
    rm -f "$STUB_DIR/oid_read" "$STUB_DIR/marked"
    BACKUP_RUNS=1 IC_NEUTRALIZE=sql SQL_FAILS=1 \
        run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 1
    [ "$status" -eq 76 ]
    [ -e "$STUB_DIR/marked" ]
    [ ! -e "$MARK" ]
}

@test "restore-db stopped while it loads lets the daily copy run" {
    export BACKUP_RUNS=1
    _stopped_while_loading 0
    [ -e "$STUB_DIR/marked" ]
    [ ! -e "$MARK" ]
}

@test "verify-file counts the daily copy's wait from the start of the reading" {
    # The panel laid the mark before a download of hours.
    touch -d "5 hours ago" "$MARK"
    BACKUP_RUNS=1 run bash "$SCRIPT" verify-file "$DIR" "$ZIP"
    [ "$status" -eq 0 ]
    [ -e "$STUB_DIR/read_marked" ]
    # Left for the load, which touches it again.
    [ -e "$MARK" ]
    BACKUP_RUNS=1 run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP"
    [ "$status" -eq 0 ]
    [ -e "$STUB_DIR/marked" ]
}

@test "verify-file lets the daily copy run when the archive is not to be loaded" {
    export BACKUP_RUNS=1
    touch "$MARK"
    CHECK_OUTPUT="archive-check: web-page" CHECK_STATUS=3 \
        run bash "$SCRIPT" verify-file "$DIR" "$ZIP"
    [ "$status" -eq 71 ]
    [ ! -e "$MARK" ]
    touch "$MARK"
    CHECK_OUTPUT="" CHECK_STATUS=1 run bash "$SCRIPT" verify-file "$DIR" "$ZIP"
    [ "$status" -eq 1 ]
    [ ! -e "$MARK" ]
    touch "$MARK"
    run bash "$SCRIPT" verify-file "$DIR" "$TMP/gone.zip"
    [ "$status" -eq 1 ]
    [ ! -e "$MARK" ]
}

@test "verify-file stopped while it reads the archive lets the daily copy run" {
    export BACKUP_RUNS=1 CHECK_STARTED="$TMP/check.started"
    touch "$MARK"
    setsid bash "$SCRIPT" verify-file "$DIR" "$ZIP" >"$TMP/out" 2>&1 </dev/null &
    pid=$!
    _wait_for "$CHECK_STARTED"
    pkill -TERM -s "$pid"
    status=0
    wait "$pid" || status=$?
    [ "$status" -eq 143 ]
    [ ! -e "$MARK" ]
}

@test "verify-file of a move, or without a backup container, goes on as it did" {
    BACKUP_RUNS=1 run bash "$SCRIPT" verify-file "$DIR" "$ZIP" move
    [ "$status" -eq 0 ]
    ! grep -q ' exec -T backup ' "$CALLS"
    run bash "$SCRIPT" verify-file "$DIR" "$ZIP"
    [ "$status" -eq 0 ]
    [[ "$output" != *"backup\""* ]]
    CHECK_OUTPUT="archive-check: empty" CHECK_STATUS=3 \
        run bash "$SCRIPT" verify-file "$DIR" "$ZIP"
    [ "$status" -eq 71 ]
    [[ "$output" != *"is not running"* ]]
}

@test "restore-db that ends before its load lets the daily copy run" {
    export BACKUP_RUNS=1
    touch "$MARK"
    OID_FAILS=1 run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP"
    [ "$status" -eq 1 ]
    [ ! -e "$MARK" ]
    touch "$MARK"
    ALLOW_BEFORE=f DROP_FAILS=1 run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP"
    [ "$status" -eq 1 ]
    [ ! -e "$MARK" ]
    [ ! -e "$STUB_DIR/marked" ]
}

@test "restore-db of a move holds the daily copy for its load alone" {
    # Nothing updates a moved database after its load.
    for ends in 0 1; do
        rm -f "$STUB_DIR/marked"
        BACKUP_RUNS=1 LOAD_STATUS="$ends" \
            run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 0 move
        [ "$status" -eq "$ends" ]
        [ -e "$STUB_DIR/marked" ]
        [ ! -e "$MARK" ]
    done
}

@test "restore-db of a move stopped while it loads lets the daily copy run" {
    export BACKUP_RUNS=1 LOAD_STARTED="$TMP/load.started"
    setsid bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" 0 move \
        >"$TMP/out" 2>&1 </dev/null &
    pid=$!
    _wait_for "$LOAD_STARTED"
    pkill -TERM -s "$pid"
    status=0
    wait "$pid" || status=$?
    [ "$status" -eq 143 ]
    [ -e "$STUB_DIR/marked" ]
    [ ! -e "$MARK" ]
    # Nor is anything dropped: the move's rollback undoes it.
    ! grep -q dropdb "$CALLS"
}

@test "restore-db without a backup container asks once, and loads and fails as it did" {
    for ends in "0 0 copy" "0 1 copy" "76 0 copy" "76 1 copy" "0 0 move" "1 0 move"; do
        read -r code neutralize load_as <<< "$ends"
        rm -f "$STUB_DIR/oid_read"
        : > "$CALLS"
        LOAD_STATUS="$([ "$code" = 0 ] && echo 0 || echo 1)" \
            run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP" "$neutralize" "$load_as"
        [ "$status" -eq "$code" ]
        [ "$(grep -c ' exec -T backup ' "$CALLS")" -eq 1 ]
        [[ "$output" != *"backup"* ]]
    done
    for op in release-daily-copy "drop-copy prod"; do
        # shellcheck disable=SC2086  # the operation and its argument
        set -- $op
        run bash "$SCRIPT" "$1" "$DIR" ${2:+"$2"}
        [ "$status" -eq 0 ]
        [[ "$output" != *"is not running"* ]]
    done
}

@test "restore-db says that the daily copy waits, where the container's does" {
    BACKUP_RUNS=1 run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP"
    [[ "$output" != *"the daily copy"* ]]
    rm -f "$STUB_DIR/oid_read"
    BACKUP_RUNS=1 JOB_100_WHEN="daily weekly" run bash "$SCRIPT" restore-db "$DIR" prod "$ZIP"
    [ "$status" -eq 0 ]
    [[ "$output" == *"[incubacloud] the daily copy of this instance waits while this restore runs"* ]]
}

@test "drop-copy lets the daily copy run" {
    # The load it cleans up after never ended, and left its mark.
    touch "$MARK"
    BACKUP_RUNS=1 run bash "$SCRIPT" drop-copy "$DIR" prod
    [ "$status" -eq 0 ]
    [ ! -e "$MARK" ]
}

@test "neutralize runs Odoo's own neutralization on the database" {
    run bash "$SCRIPT" neutralize "$DIR" prod
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"docker compose run --label traefik.enable=false --label sablier.enable=false --rm odoo odoo neutralize -d prod"* ]]
}

@test "neutralize runs the panel's SQL on a series without Odoo's" {
    IC_NEUTRALIZE=sql run bash "$SCRIPT" neutralize "$DIR" prod
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"odoo psql -v ON_ERROR_STOP=1 -d prod -c"*"UPDATE ir_cron SET active = false"* ]]
    [[ "$(cat "$CALLS")" != *"odoo neutralize"* ]]
}

@test "neutralize refuses to run without the database" {
    run bash "$SCRIPT" neutralize "$DIR"
    [ "$status" -ne 0 ]
}

@test "set-base-url upserts both parameters and drops the freeze" {
    run bash "$SCRIPT" set-base-url "$DIR" odoo prod \
        "https://staging.example.com" "http://localhost:8069"
    [ "$status" -eq 0 ]
    calls="$(cat "$CALLS")"
    [[ "$calls" == *"docker compose exec -T db psql -U odoo -d prod -c"* ]]
    [[ "$calls" == *"('web.base.url','https://staging.example.com'),('report.url','http://localhost:8069')"* ]]
    [[ "$calls" == *"DELETE FROM ir_config_parameter WHERE key='web.base.url.freeze'"* ]]
}

@test "set-base-url is guarded against a database with no parameters table" {
    run bash "$SCRIPT" set-base-url "$DIR" odoo prod "https://x.example.com" \
        "http://localhost:8069"
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"table_name='ir_config_parameter'"* ]]
}

@test "set-base-url refuses to run with missing arguments" {
    run bash "$SCRIPT" set-base-url "$DIR" odoo prod
    [ "$status" -eq 1 ]
}

@test "use-mail-catcher deletes only the neutralization placeholder" {
    run bash "$SCRIPT" use-mail-catcher "$DIR" odoo prod
    [ "$status" -eq 0 ]
    calls="$(cat "$CALLS")"
    [[ "$calls" == *"docker compose exec -T db psql -U odoo -d prod -c"* ]]
    [[ "$calls" == *"DELETE FROM ir_mail_server WHERE name='neutralization - disable emails' AND smtp_host='invalid'"* ]]
}

@test "use-mail-catcher is guarded against a database with no mail servers table" {
    run bash "$SCRIPT" use-mail-catcher "$DIR" odoo prod
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"table_name='ir_mail_server'"* ]]
}

@test "use-mail-catcher refuses to run with missing arguments" {
    run bash "$SCRIPT" use-mail-catcher "$DIR" odoo
    [ "$status" -eq 1 ]
}

@test "renew-neutralization neutralizes a neutralized database again, then routes its mail to the catcher" {
    NEUTRALIZED=1 run bash "$SCRIPT" renew-neutralization "$DIR" odoo prod
    [ "$status" -eq 0 ]
    neutralize="$(grep -n "odoo odoo neutralize -d prod" "$CALLS" | cut -d: -f1)"
    catcher="$(grep -n "DELETE FROM ir_mail_server WHERE name='neutralization - disable emails'" "$CALLS" | cut -d: -f1)"
    [ -n "$neutralize" ] && [ -n "$catcher" ] && [ "$neutralize" -lt "$catcher" ]
}

@test "renew-neutralization uses the panel's SQL on a series without Odoo's" {
    NEUTRALIZED=1 IC_NEUTRALIZE=sql run bash "$SCRIPT" renew-neutralization "$DIR" odoo prod
    [ "$status" -eq 0 ]
    grep -q "odoo psql -v ON_ERROR_STOP=1 -d prod -c" "$CALLS"
    ! grep -q "odoo neutralize" "$CALLS"
}

@test "renew-neutralization leaves a database that is not neutralized as it is" {
    run bash "$SCRIPT" renew-neutralization "$DIR" odoo prod
    [ "$status" -eq 0 ]
    [[ "$output" == *"not neutralized"* ]]
    grep -q "database.is_neutralized" "$CALLS"
    ! grep -q "neutralize -d" "$CALLS"
    ! grep -q "DELETE FROM ir_mail_server" "$CALLS"
}

@test "renew-neutralization dies when it cannot read whether the database is neutralized" {
    # A rebuild of a neutralized staging would otherwise start it with
    # its scheduled actions and mail servers on again.
    for fails in QUERY_FAILS FLAG_FAILS; do
        : > "$CALLS"
        run env NEUTRALIZED=1 "$fails=1" bash "$SCRIPT" renew-neutralization "$DIR" odoo prod
        [ "$status" -ne 0 ]
        [[ "$output" == *"could not read whether prod is neutralized"* ]]
        ! grep -q "neutralize -d" "$CALLS"
    done
}

@test "renew-neutralization leaves a database without Odoo's parameters as it is" {
    HAS_PARAMS=f NEUTRALIZED=1 run bash "$SCRIPT" renew-neutralization "$DIR" odoo prod
    [ "$status" -eq 0 ]
    [[ "$output" == *"not neutralized"* ]]
    ! grep -q "neutralize -d" "$CALLS"
}

@test "renew-neutralization refuses to run with missing arguments" {
    run bash "$SCRIPT" renew-neutralization "$DIR" odoo
    [ "$status" -eq 1 ]
}

@test "ensure-connect installs the connect module headless when it is missing" {
    run bash "$SCRIPT" ensure-connect "$DIR" odoo prod --no-http
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"psql -U odoo -d prod"* ]]
    [[ "$(cat "$CALLS")" == *"docker compose run --label traefik.enable=false --label sablier.enable=false --rm odoo odoo -d prod -i incubacloud_connect --stop-after-init --no-http"* ]]
}

@test "ensure-connect installs nothing on the locked empty database, and fails saying to restore it again" {
    # The empty database a failed restore of a copy leaves takes no
    # connections: -i would have Odoo initialize base with its default
    # admin password. Read from the server's catalogue, not the database.
    ALLOWCONN=f run bash "$SCRIPT" ensure-connect "$DIR" odoo prod --no-http
    [ "$status" -eq 77 ]
    [[ "$output" == *"ERROR: prod is empty: the last restore of a copy into it failed. Restore it again"* ]]
    [[ "$(cat "$CALLS")" == *"psql -U odoo -d postgres"*"SELECT datallowconn FROM pg_database WHERE datname = 'prod'"* ]]
    [[ "$(cat "$CALLS")" != *"-i incubacloud_connect"* ]]
}

@test "ensure-connect installs nothing when the server cannot say whether the database takes connections" {
    PROBE_FAILS=1 run bash "$SCRIPT" ensure-connect "$DIR" odoo prod --no-http
    [ "$status" -ne 0 ]
    [ "$status" -ne 77 ]
    [[ "$output" == *"could not ask the database server whether prod takes connections: nothing was installed"* ]]
    [[ "$(cat "$CALLS")" != *"-i incubacloud_connect"* ]]
}

@test "ensure-connect installs on a database that takes connections" {
    ALLOWCONN=t run bash "$SCRIPT" ensure-connect "$DIR" odoo prod --no-http
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"-i incubacloud_connect --stop-after-init --no-http"* ]]
}

@test "refuse-empty fails on the locked empty database, saying to restore it again" {
    # What a failed restore of a copy leaves: the rebuild stops before its
    # boot test, which would fail on it with an error of its own.
    ALLOWCONN=f run bash "$SCRIPT" refuse-empty "$DIR" odoo prod
    [ "$status" -eq 77 ]
    [[ "$output" == *"ERROR: prod is empty: the last restore of a copy into it failed. Restore it again"* ]]
    [[ "$(cat "$CALLS")" == *"psql -U odoo -d postgres"*"SELECT datallowconn FROM pg_database WHERE datname = 'prod'"* ]]
    [[ "$(cat "$CALLS")" != *"docker compose run"* ]]
}

@test "refuse-empty passes a database that takes connections, or none" {
    ALLOWCONN=t run bash "$SCRIPT" refuse-empty "$DIR" odoo prod
    [ "$status" -eq 0 ]
    : > "$CALLS"
    run bash "$SCRIPT" refuse-empty "$DIR" odoo prod
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"SELECT datallowconn FROM pg_database"* ]]
    [[ "$(cat "$CALLS")" != *"docker compose run"* ]]
}

@test "refuse-empty fails, not as empty, when the server cannot say whether the database takes connections" {
    PROBE_FAILS=1 run bash "$SCRIPT" refuse-empty "$DIR" odoo prod
    [ "$status" -eq 1 ]
    [[ "$output" == *"could not ask the database server whether prod takes connections"* ]]
    # It installs nothing, so it does not say that nothing was installed.
    [[ "$output" != *"nothing was installed"* ]]
}

@test "refuse-empty refuses a database name that is not an identifier, and missing arguments" {
    run bash "$SCRIPT" refuse-empty "$DIR" odoo "prod; drop"
    [ "$status" -eq 1 ]
    [[ "$output" == *"not a database name"* ]]
    run bash "$SCRIPT" refuse-empty "$DIR" odoo
    [ "$status" -eq 1 ]
    [[ "$(cat "$CALLS")" != *"docker"* ]]
}

# Lay the mark of a rebuild left unapplied, as copier-update does, for
# job <job> (400 by default), in the instance's directory.
_mark() {
    printf 'job=%s\nkind=build\nat=2026-12-16T12:00:00Z\n' "${1:-400}" \
        > "$DIR/.incubacloud-unapplied"
}

@test "refuse-empty lifts its own rebuild's mark when it stops on the empty database" {
    # The error says to restore it again: with the mark left, every
    # restore would be refused with «rebuild the instance first».
    _mark 400
    ALLOWCONN=f run bash "$SCRIPT" refuse-empty "$DIR" odoo prod 400
    [ "$status" -eq 77 ]
    [ ! -e "$DIR/.incubacloud-unapplied" ]
    [[ "$output" == *"Restore it again"* ]]
}

@test "refuse-empty leaves the mark of another rebuild, one without a job, and one over a database that is not empty" {
    _mark 399
    ALLOWCONN=f run bash "$SCRIPT" refuse-empty "$DIR" odoo prod 400
    [ "$status" -eq 77 ]
    [ "$(head -1 "$DIR/.incubacloud-unapplied")" = "job=399" ]
    _mark 400
    ALLOWCONN=f run bash "$SCRIPT" refuse-empty "$DIR" odoo prod
    [ "$status" -eq 77 ]
    [ -e "$DIR/.incubacloud-unapplied" ]
    ALLOWCONN=t run bash "$SCRIPT" refuse-empty "$DIR" odoo prod 400
    [ "$status" -eq 0 ]
    [ -e "$DIR/.incubacloud-unapplied" ]
    PROBE_FAILS=1 run bash "$SCRIPT" refuse-empty "$DIR" odoo prod 400
    [ "$status" -eq 1 ]
    [ -e "$DIR/.incubacloud-unapplied" ]
}

@test "ensure-connect lifts its own rebuild's mark when it stops on the empty database" {
    _mark 400
    ALLOWCONN=f run bash "$SCRIPT" ensure-connect "$DIR" odoo prod --no-http 400
    [ "$status" -eq 77 ]
    [ ! -e "$DIR/.incubacloud-unapplied" ]
    [[ "$(cat "$CALLS")" != *"-i incubacloud_connect"* ]]
}

@test "ensure-connect leaves the mark of another rebuild, one without a job, and one over a database it installs on" {
    _mark 399
    ALLOWCONN=f run bash "$SCRIPT" ensure-connect "$DIR" odoo prod --no-http 400
    [ "$status" -eq 77 ]
    [ "$(head -1 "$DIR/.incubacloud-unapplied")" = "job=399" ]
    _mark 400
    ALLOWCONN=f run bash "$SCRIPT" ensure-connect "$DIR" odoo prod --no-http
    [ "$status" -eq 77 ]
    [ -e "$DIR/.incubacloud-unapplied" ]
    ALLOWCONN=t run bash "$SCRIPT" ensure-connect "$DIR" odoo prod --no-http 400
    [ "$status" -eq 0 ]
    [ -e "$DIR/.incubacloud-unapplied" ]
    [[ "$(cat "$CALLS")" == *"-i incubacloud_connect --stop-after-init --no-http"* ]]
}

@test "ensure-connect goes headless with the option the panel hands it" {
    # 8.0 to 10.0 have no --no-http; the series' card says --no-xmlrpc.
    run bash "$SCRIPT" ensure-connect "$DIR" odoo prod --no-xmlrpc
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"odoo -d prod -i incubacloud_connect --stop-after-init --no-xmlrpc"* ]]
    [[ "$(cat "$CALLS")" != *"--no-http"* ]]
}

@test "ensure-connect asks Odoo nothing to choose the option" {
    run bash "$SCRIPT" ensure-connect "$DIR" odoo prod --no-http
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" != *"--help"* ]]
}

@test "ensure-connect refuses an option that is not a headless one" {
    run bash "$SCRIPT" ensure-connect "$DIR" odoo prod --dev=all
    [ "$status" -eq 1 ]
    [[ "$output" == *"unknown headless option"* ]]
    [[ "$(cat "$CALLS")" != *"docker"* ]]
}

@test "ensure-connect refuses to run without the headless option" {
    run bash "$SCRIPT" ensure-connect "$DIR" odoo prod
    [ "$status" -eq 1 ]
    [[ "$(cat "$CALLS")" != *"docker"* ]]
}

@test "ensure-connect boots no Odoo for a module already installed" {
    CONNECT_STATE=installed run bash "$SCRIPT" ensure-connect "$DIR" odoo prod --no-http
    [ "$status" -eq 0 ]
    [[ "$output" == *"already installed"* ]]
    [[ "$(cat "$CALLS")" != *"docker compose run"* ]]
}

@test "ensure-connect installs when the module is only half there" {
    CONNECT_STATE="to install" run bash "$SCRIPT" ensure-connect "$DIR" odoo prod --no-http
    [ "$status" -eq 0 ]
    [[ "$(cat "$CALLS")" == *"-i incubacloud_connect"* ]]
}

@test "a tilde instance directory resolves against HOME" {
    run bash "$SCRIPT" ensure-connect "~/projects/inst" odoo prod --no-http
    [ "$status" -eq 0 ]
}

@test "an unknown operation is refused" {
    run bash "$SCRIPT" explode "$DIR" arg
    [ "$status" -eq 1 ]
    [[ "$output" == *"unknown operation"* ]]
}

@test "verify-file and restore-db never print where the archive is" {
    # A handoff restored in place is named with the panel's secret.
    mkdir -p "$TMP/handoff-secretname"
    : > "$TMP/handoff-secretname/archive.zip"
    run bash "$SCRIPT" verify-file "$DIR" "$TMP/handoff-secretname/archive.zip"
    [ "$status" -eq 0 ]
    [[ "$output" != *secretname* ]]
    run bash "$SCRIPT" restore-db "$DIR" prod "$TMP/handoff-secretname/archive.zip" 1
    [ "$status" -eq 0 ]
    [[ "$output" != *secretname* ]]
    run bash "$SCRIPT" verify-file "$DIR" "$TMP/handoff-secretname/gone.zip"
    [ "$status" -ne 0 ]
    [[ "$output" != *secretname* ]]
}
