"""Post-migrate for 1.0.269 — the address of a user's webhook, encrypted.

``res.users.cloud_webhook_url`` is an ``EncryptedChar`` from this version;
the addresses stored before are rewritten here. Idempotent.
"""
import logging

from odoo.addons.incubacloud.models.password_utils import encrypt_stored_column

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Encrypt the stored addresses.

    :param cr: database cursor
    :param version: module version being upgraded from
    """
    if not version:
        return
    encrypted = encrypt_stored_column(cr, "res_users", "cloud_webhook_url")
    if encrypted:
        _logger.info("incubacloud 1.0.269: %d webhook addresses encrypted", encrypted)
