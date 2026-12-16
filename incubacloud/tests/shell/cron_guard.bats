#!/usr/bin/env bats
# Tests for scripts/cron_guard.sh.
#
# ``docker`` is stubbed: the ``psql`` calls are answered from a file the
# test controls, so the pause loop can be driven through each of its
# outcomes without a database.
#
# Run locally with:  bats incubacloud/tests/shell

setup() {
    SCRIPT="${BATS_TEST_DIRNAME}/../../scripts/cron_guard.sh"
    TMP="$(mktemp -d)"
    STUB_DIR="${TMP}/bin"
    mkdir -p "${STUB_DIR}" "${TMP}/inst"
    PATH="${STUB_DIR}:${PATH}"
    export PATH TMP
    # How many active crons each 'SELECT count(*)' reports, one per line.
    echo "0" > "${TMP}/counts"
    _stub_docker
}

teardown() {
    rm -rf "${TMP}"
}

# A docker stub that logs every call and answers the count query from
# ${TMP}/counts, consuming one line per query (``fail``: that query
# fails). The probe fails with $UNREACHABLE and answers $HAS_CRONS (``t``
# by default). The neutralization mark is there with $NEUTRALIZED and
# cannot be read with $FLAG_FAILS; its queries come before the others, as
# one of them is a ``SELECT 1`` too. ``db`` runs, and ``odoo`` with
# $ODOO_RUNS; their list fails with $PS_FAILS, ``compose stop`` with
# $STOP_FAILS.
_stub_docker() {
    cat > "${STUB_DIR}/docker" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "${TMP}/calls"
case "$*" in
    *"to_regclass('public.ir_config_parameter')"*)
        [ -z "${FLAG_FAILS:-}" ] || exit 2; echo t ;;
    *"key = 'database.is_neutralized'"*)
        [ -z "${FLAG_FAILS:-}" ] || exit 1
        [ -z "${NEUTRALIZED:-}" ] || echo 1 ;;
    *"SELECT count(*)"*)
        line="$(head -1 "${TMP}/counts")"
        sed -i '1d' "${TMP}/counts" 2>/dev/null || true
        [ "$line" != fail ] || exit 1
        echo "$line"
        ;;
    *"to_regclass('public.ir_cron')"*)
        [ -z "${UNREACHABLE:-}" ] || exit 1; echo "${HAS_CRONS:-t}" ;;
    *"string_agg"*) echo "Collect Host Metrics" ;;
    *"click-odoo-update"*) echo "update ran"; exit "${UPDATE_EXIT:-0}" ;;
    "compose ps -q --status running")
        [ -z "${PS_FAILS:-}" ] || exit 1
        echo c-db
        [ -z "${ODOO_RUNS:-}" ] || echo c-odoo ;;
    "inspect "*)
        shift 3
        for id in "$@"; do echo "${id#c-}"; done ;;
    "compose stop odoo") [ -z "${STOP_FAILS:-}" ] || exit 1 ;;
esac
exit 0
EOF
    chmod +x "${STUB_DIR}/docker"
}

# The number of the first line of ${TMP}/calls that matches the extended
# regular expression $1, or of the last one with $2 = last; nothing when
# none does.
_call_line() {
    if [ "${2:-}" = last ]; then
        grep -En -- "$1" "${TMP}/calls" | tail -1 | cut -d: -f1
    else
        grep -En -- "$1" "${TMP}/calls" | head -1 | cut -d: -f1
    fi
}

@test "runs the update once no cron is active" {
    run bash "$SCRIPT" update "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 0 ]
    [[ "$output" == *"no cron is running"* ]]
    grep -q "click-odoo-update" "${TMP}/calls"
}

@test "waits for an in-flight cron and then updates" {
    printf '1\n0\n' > "${TMP}/counts"
    run bash "$SCRIPT" update "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 0 ]
    [[ "$output" == *"still executing"* ]]
    grep -q "click-odoo-update" "${TMP}/calls"
}

@test "gives up with the retry code and never updates" {
    printf '1\n1\n1\n' > "${TMP}/counts"
    run bash "$SCRIPT" update "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 75 ]
    [[ "$output" == *"Collect Host Metrics"* ]]
    ! grep -q "click-odoo-update" "${TMP}/calls"
}

@test "restores the crons it paused, even when the update fails" {
    UPDATE_EXIT=1 run bash "$SCRIPT" update "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 1 ]
    grep -q "UPDATE ir_cron SET active = true" "${TMP}/calls"
}

