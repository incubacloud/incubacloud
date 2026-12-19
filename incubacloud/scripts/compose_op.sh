#!/usr/bin/env bash
# Run a docker compose lifecycle operation on an instance directory.
#
# Usage: compose_op.sh <instance_dir> <up|start|stop|restart|down|check-project> [service...]
#
# With no service names the operation applies to the whole stack; the
# move flow passes an explicit list to quiesce ``odoo`` while ``db`` and
# ``backup`` keep running at the source; the destination's stop at the
# start of a move takes ``backup`` with ``odoo``.
#
# A ``down`` of the whole stack also removes the volumes of its compose
# project that the compose no longer declares (``remove_leftover_volumes``).
# In a directory whose compose cannot be read it removes what compose
# started from there by its labels, and the volumes and networks of its
# project, which its .env names when no container is left; nothing when
# there is neither (``down_without_compose``). ``check-project`` runs only the check that
# goes before a whole ``down`` (``refuse_shared_project``), so a teardown
# can stop on it before it removes anything else.
#
# ``down`` and ``check-project`` tolerate a missing directory: tearing
# down an instance whose folder is already gone is a success, not a
# failure. The other operations require it — a missing directory there
# means the caller is out of sync with the host, and silently doing
# nothing would report a started instance that does not exist.
#
# Exit codes:
#   0   the operation ran, and so did the steps that follow it
#   24  the operation ran, but what the steps that follow it need could
#       not be read (see ``unchecked`` below); the executors take it for
#       a step done, with a warning (COMPOSE_OP_EXIT_UNCHECKED in
#       models/abstract_executor.py)
#   26  a rebuild left its files and image unapplied here (the mark of
#       lib/common.sh), and the containers the project has are not the
#       services its rewritten compose declares: nothing was run
#       (COMPOSE_OP_EXIT_UNAPPLIED)
#   27  the same mark, with the containers matching: ``up`` started the
#       existing containers instead, the previous build, and the steps
#       that follow ran (COMPOSE_OP_EXIT_PREVIOUS_BUILD); it goes before
#       the 24, whose warnings stay in the log
#   28  a ``down`` of the whole stack or a ``check-project`` found
#       containers of the same compose project started from another
#       directory, or one without the label that tells: a ``down`` would
#       remove them and their volumes too. Nothing was run
#       (COMPOSE_OP_EXIT_SHARED_PROJECT)
#   *   whatever docker compose returned
set -euo pipefail
# shellcheck source-path=SCRIPTDIR source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"

ic_require_args 2 "$#" \
    "compose_op.sh <instance_dir> <up|start|stop|restart|down|check-project> [service...]"

dir="$(ic_expand_home "$1")"
op="$2"
shift 2

if [ ! -d "$dir" ]; then
    if [ "$op" = "down" ] || [ "$op" = "check-project" ]; then
        ic_log "directory $dir not found, nothing to shut down."
        exit 0
    fi
    ic_die "instance directory not found: $dir"
fi

cd "$dir"

# The services of the project's containers, one per line, sorted, one-off
# containers left out. Read by the compose's working-directory label, as
# project_containers_check.sh does, not with ``docker compose ps``, which
# reads the rewritten compose and may leave out a container it no longer
# names. Returns 1 when docker cannot list them.
project_services() {
    local label=com.docker.compose.project.working_dir resolved listed
    resolved="$(readlink -f .)"
    listed="$(docker ps -a --filter "label=$label=$resolved" \
        --format '{{.Label "com.docker.compose.service"}}|{{.Label "com.docker.compose.oneoff"}}')" \
        || return 1
    awk -F'|' '$1 != "" && $2 != "True" { print $1 }' <<<"$listed" | sort -u
}

