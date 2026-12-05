#!/usr/bin/env bash
# Measure what an instance stores: its database, its largest tables, its
# installed modules with where their code comes from, and its filestore.
#
# Usage: measure_storage.sh <instance_dir> <compose_project> <dbname> <dbuser> <dbpassword_file>
#
# Prints exactly one line, a JSON object:
#
#   db_bytes             pg_database_size of the instance's database
#   filestore_bytes      ``du -sb`` of its filestore; null when it could
#                        not be read, 0 when the database has none yet
#   filestore_timed_out  true when ``du`` ran out of time (DU_SECONDS)
#   tables               the TABLES largest tables: name, bytes (indexes
#                        and TOAST included), index_bytes, rows (the
#                        planner's estimate; null when never analysed)
#   modules              each module installed, or about to be installed,
#                        upgraded or removed: name, state, auto_install,
#                        origin and depends (the names it depends on)
#
# and exits non-zero with an ic_die message when the reading could not be
# taken: no running odoo container, a database that does not answer, a
# query out of time. The panel then keeps the reading it had.
#
# The origin of a module is read from the instance, never from GitHub:
# Doodba links every module it serves into /opt/odoo/auto/addons, so the
# link says which repository of custom/src it comes from. ``odoo`` for
# Odoo's own (the links into custom/src/odoo, and those of
# odoo/odoo/addons, or openerp/addons up to 9.0, which are not linked:
# ``base``), ``private`` for custom/src/private and anything outside
# custom/src, ``imported`` for what only the database has (an imported
# module, ``studio_customization``), ``missing`` when the instance has no
# code for it.
#
# The containers are found by their compose labels and entered with
# ``docker exec``, not ``docker compose exec``: the script never reads the
# compose file, which a deploy or a rebuild may be rewriting at that very
# moment (the hidden jobs only wait for those jobs to end before they
# start). Only the odoo container of <compose_project> whose working
# directory is <instance_dir> counts: two directories may share a project
# name. One-off containers (``docker compose run``, a rebuild's boot test)
# are not the instance.
#
# The platform manages Odoo 7.0 through 19.0, so the program runs under the
# container's Python 2 or 3 and asks the database only what PostgreSQL 9.0
# already had (pg_database_size, pg_total_relation_size, pg_indexes_size,
# pg_class.reltuples). Whether ``ir_module_module`` has ``imported`` is
# asked of ``information_schema``, not inferred from the Odoo version the
# panel holds. ``lock_timeout`` exists from 9.3 and is set only there.
#
# The password is read from a file the job staged owner-only and handed
# to the container through the environment, as read_last_login.sh does:
# an argument is in the host's process list and in whatever logs the SSH
# session. The program travels on stdin, so nothing of it passes through
# a quoting layer.
set -euo pipefail
# shellcheck source-path=SCRIPTDIR source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"

ic_require_args 5 "$#" \
    "measure_storage.sh <instance_dir> <compose_project> <dbname> <dbuser> <dbpassword_file>"

# Seconds docker may take to list the containers.
LIST_SECONDS=20
# Seconds the whole reading may take inside the container: the queries,
# each cut at 30 s by statement_timeout, and the filestore's du, cut at
# 120 s, with room for a slow start (4-dec-2026).
EXEC_SECONDS=300

dir="$(ic_expand_home "$1")"
project="$2"
db="$3"
db_user="$4"
[ -f "$5" ] || ic_die "password file not found: $5"
IC_PASSWORD="$(cat -- "$5")"
export IC_PASSWORD

# Print the id of the running odoo container of $project whose working
# directory is $dir; return 1 when docker cannot list them, 2 when there
# is none. A container without the working directory label (an old
# compose) is taken as the instance's: the project name is the panel's.
odoo_container() {
    local resolved listed id oneoff wd
    resolved="$(readlink -m "$dir")"
    listed="$("$IC_TIMEOUT" "$LIST_SECONDS" docker ps \
        --filter "label=com.docker.compose.project=$project" \
        --filter "label=com.docker.compose.service=odoo" \
        --format '{{.ID}}|{{.Label "com.docker.compose.oneoff"}}|{{.Label "com.docker.compose.project.working_dir"}}')" ||
        return 1
    while IFS='|' read -r id oneoff wd; do
        [ -n "$id" ] || continue
        [ "$oneoff" != True ] || continue
        if [ -n "$wd" ] && [ "$(readlink -m "$wd")" != "$resolved" ]; then
            continue
        fi
        printf '%s\n' "$id"
        return 0
    done <<<"$listed"
    return 2
}

rc=0
container="$(odoo_container)" || rc=$?
case "$rc" in
    0) ;;
    1) ic_die "could not list the containers of compose project $project" ;;
    *) ic_die "the odoo container of $project is not running: nothing to measure" ;;
esac

# shellcheck disable=SC2016  # the container's sh expands nothing of ours
"$IC_TIMEOUT" "$EXEC_SECONDS" docker exec -i \
    -e IC_DB="$db" -e IC_USER="$db_user" -e IC_PASSWORD \
    "$container" sh -c '
if python3 -c "import psycopg2" 2>/dev/null; then
    exec python3 -
else
    exec python -
fi
' <<'PYEOF' || ic_die "could not measure the instance's storage"
import json
import os
import subprocess

import psycopg2

