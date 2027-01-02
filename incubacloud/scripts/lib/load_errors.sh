#!/usr/bin/env bash
# The program that tells whether a database was loaded whole from the log
# of its server (``restore.sh restore-db``).
#
# Odoo loads a dump with ``psql``, without ``ON_ERROR_STOP`` and with its
# output thrown away: it ends well whatever statement failed, a full disk
# included. The server's log is the one place left that says it: an
# ``ERROR:`` line and, after it, the ``STATEMENT:`` that failed.
#
# The rule (the owner, 1-jan-2027): the database is the archive's, whole, or
# the restore is refused. Only the closed list of ``ignored`` passes, read
# from the first line of the statement, and of the error only the code that
# says that what was to be removed is not there; any other statement that
# fails refuses the load, known or not. A full disk refuses it always.
#
# ``restore.sh`` runs the load with two things of its own (``run_load``,
# 2-jan-2027), which the program counts on:
#
# - Its sessions, Odoo's and psql's, have their errors written with their
#   code (``ERROR:  42704: role ...``). One without is of another session, the
#   gauges' query of ``collect_pg.sh`` cut by its time limit or a person's,
#   and refuses nothing. The mark is in each line, so neither the process
#   that wrote it nor a log that rotated matters.
# - Its psql runs first a statement that fails. Its error in the log shows
#   that what the load's sessions say is there, in the format expected, since
#   the load began.
#
# To add an entry: a line in ``ignored``, with why it is harmless and the
# statement as it was seen, and its line in the list's test
# (tests/shell/load_errors.bats).

# Print the program on stdout, for ``awk`` (mawk, Debian's, reads it: no
# interval expressions), to run with ``LC_ALL=C``. It reads the log of the
# ``db`` service since the load began and, in the environment, the name of
# the instance's database (``IC_LOAD_DATABASE``), and writes:
#   [incubacloud] load ignored: <n> (<kind> <n>, ...)   when any was
#   [incubacloud] load failed: <statement>[: <error>]   twenty at most
#   disk=<ok|full> failed=<n> check=<ok|none>           always, the last
# ``failed`` counts every statement that refuses the load, named or not;
# ``check`` is ``none`` when what the load runs first is not in the log, which
# is then not whole. A quoted heredoc: nothing here is expanded by the shell.
ic_load_errors_program() {
    cat <<'AWK'
# The closed list: the kind of a statement whose failure, with an error of
# that code, changes nothing of what the database holds, or "" for any other.
function ignored(statement, code) {
    # The role is of the source's server: the object is there, and its owner
    # is who loads it.
    #   ALTER TABLE public.res_users OWNER TO casa;
    if (statement ~ /^ALTER .* OWNER TO ("[^"]*"|[^ ";]+);$/) return "owner"
    # Likewise: what a role that is not here may do.
    #   GRANT SELECT ON TABLE public.res_users TO lector;
    if (statement ~ /^(GRANT|REVOKE) /) return "privileges"
    #   ALTER DEFAULT PRIVILEGES FOR ROLE casa GRANT SELECT ON TABLES TO lector;
    if (statement ~ /^ALTER DEFAULT PRIVILEGES /) return "privileges"
    # Settings of the load's own session, one this server does not know.
    #   SET transaction_timeout = 0;
    if (statement ~ /^SET /) return "settings"
    #   SELECT pg_catalog.set_config('search_path', '', false);
    if (statement ~ /^SELECT pg_catalog\.set_config\(/) return "settings"
    # A description, the extension's own when its owner is another.
    #   COMMENT ON EXTENSION pg_trgm IS 'text similarity measurement';
    if (statement ~ /^COMMENT ON /) return "comments"
    # What every new database holds already.
    #   CREATE SCHEMA public;
    if (statement ~ /^CREATE SCHEMA public;$/) return "existing"
    #   CREATE OR REPLACE PROCEDURAL LANGUAGE plpgsql;
    if (statement ~ /^CREATE (OR REPLACE )?(PROCEDURAL )?LANGUAGE plpgsql;$/) return "existing"
    # Odoo 8 to 13 run it after the dump, which brought the extension, and
    # ignore its failure. Without a semicolon: the dump's own has one.
    #   CREATE EXTENSION unaccent
    if (statement ~ /^CREATE EXTENSION unaccent$/) return "existing"
    # A pg_dump --create of a database called as the instance's: what follows
    # goes into the one Odoo made. Of any other name, it does not.
    #   CREATE DATABASE prod WITH TEMPLATE = template0 ENCODING = 'UTF8';
    if (creates_own_database(statement)) return "existing"
    # An old pg_dump --clean (9.6, 10) removes it first, with what Odoo put
    # in it already there.
    #   DROP SCHEMA public;
    if (statement ~ /^DROP SCHEMA public;$/) return "cleanup"
    # A pg_dump --clean, which first removes what it will create: nothing of
    # it is in a new database. Only when it failed for that, as the removal
    # of something that is there has no place in a load.
    if (!missing(code)) return ""
    # Every kind pg_dump 12 to 18 writes.
    #   DROP TABLE public.res_partner;
    #   DROP POLICY p ON public.res_partner;
    if (statement ~ /^DROP (ACCESS METHOD|AGGREGATE|CAST|COLLATION|CONVERSION|DOMAIN|EVENT TRIGGER|EXTENSION|FOREIGN DATA WRAPPER|FOREIGN TABLE|FUNCTION|INDEX|PROCEDURAL LANGUAGE|MATERIALIZED VIEW|OPERATOR|POLICY|PROCEDURE|PUBLICATION|RULE|SCHEMA|SEQUENCE|SERVER|STATISTICS|SUBSCRIPTION|TABLE|TEXT SEARCH (CONFIGURATION|DICTIONARY|PARSER|TEMPLATE)|TRANSFORM|TRIGGER|TYPE|USER MAPPING|VIEW) /) return "cleanup"
    #   ALTER TABLE ONLY public.res_users DROP CONSTRAINT res_users_login_key;
    if (statement ~ /^ALTER TABLE (ONLY )?("[^"]*"|[^"; .]+)(\.("[^"]*"|[^"; .]+))? DROP CONSTRAINT ("[^"]*"|[^"; .]+);$/) return "cleanup"
    #   ALTER TABLE public.res_users ALTER COLUMN id DROP DEFAULT;
    if (statement ~ /^ALTER TABLE (ONLY )?("[^"]*"|[^"; .]+)(\.("[^"]*"|[^"; .]+))? ALTER COLUMN ("[^"]*"|[^"; .]+) DROP DEFAULT;$/) return "cleanup"
    #   SELECT pg_catalog.lo_unlink('4242');
    if (statement ~ /^SELECT pg_catalog\.lo_unlink\('[0-9]+'\);$/) return "cleanup"
    return ""
}

