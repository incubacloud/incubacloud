#!/usr/bin/env bash
# The program that checks a backup archive before a restore replaces the
# database with it (``restore.sh verify-file``).
#
# The loader (``ic_db_load_args``) drops the instance's database first and
# opens the archive after, so an archive it cannot read has to be found
# before. The program runs in the instance's own ``odoo`` container, with
# the Python the loader will use, so what it can read is what the loader can
# read: from Python 2.7 (Odoo 8.0) on.
#
# What passes is a ZIP with ``dump.sql``, plain SQL, at its top, with or
# without ``filestore/``; whatever else it holds is ignored, as the loader
# ignores it. A file of ``pg_dump -Fc`` is refused on every series, though
# click-odoo loads it: it brings no attachments, and the instance's are
# removed for it (1-jan-2027).
#
# Everything the loader would read is read to its end, so the ZIP's own
# checksums are checked, and nothing is written: no disk is needed, and one
# buffer of memory whatever the archive's size.
#
# A dump is held to what every Odoo database has (``ir_module_module``),
# and to ``pg_dump``'s closing line only when it has its opening one: a dump
# written or filtered by hand may have neither, and loads.
#
# A dump made on PostgreSQL 18 or later is refused for an instance on an
# earlier one: that server cannot read how 18 writes the ``NOT NULL`` a table
# inherits, and five of Odoo's own tables are left out (1-jan-2027). No other
# version is compared, and a dump that does not say its own passes: what it
# leaves out is found after the load (``lib/load_errors.sh``).
#
# A dump of ``pg_dump --create`` connects to the database it creates: one
# that is not called as the instance's would be loaded beside it, and the
# instance's left empty. It is refused (2-jan-2027).

# Print the program on stdout, for a container's ``python -c``. Its arguments
# are the version of PostgreSQL the instance runs and the name of its
# database, each empty when it is not known; the archive is at ``/mnt/restore.zip``. Its last line is
# ``archive-check: ok`` (exit 0) or ``archive-check: <reason>`` (exit 3); any
# other exit is a check that could not be made. The reasons are those ``_archive_refusal`` words for the user
# (models/restore_instance_executor.py). A quoted heredoc: nothing here is
# expanded by the host's shell.
ic_check_archive_program() {
    cat <<'PY'
import re
import struct
import sys
import zipfile
import zlib

RUNS = re.match(r"\d+", sys.argv[1])
ARCHIVE = sys.argv[3] if len(sys.argv) > 3 else "/mnt/restore.zip"
CHUNK = 1 << 20
OPENS = b"-- PostgreSQL database dump"
CLOSES = b"-- PostgreSQL database dump complete"
TABLE = b"ir_module_module"
MADE_ON = re.compile(br"^-- Dumped from database version (\d+)", re.M)
DATABASE = sys.argv[2]
if not isinstance(DATABASE, bytes):
    DATABASE = DATABASE.encode("utf-8", "surrogateescape")
# What a dump may hold before its first object: blanks, comments, psql's own
# commands, and whole statements on the session, a database or a role.
BEFORE = re.compile(br"""\s+|--[^\n]*|\\[^\n]*|
    (?:SET|RESET|GRANT|REVOKE|SECURITY\ LABEL|ALTER\ ROLE
    |SELECT\ pg_catalog\.set_config|(?:CREATE|ALTER|DROP|COMMENT\ ON)\ DATABASE)\b
    (?:[^;'"]|'[^']*'|"[^"]*")*;""", re.X)
CONNECT = re.compile(br"""\\c(?:onnect)?\s+(?:-reuse-previous=\w+\s+)?
    (?:"((?:[^"]|"")*)"|([^\s"']+))""", re.X)
DBNAME = re.compile(br"\bdbname\s*=\s*(?:'((?:[^'\\]|\\.)*)'|(\S+))")
DAMAGED = [zipfile.BadZipfile, zlib.error, struct.error, EOFError, IOError, ValueError]
try:
    import lzma
    DAMAGED.append(lzma.LZMAError)
except ImportError:
    pass


def verdict(reason, detail=""):
    """Print the verdict, after what it was read from, and exit with it."""
    if detail:
        print("the archive: " + repr(str(detail))[:200])
    print("archive-check: " + reason)
    sys.exit(0 if reason == "ok" else 3)


def check_member(archive, name):
    """Read a member to its end: its checksum is compared there."""
    with archive.open(name) as member:
        while member.read(CHUNK):
            pass


def connects_to(command):
    """Return the database a command of psql connects to, or None.

    As pg_dump writes it: the name alone, in quotes when it is not plain, or
    ``-reuse-previous=on "dbname='...'"``. None for any other command, for a
    connection to the same database and for one this does not read.
    """
    found = CONNECT.match(command)
    if not found:
        return None
    quoted, plain = found.groups()
    name = plain if quoted is None else quoted.replace(b'""', b'"')
    if b"=" in name:
        found = DBNAME.search(name)
        if not found:
            return None
        quoted, plain = found.groups()
        return plain if quoted is None else re.sub(br"\\(.)", br"\1", quoted)
    return None if name == b"-" or b"://" in name else name


def loads_elsewhere(start):
    """Return whether the dump connects to another database before its first object.

    Only what comes before it is read, one whole statement at a time: a
    connection in a comment of the database, a row or a function is not one.
    """
    at, connected = 0, DATABASE
    while DATABASE:
        piece = BEFORE.match(start, at)
        if not piece:
            break
        at = piece.end()
        connected = connects_to(piece.group()) or connected
    return connected != DATABASE


def check_dump(archive):
    """Read dump.sql to its end and return why it cannot be loaded, or None."""
    start = tail = b""
    table = closes = False
    with archive.open("dump.sql") as member:
        while True:
            chunk = member.read(CHUNK)
            if not chunk:
                break
            start = start or chunk
            window = tail + chunk
            table = table or TABLE in window
            closes = closes or CLOSES in window
            tail = window[-len(CLOSES):]
    if start.startswith(b"PGDMP"):
        return "no-database"
    if OPENS in start[:4096] and not closes:
        return "cut-dump"
    if not table:
        return "no-database"
    made_on = MADE_ON.search(start[:4096])
    if made_on and RUNS and int(made_on.group(1)) >= 18 > int(RUNS.group()):
        return "newer-server"
    return "other-database" if loads_elsewhere(start) else None


def check_zip():
    """Check a ZIP as the loader reads it: dump.sql and filestore/ only."""
    try:
        with zipfile.ZipFile(ARCHIVE) as archive:
            names = archive.namelist()
            if "dump.sql" not in names:
                verdict("no-dump")
            reason = check_dump(archive)
            if reason:
                verdict(reason)
            for name in names:
                if name.startswith("filestore/"):
                    check_member(archive, name)
    # A method Python does not implement, or a password.
    except RuntimeError as exc:
        verdict("unreadable", exc)
    except tuple(DAMAGED) as exc:
        verdict("damaged", exc)


with open(ARCHIVE, "rb") as archive_file:
    first = archive_file.read(4096)
if not first:
    verdict("empty")
if zipfile.is_zipfile(ARCHIVE):
    check_zip()
elif first.startswith(b"PK\x03\x04"):
    verdict("damaged", "it has the start of a ZIP and not its end")
elif re.match(br"[\xef\xbb\xbf\s]*<.*?(doctype\s+html|html|head|body)\b", first.lower(), re.S):
    verdict("web-page")
else:
    verdict("needs-zip" if first.startswith(b"PGDMP") else "not-archive")
verdict("ok")
PY
}
