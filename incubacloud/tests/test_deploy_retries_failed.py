"""Deploy after a failed deploy retries it.

A failed deploy holds its instance's queue until it is retried
successfully or its ``job_failed`` alert is dismissed. Pressing Deploy
again queued a new deploy behind that hold, where it waited for good
while the panel said "Queued". Now Deploy retries the failed deploy —
the Retry button's own path: ``retry_of_id``, its role check, its place
at the head of the queue past the hold — and its success resolves the
alert. The hold stays in every other case: a conflict alert asks for a
person, and a dismissed alert holds nothing to retry.
"""
import asyncio
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.sql_db import db_connect

from ..models.abstract_executor import JobRefused
from ..models.cloud_job import _JOB_LOCK_NAMESPACE
from ..models.deploy_instance_executor import DeployInstanceExecutor
from .test_cloud_job import _run_after_commit
from .test_job_queue import _UNSEEN_ID, _QueueCase


class TestDeployRetriesTheFailedDeploy(_QueueCase):

    def setUp(self):
        super().setUp()
        self.draft = self._instance("queue-draft", state="draft")

    def _deploys(self):
        return self.Job.search([
            ("instance_id", "=", self.draft.id),
            ("job_type_id.code", "=", "deploy_instance"),
        ], order="id")

    def test_deploy_retries_the_failure_and_its_success_resolves_the_alert(self):
        failed, alert = self._failed_with_alert("deploy_instance", inst=self.draft)
        job = self.Job.browse(self.draft.deploy())
        self.assertEqual(job.retry_of_id, failed)
        self.assertTrue(job.queue_head)
        self.assertEqual(self._deploys(), failed | job)
        self.assertEqual(self.draft.state, "deploying")
        _run_after_commit(self.env)
        self.assertEqual(job.state, "pending", "the retry passes the hold")
        job.queue_job_id.write({"state": "done"})
        _run_after_commit(self.env)
        self.assertEqual(alert.state, "dismissed")
        self.assertEqual(alert.resolved_by_job_id, job)

    def test_the_deploy_pressed_is_in_the_audit_log(self):
        self._failed_with_alert("deploy_instance", inst=self.draft)
        job_id = self.draft.deploy()
        logs = self.env["cloud.audit.log"].sudo().search([("job_id", "=", job_id)])
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs.action, "Deploy Instance")
        self.assertEqual(logs.instance_id, self.draft)

    def test_a_second_press_while_the_retry_waits_is_refused(self):
        self._failed_with_alert("deploy_instance", inst=self.draft)
        self.draft.deploy()
        with self.assertRaises(UserError):
            self.draft.deploy()
        self.assertEqual(len(self._deploys()), 2)

    def test_a_dismissed_alert_leaves_a_new_deploy(self):
        failed, alert = self._failed_with_alert("deploy_instance", inst=self.draft)
        alert.write({"state": "dismissed"})
        job = self.Job.browse(self.draft.deploy())
        self.assertFalse(job.retry_of_id)
        self.assertNotEqual(job, failed)

    def test_a_conflict_open_on_the_failure_keeps_the_hold(self):
        """Beside its job_failed (a warning) or in its place (critical)."""
        for level in ("warning", "critical"):
            with self.subTest(level=level):
                inst = self._instance(f"queue-conflict-{level}", state="draft")
                failed = self._job("deploy_instance", state="failed", inst=inst)
                self.env["cloud.alert"].sudo().raise_alert(
                    "pip_conflict", "conflict", level=level, instance=inst, job=failed,
                )
                self.Job._create_job_failed_alert(failed, exc_message="boom")
                self.assertTrue(self.Job._queue_held_by(inst.id, None))
                job = self.Job.browse(inst.deploy())
                self.assertFalse(job.retry_of_id)
                self.assertNotEqual(job, failed)

    def test_a_failure_of_another_type_is_not_what_deploy_retries(self):
        self._failed_with_alert("restore_instance", inst=self.draft)
        job = self.Job.browse(self.draft.deploy())
        self.assertFalse(job.retry_of_id)
        self.assertEqual(job.state, "queued", "held behind the restore")

    def test_the_failure_is_found_by_the_last_deploy(self):
        """An older failed deploy whose later retry is the one failing."""
        first, _alert = self._failed_with_alert("deploy_instance", inst=self.draft)
        second = self._job(
            "deploy_instance", state="failed", inst=self.draft, retry_of_id=first.id,
        )
        self.Job._create_job_failed_alert(second, exc_message="boom again")
        job = self.Job.browse(self.draft.deploy())
        self.assertEqual(job.retry_of_id, second)

    def test_conflicting_pip_dependencies_take_the_new_deploy_s_checks(self):
        """Markers in pip_dependencies: the new deploy waits for its
        pip_conflict alert, as any deploy does; a retry would skip it."""
        failed, _alert = self._failed_with_alert("deploy_instance", inst=self.draft)
        self.draft.sudo().pip_dependencies = (
            "<<<<<<< existing\nlibx==1.0\n=======\nlibx==2.0\n>>>>>>> repo-a\n"
        )
        job = self.Job.browse(self.draft.deploy())
        self.assertFalse(job.retry_of_id)
        self.assertNotEqual(job, failed)
        self.assertEqual(job.blocked_alert_id.code, "pip_conflict")
        self.assertEqual(self.draft.state, "draft")

    def test_a_conflict_open_on_the_instance_takes_the_new_deploy_s_checks(self):
        """An addon_conflict raised by a save, on no job: the new deploy
        waits for it."""
        failed, _alert = self._failed_with_alert("deploy_instance", inst=self.draft)
        conflict = self.env["cloud.alert"].sudo().raise_alert(
            "addon_conflict", "conflict", level="critical", instance=self.draft,
        )
        job = self.Job.browse(self.draft.deploy())
        self.assertFalse(job.retry_of_id)
        self.assertNotEqual(job, failed)
        self.assertEqual(job.blocked_alert_id, conflict)


