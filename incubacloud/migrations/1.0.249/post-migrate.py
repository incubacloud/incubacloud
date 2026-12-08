"""Post-migrate for 1.0.249 — each instance keeps its backup container's name.

Until 1.0.248 the template named the ``backup`` container after the
instance's first domain without a redirect (``backup.<domain>``, cut at 64
by ``deploy.sh cap-hostnames``), and duplicity records that name in every
copy: a new main domain renamed the container, and an SFTP chain refused
the next copy ("Backup source host has changed", job 300). From this
version the deploy's override sets ``cloud.instance.backup_hostname``,
which nothing changes once written.

Every instance that exists, archived ones included, is given the name the
template rendered for it at its last build (``_template_backup_hostname``,
from the answers of ``applied_config_snapshot``; from its domains now when
no snapshot keeps them): the name of its running container and of its
chain. A domain saved since and not rebuilt did not rename the container.
Any other would be a changed source again. An instance whose name is
already set is left as it is.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def freeze_backup_hostnames(cr):
    """Give each instance without one the backup host name of its last build.

    :param cr: database cursor
    :return: how many instances were given one
    :rtype: int
    """
    env = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
    instances = env["cloud.instance"].search([("backup_hostname", "=", False)])
    for inst in instances:
        cr.execute(
            "UPDATE cloud_instance SET backup_hostname = %s WHERE id = %s",
            (inst._template_backup_hostname(), inst.id),
        )
    env["cloud.instance"].invalidate_model(["backup_hostname"])
    return len(instances)


def migrate(cr, version):
    """Keep on each instance the backup host name the template renders for it.

    :param cr: database cursor
    :param version: module version being upgraded from
    """
    if not version:
        return
    count = freeze_backup_hostnames(cr)
    _logger.info("1.0.249: backup container name kept on %s instance(s)", count)
