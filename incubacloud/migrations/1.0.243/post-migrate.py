"""Post-migrate for 1.0.243 — each instance encrypts its backups with its own passphrase.

The duplicity passphrase was a field of the backup destination
(``cloud.backup.backend.passphrase``): every instance that backed up to a
destination encrypted with the same one, so whoever read one instance's
``backup.env`` could read the copies of the others. It is now the
instance's (``cloud.instance.backup_passphrase``,
``planes-mejoras/plan-frase-copia-por-instancia.md`` §2.2).

Every instance, archived ones included, gets the passphrase of the
destination it resolves to (its own, its project's, the global one): its
chain goes on as it was, its ``backup.env`` and the configuration snapshot
of its last build do not change, and nothing needs a rebuild. The value is
copied as stored, encrypted with the same key. An instance that resolves
to none, or to one without a passphrase, gets a new one. A module that
resolves otherwise corrects its own instances after this.

The destination's column stays one version, as the fallback of this
seeding; nothing reads it any more.

Idempotent: an instance that has a passphrase keeps it.
"""
import logging

from odoo import SUPERUSER_ID, api

from odoo.addons.incubacloud.models.password_utils import (
    encrypt_value,
    generate_password,
)

_logger = logging.getLogger(__name__)

#: The parameter that names the global destination.
_GLOBAL_PARAM = "incubacloud.backup_backend_id"


def seed_backup_passphrases(cr):
    """Give every instance without a backup passphrase its destination's, or a new one.

    :param cr: database cursor
    :return: ``(copied, generated)``, the number of instances given each
    :rtype: tuple
    """
    cr.execute("SELECT value FROM ir_config_parameter WHERE key = %s", (_GLOBAL_PARAM,))
    row = cr.fetchone()
    try:
        global_id = int(row[0]) if row and row[0] else None
    except ValueError:
        global_id = None
    cr.execute(
        """
        UPDATE cloud_instance i
           SET backup_passphrase = b.passphrase
          FROM cloud_instance src
          LEFT JOIN cloud_project p ON p.id = src.project_id
          JOIN cloud_backup_backend b
            ON b.id = COALESCE(src.backup_backend_id, p.backup_backend_id, %s)
         WHERE i.id = src.id
           AND COALESCE(i.backup_passphrase, '') = ''
           AND COALESCE(b.passphrase, '') <> ''
        """,
        (global_id,),
    )
    copied = cr.rowcount
    cr.execute(
        "SELECT id FROM cloud_instance WHERE COALESCE(backup_passphrase, '') = ''"
        " ORDER BY id"
    )
    ids = [inst_id for (inst_id,) in cr.fetchall()]
    if ids:
        env = api.Environment(cr, SUPERUSER_ID, {})
        for inst_id in ids:
            cr.execute(
                "UPDATE cloud_instance SET backup_passphrase = %s WHERE id = %s",
                (encrypt_value(generate_password(), env), inst_id),
            )
    return copied, len(ids)


def migrate(cr, version):
    """Seed each instance's backup passphrase.

    :param cr: database cursor
    :param version: module version being upgraded from
    """
    if not version:
        return
    copied, generated = seed_backup_passphrases(cr)
    _logger.info(
        "1.0.243: backup passphrase of its destination given to %s instance(s), "
        "a new one to %s",
        copied, generated,
    )
