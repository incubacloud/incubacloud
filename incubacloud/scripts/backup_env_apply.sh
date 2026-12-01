#!/usr/bin/env bash
# Put an instance's backup credentials in place, and recreate what reads them.
#
# Usage: backup_env_apply.sh <instance_dir> <staged> <relpath> [<staged> <relpath>...] -- <service>...
#
# Each <staged> file, written owner-only in the job's directory by the
# panel, is moved to <relpath> under the instance directory
# (``.docker/backup.env``, and ``.docker/pitr.env`` with continuous
# recovery). Then the services named after ``--`` that are running now
# are recreated with ``docker compose up -d --no-deps``: compose recreates
# a service whose ``env_file`` changed, and leaves alone one whose file
# reads the same (Compose 5.7, checked on 1-dec-2026). A service that is
# not running is not started, and a stopped stack only gets the files:
# its next start reads them.
#
# Why (1-dec-2026): the credentials of a managed destination are revoked
# when the tenant does not pay and minted again when it does, and until
# then the files were only written by a deploy or a rebuild. The backups
# kept failing with the revoked keys, and so did the purge of a delete.
#
# Exit codes:
#   0   the files are in place, and the running services read them
#   26  a rebuild left its files and image unapplied here (the ``build``
#       mark of lib/common.sh): nothing was moved, as ``up`` would recreate
#       the services from the rewritten compose and image
#       (COMPOSE_OP_EXIT_UNAPPLIED in models/abstract_executor.py)
#   *   anything else failed: the directory, a move, docker
set -euo pipefail
# shellcheck source-path=SCRIPTDIR source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"

ic_require_args 3 "$#" \
    "backup_env_apply.sh <instance_dir> <staged> <relpath> [<staged> <relpath>...] -- <service>..."

dir="$(ic_expand_home "$1")"
shift

[ -d "$dir" ] || ic_die "instance directory not found: $dir"
ic_unapplied_refuse "$dir"

moved=0
while [ "$#" -gt 0 ] && [ "$1" != "--" ]; do
    [ "$#" -ge 2 ] || ic_die "a staged file without its path in the instance: $1"
    staged="$1"
    rel="$2"
    shift 2
    case "$rel" in
        "" | /* | ../* | */../* | */..) ic_die "not a path inside the instance: $rel" ;;
    esac
    [ -f "$staged" ] || ic_die "staged file not found: $staged"
    mkdir -p "$(dirname "$dir/$rel")"
    mv "$staged" "$dir/$rel"
    chmod 600 "$dir/$rel"
    ic_log "wrote $rel"
    moved=$((moved + 1))
done
[ "$moved" -gt 0 ] || ic_die "no file to write"
[ "${1:-}" = "--" ] && shift

cd "$dir"
if [ "$#" -eq 0 ]; then
    ic_log "no service reads these files: nothing to recreate"
    exit 0
fi
if ! running="$(ic_running_services)"; then
    ic_die "could not tell which services run: the files are in place, and the services read them once recreated"
fi
recreate=()
for svc in "$@"; do
    if grep -qx -- "$svc" <<<"$running"; then
        recreate+=("$svc")
    else
        ic_log "$svc is not running: it reads the new files when it starts"
    fi
done
if [ "${#recreate[@]}" -eq 0 ]; then
    exit 0
fi
ic_log "recreating ${recreate[*]} with the new files"
docker compose up -d --no-deps "${recreate[@]}"
