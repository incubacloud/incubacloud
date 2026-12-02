#!/usr/bin/env bats
# Tests for scripts/backup_env_apply.sh.
#
# ``docker`` is stubbed on PATH: it answers the running services from
# ``STUB_RUNNING`` (one id per service; ``inspect`` gives the id back as
# the service), fails that listing with ``STUB_PS_FAILS`` set, answers the
# container of a service that does not run from ``STUB_STOPPED``
# (``service=state`` pairs; none for a service left out), and records
# every other call in ``DOCKER_CALLS``. ``STUB_SERVICES`` lists the
# services the compose declares (all four by default), ``STUB_CONFIG_FAILS``
# fails that listing.

setup() {
    SCRIPT="${BATS_TEST_DIRNAME}/../../scripts/backup_env_apply.sh"
    TMP="$(mktemp -d)"
    export HOME="$TMP/home"
    INST="$HOME/project/inst"
    mkdir -p "$INST/.docker" "$TMP/job"
    echo "AWS_ACCESS_KEY_ID=old" > "$INST/.docker/backup.env"

    mkdir -p "$TMP/bin"
    cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
case "$*" in
    "compose config --services")
        if [ -n "${STUB_CONFIG_FAILS:-}" ]; then
            echo "stub: cannot read the compose" >&2
            exit 1
        fi
        printf '%b' "${STUB_SERVICES:-odoo\\ndb\\nbackup\\npitr\\n}"; exit 0 ;;
    "compose ps -q --status running")
        if [ -n "${STUB_PS_FAILS:-}" ]; then
            echo "stub: cannot list the containers" >&2
            exit 1
        fi
        printf '%b' "${STUB_RUNNING:-}"; exit 0 ;;
    "compose ps -a -q "*)
        for pair in ${STUB_STOPPED:-}; do
            [ "${pair%%=*}" = "$5" ] && echo "state-${pair#*=}"
        done
        exit 0 ;;
    "inspect -f "*)
        format="$3"
        shift 3
        if [[ "$format" == *State.Status* ]]; then
            for id in "$@"; do echo "${id#state-}"; done
        else
            printf '%s\n' "$@"
        fi
        exit 0 ;;
esac
echo "docker $*" >> "$DOCKER_CALLS"
STUB
    chmod +x "$TMP/bin/docker"
    export DOCKER_CALLS="$TMP/calls"
    : > "$DOCKER_CALLS"
    export PATH="$TMP/bin:$PATH"

    printf 'AWS_ACCESS_KEY_ID=new\n' > "$TMP/job/backup.env"
    printf 'IC_PITR_PREFIX=p\n' > "$TMP/job/pitr.env"
    chmod 600 "$TMP/job/backup.env" "$TMP/job/pitr.env"
}

teardown() {
    rm -rf "$TMP"
}

@test "the files go in place, owner-only, and the running services are recreated" {
    export STUB_RUNNING="odoo\ndb\nbackup\npitr\n"
    run bash "$SCRIPT" "~/project/inst" \
        "$TMP/job/backup.env" .docker/backup.env \
        "$TMP/job/pitr.env" .docker/pitr.env -- backup pitr
    [ "$status" -eq 0 ]
    [ "$(cat "$INST/.docker/backup.env")" = "AWS_ACCESS_KEY_ID=new" ]
    [ "$(cat "$INST/.docker/pitr.env")" = "IC_PITR_PREFIX=p" ]
    [ "$(stat -c %a "$INST/.docker/backup.env")" = 600 ]
    [ "$(stat -c %a "$INST/.docker/pitr.env")" = 600 ]
    [ ! -e "$TMP/job/backup.env" ]
    [ "$(cat "$DOCKER_CALLS")" = "docker compose up -d --no-deps backup pitr" ]
}

@test "a service without a container is not created" {
    export STUB_RUNNING="odoo\ndb\nbackup\n"
    run bash "$SCRIPT" "$INST" "$TMP/job/backup.env" .docker/backup.env -- backup pitr
    [ "$status" -eq 0 ]
    [[ "$output" == *"pitr has no container"* ]]
    [ "$(cat "$DOCKER_CALLS")" = "docker compose up -d --no-deps backup" ]
}

@test "a service the compose does not declare only gets its files" {
    export STUB_RUNNING="odoo\nbackup\n"
    export STUB_SERVICES="odoo\ndb\nbackup\n"
    run bash "$SCRIPT" "$INST" \
        "$TMP/job/backup.env" .docker/backup.env \
        "$TMP/job/pitr.env" .docker/pitr.env -- backup pitr
    [ "$status" -eq 0 ]
    [[ "$output" == *"pitr is not a service of this compose"* ]]
    [ "$(cat "$INST/.docker/pitr.env")" = "IC_PITR_PREFIX=p" ]
    [ "$(cat "$DOCKER_CALLS")" = "docker compose up -d --no-deps backup" ]
}

