"""Post-migrate for 1.0.273 — the Spanish of a job type's description, again.

The description of the job type «Download Neutralized Backup» says whose
credentials a neutralized copy empties (the mail servers' and the payment
providers'). The job type is data of the module: an update loads
``i18n/es.po`` without overwriting the Spanish a record already holds, so
the English changed and the Spanish still said «credenciales borradas».

The Spanish of that field (``description``) of that job type is read again
from ``i18n/es.po`` and overwrites the stored one, for every installed
Spanish. Nothing else is reloaded.

Idempotent, and safe where the job type is missing.
"""
import logging

from odoo import SUPERUSER_ID, api
from odoo.tools.translate import TranslationImporter, get_po_paths

_logger = logging.getLogger(__name__)

_MODULE = "incubacloud"

#: The ``ir.model.data`` names of the job types whose description is reloaded.
JOB_TYPES = ("backup_download_neutralized",)


def migrate(cr, version):
    """Reload the Spanish of the job type's description from ``es.po``.

    :param cr: the database cursor.
    :param str version: the version installed before this one.
    """
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    langs = env["res.lang"].search([
        ("active", "=", True), ("code", "=like", "es%"),
    ]).mapped("code")
    xmlids = {f"{_MODULE}.{name}" for name in JOB_TYPES}
    importer = TranslationImporter(cr, verbose=False)
    for lang in langs:
        for po_path in get_po_paths(_MODULE, lang):
            importer.load_file(po_path, lang, xmlids=xmlids)
    importer.model_translations = {
        model: {
            field: entries
            for field, entries in fields_.items()
            if field == "description"
        }
        for model, fields_ in importer.model_translations.items()
    }
    importer.save(force_overwrite=True)
    env.invalidate_all()
    _logger.info(
        "[core] Spanish of the description of %s reloaded for %s",
        ", ".join(JOB_TYPES), ", ".join(langs) or "no Spanish",
    )
