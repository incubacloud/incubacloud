"""A job slower than its type's range tells the operator while it still runs.

Every type of job has the seconds past which it is slower than expected
(``cloud.job.type.slow_after_s``); a type whose duration follows the size
of what it handles (a backup, a restore) also compares with its own target's
last runs (``slow_by_history``). The watch of long jobs reads the jobs that
run against their range and raises ``job_slower_than_expected``: one alert
per job, which never stops it, and which closes when that job ends, not when
another one of its type goes well. The 45-minute ceiling stays as it was
(``test_job_duration_watch``).
"""
from datetime import timedelta
from unittest.mock import patch

from odoo import fields

from ..models.cloud_alert import PROVIDER_ALERT_CODES
from ..models.cloud_job import SLOWER_THAN_EXPECTED_ALERT_CODE
from .test_job_queue import _QueueCase
from .test_slot_waits import _SlotCase


class _SlowerCase(_QueueCase):
    """The queue's host and instance, and no job of the snapshot running."""

    def setUp(self):
        """The fixtures, with the server's limit of a dedicated runner."""
        super().setUp()
        self.Alert = self.env["cloud.alert"].sudo()
        self.startPatcher(patch.object(
            type(self.Job), "_server_limit_time_real", return_value=3600,
        ))
        self.env.cr.execute(
            "UPDATE cloud_job SET state = 'done' WHERE state = 'started'"
        )
        self.Job.invalidate_model(["state"])

    def _type(self, code):
        """The ``cloud.job.type`` of *code*."""
        return self.env["cloud.job.type"].search([("code", "=", code)])

    def _started(self, code, minutes, inst=None, state="started"):
        """A job of *code* that started *minutes* ago, in *state*.

        :param inst: its instance; None for a job about the host
        """
        job = self.Job.sudo().create({
            "host_id": self.host.id,
            "instance_id": inst.id if inst else False,
            "job_type_id": self._type(code).id,
            "name": f"slower {code}",
        })
        job.flush_recordset()
        since = fields.Datetime.now() - timedelta(minutes=minutes)
        self.env.cr.execute(
            "UPDATE cloud_job SET state = %s, started_at = %s, create_date = %s"
            " WHERE id = %s",
            (state, since, since, job.id),
        )
        self.Job.invalidate_model(["state", "started_at", "create_date"])
        return job

    def _ended(self, job, minutes_ago=0):
        """Store *job* done, *minutes_ago*, as the runner leaves it."""
        self.env.cr.execute(
            "UPDATE cloud_job SET state = 'done', date_done = %s WHERE id = %s",
            (fields.Datetime.now() - timedelta(minutes=minutes_ago), job.id),
        )
        self.Job.invalidate_model(["state", "date_done"])

    def _alerts(self, job=None):
        """The active slower-than-expected alerts, of *job* when given."""
        domain = [
            ("code", "=", SLOWER_THAN_EXPECTED_ALERT_CODE),
            ("state", "=", "active"),
        ]
        if job is not None:
            domain.append(("job_id", "=", job.id))
        return self.Alert.search(domain)


