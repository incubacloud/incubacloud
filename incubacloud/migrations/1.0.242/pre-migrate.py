"""Pre-migrate for 1.0.242 — the names of instances, servers and projects are one text.

Until 1.0.241 ``name`` of ``cloud.instance``, ``cloud.host`` and
``cloud.project`` was translatable, stored as ``jsonb`` with one value per
language. A rename written in Spanish changed the Spanish value only. The
jobs the cron dispatches run with no language and read the English value;
a job a user starts on an instance with no queue is dispatched in the
user's request and reads the user's language. Which of them built the
remote directory and the Docker project of an instance depends on who ran
its last job, and this script cannot know it. Each row keeps its English
value; a row without one keeps the first it has. A row whose languages
disagree is named in the log with every value, to check by hand which
remote directory exists on its server.

Two instances of one project that end with one name would break the
unique index on ``(project_id, name)`` once the column is text: the one
whose languages all agree and that has an English value (or the oldest)
keeps it, and each other takes a value of its other languages that no
instance of the project keeps, or its name followed by ``-<id>``, named in
the log. The renamed rows are written through a placeholder of their own,
so the index never sees two equal names on the way.

Then the three columns become text holding that value, the fields are
recorded as not translated, and they leave the registry's list of fields
translated in the database: Odoo read that list before the update and
would set the fields up as translated, turning the columns back. All of
it in this module's transaction, the one that records 1.0.242: an update
cut later on leaves no ``jsonb`` column behind.

Idempotent: a column already text is left as it is, and a row whose
English value is the one it keeps is not written.
"""
import logging

from odoo.modules.registry import Registry
from odoo.tools.sql import column_exists, convert_column_translatable, pg_varchar

_logger = logging.getLogger(__name__)

#: The tables and their models.
_MODELS = {
    "cloud_instance": "cloud.instance",
    "cloud_host": "cloud.host",
    "cloud_project": "cloud.project",
}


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


def _log_disagreement(table, row_id, translations, kept):
    """Name a row whose languages disagree, or that had no English value.

    :param str table: the table
    :param int row_id: the row
    :param dict translations: the stored ``{lang: name}``
    :param str kept: the value it keeps
    """
    values = ", ".join(
        f"{lang} {translations[lang]!r}" for lang in sorted(translations)
    ) or "nothing"
    check = (
        "; the cron's jobs read the English value and a job a user started"
        " on it with no queue read the user's language: check by hand which"
        " remote directory exists on its server"
        if table == "cloud_instance" else ""
    )
    _logger.warning(
        "1.0.242: %s %s keeps the name %r; it read %s%s",
        table, row_id, kept, values, check,
    )


def _resolve(cr, table):
    """Return ``{id: name}`` of the rows whose English value changes.

    Every row keeps its English value, else its first one; two instances
    of one project left with one name keep one each. Logs each row whose
    languages disagree, or that had no English value, and each renamed
    for a clash.

    :param cr: database cursor
    :param str table: the table
    :rtype: dict
    """
    project = ", project_id" if table == "cloud_instance" else ", NULL"
    cr.execute(f"SELECT id, name{project} FROM {table} ORDER BY id")  # noqa: S608
    names, stored, by_project, not_object = {}, {}, {}, set()
    for row_id, translations, project_id in cr.fetchall():
        if not isinstance(translations, dict):
            # Never written by the ORM, which stores ``{lang: name}``.
            # Rewritten as an object, or its ``->>'en_US'`` would be NULL.
            not_object.add(row_id)
            translations = {"en_US": translations} if translations else {}
        kept = _kept(row_id, translations)
        names[row_id], stored[row_id] = kept, translations
        others = _others(translations, kept)
        if others or not translations.get("en_US"):
            _log_disagreement(table, row_id, translations, kept)
        if project_id:
            # The rows whose languages agree and that have an English
            # value first, then the oldest.
            by_project.setdefault(project_id, []).append(
                (bool(others) or not translations.get("en_US"), row_id),
            )
    for members in by_project.values():
        # Every name an instance of the project keeps, before any is
        # renamed: a new one is none of them.
        used = {names[row_id] for _rank, row_id in members}
        held = set()
        for _rank, row_id in sorted(members):
            kept = names[row_id]
            if kept not in held:
                held.add(kept)
                continue
            free = [n for n in _others(stored[row_id], kept) if n not in used]
            new = free[0] if free else f"{kept}-{row_id}"
            while new in used:
                new = f"{new}-{row_id}"
            _logger.warning(
                "1.0.242: %s %s takes the name %r: another instance of "
                "its project keeps %r%s",
                table, row_id, new, kept,
                "; its remote directory on its server may carry the old name:"
                " check by hand which one exists"
                if table == "cloud_instance" else "",
            )
            names[row_id] = new
            used.add(new)
            held.add(new)
    return {
        row_id: name for row_id, name in names.items()
        if row_id in not_object or stored[row_id].get("en_US") != name
    }


def _reduce(cr, table):
    """Write every row's English value as the one it keeps.

    Each row that changes first takes a placeholder of its own (no
    language, its id), then its name: no two rows of a project hold one
    value on the way, whatever order the rows come in.

    :param cr: database cursor
    :param str table: the table, its ``name`` column ``jsonb``
    """
    changed = _resolve(cr, table)
    for row_id in changed:
        cr.execute(
            f"UPDATE {table} SET name = jsonb_build_object('1.0.242', id)"  # noqa: S608
            " WHERE id = %s",
            (row_id,),
        )
    for row_id, name in changed.items():
        cr.execute(
            f"UPDATE {table} SET name = jsonb_build_object('en_US', %s::text)"  # noqa: S608
            " WHERE id = %s",
            (name, row_id),
        )


def migrate(cr, version):
    """Make the three names one text, the clashes resolved.

    :param cr: database cursor
    :param version: module version being upgraded from
    """
    if not version:
        return
    translated = Registry(cr.dbname)._database_translated_fields
    for table, model in _MODELS.items():
        if _is_jsonb(cr, table):
            _reduce(cr, table)
            convert_column_translatable(cr, table, "name", pg_varchar())
            _logger.info("1.0.242: %s.name is text, its English value kept", table)
        cr.execute(
            "UPDATE ir_model_fields SET translate = false"
            " WHERE model = %s AND name = 'name' AND translate",
            (model,),
        )
        # A set while an update loads the modules; outside one (a test)
        # Odoo 18 leaves it an empty tuple.
        if isinstance(translated, set):
            translated.discard(f"{model}.name")
