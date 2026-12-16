#!/usr/bin/env bash
# Run click-odoo-update with the instance's crons paused.
#
# Usage: cron_guard.sh <update|update-copy> <instance_dir> <db> <pg_user> [tries] [interval]
#
# ``update`` is the guard of a production and of a restore. ``update-copy``
# is a rebuild's outside production: once no cron runs, a database that
# says it is a neutralized copy (``database.is_neutralized``) has its
# running ``odoo`` stopped before the update, and the rebuild's restart
# starts it again (16-dec-2026). Left running, its Odoo collided with the
# update and ran the scheduled actions the update switched on again before
# the rebuild neutralized the copy once more. Nothing here starts it: any
# exit after the stop leaves it stopped, and only another rebuild puts the
# copy back in service. A copy whose database does not answer while its
# ``odoo`` runs is not updated at all.
#
# Odoo refuses to modify an ``ir_cron`` row while its job is executing
# (``lock_for_update`` uses SKIP LOCKED and raises), so a module update
# that ships a cron record dies with a ParseError whenever a tick is in
# flight — a coin flip on every rebuild.
#
# Pausing has to skip the running rows too: a plain ``UPDATE`` on a row
# a cron holds would block until the job finishes, turning a fast,
# clean failure into a hung deploy. So each pass grabs whatever is free
# (``FOR UPDATE SKIP LOCKED``), records it, and deactivates it; rows
# still held by a running tick stay active and are retried on the next
# pass, once their job has finished. Deactivating first is what makes
# it converge: the scheduler cannot start anything new.
#
# Exit codes:
#   0   update ran (its own status is propagated)
#   75  crons were still running after the budget — nothing was updated,
#       the caller reschedules the job instead of failing it
#   1   nothing was updated: the running crons, the mark or the running
#       services could not be read, ``odoo`` could not be stopped, or a
#       copy's database did not answer while its ``odoo`` ran
#   *   whatever click-odoo-update returned
#
# A count of the running crons that fails is not taken for none: stopping
# Odoo or updating while a cron runs is the lock timeout the guard is
# there for. That pass waits like a busy one.
#
# The paused ids live in a marker table inside the instance DB so a
# crashed run can be recovered by the next one; an EXIT trap restores
# them on every normal path, including failure and a stop (TERM, INT,
# HUP), and on a stop it first removes the update's container. A KILL
# leaves them paused, with their list, for the next run.
set -euo pipefail
# shellcheck source-path=SCRIPTDIR source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"

ic_require_args 4 "$#" \
    "cron_guard.sh <update|update-copy> <instance_dir> <db> <pg_user> [tries] [interval]"

op="$1"
dir="$(ic_expand_home "$2")"
db="$3"
pg_user="$4"
tries="${5:-12}"
interval="${6:-15}"

[ "$op" = "update" ] || [ "$op" = "update-copy" ] \
    || ic_die "unknown operation: $op"
[ -d "$dir" ] || ic_die "instance directory not found: $dir"
cd "$dir"

MARKER="incubacloud_cron_pause"
EXIT_CRONS_BUSY=75

# Every query is best-effort: a stopped instance (a sleeping one)
# has no database to talk to, and no crons running either — in that
# case the guard simply gets out of the way.
_psql() {
    docker compose exec -T db psql -U "$pg_user" -d "$db" -tAc "$1" 2>/dev/null
}

# Put the paused crons back and drop their list. One ``psql -c`` runs both
# statements in one transaction: both are done or neither is, and a list
# that is kept is what the next run restores the crons from.
_resume() {
    _apart docker compose exec -T db psql -U "$pg_user" -d "$db" -tAc \
        "UPDATE ir_cron SET active = true
         WHERE id IN (SELECT id FROM $MARKER);
         DROP TABLE IF EXISTS $MARKER" >/dev/null 2>&1 || true
}

# The name of the update's container, set before it starts.
update_container=""

# Set once the marker table may hold paused crons; only then is there
# something for the trap to put back.
paused=""

# Run click-odoo-update in a container with a name of its own, so the
# trap can remove it. Sets ``update_container``; returns the update's
# status.
_run_update() {
    update_container="incubacloud-update-$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')"
    ic_compose_run --name "$update_container" --rm odoo \
        click-odoo-update --database "$db"
}

# When this run stopped the copy's ``odoo`` (seconds since the epoch);
# empty while it runs as it was.
stopped_at=""

# Stop the copy's ``odoo`` when it runs, before its update: one that does
# not run (a restore's, a stack stopped) is left as it is. The first line
# is fixed: the executor and the QA read it. Dies, with nothing updated,
# when the services cannot be read or the stop fails; the trap puts the
# crons back. Sets ``stopped_at``.
_stop_odoo() {
    local running
    running="$(ic_running_services)" \
        || ic_die "could not read the services running in $dir: nothing was updated"
    grep -qx odoo <<<"$running" || return 0
    ic_log "neutralized copy: stopping odoo until the restart"
    docker compose stop odoo \
        || ic_die "could not stop odoo: nothing was updated"
    stopped_at="$(date +%s)"
}