# What a rebuild left unapplied allows (#96, F2 of 13-nov-2026). Copier
# has rewritten the compose and the build may have retagged the image, and
# ``up`` would recreate the containers from them, untried. ``start`` and
# ``restart`` recreate nothing: they bring back the previous build, but
# from the rewritten compose's list of services, so only when the project
# has a container for every service it declares and none it no longer
# does. A sidecar the new compose drops would stay down, and odoo would
# run without the egress it filtered. Then ``up`` becomes ``start``, and
# the script ends with EXIT_PREVIOUS_BUILD. Otherwise, or when either
# list cannot be read, it exits EXIT_UNAPPLIED before running anything.
# Only a mark of a build: a plan change's (``files``) rewrote files alone,
# which its own restart would have recreated the containers from.
EXIT_UNAPPLIED=26
EXIT_PREVIOUS_BUILD=27
previous_build=0
case "$op" in
    up | start | restart)
        if ic_unapplied_read "$dir" && [ "$IC_UNAPPLIED_KIND" = build ]; then
            declared=""
            existing=""
            if declared="$(ic_compose_services)" \
                && existing="$(project_services)"; then
                declared="$(sort -u <<<"$declared" | awk NF)"
            else
                declared=""
            fi
            if [ -z "$declared" ] || [ "$declared" != "$existing" ]; then
                if [ -z "$declared" ]; then
                    why="the compose or the project's containers could not be read"
                else
                    missing="$(comm -23 <(printf '%s\n' "$declared") <(printf '%s\n' "$existing") | awk NF | paste -sd ' ' -)"
                    extra="$(comm -13 <(printf '%s\n' "$declared") <(printf '%s\n' "$existing") | awk NF | paste -sd ' ' -)"
                    why="services without a container: ${missing:-none}; containers the compose no longer names: ${extra:-none}"
                fi
                ic_warn "refusing to $op: the previous build cannot be started as it was (${why})"
                printf '[incubacloud] ERROR: %s\n' "$(ic_unapplied_message)" >&2
                exit "$EXIT_UNAPPLIED"
            fi
            ic_warn "rebuild #${IC_UNAPPLIED_JOB:-?} left its files and image unapplied: starting the previous build's containers as they are, without recreating them"
            [ "$op" != up ] || op=start
            previous_build=1
        fi
        ;;
esac

# Whether the operation may start odoo: it names no service (the whole
# stack) or names odoo among them.
#   $@  the service names the caller passed
starts_odoo() {
    [ "$#" -eq 0 ] && return 0
    local svc
    for svc in "$@"; do
        [ "$svc" = "odoo" ] && return 0
    done
    return 1
}

# What each step below may have left wrong, added when what it needs —
# the compose, what runs, odoo's routes — could not be read. A failed
# read is not a stack without the step: taken for one, it would leave
# odoo with the wrong egress and nothing said so (the same compose read
# failed once in the rebuild's boot test, QA, the pull request preview
# walk 6f6, 2026-10-22). The operation has already run by then and did
# what it was asked, so each step that applies still gets its turn, and
# the script ends with EXIT_UNCHECKED once they all had it: not a
# failure, but a warning the job log keeps. The health probe catches
# what is left: an unfiltered route by odoo_net_setup's healthcheck, an
# odoo outside its gatekeeper's network, or with its gatekeeper stopped,
# by the routes odoo has.
unchecked=()
EXIT_UNCHECKED=24

# The exit status of a stop that failed in a restart of the whole stack:
# the steps below still run on what the start brought up, and the script
# ends with it.
stop_status=0

# odoo_net_setup, the egress sidecar of a staging with an allowlist,
# shares odoo's network namespace and replaces its default route once,
# when the sidecar starts. Starting odoo again hands it a fresh namespace
# with Docker's own route, straight out, while the sidecar stays up in the
# old one: a stop and start of odoo (a restore) did it every time, and a
# restart that started the sidecar before odoo did it on a host
# (2026-10-08). So once odoo runs, the sidecar is restarted, which
# replaces the route in the namespace odoo has now. A stack without the
# sidecar, or with odoo not running, is left as it is.
reinject_egress_route() {
    local services running
    if ! services="$(ic_compose_services)"; then
        ic_warn "odoo_net_setup was not restarted after odoo: if this stack has it, odoo's default route may be the unfiltered one"
        unchecked+=("odoo's default route may be the unfiltered one")
        return 0
    fi
    grep -qx odoo_net_setup <<<"$services" || return 0
    if ! running="$(ic_running_services)"; then
        ic_warn "could not tell whether odoo runs, so odoo_net_setup was not restarted after it: odoo's default route may be the unfiltered one"
        unchecked+=("odoo's default route may be the unfiltered one")
        return 0
    fi
    grep -qx odoo <<<"$running" || return 0
    ic_log "restarting odoo_net_setup after odoo, so odoo's default route is the filtered one"
    docker compose restart odoo_net_setup
}

