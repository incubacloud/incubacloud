#!/usr/bin/env bats
# Tests for the program of scripts/lib/check_archive.sh, run for real on
# archives made here.

setup() {
    # shellcheck source=../../scripts/lib/check_archive.sh
    source "${BATS_TEST_DIRNAME}/../../scripts/lib/check_archive.sh"
    TMP="$(mktemp -d)"
    ic_check_archive_program > "$TMP/check.py"
    # What pg_dump writes, with the table every Odoo has.
    OPENS='--\n-- PostgreSQL database dump\n--\n'
    TABLE='CREATE TABLE public.ir_module_module (\n    id integer NOT NULL\n);\n'
    CLOSES='--\n-- PostgreSQL database dump complete\n--\n'
}

teardown() {
    rm -rf "$TMP"
}

# _zip <how> <member> <text>...: make $TMP/a.zip with those members.
_zip() {
    python3 - "$TMP/a.zip" "$@" <<'PY'
import sys
import zipfile
path, how, *members = sys.argv[1:]
with zipfile.ZipFile(path, "w", getattr(zipfile, how)) as archive:
    for name, text in zip(members[::2], members[1::2]):
        archive.writestr(name, text.replace("\\n", "\n"))
PY
}

# _check [postgres]: run the program on $TMP/a.zip, for an instance on that
# version of PostgreSQL (none told by default).
_check() {
    run python3 "$TMP/check.py" "${1:-}" "$TMP/a.zip"
}

# _begins <text>: make the archive of a dump that holds that before its first
# object, after what pg_dump writes first.
_begins() {
    python3 - "$TMP/a.zip" "$OPENS" "$TABLE" "$CLOSES" "$1" <<'PY'
import sys
import zipfile
path, opens, table, closes, text = sys.argv[1:]
session = "\n\\restrict Ujg6\n\nSET statement_timeout = 0;\nSELECT pg_catalog.set_config('search_path', '', false);\n\n"
dump = [part.replace("\\n", "\n") for part in (opens, table, closes)]
with zipfile.ZipFile(path, "w") as archive:
    archive.writestr("dump.sql", dump[0] + session + text + "\n" + dump[1] + dump[2])
PY
}

# _refused <reason>: it was refused for that.
_refused() {
    [ "$status" -eq 3 ]
    [ "${lines[-1]}" = "archive-check: $1" ]
}

# _loads: it can be loaded.
_loads() {
    [ "$status" -eq 0 ]
    [ "$output" = "archive-check: ok" ]
}

@test "a ZIP with its dump loads, with and without a filestore" {
    _zip ZIP_DEFLATED dump.sql "$OPENS$TABLE$CLOSES" manifest.json '{}' filestore/ '' filestore/ab/abcd x
    _check; _loads
    _zip ZIP_STORED dump.sql "$OPENS$TABLE$CLOSES"
    _check; _loads
}

@test "a dump written by hand, without pg_dump's lines, loads" {
    _zip ZIP_DEFLATED dump.sql "$TABLE"
    _check; _loads
}

@test "what pg_dump writes after its closing line changes nothing" {
    _zip ZIP_DEFLATED dump.sql "$OPENS$TABLE$CLOSES"'\n\\unrestrict abcdef\n'
    _check; _loads
}

@test "a member the loader ignores is not read" {
    _zip ZIP_STORED dump.sql "$OPENS$TABLE$CLOSES" notes.txt mark-of-the-notes
    python3 - "$TMP/a.zip" <<'PY'
import sys
data = open(sys.argv[1], "rb").read()
open(sys.argv[1], "wb").write(data.replace(b"mark-of-the-notes", b"mark-of-the-nOtes"))
PY
    _check; _loads
}

@test "a web page is told from any other file" {
    printf '<!DOCTYPE html>\n<html><body>Link expired</body></html>' > "$TMP/a.zip"
    _check; _refused web-page
    printf '\xef\xbb\xbf\n <HTML lang="en"><head></head>' > "$TMP/a.zip"
    _check; _refused web-page
    printf '<?xml version="1.0"?>\n<Error><Code>Expired</Code></Error>' > "$TMP/a.zip"
    _check; _refused not-archive
    # A page a dump holds is not one.
    printf 'INSERT INTO x VALUES (1);\n<html><body>' > "$TMP/a.zip"
    _check; _refused not-archive
}

@test "an empty file is refused" {
    : > "$TMP/a.zip"
    _check; _refused empty
}

@test "a ZIP cut anywhere is refused" {
    _zip ZIP_STORED dump.sql "$OPENS$TABLE$CLOSES" filestore/ab/abcd x
    size="$(stat -c %s "$TMP/a.zip")"
    truncate -s "$((size / 2))" "$TMP/a.zip"
    _check; _refused damaged
}

@test "a dump or a file of the filestore that changed is refused" {
    for mark in ir_module_module mark-of-the-file; do
        _zip ZIP_STORED dump.sql "$OPENS$TABLE$CLOSES" filestore/ab/abcd mark-of-the-file
        python3 - "$TMP/a.zip" "$mark" <<'PY'
import sys
mark = sys.argv[2].encode()
data = open(sys.argv[1], "rb").read()
assert mark in data
open(sys.argv[1], "wb").write(data.replace(mark, mark.upper()))
PY
        _check; _refused damaged
        [[ "$output" == *"Bad CRC-32"* ]]
    done
}

