#!/usr/bin/env bash
# Restore a doodba instance's database from an uploaded .zip backup.
#
# Usage:
#   restore.sh verify-file    <dir> <remote_zip> [copy|move] [postgres] [dbname]
#   restore.sh restore-db     <dir> <dbname> <remote_zip> [neutralize] [copy|move]
#   restore.sh neutralize     <dir> <dbname>
#   restore.sh set-base-url   <dir> <pg_user> <dbname> <base_url_sql> <report_url>
#   restore.sh use-mail-catcher <dir> <pg_user> <dbname>
#   restore.sh renew-neutralization <dir> <pg_user> <dbname>
#   restore.sh ensure-connect <dir> <pg_user> <dbname> <headless> [job]
#   restore.sh refuse-empty   <dir> <pg_user> <dbname> [job]
#   restore.sh drop-copy      <dir> <dbname>
#   restore.sh release-daily-copy <dir>
#
# ``restore-db`` takes an optional 4th argument (0/1, default 0): with 1
# it adds --neutralize, which runs every installed module's
# data/neutralize.sql (scheduled actions off, outgoing mail servers
# archived, external providers in test mode, database.is_neutralized=true
# → red banner). Callers that copy a production database into a staging
# instance MUST pass 1; a move between hosts must not, since that is the
# same production instance changing machines. A neutralized copy also
# loses ``incubacloud_cron_pause``: a dump taken while an update of the
# source had its crons paused (``cron_guard.sh``) carries their list, and
# the next update of the copy would switch them on again.
#
# A copy that fails to load is not left half loaded under the instance's
# name, nor its name without a database (30-dec-2026), and one to
# neutralize that fails to neutralize is not left either (12-dec-2026):
# Odoo's ``neutralize.sql`` of a module that names a column only the
# update creates aborted the whole neutralization, and the copy stayed
# there with production's scheduled actions and mail on, for a Start or a
# rebuild to serve. What the load put in the database's place, the
# database and its filestore, is dropped, and the script exits 76 after
# two last lines on stdout. ``[incubacloud] left: <state>`` is for the
# panel (``_restore_left.py``):
#   none     no data: an empty database in the copy's place that takes no
#            connections, so no Odoo serves or initializes it (``drop_copy``)
#   intact   the instance's own database, the load having failed before
#            replacing it (its oid, read before the load, is still there)
#   unknown  the copy could not be dropped; or, when it was not to be
#            neutralized, the database server could not say which database
#            is there, and nothing was dropped: it may be the instance's own
# ``[incubacloud] ERROR: ...`` says what failed, Odoo's or PostgreSQL's
# error with it, and the same in words. A stop (TERM, INT, HUP) removes
# the load's container and ends the same way. A move fails as its load
# does, or with 76 when it was not loaded whole (below), and nothing is
# dropped. ``drop-copy`` drops the database and its
# filestore the same way: for the panel, when the step of a load to
# neutralize never ended (its process killed, the server restarted) and
# said nothing.
#
# A load that ends well may have left something out: Odoo loads the dump
# with ``psql``, which goes on after a statement that fails, and throws its
# output away. So what the database server logged since the load began is
# read before anything else is done with the database, and a copy of which
# any statement failed, but those of a closed list
# (``lib/load_errors.sh``), is not kept: it ends as a load that failed
# (1-jan-2027). Nor is one without Odoo's modules in ``ir_module_module``,
# nor one that cannot be checked, nor one whose log is not whole since the
# load began: the load runs first a statement that fails (``run_load``), and
# its error has to be there. What failed in a session that is not the load's
# refuses nothing. Before the lines above, on stdout, for the panel
# (``_load_refusal``) and the job's log:
#   [incubacloud] load ignored: <n> (<kind> <n>, ...)   also when it is kept
#   [incubacloud] load failed: <statement>[: <error>]   twenty at most
#   [incubacloud] load refused: disk=<ok|full>; odoo=<ok|none|unread>; log=<ok|unread>; failed=<n>
# A load that failed says ``load refused: disk=full`` alone, when the
# server's disk filled up while it ran.
#
# ``restore-db`` makes the daily copy of the instance's backup container
# wait meanwhile, as ``backup_restore.sh`` does and with its mark (its
# header says how): a dump of a database half loaded was kept as a good
# copy, and so was a copy of the files the load replaced under it. So that
# none still runs when the load begins, the panel lays the mark before the
# archive is brought (``_hold_daily_copy`` in
# models/restore_instance_executor.py); ``verify-file`` touches it again for
# the reading, and removes it when the archive is not to be loaded (not a
# move's, which it leaves alone). Without that container, as on a staging,
# nothing is held, and a mark that cannot be laid or removed never fails the
# restore. ``restore-db`` removes it when it fails, before its load too, or
# is stopped. A load that ends well touches it again, for the update of the
# modules that follows, and ``release-daily-copy`` removes it once Odoo is
# started. Nothing updates a moved database: a move's goes with its load.
# Where nobody removes it (the load killed, the update failed), it expires;
# ``drop-copy`` removes it too.
#
# ``neutralize`` neutralizes a database already loaded, again: an update
# of its modules rewrites the records their data files do not protect
# (``noupdate`` off), scheduled actions and mail servers among them, so a
# copy updated after its load is neutralized once more before it starts.
# Odoo's own command from 16.0, the panel's SQL before (``IC_NEUTRALIZE``).
#
# Its optional 5th argument (copy/move, default copy) says whether the
# archive is a copy or the database itself: a move loads it with
# ``move``, so Odoo keeps the source's database.secret (the links it
# signed stay valid), database.uuid and web.base.url, where a copy has
# them regenerated (the base URL to http://localhost:8069). Sessions are
# not carried: they live in the data dir's sessions/, outside the archive.
#
# ``renew-neutralization`` does both, ``neutralize`` then
# ``use-mail-catcher``, on a database that says it was neutralized
# (``database.is_neutralized``), and nothing on any other: for the rebuild
# of a staging or a preview, whose update rewrites what neutralization
# switched off, without neutralizing one a person made live on
# purpose. Never on a production stack (``use-mail-catcher``). A database
# that cannot be asked fails it: no answer is not «not neutralized».
#
# ``set-base-url`` overwrites the web.base.url/report.url of the restored
# copy, which Odoo regenerates as localhost. It also drops the
# web.base.url.freeze of another address than the one written; a database
# that already has this one (an archived instance that comes back as it
# was) keeps its freeze.
#
# ``use-mail-catcher`` removes the placeholder outgoing server that
# Odoo's neutralization inserts (``neutralization - disable emails`` on
# host ``invalid``). Odoo uses any active ``ir.mail_server`` before the
# SMTP in its configuration, so while the placeholder exists every mail
# fails instead of reaching the staging's MailHog (``smtplocal:1025``).
# The real servers stay archived. Only for a staging restored with
# --neutralize: on a production stack ``smtplocal`` is the real relay.
#
# ``verify-file`` makes the bind-mounted zip readable from *inside* the
# odoo container: the SSH user and the container's odoo user are
# different UIDs, so a plain ``chmod 600`` leaves click-odoo-restoredb
# with "Path '/mnt/restore.zip' is not readable". The odoo UID is
# discovered dynamically (surviving image upgrades) and the chown/chmod
# use ``sudo`` so it works when the SSH user is a non-root sudoer, which
# every hardened host is.
#
# Then it reads the archive to its end, as the loader will, in the odoo
# container (``lib/check_archive.sh``), while the instance still runs: the
# loader drops the database before it opens the archive, and a web page
# saved as the backup, by a link that had expired, left the instance
# without one (30-dec-2026). An archive that cannot be loaded exits 71,
# after a line on stdout that names why
# (``[incubacloud] archive refused: <reason>``). Its 4th argument is the
# version of PostgreSQL the instance runs, as a dump of PostgreSQL 18 or
# later does not load whole on an earlier one, and its 5th the instance's
# database, as one of ``pg_dump --create`` may load into another. Nothing is written, and
# a stop removes the check's container. Not for a move
# (its 3rd argument, copy by default): its archive was made by the job
# before it, its customer waits meanwhile, and what it loads over is the
# empty database of a new stack, whose tables and files are then counted
# against the source's, which stays as it was.
#
# ``ensure-connect`` installs incubacloud_connect when the database lacks
# it, with an Odoo that serves nothing. On the locked empty database a
# failed restore of a copy leaves (``datallowconn`` false) it installs
# nothing and exits 77, saying to restore it again. ``headless`` is the option that
# does that on the instance's series (``--no-http`` from 11.0,
# ``--no-xmlrpc`` before), from the series' card in the panel: the
# help of Odoo 19 and later no longer lists the server's options.
# ``refuse-empty`` exits 77 on that database the same way, and installs
# nothing: a rebuild that updates asks it before its boot test and its
# update, which would fail on it with errors of their own. Both take the
# rebuild's job id last: with it, their 77 lifts that rebuild's mark of
# files left unapplied (``ic_unapplied_clear``, only that job's), which
# would otherwise refuse the restore their error asks for.
set -euo pipefail
# shellcheck source-path=SCRIPTDIR source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"
# shellcheck source-path=SCRIPTDIR source=lib/check_archive.sh
source "$(dirname "$0")/lib/check_archive.sh"
# shellcheck source-path=SCRIPTDIR source=lib/load_errors.sh
source "$(dirname "$0")/lib/load_errors.sh"

