"""Background jobs that read an instance's stack wait for its visible jobs.

Hidden jobs (``cloud.job._get_hidden_job_types``) neither enter their
instance's queue nor count as its work: a visible job never waits for
one. Those that read what a visible job may be rewriting (the compose of
a deploy or a rebuild, the database of a restore) put themselves back
60 s later while one runs on the instance
(``AbstractExecutor._defer_while_instance_busy``), as every job does
while a restart holds its server. Each executor of a hidden type of an
instance says whether it waits, in its own class.
"""
import contextlib
from unittest.mock import MagicMock, patch

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from odoo.addons.queue_job.exception import JobError, RetryableJobError

from ..models.abstract_executor import JobRefused
from ..models.capture_secret_key_executor import (
    ALERT_CODE_NOT_ESCROWED,
    CaptureSecretKeyExecutor,
)
from ..models.cloud_host import CloudHost
from ..models.instance_health_executor import InstanceHealthExecutor
from ..models.measure_storage_executor import MeasureStorageExecutor
from ..models.read_last_login_executor import ReadLastLoginExecutor
from ..models.registry import executor_registry
from ..models.transport import SSHTransport
from .test_job_queue import _QueueCase

#: The line a deferred job writes in its log, once.
_WAITING = "Waiting for the jobs of the instance to end"


def owner_of(cls, code):
    """Return the class of *cls*'s line that names job type *code*.

    A layer replacing an executor (``executor_registry.override``) binds
    a subclass whose ``_job_type`` is None: the class that says what the
    type does is the one that names it.

    :param type cls: the executor bound to *code*
    :param str code: the job type
    :rtype: type
    """
    for klass in cls.__mro__:
        if klass.__dict__.get("_job_type") == code:
            return klass
    return cls


def hidden_instance_executors(env, module=None):
    """Return ``{code: class}`` for the hidden types of an instance *module* runs.

    The hidden types with an executor bound, whose job type applies to
    an instance and whose executor (``owner_of``) is defined in *module*,
    or in any module when *module* is None.

    :param env: an environment
    :param str module: the addon's technical name, or None for every one
    :rtype: dict
    """
    found = {}
    prefix = f"odoo.addons.{module}." if module else ""
    for code in env["cloud.job"]._get_hidden_job_types():
        cls = executor_registry.get(code)
        if not cls:
            continue
        job_type = env["cloud.job.type"].search([("code", "=", code)], limit=1)
        if job_type.apply_to != "instance":
            continue
        owner = owner_of(cls, code)
        if owner.__module__.startswith(prefix):
            found[code] = owner
    return found


