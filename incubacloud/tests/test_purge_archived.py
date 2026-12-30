"""Deleting an archived instance must take its chain with it.

An archived instance is the only thing that still knows where its
objects are: the path is frozen on the record precisely because the
computed one stops being true once the project moves underneath it. So
an ``unlink`` would not merely leave the chain behind — it would leave
it unreachable, with no instance, no project and no path left to find it
by. That is the exact failure the whole archiving feature exists to
prevent, arriving through the back door.

What these pin is the order (objects first, record second, never the
other way round) and the refusals: nothing here is allowed to remove a
record while its copy still exists.
"""
import asyncio
from unittest.mock import MagicMock, patch

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase
from odoo.tools.misc import Callbacks

from odoo.addons.incubacloud.models.purge_archived_executor import (
    PURGE_ARCHIVED_ALERT_BY_EXIT,
    PURGE_ARCHIVED_LABEL,
    PurgeArchivedBackupsExecutor,
)


class _ArchivedPurgeBase(TransactionCase):

    #: The project's folder: set before its instance, whose directory is in
    #: it, is deployed.
    _remote_folder = False

    def setUp(self):
        self.registry_enter_test_mode()
        super().setUp()
        self.project = self.env["cloud.project"].create({
            "name": "pa-proj",
            **({"remote_folder": self._remote_folder} if self._remote_folder else {}),
        })
        self.host = self.env["cloud.host"].create({
            "name": "pa-host", "ip_address": "10.0.12.1", "port": 22,
            "user": "root", "login_type": "ssh_key",
            "wildcard_domain": "pa.example.com",
            "status": "compatible", "traefik_deployed": True,
        })
        self.backend = self.env["cloud.backup.backend"].create({
            "name": "pa-backend",
            "backend_type": "s3",
            "s3_bucket": "pa-bucket",
            "s3_path": "backups",
            "s3_access_key_id": "AKIAPA",
            "s3_secret_access_key": "shh",
            "s3_endpoint_url": "https://pa.example.net",
        })
        self.instance = self.env["cloud.instance"].create({
            "name": "pa-inst", "project_id": self.project.id,
            "environment": "production", "host_id": self.host.id,
            "state": "deployed",
            "backup_backend_id": self.backend.id,
        })

    def _archive(self):
        self.instance._finalize_removal(keep_in_panel=True)
        return self.instance

    def _executor(self, job):
        executor = object.__new__(PurgeArchivedBackupsExecutor)
        executor.job = job
        executor.env = job.env
        executor._log_buffer = []
        executor._scripts_requested = False
        executor._scripts_uploaded = False
        executor._script_overlay_cache = None
        return executor


class TestDeleteArchivedGuards(_ArchivedPurgeBase):

    def test_a_live_instance_is_refused(self):
        with self.assertRaises(UserError):
            self.instance.delete_archived()

    def test_an_archived_instance_enqueues_the_purge(self):
        inst = self._archive()
        job_ids = inst.delete_archived()
        self.assertTrue(job_ids)
        job = self.env["cloud.job"].browse(job_ids[0])
        self.assertEqual(job.job_type_id.code, "purge_archived_backups")
        self.assertEqual(job.instance_id, inst)
        # Still there: the record only goes when the purge succeeded.
        self.assertTrue(inst.exists())

    def test_an_instance_with_no_copy_is_unlinked_outright(self):
        """Nothing was ever stored, so there is nothing to empty first."""
        # All three levels: the effective backend falls back from the
        # instance to the project and then to the global default.
        self.instance.backup_backend_id = False
        self.project.backup_backend_id = False
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.backup_backend_id", "0",
        )
        self.instance.invalidate_recordset()
        inst = self._archive()
        self.assertFalse(inst.custom_backup_dst)
        self.assertEqual(inst.delete_archived(), [])
        self.assertFalse(inst.exists())

    def test_an_addon_s_prefix_without_a_chain_still_goes_through_the_job(self):
        """Unlinked outright, nothing would be left that names it."""
        inst = self._archive()
        inst.sudo().custom_backup_dst = False
        extra = "s3://pa-bucket/backups/default/pa-inst-extra"
        with patch.object(
            type(inst), "_archived_copy_extra_prefixes",
            autospec=True, return_value=[extra],
        ):
            job_ids = inst.delete_archived()
            self.assertTrue(job_ids)
            self.assertTrue(inst.exists())
            executor = self._executor(self.env["cloud.job"].browse(job_ids[0]))
            contents = executor._env_contents()
        self.assertEqual(list(contents), [executor._env_path()])
        self.assertIn(f"DST={extra}\n", contents[executor._env_path()])

    def test_a_copy_with_no_host_left_is_refused(self):
        """Refusing is the safe answer: unlinking would strand the chain
        with nothing left that knows where it is."""
        inst = self._archive()
        inst.sudo().write({"host_id": False})
        with self.assertRaises(UserError):
            inst.delete_archived()
        self.assertTrue(inst.exists())


