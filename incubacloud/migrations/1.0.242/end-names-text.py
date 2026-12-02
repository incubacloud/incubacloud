"""End-migrate for 1.0.242 — the name columns become text.

``pre-migrate`` left the English value of every name of ``cloud.instance``,
``cloud.host`` and ``cloud.project`` as the one each keeps. Odoo loads a
field the database records as translated (``ir_model_fields.translate``)
as translated for the whole update, so the columns are still ``jsonb``
here. They become ``varchar`` holding the English value, and the three
fields are recorded as not translated: an update after this one would
otherwise load them as translated again and turn the columns back.

Idempotent: a column already text is left as it is.
"""
import logging

from odoo.tools.sql import column_exists, convert_column_translatable, pg_varchar

_logger = logging.getLogger(__name__)

#: The tables and their models.
_MODELS = {
    "cloud_instance": "cloud.instance",
    "cloud_host": "cloud.host",
    "cloud_project": "cloud.project",
}


def migrate(cr, version):
    """Turn the three ``name`` columns into text, recorded as not translated.

    :param cr: database cursor
    :param version: module version being upgraded from
    """
    if not version:
        return
    for table, model in _MODELS.items():
        if not column_exists(cr, table, "name"):
            continue
        cr.execute(
            """
            SELECT udt_name FROM information_schema.columns
             WHERE table_schema = current_schema()
               AND table_name = %s AND column_name = 'name'
            """,
            (table,),
        )
        if cr.fetchone()[0] == "jsonb":
            convert_column_translatable(cr, table, "name", pg_varchar())
            _logger.info("1.0.242: %s.name is text, its English value kept", table)
        cr.execute(
            "UPDATE ir_model_fields SET translate = NULL"
            " WHERE model = %s AND name = 'name' AND translate IS NOT NULL",
            (model,),
        )
