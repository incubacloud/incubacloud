#!/usr/bin/env bats
# What scripts/restore.sh set-base-url leaves in a database, on a real
# PostgreSQL. Needs Docker, so it runs with the other tests that do:
#
#   IC_FLUENT_BIT_TEST=1 bats incubacloud/tests/shell/restore_base_url.bats

setup_file() {
    [ "${IC_FLUENT_BIT_TEST:-}" = 1 ] || skip "IC_FLUENT_BIT_TEST=1 runs it (Docker)"
    REAL_DOCKER="$(command -v docker)"
    PG="ic-restore-base-url-$$"
    export REAL_DOCKER PG
    docker run -d --rm --name "$PG" -e POSTGRES_USER=odoo \
        -e POSTGRES_DB=prod -e POSTGRES_HOST_AUTH_METHOD=trust \
        postgres:16-alpine
    # Over TCP: the server the image starts to set itself up has only a socket.
    for _ in $(seq 60); do
        docker exec "$PG" pg_isready -q -h 127.0.0.1 -U odoo && return 0
        sleep 1
    done
    docker logs "$PG"
    return 1
}

teardown_file() {
    [ -z "${PG:-}" ] || docker rm -f "$PG"
}

setup() {
    SCRIPT="${BATS_TEST_DIRNAME}/../../scripts/restore.sh"
    TMP="$(mktemp -d)"
    mkdir "$TMP/bin"
    # The stack's database is the test's container.
    cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
[ "$1 $2 $3 $4" = "compose exec -T db" ] || exit 99
shift 4
exec "$REAL_DOCKER" exec -i "$PG" "$@"
STUB
    chmod +x "$TMP/bin/docker"
    sql "DROP TABLE IF EXISTS ir_config_parameter;
         CREATE TABLE ir_config_parameter (key varchar UNIQUE, value text);
         INSERT INTO ir_config_parameter VALUES
         ('web.base.url', 'https://shop.example.com'),
         ('web.base.url.freeze', 'True')"
}

teardown() {
    rm -rf "$TMP"
}

# sql QUERY: run it in the database and print its rows, bare.
sql() {
    "$REAL_DOCKER" exec "$PG" psql -v ON_ERROR_STOP=1 -qAt -U odoo -d prod -c "$1"
}

# set_base_url URL: the step, as a restore runs it.
set_base_url() {
    PATH="$TMP/bin:$PATH" bash "$SCRIPT" set-base-url "$TMP" odoo prod \
        "$1" "http://localhost:8069"
}

# parameters: the table, one key=value per line.
parameters() {
    sql "SELECT key || '=' || value FROM ir_config_parameter ORDER BY key"
}

@test "set-base-url drops the freeze of another address" {
    set_base_url "https://new.example.com"
    [ "$(parameters)" = "report.url=http://localhost:8069
web.base.url=https://new.example.com" ]
}

@test "set-base-url keeps the freeze of the address it writes" {
    set_base_url "https://shop.example.com"
    [ "$(parameters)" = "report.url=http://localhost:8069
web.base.url=https://shop.example.com
web.base.url.freeze=True" ]
}

@test "set-base-url drops the freeze of a database without an address" {
    sql "DELETE FROM ir_config_parameter WHERE key = 'web.base.url'"
    set_base_url "https://new.example.com"
    [ "$(parameters)" = "report.url=http://localhost:8069
web.base.url=https://new.example.com" ]
}
