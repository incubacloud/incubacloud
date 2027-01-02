#!/usr/bin/env bats
# Tests for the program of scripts/lib/load_errors.sh, run for real on logs
# of a database server. The lines are those of the trial of 1-jan-2027, in
# the format of ``postgres-autoconf`` (12 to 18), cut to what each case needs,
# the load's own errors with their code, as its sessions have them written.

setup() {
    # shellcheck source=../../scripts/lib/load_errors.sh
    source "${BATS_TEST_DIRNAME}/../../scripts/lib/load_errors.sh"
    TMP="$(mktemp -d)"
    LOG="$TMP/db.log"
    _begin
}

teardown() {
    rm -rf "$TMP"
}

# _line <pid> <level> <text>: add a line to the log, as the server writes it.
_line() {
    printf '2027-01-01 17:12:47.098 GMT [%s] %s:  %s\n' "$1" "$2" "$3" >> "$LOG"
}

# _failed <statement> [error] [pid] [code]: add a statement of the load that
# failed, with its error's code.
_failed() {
    _line "${3:-158}" ERROR "${4:-42704}: ${2:-something went wrong}"
    _line "${3:-158}" LOCATION 'get_role_oid, acl.c:5200'
    _line "${3:-158}" STATEMENT "$1"
}

# _begin: a new log, which begins with what the load's psql runs first.
_begin() {
    : > "$LOG"
    _failed 'SELECT incubacloud_load_check;' \
        'column "incubacloud_load_check" does not exist at character 8' 158 42703
}

# _read: run the program on the log of an instance whose database is $DB.
_read() {
    run env LC_ALL=C IC_LOAD_DATABASE="${DB-prod}" awk "$(ic_load_errors_program)" "$LOG"
    [ "$status" -eq 0 ]
}

