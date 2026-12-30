#!/usr/bin/env bash
# The program that checks a backup archive before a restore replaces the
# database with it (``restore.sh verify-file``).
#
# The loader (``ic_db_load_args``) drops the instance's database first and
# opens the archive after, so an archive it cannot read has to be found
# before. The program runs in the instance's own ``odoo`` container, with
# the Python and the ``pg_restore`` the loader will use, so what it can
# read is what the loader can read: from Python 2.7 (Odoo 8.0) on.
#
# What each loader takes, and so what passes:
#   both        a ZIP with ``dump.sql``, plain SQL, at its top, with or
#               without ``filestore/``; whatever else it holds is ignored,
#               as the loader ignores it
#   click-odoo  also a file ``pg_restore`` reads (``pg_dump -Fc``, ``-Ft``)
#
# Everything the loader would read is read to its end, so the ZIP's own
# checksums are checked, and nothing is written: no disk is needed, and one
# buffer of memory whatever the archive's size.
#
# A dump is held to what every Odoo database has (``ir_module_module``),
# and to ``pg_dump``'s closing line only when it has its opening one: a dump
# written or filtered by hand may have neither, and loads.

# Print the program on stdout, for a container's ``python -c``. Its argument
# is the database tool (``ic_db_tool``); the archive is at
# ``/mnt/restore.zip``. Its last line is ``archive-check: ok`` (exit 0) or
# ``archive-check: <reason>`` (exit 3); any other exit is a check that could
# not be made. The reasons are those ``_archive_refusal`` words for the user
# (models/restore_instance_executor.py). A quoted heredoc: nothing here is
# expanded by the host's shell.
ic_check_archive_program() {
    cat <<'PY'
import re
import struct
import subprocess
import sys
import tarfile
import zipfile
import zlib

ARCHIVE = sys.argv[2] if len(sys.argv) > 2 else "/mnt/restore.zip"
CHUNK = 1 << 20
OPENS = b"-- PostgreSQL database dump"
CLOSES = b"-- PostgreSQL database dump complete"
TABLE = b"ir_module_module"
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


def check_dump(archive):
    """Read dump.sql to its end and return why it cannot be loaded, or None."""
    start = tail = b""
    table = closes = False
    with archive.open("dump.sql") as member:
        while True:
            chunk = member.read(CHUNK)
            if not chunk:
                break
            start = start or chunk[:4096]
            window = tail + chunk
            table = table or TABLE in window
            closes = closes or CLOSES in window
            tail = window[-len(CLOSES):]
    if start.startswith(b"PGDMP"):
        return "no-database"
    if OPENS in start and not closes:
        return "cut-dump"
    return None if table else "no-database"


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


def tar_is_whole():
    """Read a tar of ``pg_dump -Ft`` to its end and return whether it is whole.

    pg_restore reads one cut between two members as a whole one, and Python
    2.7 gives a member cut short as if it ended there: its bytes are counted.
    pg_dump writes ``restore.sql`` last.
    """
    last = ""
    try:
        with tarfile.open(ARCHIVE, "r:") as archive:
            for member in archive:
                last = member.name
                held = archive.extractfile(member)
                size = 0
                while held:
                    chunk = held.read(CHUNK)
                    if not chunk:
                        break
                    size += len(chunk)
                if size != member.size:
                    return False
    except (tarfile.TarError, EOFError, IOError, ValueError):
        return False
    return last == "restore.sql"


def pg_restore(*args):
    """Run pg_restore on the archive; return its exit and what it printed."""
    run = subprocess.Popen(
        ("pg_restore",) + args + (ARCHIVE,),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    said = run.communicate()[0]
    return run.returncode, said


def check_raw(tool, head):
    """Check a file that is not a ZIP: one of pg_dump's, or nothing we load."""
    status, said = pg_restore("--list")
    custom = head.startswith(b"PGDMP")
    newer = b"unsupported version" in said
    if status and not custom and not newer:
        verdict("not-archive")
    if tool != "click-odoo":
        verdict("needs-zip")
    if not status:
        if TABLE not in said:
            verdict("no-database")
        if not custom and not tar_is_whole():
            verdict("damaged", "a tar that does not reach its end")
        # The whole of it, turned into SQL that goes nowhere.
        status, said = pg_restore("--file=/dev/null")
    if status:
        newer = b"unsupported version" in said
        verdict("newer-dump" if newer else "damaged", said.decode("ascii", "ignore").strip()[-160:])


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
    check_raw(sys.argv[1], first)
verdict("ok")
PY
}