@test "pauses without ever blocking on a running row" {
    run bash "$SCRIPT" update "${TMP}/inst" prod odoo 3 1
    grep -q "SKIP LOCKED" "${TMP}/calls"
}

@test "rejects an unknown operation" {
    run bash "$SCRIPT" nonsense "${TMP}/inst" prod odoo
    [ "$status" -ne 0 ]
}

@test "the update runs out of Traefik and Sablier" {
    run bash "$SCRIPT" update "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 0 ]
    grep -Eq "compose run --label traefik.enable=false --label sablier.enable=false --name incubacloud-update-[0-9a-f]{12} --rm odoo click-odoo-update" "${TMP}/calls"
}

# A docker stub for a stop, that keeps what the database and the host
# would (the probe failing when $UNREACHABLE is set, the database
# neutralized with $NEUTRALIZED and ``odoo`` running with $ODOO_RUNS):
# the marker table (${TMP}/marker), crons paused (${TMP}/paused),
# the update's container (${TMP}/container, holding its name), a list
# dropped by a call that does not put the crons back
# (${TMP}/dropped_alone). Like the real client, which sets its own
# handlers, the slow call named by $1 ("rm" for the container's removal,
# "resume" for the crons') dies of a TERM even when the shell that runs it
# ignores TERM; its statements are then not applied.
_stub_docker_for_a_stop() {
    SLOW="$1"
    export SLOW
    cat > "${STUB_DIR}/docker" <<'STUB'
#!/usr/bin/env bash
echo "$*" >> "${TMP}/calls"
slow() {
    [ -e "${TMP}/container.started" ] || return 0
    : > "${TMP}/slow"
    env --default-signal=TERM /bin/sleep 1 || exit 143
}
case "$*" in
    *"to_regclass('public.ir_config_parameter')"*) echo t ;;
    *"key = 'database.is_neutralized'"*) [ -z "${NEUTRALIZED:-}" ] || echo 1 ;;
    *"SELECT count(*)"*) echo 0 ;;
    *"to_regclass('public.ir_cron')"*) [ -z "${UNREACHABLE:-}" ] || exit 1; echo t ;;
    "compose ps -q --status running")
        echo c-db
        [ -z "${ODOO_RUNS:-}" ] || echo c-odoo ;;
    "inspect "*)
        shift 3
        for id in "$@"; do echo "${id#c-}"; done ;;
    "compose stop odoo") : ;;
    *"CREATE TABLE IF NOT EXISTS"*) : > "${TMP}/marker" ;;
    *"SET active = false"*) [ -e "${TMP}/marker" ] && : > "${TMP}/paused" ;;
    *"click-odoo-update"*)
        # compose run passes the TERM on to the container and leaves at
        # once; click-odoo-update, PID 1 there without a handler, goes on.
        name=""
        while [ "$#" -gt 0 ]; do
            [ "$1" = --name ] && name="$2"
            shift
        done
        printf '%s\n' "$name" > "${TMP}/container"
        : > "${TMP}/container.started"
        exec env --default-signal=TERM /bin/sleep 30 ;;
    "rm -f "*)
        [ "$SLOW" = rm ] && slow
        [ -e "${TMP}/container" ] && [ "$3" = "$(cat "${TMP}/container")" ] \
            && rm -f "${TMP}/container" ;;
    *"SET active = true"*)
        [ "$SLOW" = resume ] && slow
        [ -e "${TMP}/marker" ] && rm -f "${TMP}/paused"
        [[ "$*" == *"DROP TABLE IF EXISTS"* ]] && rm -f "${TMP}/marker" ;;
    *"DROP TABLE IF EXISTS"*) : > "${TMP}/dropped_alone"; rm -f "${TMP}/marker" ;;
esac
exit 0
STUB
    chmod +x "${STUB_DIR}/docker"
}

@test "the update of an unreachable database runs in a named container, out of Traefik and Sablier" {
    UNREACHABLE=1 run bash "$SCRIPT" update "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 0 ]
    [[ "$output" == *"running the update unguarded"* ]]
    grep -Eq "compose run --label traefik.enable=false --label sablier.enable=false --name incubacloud-update-[0-9a-f]{12} --rm odoo click-odoo-update" "${TMP}/calls"
}

# Wait up to 5 s for file $1.
_wait_for() {
    for _ in $(seq 100); do
        [ -e "$1" ] && return 0
        /bin/sleep 0.05
    done
    return 1
}

