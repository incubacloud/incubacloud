"""Deploy refuses a production whose backup destination is being retired.

A destination in retention (``archived_until``) still holds the copies
already made, and listing, downloading and restoring them go on; it takes
no new backups. It stays the default until it is purged, so a production
deployed with it ran without a backup that works, the panel saying it had
a destination. ``deploy`` refuses it before anything is queued;
``_check_backup_backend``, which every other operation reads, does not
change.
"""
from odoo import fields
from odoo.exceptions import UserError

from .test_job_queue import _QueueCase


class TestDeployBackupDestination(_QueueCase):
    """A production on a destination in retention is not deployed."""

    def setUp(self):
        super().setUp()
        self.backend = self.env["cloud.backup.backend"].create({
            "name": "retired-backend", "backend_type": "s3",
            "s3_bucket": "retired-bucket", "s3_path": "backups",
            "s3_access_key_id": "AKIARETIRED", "s3_secret_access_key": "shh",
        })
        self.production = self.env["cloud.instance"].create({
            "name": "retired-prod",
            "project_id": self.project.id,
            "host_id": self.host.id,
            "environment": "production",
            "state": "draft",
            "backup_backend_id": self.backend.id,
        })
        self.backend.sudo().archived_until = fields.Datetime.add(
            fields.Datetime.now(), days=30,
        )

    def _deploys(self):
        """The deploy jobs of the production."""
        return self.Job.search([
            ("instance_id", "=", self.production.id),
            ("job_type_id.code", "=", "deploy_instance"),
        ])

    def test_deploy_refuses_a_destination_in_retention(self):
        with self.assertRaisesRegex(UserError, "is being retired"):
            self.production.deploy()
        self.assertFalse(self._deploys())
        self.assertEqual(self.production.state, "draft")

    def test_the_project_s_destination_in_retention_is_refused_too(self):
        self.production.backup_backend_id = False
        self.project.backup_backend_id = self.backend
        with self.assertRaisesRegex(UserError, "is being retired"):
            self.production.deploy()
        self.assertFalse(self._deploys())

    def test_a_retired_destination_still_lists_downloads_and_restores(self):
        self.production._check_backup_backend()
        job = self.Job.browse(self.production.download_backup({"time": "latest"}))
        self.assertEqual(job.job_type_id.code, "backup_download")