class TestARetryFromJobsIsADeploy(_QueueCase):
    """Retry in Jobs on a failed deploy goes through the instance's state.

    A deploy builds from nothing: its ``teardown-previous`` step removes
    the instance's stack, database and files first. Retry in Jobs created
    the retry without looking at the instance: over a production deployed
    since, or beside a Deploy pressed meanwhile, the retry removed what
    was there. Now the deploy's ``on_retry``, under the queue's lock,
    refuses it over an instance on its server, beside a deploy that waits
    for an alert or one queued or running, and otherwise puts the
    instance in 'deploying' as Deploy does (C4).
    """

    def setUp(self):
        """A draft instance and the deployed one of ``_QueueCase``."""
        super().setUp()
        self.draft = self._instance("retry-draft", state="draft")

    def _deploys(self, inst=None):
        """The deploy jobs of *inst* (the draft one by default), oldest first."""
        return self.Job.search([
            ("instance_id", "=", (inst or self.draft).id),
            ("job_type_id.code", "=", "deploy_instance"),
        ], order="id")

    def _retries_of(self, failed):
        """The retries of *failed*."""
        return self.Job.search([("retry_of_id", "=", failed.id)])

    def _fresh_sees_a_retry_of(self, failed):
        """Patch the fresh read: another request committed a retry of *failed*.

        Only the read of the retries of *failed* sees it; any other fresh
        read sees this transaction.
        """
        Job = type(self.Job)
        read = Job._fresh_rows
        mark = ("retry_of_id", "=", failed.id)

        def fresh(job_model, domain, fnames=()):
            """The retry committed after this snapshot, or the real read."""
            if mark in domain:
                return [{"id": _UNSEEN_ID}]
            return read(job_model, domain, fnames)

        return patch.object(Job, "_fresh_rows", autospec=True, side_effect=fresh)

    def test_a_retry_from_jobs_puts_the_instance_in_deploying(self):
        """C4: the retry is a deploy, and the instance says so."""
        failed, _alert = self._failed_with_alert("deploy_instance", inst=self.draft)
        retry = self.Job.browse(failed.retry_job())
        self.assertEqual(retry.retry_of_id, failed)
        self.assertEqual(self.draft.state, "deploying")

    def test_deploy_during_a_retry_from_jobs_queues_no_second_deploy(self):
        """The second deploy ran ``teardown-previous`` over the first one's."""
        failed, _alert = self._failed_with_alert("deploy_instance", inst=self.draft)
        retry = self.Job.browse(failed.retry_job())
        _run_after_commit(self.env)
        self.assertEqual(retry.state, "pending")
        with self.assertRaises(UserError):
            self.draft.deploy()
        self.assertEqual(self._deploys(), failed | retry)

    def test_a_retry_from_jobs_during_a_deploy_is_refused(self):
        """A': a new Deploy runs, its alert dismissed; Retry on the old failure."""
        failed, alert = self._failed_with_alert("deploy_instance", inst=self.draft)
        alert.write({"state": "dismissed"})
        deploy = self.Job.browse(self.draft.deploy())
        self.assertFalse(deploy.retry_of_id)
        with self.assertRaisesRegex(UserError, "already queued or running"):
            failed.retry_job()
        self.assertFalse(self._retries_of(failed))
        self.assertEqual(self._deploys(), failed | deploy)
        self.assertEqual(self.draft.state, "deploying")

    def test_the_retry_of_an_old_failure_of_a_deployed_instance_is_refused(self):
        """B: its retry would remove the production's database and files."""
        failed, _alert = self._failed_with_alert("deploy_instance")
        with self.assertRaisesRegex(UserError, "Use Rebuild"):
            failed.retry_job()
        self.assertFalse(self._retries_of(failed))
        self.assertEqual(self.inst.state, "deployed")

    def test_a_retry_while_a_deploy_waits_for_an_alert_is_refused(self):
        """With the alert open; once it is closed, the retry goes."""
        failed = self._job("deploy_instance", state="failed", inst=self.draft)
        conflict = self.env["cloud.alert"].sudo().raise_alert(
            "addon_conflict", "two repositories define web_x",
            level="critical", instance=self.draft,
        )
        self._job(
            "deploy_instance", state=False, inst=self.draft,
            blocked_alert_id=conflict.id,
        )
        with self.assertRaisesRegex(UserError, "waiting for an alert"):
            failed.retry_job()
        self.assertFalse(self._retries_of(failed))
        self.assertEqual(self.draft.state, "draft")
        conflict.write({"state": "dismissed"})
        self.assertTrue(failed.retry_job())
        self.assertEqual(self.draft.state, "deploying")

    def test_deploy_during_a_retry_does_not_dispatch_a_deploy_that_waited(self):
        """A deploy waits for an alert closed since; a retry from Jobs
        runs. Deploy dispatched the one that waited, a second deploy."""
        failed, _alert = self._failed_with_alert("deploy_instance", inst=self.draft)
        conflict = self.env["cloud.alert"].sudo().raise_alert(
            "addon_conflict", "two repositories define web_x",
            level="critical", instance=self.draft,
        )
        waiting = self._job(
            "deploy_instance", state=False, inst=self.draft,
            blocked_alert_id=conflict.id,
        )
        conflict.write({"state": "dismissed"})
        retry = self.Job.browse(failed.retry_job())
        self.assertEqual(self.draft.state, "deploying")
        with self.assertRaisesRegex(UserError, "already queued or running"):
            self.draft.deploy()
        self.assertEqual(waiting.blocked_alert_id, conflict)
        self.assertFalse(waiting.state)
        self.assertEqual(self._deploys(), failed | waiting | retry)

    def test_the_deploy_family_is_what_builds_from_nothing(self):
        """The deploy waiting for an alert is looked for among them."""
        family = DeployInstanceExecutor._deploy_family_codes()
        self.assertIn("deploy_instance", family)
        self.assertNotIn("rebuild_instance", family)

    def test_a_refused_retry_writes_nothing(self):
        """No job, no state, no audit line: the request fails whole."""
        failed, _alert = self._failed_with_alert("deploy_instance")
        Audit = self.env["cloud.audit.log"].sudo()
        jobs, audits = self.Job.search_count([]), Audit.search_count([])
        with self.assertRaises(UserError):
            failed.retry_job()
        self.assertEqual(self.Job.search_count([]), jobs)
        self.assertEqual(Audit.search_count([]), audits)
        self.assertEqual(self.inst.state, "deployed")

    def test_a_retry_from_jobs_cancelled_in_the_queue_goes_back_to_draft(self):
        """``on_cancelled_queued`` takes it back, as for a Deploy."""
        failed, _alert = self._failed_with_alert("deploy_instance", inst=self.draft)
        self._job("backup_create", inst=self.draft)
        retry = self.Job.browse(failed.retry_job())
        self.assertEqual(retry.state, "queued")
        self.assertEqual(self.draft.state, "deploying")
        retry.cancel_job()
        self.assertEqual(retry.state, "cancelled")
        self.assertEqual(self.draft.state, "draft")

    def test_a_retry_from_jobs_that_fails_goes_back_to_draft(self):
        """Through ``on_failure`` when its steps failed, ``on_abort`` before them."""
        ends = {
            "on_failure": lambda executor: executor.on_failure({}, ["boom"]),
            "on_abort": lambda executor: executor.on_abort(JobRefused("no host")),
        }
        for hook, end in ends.items():
            with self.subTest(hook=hook):
                inst = self._instance(f"retry-{hook.replace('_', '-')}", state="draft")
                failed, _alert = self._failed_with_alert("deploy_instance", inst=inst)
                retry = self.Job.browse(failed.retry_job())
                self.assertEqual(inst.state, "deploying")
                asyncio.run(end(DeployInstanceExecutor(retry, self.host)))
                self.assertEqual(inst.state, "draft")
                self.assertEqual(inst.status, "error")

    def test_a_draft_with_a_retry_from_jobs_cannot_be_deleted(self):
        """C: deleted under its running retry, it left a stack on the server."""
        failed, _alert = self._failed_with_alert("deploy_instance", inst=self.draft)
        failed.retry_job()
        _run_after_commit(self.env)
        with self.assertRaisesRegex(UserError, "job in flight"):
            self.draft.unlink()
        self.assertTrue(self.draft.exists())

    def test_the_retry_of_a_failed_rebuild_leaves_the_instance_deployed(self):
        """The rebuild inherits the hook and builds nothing from nothing."""
        failed, _alert = self._failed_with_alert("rebuild_instance")
        retry = self.Job.browse(failed.retry_job())
        self.assertEqual(retry.retry_of_id, failed)
        self.assertEqual(self.inst.state, "deployed")

    def test_deploy_and_a_retry_from_jobs_at_once_make_one_deploy(self):
        """Retry in Jobs; Deploy's retry committed after this snapshot."""
        failed, _alert = self._failed_with_alert("deploy_instance", inst=self.draft)
        with self._fresh_sees_a_retry_of(failed), \
                self.assertRaisesRegex(UserError, "already waiting"):
            failed.retry_job()
        self.assertFalse(self._retries_of(failed))
        self.assertEqual(self._deploys(), failed)
        self.assertEqual(self.draft.state, "draft")

    def test_a_retry_from_jobs_and_deploy_at_once_make_one_deploy(self):
        """Deploy; the retry of Jobs committed after this snapshot."""
        failed, _alert = self._failed_with_alert("deploy_instance", inst=self.draft)
        with self._fresh_sees_a_retry_of(failed), \
                self.assertRaisesRegex(UserError, "already waiting"):
            self.draft.deploy()
        self.assertFalse(self._retries_of(failed))
        self.assertEqual(self._deploys(), failed)
        self.assertEqual(self.draft.state, "draft")

    def test_the_retry_holds_the_instance_s_queue_until_it_ends(self):
        """The hook decides under the queue lock ``enqueue`` takes too.

        Another transaction is a second real connection: it cannot take
        the lock while the hook runs, nor after it, until this
        transaction ends.
        """
        failed, _alert = self._failed_with_alert("deploy_instance", inst=self.draft)
        other = db_connect(self.env.cr.dbname).cursor()
        self.addCleanup(other.close)
        self.addCleanup(other.rollback)
        other.execute("SET LOCAL lock_timeout = '10s'")
        key = (_JOB_LOCK_NAMESPACE, self.draft.id)

        def taken_elsewhere():
            """Whether the other transaction gets the instance's queue lock."""
            other.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", key)
            return other.fetchone()[0]

        held = []
        on_retry = DeployInstanceExecutor.on_retry

        def spy(executor):
            """Run the hook after asking the other transaction for the lock."""
            held.append(not taken_elsewhere())
            return on_retry(executor)

        with patch.object(DeployInstanceExecutor, "on_retry", spy):
            failed.retry_job()
        self.assertEqual(held, [True])
        self.assertFalse(taken_elsewhere(), "still held until the transaction ends")