ic_require_args 2 "$#" "restore.sh <operation> <dir> ..."

op="$1"
dir="$(ic_expand_home "$2")"
shift 2

[ -d "$dir" ] || ic_die "instance directory not found: $dir"
cd "$dir"

# Neutralize a loaded database again: Odoo's own command from 16.0, the
# panel's SQL before (``IC_NEUTRALIZE``).
#   $1  database
neutralize_again() {
    ic_log "neutralizing $1 again"
    if [ "$(ic_neutralizer)" = odoo ]; then
        ic_compose_run --rm odoo odoo neutralize -d "$1"
    else
        ic_db_neutralize_args "$1"
        ic_compose_run --rm odoo "${IC_DB_ARGS[@]}"
    fi
}

# Remove the placeholder outgoing server a neutralization inserts, so the
# database sends through the stack's mail catcher (``use-mail-catcher``).
#   $1  database user
#   $2  database
use_mail_catcher() {
    ic_log "letting $2 send through the stack's mail catcher"
    # Guarded like set-base-url; matching on name and host leaves any
    # real server alone, and a database neutralized by an Odoo that
    # inserts no placeholder simply has nothing to delete.
    docker compose exec -T db psql -U "$1" -d "$2" -c \
"DO \$\$ BEGIN IF EXISTS (SELECT FROM information_schema.tables WHERE \
table_schema='public' AND table_name='ir_mail_server') THEN \
DELETE FROM ir_mail_server WHERE name='neutralization - disable emails' \
AND smtp_host='invalid'; \
END IF; END \$\$;"
}

