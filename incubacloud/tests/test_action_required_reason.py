"""What the job lists are told about why a job reads "Action required".

The chip says why, by the code of the alert that keeps the job and, for a
failure holding the queue, by what failed; and it leads to that alert.
``_format`` carries the three: ``action_alert_id``, ``action_alert_code``
and ``action_job_type_code``, for a job held behind a failure, a job
blocked on an alert, and a failed job with a conflict of its own.
"""
from .test_job_queue import _QueueCase


class TestTheReasonOfActionRequired(_QueueCase):

    def _row(self, job):
        return job._format()[0]

    def test_a_job_held_behind_a_failed_deploy_names_its_alert_and_type(self):
        _deploy, alert = self._failed_with_alert("deploy_instance")
        restart = self._enqueue("restart_instance")
        row = self._row(restart)
        self.assertTrue(row["requires_action"])
        self.assertEqual(row["queue_held_alert_id"], alert.id)
        self.assertEqual(row["action_alert_id"], alert.id)
        self.assertEqual(row["action_alert_code"], "job_failed")
        self.assertEqual(row["action_job_type_code"], "deploy_instance")

    def test_a_blocked_job_names_the_alert_it_waits_on(self):
        alert = self.env["cloud.alert"].sudo().raise_alert(
            "addon_conflict", "conflict", instance=self.inst,
        )
        blocked = self._job("deploy_instance", state=False, blocked_alert_id=alert.id)
        row = self._row(blocked)
        self.assertTrue(row["requires_action"])
        self.assertEqual(row["action_alert_id"], alert.id)
        self.assertEqual(row["action_alert_code"], "addon_conflict")

    def test_a_failed_job_with_its_own_conflict_names_it(self):
        failed = self._job("deploy_instance", state="failed")
        alert = self.env["cloud.alert"].sudo().raise_alert(
            "pip_conflict", "conflict", level="critical", instance=self.inst, job=failed,
        )
        row = self._row(failed)
        self.assertTrue(row["requires_action"])
        self.assertEqual(row["action_alert_id"], alert.id)
        self.assertEqual(row["action_alert_code"], "pip_conflict")
        self.assertEqual(row["action_job_type_code"], "deploy_instance")

    def test_a_job_that_needs_nobody_carries_none(self):
        row = self._row(self._job("restart_instance", state="done"))
        self.assertFalse(row["requires_action"])
        self.assertIsNone(row["action_alert_id"])
        self.assertIsNone(row["action_alert_code"])
        self.assertIsNone(row["action_job_type_code"])

    def test_a_retry_passing_the_hold_is_not_held(self):
        restore, _alert = self._failed_with_alert("restore_instance")
        self._job("rebuild_instance")
        retry = self.Job.browse(restore.retry_job())
        row = self._row(retry)
        self.assertFalse(row["queue_held"])
        self.assertIsNone(row["action_alert_id"])