@test "a ZIP with a password is refused" {
    _zip ZIP_STORED dump.sql "$OPENS$TABLE$CLOSES"
    # The encryption bit of both headers, as a protected ZIP has it.
    python3 - "$TMP/a.zip" <<'PY'
import sys
data = bytearray(open(sys.argv[1], "rb").read())
data[6] |= 1
data[data.index(b"PK\x01\x02") + 8] |= 1
open(sys.argv[1], "wb").write(bytes(data))
PY
    _check; _refused unreadable
}

@test "a ZIP without dump.sql at its top is refused" {
    _zip ZIP_DEFLATED backup/dump.sql "$OPENS$TABLE$CLOSES" filestore/ab/abcd x
    _check; _refused no-dump
}

@test "a dump that is empty, of no Odoo or not in plain SQL is refused" {
    _zip ZIP_DEFLATED dump.sql ''
    _check; _refused no-database
    _zip ZIP_DEFLATED dump.sql "$OPENS$CLOSES"
    _check; _refused no-database
    _zip ZIP_DEFLATED dump.sql 'PGDMP TABLE ir_module_module'
    _check; _refused no-database
}

@test "a dump cut before pg_dump's closing line is refused" {
    _zip ZIP_DEFLATED dump.sql "$OPENS$TABLE"
    _check; _refused cut-dump
}

@test "the marks of a dump are found across two reads" {
    sed -i 's/^CHUNK = .*/CHUNK = 7/' "$TMP/check.py"
    _zip ZIP_DEFLATED dump.sql "$TABLE"
    _check; _loads
    _zip ZIP_DEFLATED dump.sql "$OPENS$TABLE$CLOSES"
    sed -i 's/chunk\[:4096\]/OPENS/' "$TMP/check.py"
    _check; _loads
}

# _made_on <version>: make $TMP/a.zip with a dump of a server of that version.
_made_on() {
    _zip ZIP_DEFLATED dump.sql \
        "$OPENS"'\n-- Dumped from database version '"$1"'\n-- Dumped by pg_dump version 18.7\n\nSET transaction_timeout = 0;\n'"$TABLE$CLOSES"
}

@test "a dump of PostgreSQL 18 or later is refused for an instance on an earlier one" {
    # An earlier server cannot read how 18 writes the NOT NULL a table
    # inherits: five tables of Odoo's own were never created.
    for made in 18.7 "18.1 (Debian 18.1-1.pgdg120+1)" 18beta1 19.0; do
        _made_on "$made"
        for runs in 12 14 17; do
            _check "$runs"; _refused newer-server
        done
    done
}

@test "no other version of PostgreSQL is compared" {
    _made_on 18.7
    _check 18; _loads
    _check 19; _loads
    _check ""; _loads
    _made_on 17.12
    _check 16; _loads
    _check 12; _loads
    _made_on 9.6.24
    _check 17; _loads
    # Without the line, and with it in the data alone.
    _zip ZIP_DEFLATED dump.sql "$OPENS$TABLE$CLOSES"
    _check 12; _loads
    _zip ZIP_DEFLATED dump.sql "$OPENS$TABLE"'1\t-- Dumped from database version 18.7\n'"$CLOSES"
    _check 12; _loads
}

@test "a dump that is cut is called cut, whatever server it came from" {
    _zip ZIP_DEFLATED dump.sql "$OPENS"'-- Dumped from database version 18.7\n'"$TABLE"
    _check 17; _refused cut-dump
}

@test "a dump that creates a database is refused, the instance's own name too" {
    # As pg_dump 12 to 18 write the name (2-jan-2027).
    for name in prod midb '"Prod"' '"mi-base"' "\"o'd\"\"d\\x; y\""; do
        _begins "CREATE DATABASE $name WITH TEMPLATE = template0 ENCODING = 'UTF8' LOCALE = 'en_US.utf8';"
        _check 17; _refused creates-database
        _check; _refused creates-database
    done
}

@test "the creation of a database is found after whatever may come before it" {
    for before in "COMMENT ON DATABASE midb IS 'it''s; mine';" \
            '-- of the house' $'/* of the house;\nit\'s old */' '\set QUIET on' \
            'ALTER DATABASE postgres SET work_mem TO '"'8MB';" \
            $'CREATE ROLE casa;\nALTER ROLE casa WITH LOGIN PASSWORD \'md5;x\';\nGRANT casa TO odoo;' \
            "CREATE TABLESPACE fast OWNER casa LOCATION '/srv/fast';" \
            '\connect template1'; do
        _begins "$before"$'\n'"CREATE DATABASE midb WITH TEMPLATE = template0;"
        _check; _refused creates-database
        _begins "$before"
        _check; _loads
    done
    _begins $'create\n  database midb;'
    _check; _refused creates-database
}