#: The exit of ``ensure-connect`` and ``refuse-empty`` on an empty
#: database, the one a failed load of a copy leaves
#: (``_EXIT_DATABASE_EMPTY`` in models/rebuild_instance_executor.py, which
#: stops the rebuild on it).
EXIT_DATABASE_EMPTY=77

#: The exit of a load of a copy that failed, once its last lines said what
#: the instance was left with, and of a move not loaded whole
#: (``_EXIT_COPY_LOAD_FAILED`` in models/restore_instance_executor.py).
EXIT_COPY_LOAD_FAILED=76

#: The exit of ``verify-file`` on an archive the loader could not load
#: (``_EXIT_ARCHIVE_REFUSED`` in models/restore_instance_executor.py).
EXIT_ARCHIVE_REFUSED=71

#: The mark the backup container's daily copy waits for (``RESTORE_MARK``
#: in models/cloud_instance.py).
RESTORE_MARK=/tmp/ic-restore-mark

#: Set while the mark this run laid is to go with it (the EXIT traps).
held=""

# Make the daily copy wait for the load, where a backup container runs.
# Never fails.
hold_daily_copy() {
    held=1
    # shellcheck disable=SC2016  # expanded by the container's shell
    docker compose exec -T backup sh -c '
touch "$1" || exit 1
if [ -n "${JOB_100_WHEN:-}" ]; then
    echo "[incubacloud] the daily copy of this instance waits while this restore runs"
fi
' hold "$RESTORE_MARK" </dev/null 2>/dev/null || held=""
}

# Count the daily copy's wait from now. Never fails.
touch_mark() {
    docker compose exec -T backup touch "$RESTORE_MARK" \
        </dev/null >/dev/null 2>&1 || true
}

# Leave the daily copy waiting for the steps after a load that ended well,
# its time counted from now. Not after a move's. Never fails.
keep_daily_copy_held() {
    if [ -n "$held" ] && [ "$load_as" != "move" ]; then
        held=""
        touch_mark
    fi
}

# Let the daily copy run. Never fails. Apart: the traps call it with TERM
# ignored.
release_daily_copy() {
    _apart docker compose exec -T backup rm -f "$RESTORE_MARK" \
        </dev/null >/dev/null 2>&1 || true
}

# Read <remote> to its end as the loader will, and exit 71 after naming why
# when it could not be loaded (see the header). Dies when the check itself
# could not be made, which is not taken for a good archive.
#   $1  the archive on the host, readable by the container's user
#   $2  the version of PostgreSQL the instance runs, or empty
#   $3  the instance's database, or empty
check_archive() {
    local said status=0
    check_container="incubacloud-check-$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')"
    # compose run leaves on a stop's TERM, and the check would read on in
    # its container.
    trap 'trap "" TERM INT HUP; _apart docker rm -f "$check_container" >/dev/null 2>&1 || true; exit 143' TERM INT HUP
    said="$(ic_compose_run --rm --name "$check_container" --entrypoint="" \
        -v "$1:/mnt/restore.zip:ro" \
        odoo python -c "$(ic_check_archive_program)" "$2" "$3" </dev/null)" || status=$?
    trap - TERM INT HUP
    said="$(printf '%s' "$said" | tr -d '\r')"
    case "$status:${said##*$'\n'}" in
        "0:archive-check: ok") return 0 ;;
        "3:archive-check: "*) ;;
        *)
            [ -z "$said" ] || printf '%s\n' "$said"
            ic_die "the archive could not be checked: nothing was restored"
            ;;
    esac
    case "$said" in
        *$'\n'*) printf '%s\n' "${said%$'\n'*}" ;;
    esac
    ic_log "archive refused: ${said##*archive-check: }"
    exit "$EXIT_ARCHIVE_REFUSED"
}