@tagged("post_install", "-at_install")
class TestHiddenJobsWaitForTheInstance(_QueueCase):
    """A hidden job that asks for it waits while a visible one runs."""

    def _reading(self, code="read_last_login", inst=None):
        """A hidden job of *code* on *inst*, queued as its cron queues it."""
        return self._enqueue(code, inst=inst)

    def _executor(self, job, cls=ReadLastLoginExecutor):
        """*cls* bound to *job*, as ``cloud.job.execute`` builds it."""
        return cls(job_record=job, host_record=job.host_id)

    def _waits(self, job, cls=ReadLastLoginExecutor):
        """Whether *job*'s checks before its run put it back for later."""
        try:
            self._executor(job, cls).pre_run_checks()
        except RetryableJobError:
            return True
        return False

    def _notes(self, job):
        """How many times *job*'s log says it waits."""
        self.env.flush_all()
        return self.env["cloud.job.log.chunk"].search_count([
            ("job_id", "=", job.id), ("content", "ilike", _WAITING),
        ])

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

    def test_a_visible_job_running_puts_it_back_and_nothing_runs(self):
        self._job("rebuild_instance")
        job = self._reading()
        transport = MagicMock(spec=SSHTransport)
        for _attempt in range(2):
            with self._connect(transport) as opened, self.assertRaises(
                RetryableJobError,
            ) as caught:
                job.execute()
            opened.assert_not_called()
        self.assertEqual(caught.exception.seconds, 60)
        self.assertTrue(caught.exception.ignore_retry)
        transport.execute.assert_not_called()
        transport.run.assert_not_called()

    def test_it_says_once_that_it_waits(self):
        """However many times it is put back.

        Read from its checks rather than through ``execute``, whose end
        clears the environment: under tests the note's own cursor rides on
        the test's transaction, and what it had not flushed goes with it.
        """
        self._job("rebuild_instance")
        job = self._reading()
        self.assertTrue(self._waits(job))
        self.assertTrue(self._waits(job))
        self.assertEqual(self._notes(job), 1)

    def test_a_quiet_instance_does_not(self):
        self.assertFalse(self._waits(self._reading()))

    def test_another_hidden_job_alone_does_not(self):
        self._job("capture_secret_key")
        self._job("instance_health")
        self.assertFalse(self._waits(self._reading()))

    def test_a_visible_job_of_another_instance_does_not(self):
        other = self._instance("queue-other")
        self._job("rebuild_instance", inst=other)
        self.assertFalse(self._waits(self._reading()))

    def test_a_job_of_the_host_alone_does_not(self):
        self._job("host_probe", inst=False)
        self.assertFalse(self._waits(self._reading()))

    def test_a_chain_that_touches_the_instance_does(self):
        """Its step running elsewhere: the instance's turn is still to come."""
        prod = self._instance("queue-prod", environment="production")
        self._job("backup_create", inst=prod, queue_chain_key="clone-1")
        self._job("restore_instance", state="queued", queue_chain_key="clone-1")
        self.assertTrue(self._waits(self._reading()))

    def test_a_cancelled_job_still_running_does(self):
        rebuild = self._enqueue("rebuild_instance")
        rebuild.queue_job_id.state = "started"
        rebuild.state = "cancelled"
        self.assertTrue(self._waits(self._reading()))
        rebuild.queue_job_id.state = "done"
        self.assertFalse(self._waits(self._reading()))

    def test_each_waiting_type_waits(self):
        self._job("rebuild_instance")
        self.assertTrue(self._waits(self._reading()))
        self.assertTrue(self._waits(
            self._reading("capture_secret_key"), CaptureSecretKeyExecutor,
        ))
        self.assertTrue(self._waits(
            self._reading("measure_storage"), MeasureStorageExecutor,
        ))

    def test_a_type_that_does_not_ask_for_it_never_waits(self):
        self._job("rebuild_instance")
        self.assertFalse(self._waits(
            self._job("instance_health", state="pending"), InstanceHealthExecutor,
        ))

    def test_an_executor_that_asks_for_it_on_a_visible_type_never_waits(self):
        """The instance's queue already orders a visible job: waiting for
        the others too would wait for itself."""
        self._job("rebuild_instance")
        job = self._job("restart_instance", state="pending")
        self.assertTrue(ReadLastLoginExecutor._waits_for_instance_jobs)
        self.assertFalse(self._waits(job))

    def test_a_job_whose_instance_is_gone_is_refused(self):
        """Removed since it was queued: the job loses its instance."""
        job = self._reading()
        job.sudo().write({"instance_id": False})
        with self.assertRaises(JobRefused):
            self._executor(job).pre_run_checks()

    def test_a_job_whose_instance_was_archived_is_refused(self):
        job = self._reading()
        self.inst.with_context(ic_archive_instance=True).write({"active": False})
        with self.assertRaises(JobRefused):
            self._executor(job).pre_run_checks()

    def test_a_job_whose_instance_moved_is_refused_rather_than_put_back(self):
        """It would read the old server, which the move left behind. Refused
        before the instance's queue is read: the move's own jobs there do
        not keep it waiting."""
        job = self._reading()
        self._job("rebuild_instance")
        self.inst.host_id = self._other_host()
        with self.assertRaises(JobRefused):
            self._executor(job).pre_run_checks()

    def test_a_capture_refused_so_raises_no_alert(self):
        """``on_abort`` warns that the key lives on its host only: not for
        an instance gone, archived or moved since it was queued."""
        cases = {
            "gone": lambda inst, job: job.sudo().write({"instance_id": False}),
            "archived": lambda inst, job: inst.with_context(
                ic_archive_instance=True,
            ).write({"active": False}),
            "moved": lambda inst, job: inst.write({"host_id": self._other_host().id}),
        }
        transport = MagicMock(spec=SSHTransport)
        for case, change in cases.items():
            with self.subTest(case):
                inst = self._instance(f"queue-key-{case}")
                job = self._reading("capture_secret_key", inst=inst)
                change(inst, job)
                with self._connect(transport) as opened, self.assertRaises(
                    JobError,
                ):
                    job.execute()
                opened.assert_not_called()
                self.env.flush_all()
                self.assertFalse(self.env["cloud.alert"].search([
                    ("code", "=", ALERT_CODE_NOT_ESCROWED),
                ]))

    def _other_host(self):
        """Another server, where the instance would have moved."""
        return self.env["cloud.host"].create({
            "name": "queue-host-2",
            "ip_address": "10.0.0.82",
            "user": "ubuntu",
            "wildcard_domain": "queue2.example.com",
            "status": "compatible",
            "traefik_deployed": True,
        })

    def test_a_job_resumed_from_its_checkpoint_is_not_put_back(self):
        """It took its place before the visible job started: it goes on.

        ``cloud.job.execute`` resumes it (``_resume``) without the checks
        of a first attempt.
        """
        job = self._reading()
        job.queue_job_id.state = "started"
        self.env["cloud.job.checkpoint"].create({
            "job_id": job.id, "host_id": self.host.id,
            "queue_job_uuid": job.queue_job_uuid,
        })
        self._job("rebuild_instance")
        with patch.object(
            ReadLastLoginExecutor, "_resume", autospec=True,
        ) as resume, patch.object(
            ReadLastLoginExecutor, "run", autospec=True,
        ) as run:
            job.execute()
        resume.assert_called_once()
        run.assert_called_once()
        self.assertEqual(self._notes(job), 0)


