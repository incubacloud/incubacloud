"""A destination's new keys reach the servers without a rebuild.

A managed destination's keys are revoked when its owner does not pay and
minted again when it does; ``backup.env`` was only written by a deploy or
a rebuild, so the backups kept failing with the revoked keys, and so did
the purge of a delete (1-dec-2026). ``apply_backup_credentials`` writes
the files alone and recreates their running readers; the destination
queues it for its instances, and a delete whose purge the storage refused
the keys for queues it before being asked again.
"""
import asyncio
import shlex
from unittest.mock import patch

from odoo.tests.common import TransactionCase

from ..models.abstract_executor import COMPOSE_OP_EXIT_UNAPPLIED, JobRefused
from ..models.apply_backup_credentials_executor import (
    APPLY_LABEL,
    ApplyBackupCredentialsExecutor,
)
from ..models.delete_instance_executor import PURGE_LABEL, DeleteInstanceExecutor
from .test_job_queue import _QueueCase


class _CredentialsCase(TransactionCase):

    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.backup_backend_id", "0",
        )
        self.host = self.env["cloud.host"].create({
            "name": "keys-host", "ip_address": "192.0.2.141", "user": "ubuntu",
            "wildcard_domain": "keys141.example.com",
        })
        self.backend = self.env["cloud.backup.backend"].create({
            "name": "keys-r2", "backend_type": "s3", "s3_bucket": "keys-bucket",
            "s3_endpoint_url": "https://r2.example.net",
            "s3_access_key_id": "AKOLD", "s3_secret_access_key": "sk-old",
        })
        self.instance = self._instance("keysinst")

    def _instance(self, name, backend=None, state="deployed", host=None):
        """Create a production, in a project of its own, backing up to *backend*.

        :param str name: the instance's name
        :param backend: its ``cloud.backup.backend``, this case's by default
        :param str state: its lifecycle state
        :param host: its ``cloud.host``, this case's by default; an empty
            recordset for none
        :rtype: cloud.instance
        """
        project = self.env["cloud.project"].create({
            "name": f"Keys {name}", "remote_folder": name,
        })
        return self.env["cloud.instance"].create({
            "name": name, "project_id": project.id,
            "environment": "production",
            "host_id": (self.host if host is None else host).id,
            "backup_backend_id": (backend or self.backend).id,
            "state": state,
        })

    def _job(self, code, instance=None):
        """Create a ``cloud.job`` of *code* on *instance*.

        :rtype: cloud.job
        """
        job_type = self.env["cloud.job.type"].search([("code", "=", code)], limit=1)
        return self.env["cloud.job"].create({
            "name": f"keys {code}", "host_id": self.host.id,
            "instance_id": (instance or self.instance).id,
            "job_type_id": job_type.id,
        })

    def _executor(self, cls=ApplyBackupCredentialsExecutor, code="apply_backup_credentials"):
        """Return *cls* on a new job of *code*, its log kept in memory.

        :rtype: AbstractSSHExecutor
        """
        ex = object.__new__(cls)
        ex.job = self._job(code)
        ex.env = ex.job.env
        ex._log_buffer = []
        ex._scripts_requested = False
        ex._scripts_uploaded = False
        ex._script_overlay_cache = None
        return ex

    def _sftp(self):
        """Create an SFTP destination.

        :rtype: cloud.backup.backend
        """
        return self.env["cloud.backup.backend"].create({
            "name": "keys-sftp", "backend_type": "sftp",
            "sftp_host": "backup.example.com", "sftp_user": "u1",
            "sftp_path": "backups",
        })

    def _new_keys(self):
        """Give the destination the keys issued again."""
        self.backend.write({
            "s3_access_key_id": "AKNEW", "s3_secret_access_key": "sk-new",
        })
        self.instance.invalidate_recordset(["config_dirty"])


