#!/usr/bin/env bash
# Restore a production instance's database from its duplicity backup.
#
# Usage:
#   backup_restore.sh refuse-busy <dir>
#   backup_restore.sh restore    <dir> <dbname> <time>
#   backup_restore.sh dropdb     <dir> <dbname>
#   backup_restore.sh createdb   <dir> <dbname>
#   backup_restore.sh import-sql <dir> <dbname>
#   backup_restore.sh discard-dump <dir> <dbname>
#
# The four container-side steps of the documented doodba restore flow.
# The executor keeps them as separate labelled steps (each with
# stop_on_failure) so a failed restore aborts before dropdb/createdb ever
# run — a failed restore must never fall through to destroying the
# production database and importing a stale/absent dump.
#
# ``$DST``/``$SRC`` are the duplicity destination and source paths
# defined *inside* the backup container, so the commands are single-
# quoted to reach it unexpanded. <time> is a duplicity timestamp already
# validated panel-side by validate_dup_time().
#
# The container's own cron dumps the database as it runs now into the very
# file the store gives the backup's dump back as, $SRC/<dbname>.sql: with
# that copy between the restore and the import, today's data would be
# loaded and the job would end well. So:
#
#   * ``refuse-busy`` refuses while a copy runs, before Odoo is stopped;
#   * ``restore`` refuses it again, sets the backup's dump apart under a
#     name the cron does not write as soon as the store gave it back, and
#     refuses when a copy ran meanwhile;
#   * ``import-sql`` loads the dump set apart, and removes it;
#   * ``discard-dump`` removes it when the restore ends before the import
#     has run (the executor asks it from its closing hook, on a failure or
#     a stop): left in $SRC, the next copies would carry it. It is also the
#     last step of a restore that went on, for the mark below. A stop during
#     ``restore`` kills the client of the exec and not duplicity, which
#     goes on in the container: ``discard-dump`` removes the restore's
#     mark too, and ``restore`` sets nothing apart without it.
#
# The mark also makes the container's daily copy wait
# (``cloud.instance.backup_restore_gate``, which names the same path), for
# as long as a step may take after the last touch. ``restore`` leaves it for
# the import when it ends well and removes it otherwise. ``import-sql``
# touches it when the load starts and again when it ends well: a dump taken
# while the modules are updated next holds their ``ALTER TABLE``, or takes
# the update down in a deadlock. Once Odoo is started ``discard-dump``
# removes it; after an update that failed it expires. A load that fails
# removes it.
#
# ``restore`` also refuses a backup whose dump of the database is missing
# or cut, before the drop. After it, a ``createdb`` or an ``import-sql``
# that fails leaves an empty database that takes no connections in the
# database's place, as a failed load of ``restore.sh`` does (its header
# says why), and says on stdout what is there:
# ``[incubacloud] left: none``, or ``left: unknown`` when it could not.
#
# Exit codes:
#   28  a copy of this instance runs, or ran during the restore: the
#       database is as it was
#   30  the backup holds no complete dump of the database, which is as it
#       was
#   *   anything else failed; the job log says what
set -euo pipefail
# shellcheck source-path=SCRIPTDIR source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"

ic_require_args 2 "$#" "backup_restore.sh <operation> <dir> ..."

op="$1"
dir="$(ic_expand_home "$2")"
shift 2

# A copy runs, or ran during the restore (``BackupRestoreExecutor``).
readonly EXIT_BUSY=28

[ -d "$dir" ] || ic_die "instance directory not found: $dir"
cd "$dir"

# Leave an empty database that takes no connections in <db>'s place, and
# say on stdout what is there (see the header). Never fails.
#   $1  database
lock_empty() {
    # shellcheck disable=SC2016  # expanded by the container's shell
    if docker compose exec -T backup sh -c '
dropdb --if-exists "$1" && createdb "$1" \
    && psql -v ON_ERROR_STOP=1 -d postgres -c "ALTER DATABASE \"$1\" ALLOW_CONNECTIONS false"
' lock "$1" </dev/null >/dev/null; then
        ic_log "left: none"
    else
        ic_log "left: unknown"
    fi
}