@tagged("post_install", "-at_install")
class TestEveryHiddenInstanceJobSaysWhetherItWaits(TransactionCase):
    """Each hidden type of an instance decides, in its own executor."""

    def test_each_one_says_so_in_its_own_class(self):
        """Whatever installed layer defines it: one that adds a hidden type
        of an instance and says nothing would read a stack half written."""
        found = hidden_instance_executors(self.env)
        self.assertIn("read_last_login", found)
        missing = sorted(
            code for code, cls in found.items()
            if "_waits_for_instance_jobs" not in cls.__dict__
        )
        self.assertEqual(missing, [])

    def test_those_that_read_the_stack_wait(self):
        found = hidden_instance_executors(self.env, "incubacloud")
        self.assertEqual(
            sorted(c for c, cls in found.items() if cls._waits_for_instance_jobs),
            ["capture_secret_key", "measure_storage", "read_last_login"],
        )


@tagged("post_install", "-at_install")
class TestTheCronsQueueOneReadingAtATime(_QueueCase):
    """A reading put back since yesterday is not queued a second time.

    Hidden jobs take no place in the instance's queue, so nothing merges
    two of them: a reading that waits for a visible job across a day
    would find the next day's beside it, and both would run.
    """

    def setUp(self):
        super().setUp()
        self.env["cloud.settings"].sudo()._get().staging_autopurge_days = 90
        self.inst.write({"running": True, "secret_key": False})

    def _jobs(self, code):
        """The jobs of *code* on the instance."""
        return self.Job.search([
            ("instance_id", "=", self.inst.id), ("job_type_id.code", "=", code),
        ])

    def test_a_reading_still_waiting_keeps_the_login_cron_from_queuing_another(self):
        self._job("read_last_login", state="pending")
        self.env["cloud.instance"].cron_read_staging_logins()
        self.assertEqual(len(self._jobs("read_last_login")), 1)

    def test_one_that_ended_does_not(self):
        self._job("read_last_login", state="done")
        self.env["cloud.instance"].cron_read_staging_logins()
        self.assertEqual(len(self._jobs("read_last_login")), 2)

    def test_a_capture_still_waiting_keeps_the_key_cron_from_queuing_another(self):
        self._job("capture_secret_key", state="pending")
        self.env["cloud.instance"].cron_capture_secret_keys()
        self.assertEqual(len(self._jobs("capture_secret_key")), 1)
        self._jobs("capture_secret_key").state = "failed"
        self.env["cloud.instance"].cron_capture_secret_keys()
        self.assertEqual(len(self._jobs("capture_secret_key")), 2)
