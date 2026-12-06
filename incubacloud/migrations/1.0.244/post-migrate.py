"""Post-migrate for 1.0.244 — the protection of the installed modules is on.

``cloud.settings.protect_installed_modules`` shipped off in 1.0.243, which
only measured. A new default does not change a saved row, so every panel
that updates to this version gets it set to True here, whatever it held
(empty or False). A panel that turns it off afterwards keeps it off: the
migration runs once, on the update that crosses this version.

Idempotent: a row that is already True is not touched.
"""
import logging

_logger = logging.getLogger(__name__)


def enable_protection(cr):
    """Set ``protect_installed_modules`` to True on every settings row that is not.

    :param cr: database cursor
    :return: the number of rows changed
    :rtype: int
    """
    cr.execute(
        """
        UPDATE cloud_settings
           SET protect_installed_modules = TRUE
         WHERE protect_installed_modules IS DISTINCT FROM TRUE
        """
    )
    return cr.rowcount


def migrate(cr, version):
    """Turn the protection of the installed modules on in the existing panel.

    :param cr: database cursor
    :param str version: the version being updated from; empty on a fresh install
    """
    if not version:
        return
    changed = enable_protection(cr)
    _logger.info("1.0.244: protection of the installed modules on (%s row(s))", changed)