# _ignores <kind> <statement> [error] [code]: that statement alone is ignored.
_ignores() {
    _begin
    _failed "$2" "${3:-}" 158 "${4:-}"
    _read
    [ "$output" = "[incubacloud] load ignored: 1 ($1 1)
disk=ok failed=0 check=ok" ] || { echo "not ignored as $1: $2"; echo "$output"; return 1; }
}

# _counts <statement> <name> [error] [code]: that statement alone counts, and
# is named so.
_counts() {
    _begin
    _failed "$1" "${3:-}" 158 "${4:-}"
    _read
    [ "${lines[-1]}" = "disk=ok failed=1 check=ok" ] || { echo "ignored: $1"; return 1; }
    [[ "${lines[0]}" == "[incubacloud] load failed: $2"* ]] || { echo "named so: ${lines[0]}"; return 1; }
    [[ "$output" != *"load ignored"* ]]
}

@test "each entry of the closed list is ignored" {
    # One line per entry, its statement as pg_dump or Odoo writes it. An
    # entry added to the list adds its line here.
    _ignores owner 'ALTER TABLE public.res_users OWNER TO casa;' 'role "casa" does not exist'
    _ignores owner 'ALTER SEQUENCE public.res_users_id_seq OWNER TO casa;'
    _ignores owner 'ALTER FUNCTION public.f(integer, text) OWNER TO "the house";'
    _ignores privileges 'GRANT SELECT ON TABLE public.res_users TO lector;' 'role "lector" does not exist'
    _ignores privileges 'REVOKE ALL ON TABLE public.res_users FROM casa;'
    _ignores privileges 'ALTER DEFAULT PRIVILEGES FOR ROLE casa IN SCHEMA public GRANT SELECT ON TABLES TO lector;'
    _ignores settings 'SET transaction_timeout = 0;' 'unrecognized configuration parameter "transaction_timeout"'
    _ignores settings "SELECT pg_catalog.set_config('search_path', '', false);"
    _ignores comments "COMMENT ON EXTENSION pg_trgm IS 'text similarity measurement';" 'must be owner of extension pg_trgm'
    _ignores comments "COMMENT ON COLUMN public.res_users.login IS 'Login';"
    _ignores existing 'CREATE SCHEMA public;' 'schema "public" already exists'
    _ignores existing 'CREATE LANGUAGE plpgsql;'
    _ignores existing 'CREATE OR REPLACE PROCEDURAL LANGUAGE plpgsql;'
    # What Odoo 8 to 13 run once the dump is loaded, without a semicolon.
    _ignores existing 'CREATE EXTENSION unaccent' 'extension "unaccent" already exists'
    # What a pg_dump made by hand with --create and with --clean writes: the
    # five lines of the trial of 2-jan-2027.
    _ignores existing "CREATE DATABASE prod WITH TEMPLATE = template0 ENCODING = 'UTF8' LOCALE = 'en_US.utf8';" 'database "prod" already exists'
    _ignores cleanup 'DROP TABLE public.res_partner;' 'table "res_partner" does not exist' 42P01
    _ignores cleanup 'ALTER TABLE ONLY public.res_users DROP CONSTRAINT res_users_login_key;' 'relation "public.res_users" does not exist' 42P01
    _ignores cleanup 'ALTER TABLE public.res_users ALTER COLUMN id DROP DEFAULT;' 'relation "public.res_users" does not exist' 42P01
    _ignores cleanup "SELECT pg_catalog.lo_unlink('4242');" 'large object 4242 does not exist'
}

@test "every kind of thing pg_dump --clean removes is ignored when it is not there, quoted names too" {
    # What pg_dump 12 and 18 write, and what 12 and 18 answer in a new
    # database (2-jan-2027).
    _ignores cleanup 'DROP ACCESS METHOD x;' 'access method "x" does not exist'
    _ignores cleanup 'DROP AGGREGATE public.x(integer);' 'aggregate public.x(integer) does not exist' 42883
    _ignores cleanup 'DROP CAST (public.x AS text);' 'type "public.x" does not exist'
    _ignores cleanup 'DROP COLLATION public.x;' 'collation "public.x" for encoding "UTF8" does not exist'
    _ignores cleanup 'DROP CONVERSION public.x;' 'conversion "public.x" does not exist'
    _ignores cleanup 'DROP DOMAIN public.x;' 'type "public.x" does not exist'
    _ignores cleanup 'DROP EVENT TRIGGER x;' 'event trigger "x" does not exist'
    _ignores cleanup 'DROP EXTENSION x;' 'extension "x" does not exist'
    _ignores cleanup 'DROP FOREIGN DATA WRAPPER x;' 'foreign-data wrapper "x" does not exist'
    _ignores cleanup 'DROP FOREIGN TABLE public.x;' 'foreign table "x" does not exist'
    _ignores cleanup 'DROP FUNCTION public.x(public.y);' 'type "public.y" does not exist'
    _ignores cleanup 'DROP FUNCTION otro.x();' 'schema "otro" does not exist' 3F000
    _ignores cleanup 'DROP INDEX public.x;' 'index "x" does not exist'
    _ignores cleanup 'DROP PROCEDURAL LANGUAGE x;' 'language "x" does not exist'
    _ignores cleanup 'DROP MATERIALIZED VIEW public.x;' 'materialized view "x" does not exist' 42P01
    _ignores cleanup 'DROP OPERATOR public.=== (integer, integer);' 'operator does not exist: integer public.=== integer' 42883
    _ignores cleanup 'DROP OPERATOR CLASS public.x USING btree;' 'operator class "public.x" does not exist for access method "btree"'
    _ignores cleanup 'DROP OPERATOR FAMILY public.x USING btree;' 'operator family "public.x" does not exist for access method "btree"'
    _ignores cleanup 'DROP POLICY p ON public.x;' 'relation "public.x" does not exist' 42P01
    _ignores cleanup 'DROP POLICY p ON public.hay;' 'policy "p" for table "hay" does not exist'
    _ignores cleanup 'DROP PROCEDURE public.x(IN a integer);' 'procedure public.x(integer) does not exist' 42883
    _ignores cleanup 'DROP PUBLICATION x;' 'publication "x" does not exist'
    _ignores cleanup 'DROP RULE r ON public.x;' 'relation "public.x" does not exist' 42P01
    _ignores cleanup 'DROP SCHEMA x;' 'schema "x" does not exist' 3F000
    _ignores cleanup 'DROP SEQUENCE public.x;' 'sequence "x" does not exist' 42P01
    _ignores cleanup 'DROP SERVER x;' 'server "x" does not exist'
    _ignores cleanup 'DROP STATISTICS public.x;' 'statistics object "public.x" does not exist'
    _ignores cleanup 'DROP SUBSCRIPTION x;' 'subscription "x" does not exist'
    for what in CONFIGURATION DICTIONARY PARSER TEMPLATE; do
        _ignores cleanup "DROP TEXT SEARCH $what public.x;" 'text search "public.x" does not exist'
    done
    _ignores cleanup 'DROP TRANSFORM FOR public.x LANGUAGE plpgsql;' 'type "public.x" does not exist'
    _ignores cleanup 'DROP TRIGGER t ON public.x;' 'relation "public.x" does not exist' 42P01
    _ignores cleanup 'DROP TYPE public.x;' 'type "public.x" does not exist'
    _ignores cleanup 'DROP USER MAPPING FOR casa SERVER x;' 'role "casa" does not exist'
    _ignores cleanup 'DROP VIEW public."Odd; View";' 'view "Odd; View" does not exist' 42P01
    _ignores cleanup 'ALTER TABLE "Odd; schema"."Odd Table" DROP CONSTRAINT "Odd key";' 'schema "Odd; schema" does not exist' 3F000
    _ignores cleanup 'ALTER TABLE ONLY public."Odd Table" ALTER COLUMN "Odd id" DROP DEFAULT;' 'relation "public.Odd Table" does not exist' 42P01
    # An old pg_dump (9.6, 10) removes the schema every new database has,
    # where Odoo's extensions already are.
    _ignores cleanup 'DROP SCHEMA public;' 'cannot drop schema public because other objects depend on it' 2BP01
}

@test "a removal that fails for anything else, or of what pg_dump does not remove, counts" {
    while IFS='|' read -r statement error code; do
        _begin
        _failed "$statement" "$error" 158 "$code"
        _read
        [ "$output" = "disk=ok failed=1 check=ok" ] || { echo "ignored: $statement ($code)"; return 1; }
    done <<'CASES'
DROP TABLE public.hay;|cannot drop table hay because other objects depend on it|2BP01
DROP VIEW public.hay;|"hay" is not a view|42809
DROP PROCEDURE public.x(integer);|must be owner of procedure x|42501
DROP POLICY p ON public.hay;|must be owner of relation hay|42501
DROP RULE r ON public.hay;|canceling statement due to lock timeout|55P03
DROP SCHEMA otro;|cannot drop schema otro because other objects depend on it|2BP01
DROP COLUMN ic_x;|column "ic_x" does not exist|42704
DROP ROLE ic_x;|role "ic_x" does not exist|42704
DROP TABLESPACE ic_x;|tablespace "ic_x" does not exist|42704
DROP OWNED BY ic_x;|role "ic_x" does not exist|42704
CASES
    _counts 'ALTER TABLE public.t DROP CONSTRAINT c;' 'ALTER TABLE public.t' 'cannot drop constraint c on table t because other objects depend on it' 2BP01
}

@test "only the creation of the instance's own database is ignored" {
    _counts "CREATE DATABASE otra WITH TEMPLATE = template0;" 'CREATE DATABASE otra' 'permission denied to create database'
    _counts "CREATE DATABASE prod2 WITH TEMPLATE = template0;" 'CREATE DATABASE prod2'
    _counts "CREATE DATABASE \"PROD\" WITH TEMPLATE = template0;" 'CREATE DATABASE "PROD"'
    _counts "CREATE DATABASE prod;" 'CREATE DATABASE prod'
    DB=otra _ignores existing "CREATE DATABASE otra WITH TEMPLATE = template0;"
    DB=otra _counts "CREATE DATABASE prod WITH TEMPLATE = template0;" 'CREATE DATABASE prod'
    # The name is read as it is, never as an expression; pg_dump quotes what
    # is not plain, and unquoted is another name.
    DB=pr.d _counts "CREATE DATABASE prod WITH TEMPLATE = template0;" 'CREATE DATABASE prod'
    DB='my-base.1' _ignores existing 'CREATE DATABASE "my-base.1" WITH TEMPLATE = template0;'
    DB='a\d"b' _ignores existing 'CREATE DATABASE "a\d""b" WITH TEMPLATE = template0;'
    DB=Prod _counts "CREATE DATABASE Prod WITH TEMPLATE = template0;" 'CREATE DATABASE Prod'
    # Told no name, none is its own.
    DB='' _counts "CREATE DATABASE prod WITH TEMPLATE = template0;" 'CREATE DATABASE prod'
    DB='' _counts 'CREATE DATABASE "" WITH TEMPLATE = template0;' 'CREATE DATABASE ""'
}

@test "what looks like an entry of the list and is not counts" {
    _counts "SELECT pg_catalog.setval('public.res_users_id_seq', 9, true);" 'SELECT pg_catalog.setval'
    _counts 'ALTER SEQUENCE public.res_users_id_seq OWNED BY public.res_users.id;' 'ALTER SEQUENCE public.res_users_id_seq'
    _counts 'ALTER TABLE public.res_users SET (fillfactor=70);' 'ALTER TABLE public.res_users'
    _counts 'ALTER TABLE ONLY public.res_users ALTER COLUMN login SET STATISTICS 500;' 'ALTER TABLE ONLY public.res_users'
    _counts 'ALTER TABLE public.res_users SET ACCESS METHOD columnar;' 'ALTER TABLE public.res_users'
    _counts 'CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;' 'CREATE EXTENSION IF NOT EXISTS unaccent'
    _counts 'CREATE EXTENSION unaccent;' 'CREATE EXTENSION unaccent'
    _counts 'CREATE EXTENSION IF NOT EXISTS ic_sola WITH SCHEMA public;' 'CREATE EXTENSION IF NOT EXISTS ic_sola'
    _counts 'CREATE SCHEMA otro;' 'CREATE SCHEMA otro' 'schema "otro" already exists'
    _counts 'CREATE SCHEMA "public2";' 'CREATE SCHEMA "public2"'
    _counts 'CREATE LANGUAGE plpython3u;' 'CREATE LANGUAGE plpython3u'
    # A table that is there already hides rows loaded twice.
    _counts 'CREATE TABLE public.ir_cron (' 'CREATE TABLE public.ir_cron' 'relation "ir_cron" already exists'
    _counts 'CREATE FUNCTION public.f() RETURNS integer' 'CREATE FUNCTION public.f' 'function "f" already exists with same argument types'
    _counts "SECURITY LABEL FOR anon ON COLUMN public.res_users.login IS 'x';" 'SECURITY LABEL FOR anon'
    _counts 'CREATE POLICY p ON public.res_users;' 'CREATE POLICY p'
    _counts 'ALTER TABLE public.res_users ENABLE ROW LEVEL SECURITY;' 'ALTER TABLE public.res_users'
    _counts 'ALTER TABLE public.res_users OWNER TO casa; DROP TABLE x;' 'ALTER TABLE public.res_users'
    _counts 'REFRESH MATERIALIZED VIEW public.v;' 'REFRESH MATERIALIZED VIEW public.v'
    # And what looks like the clean-up of pg_dump --clean.
    _counts "ALTER TABLE public.t ADD CONSTRAINT c CHECK ((n <> ' DROP CONSTRAINT x'::text));" 'ALTER TABLE public.t'
    _counts "ALTER TABLE ONLY public.t ALTER COLUMN id SET DEFAULT nextval('public.t_id_seq'::regclass);" 'ALTER TABLE ONLY public.t'
    _counts 'ALTER TABLE public.t DROP COLUMN n;' 'ALTER TABLE public.t'
    _counts 'ALTER TABLE public.t DROP CONSTRAINT c, ADD COLUMN n integer;' 'ALTER TABLE public.t'
    _counts "SELECT pg_catalog.lo_create('4242');" 'SELECT pg_catalog.lo_create'
}

@test "a load without a failed statement says nothing" {
    _read
    [ "$output" = "disk=ok failed=0 check=ok" ]
    _line 62 LOG 'checkpoint starting: immediate force wait'
    _line 173 FATAL 'database "prod" does not exist'
    _line 176 WARNING '"wal_level" is insufficient to publish logical changes'
    _line 176 HINT 'Set "wal_level" to "logical" before creating subscriptions.'
    printf 'server started\n\n done\n' >> "$LOG"
    _read
    [ "$output" = "disk=ok failed=0 check=ok" ]
}

@test "a dump of another house: its owners and privileges are ignored, its extension and its table count" {
    _line 173 FATAL 'database "prod" does not exist'
    _line 176 ERROR '42704: extension "ic_sola" is not available'
    _line 176 HINT 'The extension must first be installed on the system where PostgreSQL is running.'
    _line 176 STATEMENT 'CREATE EXTENSION IF NOT EXISTS ic_sola WITH SCHEMA public;'
    for what in 'TABLE public.res_partner' 'SEQUENCE public.res_partner_id_seq' \
            'TABLE public.res_users' 'SEQUENCE public.res_users_id_seq'; do
        _failed "ALTER $what OWNER TO casa;" 'role "casa" does not exist' 176
    done
    _failed 'COPY public.ic_sola_ref (id, t) FROM stdin;' 'relation "public.ic_sola_ref" does not exist' 176
    for n in $(seq 221); do
        _failed "GRANT SELECT ON TABLE public.t$n TO lector;" 'role "lector" does not exist' 176
    done
    _read
    [ "$output" = '[incubacloud] load ignored: 225 (owner 4, privileges 221)
[incubacloud] load failed: CREATE EXTENSION IF NOT EXISTS ic_sola: extension "ic_sola" is not available
[incubacloud] load failed: COPY public.ic_sola_ref
disk=ok failed=2 check=ok' ]
}

@test "an extension that is missing and the table that uses it count, the table named with its quotes" {
    _line 158 ERROR '42704: extension "ic_geo" is not available'
    _line 158 DETAIL 'Could not open extension control file "/x/ic_geo.control": No such file or directory.'
    _line 158 HINT 'The extension must first be installed on the system where PostgreSQL is running.'
    _line 158 STATEMENT 'CREATE EXTENSION IF NOT EXISTS ic_geo WITH SCHEMA public;'
    _line 158 ERROR '42704: type "public.ic_geom" does not exist at character 58'
    _line 158 STATEMENT 'CREATE TABLE public."Tabla Rara" ('
    printf '\t    id integer,\n\t    g public.ic_geom\n\t);\n' >> "$LOG"
    _failed 'COPY public."Tabla Rara" (id, g) FROM stdin;' 'relation "public.Tabla Rara" does not exist'
    _read
    [ "$output" = '[incubacloud] load failed: CREATE EXTENSION IF NOT EXISTS ic_geo: extension "ic_geo" is not available
[incubacloud] load failed: CREATE TABLE public."Tabla Rara": type "public.ic_geom" does not exist at character 58
[incubacloud] load failed: COPY public."Tabla Rara"
disk=ok failed=3 check=ok' ]
}

@test "a full disk is told in a COPY, in an index alone, and without a statement" {
    _line 91 ERROR '53100: could not extend file "base/16392/17883": No space left on device'
    _line 91 HINT 'Check free disk space.'
    _line 91 CONTEXT 'COPY res_groups, line 17'
    _line 91 STATEMENT 'COPY public.res_groups (id, name) FROM stdin;'
    _read
    [ "$output" = '[incubacloud] load failed: COPY public.res_groups
disk=full failed=1 check=ok' ]
    _begin
    _failed 'CREATE INDEX i ON public.b USING btree (n);' \
        'could not write to file "base/pgsql_tmp/pgsql_tmp85.0": No space left on device'
    _read
    [ "${lines[-1]}" = "disk=full failed=1 check=ok" ]
    _begin
    _line 1 PANIC 'could not write to file "pg_wal/xlogtemp.44": No space left on device'
    _read
    [ "$output" = "disk=full failed=0 check=ok" ]
    # A statement of the list that failed for the disk tells it too.
    _begin
    _failed "COMMENT ON TABLE public.b IS 'b';" \
        'could not extend file "base/1/2": No space left on device'
    _read
    [ "${lines[-1]}" = "disk=full failed=0 check=ok" ]
}

@test "the words of a full disk in the data are not a full disk" {
    _line 91 ERROR '42704: invalid input syntax for type integer: "No space left on device"'
    _line 91 STATEMENT 'COPY public.ir_logging (id, message) FROM stdin;'
    _line 91 CONTEXT 'COPY ir_logging, line 1: No space left on device'
    _line 92 LOG "duration: 9 ms  statement: INSERT INTO t VALUES ('No space left on device');"
    printf '\t%s\n' ': No space left on device' >> "$LOG"
    _read
    [ "${lines[-1]}" = "disk=ok failed=1 check=ok" ]
}

@test "an error and its statement are paired by their process" {
    # Another process's lines in between neither break the pair nor take it.
    _line 158 ERROR '42704: type "x" does not exist'
    _line 200 LOG 'temporary file: path "base/pgsql_tmp/pgsql_tmp200.0", size 1000'
    _line 200 STATEMENT 'CREATE INDEX other ON public.b USING btree (n);'
    _line 201 FATAL 'terminating background worker "parallel worker"'
    _line 201 STATEMENT 'CREATE INDEX another ON public.b USING btree (n);'
    _line 158 DETAIL 'a detail'
    _line 158 HINT 'a hint'
    _line 158 CONTEXT 'a context'
    _line 158 QUERY 'SELECT 1'
    _line 158 LOCATION 'typenameType, parse_type.c:270'
    _line 158 STATEMENT 'CREATE TABLE public.mapa ('
    _read
    [ "$output" = '[incubacloud] load failed: CREATE TABLE public.mapa: type "x" does not exist
disk=ok failed=1 check=ok' ]
}

@test "an error another line of its process closes takes no later statement" {
    _line 158 ERROR '57014: canceling statement due to user request'
    _line 158 LOG 'duration: 2000 ms'
    _line 158 STATEMENT 'CREATE TABLE public.mapa ('
    _read
    [ "$output" = "disk=ok failed=0 check=ok" ]
}

@test "what failed in a session that is not the load's is told apart and refuses nothing" {
    # The gauges' query of collect_pg.sh, cut by its time limit: its errors
    # have no code.
    _line 178 ERROR 'canceling statement due to statement timeout'
    _line 178 STATEMENT 'SELECT'
    printf '\t  (SELECT count(*) FROM pg_stat_activity)\n' >> "$LOG"
    _read
    [ "$output" = '[incubacloud] load ignored: 1 (other sessions 1)
disk=ok failed=0 check=ok' ]
    _line 179 ERROR 'canceling statement due to statement timeout'
    _line 179 STATEMENT 'SELECT'
    # A statement as the load's, of a person in the database's console.
    _line 180 ERROR 'type "x" does not exist at character 9'
    _line 180 STATEMENT 'CREATE TABLE public.mapa ('
    _failed 'GRANT SELECT ON TABLE public.t TO lector;' 'role "lector" does not exist'
    _failed 'CREATE TABLE public.mapa (' 'type "x" does not exist' 181
    _read
    [ "$output" = '[incubacloud] load ignored: 4 (privileges 1, other sessions 3)
[incubacloud] load failed: CREATE TABLE public.mapa: type "x" does not exist
disk=ok failed=1 check=ok' ]
}

@test "a full disk is told whatever session it failed in" {
    _line 178 ERROR 'could not write to file "base/pgsql_tmp/x": No space left on device'
    _line 178 STATEMENT 'SELECT 1'
    _read
    [ "${lines[-1]}" = "disk=full failed=0 check=ok" ]
}

@test "a log without what the load runs first says so" {
    # Rotated since the load began, without its statements, or of a load
    # whose sessions did not take their settings.
    : > "$LOG"
    _read
    [ "$output" = "disk=ok failed=0 check=none" ]
    _line 158 ERROR 'column "incubacloud_load_check" does not exist at character 8'
    _line 158 STATEMENT 'SELECT incubacloud_load_check;'
    _read
    [ "$output" = '[incubacloud] load ignored: 1 (other sessions 1)
disk=ok failed=0 check=none' ]
    : > "$LOG"
    _line 158 ERROR '42703: column "incubacloud_load_check" does not exist at character 8'
    _read
    [ "$output" = "disk=ok failed=0 check=none" ]
    : > "$LOG"
    _failed 'CREATE TABLE public.mapa (' 'type "x" does not exist'
    _read
    [ "${lines[-1]}" = "disk=ok failed=1 check=none" ]
}

@test "the statement two processes of an index failed in counts once" {
    for pid in 86 85; do
        _failed 'ALTER TABLE ONLY public.b_grande' \
            'could not write to file "base/pgsql_tmp/x": No space left on device' "$pid"
        printf '\t    ADD CONSTRAINT b_grande_pkey PRIMARY KEY (id);\n' >> "$LOG"
    done
    _read
    [ "${lines[-1]}" = "disk=full failed=1 check=ok" ]
    [ "${#lines[@]}" -eq 2 ]
}

@test "a statement that is not recognized counts and is never copied" {
    # Rows psql sent as a statement after a COPY that failed.
    _failed "$(printf '1\t(1,2) secret@example.com')" 'syntax error at or near "1" at character 1'
    _failed '-- a comment secret@example.com'
    _failed 'DELETE FROM secret;'
    _read
    [ "$output" = "disk=ok failed=3 check=ok" ]
}

@test "the error of a COPY or an INSERT, which may hold a row, is not written" {
    _failed 'COPY public.res_users (id, login) FROM stdin;' 'invalid input syntax for type integer: "secret"'
    _failed "INSERT INTO public.res_users VALUES (1, 'secret');" 'invalid input syntax for type integer: "secret"'
    _failed "SELECT 'secret' AS x;" 'an error'
    _read
    [[ "$output" != *secret* ]]
    [ "${lines[0]}" = "[incubacloud] load failed: COPY public.res_users" ]
    [ "${lines[1]}" = "[incubacloud] load failed: INSERT INTO public.res_users" ]
    [ "${lines[-1]}" = "disk=ok failed=3 check=ok" ]
}

@test "a name keeps its quotes, its spaces and its schema" {
    _counts 'COPY otro."Mi (tabla); ""rara""" (id) FROM stdin;' 'COPY otro."Mi (tabla); ""rara"""'
    _counts 'CREATE UNIQUE INDEX "Í ndice" ON otro.t USING btree (id);' 'CREATE UNIQUE INDEX "Í ndice"'
    _counts 'CREATE EXTENSION IF NOT EXISTS "uuid-ossp" WITH SCHEMA public;' 'CREATE EXTENSION IF NOT EXISTS "uuid-ossp"'
}

@test "twenty statements are named and every one is counted" {
    for n in $(seq 25); do _failed "CREATE TABLE public.t$n (" 'no'; done
    _read
    [ "$(grep -c 'load failed: ' <<< "$output")" -eq 20 ]
    [ "${lines[-1]}" = "disk=ok failed=25 check=ok" ]
}

@test "an error is cut at 160 characters, never inside one" {
    _failed 'CREATE TABLE public.t (' "$(printf 'x%.0s' $(seq 159))ñandú"
    _failed 'CREATE TABLE public.u (' "$(printf 'y\033[31m')"
    _read
    [ "${lines[0]}" = "[incubacloud] load failed: CREATE TABLE public.t: $(printf 'x%.0s' $(seq 159))" ]
    [ "${lines[1]}" = "[incubacloud] load failed: CREATE TABLE public.u: y [31m" ]
}

@test "the program runs on gawk as on mawk" {
    command -v gawk >/dev/null || skip "no gawk here"
    _failed 'GRANT SELECT ON TABLE public.t TO lector;'
    _failed 'CREATE DATABASE prod WITH TEMPLATE = template0;'
    _failed 'DROP MATERIALIZED VIEW public.v;' 'materialized view "v" does not exist' 158 42P01
    _line 178 ERROR 'canceling statement due to statement timeout'
    _line 178 STATEMENT 'SELECT'
    _failed 'ALTER TABLE ONLY public.t ALTER COLUMN "Odd id" DROP DEFAULT;'
    _failed 'CREATE TABLE public."Tabla Rara" (' "$(printf 'x%.0s' $(seq 159))ñandú"
    _read
    [ "$(LC_ALL=C IC_LOAD_DATABASE=prod gawk "$(ic_load_errors_program)" "$LOG")" = "$output" ]
}
