"""Post-migrate for 1.0.273 — the Spanish of two records, read again.

The description of the job type «Download Neutralized Backup» says whose
credentials a neutralized copy empties (the mail servers' and the payment
providers'). The job type is data of the module: an update loads
``i18n/es.po`` without overwriting the Spanish a record already holds, so
the English changed and the Spanish still said «credenciales borradas».

The Spanish of that field (``description``) of that job type is read again
from ``i18n/es.po`` and overwrites the stored one, for every installed
Spanish.

The message of the metric rule «Disk almost full» ends in ``%(sources)s``,
where the metrics central's server says that logs stop being saved. The
Spanish stored before has no such marker, so the alert would leave the
sentence out. It is read again only where the stored one is what an earlier
release shipped: one edited by hand is kept.

Nothing else is reloaded. Idempotent, and safe where a record is missing.
"""
import logging

from odoo import SUPERUSER_ID, api
from odoo.tools.translate import TranslationImporter, get_po_paths

_logger = logging.getLogger(__name__)

_MODULE = "incubacloud"

#: The ``ir.model.data`` names of the job types whose description is reloaded.
JOB_TYPES = ("backup_download_neutralized",)

#: The ``ir.model.data`` name of the metric rule whose message is reloaded.
RULE = "metric_rule_disk_critical"
#: The only Spanish of that message an earlier release shipped.
RULE_OLD_SPANISH = "El disco de %(host)s está al %(value)s%% de su capacidad."


def _reload(cr, langs, field, names):
    """Overwrite the stored translations of a field with those of ``es.po``.

    :param cr: the database cursor.
    :param list langs: the codes of the languages to reload.
    :param str field: the translated field.
    :param names: the ``ir.model.data`` names of the records.
    """
    xmlids = {f"{_MODULE}.{name}" for name in names}
    importer = TranslationImporter(cr, verbose=False)
    for lang in langs:
        for po_path in get_po_paths(_MODULE, lang):
            importer.load_file(po_path, lang, xmlids=xmlids)
    importer.model_translations = {
        model: {
            name: entries
            for name, entries in fields_.items()
            if name == field
        }
        for model, fields_ in importer.model_translations.items()
    }
    importer.save(force_overwrite=True)


def migrate(cr, version):
    """Reload the Spanish of the two texts from ``es.po``.

    :param cr: the database cursor.
    :param str version: the version installed before this one.
    """
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    langs = env["res.lang"].search([
        ("active", "=", True), ("code", "=like", "es%"),
    ]).mapped("code")
    _reload(cr, langs, "description", JOB_TYPES)
    rule = env.ref(f"{_MODULE}.{RULE}", raise_if_not_found=False)
    rule_langs = [
        lang for lang in langs
        if rule and rule.with_context(lang=lang).message == RULE_OLD_SPANISH
    ]
    _reload(cr, rule_langs, "message", (RULE,))
    env.invalidate_all()
    _logger.info(
        "[core] Spanish reloaded: the description of %s for %s, the message "
        "of %s for %s",
        ", ".join(JOB_TYPES), ", ".join(langs) or "no Spanish",
        RULE, ", ".join(rule_langs) or "no Spanish",
    )