class TestApplyBackupCredentialsSteps(_CredentialsCase):

    def test_one_step_writes_the_files_and_recreates_the_backup_service(self):
        ex = self._executor()
        commands = ex.get_commands()
        self.assertEqual([c[0] for c in commands], [APPLY_LABEL])
        argv = shlex.split(commands[0][1])
        self.assertTrue(argv[1].endswith("/backup_env_apply.sh"))
        staged = ex._private_queue
        self.assertEqual(len(staged), 1)
        (path, content), = staged.items()
        self.assertEqual(argv[2:], [
            ex._inst_dir(self.instance), path, ".docker/backup.env", "--", "backup",
        ])
        self.assertIn("AWS_ACCESS_KEY_ID=AKOLD\n", content)
        self.assertIn("AWS_SECRET_ACCESS_KEY=sk-old\n", content)
        self.assertIn(
            f"PASSPHRASE={self.instance.sudo().backup_passphrase}\n", content,
        )
        # The keys never travel in the command.
        self.assertNotIn("sk-old", commands[0][1])

    def test_the_file_is_the_one_a_build_writes(self):
        self._new_keys()
        ex = self._executor()
        ex.get_commands()
        (content,) = ex._private_queue.values()
        self.assertEqual(content, self.instance._backup_env_content())
        self.assertIn("AWS_ACCESS_KEY_ID=AKNEW\n", content)

    def test_an_sftp_destination_is_refused(self):
        self.instance.backup_backend_id = self._sftp()
        with self.assertRaisesRegex(JobRefused, "SFTP destination"):
            self._executor().get_commands()

    def test_a_server_backing_up_elsewhere_is_refused(self):
        vals = self.instance._applied_config_vals()
        vals["applied_config_snapshot"]["answers"]["backup_dst"] = (
            "boto3+s3://keys-bucket/elsewhere/keysinst"
        )
        self.instance.write(vals)
        with self.assertRaisesRegex(JobRefused, "another destination"):
            self._executor().get_commands()

    def test_an_instance_without_backups_is_refused(self):
        self.instance.backup_backend_id = False
        with self.assertRaisesRegex(JobRefused, "no backup credentials"):
            self._executor().get_commands()

    def test_a_rebuild_left_unapplied_fails_with_its_reason(self):
        errors = self._executor().parse_results({
            APPLY_LABEL: {"stdout": "", "exit_status": COMPOSE_OP_EXIT_UNAPPLIED},
        })
        self.assertEqual(len(errors), 1)
        self.assertIn("Rebuild the instance", errors[0])

    def test_a_clean_run_has_no_error_and_another_exit_fails(self):
        ex = self._executor()
        self.assertEqual(
            ex.parse_results({APPLY_LABEL: {"stdout": "", "exit_status": 0}}), [],
        )
        self.assertTrue(
            ex.parse_results({APPLY_LABEL: {"stdout": "", "exit_status": 1}}),
        )

    def test_a_failure_leaves_the_instance_status_alone(self):
        self.instance.status = "ok"
        ex = self._executor()
        asyncio.run(ex.on_failure({}, ["boom"]))
        self.assertEqual(self.instance.status, "ok")

    def test_it_passes_a_queue_held_by_a_failed_delete(self):
        Job = self.env["cloud.job"]
        held_by = self._job("delete_instance")
        apply = self._job("apply_backup_credentials")
        self.assertTrue(Job._passes_hold(apply, held_by))

    def test_it_passes_beside_a_failed_build_when_a_delete_failed_too(self):
        """The keys of a failed delete do not wait for a failed build."""
        Job = self.env["cloud.job"]
        apply = self._job("apply_backup_credentials")
        deploy = self._job("deploy_instance")
        self.assertTrue(
            Job._passes_hold(apply, deploy | self._job("delete_instance")),
        )

    def test_it_waits_behind_a_failure_that_is_not_a_delete(self):
        """A failed build alone holds it."""
        Job = self.env["cloud.job"]
        apply = self._job("apply_backup_credentials")
        deploy = self._job("deploy_instance")
        self.assertFalse(Job._passes_hold(apply, deploy))

    def test_a_lost_connection_is_tried_again(self):
        """A restored server is taken up before its SSH answers."""
        ex = self._executor()
        self.assertTrue(ex._will_be_retried(ConnectionRefusedError(111, "refused")))
        self.assertTrue(ex._will_be_retried(TimeoutError()))
        self.assertFalse(ex._will_be_retried(ValueError("not a connection")))


