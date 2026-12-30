"""A job's file read by ``/web/content`` and ``/web/image`` (9-dec-2026).

Odoo serves an attachment to whoever may read it: for one of a
``cloud.job``, to whoever reads the job, with the rule that hides a job's
files below Developer. That follows the project and the role as they are
now, but not the job: the file of a download whose job failed after it
was stored, or that is no longer finished, was still served. The file of
a job that hands out a backup or an export now passes the same check as
the agents' link (``backup_delivery.authorized_backup_file``) before it
leaves the panel by these routes.
"""
from odoo import models
from odoo.exceptions import MissingError

from .backup_delivery import (
    JOB_FILE_JOBS,
    BackupFileRefused,
    authorized_backup_file,
    served_generation,
)


class IrBinary(models.AbstractModel):
    """The streaming helper of ``/web/content``, for a job's files."""

    _inherit = "ir.binary"

    def _find_record(
        self, xmlid=None, res_model="ir.attachment", res_id=None,
        access_token=None, field=None,
    ):
        """Find the record as Odoo does; a job's file passes the panel's check.

        An attachment of a ``cloud.job`` of :data:`JOB_FILE_JOBS` is
        handed out only when ``authorized_backup_file`` accepts it for
        the user who asks, an access token included; otherwise the route
        answers as for a record that does not exist. A backup the
        instance's server serves whose time is over is let through: Odoo
        redirects to its route (``controllers/backup_file``), which says
        it expired (410) rather than 404. Code that runs as the superuser
        is not checked.

        :return: the record, as Odoo's ``_find_record`` returns it
        :raise MissingError: when the panel's check refuses the file
        """
        record = super()._find_record(
            xmlid=xmlid, res_model=res_model, res_id=res_id,
            access_token=access_token, field=field,
        )
        if (
            self.env.su
            or record._name != "ir.attachment"
            or not self._ic_is_job_file(record.id)
        ):
            return record
        attachment = record.sudo()
        job = self.env["cloud.job"].sudo().browse(attachment.res_id)
        try:
            authorized_backup_file(
                self.env, job.id, attachment_id=attachment.id,
                job_types=JOB_FILE_JOBS,
            )
        except BackupFileRefused as refused:
            if refused.status == 410 and served_generation(job, attachment):
                return record
            raise MissingError(self.env._("This file does not exist.")) from None
        return record

    def _ic_is_job_file(self, attachment_id):
        """Return whether an attachment is of a job of :data:`JOB_FILE_JOBS`.

        Asked to the database with one count.

        :param int attachment_id: the attachment
        :rtype: bool
        """
        jobs = self.env["cloud.job"].sudo()._search([
            ("job_type_id.code", "in", list(JOB_FILE_JOBS)),
        ])
        return bool(self.env["ir.attachment"].sudo().search_count([
            ("id", "=", attachment_id),
            ("res_model", "=", "cloud.job"),
            ("res_id", "in", jobs),
        ]))