# Whether an error of that code says that what a statement names, or what it
# hangs from, is not there: a table, view or sequence; a function or
# operator; a schema; anything else.
function missing(code) {
    return code ~ /^(42P01|42883|3F000|42704)$/
}

# Whether the statement creates a database with the name of the instance's,
# written as pg_dump does: in quotes, or without them when it is plain. The
# name is compared as it is, never read as an expression.
function creates_own_database(statement,    name) {
    name = ENVIRON["IC_LOAD_DATABASE"]
    if (name == "") return 0
    if (name ~ /^[a-z_][a-z0-9_]*$/ && index(statement, "CREATE DATABASE " name " WITH ") == 1) return 1
    gsub(/"/, "\"\"", name)
    return index(statement, "CREATE DATABASE \"" name "\" WITH ") == 1
}

# The text in one line of <most> bytes at most, no character cut in two.
function clip(text, most) {
    gsub(/[\001-\037\177]/, " ", text)
    if (length(text) <= most) return text
    text = substr(text, 1, most)
    sub(/[\300-\377][\200-\277]*$/, "", text)
    return text
}

# What a statement was about: its words in capitals and the one after them,
# with its quotes (COPY public."Odd Table"). "" when it does not begin as a
# statement of a dump: it may be rows psql sent as one.
function named(statement,    name, word, quoted, c, i) {
    if (statement !~ /^(ALTER|COPY|CREATE|INSERT|REFRESH|SECURITY|SELECT) /) return ""
    for (i = 1; i <= length(statement); i++) {
        c = substr(statement, i, 1)
        if (c == "\"") quoted = !quoted
        if (!quoted && index("(;'", c)) break
        if (quoted || c != " ") { word = word c; continue }
        if (word == "") continue
        name = name (name == "" ? "" : " ") word
        if (word !~ /^[A-Z]+$/) return clip(name, 200)
        word = ""
    }
    if (word != "") name = name (name == "" ? "" : " ") word
    return clip(name, 200)
}

# Count a statement that failed, once however many processes failed in it.
# An error of the load's sessions begins with its code.
function failure(statement, error,    code, kind, name) {
    if (error !~ /^[0-9A-Z][0-9A-Z][0-9A-Z][0-9A-Z][0-9A-Z]: /) {
        others++
        return
    }
    code = substr(error, 1, 5)
    error = substr(error, 8)
    if (statement == "SELECT incubacloud_load_check;") {
        check = "ok"
        return
    }
    if (statement in known) return
    known[statement] = 1
    kind = ignored(statement, code)
    if (kind != "") {
        passed++
        of_kind[kind]++
        return
    }
    failed++
    name = named(statement)
    if (name == "" || shown == 20) return
    # The error of a COPY or an INSERT may hold a row's value.
    if (name !~ /^(COPY|INSERT) /) name = name ": " clip(error, 160)
    lines[++shown] = name
}

BEGIN { disk = "ok"; check = "none" }

# The server's lines: "2027-01-01 17:12:47.098 GMT [158] ERROR:  ...". The
# rest of a statement or a message follows on lines that begin with a tab,
# which are not read. Lines of other processes come in between, and a
# process may write DETAIL and the like between the two of a pair.
match($0, /^[0-9][-0-9]* [0-9][:.0-9]* [^ ]+ \[[0-9]+\] [A-Z0-9]+:  /) {
    said = substr($0, RLENGTH + 1)
    split(substr($0, 1, RLENGTH), head, /[][]/)
    process = head[2]
    level = head[3]
    gsub(/[ :]/, "", level)
    if (level ~ /^(ERROR|FATAL|PANIC|LOG|WARNING)$/ && said ~ /: No space left on device$/) disk = "full"
    if (level ~ /^(DETAIL|HINT|CONTEXT|QUERY|LOCATION)$/) next
    if (level == "STATEMENT" && process in pending) failure(said, pending[process])
    delete pending[process]
    if (level == "ERROR") pending[process] = said
}

END {
    if (passed + others) {
        kinds = split("owner privileges settings comments existing cleanup", order, " ")
        for (i = 1; i <= kinds; i++)
            if (order[i] in of_kind)
                list = list (list == "" ? "" : ", ") order[i] " " of_kind[order[i]]
        if (others) list = list (list == "" ? "" : ", ") "other sessions " others
        print "[incubacloud] load ignored: " (passed + others) " (" list ")"
    }
    for (i = 1; i <= shown; i++) print "[incubacloud] load failed: " lines[i]
    print "disk=" disk " failed=" (failed + 0) " check=" check
}
AWK
}
