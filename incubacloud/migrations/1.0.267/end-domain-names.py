"""End-migrate for 1.0.267 — the stored domains are normalised.

Until 1.0.266 a domain, and where it redirects, was kept as typed. From
this version both are kept in lowercase and without spaces around, and a
name in use is refused in any spelling. What is stored is normalised here
(``cloud.instance.domain._normalize_stored_names``). Two instances that
end with one name both keep it, and an alert names them: the update
deletes nothing and does not stop.

An instance whose domain changes shows «Changes not deployed» until its
next rebuild, which writes the name as it is kept now.

``end`` and not ``post``: an alert is raised with every module loaded, as
the layers have their say on it. Idempotent:
``env["cloud.instance.domain"]._normalize_stored_names()`` can be run again
by hand, from an Odoo shell, followed by ``env.cr.commit()``.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Normalise the stored domains.

    :param cr: database cursor
    :param str version: the version being updated from; empty on a fresh install
    """
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    changed = env["cloud.instance.domain"]._normalize_stored_names()
    _logger.info("1.0.267: %s stored domain(s) normalised", len(changed))
