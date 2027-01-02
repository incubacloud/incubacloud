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
# A dump that creates a database (``pg_dump --create``) is refused, whatever
# that database is called, the instance's own name too: here Odoo makes it,
# and what follows would be loaded into another, or not at all (2-jan-2027).
# So is a dump of ``pg_dumpall``, told by the header it always starts with,
# with or without ``--clean``.

# Print the program on stdout, for a container's ``python -c``. Its argument
# is the version of PostgreSQL the instance runs, empty when it is not known;
# the archive is at ``/mnt/restore.zip``. Its last line is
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
ARCHIVE = sys.argv[2] if len(sys.argv) > 2 else "/mnt/restore.zip"
CHUNK = 1 << 20
OPENS = b"-- PostgreSQL database dump"
CLOSES = b"-- PostgreSQL database dump complete"
TABLE = b"ir_module_module"
MADE_ON = re.compile(br"^-- Dumped from database version (\d+)", re.M)
# What a dump may hold before its first object: blanks, comments, psql's own
# commands, and whole statements on the session, a database or the server.
BEFORE = re.compile(br"""\s+|--[^\n]*|/\*[\s\S]*?\*/|\\[^\n]*|
    (?:SET|RESET|GRANT|REVOKE|SECURITY\ LABEL|ALTER\ ROLE|CREATE\ (?:ROLE|USER|TABLESPACE)
    |SELECT\ pg_catalog\.set_config|(?:CREATE|ALTER|DROP|COMMENT\ ON)\s+DATABASE)\b
    (?:[^;'"]|'[^']*'|"[^"]*")*;""", re.X | re.I)
CREATES = re.compile(br"CREATE\s+DATABASE\b", re.I)
# What pg_dumpall writes first, on every version (12 to 18): its dumps create
# the databases they hold, and the drops of --clean stop the reading above.
CLUSTER = re.compile(br"\s*--\r?\n-- PostgreSQL database cluster dump\r?\n")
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


def creates_database(start):
    """Return whether the dump creates a database before its first object.

    Where ``pg_dump`` and ``pg_dumpall`` do. What comes before it is read one
    whole statement at a time, so the same words in a comment, a string, a row
    or a function are not one.
    """
    at = 0
    while True:
        piece = BEFORE.match(start, at)
        if not piece:
            return False
        if CREATES.match(piece.group()):
            return True
        at = piece.end()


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
    if CLUSTER.match(start) or creates_database(start):
        return "creates-database"
    return None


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
