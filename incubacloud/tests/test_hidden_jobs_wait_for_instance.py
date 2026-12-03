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

from odoo.addons.queue_job.exception import RetryableJobError

from ..models.capture_secret_key_executor import CaptureSecretKeyExecutor
from ..models.cloud_host import CloudHost
from ..models.instance_health_executor import InstanceHealthExecutor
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


def hidden_instance_executors(env, module):
    """Return ``{code: class}`` for the hidden types of an instance *module* runs.

    The hidden types with an executor bound, whose job type applies to
    an instance and whose executor (``owner_of``) is defined in *module*.

    :param env: an environment
    :param str module: the addon's technical name
    :rtype: dict
    """
    found = {}
    prefix = f"odoo.addons.{module}."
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

    def test_a_type_that_does_not_ask_for_it_never_waits(self):
        self._job("rebuild_instance")
        self.assertFalse(self._waits(
            self._job("instance_health", state="pending"), InstanceHealthExecutor,
        ))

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
        found = hidden_instance_executors(self.env, "incubacloud")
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
            ["capture_secret_key", "read_last_login"],
        )