# Print database <db>'s row of the server's catalogue as ``<oid>|<t|f>``,
# the second field whether it takes connections, or nothing when there is
# none. Fails when the database server cannot be asked. Doodba's
# entrypoint logs on stderr, so stdout is psql's answer alone; quieter at
# WARNING.
#   $1  database (an identifier)
database_row() {
    local answer
    answer="$(ic_compose_run --rm -e LOG_LEVEL=WARNING \
        odoo psql -v ON_ERROR_STOP=1 -d postgres -tA -c \
        "SELECT oid, datallowconn FROM pg_database WHERE datname = '$1'" </dev/null)" \
        || return 1
    printf '%s' "$answer" | tr -d '[:space:]'
}

# Print the oid of database <db>, or nothing when there is none. Fails
# when the database server cannot be asked.
#   $1  database (an identifier)
database_oid() {
    local row
    row="$(database_row "$1")" || return 1
    printf '%s' "${row%%|*}"
}

# Exit 77, saying to restore it again, when <db> is the empty database a
# failed restore of a copy leaves in its place (``drop_copy``): it takes
# no connections, so it is read from the server's catalogue. Returns when
# it takes connections or there is none; dies when the server cannot say,
# which is not taken for a database that is not empty.
# With <job>, the mark that rebuild laid before copier is lifted before
# the exit: its error says to restore again, and a restore refuses over
# it.
#   $1  database user
#   $2  database
#   $3  the rebuild's job id (optional)
refuse_empty() {
    local allows cannot_ask
    [[ "$2" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] \
        || ic_die "not a database name: $2"
    # Only ``ensure-connect`` would have installed something.
    cannot_ask="could not ask the database server whether $2 takes connections"
    [ "$op" != ensure-connect ] || cannot_ask+=": nothing was installed"
    allows="$(docker compose exec -T db psql -U "$1" -d postgres \
        -v ON_ERROR_STOP=1 -tA -c \
        "SELECT datallowconn FROM pg_database WHERE datname = '$2'")" \
        || ic_die "$cannot_ask"
    if [ "$(printf '%s' "$allows" | tr -d '[:space:]')" = "f" ]; then
        printf '[incubacloud] ERROR: %s\n' \
            "$2 is empty: the last restore of a copy into it failed. Restore it again; nothing was installed, so Odoo does not initialize it." >&2
        [ -z "${3:-}" ] || ic_unapplied_clear "$dir" "$3"
        exit "$EXIT_DATABASE_EMPTY"
    fi
}

# Drop database <db> and remove its filestore: what a failed load of a
# copy left. The filestore first: a database left alone is dropped
# by the next restore (``--force``), a filestore left alone would take
# the next one's inside it. What else is connected to it (the load's
# backend, when the load was stopped) is ended first. An empty database
# of the same name takes its place, and takes no connections: with none,
# the Odoo a Start brings up creates it and installs base with its default
# admin password, on the instance's address, and an Odoo before 13.0 does
# the same with an empty one it can connect to. The next restore drops it
# before its load (``restore-db``): Odoo's own drop skips a database that
# takes no connections. Apart
# (``ic_compose_run_apart``): the trap calls it with TERM ignored.
#   $1  database (an identifier)
drop_copy() {
    # shellcheck disable=SC2016  # expanded by the container's shell
    ic_compose_run_apart --rm -e LOG_LEVEL=WARNING \
        odoo sh -c 'rm -rf "/var/lib/odoo/filestore/$1" \
&& psql -v ON_ERROR_STOP=1 -d postgres -tA -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '\''$1'\'' AND pid <> pg_backend_pid()" >/dev/null \
&& dropdb --if-exists "$1" && createdb "$1" && psql -v ON_ERROR_STOP=1 -d postgres -c "ALTER DATABASE \"$1\" ALLOW_CONNECTIONS false"' sh "$1" </dev/null
}

# Say what a load of a copy that failed left, dropping the copy when one is
# in the database's place, as the step's last two lines on stdout (see the
# header). Reads ``neutralize`` (1 when the copy was to be neutralized).
#   $1  database (an identifier)
#   $2  its oid before the load, empty when there was none
#   $3  what failed, as the line begins ("Neutralization failed")
#   $4  Odoo's or PostgreSQL's error, or empty
give_up() {
    local what="$3" now
    [ -z "$4" ] || what="$what ($4)"
    now="$(database_oid "$1" 2>/dev/null)" || now="unknown"
    if [ -n "$2" ] && [ "$now" = "$2" ]; then
        ic_log "left: intact"
        what="$what; the instance's database was left as it was."
    # What cannot be read may be the copy: one to neutralize is dropped as
    # such. Otherwise it may also be a production's own database.
    elif [ "$now" = "unknown" ] && [ "$neutralize" != "1" ]; then
        ic_log "left: unknown"
        what="$what, and the database server could not say which database is there: nothing was removed. Odoo was left stopped: do not start it; restore again."
    elif drop_copy "$1" >/dev/null 2>&1; then
        ic_log "left: none"
        what="$what; the instance was left without a database. Restore again."
    else
        ic_log "left: unknown"
        what="$what, and the copy could not be removed: the database $1 holds it"
        [ "$neutralize" != "1" ] || what="$what, not neutralized"
        what="$what. Odoo was left stopped: do not start it; restore again."
    fi
    printf '[incubacloud] ERROR: %s\n' "$what"
}

# Print the error a failed load or neutralization wrote in <log>, one
# line: what psycopg2 raised (``psycopg2.errors.UndefinedColumn: ...``), or
# else PostgreSQL's ``ERROR:`` line, without its prefix. Nothing when
# neither is there.
#   $1  the log
failure_cause() {
    grep -E '^(psycopg2\.[A-Za-z0-9_.]+|ERROR): ' "$1" | tail -n 1 \
        | sed -E 's/^[^:]+: +//' || true
}

# Load <remote> with the argv in ``IC_DB_ARGS`` and, in the environment Odoo
# hands its psql, two things of ours. ``PGOPTIONS`` has the errors of the
# load's sessions, and of no other, written with their code. ``PSQLRC`` names
# what psql runs before the dump, a file of the load's own container. Its first
# line keeps what came before a statement that fails inside a transaction
# written in the dump, which would be undone without a word. Its second fails
# on purpose, for ``lib/load_errors.sh`` to find.
#   $1  the archive on the host
#   $@  after it, more options of compose run
run_load() {
    local remote="$1"
    shift
    # shellcheck disable=SC2016  # expanded by the container's shell
    ic_compose_run --rm -v "$remote:/mnt/restore.zip:ro" "$@" \
        -e "PGOPTIONS=-c log_error_verbosity=verbose" \
        odoo sh -c 'PSQLRC="$(mktemp)" && export PSQLRC \
&& printf "%s\n" "\\set ON_ERROR_ROLLBACK on" "SELECT incubacloud_load_check;" > "$PSQLRC" \
&& exec "$@"' sh "${IC_DB_ARGS[@]}"
}

# Print when it is, for ``read_load_errors``: the host's clock, which is its
# Docker's too, to the nanosecond, so nothing logged before is read.
load_begins() {
    date -u +%Y-%m-%dT%H:%M:%S.%NZ
}

# Print what the database server's log says failed since <since>, as
# ``lib/load_errors.sh`` writes it. Fails when the log cannot be read:
# ``docker compose logs`` ends well, with nothing, for a container that is
# gone or whose driver keeps no log; ``docker logs`` does not.
#   $1  when the load began (``load_begins``)
#   $2  database, for the one statement of the list that names it
read_load_errors() {
    local id
    id="$(docker compose ps -a -q db </dev/null)" || return 1
    id="${id%%$'\n'*}"
    [ -n "$id" ] || return 1
    docker logs --since "$1" "$id" 2>&1 </dev/null \
        | LC_ALL=C IC_LOAD_DATABASE="$2" awk "$(ic_load_errors_program)"
}

# Check that a load that ended well left the archive's database whole (see
# the header), and write what it found on stdout. Fails when it did not, or
# when that cannot be told.
#   $1  database
#   $2  when the load began (``load_begins``)
check_load() {
    local said rows disk=ok odoo=ok log_read=ok failed=0 check=none
    if said="$(read_load_errors "$2" "$1")" \
            && [[ "${said##*$'\n'}" =~ ^disk=(ok|full)\ failed=([0-9]+)\ check=(ok|none)$ ]]; then
        disk="${BASH_REMATCH[1]}"
        failed="${BASH_REMATCH[2]}"
        check="${BASH_REMATCH[3]}"
        case "$said" in
            *$'\n'*) printf '%s\n' "${said%$'\n'*}" ;;
        esac
    fi
    # A log that is not whole says nothing of what it lost; what it does say
    # failed is enough to refuse the load, and is named.
    if [ "$check" = none ] && [ "$failed" = 0 ]; then log_read=unread; fi
    # No row without the table, as ``count_rows`` of move_steps.sh reads it.
    rows="$(ic_compose_run --rm -e LOG_LEVEL=WARNING \
        odoo psql -v ON_ERROR_STOP=1 -d "$1" -tA -c \
"SELECT (xpath('/row/c/text()', query_to_xml('SELECT count(*) AS c FROM public.ir_module_module', false, true, '')))[1]::text \
WHERE to_regclass('public.ir_module_module') IS NOT NULL" </dev/null)" || rows=unread
    rows="$(printf '%s' "$rows" | tr -d '[:space:]')"
    case "$rows" in
        ''|0) odoo=none ;;
        *[!0-9]*) odoo=unread ;;
    esac
    [ "$disk:$odoo:$log_read:$failed" != "ok:ok:ok:0" ] || return 0
    ic_log "load refused: disk=$disk; odoo=$odoo; log=$log_read; failed=$failed"
    return 1
}

