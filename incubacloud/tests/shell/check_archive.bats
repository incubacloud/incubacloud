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