class TestTheHeldQueueReadsAlikeEverywhere(_QueueCase):
    """The lists, the history and the answer of one job say the same of a hold.

    A job waiting behind a failure that holds its queue reads
    ``queue_held``, the alert, the failed job to retry (``action_job_id``)
    and what to do (``expected_action``) wherever it is read: the job
    lists (``_format``), the history the MCP's ``list_jobs`` reads
    (``_format_history``) and the answer ``get_job`` reads
    (``_job_response``). A restore failed on 11-dec-2026 left two jobs
    behind it reading ``queued`` and nothing else in the MCP.
    """

    _FIELDS = (
        "requires_action", "queue_held", "queue_held_alert_id",
        "action_alert_id", "action_alert_code", "action_job_type_code",
        "action_job_id", "expected_action",
    )

    def _held_behind_a_failed_restore(self):
        """A failed restore with its alert, a running job, a restart held behind.

        :return: ``(restore, alert, restart)``
        """
        restore, alert = self._failed_with_alert("restore_instance")
        self._job("backup_create")
        restart = self._enqueue("restart_instance")
        self.assertEqual(restart.state, "queued")
        return restore, alert, restart

    def test_the_history_names_the_hold_the_failed_job_and_what_to_do(self):
        restore, alert, restart = self._held_behind_a_failed_restore()
        row = restart._format_history()[0]
        self.assertIs(row["queue_held"], True)
        self.assertEqual(row["queue_held_alert_id"], alert.id)
        self.assertIs(row["requires_action"], True)
        self.assertEqual(row["action_alert_id"], alert.id)
        self.assertEqual(row["action_alert_code"], "job_failed")
        self.assertEqual(row["action_job_type_code"], "restore_instance")
        self.assertEqual(row["action_job_id"], restore.id)
        self.assertEqual(row["expected_action"], "retry_or_dismiss")

    def _assert_not_held(self, job):
        """*job* waits in its queue and reads nothing to do."""
        self.assertEqual(job.state, "queued", job.job_type_id.code)
        row = job._format_history()[0]
        self.assertIs(row["queue_held"], False, job.job_type_id.code)
        self.assertIs(row["requires_action"], False, job.job_type_id.code)
        self.assertIsNone(row["action_job_id"], job.job_type_id.code)
        self.assertIsNone(row["expected_action"], job.job_type_id.code)

    def test_a_retry_is_not_held(self):
        restore, _alert, _restart = self._held_behind_a_failed_restore()
        self._assert_not_held(self.Job.browse(restore.retry_job()))

    def test_a_delete_is_not_held(self):
        """The delete cancels what waits (spec §8) and waits for the running job."""
        self._held_behind_a_failed_restore()
        self._assert_not_held(self._enqueue("delete_instance"))

    def test_the_lists_and_the_history_agree(self):
        restore, _alert, restart = self._held_behind_a_failed_restore()
        retry = self.Job.browse(restore.retry_job())
        jobs = restore | restart | retry
        listed = {row["id"]: row for row in jobs._format()}
        history = {row["id"]: row for row in jobs._format_history()}
        for job in jobs:
            for field in self._FIELDS:
                self.assertEqual(
                    listed[job.id][field], history[job.id][field],
                    f"{field} of {job.job_type_id.code}",
                )

    def test_a_conflict_asks_to_resolve_it(self):
        failed = self._job("deploy_instance", state="failed")
        self.env["cloud.alert"].sudo().raise_alert(
            "pip_conflict", "conflict", level="critical", instance=self.inst, job=failed,
        )
        row = failed._format()[0]
        self.assertEqual(row["expected_action"], "resolve_conflict")
        self.assertEqual(row["action_job_id"], failed.id)

    def test_another_alert_asks_to_resolve_it(self):
        alert = self.env["cloud.alert"].sudo().raise_alert(
            "qa_operator_check", "look first", instance=self.inst,
        )
        blocked = self._job("deploy_instance", state=False, blocked_alert_id=alert.id)
        row = blocked._format_history()[0]
        self.assertIs(row["requires_action"], True)
        self.assertEqual(row["expected_action"], "resolve_alert")

    def test_the_answer_of_one_job_says_it_too(self):
        from ..controllers._data_load._helpers import _job_response

        restore, alert, restart = self._held_behind_a_failed_restore()
        answer = _job_response(self.env, restart.id)
        self.assertEqual(answer["state"], "queued")
        self.assertIs(answer["queue_held"], True)
        self.assertEqual(answer["queue_held_alert_id"], alert.id)
        self.assertEqual(answer["action_job_id"], restore.id)
        self.assertEqual(answer["expected_action"], "retry_or_dismiss")

    def test_a_warning_conflict_beside_its_failure_asks_to_resolve_it(self):
        """A pip conflict raised at warning leaves the job's ``job_failed``
        too; both hold the queue, and the conflict is what to resolve: a
        dismissal of the ``job_failed`` alone would leave the queue held."""
        # The deploy raises its conflict while it runs, and fails after.
        deploy = self._job("deploy_instance", state="failed")
        conflict = self.env["cloud.alert"].sudo().raise_alert(
            "pip_conflict", "conflict", level="warning", instance=self.inst, job=deploy,
        )
        self.Job._create_job_failed_alert(deploy, exc_message="boom")
        failed = self.env["cloud.alert"].search([
            ("job_id", "=", deploy.id), ("code", "=", "job_failed"),
            ("state", "=", "active"),
        ])
        self.assertGreater(failed.id, conflict.id)
        self._job("backup_create")
        restart = self._enqueue("restart_instance")
        row = restart._format_history()[0]
        self.assertIs(row["queue_held"], True)
        self.assertEqual(row["queue_held_alert_id"], conflict.id)
        self.assertEqual(row["action_alert_code"], "pip_conflict")
        self.assertEqual(row["expected_action"], "resolve_conflict")
        self.assertEqual(row["action_job_id"], deploy.id)
        self.assertFalse(self.Job._held_behind(failed))
        self.assertEqual(self.Job._held_behind(conflict), restart)

    def test_the_answer_of_a_blocked_job_says_what_to_do(self):
        from ..controllers._data_load._helpers import _job_response

        alert = self.env["cloud.alert"].sudo().raise_alert(
            "addon_conflict", "conflict", instance=self.inst,
        )
        blocked = self._job("deploy_instance", state=False, blocked_alert_id=alert.id)
        answer = _job_response(self.env, blocked.id)
        self.assertIs(answer["blocked"], True)
        self.assertIs(answer["requires_action"], True)
        self.assertEqual(answer["action_alert_id"], alert.id)
        self.assertEqual(answer["expected_action"], "resolve_conflict")