class TestTheRangeOfEachType(_SlowerCase):
    """Past its type's range, a running job raises its own alert."""

    def test_a_job_past_its_range_raises_while_it_runs(self):
        """A probe of the instance (6 min) at 10 min: warned, still running."""
        job = self._started("instance_health", 10, inst=self.inst)
        self.Job._cron_watch_long_running()
        alert = self._alerts(job)
        self.assertEqual(len(alert), 1)
        self.assertEqual(alert.level, "warning")
        self.assertEqual(alert.instance_id, self.inst)
        self.assertEqual(alert.dedup_key, f"job:{job.id}")
        self.assertIn("10", alert.message)
        job.invalidate_recordset()
        self.assertEqual(job.state, "started")

    def test_a_job_inside_its_range_raises_nothing(self):
        job = self._started("instance_health", 2, inst=self.inst)
        self.Job._cron_watch_long_running()
        self.assertFalse(self._alerts(job))

    def test_the_range_is_the_types(self):
        """Ten minutes is within an hour asked of the type."""
        self._type("instance_health").slow_after_s = 3600
        job = self._started("instance_health", 10, inst=self.inst)
        self.Job._cron_watch_long_running()
        self.assertFalse(self._alerts(job))

    def test_a_type_without_a_range_of_its_own_takes_15_minutes(self):
        """No production run of it to start from: 15 minutes."""
        restart = self._type("restart_instance")
        self.assertEqual(restart.slow_after_s, 15 * 60)
        quiet = self._started("restart_instance", 12, inst=self.inst)
        self.Job._cron_watch_long_running()
        self.assertFalse(self._alerts(quiet))
        self._ended(quiet)
        slow = self._started("restart_instance", 16, inst=self.inst)
        self.Job._cron_watch_long_running()
        self.assertTrue(self._alerts(slow))

    def test_a_parked_job_counts_from_its_first_start(self):
        """Between two attempts it is still the same job, still running."""
        job = self._started("instance_health", 10, inst=self.inst)
        qjob = self.env["queue.job"].sudo().create({
            "uuid": "slower-parked",
            "name": "slower",
            "state": "pending",
            "method_name": "execute",
            "model_name": "cloud.job",
            "func_string": "execute()",
        })
        self.env.cr.execute(
            "UPDATE cloud_job SET queue_job_uuid = %s, queue_job_id = %s"
            " WHERE id = %s", (qjob.uuid, qjob.id, job.id),
        )
        self.Job.invalidate_model(["queue_job_uuid", "queue_job_id"])
        self.Job._cron_watch_long_running()
        self.assertTrue(self._alerts(job))

    def test_a_job_waiting_for_its_next_attempt_is_not_running(self):
        """Put back in the queue to try again later: it does nothing while
        it waits, and its alert closes; its next attempt counts afresh."""
        job = self._started("instance_health", 10, inst=self.inst)
        self.Job._cron_watch_long_running()
        alert = self._alerts(job)
        self.assertTrue(alert)
        self.env.cr.execute(
            "UPDATE cloud_job SET state = 'pending' WHERE id = %s", (job.id,),
        )
        self.Job.invalidate_model(["state"])
        self.Job._cron_watch_long_running()
        self.assertEqual(alert.state, "dismissed")

    def test_a_job_that_never_started_raises_nothing(self):
        """Dispatched and waiting for a worker: not running yet."""
        job = self._started("instance_health", 10, inst=self.inst, state="pending")
        self.env.cr.execute(
            "UPDATE cloud_job SET started_at = NULL WHERE id = %s", (job.id,),
        )
        self.Job.invalidate_model(["started_at"])
        self.Job._cron_watch_long_running()
        self.assertFalse(self._alerts(job))

    def test_each_slow_job_has_its_own_alert(self):
        """The host's prune and the instance's probe: two alerts."""
        probe = self._started("instance_health", 10, inst=self.inst)
        prune = self._started("docker_prune", 10)
        self.Job._cron_watch_long_running()
        self.assertEqual(len(self._alerts(probe)), 1)
        self.assertEqual(len(self._alerts(prune)), 1)
        self.assertEqual(self._alerts(prune).host_id, self.host)

    def test_it_goes_to_whoever_runs_the_service(self):
        """A provider alert: a panel hosted by someone else relays it to them."""
        job = self._started("instance_health", 10, inst=self.inst)
        self.Job._cron_watch_long_running()
        self.assertEqual(self._alerts(job).audience, "provider")
        self.assertIn(SLOWER_THAN_EXPECTED_ALERT_CODE, PROVIDER_ALERT_CODES)

    def test_the_ceiling_is_unchanged(self):
        """Ten minutes is no long job: only the alert of its range."""
        self._started("instance_health", 10, inst=self.inst)
        self.Job._cron_watch_long_running()
        self.assertFalse(self.Alert.search([
            ("code", "=", self.Job._LONG_RUNNING_ALERT_CODE),
            ("state", "=", "active"),
        ]))

    def test_a_failing_range_leaves_the_ceiling_its_pass(self):
        """The range raises: the job past 45 minutes is warned all the same."""
        self._started("instance_health", 50, inst=self.inst)
        with patch.object(
            type(self.Job), "_watch_slower_than_expected",
            side_effect=ValueError("boom"),
        ), self.assertLogs("odoo.addons.incubacloud.models.cloud_job", "ERROR"):
            self.Job._cron_watch_long_running()
        self.assertTrue(self.Alert.search([
            ("code", "=", self.Job._LONG_RUNNING_ALERT_CODE),
            ("state", "=", "active"),
        ]))


