#!/usr/bin/env bash
# Take a production instance's copy with its backup container's job runner.
#
# Usage:
#   backup_create.sh run <dir> <rebind> [<name>...]
#
# Runs the container's daily job runner, as its cron does. duplicity
# records the container's host name in every copy and refuses to go on
# with a chain written under another ("Backup source host has changed"):
# the template named the container after the instance's first domain, so a
# new main domain broke the chain of an SFTP destination (job 300,
# 8-dec-2026). When that is the failure:
#
#   <rebind> 1  the panel knows no other instance holds the path, and
#               gives the names this instance's container may have had
#               (<name>...). When the previous name is one of them, the
#               script writes "[incubacloud] REBIND <current> <previous>"
#               and runs the job runner once more with
#               --allow-source-mismatch, which the runner passes on to
#               every duplicity call through OPTIONS_EXTRA. The chain goes
#               on under the current name. Any other previous name, which
#               may be an instance's that has gone, is refused as with 0,
#               its error line saying the panel cannot attribute it to
#               this instance.
#   <rebind> 0  another instance may hold the path: nothing is run again,
#               "[incubacloud] FOREIGN <previous>" and an error line name
#               the previous source and the script exits
#               EXIT_FOREIGN_SOURCE.
#
# Never a new chain: one would leave the copies before it out of every
# restore. Any other failure exits with the runner's status, its output as
# it was.
#
# Not while another copy runs in the container: the job runner dumps the
# database to the same file every time, and duplicity's lock comes only
# after the dump, so a second dump truncates the file the first copy is
# reading and that copy ends well with half a dump. The container's own
# cron (the nightly copy) runs apart from the panel's queue. When a
# duplicity or a pg_dump runs there, nothing is run and the script exits
# EXIT_BUSY. A container that cannot answer goes on, and fails as before.
#
# Nor does it wait for a restore, as the cron's run does (``JOB_100`` in the
# override, ``cloud.instance._backup_restore_gate_jobs``): the panel runs no
# copy beside a restore of the instance, and ``JOB_100_WHEN`` empty leaves
# that job out.
#
# Not of the empty database a failed restore leaves, which takes no
# connections (``restore.sh``, ``backup_restore.sh``): there is nothing to
# dump, and a restore, whose backup taken first this is, is the way out of
# it. The script writes "[incubacloud] NO-DATABASE" and exits 0 with nothing
# copied. A server that cannot say goes on, and fails as before.
#
# Not without a dump of this run: the override puts a guard in front of
# the copy (``cloud.instance._backup_copy_jobs``), which copies nothing
# when the dump is older than 60 minutes, cut short or missing, and writes
# "[incubacloud] ERROR: no fresh complete dump..." at the start of a line.
# The script then exits EXIT_NO_DUMP. The job runner echoes the whole
# command, guard included, in its own lines: only a line that starts with
# the text counts.
set -euo pipefail
# shellcheck source-path=SCRIPTDIR source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"

ic_require_args 3 "$#" "backup_create.sh run <dir> <rebind> [<name>...]"

op="$1"
dir="$(ic_expand_home "$2")"
shift 2

#: The exit of a copy refused because the destination holds copies of
#: another source that the panel cannot tell are this instance's
#: (``BackupCreateExecutor._EXIT_FOREIGN_SOURCE``).
EXIT_FOREIGN_SOURCE=27

#: The exit of a copy refused because another one runs in the backup
#: container (``BackupCreateExecutor._EXIT_BUSY``).
EXIT_BUSY=28

#: The exit of a copy refused because the database could not be dumped
#: (``BackupCreateExecutor._EXIT_NO_DUMP``).
EXIT_NO_DUMP=30

#: What duplicity writes when the chain was written under another name.
SOURCE_CHANGED="Backup source host has changed"

[ -d "$dir" ] || ic_die "instance directory not found: $dir"
cd "$dir"

# Print the value of the last line of file $1 that starts with $2.
last_value() {
    sed -n "s/^[[:space:]]*$2[[:space:]]*//p" "$1" | tail -n 1
}

# Whether $1 is one of the arguments after it.
is_one_of() {
    local name="$1" known
    shift
    for known in "$@"; do
        [ "$name" = "$known" ] && return 0
    done
    return 1
}

case "$op" in
    run)
        rebind="$1"
        shift
        if docker compose exec -T backup sh -c \
            'pgrep -x duplicity >/dev/null || pgrep -x pg_dump >/dev/null' \
            </dev/null; then
            printf '[incubacloud] ERROR: %s\n' \
                "another backup of this instance is running: nothing was copied" >&2
            exit "$EXIT_BUSY"
        fi
        # shellcheck disable=SC2016  # expanded by the container's shell
        if allows="$(docker compose exec -T backup sh -c '
echo "SELECT datallowconn FROM pg_database WHERE datname = :'"'db'"'" \
    | psql -v ON_ERROR_STOP=1 -v db="$PGDATABASE" -d postgres -tA' \
            </dev/null 2>/dev/null)" \
            && [ "$(printf '%s' "$allows" | tr -d '[:space:]')" = f ]; then
            ic_log "the database is the empty one a failed restore left: nothing was copied"
            ic_log "NO-DATABASE"
            exit 0
        fi
        out="$(mktemp)"
        trap 'rm -f "$out"' EXIT
        status=0
        docker compose exec -T -e JOB_100_WHEN= backup \
            /etc/periodic/daily/jobrunner \
            </dev/null 2>&1 | tee "$out" || status=$?
        [ "$status" -eq 0 ] && exit 0
        if grep -q '^\[incubacloud\] ERROR: no fresh complete dump' "$out"; then
            exit "$EXIT_NO_DUMP"
        fi
        grep -q "$SOURCE_CHANGED" "$out" || exit "$status"
        current="$(last_value "$out" "Current hostname:")"
        previous="$(last_value "$out" "Previous hostname:")"
        if [ "$rebind" != 1 ] || [ -z "$previous" ] \
            || ! is_one_of "$previous" "$@"; then
            printf '[incubacloud] FOREIGN %s\n' "${previous:-?}"
            if [ "$rebind" = 1 ]; then
                printf '[incubacloud] ERROR: %s\n' \
                    "the backup destination keeps copies of another source (${previous:-?}), a name the panel cannot attribute to this instance: nothing was copied" >&2
            else
                printf '[incubacloud] ERROR: %s\n' \
                    "the backup destination keeps copies of another source (${previous:-?}), which the panel cannot tell are this instance's: nothing was copied" >&2
            fi
            exit "$EXIT_FOREIGN_SOURCE"
        fi
        printf '[incubacloud] REBIND %s %s\n' "${current:-?}" "${previous:-?}"
        # The container's variable, expanded there: single quotes.
        # shellcheck disable=SC2016
        docker compose exec -T -e JOB_100_WHEN= backup sh -c \
            'OPTIONS_EXTRA="$OPTIONS_EXTRA --allow-source-mismatch" exec /etc/periodic/daily/jobrunner' \
            </dev/null
        ;;
    *)
        ic_die "unknown operation: $op"
        ;;
esac