class TestDeleteArchivedOnAPickedHost(_ArchivedPurgeBase):
    """The purge runs on any live host: the one it was archived from, or
    one picked when that one cannot run it.

    Review of fix-borrados, 13-dec-2026: an instance its gone server left
    archived kept that server as its host, and its delete queued the
    purge there, where nothing answers.
    """

    def setUp(self):
        super().setUp()
        self.other = self.env["cloud.host"].create({
            "name": "pa-other", "ip_address": "10.0.12.2", "port": 22,
            "user": "root", "login_type": "ssh_key",
            "wildcard_domain": "pa-other.example.com",
            "status": "compatible", "traefik_deployed": True,
        })

    def _purges(self):
        """The purge jobs of the instance, whatever their host."""
        return self.env["cloud.job"].search([
            ("instance_id", "=", self.instance.id),
            ("job_type_id.code", "=", "purge_archived_backups"),
        ])

    def _gone(self, host):
        """Patch ``_server_gone`` so that only *host*'s server is gone.

        :return: the patcher, started; stopped at cleanup
        """
        gone = patch.object(
            type(host), "_server_gone", autospec=True,
            side_effect=lambda rec: rec.id == host.id,
        )
        gone.start()
        self.addCleanup(gone.stop)

    def test_one_its_gone_server_left_queues_nothing_there(self):
        self._gone(self.host)
        self.assertTrue(self.instance._remove_with_gone_server())
        self.assertFalse(self.instance.active)
        self.assertFalse(self.instance.host_id)
        self.assertTrue(self.instance.custom_backup_dst)
        self.assertTrue(self.instance._archived_purge_needs_host())
        with self.assertRaises(UserError) as caught:
            self.instance.delete_archived()
        self.assertIn("Pick a server", str(caught.exception))
        self.assertFalse(self._purges())
        self.assertTrue(self.instance.exists())

    def test_with_a_live_host_picked_the_purge_runs_there(self):
        self._gone(self.host)
        self.instance._remove_with_gone_server()
        job = self.env["cloud.job"].browse(
            self.instance.delete_archived(host_id=self.other.id)[0],
        )
        self.assertEqual(job.host_id, self.other)
        self.assertEqual(job.job_type_id.code, "purge_archived_backups")
        # Started where it was queued, not sent after the instance's host.
        self.assertTrue(self.env["cloud.job"]._pinned_to_host(job))

    def test_an_archived_one_whose_host_is_gone_since_asks_for_another(self):
        inst = self._archive()
        self._gone(self.host)
        self.assertTrue(inst._archived_purge_needs_host())
        with self.assertRaises(UserError):
            inst.delete_archived()
        self.assertFalse(self._purges())
        job = self.env["cloud.job"].browse(
            inst.delete_archived(host_id=self.other.id)[0],
        )
        self.assertEqual(job.host_id, self.other)

    def test_its_own_live_host_needs_no_pick(self):
        inst = self._archive()
        self.assertFalse(inst._archived_purge_needs_host())
        job = self.env["cloud.job"].browse(inst.delete_archived()[0])
        self.assertEqual(job.host_id, self.host)

    def test_a_picked_host_that_cannot_run_it_is_refused(self):
        inst = self._archive()
        self._gone(self.other)
        with self.assertRaises(UserError):
            inst.delete_archived(host_id=self.other.id)
        self.other.sudo().write({"active": False})
        with self.assertRaises(UserError):
            inst.delete_archived(host_id=self.other.id)
        with self.assertRaises(UserError):
            inst.delete_archived(host_id=999999)
        self.assertFalse(self._purges())
        self.assertFalse(inst.purge_cutoff_at)