class TestTheAlertEndsWithItsJob(_SlowerCase):
    """Closed when that job ends: not by another of its type."""

    def test_it_closes_when_its_job_ends(self):
        job = self._started("instance_health", 10, inst=self.inst)
        self.Job._cron_watch_long_running()
        alert = self._alerts(job)
        self._ended(job)
        job._after_job_terminal("done")
        self.assertEqual(alert.state, "dismissed")
        self.assertEqual(alert.resolution, "auto")

    def test_a_failed_or_cancelled_end_closes_it_too(self):
        for state in ("failed", "cancelled"):
            job = self._started("instance_health", 10, inst=self.inst)
            self.Job._cron_watch_long_running()
            alert = self._alerts(job)
            job.sudo().with_context(ic_skip_state_hook=True).state = state
            job._after_job_terminal(state)
            self.assertEqual(alert.state, "dismissed", state)

    def test_another_job_of_its_type_ending_well_does_not_close_it(self):
        slow = self._started("instance_health", 10, inst=self.inst)
        self.Job._cron_watch_long_running()
        fast = self._started("instance_health", 1, inst=self.inst)
        self._ended(fast)
        fast._after_job_terminal("done")
        self.Job._cron_watch_long_running()
        self.assertTrue(self._alerts(slow))

    def test_the_watch_closes_the_alert_of_a_job_no_longer_running(self):
        """An end no hook saw (a worker that died after the commit)."""
        job = self._started("instance_health", 10, inst=self.inst)
        self.Job._cron_watch_long_running()
        alert = self._alerts(job)
        self._ended(job)
        self.Job._cron_watch_long_running()
        self.assertEqual(alert.state, "dismissed")


class TestARangeFromHistory(_SlowerCase):
    """A backup: twice the median of its instance's last ten, never below
    its type's minimum."""

    def _history(self, minutes, count=10, inst=None):
        """*count* backups of *inst* done, each in *minutes*."""
        inst = inst or self.inst
        for _ in range(count):
            job = self._started("backup_create", minutes + 30, inst=inst)
            self._ended(job, minutes_ago=30)

    def test_backup_is_measured_against_its_own_history(self):
        self.assertTrue(self._type("backup_create").slow_by_history)

    def test_inside_twice_the_median_is_quiet(self):
        """Ten of 20 min: 35 min is within 40."""
        self._history(20)
        job = self._started("backup_create", 35, inst=self.inst)
        self.Job._cron_watch_long_running()
        self.assertFalse(self._alerts(job))

    def test_past_twice_the_median_warns(self):
        """Ten of 10 min: 25 min is past 20, the minimum being 15."""
        self._history(10)
        job = self._started("backup_create", 25, inst=self.inst)
        self.Job._cron_watch_long_running()
        self.assertTrue(self._alerts(job))

    def test_never_below_the_minimum(self):
        """Ten of 2 min: 10 min is within the type's 15."""
        self._history(2)
        job = self._started("backup_create", 10, inst=self.inst)
        self.Job._cron_watch_long_running()
        self.assertFalse(self._alerts(job))

    def test_another_instances_history_is_not_its_own(self):
        """Its own has none: the minimum, not the other's 40 min."""
        other = self._instance("slower-other")
        self._history(20, inst=other)
        job = self._started("backup_create", 20, inst=self.inst)
        self.Job._cron_watch_long_running()
        self.assertTrue(self._alerts(job))


class TestTheFirstStart(_SlotCase):
    """``started_at``: when the job started for the first time."""

    def _starts(self, job, moment):
        """queue_job stores *job*'s ``started`` at *moment*."""
        qjob = self.env["queue.job"].sudo().search(
            [("uuid", "=", job.queue_job_uuid)],
        )
        qjob.write({"state": "pending"})
        with self._at(moment):
            qjob.write({"state": "started"})

    def test_the_first_start_is_written_and_kept(self):
        """Kept through a park and a dead worker's requeue: the job stays
        ``started`` in between, still running."""
        job = self._running(state="pending", parked=True)
        first = fields.Datetime.now().replace(microsecond=0)
        self._starts(job, first)
        job.invalidate_recordset()
        self.assertEqual(job.started_at, first)
        self._starts(job, first + timedelta(minutes=5))
        job.invalidate_recordset()
        self.assertEqual(job.state, "started")
        self.assertEqual(job.started_at, first)
        qjob = self.env["queue.job"].sudo().search(
            [("uuid", "=", job.queue_job_uuid)],
        )
        # queue_job's requeue of a dead worker's job: SQL, never mirrored.
        self.env.cr.execute(
            "UPDATE queue_job SET state = 'pending' WHERE id = %s", (qjob.id,),
        )
        qjob.invalidate_recordset(["state"])
        with self._at(first + timedelta(minutes=9)):
            qjob.write({"state": "started"})
        job.invalidate_recordset()
        self.assertEqual(job.started_at, first)

    def test_a_start_after_a_wait_is_written_again(self):
        """Put back in the queue without parking: the job was not running."""
        job = self._running(state="pending")
        first = fields.Datetime.now().replace(microsecond=0)
        self._starts(job, first)
        self._starts(job, first + timedelta(minutes=5))
        job.invalidate_recordset()
        self.assertEqual(job.started_at, first + timedelta(minutes=5))

    def test_a_hidden_job_has_it_too(self):
        """A probe hung is as slow as any other job."""
        job = self._running(state="pending", code="instance_health")
        moment = fields.Datetime.now().replace(microsecond=0)
        self._starts(job, moment)
        job.invalidate_recordset()
        self.assertEqual(job.started_at, moment)