# _dumpall <how> <text>: make $TMP/a.zip with a dump as pg_dumpall writes it,
# with that before the database it holds.
_dumpall() {
    python3 - "$TMP/a.zip" "$1" "$OPENS" "$TABLE" "$CLOSES" "$2" <<'PY'
import sys
import zipfile
path, how, opens, table, closes, text = sys.argv[1:]
cluster = "--\n-- PostgreSQL database cluster dump\n--\n\n\\restrict Ujg6\n\nSET default_transaction_read_only = off;\nSET client_encoding = 'UTF8';\n\n"
dump = [part.replace("\\n", "\n") for part in (opens, table, closes)]
with zipfile.ZipFile(path, "w", getattr(zipfile, how)) as archive:
    archive.writestr("dump.sql", cluster + text + "\n\\connect midb\n\n" + dump[0] + dump[1] + dump[2]
                     + "\n--\n-- PostgreSQL database cluster dump complete\n--\n\n")
PY
}

@test "a dump of pg_dumpall is refused, with its drops and whatever else it holds before the database" {
    # pg_dumpall writes the same first lines on PostgreSQL 12 to 18.
    for before in "CREATE DATABASE midb WITH TEMPLATE = template0;" \
            $'DROP DATABASE IF EXISTS midb;\n\nDROP ROLE IF EXISTS casa;\n\nCREATE ROLE casa;' \
            $'DROP ROLE IF EXISTS casa;\nCREATE DATABASE midb;' \
            $'COMMENT ON ROLE casa IS \'mine\';\nDROP DATABASE IF EXISTS midb;' \
            $'\\connect template1\nCREATE TABLE public.t (a text);\nDROP DATABASE IF EXISTS midb;' \
            ''; do
        for how in ZIP_STORED ZIP_DEFLATED; do
            _dumpall "$how" "$before"
            _check 17; _refused creates-database
            _check; _refused creates-database
        done
    done
}

@test "the header of pg_dumpall only counts at the start of the file" {
    for where in $'-- PostgreSQL database cluster dump\n' \
            $'COMMENT ON DATABASE prod IS \'\n--\n-- PostgreSQL database cluster dump\n--\n\';' \
            $'CREATE TABLE public.t (a text);\nCOPY public.t (a) FROM stdin;\n--\n-- PostgreSQL database cluster dump\n--\n\\.\n'; do
        _begins "$where"
        _check 17; _loads
    done
    _zip ZIP_DEFLATED dump.sql "--\n-- PostgreSQL database cluster dump\n--\n\n$TABLE"
    _check; _refused creates-database
    _zip ZIP_DEFLATED dump.sql "$OPENS$TABLE$CLOSES"$'\n--\n-- PostgreSQL database cluster dump\n--\n'
    _check; _loads
}

@test "the same words where they are not a statement refuse nothing" {
    words=$'\nCREATE DATABASE midb WITH TEMPLATE = template0;\n'
    for text in "-- CREATE DATABASE midb;" "/*$words*/" '\echo CREATE DATABASE midb;' \
            "COMMENT ON DATABASE prod IS 'it''s$words';" \
            "SELECT pg_catalog.set_config('application_name', '$words', false);" \
            "CREATE ROLE \"a$words\";" \
            "COMMENT ON EXTENSION pg_trgm IS '$words';" \
            "CREATE FUNCTION public.f() RETURNS text LANGUAGE sql AS \$\$$words\$\$;" \
            "CREATE FUNCTION public.f() RETURNS text LANGUAGE sql AS 'SELECT 1;$words';" \
            $'CREATE TABLE public.t (a text);\nCOPY public.t (a) FROM stdin;'"$words"$'\\.\n' \
            $'CREATE TABLE public.t (a text);\nINSERT INTO public.t VALUES (\'it\'\'s;'"$words');"; do
        _begins "$text"
        _check 17; _loads
    done
}

@test "only the beginning of the dump is read for what it creates" {
    # A comment of two megabytes, never closed in what is read.
    python3 - "$TMP/a.zip" <<'PY'
import sys
import zipfile
dump = "COMMENT ON DATABASE prod IS '" + "a''b;" * 400000 + "\nCREATE DATABASE otra;\n';\nCREATE TABLE ir_module_module ();\n"
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as archive:
    archive.writestr("dump.sql", dump)
PY
    run timeout 20 python3 "$TMP/check.py" 17 "$TMP/a.zip"
    _loads
}

@test "a pg_dump archive is refused, whatever the instance runs" {
    printf 'PGDMP...' > "$TMP/a.zip"
    for runs in "" 12 17 18; do
        _check "$runs"; _refused needs-zip
    done
}

@test "a pg_dump tar is not an archive we load" {
    python3 - "$TMP/a.zip" <<'PY'
import io
import sys
import tarfile
with tarfile.open(sys.argv[1], "w:") as archive:
    for name in ("toc.dat", "3001.dat", "restore.sql"):
        member = tarfile.TarInfo(name)
        member.size = 900
        archive.addfile(member, io.BytesIO(b"x" * 900))
PY
    _check; _refused not-archive
}

@test "a check that cannot be made is neither good nor refused" {
    rm -f "$TMP/a.zip"
    _check
    [ "$status" -eq 1 ]
}