# Say on stdout that the server's disk filled up during a load that failed,
# when the database server's log or the loader's own output does: Odoo may
# fail for it with an error of its own. Never fails.
#   $1  when the load began (``load_begins``)
#   $2  the file of the loader's output
#   $3  database
say_disk_full() {
    local said
    said="$(read_load_errors "$1" "$3" 2>/dev/null)" || said=""
    if [[ "${said##*$'\n'}" == "disk=full "* ]] \
            || grep -q 'No space left on device' "$2"; then
        ic_log "load refused: disk=full"
    fi
}

# Load <remote>, a copy, into <db> and, with ``neutralize`` 1, neutralize
# it; or leave nothing of it there (see the header). Exits the script.
#   $1  database
#   $2  the archive on the host
#   $3  the database's oid before the load, empty when there is none
restore_copy() {
    local dbname="$1" remote="$2" before="$3" since
    log="$(mktemp)"
    load_container="incubacloud-restore-$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')"
    # Set while what is in the database's place may be a copy half loaded or
    # not neutralized: a stop then drops it (the trap below).
    pending_before="$before"
    pending=1
    # Run apart (``detached_step.sh``), a stop's TERM reaches this shell
    # more than once: the first leaves through the trap, which ignores the
    # others (as ``cron_guard.sh`` does). compose run leaves on the TERM
    # and the load, PID 1 of its container, would go on: removed first.
    trap 'trap "" TERM INT HUP; restore_stopped' EXIT
    trap 'trap "" TERM INT HUP; exit 143' TERM INT HUP
    # Its output goes to the log as before, and to a file the cause of a
    # failure is read from.
    since="$(load_begins)"
    if ! run_load "$remote" --name "$load_container" 2>&1 | tee "$log"; then
        say_disk_full "$since" "$log" "$dbname"
        if grep -q 'neutralize_database' "$log"; then
            give_up "$dbname" "$before" "Neutralization failed" "$(failure_cause "$log")"
        else
            give_up "$dbname" "$before" "The archive could not be loaded" "$(failure_cause "$log")"
        fi
        pending=""
        exit "$EXIT_COPY_LOAD_FAILED"
    fi
    # Loaded: the database in its place is the copy's.
    pending_before=""
    if ! check_load "$dbname" "$since"; then
        give_up "$dbname" "" "The archive was not loaded whole" ""
        pending=""
        exit "$EXIT_COPY_LOAD_FAILED"
    fi
    if [ "$neutralize" != "1" ]; then
        pending=""
        keep_daily_copy_held
        exit 0
    fi
    ic_db_neutralize_args "$dbname"
    if [ "${#IC_DB_ARGS[@]}" -gt 0 ] \
            && ! ic_compose_run --rm odoo "${IC_DB_ARGS[@]}" 2>&1 | tee "$log"; then
        give_up "$dbname" "" "Neutralization failed" "$(failure_cause "$log")"
        pending=""
        exit "$EXIT_COPY_LOAD_FAILED"
    fi
    if ! ic_compose_run --rm odoo psql -v ON_ERROR_STOP=1 -d "$dbname" \
            -c "DROP TABLE IF EXISTS incubacloud_cron_pause" 2>&1 | tee "$log"; then
        give_up "$dbname" "" "Neutralization failed" "$(failure_cause "$log")"
        pending=""
        exit "$EXIT_COPY_LOAD_FAILED"
    fi
    pending=""
    keep_daily_copy_held
    exit 0
}

