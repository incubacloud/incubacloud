#!/usr/bin/env bats
# Tests for the program of scripts/lib/check_archive.sh, run for real on
# archives made here. ``pg_restore`` is stubbed: LIST_STATUS, LIST_SAID,
# READ_STATUS and READ_SAID are what it answers to --list and to the
# reading of the whole file.

setup() {
    # shellcheck source=../../scripts/lib/check_archive.sh
    source "${BATS_TEST_DIRNAME}/../../scripts/lib/check_archive.sh"
    TMP="$(mktemp -d)"
    ic_check_archive_program > "$TMP/check.py"
    mkdir -p "$TMP/bin"
    cat > "$TMP/bin/pg_restore" <<'STUB'
#!/usr/bin/env bash
case "$1" in
    --list) printf '%s\n' "${LIST_SAID-215; 1259 16408 TABLE public ir_module_module odoo}"; exit "${LIST_STATUS:-0}" ;;
    --file=/dev/null) : > "$READ"; printf '%s\n' "${READ_SAID:-}"; exit "${READ_STATUS:-0}" ;;
esac
exit 9
STUB
    chmod +x "$TMP/bin/pg_restore"
    export PATH="$TMP/bin:$PATH"
    # Made when pg_restore is given the whole file to read.
    export READ="$TMP/read"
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

# _check [tool]: run the program on $TMP/a.zip.
_check() {
    run python3 "$TMP/check.py" "${1:-click-odoo}" "$TMP/a.zip"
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

@test "a ZIP with its dump loads, with and without a filestore, for both tools" {
    _zip ZIP_DEFLATED dump.sql "$OPENS$TABLE$CLOSES" manifest.json '{}' filestore/ '' filestore/ab/abcd x
    _check; _loads
    _check odoo-db; _loads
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
    LIST_STATUS=1 _check; _refused not-archive
    # A page a dump holds is not one.
    printf 'INSERT INTO x VALUES (1);\n<html><body>' > "$TMP/a.zip"
    LIST_STATUS=1 _check; _refused not-archive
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

@test "a pg_dump archive loads with click-odoo alone" {
    printf 'PGDMP...' > "$TMP/a.zip"
    _check; _loads
    _check odoo-db; _refused needs-zip
    LIST_SAID='1; TABLE public other' _check; _refused no-database
}

@test "a pg_dump archive that does not read to its end is refused" {
    printf 'PGDMP...' > "$TMP/a.zip"
    READ_STATUS=1 READ_SAID='could not read from input file: end of file' _check
    _refused damaged
    LIST_STATUS=1 LIST_SAID='unsupported version (1.16) in file header' _check
    _refused newer-dump
}

# _tar: make $TMP/a.zip as pg_dump -Ft does: toc.dat, the data of a table
# and restore.sql last, which begins at $LAST.
_tar() {
    python3 - "$TMP/a.zip" "$TMP/last" <<'PY'
import io
import sys
import tarfile
with tarfile.open(sys.argv[1], "w:") as archive:
    for name, size in (("toc.dat", 900), ("3001.dat", 5000), ("restore.sql", 700)):
        last = archive.offset
        member = tarfile.TarInfo(name)
        member.size = size
        archive.addfile(member, io.BytesIO(b"x" * size))
open(sys.argv[2], "w").write(str(last))
PY
    LAST="$(cat "$TMP/last")"
}

@test "a pg_dump tar is read whole before pg_restore is asked" {
    _tar
    _check; _loads
    [ -e "$READ" ]
    _check odoo-db; _refused needs-zip
}

@test "a pg_dump tar cut anywhere is refused without asking pg_restore to read it" {
    # In a member, between two, and in the last one: pg_restore reads a
    # tar without its last members as a whole one.
    for cut in member between last; do
        _tar
        case "$cut" in
            member) size=3000 ;;
            between) size="$LAST" ;;
            last) size="$((LAST + 600))" ;;
        esac
        truncate -s "$size" "$TMP/a.zip"
        _check; _refused damaged
        [ ! -e "$READ" ]
    done
}

@test "a pg_dump tar of a newer PostgreSQL is called one" {
    _tar
    LIST_STATUS=1 LIST_SAID='pg_restore: error: unsupported version (1.16) in file header' _check
    _refused newer-dump
}

@test "a check that cannot be made is neither good nor refused" {
    printf 'PGDMP...' > "$TMP/a.zip"
    rm "$TMP/bin/pg_restore"
    PATH="$TMP/bin" run "$(command -v python3)" "$TMP/check.py" click-odoo "$TMP/a.zip"
    [ "$status" -eq 1 ]
}
