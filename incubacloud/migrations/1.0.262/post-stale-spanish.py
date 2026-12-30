"""Post-migrate for 1.0.262 — the Spanish of some texts, again.

The texts are those of the panel's backup destination, the host hardening,
the Doodba template and the project manager group, whose Spanish an earlier
release shipped and a module update does not replace.

A module update loads ``i18n/es.po`` without overwriting the Spanish a record
already holds, so a database installed before kept the wording an earlier
release shipped (for example «backup» where the module now says «copias»).
The Spanish of the fields listed in ``RELOAD`` is read again from the
module's ``es.po`` and overwrites the stored one, for every installed Spanish,
limited to those fields of those records. The records and fields the owner
may have edited are not listed, and neither are the ones nobody sees.

Idempotent, and safe where a record is missing.
"""
import logging

from odoo import SUPERUSER_ID, api
from odoo.tools.translate import TranslationImporter, get_po_paths

_logger = logging.getLogger(__name__)

_MODULE = "incubacloud"

#: The ``ir.model.data`` names to reload, by model and by translated field.
RELOAD = {
    "cloud.job.type": {
        "name": (
            "host_hardening",
        ),
    },
    "ir.model.fields": {
        "field_description": (
            "field_cloud_instance__backup_backend_id",
            "field_cloud_instance__effective_backup_backend",
            "field_cloud_project__backup_backend_id",
            "field_cloud_settings__copier_template_ref",
        ),
        "help": (
            "field_cloud_instance__custom_backup_dst",
            "field_cloud_instance__stack_template_ref",
            "field_cloud_settings__copier_template_url",
        ),
    },
    "ir.model.fields.selection": {
        "name": (
            "selection__cloud_host__type__self_hosted",
        ),
    },
    "mail.template": {
        "body_html": (
            "mail_template_backup_usage_alert",
        ),
        "subject": (
            "mail_template_backup_usage_alert",
        ),
    },
    "res.groups": {
        "name": (
            "group_cloud_project_manager",
        ),
    },
}


def _wanted(model, field, translations):
    """Keep, of one field's translations by xmlid, those listed in ``RELOAD``.

    :param str model: the model name
    :param str field: the translated field
    :param dict translations: the loaded translations by xmlid
    :return: the translations of the listed records only
    :rtype: dict
    """
    names = RELOAD.get(model, {}).get(field, ())
    return {
        xmlid: value
        for xmlid, value in translations.items()
        if xmlid.split(".", 1)[1] in names
    }


def migrate(cr, version):
    """Reload the Spanish of the listed fields from ``es.po``.

    :param cr: the database cursor.
    :param str version: the version installed before this one.
    """
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    langs = env["res.lang"].search([
        ("active", "=", True), ("code", "=like", "es%"),
    ]).mapped("code")
    xmlids = {
        f"{_MODULE}.{name}"
        for fields_ in RELOAD.values()
        for names in fields_.values()
        for name in names
    }
    importer = TranslationImporter(cr, verbose=False)
    for lang in langs:
        for po_path in get_po_paths(_MODULE, lang):
            importer.load_file(po_path, lang, xmlids=xmlids)
    importer.model_translations = {
        model: {
            field: _wanted(model, field, translations)
            for field, translations in fields_.items()
        }
        for model, fields_ in importer.model_translations.items()
    }
    importer.model_terms_translations = {
        model: {
            field: _wanted(model, field, translations)
            for field, translations in fields_.items()
        }
        for model, fields_ in importer.model_terms_translations.items()
    }
    importer.save(force_overwrite=True)
    env.invalidate_all()
    _logger.info(
        "[incubacloud] Spanish of %d fields reloaded for %s",
        sum(len(names) for f in RELOAD.values() for names in f.values()),
        ", ".join(langs) or "no Spanish",
    )