class TestApplyBackupCredentialsStamp(_CredentialsCase):

    def setUp(self):
        super().setUp()
        self.instance.write(self.instance._applied_config_vals())
        self.instance.invalidate_recordset(["config_dirty"])

    def test_new_keys_read_as_changes_not_deployed_until_applied(self):
        self.assertFalse(self.instance.config_dirty)
        self._new_keys()
        self.assertTrue(self.instance.config_dirty)
        ex = self._executor()
        ex.get_commands()
        asyncio.run(ex.on_success({}))
        self.instance.invalidate_recordset(["config_dirty"])
        self.assertFalse(self.instance.config_dirty)
        kept = self.instance.applied_config_snapshot["answers"]
        self.assertEqual(
            kept["backup_aws_access_key_id"],
            self.instance._conceal_answers(
                {"backup_aws_access_key_id": "AKNEW"},
            )["backup_aws_access_key_id"],
        )
        self.assertNotIn("AKNEW", str(kept))

    def test_the_keys_written_are_the_keys_recorded(self):
        """Keys changed again while the job ran stay to apply."""
        self._new_keys()
        ex = self._executor()
        ex.get_commands()
        self.backend.s3_access_key_id = "AKNEWER"
        asyncio.run(ex.on_success({}))
        self.instance.invalidate_recordset(["config_dirty"])
        self.assertTrue(self.instance.config_dirty)
        self.assertEqual(
            self.instance._config_drift_diff(),
            ["answers.backup_aws_access_key_id"],
        )

    def test_another_change_stays_to_deploy(self):
        self._new_keys()
        self.instance.odoo_conf = "workers = 3"
        self.assertTrue(self.instance._stamp_applied_backup_secrets())
        self.instance.invalidate_recordset(["config_dirty"])
        self.assertTrue(self.instance.config_dirty)
        self.assertEqual(self.instance._config_drift_diff(), ["extras.odoo_conf"])

    def test_an_instance_without_a_snapshot_keeps_its_notice(self):
        self.instance.write({
            "applied_config_snapshot": False, "applied_config_hash": "old",
        })
        self.assertFalse(self.instance._stamp_applied_backup_secrets())
        self.assertEqual(self.instance.applied_config_hash, "old")


