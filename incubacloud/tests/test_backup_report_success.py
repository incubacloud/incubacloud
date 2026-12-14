"""A backup destination mails the copies that fail, not those that succeed.

The backup container mails a report after each job when its compose
answers say so (``backup_smtp_report_success``), and after a failed one
always. A report per successful copy, every day and per instance, buried
the failures it sat next to (14-dec-2026, the panels' destinations): a new
destination asks for the failures alone, and the operator who wants the
rest switches it on.
"""
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestBackupReportSuccessDefault(TransactionCase):
    """A destination reports successful copies only when asked to."""

    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.backup_backend_id", "0",
        )
        self.host = self.env["cloud.host"].create({
            "name": "rs-host", "ip_address": "192.0.2.147", "user": "ubuntu",
            "wildcard_domain": "rs147.example.com",
        })

    def _backend(self, **vals):
        """Create an S3 destination as the panel's form or a module would.

        :param vals: fields over the minimal ones
        :rtype: cloud.backup.backend
        """
        return self.env["cloud.backup.backend"].create({
            "name": "rs-s3", "backend_type": "s3", "s3_bucket": "rs-bucket",
            "s3_endpoint_url": "https://s3.example.net",
            "s3_access_key_id": "AKRS", "s3_secret_access_key": "sk-rs",
        } | vals)

    def _answers(self, backend):
        """The compose answers of a production that backs up to *backend*.

        :param backend: its ``cloud.backup.backend``
        :rtype: dict
        """
        project = self.env["cloud.project"].create({
            "name": "RS project", "remote_folder": "rs-project",
        })
        inst = self.env["cloud.instance"].create({
            "name": "rs-prod", "project_id": project.id,
            "environment": "production", "host_id": self.host.id,
            "backup_backend_id": backend.id,
        })
        return inst._render_copier_answers()

    def test_a_new_destination_mails_only_the_failed_copies(self):
        backend = self._backend()
        self.assertFalse(backend.smtp_report_success)
        answers = self._answers(backend)
        self.assertTrue(answers["backup_dst"])
        self.assertIs(answers["backup_smtp_report_success"], False)

    def test_a_destination_that_asks_mails_the_successful_ones_too(self):
        backend = self._backend(smtp_report_success=True)
        self.assertIs(self._answers(backend)["backup_smtp_report_success"], True)