# Run the update, say how long this run has kept odoo stopped when it
# stopped it, and exit with the update's status.
_update_and_exit() {
    local rc=0
    _run_update || rc=$?
    if [ -n "$stopped_at" ]; then
        local held=$(( $(date +%s) - stopped_at ))
        if [ "$rc" -eq 0 ]; then
            ic_log "neutralized copy: odoo stopped for ${held}s so far; «Restart instance» starts it"
        else
            ic_log "neutralized copy: odoo stopped for ${held}s so far; it stays stopped until a rebuild restarts it"
        fi
    fi
    exit "$rc"
}

# Remove the update's container, if one was started. On a stop, ``docker
# compose run`` passes the TERM on to the container and leaves at once,
# and click-odoo-update, its PID 1 with no handler, ignores it: left
# there, the update would go on with the crons running again. After an
# update that ended, there is no such container any more.
# shellcheck disable=SC2317  # reached through the EXIT trap below
_remove_update() {
    [ -n "$update_container" ] || return 0
    _apart docker rm -f "$update_container" >/dev/null 2>&1 || true
}

# Run apart (``detached_step.sh``), a stop sends TERM to the step's whole
# session and the ``timeout`` that runs the step sends it once more to its
# process group: this shell gets it two or three times. Left to bash's
# default, one that lands while bash goes into the trap kills it there,
# and the crons stay paused (or the update's container stays up). Handled,
# the first TERM leaves through the trap, and the trap ignores the others;
# its docker calls, which do not keep an ignored TERM, run apart
# (``_apart``). The crons are put back only when some were paused.
trap 'trap "" TERM INT HUP; _remove_update; [ -z "$paused" ] || _resume' EXIT
trap 'trap "" TERM INT HUP; exit 143' TERM INT HUP

# One query says whether the database answers and has crons to pause.
if ! has_crons="$(_psql "SELECT to_regclass('public.ir_cron') IS NOT NULL")"; then
    if [ "$op" = "update-copy" ]; then
        # Updated with its odoo running, a copy would run what the update
        # switches on again.
        running="$(ic_running_services)" \
            || ic_die "$db does not answer while odoo runs: nothing was updated"
        if grep -qx odoo <<<"$running"; then
            ic_die "$db does not answer while odoo runs: nothing was updated"
        fi
    fi
    ic_log "instance database unreachable — running the update unguarded"
    _run_update
    exit $?
fi
if [ "$has_crons" != "t" ]; then
    # The empty database a failed restore leaves: «Ensure
    # incubacloud_connect» stops the rebuild with its message.
    ic_log "$db has no scheduled actions — updating it as it is"
    _run_update
    exit $?
fi

# Only a copy that says it is neutralized has its odoo stopped. Read
# before anything is paused.
neutralized=""
if [ "$op" = "update-copy" ]; then
    mark=0
    ic_db_neutralized "$pg_user" "$db" || mark=$?
    case "$mark" in
        0) neutralized=1 ;;
        2) ic_die "could not read whether $db is neutralized: nothing was updated" ;;
    esac
fi

# A previous run may have died between pause and resume.
_resume
paused=1
_psql "CREATE TABLE IF NOT EXISTS $MARKER (id integer PRIMARY KEY)" >/dev/null

ic_log "pausing crons (up to $tries × ${interval}s for in-flight ticks)"
left=""
for _ in $(seq 1 "$tries"); do
    # One transaction: pick every cron nobody is running, remember it,
    # switch it off.
    _psql "WITH picked AS (
               SELECT id FROM ir_cron WHERE active FOR UPDATE SKIP LOCKED
           ), saved AS (
               INSERT INTO $MARKER (id) SELECT id FROM picked
               ON CONFLICT DO NOTHING
           )
           UPDATE ir_cron SET active = false
           WHERE id IN (SELECT id FROM picked)" >/dev/null || true

    left="$(_psql "SELECT count(*) FROM ir_cron WHERE active")" || left=""
    if ! [[ "$left" =~ ^[0-9]+$ ]]; then
        ic_log "could not count the running crons — waiting ${interval}s"
        sleep "$interval"
        continue
    fi
    if [ "$left" -eq 0 ]; then
        ic_log "no cron is running — updating"
        [ -z "$neutralized" ] || _stop_odoo
        _update_and_exit
    fi
    ic_log "$left cron(s) still executing — waiting ${interval}s"
    sleep "$interval"
done

# Unread on the last pass: whether crons still run is not known.
[[ "$left" =~ ^[0-9]+$ ]] \
    || ic_die "could not read the running crons of $db: nothing was updated"

busy="$(_psql "SELECT string_agg(cron_name, ', ')
               FROM ir_cron WHERE active" || echo '?')"
ic_log "crons still executing after the budget: ${busy:-?}"
exit "$EXIT_CRONS_BUSY"