class TestBackendAppliesCredentialsToInstances(_CredentialsCase):

    def _queued(self, instances=None, fail_for=None, backend=None, **kw):
        """Run ``_apply_credentials_to_instances`` with ``enqueue`` patched.

        :param instances: what to pass it, None for its own search
        :param fail_for: an instance whose ``enqueue`` raises
        :param backend: the destination asked, this case's by default
        :param kw: the method's other arguments (``skip_applied``)
        :return: ``(failed, [instance ids queued])``
        """
        queued = []

        def enqueue(_self, host_id, instance_id, code, **_kw):
            """Refuse *fail_for*'s job; note the others."""
            self.assertEqual(code, "apply_backup_credentials")
            if fail_for and instance_id == fail_for.id:
                raise RuntimeError("queue full")
            queued.append(instance_id)
            return 1

        with patch.object(
            type(self.env["cloud.job"]), "enqueue", autospec=True,
            side_effect=enqueue,
        ):
            failed = (backend or self.backend)._apply_credentials_to_instances(
                instances, **kw,
            )
        return failed, queued

    def test_every_deployed_instance_backing_up_here_gets_the_job(self):
        other_backend = self.env["cloud.backup.backend"].create({
            "name": "keys-other", "backend_type": "s3", "s3_bucket": "other",
            "s3_access_key_id": "AKO", "s3_secret_access_key": "sk-o",
        })
        second = self._instance("keysinst2")
        self._instance("keysother", backend=other_backend)
        self._instance("keysdraft", state="draft")
        self._instance("keysnohost", host=self.env["cloud.host"])
        failed, queued = self._queued()
        self.assertFalse(failed)
        self.assertEqual(sorted(queued), sorted([self.instance.id, second.id]))

    def test_only_the_instances_given(self):
        self._instance("keysinst2")
        failed, queued = self._queued(self.instance)
        self.assertFalse(failed)
        self.assertEqual(queued, [self.instance.id])

    def test_a_queue_that_refuses_one_leaves_the_others_theirs(self):
        second = self._instance("keysinst2")
        failed, queued = self._queued(self.instance | second, fail_for=self.instance)
        self.assertEqual(failed, self.instance)
        self.assertEqual(queued, [second.id])

    def test_an_sftp_destination_queues_nothing(self):
        sftp = self._sftp()
        self._instance("keyssftp", backend=sftp)
        failed, queued = self._queued(backend=sftp)
        self.assertFalse(failed)
        self.assertEqual(queued, [])

    def test_files_that_cannot_be_read_fail_that_instance_alone(self):
        """A key that does not decrypt (``ValueError``) on one instance."""
        second = self._instance("keysinst2")
        Instance = type(self.env["cloud.instance"])
        services = Instance._backup_credential_services

        def broken_for_first(inst):
            """Raise for this case's instance, answer for the others."""
            if inst == self.instance:
                raise ValueError("cannot decrypt")
            return services(inst)

        with patch.object(
            Instance, "_backup_credential_services", autospec=True,
            side_effect=broken_for_first,
        ):
            failed, queued = self._queued(self.instance | second)
        self.assertEqual(failed, self.instance)
        self.assertEqual(queued, [second.id])

    def test_asked_again_an_instance_holding_the_keys_is_left_out(self):
        second = self._instance("keysinst2")
        self._new_keys()
        self.instance.write(self.instance._applied_config_vals())
        second.write(second._applied_config_vals())
        self.backend.s3_access_key_id = "AKNEWER"
        self.instance._stamp_applied_backup_secrets()
        failed, queued = self._queued(self.instance | second, skip_applied=True)
        self.assertFalse(failed)
        self.assertEqual(queued, [second.id])

    def test_without_skipping_every_instance_gets_the_job(self):
        """A server restored from its snapshot: what was recorded is not
        what its files hold."""
        self.instance.write(self.instance._applied_config_vals())
        self.assertTrue(self.instance._backup_keys_applied())
        failed, queued = self._queued(self.instance)
        self.assertFalse(failed)
        self.assertEqual(queued, [self.instance.id])

    def test_an_instance_without_a_snapshot_reads_as_not_applied(self):
        self.instance.applied_config_snapshot = False
        self.assertFalse(self.instance._backup_keys_applied())
        failed, queued = self._queued(self.instance, skip_applied=True)
        self.assertEqual(queued, [self.instance.id])


