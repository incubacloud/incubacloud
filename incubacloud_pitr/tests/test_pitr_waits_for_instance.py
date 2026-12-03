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

from odoo.addons.incubacloud.models.cloud_host import CloudHost
from odoo.addons.incubacloud.models.transport import SSHTransport
from odoo.addons.incubacloud.tests.test_hidden_jobs_wait_for_instance import (
    hidden_instance_executors,
)
from odoo.addons.incubacloud_pitr.models import pitr_executors as ex
from odoo.addons.queue_job.exception import RetryableJobError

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