# The EXIT trap of ``restore_copy``: remove the load's container, drop a
# copy left pending, let the daily copy run unless the load ended well, and
# remove the file of the log.
# shellcheck disable=SC2317  # reached through the EXIT trap
restore_stopped() {
    if [ -n "$pending" ]; then
        pending=""
        _apart docker rm -f "$load_container" >/dev/null 2>&1 || true
        give_up "$dbname" "$pending_before" "The restore was stopped" ""
    fi
    if [ -n "$held" ]; then release_daily_copy; fi
    rm -f "$log"
}

case "$op" in
    verify-file)
        ic_require_args 1 "$#" "restore.sh verify-file <dir> <remote_zip> [copy|move] [postgres] [dbname]"
        remote="$1"; load_as="${2:-copy}"; postgres="${3:-}"; dbname="${4:-}"
        if [ "$load_as" != "move" ]; then
            trap '[ "$?" -eq 0 ] || release_daily_copy' EXIT
            touch_mark
        fi
        # Its path is not printed: a handoff restored in place is named
        # with the panel's secret, and the job log has more readers than
        # the host's account.
        [ -f "$remote" ] || ic_die "backup file not found"
        # ``sudo chown`` and ``chmod`` follow a link: one in the archive's
        # place would hand the file it names to the container's user.
        [ ! -L "$remote" ] || ic_die "the backup file is a link: not used"
        ic_log "making the backup file readable inside the odoo container"
        # ``--entrypoint=''`` skips doodba's addon-linking init so
        # ``id -u`` returns immediately.
        odoo_uid="$(ic_compose_run --rm --entrypoint="" odoo id -u \
            2>/dev/null | tr -d '\r\n')"
        [ -n "$odoo_uid" ] || ic_die "could not discover the odoo container UID"
        sudo chown "$odoo_uid":"$odoo_uid" "$remote"
        sudo chmod 600 "$remote"
        if [ "$load_as" != "move" ]; then
            ic_log "reading the whole archive before anything is replaced"
            check_archive "$remote" "$postgres" "$dbname"
            ic_log "the archive can be loaded"
        fi
        ;;
    restore-db)
        ic_require_args 2 "$#" \
            "restore.sh restore-db <dir> <dbname> <remote_zip> [neutralize] [copy|move]"
        dbname="$1"; remote="$2"; neutralize="${3:-0}"; load_as="${4:-copy}"
        if [ "$neutralize" = "1" ]; then
            ic_log "restoring $dbname (neutralized)"
        elif [ "$load_as" = "move" ]; then
            ic_log "restoring $dbname (moved, not copied)"
        else
            ic_log "restoring $dbname"
        fi
        # From here on, and not from the load on: the mark laid before the
        # archive was brought goes too with what fails before the load.
        log=""
        trap 'trap "" TERM INT HUP; if [ -n "$held" ]; then release_daily_copy; fi; [ -z "$log" ] || rm -f "$log"' EXIT
        trap 'trap "" TERM INT HUP; exit 143' TERM INT HUP
        hold_daily_copy
        ic_db_load_args "$dbname" /mnt/restore.zip "$neutralize" "$load_as"
        # The locked empty database a failed restore of a copy left
        # (``drop_copy``) goes first: Odoo's own drop (``--force``) skips a
        # database that takes no connections, and the load then finds it
        # there. Not for a move, inside the cut its customer waits through,
        # onto a new stack that holds none.
        row=""
        if [ "$neutralize" = "1" ] || [ "$load_as" != "move" ]; then
            # Quoted into SQL and a shell by ``database_row`` and
            # ``drop_copy``; the panel allows no other name.
            [[ "$dbname" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] \
                || ic_die "not a database name: $dbname"
            row="$(database_row "$dbname")" \
                || ic_die "could not ask the database server which database is there: nothing was restored"
            if [ "${row#*|}" = "f" ]; then
                ic_log "dropping the empty database a failed restore left in $dbname's place"
                ic_compose_run --rm -e LOG_LEVEL=WARNING odoo dropdb "$dbname" </dev/null \
                    || ic_die "could not drop the empty database $dbname: nothing was restored"
                row=""
            fi
            restore_copy "$dbname" "$remote" "${row%%|*}"
        fi
        log="$(mktemp)"
        since="$(load_begins)"
        status=0
        run_load "$remote" 2>&1 | tee "$log" || status=$?
        if [ "$status" -ne 0 ]; then
            say_disk_full "$since" "$log" "$dbname"
            exit "$status"
        fi
        # Nothing is removed: the move's rollback undoes it.
        if ! check_load "$dbname" "$since"; then
            printf '[incubacloud] ERROR: The archive was not loaded whole.\n'
            exit "$EXIT_COPY_LOAD_FAILED"
        fi
        ;;
    neutralize)
        ic_require_args 1 "$#" "restore.sh neutralize <dir> <dbname>"
        dbname="$1"
        neutralize_again "$dbname"
        ;;
    renew-neutralization)
        ic_require_args 2 "$#" \
            "restore.sh renew-neutralization <dir> <pg_user> <dbname>"
        pg_user="$1"; dbname="$2"
        # A query that fails is no answer: taken for "not neutralized", it
        # would start a neutralized copy with what its update switched on
        # again. The step stops the job instead (11-nov-2026). A database
        # without the table (none loaded) is no neutralized one. The rule
        # is the rebuild's update's too (``ic_db_neutralized``).
        mark=0
        ic_db_neutralized "$pg_user" "$dbname" || mark=$?
        if [ "$mark" -eq 2 ]; then
            ic_die "could not read whether $dbname is neutralized: the rebuild stops here"
        fi
        if [ "$mark" -ne 0 ]; then
            ic_log "$dbname is not neutralized: left as it is"
            exit 0
        fi
        neutralize_again "$dbname"
        use_mail_catcher "$pg_user" "$dbname"
        ;;

    set-base-url)
        ic_require_args 4 "$#" \
            "restore.sh set-base-url <dir> <pg_user> <dbname> <base_url_sql> <report_url>"
        pg_user="$1"; dbname="$2"; base_url_sql="$3"; report_url="$4"
        ic_log "pointing $dbname at $base_url_sql"
        # Guarded by a DO block so it is a no-op if the restore left no
        # ir_config_parameter behind. ``base_url_sql`` arrives already
        # SQL-escaped by the caller (defence in depth on top of the
        # hostname regex constraint on cloud.instance.domain).
        docker compose exec -T db psql -U "$pg_user" -d "$dbname" -c \
