"""A deploy refused over a live instance, on real cursors.

``pre_run_checks`` refuses a deploy whose instance is on its server;
``on_abort`` marks the job refused without harm on a durable cursor of
its own, and the store of the failure, on another, reads the mark and
raises no ``job_failed``: nothing holds the instance's queue (C4).

Under registry test mode the durable cursors are savepoints of the
test's transaction, which cannot show whether the mark outlives the
rollback of the job's own. Here the fixtures are committed, the job runs
through ``cloud.job.execute`` on a runner cursor that rolls back as
queue_job's does when a job raises, the failure is stored on a cursor of
its own, and what lasted is read from yet another. Everything committed
is removed at the end (``_remove_fixtures``).
"""
from unittest.mock import patch

from odoo.addons.queue_job.exception import JobError

from ..models.deploy_instance_executor import DeployInstanceExecutor
from .test_job_outcome_real_cursors import _RealCursorCase


class TestARefusedDeployOnRealCursors(_RealCursorCase):
    """The mark outlives the job's transaction; the queue is not held."""

    job_code = "deploy_instance"

    def _store_failed(self, message):
        """Store the job failed as queue_job does, on a cursor of its own.

        :param str message: the exception's message queue_job keeps
        """
        with self._cursor() as env:
            env["queue.job"].browse(self.ids["queue_job"]).write({
                "state": "failed",
                "exc_name": "odoo.addons.queue_job.exception.JobError",
                "exc_message": message,
            })

    def test_the_mark_outlives_the_job_s_rollback(self):
        """Refused, rolled back, stored failed: marked, no alert, no hold."""
        with self._outside(DeployInstanceExecutor), patch.object(
            DeployInstanceExecutor, "run", autospec=True,
        ) as run:
            with self._runner() as env:
                with self.assertRaisesRegex(JobError, "already deployed") as raised:
                    self._attempt(env)
                env.cr.rollback()
            run.assert_not_called()
            self.assertEqual(
                self._row("cloud_job", self.ids["job"], ["refused_without_harm"]),
                (True,),
            )
            self._store_failed(str(raised.exception))
        self.assertEqual(
            self._row("cloud_job", self.ids["job"], ["state", "refused_without_harm"]),
            ("failed", True),
        )
        self.assertEqual(
            self._row("cloud_instance", self.ids["instance"], ["state"]),
            ("deployed",),
        )
        with self._cursor() as env:
            alerts = env["cloud.alert"].search_count([
                ("job_id", "=", self.ids["job"]), ("code", "=", "job_failed"),
            ])
            self.assertEqual(alerts, 0)
            self.assertFalse(
                env["cloud.job"]._queue_held_by(self.ids["instance"], None),
            )