# Run the guard as detached_step.sh runs a step (a session of its own,
# under ``timeout``), stop it once the update runs, and again once the
# slow call is under way: the stop's TERM to the session, then the one
# ``timeout`` passes on to its process group. The operation is $OP
# (``update`` by default).
_stop_twice() {
    setsid timeout --kill-after=60 60 bash "$SCRIPT" "${OP:-update}" "${TMP}/inst" prod odoo 3 1 \
        >"${TMP}/out" 2>&1 </dev/null &
    pid=$!
    _wait_for "${TMP}/container.started"
    pkill -TERM -s "$pid"
    _wait_for "${TMP}/slow"
    pkill -TERM -s "$pid" || true
    status=0
    wait "$pid" || status=$?
}

@test "stopped as a detached step, TERM after TERM, it puts the crons back and drops their list together" {
    # The second TERM lands while the crons are put back: the docker
    # client of that call dies of it, and a list dropped by a call of its
    # own would leave the crons paused with nothing to restore them.
    _stub_docker_for_a_stop resume
    _stop_twice
    [ "$status" -eq 143 ]
    [ ! -e "${TMP}/paused" ]
    [ ! -e "${TMP}/marker" ]
    [ ! -e "${TMP}/dropped_alone" ]
}

@test "stopped as a detached step, it removes the update's container before it puts the crons back" {
    # compose run leaves on the TERM and the update would go on in its
    # container, with the crons running again. The second TERM lands
    # while the container is removed, and does not cut that either.
    _stub_docker_for_a_stop rm
    _stop_twice
    [ "$status" -eq 143 ]
    [ ! -e "${TMP}/container" ]
    [ ! -e "${TMP}/paused" ]
    [ ! -e "${TMP}/marker" ]
    rm_line="$(grep -n '^rm -f ' "${TMP}/calls" | cut -d: -f1)"
    resume_line="$(grep -n 'SET active = true' "${TMP}/calls" | tail -1 | cut -d: -f1)"
    [ -n "$rm_line" ] && [ "$rm_line" -lt "$resume_line" ]
}

@test "stopped as a detached step with the database unreachable, it removes the update's container and touches no cron" {
    # The unguarded update has no crons to put back: the trap removes the
    # container (the second TERM lands while it does) and leaves the
    # database alone.
    export UNREACHABLE=1
    _stub_docker_for_a_stop rm
    _stop_twice
    [ "$status" -eq 143 ]
    [ ! -e "${TMP}/container" ]
    ! grep -Eq 'SET active|DROP TABLE|CREATE TABLE' "${TMP}/calls"
}

# ── update-copy: a neutralized copy's odoo is stopped before its update ──

@test "a neutralized copy's odoo is stopped once no cron runs, before the update" {
    printf '1\n0\n' > "${TMP}/counts"
    NEUTRALIZED=1 ODOO_RUNS=1 run bash "$SCRIPT" update-copy "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 0 ]
    [[ "$output" == *"neutralized copy: stopping odoo until the restart"* ]]
    [[ "$output" == *"«Restart instance» starts it"* ]]
    stop="$(_call_line '^compose stop odoo$')"
    pause="$(_call_line 'SET active = false' last)"
    update="$(_call_line 'click-odoo-update')"
    [ -n "$stop" ] && [ "$pause" -lt "$stop" ] && [ "$stop" -lt "$update" ]
}

@test "a failed update leaves the neutralized copy's odoo stopped" {
    UPDATE_EXIT=1 NEUTRALIZED=1 ODOO_RUNS=1 run bash "$SCRIPT" update-copy "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 1 ]
    [ "$(grep -c '^compose stop odoo$' "${TMP}/calls")" -eq 1 ]
    ! grep -Eq '^compose (start|up|restart)' "${TMP}/calls"
    grep -q "UPDATE ir_cron SET active = true" "${TMP}/calls"
}

@test "stopped by a TERM during the update, the neutralized copy's odoo stays stopped" {
    export OP=update-copy NEUTRALIZED=1 ODOO_RUNS=1
    _stub_docker_for_a_stop rm
    _stop_twice
    [ "$status" -eq 143 ]
    [ "$(grep -c '^compose stop odoo$' "${TMP}/calls")" -eq 1 ]
    ! grep -Eq '^compose (start|up|restart)' "${TMP}/calls"
    [ ! -e "${TMP}/container" ]
    [ ! -e "${TMP}/paused" ]
    [ ! -e "${TMP}/marker" ]
}

@test "when the mark cannot be read nothing is updated" {
    FLAG_FAILS=1 ODOO_RUNS=1 run bash "$SCRIPT" update-copy "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 1 ]
    [[ "$output" == *"could not read whether prod is neutralized: nothing was updated"* ]]
    ! grep -Eq 'SET active = false|click-odoo-update|compose stop' "${TMP}/calls"
}

