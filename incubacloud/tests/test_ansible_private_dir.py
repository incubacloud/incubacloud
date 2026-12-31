"""The private directory of an Ansible run does not outlive its process.

The directory holds the host's private key while the playbook runs and is
removed when the run ends. A process that is killed ends nothing: what it
left is removed by the pass that closes the jobs whose worker died and by
the next run. The directory of a run that goes on, in this process or in
another, is never touched. The runs here are real: ``_async_entry`` with
ansible-runner's call replaced, in a process of its own where the test
kills it.
"""
import asyncio
import contextlib
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
import warnings
from pathlib import Path
from unittest.mock import patch

from .test_ansible_executor import AnsibleExecutorCase, ansible_executor_module

PREFIX = "incubacloud-ansible-"


class TestAnsiblePrivateDirSweep(AnsibleExecutorCase):

    def setUp(self):
        super().setUp()
        if ansible_executor_module.ansible_runner is None:
            self.skipTest("ansible-runner is not installed")
        self.tmp = tempfile.mkdtemp(prefix="ic-private-dir-test-")
        self.addCleanup(subprocess.run, ["rm", "-rf", self.tmp], check=False)
        patcher = patch.object(tempfile, "tempdir", self.tmp)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _roots(self):
        """The private directories there are now."""
        return sorted(Path(self.tmp).glob(f"{PREFIX}*"))

    def _pass(self):
        """One pass of the scheduled action that closes lost jobs."""
        self.env["cloud.job"]._cron_reconcile_lost_jobs()

    def _run(self, during):
        """Run ``_async_entry`` whose playbook is *during*, given its directory.

        Only the key is written in the directory: nothing here reads the
        database, so a forked process can run it too.
        """
        def build(root):
            """Write the key, as ``_build_private_data_dir`` does."""
            self.executor._write_private(os.path.join(root, "ssh_key"), "KEY\n")

        def playbook(root, _semaphore_error=None):
            """Stand for ansible-runner's call."""
            during(root)
            return 0, "successful"

        async def outcome(_results):
            """The closing hooks are not under test."""

        with (
            patch.object(self.executor, "_build_private_data_dir", build),
            patch.object(self.executor, "_run_playbook", playbook),
            patch.object(self.executor, "_dispatch_outcome", outcome),
        ):
            asyncio.run(self.executor._async_entry())

    def _run_elsewhere(self):
        """Start a run in a process of its own, and wait for its playbook.

        :return: the process's id; it runs until it is killed
        :rtype: int
        """
        ready, tell = os.pipe()
        with warnings.catch_warnings():
            # Python warns of a fork beside other threads; this child
            # only runs the lines below and is killed.
            warnings.simplefilter("ignore", DeprecationWarning)
            pid = os.fork()
        if not pid:
            try:
                self._run(lambda _root: (os.write(tell, b"."), time.sleep(120)))
            finally:
                os._exit(1)
        os.close(tell)
        self.addCleanup(self._kill, pid)
        readable, _w, _x = select.select([ready], [], [], 60)
        self.assertTrue(readable, "the run did not start")
        self.assertEqual(os.read(ready, 1), b".")
        os.close(ready)
        return pid

    @staticmethod
    def _kill(pid):
        """End *pid* as the kernel or Odoo's limits do, and reap it."""
        with contextlib.suppress(ProcessLookupError, ChildProcessError):
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)

    def _leave(self, age=0):
        """Leave a directory with a key and no mark, *age* seconds old."""
        root = tempfile.mkdtemp(prefix=PREFIX)
        Path(root, "ssh_key").write_text("KEY\n")
        then = time.time() - age
        os.utime(root, (then, then))
        return Path(root)

    def test_what_a_killed_run_left_goes_and_a_live_run_keeps_its_own(self):
        pid = self._run_elsewhere()
        (root,) = self._roots()
        self._pass()
        self.assertTrue((root / "ssh_key").exists(), "a live run lost its key")
        self._kill(pid)
        self.assertTrue((root / "ssh_key").exists())
        self._pass()
        self.assertEqual(self._roots(), [])

    def test_a_run_of_this_process_keeps_its_directory(self):
        seen = []

        def during(root):
            """Sweep while the playbook runs."""
            self._pass()
            seen.append(Path(root, "ssh_key").exists())

        self._run(during)
        self.assertEqual(seen, [True])
        self.assertEqual(self._roots(), [])

    def test_the_next_run_removes_what_a_killed_one_left(self):
        self._kill(self._run_elsewhere())
        (left,) = self._roots()
        seen = []
        self._run(lambda root: seen.append((left.exists(), Path(root).exists())))
        self.assertEqual(seen, [(False, True)])

    def test_a_playbook_that_outlives_its_process_keeps_the_directory(self):
        self._kill(self._run_elsewhere())
        (root,) = self._roots()
        playbook = subprocess.Popen([
            sys.executable, "-c", "import time; time.sleep(120)",
            f"{root}/inventory/hosts.yml",
        ])
        self.addCleanup(playbook.wait)
        self.addCleanup(playbook.kill)
        self._pass()
        self.assertTrue((root / "ssh_key").exists())
        playbook.kill()
        playbook.wait()
        self._pass()
        self.assertEqual(self._roots(), [])

    def test_a_directory_without_a_mark_goes_after_a_day(self):
        """One made before this version, or cut between its two steps."""
        recent, old = self._leave(), self._leave(age=25 * 3600)
        self._pass()
        self.assertTrue(recent.exists())
        self.assertFalse(old.exists())

    def test_nothing_else_is_touched(self):
        """A link of that name, a file, and any other directory stay."""
        target = Path(self.tmp, "elsewhere")
        target.mkdir()
        (target / "data").write_text("x")
        link = Path(self.tmp, f"{PREFIX}link")
        link.symlink_to(target)
        plain = Path(self.tmp, f"{PREFIX}file")
        plain.write_text("x")
        self._pass()
        self.assertTrue((target / "data").exists())
        self.assertTrue(link.is_symlink())
        self.assertTrue(plain.exists())
