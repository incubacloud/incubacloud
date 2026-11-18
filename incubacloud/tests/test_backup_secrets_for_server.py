"""A backup destination's keys reach a server through one method.

``cloud.backup.backend._secrets_for_server`` is what the backup service's
``backup.env`` and copier answers, the SFTP key files and the purge of an
archived copy read their keys from. What a module refuses in
``_check_secrets_recipient`` refuses every one of them: the job fails before
anything reaches the host. Core itself refuses nothing. A production whose
backups are off loses the ``backup.env`` an earlier build left.
"""
from contextlib import contextmanager
from unittest.mock import patch

import asyncssh

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase

from odoo.addons.incubacloud.models import ssh_host_keys
from odoo.addons.incubacloud.models.cloud_backup_backend import (
    BackupServerSecrets,
)
from odoo.addons.incubacloud.models.deploy_instance_executor import (
    DeployInstanceExecutor,
)
from odoo.addons.incubacloud.models.rebuild_instance_executor import (
    RebuildInstanceExecutor,
)

from .test_purge_archived import _ArchivedPurgeBase


class _SecretsCase(TransactionCase):

    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.backup_backend_id", "0",
        )
        self.project = self.env["cloud.project"].create({
            "name": "Secrets", "remote_folder": "sec",
        })
        self.host = self.env["cloud.host"].create({
            "name": "secrets-host",
            "ip_address": "192.0.2.94",
            "user": "ubuntu",
            "wildcard_domain": "sec94.example.com",
        })
        self.backend = self.env["cloud.backup.backend"].create({
            "name": "secrets-s3",
            "backend_type": "s3",
            "s3_bucket": "sec-bucket",
            "s3_endpoint_url": "https://s3.example.net",
            "s3_access_key_id": "AKSEC",
            "s3_secret_access_key": "sk-sec",
            "passphrase": "pp-sec",
        })
        self.instance = self.env["cloud.instance"].create({
            "name": "secinst",
            "project_id": self.project.id,
            "environment": "production",
            "host_id": self.host.id,
            "backup_backend_id": self.backend.id,
        })
        self.Backend = type(self.backend)

    def _executor(self, cls=DeployInstanceExecutor, code="deploy_instance"):
        job_type = self.env["cloud.job.type"].search([("code", "=", code)], limit=1)
        job = self.env["cloud.job"].create({
            "name": f"secrets {code}",
            "host_id": self.host.id,
            "instance_id": self.instance.id,
            "job_type_id": job_type.id,
        })
        executor = cls(job, self.host)
        executor._host_cpus = 0
        return executor

    @contextmanager
    def _refused(self):
        """Have the recipient hook refuse every instance, as a module would.

        :return: the patched hook, for the calls it saw
        """
        with patch.object(
            self.Backend, "_check_secrets_recipient", autospec=True,
            side_effect=UserError("refused by the hook"),
        ) as hook:
            yield hook


class TestTheOneMethod(_SecretsCase):

    def test_it_gives_the_keys_the_passphrase_and_the_endpoint(self):
        keys = self.backend._secrets_for_server(self.instance)
        self.assertIsInstance(keys, BackupServerSecrets)
        self.assertEqual(keys.access_key_id, "AKSEC")
        self.assertEqual(keys.secret_access_key, "sk-sec")
        self.assertEqual(keys.endpoint_url, "https://s3.example.net")
        self.assertEqual(keys.passphrase, "pp-sec")
        self.assertEqual(keys.sftp_private_key, "")

    def test_no_destination_gives_nothing(self):
        keys = self.env["cloud.backup.backend"].browse()._secrets_for_server(
            self.instance,
        )
        self.assertEqual(set(keys), {""})

    def test_a_module_refuses_through_its_hook(self):
        with patch.object(
            self.Backend, "_check_secrets_recipient", autospec=True,
            side_effect=UserError("not yours"),
        ) as hook:
            with self.assertRaisesRegex(UserError, "not yours"):
                self.backend._secrets_for_server(self.instance)
        hook.assert_called_once_with(self.backend.sudo(), self.instance)

    def test_core_refuses_no_destination(self):
        """Core has no flag of its own: only a module's hook refuses."""
        self.assertNotIn("never_sent_to_servers", self.Backend._fields)
        other = self.env["cloud.instance"].create({
            "name": "secother",
            "project_id": self.project.id,
            "environment": "staging",
            "host_id": self.host.id,
        })
        self.assertEqual(
            self.backend._secrets_for_server(other).passphrase, "pp-sec",
        )