class TestPurgeCutoff(_ArchivedPurgeBase):
    """The purge is bounded to the chain that existed when it was decided.

    A prefix is derived from the instance name, so a new instance taking
    that name inherits it. Everything here protects the same thing: that
    a purge landing late never deletes the successor's backups.
    """

    def test_the_first_call_stamps_the_cutoff(self):
        inst = self._archive()
        self.assertFalse(inst.purge_cutoff_at)
        inst.delete_archived()
        self.assertTrue(inst.purge_cutoff_at)

    def test_a_retry_keeps_the_original_cutoff(self):
        """The whole mechanism. Re-stamping on retry would set the bound
        to "now", by which time the successor's chain is older than it
        and would be deleted.

        The retry is reached the way production reaches it — the first
        job failing and the purge being asked for again — because the
        active-job guard refuses a second one while the first is alive.
        """
        inst = self._archive()
        job = self.env["cloud.job"].browse(inst.delete_archived()[0])
        first = inst.purge_cutoff_at
        job.sudo().write({"state": "failed"})
        inst.delete_archived()
        self.assertEqual(inst.purge_cutoff_at, first)

    def test_reviving_clears_the_cutoff(self):
        """A deletion that was decided and then reverted must not bound a
        future purge: that purge would predate the chain written since,
        delete nothing, and report success."""
        inst = self._archive()
        inst.delete_archived()
        self.assertTrue(inst.purge_cutoff_at)
        inst.sudo().write({
            "active": True, "archived_at": False, "purge_cutoff_at": False,
        })
        self.assertFalse(inst.purge_cutoff_at)

    def test_an_instance_with_no_copy_is_not_stamped(self):
        """It unlinks on the spot — there is no job to bound."""
        self.instance.backup_backend_id = False
        self.project.backup_backend_id = False
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.backup_backend_id", "0",
        )
        self.instance.invalidate_recordset()
        inst = self._archive()
        self.assertEqual(inst.delete_archived(), [])
        self.assertFalse(inst.exists())

    def test_the_environment_carries_the_cutoff(self):
        inst = self._archive()
        job = self.env["cloud.job"].browse(inst.delete_archived()[0])
        env_text = self._executor(job)._env_content()
        self.assertIn(
            f"PURGE_BEFORE={inst.purge_cutoff_at.isoformat()}", env_text,
        )