class TestAWaitIsNotRunning(_SlotCase):
    """A job put back in the queue to try again later does nothing while it
    waits: its range counts from the attempt that runs, not from its first
    start. A park is not such a wait: the step goes on on the server."""

    def _qjob(self, job):
        """The ``queue.job`` of *job*."""
        return self.env["queue.job"].sudo().search(
            [("uuid", "=", job.queue_job_uuid)],
        )

    def _start(self, job, moment):
        """queue_job stores *job*'s ``started`` at *moment*."""
        with self._at(moment):
            self._qjob(job).write({"state": "started"})

    def _start_then_wait(self, job, moment):
        """An attempt of *job* at *moment* that puts it back in the queue,
        as a ``RetryableJobError`` leaves it: ``pending``, mirrored."""
        self._start(job, moment)
        with self._at(moment):
            self._qjob(job).write({"state": "pending"})

    def _alerts(self, job):
        """The active slower-than-expected alerts of *job*."""
        return self.env["cloud.alert"].sudo().search([
            ("code", "=", SLOWER_THAN_EXPECTED_ALERT_CODE),
            ("state", "=", "active"),
            ("job_id", "=", job.id),
        ])

    def test_a_wait_behind_another_job_does_not_alert(self):
        """A reading of the disk (6 min) behind a rebuild of its instance,
        tried again for 10 min: never slower than expected."""
        job = self._running(state="pending", code="measure_storage")
        now = fields.Datetime.now().replace(microsecond=0)
        for minutes in (10, 5):
            self._start_then_wait(job, now - timedelta(minutes=minutes))
            self.Job._cron_watch_long_running()
            self.assertFalse(self._alerts(job), minutes)
        self._start(job, now - timedelta(minutes=1))
        job.invalidate_recordset()
        self.assertEqual(job.started_at, now - timedelta(minutes=1))
        self.Job._cron_watch_long_running()
        self.assertFalse(self._alerts(job))

    def test_a_probe_retrying_does_not_alert(self):
        """A probe of the instance (6 min) whose connection failed three
        times, 3 min apart: its last attempt runs for a minute."""
        job = self._running(state="pending", code="instance_health")
        now = fields.Datetime.now().replace(microsecond=0)
        for minutes in (10, 7, 4):
            self._start_then_wait(job, now - timedelta(minutes=minutes))
        self._start(job, now - timedelta(minutes=1))
        self.Job._cron_watch_long_running()
        self.assertFalse(self._alerts(job))

    def test_an_unblocked_job_counts_from_its_new_start(self):
        """Started two days ago, blocked by an alert and unblocked now: it
        has run for a minute, not 2,880."""
        job = self._running(state="pending", code="instance_health")
        now = fields.Datetime.now().replace(microsecond=0)
        self.env.cr.execute(
            "UPDATE cloud_job SET state = 'queued', started_at = %s"
            " WHERE id = %s", (now - timedelta(days=2), job.id),
        )
        self.Job.invalidate_model(["state", "started_at"])
        self._start(job, now - timedelta(minutes=1))
        job.invalidate_recordset()
        self.assertEqual(job.started_at, now - timedelta(minutes=1))
        self.Job._cron_watch_long_running()
        self.assertFalse(self._alerts(job))

    def test_a_parked_job_keeps_counting_from_its_first_start(self):
        """Parked between two attempts it is still running: 10 min since
        its first start is past a probe's 6."""
        job = self._running(state="pending", parked=True, code="instance_health")
        now = fields.Datetime.now().replace(microsecond=0)
        self._start_then_wait(job, now - timedelta(minutes=10))
        job.invalidate_recordset()
        self.assertEqual(job.state, "started")
        self._start(job, now - timedelta(minutes=1))
        job.invalidate_recordset()
        self.assertEqual(job.started_at, now - timedelta(minutes=10))
        self.Job._cron_watch_long_running()
        self.assertTrue(self._alerts(job))