# refuse_busy: end with EXIT_BUSY while a copy runs in the backup
# container, the panel's or its own cron's (as backup_create.sh does).
refuse_busy() {
    if docker compose exec -T backup sh -c \
        'pgrep -x duplicity >/dev/null || pgrep -x pg_dump >/dev/null' \
        </dev/null; then
        printf '[incubacloud] ERROR: %s\n' \
            "a backup of this instance is running: nothing was restored" >&2
        exit "$EXIT_BUSY"
    fi
}

case "$op" in
    refuse-busy)
        refuse_busy
        ;;
    restore)
        ic_require_args 2 "$#" "backup_restore.sh restore <dir> <dbname> <time>"
        dbname="$1"; when="$2"
        refuse_busy
        ic_log "restoring the backup store into the container ($when)"
        # duplicity gives each file back with the date it had, so a dump
        # younger than the mark is the cron's, not the backup's. The one
        # the container had goes first: a backup without this database's
        # dump would leave it there to be loaded as if it were its own.
        # shellcheck disable=SC2016  # expanded by the container's shell
        docker compose exec -T backup sh -c '
set -eu
dump="$SRC/$1.sql"
mark=/tmp/ic-restore-mark
rm -f "$dump" "$dump.restored"
trap "rm -f $mark" EXIT
touch "$mark"
if [ -n "${JOB_100_WHEN:-}" ]; then
    echo "[incubacloud] the daily copy of this instance waits while this restore runs"
fi
# A failed restore ends with 1 whatever duplicity exited with: duplicity
# exits 30 on an unhandled error, the code of "no complete dump" below.
dup restore --time "$2" --force "$DST" "$SRC" || exit 1
if pgrep -x duplicity >/dev/null || pgrep -x pg_dump >/dev/null \
    || [ -n "$(find "$dump" -newer "$mark" 2>/dev/null)" ]; then
    echo "[incubacloud] ERROR: a backup of this instance ran during the restore: the database was not touched" >&2
    exit 28
fi
if ! tail -c 300 "$dump" 2>/dev/null | grep -q "dump complete"; then
    echo "[incubacloud] ERROR: the backup holds no complete dump of the database $1: the database was not touched" >&2
    exit 30
fi
# Discarded meanwhile (``discard-dump``): nothing will load it.
[ -e "$mark" ] || exit 1
mv "$dump" "$dump.restored"
trap - EXIT
' restore "$dbname" "$when" </dev/null
        ;;
    dropdb)
        ic_require_args 1 "$#" "backup_restore.sh dropdb <dir> <dbname>"
        dbname="$1"
        ic_log "dropping database $dbname"
        docker compose exec -T backup dropdb --if-exists "$dbname"
        ;;
    createdb)
        ic_require_args 1 "$#" "backup_restore.sh createdb <dir> <dbname>"
        dbname="$1"
        ic_log "creating database $dbname"
        status=0
        docker compose exec -T backup createdb "$dbname" || status=$?
        [ "$status" -eq 0 ] || lock_empty "$dbname"
        exit "$status"
        ;;
    import-sql)
        ic_require_args 1 "$#" "backup_restore.sh import-sql <dir> <dbname>"
        dbname="$1"
        ic_log "importing the restored SQL into $dbname"
        failed=0
        # shellcheck disable=SC2016  # expanded by the container's shell
        docker compose exec -T backup sh -c '
dump="$SRC/$1.sql.restored"
mark=/tmp/ic-restore-mark
status=0
touch "$mark"
psql -v ON_ERROR_STOP=1 -d "$1" -f "$dump" || status=$?
rm -f "$dump"
if [ "$status" -eq 0 ]; then touch "$mark"; else rm -f "$mark"; fi
exit "$status"
' import "$dbname" || failed=$?
        [ "$failed" -eq 0 ] || lock_empty "$dbname"
        exit "$failed"
        ;;
    discard-dump)
        ic_require_args 1 "$#" "backup_restore.sh discard-dump <dir> <dbname>"
        dbname="$1"
        ic_log "removing the dump set apart for $dbname, if any, and letting the daily copy run"
        # The mark goes first: a ``restore`` still running in the container
        # sets nothing apart without it.
        # shellcheck disable=SC2016  # expanded by the container's shell
        docker compose exec -T backup sh -c \
            'rm -f /tmp/ic-restore-mark "$SRC/$1.sql.restored"' \
            discard "$dbname" </dev/null
        ;;
    *)
        ic_die "unknown operation: $op"
        ;;
esac