"DO \$\$ BEGIN IF EXISTS (SELECT FROM information_schema.tables WHERE \
table_schema='public' AND table_name='ir_config_parameter') THEN \
DELETE FROM ir_config_parameter WHERE key='web.base.url.freeze' \
AND NOT EXISTS (SELECT FROM ir_config_parameter \
WHERE key='web.base.url' AND value='$base_url_sql'); \
INSERT INTO ir_config_parameter (key,value) VALUES \
('web.base.url','$base_url_sql'),('report.url','$report_url') \
ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value; \
END IF; END \$\$;"
        ;;
    use-mail-catcher)
        ic_require_args 2 "$#" \
            "restore.sh use-mail-catcher <dir> <pg_user> <dbname>"
        pg_user="$1"; dbname="$2"
        use_mail_catcher "$pg_user" "$dbname"
        ;;
    ensure-connect)
        ic_require_args 3 "$#" \
            "restore.sh ensure-connect <dir> <pg_user> <dbname> <headless> [job]"
        pg_user="$1"; dbname="$2"; headless="$3"; job="${4:-}"
        case "$headless" in
            --no-http|--no-xmlrpc) ;;
            *) ic_die "unknown headless option: $headless" ;;
        esac
        # The empty database a failed restore of a copy leaves in its
        # place: ``-i`` would have Odoo initialize it, base and its default
        # admin password, and the restart serve it on the instance's
        # address. Refused, so the rebuild stops here. A server that
        # cannot say installs nothing either.
        refuse_empty "$pg_user" "$dbname" "$job"
        # Installed already (a panel restored by a move, most instances):
        # booting an Odoo only to learn that took 7 s of the window a
        # moving customer waits through (QA, 2026-10-20). Any other answer,
        # none included, installs as before.
        state="$(docker compose exec -T db psql -U "$pg_user" -d "$dbname" -tA -c \
"SELECT state FROM ir_module_module WHERE name = 'incubacloud_connect'" \
            2>/dev/null || true)"
        if [ "$state" = "installed" ]; then
            ic_log "incubacloud_connect is already installed on $dbname"
            exit 0
        fi
        ic_log "ensuring incubacloud_connect is installed on $dbname"
        # Headless, so it never takes the port of an Odoo sharing its
        # network.
        ic_compose_run --rm odoo \
            odoo -d "$dbname" -i incubacloud_connect --stop-after-init "$headless"
        ;;
    refuse-empty)
        ic_require_args 2 "$#" "restore.sh refuse-empty <dir> <pg_user> <dbname> [job]"
        refuse_empty "$1" "$2" "${3:-}"
        ;;
    drop-copy)
        ic_require_args 1 "$#" "restore.sh drop-copy <dir> <dbname>"
        dbname="$1"
        [[ "$dbname" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] \
            || ic_die "not a database name: $dbname"
        ic_log "dropping $dbname and its filestore: a copy that may not be neutralized"
        drop_copy "$dbname" || ic_die "could not drop $dbname"
        release_daily_copy
        ;;
    release-daily-copy)
        ic_log "letting the daily copy run, if the instance has one"
        release_daily_copy
        ;;
    *)
        ic_die "unknown operation: $op"
        ;;
esac
