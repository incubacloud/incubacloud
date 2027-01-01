#!/usr/bin/env bats
# Tests for scripts/whitelist_start.sh.
#
# ``docker`` is stubbed: every call lands in $CALLS with the directory it
# ran in. With STUB_PULL_ERROR the first STUB_PULL_FAILS ``up`` fail
# pulling an image, with that text.

setup() {
    SCRIPT="${BATS_TEST_DIRNAME}/../../scripts/whitelist_start.sh"
    TMP="$(mktemp -d)"
    export HOME="$TMP/home"
    export CALLS="$TMP/calls"
    export IC_PROXY_PULL_WAITS="0 0 0"
    mkdir -p "$TMP/bin" "$HOME/globalwhitelist"
    cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
echo "$PWD: $*" >> "$CALLS"
echo " Image ghcr.io/tecnativa/docker-whitelist:0.3.2 Pulling" >&2
if [ -n "${STUB_PULL_ERROR:-}" ] \
    && [ "$(grep -c ' up -d ' "$CALLS")" -le "${STUB_PULL_FAILS:-99}" ]; then
    echo "Error response from daemon: $STUB_PULL_ERROR" >&2
    exit 18
fi
exit 0
STUB
    chmod +x "$TMP/bin/docker"
    export PATH="$TMP/bin:$PATH"
}

teardown() {
    rm -rf "$TMP"
}

DNS_CUT='failed to resolve reference "ghcr.io/tecnativa/docker-whitelist@sha256:8a811": failed to do request: Head "https://ghcr.io/v2/tecnativa/docker-whitelist/manifests/sha256:8a811": dial tcp: lookup ghcr.io on 127.0.0.53:53: server misbehaving'

@test "the services start in their directory and project, orphans removed" {
    run bash "$SCRIPT" "~/globalwhitelist" globalwhitelist
    [ "$status" -eq 0 ]
    [ "$(cat "$CALLS")" = "$HOME/globalwhitelist: compose -p globalwhitelist -f docker-compose.yaml up -d --remove-orphans" ]
    [[ "$output" == *"docker-whitelist:0.3.2 Pulling"* ]]
    [[ "$output" != *"attempt "* ]]
}

@test "a pull cut by the name resolution is tried again and the services start" {
    STUB_PULL_ERROR="$DNS_CUT" STUB_PULL_FAILS=2 run bash "$SCRIPT" "~/globalwhitelist" globalwhitelist
    [ "$status" -eq 0 ]
    [ "$(grep -c ' up -d --remove-orphans' "$CALLS")" -eq 3 ]
    [[ "$output" == *"pull of the whitelist's images (attempt 1 of 4)"* ]]
    [[ "$output" == *"attempt 2 of 4"* ]]
    [[ "$output" != *"attempt 3 of 4"* ]]
    [[ "$output" == *"$DNS_CUT"* ]]
}

@test "a pull the network cuts every time fails with Docker's error and status" {
    STUB_PULL_ERROR="$DNS_CUT" run bash "$SCRIPT" "~/globalwhitelist" globalwhitelist
    [ "$status" -eq 18 ]
    [ "$(grep -c ' up -d ' "$CALLS")" -eq 4 ]
    [ "$(grep -cF "$DNS_CUT" <<<"$output")" -eq 4 ]
}

@test "any other refusal fails at once with Docker's error and status" {
    STUB_PULL_ERROR="failed to register layer: no space left on device" \
        run bash "$SCRIPT" "~/globalwhitelist" globalwhitelist
    [ "$status" -eq 18 ]
    [ "$(grep -c ' up -d ' "$CALLS")" -eq 1 ]
    [[ "$output" == *"no space left on device"* ]]
    [[ "$output" != *"attempt "* ]]
}

@test "without its directory it fails and starts nothing" {
    rmdir "$HOME/globalwhitelist"
    run bash "$SCRIPT" "~/globalwhitelist" globalwhitelist
    [ "$status" -ne 0 ]
    [ ! -e "$CALLS" ]
}
