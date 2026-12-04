#!/usr/bin/env bats
# Tests for scripts/measure_storage.sh.
#
# ``docker`` is stubbed: ``ps`` prints the containers a test lays out, and
# ``exec`` runs the program the script sends, here, under python3, with a
# fake ``psycopg2`` that answers as a PostgreSQL 9.2 under an Odoo 8
# (FAKE_PG=pg9: no ``lock_timeout``, no ``imported`` column, row estimates
# as floats) or a PostgreSQL 16 under an Odoo 19 (FAKE_PG=pg16), and a
# container's tree under IC_ROOT: the auto/addons links, custom/src, the
# filestore.

setup() {
    SCRIPT="${BATS_TEST_DIRNAME}/../../scripts/measure_storage.sh"
    TMP="$(mktemp -d)"
    DIR="$TMP/inst"
    mkdir -p "$DIR" "$TMP/bin" "$TMP/py/psycopg2"
    export DOCKER_CALLS="$TMP/calls" DOCKER_ENV="$TMP/env" DOCKER_ID="$TMP/id"
    export FAKE_PS="$TMP/ps" FAKE_PG_LOG="$TMP/sql" FAKE_PG=pg16
    printf 'c0ffee|False|%s\n' "$DIR" > "$FAKE_PS"
    cat > "$TMP/bin/docker" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$DOCKER_CALLS"
case "$1" in
    ps) cat "$FAKE_PS"; exit "${FAKE_PS_STATUS:-0}" ;;
    exec)
        shift
        while [ "$#" -gt 0 ]; do
            case "$1" in
                -i) shift ;;
                -e) case "$2" in *=*) export "${2?}" ;; esac; shift 2 ;;
                *) break ;;
            esac
        done
        printf '%s' "$1" > "$DOCKER_ID"
        shift
        printf '%s' "${IC_PASSWORD-unset}" > "$DOCKER_ENV"
        exec "$@"
        ;;
esac
exit 1
STUB
    # The du of the filestore runs out of time when FAKE_DU_TIMEOUT is set;
    # any other call runs as it would, without the limit.
    cat > "$TMP/bin/timeout" <<'STUB'
#!/usr/bin/env bash
if [ -n "${FAKE_DU_TIMEOUT:-}" ] && [[ " $* " == *" du "* ]]; then
    exit 124
fi
shift
exec "$@"
STUB
    chmod +x "$TMP/bin/docker" "$TMP/bin/timeout"
    cat > "$TMP/py/psycopg2/__init__.py" <<'PY'
"""A psycopg2 that answers as the database FAKE_PG describes."""
import json
import os

PG9 = os.environ.get("FAKE_PG") == "pg9"
MODULES = [
    (1, "base", "installed", False, False),
    (2, "web", "installed", True, False),
    (3, "web_responsive", "installed", False, False),
    (4, "my_private", "to upgrade", False, False),
    (5, "gone_module", "installed", False, False),
    (6, "ghost", "to remove", False, False),
    (7, "studio_customization", "installed", False, False),
    (8, "legacy", "installed", False, False),
    (9, "from_zip", "installed", False, not PG9),
]


def _log(line):
    with open(os.environ["FAKE_PG_LOG"], "a") as out:
        out.write(line + "\n")


def connect(**kwargs):
    _log("CONNECT " + json.dumps(kwargs, sort_keys=True))
    return _Conn()


class _Conn(object):
    def cursor(self):
        return _Cursor()

    def rollback(self):
        _log("ROLLBACK")

    def close(self):
        pass