@test "a compose that cannot be read fails, with the files in place" {
    export STUB_RUNNING=""
    export STUB_CONFIG_FAILS=1
    run bash "$SCRIPT" "$INST" "$TMP/job/backup.env" .docker/backup.env -- backup
    [ "$status" -eq 1 ]
    [ "$(cat "$INST/.docker/backup.env")" = "AWS_ACCESS_KEY_ID=new" ]
    [ ! -s "$DOCKER_CALLS" ]
}

@test "a stack without containers only gets the files" {
    export STUB_RUNNING=""
    run bash "$SCRIPT" "$INST" "$TMP/job/backup.env" .docker/backup.env -- backup
    [ "$status" -eq 0 ]
    [ "$(cat "$INST/.docker/backup.env")" = "AWS_ACCESS_KEY_ID=new" ]
    [ ! -s "$DOCKER_CALLS" ]
}

@test "a stopped stack's containers are recreated with the new files, not started" {
    export STUB_RUNNING=""
    export STUB_STOPPED="backup=exited pitr=exited"
    run bash "$SCRIPT" "$INST" \
        "$TMP/job/backup.env" .docker/backup.env \
        "$TMP/job/pitr.env" .docker/pitr.env -- backup pitr
    [ "$status" -eq 0 ]
    [ "$(cat "$INST/.docker/backup.env")" = "AWS_ACCESS_KEY_ID=new" ]
    [ "$(cat "$DOCKER_CALLS")" = "docker compose up --no-start --no-deps backup pitr" ]
}

@test "a restarting container is recreated and started, beside a running one" {
    export STUB_RUNNING="odoo\nbackup\n"
    export STUB_STOPPED="pitr=restarting"
    run bash "$SCRIPT" "$INST" \
        "$TMP/job/backup.env" .docker/backup.env \
        "$TMP/job/pitr.env" .docker/pitr.env -- backup pitr
    [ "$status" -eq 0 ]
    [ "$(cat "$DOCKER_CALLS")" = "docker compose up -d --no-deps backup pitr" ]
}

@test "a build mark refuses with 26 and moves nothing" {
    export STUB_RUNNING="backup\n"
    printf 'job=400\nkind=build\n' > "$INST/.incubacloud-unapplied"
    run bash "$SCRIPT" "$INST" "$TMP/job/backup.env" .docker/backup.env -- backup
    [ "$status" -eq 26 ]
    [[ "$output" == *"rebuild #400"* ]]
    [ "$(cat "$INST/.docker/backup.env")" = "AWS_ACCESS_KEY_ID=old" ]
    [ ! -s "$DOCKER_CALLS" ]
}

@test "a files mark holds nothing back" {
    export STUB_RUNNING="backup\n"
    printf 'job=401\nkind=files\n' > "$INST/.incubacloud-unapplied"
    run bash "$SCRIPT" "$INST" "$TMP/job/backup.env" .docker/backup.env -- backup
    [ "$status" -eq 0 ]
    [ "$(cat "$DOCKER_CALLS")" = "docker compose up -d --no-deps backup" ]
}

@test "running services that cannot be read fail, with the files in place" {
    export STUB_PS_FAILS=1
    run bash "$SCRIPT" "$INST" "$TMP/job/backup.env" .docker/backup.env -- backup
    [ "$status" -eq 1 ]
    [ "$(cat "$INST/.docker/backup.env")" = "AWS_ACCESS_KEY_ID=new" ]
    [ ! -s "$DOCKER_CALLS" ]
}

@test "a path out of the instance is refused" {
    run bash "$SCRIPT" "$INST" "$TMP/job/backup.env" ../escape.env -- backup
    [ "$status" -eq 1 ]
    [[ "$output" == *"not a path inside the instance"* ]]
    [ -e "$TMP/job/backup.env" ]
}

@test "a missing instance directory fails" {
    run bash "$SCRIPT" "$HOME/nowhere" "$TMP/job/backup.env" .docker/backup.env -- backup
    [ "$status" -eq 1 ]
    [[ "$output" == *"instance directory not found"* ]]
}

@test "a missing staged file fails" {
    run bash "$SCRIPT" "$INST" "$TMP/job/gone.env" .docker/backup.env -- backup
    [ "$status" -eq 1 ]
    [[ "$output" == *"staged file not found"* ]]
}