# Print the interfaces odoo has a route through, other than its
# loopback, one per line: the first column of its /proc/net/route, and
# the device of each line of its /proc/net/ipv6_route that is neither
# link-local nor multicast. An interface alone says nothing: the
# namespace odoo is left in keeps every interface but Docker's — a
# bridge the gatekeeper made, the tunnels the kernel adds to each new
# namespace — and an interface that is up keeps its IPv6 link-local and
# multicast routes there, but it loses every other route. procfs is
# mounted in every container and readable by any user, and the files
# show the namespace of the process reading them, which ``docker compose
# exec`` puts in odoo's; where IPv6 is off, the second one is missing.
# Returns 1 when they could not be read, in 30 seconds at most.
odoo_routed_interfaces() {
    local routes
    routes="$(timeout 30 docker compose exec -T odoo sh -c \
        'cat /proc/net/route && { cat /proc/net/ipv6_route 2>/dev/null || true; }')" \
        || return 1
    grep -q '^Iface' <<<"$routes" || return 1
    awk '
        $1 == "Iface" { next }
        NF == 11 && $1 != "lo" { print $1 }
        NF == 10 && $10 != "lo" && $1 !~ /^(fe[89ab]|ff)/ { print $10 }
    ' <<<"$routes" | sort -u
}

# Whether the compose, read now, declares gatekeeper. Asked only once a
# reading the next step needs has failed, to tell a stack without
# gatekeeper, which has nothing to check, from one the step could not
# check. Succeeds when it declares it, and when it cannot be read either.
may_have_gatekeeper() {
    local services
    services="$(ic_compose_services)" || return 0
    grep -qx gatekeeper <<<"$services"
}

# gatekeeper, the egress of a staging rendered by template v10, owns the
# network namespace odoo runs in (network_mode: service:gatekeeper) and
# gets a new one every time it starts, while a running odoo stays in the
# one it joined, left without a route: no database, and nothing reaches
# it. A restart of gatekeeper by name leaves it so, and so do a recreated
# gatekeeper and an ``up`` that starts a stopped one (Docker 29, Compose
# 5). So once the operation is done, odoo is asked which interfaces it
# has a route through, and restarted when there is none but its
# loopback, which puts it in the namespace gatekeeper has now. Neither
# the compose nor which services the operation named is asked: odoo on
# a network of its own always has a route, so a stack without
# gatekeeper is left as it is, as is an odoo not running. Only when a
# reading fails is the compose read, and a stack it shows without
# gatekeeper is left as it is too.
rejoin_gatekeeper() {
    local running interfaces
    if ! running="$(ic_running_services)"; then
        may_have_gatekeeper || return 0
        ic_warn "could not tell whether odoo runs, so its network was not checked: if this stack has a gatekeeper, odoo may be left in its old namespace, with no network at all"
        unchecked+=("odoo may be left in gatekeeper's old namespace, with no network at all")
        return 0
    fi
    grep -qx odoo <<<"$running" || return 0
    if ! interfaces="$(odoo_routed_interfaces)"; then
        may_have_gatekeeper || return 0
        ic_warn "could not read odoo's routes, so its network was not checked: if this stack has a gatekeeper, odoo may be left in its old namespace, with no network at all"
        unchecked+=("odoo may be left in gatekeeper's old namespace, with no network at all")
        return 0
    fi
    [ -z "$interfaces" ] || return 0
    ic_log "odoo has no route but its loopback: restarting it, so it runs in the network gatekeeper has now"
    docker compose restart odoo
}