class TestDeleteResendsCredentialsOnUnauthorized(_CredentialsCase):

    def setUp(self):
        # The alert of the failure is written on a cursor of its own.
        self.registry_enter_test_mode()
        super().setUp()

    def _fail(self, exit_status):
        """Fail a delete whose purge exited *exit_status*; return enqueue's calls.

        The delete's log is kept in ``self.log``.

        :rtype: list
        """
        ex = self._executor(DeleteInstanceExecutor, "delete_instance")
        Job = type(self.env["cloud.job"])
        with patch.object(Job, "enqueue", autospec=True, return_value=1) as call:
            asyncio.run(ex.on_failure(
                {PURGE_LABEL: {"stdout": "", "exit_status": exit_status}},
                ["'Purge backups' exited"],
            ))
        self.log = "\n".join(str(entry) for entry in ex._log_buffer)
        return call.call_args_list

    def test_a_refused_key_sends_the_panel_s_first(self):
        (call,) = self._fail(21)
        self.assertEqual(
            call.args[1:4],
            (self.host.id, self.instance.id, "apply_backup_credentials"),
        )
        self.assertTrue(call.kwargs.get("bypass_running_check"))

    def test_another_purge_failure_sends_nothing(self):
        self.assertEqual(self._fail(22), [])

    def test_an_sftp_destination_sends_nothing(self):
        self.instance.backup_backend_id = self._sftp()
        self.assertEqual(self._fail(21), [])

    def test_keys_the_server_lacks_ask_to_delete_again(self):
        self._new_keys()
        self.assertTrue(self._fail(21))
        self.assertIn("Delete the instance again", self.log)

    def test_the_panel_s_own_keys_refused_ask_for_the_payment_not_a_loop(self):
        """The non-payment still runs: deleting again fails the same way."""
        self.instance.write(self.instance._applied_config_vals())
        self.assertTrue(self._fail(21))
        self.assertNotIn("Delete the instance again", self.log)
        self.assertIn("settle any pending payment", self.log)
        self.assertIn("delete again once the keys job finishes", self.log)

    def _told(self, **hook):
        """Fail a delete whose purge the storage refused the keys for.

        :param hook: ``side_effect`` for the managing module's hook
        :return: the hook's calls, and enqueue's
        :rtype: tuple
        """
        Backend = type(self.env["cloud.backup.backend"])
        with patch.object(
            Backend, "_on_managed_keys_refused", autospec=True, **hook,
        ) as told:
            queued = self._fail(21)
        return told.call_args_list, queued

    def test_a_managed_destination_s_module_is_told(self):
        """It may hold keys issued again the panel has not collected, and
        collects them now rather than at its next run (review of the walk
        41 fixes, 5-dec-2026)."""
        self.backend.sudo().write({"managed_reservation_id": "41"})
        told, queued = self._told()
        self.assertEqual([c.args[0] for c in told], [self.backend])
        self.assertTrue(queued)

    def test_a_destination_of_its_own_tells_no_module(self):
        told, queued = self._told()
        self.assertEqual(told, [])
        self.assertTrue(queued)

    def test_a_module_that_fails_still_gets_the_keys_sent(self):
        self.backend.sudo().write({"managed_reservation_id": "41"})
        told, queued = self._told(side_effect=ValueError("no platform"))
        self.assertEqual(len(told), 1)
        self.assertTrue(queued)
        self.assertNotIn("not sent again", self.log)

    def test_no_other_purge_failure_tells_it(self):
        self.backend.sudo().write({"managed_reservation_id": "41"})
        Backend = type(self.env["cloud.backup.backend"])
        with patch.object(
            Backend, "_on_managed_keys_refused", autospec=True,
        ) as told:
            self._fail(22)
        told.assert_not_called()


class TestApplyPassesTheHoldOfAFailedDelete(_QueueCase):
    """Through the dispatcher: the keys go before the delete asked again."""

    def test_the_keys_go_first_and_the_delete_retry_waits(self):
        delete, _alert = self._failed_with_alert("delete_instance")
        retry = self._job("delete_instance", state="queued", retry_of_id=delete.id)
        apply = self._job("apply_backup_credentials", state="queued", queue_head=True)
        self.assertEqual(self.Job._dispatch_next(self.inst.id, None), apply)
        self.assertEqual(apply.state, "pending")
        self.assertEqual(retry.state, "queued")

    def test_a_failed_build_holds_it(self):
        self._failed_with_alert("deploy_instance")
        apply = self._job("apply_backup_credentials", state="queued", queue_head=True)
        self.assertFalse(self.Job._dispatch_next(self.inst.id, None))
        self.assertEqual(apply.state, "queued")

    def test_a_lost_connection_gets_the_retries_of_a_probe(self):
        apply = self._enqueue("apply_backup_credentials")
        self.assertEqual(
            apply.queue_job_id.max_retries,
            ApplyBackupCredentialsExecutor._connection_retry_attempts,
        )