class _Cursor(object):
    rows = ()

    def execute(self, sql, params=None):
        _log(sql)
        if "server_version_num" in sql:
            self.rows = [("90224" if PG9 else "160004",)]
        elif "pg_database_size" in sql:
            self.rows = [(123456789,)]
        elif "pg_total_relation_size" in sql:
            self.rows = [
                ("mail_message", 5000000, 1000000, 1234.4),
                ("ir_attachment", 4000000, 500000, 0.0),
                ("new_table", 8192, 8192, 0.0 if PG9 else -1.0),
            ]
        elif "information_schema.columns" in sql:
            self.rows = [] if PG9 else [(1,)]
        elif "ir_module_module_dependency" in sql:
            self.rows = [(3, "web"), (2, "base")]
        elif "FROM ir_module_module" in sql:
            self.rows = MODULES
        else:
            self.rows = []

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)
PY
    # The container's tree: links of auto/addons as Doodba makes them.
    export IC_ROOT="$TMP/root"
    local auto="$IC_ROOT/opt/odoo/auto/addons" src="$IC_ROOT/opt/odoo/custom/src"
    mkdir -p "$auto" "$src/odoo/odoo/addons/base" "$src/odoo/openerp/addons/legacy" \
        "$src/odoo/addons/web" "$src/web/web_responsive" "$src/private/my_private" \
        "$IC_ROOT/var/lib/odoo/filestore/prod/ab"
    ln -s ../../custom/src/odoo/addons/web "$auto/web"
    ln -s ../../custom/src/web/web_responsive "$auto/web_responsive"
    ln -s ../../custom/src/private/my_private "$auto/my_private"
    ln -s ../../custom/src/gone/gone_module "$auto/gone_module"
    head -c 4000 /dev/zero > "$IC_ROOT/var/lib/odoo/filestore/prod/ab/file"
    export PATH="$TMP/bin:$PATH" PYTHONPATH="$TMP/py"
    PASSWORD_FILE="$TMP/db_password"
    printf '%s' 'pw with $(spaces) and "quotes"' > "$PASSWORD_FILE"
}

teardown() {
    rm -rf "$TMP"
}

# Print field <expr> of the JSON the script printed, as Python reads it.
field() {
    python3 -c 'import json, sys; d = json.loads(sys.stdin.read()); print(eval(sys.argv[1]))' "$1" <<<"$output"
}

@test "too few arguments stop with the usage" {
    run bash "$SCRIPT" "$DIR" proj prod odoo
    [ "$status" -ne 0 ]
    [[ "$output" == *"measure_storage.sh <instance_dir>"* ]]
    [ ! -e "$DOCKER_CALLS" ]
}

@test "a missing password file stops before docker" {
    run bash "$SCRIPT" "$DIR" proj prod odoo "$TMP/nowhere"
    [ "$status" -ne 0 ]
    [[ "$output" == *"password file not found"* ]]
    [ ! -e "$DOCKER_CALLS" ]
}

@test "the password reaches the container's environment, never an argument" {
    run bash "$SCRIPT" "$DIR" proj prod odoo "$PASSWORD_FILE"
    [ "$status" -eq 0 ]
    [ "$(cat "$DOCKER_ENV")" = 'pw with $(spaces) and "quotes"' ]
    grep -q -- "^exec -i -e IC_DB=prod -e IC_USER=odoo -e IC_PASSWORD c0ffee sh -c" "$DOCKER_CALLS"
    ! grep -q "quotes" "$DOCKER_CALLS"
    grep -q '"password": "pw with $(spaces) and \\"quotes\\""' "$FAKE_PG_LOG"
}

@test "the odoo container is found by its labels, never through compose" {
    run bash "$SCRIPT" "$DIR" proj prod odoo "$PASSWORD_FILE"
    [ "$status" -eq 0 ]
    grep -q -- "label=com.docker.compose.project=proj" "$DOCKER_CALLS"
    grep -q -- "label=com.docker.compose.service=odoo" "$DOCKER_CALLS"
    ! grep -q "^compose" "$DOCKER_CALLS"
    [ "$(cat "$DOCKER_ID")" = c0ffee ]
}

@test "a one-off and another directory's container are not the instance" {
    {
        printf 'aaa|True|%s\n' "$DIR"
        printf 'bbb|False|%s\n' "$TMP/other"
        printf 'ccc|False|%s/\n' "$DIR"
    } > "$FAKE_PS"
    run bash "$SCRIPT" "$DIR" proj prod odoo "$PASSWORD_FILE"
    [ "$status" -eq 0 ]
    [ "$(cat "$DOCKER_ID")" = ccc ]
}

@test "no running odoo container is a failed reading, not an empty one" {
    : > "$FAKE_PS"
    run bash "$SCRIPT" "$DIR" proj prod odoo "$PASSWORD_FILE"
    [ "$status" -ne 0 ]
    [[ "$output" == *"the odoo container of proj is not running"* ]]
    ! grep -q "^exec" "$DOCKER_CALLS"
    [[ "$output" != *"db_bytes"* ]]
}