class TestPurgeArchivedExecutor(_ArchivedPurgeBase):

    def _job(self):
        return self.env["cloud.job"].browse(
            self._archive().delete_archived()[0],
        )

    def test_the_environment_carries_the_frozen_path(self):
        """Never the computed one: after the project moves, the computed
        path points somewhere that is not this instance's backups."""
        job = self._job()
        inst = job.with_context(active_test=False).instance_id
        env_text = self._executor(job)._env_content()
        self.assertIn(f"DST={inst.custom_backup_dst}", env_text)
        self.assertIn("AWS_ACCESS_KEY_ID=AKIAPA", env_text)
        self.assertIn("AWS_SECRET_ACCESS_KEY=shh", env_text)
        self.assertIn("AWS_ENDPOINT_URL=https://pa.example.net", env_text)

    def test_core_purges_the_chain_alone(self):
        executor = self._executor(self._job())
        self.assertEqual(executor._env_paths(), [executor._env_path()])

    def test_an_addon_s_prefix_is_purged_with_the_chain(self):
        """One more environment, its own DST, the same credentials and
        cutoff; its file goes to the script after the image."""
        extra = "s3://pa-bucket/backups/default/pa-inst-extra"
        with patch.object(
            type(self.instance), "_archived_copy_extra_prefixes",
            autospec=True, return_value=[extra],
        ):
            job = self._job()
            inst = job.with_context(active_test=False).instance_id
            executor = self._executor(job)
            chain, more = executor._env_paths()
            contents = executor._env_contents()
            command = executor.get_commands()[0][1]
        self.assertEqual(sorted(contents), sorted([chain, more]))
        self.assertIn(f"DST={inst.custom_backup_dst}\n", contents[chain])
        self.assertIn(f"DST={extra}\n", contents[more])
        cutoff = f"PURGE_BEFORE={inst.purge_cutoff_at.isoformat()}\n"
        for content in contents.values():
            self.assertIn(cutoff, content)
            self.assertIn("AWS_SECRET_ACCESS_KEY=shh\n", content)
        self.assertLess(command.index(chain), command.index(more))
        self.assertNotIn("shh", command)

    def test_the_command_passes_no_secret_as_an_argument(self):
        """Arguments are visible in ``ps`` to every account on the host
        for as long as the container runs."""
        job = self._job()
        commands = self._executor(job).get_commands()
        self.assertEqual(len(commands), 1)
        label, command = commands[0][0], commands[0][1]
        self.assertEqual(label, PURGE_ARCHIVED_LABEL)
        self.assertNotIn("shh", command)
        self.assertNotIn("AKIAPA", command)
        self.assertIn("backup_purge_archived.sh", command)

    def test_the_step_aborts_the_run_when_it_fails(self):
        job = self._job()
        opts = self._executor(job).get_commands()[0][2]
        self.assertTrue(opts.get("stop_on_failure"))

    def test_an_already_empty_prefix_is_not_a_failure(self):
        """The invariant already holds, so the record may go."""
        self.assertEqual(
            self._executor(self._job()).parse_results({
                PURGE_ARCHIVED_LABEL: {"exit_status": 10, "stdout": ""},
            }),
            [],
        )

    def test_a_real_failure_is_reported(self):
        self.assertTrue(
            self._executor(self._job()).parse_results({
                PURGE_ARCHIVED_LABEL: {"exit_status": 22, "stdout": ""},
            })
        )

    def test_success_unlinks_the_record(self):
        """After the job commits, not from the hook: an unlink there
        cascades onto the job's own row and costs the job its commit
        (see ``_unlink_after_job_commit``)."""
        job = self._job()
        inst = job.with_context(active_test=False).instance_id
        inst_id = inst.id
        executor = self._executor(job)
        # ``Callbacks`` has ``__slots__``: swap the cursor's postcommit
        # for a recorder rather than patching its ``add``.
        armed = []
        recorder = MagicMock(spec=Callbacks)
        recorder.add.side_effect = armed.append
        cr = job.env.cr
        original = cr.postcommit
        cr.postcommit = recorder
        try:
            asyncio.run(executor.on_success({
                PURGE_ARCHIVED_LABEL: {"exit_status": 0, "stdout": ""},
            }))
        finally:
            cr.postcommit = original
        record = self.env["cloud.instance"].with_context(active_test=False)
        self.assertTrue(record.browse(inst_id).exists(), "gone from the hook")
        self.assertEqual(len(armed), 1)
        # The hook's cursor commits before ``postcommit`` fires in
        # production; here its writes sit in this transaction's cache and
        # the armed unlink reads through a cursor of its own.
        job.env.flush_all()
        armed[0]()
        self.env.invalidate_all()
        self.assertFalse(record.browse(inst_id).exists())

    def test_failure_keeps_the_record_and_names_the_cause(self):
        job = self._job()
        inst = job.with_context(active_test=False).instance_id
        executor = self._executor(job)
        asyncio.run(executor.on_failure(
            {PURGE_ARCHIVED_LABEL: {"exit_status": 21, "stdout": ""}},
            ["purge failed"],
        ))
        self.assertTrue(inst.exists())
        code = PURGE_ARCHIVED_ALERT_BY_EXIT[21][0]
        self.assertTrue(self.env["cloud.alert"].sudo().search([
            ("code", "=", code),
            ("instance_id", "=", inst.id),
            ("state", "=", "active"),
        ]))

    def test_an_unclassified_exit_still_alerts(self):
        """Silence would be the worst outcome: the copy is still there
        and nothing said so."""
        job = self._job()
        inst = job.with_context(active_test=False).instance_id
        executor = self._executor(job)
        asyncio.run(executor.on_failure(
            {PURGE_ARCHIVED_LABEL: {"exit_status": 137, "stdout": ""}},
            ["killed"],
        ))
        self.assertTrue(self.env["cloud.alert"].sudo().search([
            ("code", "=", PURGE_ARCHIVED_ALERT_BY_EXIT[22][0]),
            ("instance_id", "=", inst.id),
            ("state", "=", "active"),
        ]))
