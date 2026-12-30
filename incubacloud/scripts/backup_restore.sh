#!/usr/bin/env bash
# Restore a production instance's database from its duplicity backup.
#
# Usage:
#   backup_restore.sh refuse-busy <dir>
#   backup_restore.sh restore    <dir> <dbname> <time>
#   backup_restore.sh dropdb     <dir> <dbname>
#   backup_restore.sh createdb   <dir> <dbname>
#   backup_restore.sh import-sql <dir> <dbname>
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
#   * ``import-sql`` loads the dump set apart, and removes it.
#
# Exit codes:
#   28  a copy of this instance runs, or ran during the restore: the
#       database is as it was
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
touch "$mark"
dup restore --time "$2" --force "$DST" "$SRC"
if pgrep -x duplicity >/dev/null || pgrep -x pg_dump >/dev/null \
    || [ -n "$(find "$dump" -newer "$mark" 2>/dev/null)" ]; then
    echo "[incubacloud] ERROR: a backup of this instance ran during the restore: the database was not touched" >&2
    exit 28
fi
if [ ! -f "$dump" ]; then
    echo "[incubacloud] ERROR: the backup holds no dump of the database $1: the database was not touched" >&2
    exit 1
fi
mv "$dump" "$dump.restored"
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
        docker compose exec -T backup createdb "$dbname"
        ;;
    import-sql)
        ic_require_args 1 "$#" "backup_restore.sh import-sql <dir> <dbname>"
        dbname="$1"
        ic_log "importing the restored SQL into $dbname"
        # shellcheck disable=SC2016  # expanded by the container's shell
        docker compose exec -T backup sh -c '
dump="$SRC/$1.sql.restored"
status=0
psql -v ON_ERROR_STOP=1 -d "$1" -f "$dump" || status=$?
rm -f "$dump"
exit "$status"
' import "$dbname"
        ;;
    *)
        ic_die "unknown operation: $op"
        ;;
esac
