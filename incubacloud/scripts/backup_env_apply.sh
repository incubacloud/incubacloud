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
# reads the same (Compose 5.7, checked on 1-dec-2026). A service whose
# container is there and does not run (stopped, or restarting) is
# recreated with ``docker compose up --no-start --no-deps`` and not
# started: the panel's restart stops and starts the containers it finds
# (``compose_op.sh restart``), which would bring it back with the old
# keys. A service without a container gets only the files: what creates
# it reads them.
#
# Why (1-dec-2026): the credentials of a managed destination are revoked
# when the account does not pay and minted again when it does, and until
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

# Print the state of <service>'s container in the compose here (exited,
# restarting, created...), one-off containers left out as
# ic_running_services leaves them; nothing when it has none. Returns 1
# when docker cannot list them.
service_state() {
    local ids
    ids="$(docker compose ps -a -q "$1")" || return 1
    [ -n "$ids" ] || return 0
    # Word splitting is the point: one container id per word.
    # shellcheck disable=SC2086
    { docker inspect -f '{{if ne (index .Config.Labels "com.docker.compose.oneoff") "True"}}{{.State.Status}}{{end}}' $ids 2>/dev/null || true; } \
        | awk 'NF' | head -n 1
}

cd "$dir"
if [ "$#" -eq 0 ]; then
    ic_log "no service reads these files: nothing to recreate"
    exit 0
fi
if ! running="$(ic_running_services)"; then
    ic_die "could not tell which services run: the files are in place, and the services read them once recreated"
fi
recreate=()
stopped=()
declared=""
for svc in "$@"; do
    if grep -qx -- "$svc" <<<"$running"; then
        recreate+=("$svc")
        continue
    fi
    # A service this host's compose does not declare makes ``compose ps``
    # fail ("no such service"): it has no container, only the files.
    if [ -z "$declared" ] && ! declared="$(ic_compose_services)"; then
        ic_die "could not read the compose: the files are in place, and the services read them once recreated"
    fi
    if ! grep -qx -- "$svc" <<<"$declared"; then
        ic_log "$svc is not a service of this compose: only its files are written"
        continue
    fi
    if ! state="$(service_state "$svc")"; then
        ic_die "could not read the container of $svc: the files are in place, and it reads them once recreated"
    fi
    if [ "$state" = "restarting" ]; then
        # Not --no-start: that leaves it ``created`` and Docker stops
        # restarting it (the PITR agent exits 1 on purpose, to be
        # restarted); started again, it reads the new files.
        recreate+=("$svc")
    elif [ -n "$state" ]; then
        stopped+=("$svc")
    else
        ic_log "$svc has no container: it reads the new files when it is created"
    fi
done
if [ "${#stopped[@]}" -gt 0 ]; then
    ic_log "recreating ${stopped[*]} with the new files, not started"
    docker compose up --no-start --no-deps "${stopped[@]}"
fi
if [ "${#recreate[@]}" -gt 0 ]; then
    ic_log "recreating ${recreate[*]} with the new files"
    docker compose up -d --no-deps "${recreate[@]}"
fi