class TestEveryPathAsksIt(_SecretsCase):

    def test_backup_env_is_refused(self):
        self.assertIn("AWS_SECRET_ACCESS_KEY=sk-sec", self._executor()._backup_env_content())
        with self._refused(), self.assertRaisesRegex(UserError, "refused by the hook"):
            self._executor()._backup_env_content()

    def test_copier_answers_are_refused(self):
        answers = self.instance._render_copier_answers()
        self.assertEqual(answers["backup_aws_secret_access_key"], "sk-sec")
        self.assertEqual(answers["backup_passphrase"], "pp-sec")
        self.instance.invalidate_recordset()
        with self._refused(), self.assertRaisesRegex(UserError, "refused by the hook"):
            self.instance._render_copier_answers()

    def test_the_hook_sees_every_build_path(self):
        with patch.object(
            self.Backend, "_check_secrets_recipient", autospec=True,
        ) as hook:
            self._executor()._backup_env_content()
            self.instance._render_copier_answers()
        self.assertEqual(
            [c.args[1] for c in hook.call_args_list], [self.instance] * 2,
        )

    def test_a_drift_check_that_cannot_render_is_not_dirty(self):
        """The refusal reaches no page: the drift pill reads it as untracked."""
        self.instance.applied_config_hash = "x" * 64
        self.instance.invalidate_recordset()
        with self._refused():
            self.assertFalse(self.instance.config_dirty)


class TestSftpKeyFiles(_SecretsCase):

    def setUp(self):
        super().setUp()
        self.sftp = self.env["cloud.backup.backend"].create({
            "name": "secrets-sftp",
            "backend_type": "sftp",
            "sftp_host": "backup.example.com",
            "sftp_port": 23,
            "sftp_user": "u1",
            "sftp_path": "backups",
        })
        server_key = asyncssh.generate_private_key("ssh-ed25519")
        self.sftp.sudo().write({
            "sftp_known_hosts": ssh_host_keys.known_hosts_line(
                "backup.example.com", 23, server_key,
            ),
        })
        self.instance.backup_backend_id = self.sftp

    def test_the_key_files_are_refused(self):
        self.assertTrue(self.instance._backup_sftp_files())
        with self._refused(), self.assertRaisesRegex(UserError, "refused by the hook"):
            self.instance._backup_sftp_files()


class TestArchivedPurgeAsksIt(_ArchivedPurgeBase):

    def test_the_purge_environment_is_refused(self):
        job = self.env["cloud.job"].browse(
            self._archive().delete_archived()[0],
        )
        with patch.object(
            type(self.backend), "_check_secrets_recipient", autospec=True,
            side_effect=UserError("refused by the hook"),
        ), self.assertRaisesRegex(UserError, "refused by the hook"):
            self._executor(job)._env_content()


class TestNoKeysLeftWithoutBackups(_SecretsCase):

    def _step(self, cls=DeployInstanceExecutor, code="deploy_instance"):
        return self._executor(cls, code)._write_backup_env_step("/srv/i")

    def test_with_backups_the_staged_file_is_moved(self):
        label, command = self._step()
        self.assertEqual(label, "Write backup.env")
        self.assertIn('mv "$f" /srv/i/.docker/backup.env', command)

    def test_a_production_without_backups_loses_the_file(self):
        self.instance.backup_backend_id = False
        for cls, code in (
            (DeployInstanceExecutor, "deploy_instance"),
            (RebuildInstanceExecutor, "rebuild_instance"),
        ):
            with self.subTest(code):
                self.assertEqual(
                    self._step(cls, code),
                    ("Write backup.env", "rm -f /srv/i/.docker/backup.env"),
                )

    def test_another_environment_keeps_it(self):
        """Its compose may still name the file: only production strips it."""
        self.instance.write({"backup_backend_id": False, "environment": "staging"})
        self.assertNotIn("rm -f", self._step()[1])

    def test_the_build_steps_carry_it(self):
        self.instance.backup_backend_id = False
        for cls, code in (
            (DeployInstanceExecutor, "deploy_instance"),
            (RebuildInstanceExecutor, "rebuild_instance"),
        ):
            with self.subTest(code):
                steps = {
                    step[0]: step[1] for step in self._executor(cls, code).get_commands()
                }
                self.assertIn("rm -f", steps["Write backup.env"])