@test "docker that cannot list the containers says so" {
    export FAKE_PS_STATUS=1
    run bash "$SCRIPT" "$DIR" proj prod odoo "$PASSWORD_FILE"
    [ "$status" -ne 0 ]
    [[ "$output" == *"could not list the containers of compose project proj"* ]]
}

@test "a failed program fails the reading" {
    printf 'raise SystemExit(3)\n' > "$TMP/py/psycopg2/__init__.py"
    run bash "$SCRIPT" "$DIR" proj prod odoo "$PASSWORD_FILE"
    [ "$status" -ne 0 ]
    [[ "$output" == *"could not measure the instance's storage"* ]]
}

@test "one JSON line with the sizes and the largest tables" {
    run bash "$SCRIPT" "$DIR" proj prod odoo "$PASSWORD_FILE"
    [ "$status" -eq 0 ]
    [ "${#lines[@]}" -eq 1 ]
    [ "$(field 'd["db_bytes"]')" = 123456789 ]
    [ "$(field 'd["tables"][0]')" = "{'bytes': 5000000, 'index_bytes': 1000000, 'name': 'mail_message', 'rows': 1234}" ]
    [ "$(field 'd["tables"][2]["rows"]')" = None ]
    [ "$(field 'd["filestore_bytes"] >= 4000')" = True ]
    [ "$(field 'd["filestore_timed_out"]')" = False ]
}

@test "the reading is read-only, cut at 30 s and at 5 s of a lock" {
    run bash "$SCRIPT" "$DIR" proj prod odoo "$PASSWORD_FILE"
    [ "$status" -eq 0 ]
    [ "$(sed -n 2p "$FAKE_PG_LOG")" = "SET TRANSACTION READ ONLY" ]
    grep -qx "SET LOCAL statement_timeout = 30000" "$FAKE_PG_LOG"
    grep -qx "SET LOCAL lock_timeout = 5000" "$FAKE_PG_LOG"
    [ "$(tail -1 "$FAKE_PG_LOG")" = ROLLBACK ]
}

@test "each module says where its code comes from" {
    run bash "$SCRIPT" "$DIR" proj prod odoo "$PASSWORD_FILE"
    [ "$status" -eq 0 ]
    [ "$(field '{m["name"]: m["origin"] for m in d["modules"]}')" = "{'base': 'odoo', 'web': 'odoo', 'web_responsive': 'web', 'my_private': 'private', 'gone_module': 'missing', 'ghost': 'missing', 'studio_customization': 'imported', 'legacy': 'odoo', 'from_zip': 'imported'}" ]
    [ "$(field 'd["modules"][2]')" = "{'auto_install': False, 'depends': ['web'], 'name': 'web_responsive', 'origin': 'web', 'state': 'installed'}" ]
    [ "$(field 'd["modules"][1]["auto_install"]')" = True ]
    [ "$(field 'd["modules"][3]["state"]')" = "to upgrade" ]
}

@test "a PostgreSQL 9.2 under an old Odoo: no lock_timeout, no imported column" {
    export FAKE_PG=pg9
    run bash "$SCRIPT" "$DIR" proj prod odoo "$PASSWORD_FILE"
    [ "$status" -eq 0 ]
    ! grep -q "lock_timeout" "$FAKE_PG_LOG"
    grep -q "SELECT id, name, state, auto_install, false FROM ir_module_module" "$FAKE_PG_LOG"
    [ "$(field 'd["tables"][1]["rows"]')" = 0 ]
    [ "$(field 'd["tables"][2]["rows"]')" = 0 ]
    [ "$(field '{m["name"]: m["origin"] for m in d["modules"]}["from_zip"]')" = missing ]
}

@test "a filestore whose du runs out of time is left out and said so" {
    export FAKE_DU_TIMEOUT=1
    run bash "$SCRIPT" "$DIR" proj prod odoo "$PASSWORD_FILE"
    [ "$status" -eq 0 ]
    [ "$(field 'd["filestore_bytes"]')" = None ]
    [ "$(field 'd["filestore_timed_out"]')" = True ]
    [ "$(field 'd["db_bytes"]')" = 123456789 ]
}

@test "a database without a filestore yet has an empty one" {
    rm -rf "$IC_ROOT/var/lib/odoo/filestore/prod"
    run bash "$SCRIPT" "$DIR" proj prod odoo "$PASSWORD_FILE"
    [ "$status" -eq 0 ]
    [ "$(field 'd["filestore_bytes"]')" = 0 ]
}
