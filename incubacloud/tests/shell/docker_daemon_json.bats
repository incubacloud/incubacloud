#!/usr/bin/env bats
# Tests for ansible/playbooks/files/docker_daemon_json.py, the step of
# host_hardening.yml that writes the panel's Docker settings into the
# server's own daemon.json. The file is one of this test.

setup() {
    SCRIPT="${BATS_TEST_DIRNAME}/../../ansible/playbooks/files/docker_daemon_json.py"
    TMP="$(mktemp -d)"
    export IC_DOCKER_DAEMON_JSON="$TMP/docker/daemon.json"
    mkdir -p "$TMP/docker"
    # As the playbook's docker_settings.
    export IC_DOCKER_SETTINGS='{
        "bip": "172.17.0.1/16",
        "default-address-pools": [{"base": "10.200.0.0/14", "size": 24}],
        "live-restore": true, "userland-proxy": false,
        "log-driver": "json-file",
        "log-opts": {"max-size": "10m", "max-file": "3"},
        "no-new-privileges": true}'
}

teardown() {
    rm -rf "$TMP"
}

# value KEY: the file's KEY as compact JSON, or "absent".
value() {
    python3 -c '
import json, sys
config = json.load(open(sys.argv[1]))
print(json.dumps(config[sys.argv[2]]) if sys.argv[2] in config else "absent")
' "$IC_DOCKER_DAEMON_JSON" "$1"
}

# ours: every setting of the panel is in the file.
ours() {
    [ "$(value bip)" = '"172.17.0.1/16"' ]
    [ "$(value default-address-pools)" = '[{"base": "10.200.0.0/14", "size": 24}]' ]
    [ "$(value live-restore)" = true ]
    [ "$(value userland-proxy)" = false ]
    [ "$(value log-driver)" = '"json-file"' ]
    [ "$(value no-new-privileges)" = true ]
}

@test "a server without the file gets the panel's settings alone" {
    run python3 "$SCRIPT" apply
    [ "$status" -eq 0 ]
    [[ "$output" == *"changed"* ]]
    ours
    [ "$(value log-opts)" = '{"max-size": "10m", "max-file": "3"}' ]
    [ "$(stat -c %a "$IC_DOCKER_DAEMON_JSON")" = 644 ]
}

@test "what the server's owner set stays" {
    cat > "$IC_DOCKER_DAEMON_JSON" <<'JSON'
{
  "data-root": "/srv/docker",
  "registry-mirrors": ["https://mirror.example.com"],
  "dns": ["192.0.2.53"],
  "live-restore": false,
  "log-opts": {"compress": "true", "max-size": "1g"}
}
JSON
    chmod 640 "$IC_DOCKER_DAEMON_JSON"
    run python3 "$SCRIPT" apply
    [ "$status" -eq 0 ]
    ours
    [ "$(value data-root)" = '"/srv/docker"' ]
    [ "$(value registry-mirrors)" = '["https://mirror.example.com"]' ]
    [ "$(value dns)" = '["192.0.2.53"]' ]
    [ "$(value log-opts)" = '{"compress": "true", "max-size": "10m", "max-file": "3"}' ]
    [ "$(stat -c %a "$IC_DOCKER_DAEMON_JSON")" = 640 ]
    # Named, never their values.
    [[ "$output" == *"data-root"* ]]
    [[ "$output" != *"mirror.example.com"* ]]
}

@test "the options of another log driver go with it: json-file refuses them" {
    printf '{"log-driver": "syslog", "log-opts": {"syslog-address": "udp://192.0.2.9:514"}}' \
        > "$IC_DOCKER_DAEMON_JSON"
    run python3 "$SCRIPT" apply
    [ "$status" -eq 0 ]
    [ "$(value log-opts)" = '{"max-size": "10m", "max-file": "3"}' ]
}

@test "the settings of another bridge go: Docker does not start with them and ours" {
    printf '{"bridge": "br0", "fixed-cidr": "192.168.1.0/25", "default-gateway": "192.168.1.1", "data-root": "/srv/docker"}' \
        > "$IC_DOCKER_DAEMON_JSON"
    run python3 "$SCRIPT" apply
    [ "$status" -eq 0 ]
    [ "$(value bridge)" = absent ]
    [ "$(value fixed-cidr)" = absent ]
    [ "$(value default-gateway)" = absent ]
    [ "$(value data-root)" = '"/srv/docker"' ]
    [[ "$output" == *"bridge"* ]]
}

@test "a second run writes nothing, so Docker is not restarted" {
    python3 "$SCRIPT" apply
    touch -d '2026-01-01 00:00:00' "$IC_DOCKER_DAEMON_JSON"
    before="$(stat -c '%Y %i' "$IC_DOCKER_DAEMON_JSON")"
    run python3 "$SCRIPT" apply
    [ "$status" -eq 0 ]
    [[ "$output" != *"changed"* ]]
    [ "$(stat -c '%Y %i' "$IC_DOCKER_DAEMON_JSON")" = "$before" ]
}

@test "a file that cannot be read as settings is refused and left as it is" {
    for text in '{"data-root": "/srv/docker",}' '["a"]' 'not json' $'\xff\xfe{'; do
        for op in check apply; do
            printf '%s' "$text" > "$IC_DOCKER_DAEMON_JSON"
            run python3 "$SCRIPT" "$op"
            [ "$status" -eq 1 ]
            [[ "$output" == *"daemon.json"* ]]
            [[ "$output" != *"Traceback"* ]]
            [ "$(cat "$IC_DOCKER_DAEMON_JSON" | od -c)" = "$(printf '%s' "$text" | od -c)" ]
        done
    done
}

@test "check writes nothing, and an empty file counts as none" {
    : > "$IC_DOCKER_DAEMON_JSON"
    run python3 "$SCRIPT" check
    [ "$status" -eq 0 ]
    [ ! -s "$IC_DOCKER_DAEMON_JSON" ]
    run python3 "$SCRIPT" apply
    [ "$status" -eq 0 ]
    ours
}
