"""Post-migrate for 1.0.260 — the Spanish of the proxy restart's confirmation.

The confirmation of «Push trusted proxies» says the panel and its instances
are «usually unavailable for a few seconds». The job type is data of the
module: an update loads ``i18n/es.po`` without overwriting the Spanish a
record already holds, so the English changed and the Spanish still said
«no estarán accesibles durante unos segundos».

The Spanish of that field (``action_confirm``) of that job type is read
again from ``i18n/es.po`` and overwrites the stored one, for every installed
Spanish. Nothing else is reloaded: a copy of production, updated from
1.0.259, showed that the other records this release changed already carry
the Spanish of ``es.po``.

Idempotent, and safe where the job type is missing.
"""
import logging

from odoo import SUPERUSER_ID, api
from odoo.tools.translate import TranslationImporter, get_po_paths

_logger = logging.getLogger(__name__)

_MODULE = "incubacloud"

#: The ``ir.model.data`` names of the job types whose confirmation is reloaded.
JOB_TYPES = ("push_trusted_proxies",)


def migrate(cr, version):
    """Reload the Spanish of the job type's confirmation from ``es.po``.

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
            if field == "action_confirm"
        }
        for model, fields_ in importer.model_translations.items()
    }
    importer.save(force_overwrite=True)
    env.invalidate_all()
    _logger.info(
        "[core] Spanish of the confirmation of %s reloaded for %s",
        ", ".join(JOB_TYPES), ", ".join(langs) or "no Spanish",
    )