@test "when odoo cannot be stopped nothing is updated" {
    STOP_FAILS=1 NEUTRALIZED=1 ODOO_RUNS=1 run bash "$SCRIPT" update-copy "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 1 ]
    ! grep -q "click-odoo-update" "${TMP}/calls"
    grep -q "UPDATE ir_cron SET active = true" "${TMP}/calls"
}

@test "when the running services cannot be read nothing is updated" {
    PS_FAILS=1 NEUTRALIZED=1 run bash "$SCRIPT" update-copy "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 1 ]
    ! grep -Eq 'click-odoo-update|compose stop' "${TMP}/calls"
    grep -q "UPDATE ir_cron SET active = true" "${TMP}/calls"
}

@test "asked to update, a neutralized database keeps its odoo running" {
    # A production with a neutralized copy loaded: the panel asks it for
    # ``update``, and it is left as it is.
    NEUTRALIZED=1 ODOO_RUNS=1 run bash "$SCRIPT" update "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 0 ]
    ! grep -q "compose stop" "${TMP}/calls"
    ! grep -q "database.is_neutralized" "${TMP}/calls"
    grep -q "click-odoo-update" "${TMP}/calls"
}

@test "a copy whose database does not answer while odoo runs is not updated" {
    UNREACHABLE=1 ODOO_RUNS=1 run bash "$SCRIPT" update-copy "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 1 ]
    [[ "$output" == *"prod does not answer while odoo runs: nothing was updated"* ]]
    ! grep -Eq 'click-odoo-update|compose stop' "${TMP}/calls"
    # With odoo stopped (a restore), the update runs unguarded, as before.
    : > "${TMP}/calls"
    UNREACHABLE=1 run bash "$SCRIPT" update-copy "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 0 ]
    [[ "$output" == *"running the update unguarded"* ]]
    grep -q "click-odoo-update" "${TMP}/calls"
}

@test "a count that fails is not taken for no cron running" {
    printf 'fail\n0\n' > "${TMP}/counts"
    run bash "$SCRIPT" update "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 0 ]
    [ "$(grep -c 'SELECT count(\*)' "${TMP}/calls")" -eq 2 ]
    grep -q "click-odoo-update" "${TMP}/calls"
    # Unread on every pass: nothing is updated nor stopped.
    : > "${TMP}/calls"
    printf 'fail\nfail\nfail\n' > "${TMP}/counts"
    NEUTRALIZED=1 ODOO_RUNS=1 run bash "$SCRIPT" update-copy "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 1 ]
    [[ "$output" == *"could not read the running crons of prod: nothing was updated"* ]]
    ! grep -Eq 'click-odoo-update|compose stop' "${TMP}/calls"
    grep -q "UPDATE ir_cron SET active = true" "${TMP}/calls"
}

@test "a database without scheduled actions is updated as it is" {
    # The empty database a failed restore leaves: nothing to pause, and
    # «Ensure incubacloud_connect» stops the rebuild with its message.
    for op in update update-copy; do
        : > "${TMP}/calls"
        HAS_CRONS=f NEUTRALIZED=1 ODOO_RUNS=1 run bash "$SCRIPT" "$op" "${TMP}/inst" prod odoo 3 1
        [ "$status" -eq 0 ]
        grep -q "click-odoo-update" "${TMP}/calls"
        ! grep -Eq 'CREATE TABLE|SET active|compose stop' "${TMP}/calls"
    done
}

@test "a copy that is not neutralized keeps its odoo running" {
    ODOO_RUNS=1 run bash "$SCRIPT" update-copy "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 0 ]
    ! grep -q "compose stop" "${TMP}/calls"
    grep -q "click-odoo-update" "${TMP}/calls"
}

@test "a neutralized copy whose odoo does not run is left as it is" {
    NEUTRALIZED=1 run bash "$SCRIPT" update-copy "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 0 ]
    ! grep -q "compose stop" "${TMP}/calls"
    grep -q "click-odoo-update" "${TMP}/calls"
}

@test "with crons still running it gives up before stopping odoo" {
    printf '1\n1\n1\n' > "${TMP}/counts"
    NEUTRALIZED=1 ODOO_RUNS=1 run bash "$SCRIPT" update-copy "${TMP}/inst" prod odoo 3 1
    [ "$status" -eq 75 ]
    ! grep -Eq 'click-odoo-update|compose stop' "${TMP}/calls"
}