# Where the reading looks, under IC_ROOT (empty in a container; the
# tests' fake tree otherwise).
ROOT = os.environ.get("IC_ROOT", "")
AUTO = ROOT + "/opt/odoo/auto/addons"
SRC = ROOT + "/opt/odoo/custom/src"
FILESTORE = ROOT + "/var/lib/odoo/filestore"
# Odoo's own modules that Doodba does not link: base, and the others of
# the server's own addons directory (openerp/ up to 9.0).
CORE_DIRS = ("odoo/odoo/addons", "odoo/openerp/addons")
STATES = ("installed", "to upgrade", "to remove", "to install")
# The largest tables kept: what the Storage card lists.
TABLES = 10
# One query of the reading at most 30 s; a table locked by an ALTER or a
# VACUUM FULL given up after 5 s, read again the next day (4-dec-2026).
STATEMENT_TIMEOUT_MS = 30000
LOCK_TIMEOUT_MS = 5000
# The filestore's du at most 120 s, at the lowest CPU and disk priority:
# the values of the observability collector (12-nov-2026).
DU_SECONDS = 120

conn = psycopg2.connect(
    host="db",
    dbname=os.environ["IC_DB"],
    user=os.environ["IC_USER"],
    password=os.environ["IC_PASSWORD"],
)
cur = conn.cursor()
cur.execute("SET TRANSACTION READ ONLY")
cur.execute("SET LOCAL statement_timeout = %d" % STATEMENT_TIMEOUT_MS)
cur.execute("SELECT current_setting('server_version_num')")
if int(cur.fetchone()[0]) >= 90300:
    cur.execute("SET LOCAL lock_timeout = %d" % LOCK_TIMEOUT_MS)

cur.execute("SELECT pg_database_size(current_database())")
db_bytes = int(cur.fetchone()[0])

cur.execute(
    "SELECT c.relname, pg_total_relation_size(c.oid),"
    " pg_indexes_size(c.oid), c.reltuples"
    " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE c.relkind = 'r' AND n.nspname = 'public'"
    " ORDER BY 2 DESC, 1 LIMIT %d" % TABLES
)
tables = []
for name, total, indexes, reltuples in cur.fetchall():
    rows = int(round(reltuples)) if reltuples is not None else None
    tables.append({
        "name": name,
        "bytes": int(total),
        "index_bytes": int(indexes),
        # -1 from PostgreSQL 14 on: never vacuumed nor analysed.
        "rows": rows if rows is not None and rows >= 0 else None,
    })

cur.execute(
    "SELECT 1 FROM information_schema.columns"
    " WHERE table_schema = 'public' AND table_name = 'ir_module_module'"
    " AND column_name = 'imported'"
)
has_imported = bool(cur.fetchone())
cur.execute(
    "SELECT id, name, state, auto_install"
    + (", imported" if has_imported else ", false")
    + " FROM ir_module_module WHERE state IN %s ORDER BY name",
    (STATES,),
)
modules = cur.fetchall()
cur.execute(
    "SELECT d.module_id, d.name FROM ir_module_module_dependency d"
    " JOIN ir_module_module m ON m.id = d.module_id"
    " WHERE m.state IN %s ORDER BY d.name",
    (STATES,),
)
depends = {}
for module_id, name in cur.fetchall():
    depends.setdefault(module_id, []).append(name)
conn.rollback()
conn.close()

src = os.path.realpath(SRC)


def origin(name, imported):
    """Where the code of module *name* comes from, read on disk."""
    if imported or name == "studio_customization":
        return "imported"
    link = os.path.join(AUTO, name)
    if os.path.lexists(link):
        target = os.path.realpath(link)
        if not os.path.isdir(target):
            return "missing"
        rel = os.path.relpath(target, src)
        if rel == os.curdir or rel.startswith(os.pardir):
            return "private"
        return rel.split(os.sep)[0]
    for core in CORE_DIRS:
        if os.path.isdir(os.path.join(SRC, core, name)):
            return "odoo"
    return "missing"


installed = []
for module_id, name, state, auto_install, imported in modules:
    installed.append({
        "name": name,
        "state": state,
        "auto_install": bool(auto_install),
        "origin": origin(name, imported),
        "depends": depends.get(module_id, []),
    })

filestore_bytes = None
timed_out = False
path = os.path.join(FILESTORE, os.environ["IC_DB"])
if not os.path.isdir(path):
    # Odoo makes it with the first attachment it stores on disk.
    filestore_bytes = 0
else:
    du = subprocess.Popen(
        [
            "sh", "-c",
            "if command -v ionice >/dev/null 2>&1; then"
            ' exec timeout %d nice -n 19 ionice -c 3 du -sb "$1"; fi;'
            ' exec timeout %d nice -n 19 du -sb "$1"' % (DU_SECONDS, DU_SECONDS),
            "sh", path,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out = du.communicate()[0].decode("utf-8", "replace").split()
    if du.returncode == 124:
        timed_out = True
    elif out and out[0].isdigit():
        # A file it could not read leaves du non-zero with a total of the rest.
        filestore_bytes = int(out[0])

print(json.dumps({
    "db_bytes": db_bytes,
    "filestore_bytes": filestore_bytes,
    "filestore_timed_out": timed_out,
    "tables": tables,
    "modules": installed,
}, sort_keys=True, separators=(",", ":")))
PYEOF