# Print the name of the compose project in the current directory, as
# ``docker compose`` resolves it (COMPOSE_PROJECT_NAME in .env, the
# compose's ``name:``, the folder's name): the first line of
# ``docker compose config``, without the quotes it writes around a name
# that reads as a YAML scalar (``name: "2026-12-05"``). Returns 1 when it
# cannot be read.
compose_project_name() {
    local name
    name="$(docker compose config 2>/dev/null \
        | sed -n '1s/^name: *//p' | sed "s/^[\"']//; s/[\"']\$//")" \
        || return 1
    [ -n "$name" ] || return 1
    printf '%s\n' "$name"
}

# Print the working directories of compose project <project>'s
# containers, running or not, one-offs included, that are not this
# directory, one per line; ``?`` for a container without the label.
# Nothing when every container is this directory's or there are none.
# Both sides are resolved (``readlink -m``), so a symlink does not tell
# this directory from itself. Returns 1 when docker cannot list them.
# Usage: project_elsewhere <project>
project_elsewhere() {
    local project="$1" resolved listed id wd
    local label=com.docker.compose.project.working_dir
    resolved="$(readlink -m .)"
    # The id first, so a container without the label is a line too.
    listed="$(docker ps -a --filter "label=com.docker.compose.project=$project" \
        --format "{{.ID}}|{{.Label \"$label\"}}")" || return 1
    [ -n "$listed" ] || return 0
    # shellcheck disable=SC2034  # the id only marks the line
    while IFS='|' read -r id wd; do
        if [ -z "$wd" ]; then
            printf '?\n'
        elif [ "$(readlink -m "$wd")" != "$resolved" ]; then
            printf '%s\n' "$wd"
        fi
    done <<<"$listed" | sort -u
}

# The containers of another directory share this one's compose project:
# what ``refuse_shared_project`` exits with (COMPOSE_OP_EXIT_SHARED_PROJECT
# in models/abstract_executor.py), which the teardowns stop on.
EXIT_SHARED_PROJECT=28

# Exit EXIT_SHARED_PROJECT when another directory's containers share
# compose project <project>, or one has no working-directory label to
# tell: ``docker compose down`` finds its containers by the project's
# label, so it would remove that other instance's containers and its
# declared volumes (the database, the filestore) along with this one's.
# Run before anything is removed; the message says what was not, by the
# operation. Returns 1, with a warning, when the containers cannot be
# listed: then which volumes are this directory's cannot be told either.
# Usage: refuse_shared_project <project>
refuse_shared_project() {
    local project="$1" others where wd kept
    if ! others="$(project_elsewhere "$project")"; then
        ic_warn "could not list the containers of compose project $project, so whether another directory's share it cannot be told: its volumes are left to what the compose declares"
        return 1
    fi
    [ -n "$others" ] || return 0
    where=""
    while IFS= read -r wd; do
        [ "$wd" != "?" ] || wd="a container with no working-directory label"
        where+="${where:+ }$wd"
    done <<<"$others"
    kept="Nothing was removed"
    [ "$op" != down ] || kept="The down removed nothing"
    printf '[incubacloud] ERROR: %s\n' "compose project $project of $dir also has containers of $where: a down would remove them and their volumes too. $kept; rename one of the instances, or remove the other's containers by hand, and try again" >&2
    exit "$EXIT_SHARED_PROJECT"
}

# Print ``id|project`` for each container, one-offs included, whose
# working-directory label is this directory, both sides resolved
# (``readlink -m``). Nothing when there are none. Returns 1 when docker
# cannot list them.
this_dir_containers() {
    local label=com.docker.compose.project.working_dir resolved listed id wd project
    resolved="$(readlink -m .)"
    listed="$(docker ps -a --filter "label=$label" --format \
        "{{.ID}}|{{.Label \"$label\"}}|{{.Label \"com.docker.compose.project\"}}")" \
        || return 1
    [ -n "$listed" ] || return 0
    while IFS='|' read -r id wd project; do
        if [ "$(readlink -m "$wd")" = "$resolved" ]; then
            printf '%s|%s\n' "$id" "$project"
        fi
    done <<<"$listed"
}

# Remove the networks labelled with compose project <project>, as a
# ``down`` would: each one keeps a subnet of Docker's address pools. One
# that will not go is left, with a warning.
# Usage: remove_project_networks <project>
remove_project_networks() {
    local project="$1" nets net
    if ! nets="$(docker network ls -q \
        --filter "label=com.docker.compose.project=$project")"; then
        ic_warn "could not list the networks of compose project $project; they stay"
        return 0
    fi
    for net in $nets; do
        docker network rm "$net" >/dev/null \
            || ic_warn "could not remove network $net of compose project $project; it stays"
    done
}

# Print the compose project name the directory's ``.env`` sets
# (``COMPOSE_PROJECT_NAME``, the last line that sets it, as compose reads
# it; the deploy appends it), without quotes. Nothing when there is no
# ``.env``, it sets none, or the name is not one compose accepts (lowercase
# letters, digits, ``-`` and ``_``): a name that cannot be told is never
# guessed from the folder's, whose volumes may be another instance's.
env_project_name() {
    local name
    [ -r .env ] || return 0
    name="$(sed -n 's/^COMPOSE_PROJECT_NAME=//p' .env | tail -n1 \
        | tr -d "\"' \r")" || return 0
    if [[ "$name" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
        printf '%s\n' "$name"
    fi
}

# Print the compose projects a down without a readable compose would
# take, one per line: those of the containers started from this
# directory, given as ``id|project`` lines, and the one its ``.env``
# names, which is the only one left to find when there are no containers
# (a stack whose containers are gone leaves its volumes, with the
# project's label). Nothing when there is none.
# Usage: unreadable_compose_projects <listed>
unreadable_compose_projects() {
    local listed="$1"
    {
        [ -z "$listed" ] || cut -d'|' -f2 <<<"$listed"
        env_project_name
    } | awk NF | sort -u
}

# The ``down`` of the whole stack in a directory whose compose cannot be
# read: copier stopped halfway through writing it (a deploy that failed
# there, a move cancelled while it wrote the destination), or it is
# gone. ``docker compose down`` cannot run there ("no configuration file
# provided"), and the delete or the move's cleanup that needed it never
# ended. What compose started from this directory is found by its
# working-directory label instead; the projects are those of those
# containers and the one the directory's ``.env`` names
# (``unreadable_compose_projects``). With neither, there is nothing to
# take down, as the deploy takes it (``deploy.sh teardown-previous``);
# otherwise, once no other directory shares their project
# (``refuse_shared_project``), the containers go, with their anonymous
# volumes, and then the volumes and networks labelled with the project:
# with no container left, the project's volumes (the database, the
# filestore) would stay, and a new instance of the same folder and name
# would take them up, with another instance's data. Their images are left
# to the build-cache prune each teardown runs after. Returns 1 when the
# containers cannot be listed, or one will not go.
down_without_compose() {
    local listed projects project checked=() status=0
    if ! listed="$(this_dir_containers)"; then
        ic_warn "could not read the compose in $dir, nor list the containers started from it"
        return 1
    fi
    projects="$(unreadable_compose_projects "$listed")"
    if [ -z "$listed" ] && [ -z "$projects" ]; then
        ic_warn "no compose could be read in $dir, no container was started from it and its .env names no project: nothing to shut down"
        return 0
    fi
    for project in $projects; do
        if refuse_shared_project "$project"; then
            checked+=("$project")
        fi
    done
    if [ -n "$listed" ]; then
        ic_warn "could not read the compose in $dir: removing the containers started from it by their labels"
        # Word splitting is the point: one container id per word.
        # shellcheck disable=SC2046
        docker rm -f -v $(cut -d'|' -f1 <<<"$listed") >/dev/null || status=$?
    else
        ic_warn "could not read the compose in $dir and no container was started from it: removing what compose project ${projects//$'\n'/ } left"
    fi
    for project in "${checked[@]}"; do
        remove_leftover_volumes "$project"
        remove_project_networks "$project"
    done
    return "$status"
}

# Remove the volumes of compose project <project> that are left after a
# ``down -v``, which removes only those the compose declares now. One a
# compose stopped declaring stays otherwise: the backup service's cache,
# after a rebuild without backups took the service out of the compose
# (5-dec-2026). Only volumes labelled with the project, which
# compose made for it; an external one carries no label. A volume that
# will not go is left, with a warning, and fails nothing: the stack is
# already down.
# Usage: remove_leftover_volumes <project>
remove_leftover_volumes() {
    local project="$1" vols vol
    [ -n "$project" ] || return 0
    if ! vols="$(docker volume ls -q \
        --filter "label=com.docker.compose.project=$project")"; then
        ic_warn "could not list the volumes of compose project $project: those its compose no longer declares stay"
        return 0
    fi
    for vol in $vols; do
        ic_log "removing volume $vol, which the compose no longer declares"
        docker volume rm "$vol" >/dev/null \
            || ic_warn "could not remove volume $vol of compose project $project; it stays"
    done
}

case "$op" in
    up)
        ic_log "starting containers in $dir"
        docker compose up -d "$@"
        ;;
    start)
        ic_log "starting existing containers in $dir"
        docker compose start "$@"
        ;;
    stop)
        ic_log "stopping containers in $dir"
        docker compose stop "$@"
        ;;
    restart)
        ic_log "restarting containers in $dir"
        if [ "$#" -eq 0 ]; then
            # Stopped and started, not restarted: ``docker compose
            # restart`` restarts every container at once, and odoo, which
            # joins gatekeeper's namespace, lost the race to a gatekeeper
            # not running yet every time: odoo left exited ("cannot join
            # network namespace of a non running container", 5 of 5 on
            # Docker 29, Compose 5), or running in the old namespace.
            # ``start`` goes in dependency order and waits for the
            # services odoo depends on to be healthy. A stop that fails
            # still gets its start and the steps below, so the stack is
            # not left half down; the script ends with the stop's status.
            docker compose stop || stop_status=$?
            docker compose start
        else
            docker compose restart "$@"
        fi
        ;;
    down)
        ic_log "removing containers, images and volumes in $dir"
        if [ "$#" -gt 0 ]; then
            # With services named, the project stays.
            docker compose down --rmi all -v --remove-orphans "$@"
        elif ! project="$(compose_project_name)"; then
            down_without_compose
        else
            # Before the down, which takes this directory's containers
            # away and with them what tells the project is its own.
            leftover_project=""
            if refuse_shared_project "$project"; then
                leftover_project="$project"
            fi
            docker compose down --rmi all -v --remove-orphans
            remove_leftover_volumes "$leftover_project"
        fi
        ;;
    check-project)
        # The project the down would take: the compose's, or that of the
        # containers started from here and the one its .env names when it
        # cannot be read. One that
        # cannot be told is left to the down, which tells it the same way.
        if project="$(compose_project_name)"; then
            projects="$project"
        elif listed="$(this_dir_containers)"; then
            projects="$(unreadable_compose_projects "$listed")"
        else
            ic_warn "could not read the compose in $dir, nor list the containers started from it: the down checks again"
            projects=""
        fi
        for project in $projects; do
            # Warns on its own when it cannot tell.
            refuse_shared_project "$project" || true
        done
        ;;
    *)
        ic_die "unknown operation: $op (expected up, start, stop, restart, down or check-project)"
        ;;
esac

case "$op" in
    up | start | restart)
        if starts_odoo "$@"; then
            reinject_egress_route
        fi
        ;;
esac
# A stop or a down only take networks away: after one, odoo is not
# restarted into a gatekeeper that may be the very service stopped.
case "$op" in
    up | start | restart)
        rejoin_gatekeeper
        ;;
esac
if [ "${#unchecked[@]}" -gt 0 ]; then
    risks="$(printf '%s; ' "${unchecked[@]}")"
    ic_warn "the $op ran, but the steps that follow it could not be checked (see the warnings above): until the instance is restarted, ${risks%; }"
fi
[ "$stop_status" -eq 0 ] || exit "$stop_status"
if [ "$previous_build" -eq 1 ]; then
    ic_warn "the $op started the previous build, not what rebuild #${IC_UNAPPLIED_JOB:-?} left: $(ic_unapplied_message)"
    exit "$EXIT_PREVIOUS_BUILD"
fi
[ "${#unchecked[@]}" -eq 0 ] || exit "$EXIT_UNCHECKED"
