"""Pre-migrate for 1.0.242 — the names of instances, servers and projects are one text.

Until 1.0.241 ``name`` of ``cloud.instance``, ``cloud.host`` and
``cloud.project`` was translatable, stored as ``jsonb`` with one value per
language. A rename written in Spanish changed the Spanish value only, and
a job that ran in English read the old one: another remote directory,
another Docker project. Each row keeps its English value, the one the cron
bot's jobs read; a row without one keeps the first it has, written as its
English one. A row whose languages disagree is named in the log with what
it keeps and what it loses.

Two instances of one project that end with one name would break the
unique index on ``(project_id, name)`` once the column is text: the one
whose languages all agree (or the oldest) keeps it, and each other takes a
value of its other languages still free in the project, or its name
followed by ``-<id>``, named in the log.

The column stays ``jsonb`` here: Odoo loads a field the database still
records as translated as translated for the whole update, and would turn
a text column back. ``end-names-text`` turns it into text once the update
has loaded everything.

Idempotent: a column already text is left as it is, and a row whose
English value is the one it keeps is not written.
"""
import json
import logging

from odoo.tools.sql import column_exists

_logger = logging.getLogger(__name__)

_TABLES = ("cloud_instance", "cloud_host", "cloud_project")


def _is_jsonb(cr, table):
    """Return whether ``table.name`` is still a ``jsonb`` column.

    :param cr: database cursor
    :param str table: the table
    :rtype: bool
    """
    if not column_exists(cr, table, "name"):
        return False
    cr.execute(
        """
        SELECT udt_name FROM information_schema.columns
         WHERE table_schema = current_schema()
           AND table_name = %s AND column_name = 'name'
        """,
        (table,),
    )
    return cr.fetchone()[0] == "jsonb"


def _kept(row_id, translations):
    """Return the value a row keeps: its English one, else its first.

    :param int row_id: the row's id, for a row with no value at all
    :param translations: the stored ``{lang: name}``
    :return: the name kept
    :rtype: str
    """
    if translations.get("en_US"):
        return translations["en_US"]
    for lang in sorted(translations):
        if translations[lang]:
            return translations[lang]
    return f"unnamed-{row_id}"


def _others(translations, kept):
    """Return the row's other values, by language, without *kept*.

    :param dict translations: the stored ``{lang: name}``
    :param str kept: the value kept
    :rtype: list[str]
    """
    return [
        translations[lang] for lang in sorted(translations)
        if translations[lang] and translations[lang] != kept
    ]


def _resolve(cr, table):
    """Return ``{id: name}`` for every row, the instances' clashes resolved.

    Logs each row whose languages disagree, or that had no English value.

    :param cr: database cursor
    :param str table: the table
    :rtype: dict
    """
    project = ", project_id" if table == "cloud_instance" else ", NULL"
    cr.execute(f"SELECT id, name{project} FROM {table} ORDER BY id")  # noqa: S608
    rows = cr.fetchall()
    names, by_project = {}, {}
    for row_id, translations, project_id in rows:
        if not isinstance(translations, dict):
            # Never written by the ORM, which stores ``{lang: name}``.
            translations = {"en_US": translations} if translations else {}
        kept = _kept(row_id, translations)
        names[row_id] = kept
        others = _others(translations, kept)
        if others or not translations.get("en_US"):
            _logger.warning(
                "1.0.242: %s %s keeps the name %r, the one its jobs read in "
                "English; it read %s in other languages, which it loses",
                table, row_id, kept, ", ".join(map(repr, others)) or "nothing else",
            )
        if project_id:
            by_project.setdefault(project_id, []).append(
                (bool(others), row_id, translations),
            )
    for members in by_project.values():
        taken = set()
        # The rows whose languages agree first, then the oldest.
        for _renamed, row_id, translations in sorted(members):
            kept = names[row_id]
            if kept in taken:
                free = [n for n in _others(translations, kept) if n not in taken]
                new = free[0] if free else f"{kept}-{row_id}"
                while new in taken:
                    new = f"{new}-{row_id}"
                _logger.warning(
                    "1.0.242: %s %s takes the name %r: another instance of "
                    "its project keeps %r",
                    table, row_id, new, kept,
                )
                names[row_id] = kept = new
            taken.add(kept)
    return names


def migrate(cr, version):
    """Reduce every name to its English value, the clashes resolved.

    :param cr: database cursor
    :param version: module version being upgraded from
    """
    if not version:
        return
    for table in _TABLES:
        if not _is_jsonb(cr, table):
            continue
        for row_id, name in _resolve(cr, table).items():
            cr.execute(
                f"UPDATE {table} SET name = %s::jsonb"  # noqa: S608
                " WHERE id = %s AND name->>'en_US' IS DISTINCT FROM %s",
                (json.dumps({"en_US": name}), row_id, name),
            )
