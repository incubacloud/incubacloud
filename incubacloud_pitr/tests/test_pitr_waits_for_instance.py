"""The watch's reading and the base copy wait for the instance's visible jobs.

Both read the instance's stack through its compose (``pitr.sh``), which a
deploy or a rebuild rewrites in several steps, and the database a restore
replaces. They are hidden jobs, which nothing waits for; they put
themselves back 60 s later while a visible job runs on the instance
(core's ``AbstractExecutor._defer_while_instance_busy``). The QA of
3-dec-2026 saw a base copy's housekeeping fail on a compose a rebuild had
half written.
"""
import contextlib
from datetime import datetime
from unittest.mock import MagicMock, patch

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from odoo.addons.incubacloud.models.abstract_executor import JobRefused
from odoo.addons.incubacloud.models.cloud_host import CloudHost
from odoo.addons.incubacloud.models.transport import SSHTransport
from odoo.addons.incubacloud.tests.test_hidden_jobs_wait_for_instance import (
    hidden_instance_executors,
)
from odoo.addons.incubacloud_pitr.models import pitr_executors as ex
from odoo.addons.queue_job.exception import JobError, RetryableJobError

from .test_pitr import _PitrCase


@tagged("post_install", "-at_install")
class TestTheBackgroundJobsWaitForTheInstance(_PitrCase):
    """A reading or a copy queued while a visible job runs waits for it."""

    def setUp(self):
        super().setUp()
        # The check reads on a cursor of its own, and the note is written
        # on one: in test mode both ride on this transaction.
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        self.inst.write({
            "pitr_enabled": True, "pitr_state": "ok", "pitr_cluster_id": "77",
        })
        self.Jobs = self.env["cloud.job"]

    def _visible(self, code="rebuild_instance", state="started", **vals):
        """A visible job of *code* on the instance, in *state*."""
        job_type = self.env["cloud.job.type"].search([("code", "=", code)], limit=1)
        return self.Jobs.create({
            "name": code, "host_id": self.host.id, "instance_id": self.inst.id,
            "job_type_id": job_type.id, "state": state,
        } | vals)

    def _queued(self, code, payload=None):
        """A job of *code* on the instance, with its queue job, as the watch queues it."""
        job = self._executor(ex.PitrStatusExecutor, code, payload=payload).job
        qjob = self.env["queue.job"].sudo().create({
            "uuid": f"pitr-wait-{job.id}", "name": code, "state": "pending",
            "method_name": "execute", "model_name": "cloud.job",
            "func_string": "execute()",
        })
        job.sudo().write({
            "queue_job_uuid": qjob.uuid, "queue_job_id": qjob.id,
            "state": "pending",
        })
        return job

    def _waits(self, job):
        """Whether *job*'s checks before its run put it back for later."""
        cls = {
            "pitr_base_backup": ex.PitrBaseBackupExecutor,
            "pitr_status": ex.PitrStatusExecutor,
        }[job.job_type_id.code]
        try:
            cls(job, self.host).pre_run_checks()
        except RetryableJobError:
            return True
        return False

    def _refused(self, job):
        """Whether *job*'s checks before its run refuse it."""
        cls = {
            "pitr_base_backup": ex.PitrBaseBackupExecutor,
            "pitr_status": ex.PitrStatusExecutor,
        }[job.job_type_id.code]
        try:
            cls(job, self.host).pre_run_checks()
        except JobRefused:
            return True
        return False

    def _dispatched_copy(self):
        """A base copy queued through ``enqueue``, put back and not started.

        Its queue job is one queue_job can load, as a cancellation does.
        """
        job = self.Jobs.browse(self.Jobs.enqueue(
            self.host.id, self.inst.id, "pitr_base_backup",
        ))
        job.sudo().state = "pending"
        return job

    def _copies(self):
        """The base copies of the instance, oldest first."""
        return self.Jobs.search([
            ("instance_id", "=", self.inst.id),
            ("job_type_id.code", "=", "pitr_base_backup"),
        ], order="id")

    @contextlib.contextmanager
    def _connect(self, transport):
        """``get_transport`` yields *transport*."""

        @contextlib.asynccontextmanager
        async def _open(_host):
            yield transport

        with patch.object(
            CloudHost, "get_transport", autospec=True, side_effect=_open,
        ) as opened:
            yield opened

    def test_the_base_copy_waits_for_a_rebuild(self):
        rebuild = self._visible()
        copy = self._queued("pitr_base_backup")
        self.assertTrue(self._waits(copy))
        rebuild.state = "done"
        self.assertFalse(self._waits(copy))

    def test_a_reading_put_back_reads_and_writes_nothing(self):
        checked = datetime(2026, 12, 1, 8, 0)
        self.inst.write({"pitr_checked_at": checked, "pitr_failed_count": 3})
        self._visible("restore_instance")
        reading = self._queued("pitr_status")
        transport = MagicMock(spec=SSHTransport)
        with self._connect(transport) as opened, self.assertRaises(RetryableJobError):
            reading.execute()
        opened.assert_not_called()
        transport.execute.assert_not_called()
        self.inst.invalidate_recordset()
        self.assertEqual(self.inst.pitr_checked_at, checked)
        self.assertEqual(self.inst.pitr_failed_count, 3)
        self.assertEqual(self.inst.pitr_state, "ok")

    def test_the_copy_after_a_restore_waits_for_the_rest_of_its_chain(self):
        """Queued by the restore as it ends, ahead of the chain's next step."""
        restore = self._visible("pitr_restore", queue_chain_key="pitr-restore-1")
        rebuild = self._visible(
            "rebuild_instance", state="wait_dependencies",
            queue_chain_key="pitr-restore-1",
        )
        executor = self._executor(ex.PitrRestoreExecutor, "pitr_restore")
        executor._follow_up_restore(self.inst)
        copy = self.Jobs.search([
            ("instance_id", "=", self.inst.id),
            ("job_type_id.code", "=", "pitr_base_backup"),
        ])
        self.assertEqual(len(copy), 1)
        self.assertTrue(self._waits(copy))
        restore.state = "done"
        self.assertTrue(self._waits(copy))
        rebuild.state = "done"
        self.assertFalse(self._waits(copy))

    def test_a_copy_put_back_through_a_move_runs_nothing_on_the_old_server(self):
        """Queued before the move, it waited for the move's chain, and would
        then copy the old cluster and record its id as the instance's."""
        copy = self._queued("pitr_base_backup")
        moved_to = self.env["cloud.host"].create({
            "name": "pitr-host-2", "ip_address": "192.0.2.91", "user": "ubuntu",
            "wildcard_domain": "pitr2.example.com",
        })
        self.inst.host_id = moved_to
        transport = MagicMock(spec=SSHTransport)
        with self._connect(transport) as opened, self.assertRaises(JobError):
            copy.execute()
        opened.assert_not_called()
        self.inst.invalidate_recordset()
        self.assertEqual(self.inst.pitr_cluster_id, "77")

    def test_both_are_refused_on_an_instance_stopped_since(self):
        copy = self._queued("pitr_base_backup")
        reading = self._queued("pitr_status")
        self.inst.running = False
        self.assertTrue(self._refused(copy))
        self.assertTrue(self._refused(reading))

    def test_a_copy_waits_beside_a_rebuild_that_stopped_the_instance(self):
        """The metrics cron lowers ``running`` while a rebuild or a long
        restore keeps Odoo down: the copy waits behind it, not refused."""
        self._visible()
        copy = self._queued("pitr_base_backup")
        self.inst.running = False
        self.assertTrue(self._waits(copy))

    def test_both_are_refused_on_an_instance_no_longer_deployed(self):
        copy = self._queued("pitr_base_backup")
        reading = self._queued("pitr_status")
        self.inst.with_context(cloud_state_transition=True).write({"state": "draft"})
        self.assertTrue(self._refused(copy))
        self.assertTrue(self._refused(reading))

    def test_both_are_refused_once_archiving_is_off(self):
        copy = self._queued("pitr_base_backup")
        reading = self._queued("pitr_status")
        self.inst.pitr_state = "off"
        self.assertTrue(self._refused(copy))
        self.assertTrue(self._refused(reading))

    def test_an_instance_as_it_was_is_not_refused(self):
        self.assertFalse(self._refused(self._queued("pitr_base_backup")))
        self.assertFalse(self._refused(self._queued("pitr_status")))

    def test_a_restore_cancels_the_copy_put_back_before_it_queues_its_own(self):
        """Two copies would run one after the other, the first a delta the
        restored database is behind."""
        waiting = self._dispatched_copy()
        executor = self._executor(ex.PitrRestoreExecutor, "pitr_restore")
        executor._follow_up_restore(self.inst)
        waiting.invalidate_recordset(["state"])
        self.assertEqual(waiting.state, "cancelled")
        new = self._copies() - waiting
        self.assertEqual(len(new), 1)
        self.assertEqual(new.payload, {"full": True})

    def test_a_failing_cancellation_does_not_undo_the_restore(self):
        """The restore did its work: the copy after it is queued anyway."""
        executor = self._executor(ex.PitrRestoreExecutor, "pitr_restore")
        with patch.object(
            type(self.inst), "_pitr_cancel_waiting_base_copy", autospec=True,
            side_effect=RuntimeError("boom"),
        ):
            executor._follow_up_restore(self.inst)
        new = self._copies()
        self.assertEqual(len(new), 1)
        self.assertEqual(new.payload, {"full": True})

    def test_a_copy_running_is_left_to_end(self):
        running = self._queued("pitr_base_backup")
        running.queue_job_id.state = "started"
        running.sudo().state = "started"
        executor = self._executor(ex.PitrRestoreExecutor, "pitr_restore")
        executor._follow_up_restore(self.inst)
        running.invalidate_recordset(["state"])
        self.assertEqual(running.state, "started")
        self.assertEqual(len(self._copies()), 2)

    def test_the_hook_after_a_restore_cancels_it_too(self):
        waiting = self._dispatched_copy()
        self.inst._after_restore_hook("backup_restore")
        waiting.invalidate_recordset(["state"])
        self.assertEqual(waiting.state, "cancelled")
        self.assertEqual(len(self._copies()), 2)


@tagged("post_install", "-at_install")
class TestEveryHiddenPitrJobSaysWhetherItWaits(TransactionCase):
    """Continuous recovery's hidden types decide, in their own executors."""

    def test_each_one_says_so_in_its_own_class(self):
        found = hidden_instance_executors(self.env, "incubacloud_pitr")
        self.assertEqual(sorted(found), ["pitr_base_backup", "pitr_status"])
        missing = sorted(
            code for code, cls in found.items()
            if "_waits_for_instance_jobs" not in cls.__dict__
        )
        self.assertEqual(missing, [])

    def test_both_wait(self):
        found = hidden_instance_executors(self.env, "incubacloud_pitr")
        self.assertTrue(all(
            getattr(cls, "_waits_for_instance_jobs", False)
            for cls in found.values()
        ))
