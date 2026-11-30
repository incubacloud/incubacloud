"""Full Setup installs a server's tools apart from the request that runs it.

«Install host tools» installs Docker and the packages of a new server:
seconds on a server set up before, minutes on a new one (106 s measured,
more with a slow mirror). On Odoo.sh a request is cut at 900 s, so the
step runs apart on the server (``detached_step.sh``) and the job parks
around it, as the rebuild's build does (phase 3, cut 6, 12-nov-2026). The
other steps are short and stay attached, with the options they had.

A server that lacks a tool the script needs (79) runs the step attached,
as before, and the job log says why. Attached, the request cuts it at
``limit_time_real``: the install then waits for apt no longer than
``ATTACHED_APT_WAIT_SHARE`` of what a step in the request may take
(30-nov-2026). What the closing hooks read that
``before_execute`` set (the certificates retired from the store) is kept
for an attempt that takes the job up after a park.
"""
import asyncio
import json

from unittest.mock import AsyncMock, MagicMock, patch

from odoo.tests.common import TransactionCase

from ..models import full_setup_executor as full_setup_module
from ..models.abstract_executor import DETACHED_EXIT_MISSING_TOOLS
from ..models.full_setup_executor import FullSetupExecutor
from ..models.transport import CommandResult, SSHTransport
from ._transport import take_the_tar

_INSTALL = "Install host tools"


class _FullSetupCase(TransactionCase):
    """A host and a Full Setup job of it, dispatched to queue_job."""

    def setUp(self):
        """The host, the job and its queue job."""
        super().setUp()
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        self.host = self.env["cloud.host"].create({
            "name": "fs-apart-host",
            "ip_address": "192.0.2.93",
            "user": "ubuntu",
            "wildcard_domain": "fs-apart.example.com",
        })
        job_type = self.env["cloud.job.type"].search(
            [("code", "=", "full_setup")], limit=1,
        )
        qjob = self.env["queue.job"].sudo().create({
            "uuid": "fs-apart-qj",
            "name": "full setup",
            "state": "started",
            "method_name": "execute",
            "model_name": "cloud.job",
            "func_string": "execute()",
        })
        self.job = self.env["cloud.job"].sudo().create({
            "host_id": self.host.id,
            "job_type_id": job_type.id,
            "name": "Full Setup",
            "queue_job_uuid": qjob.uuid,
            "queue_job_id": qjob.id,
        })
        self.env.flush_all()

    def _executor(self):
        """Return core's Full Setup executor of the job."""
        return FullSetupExecutor(self.job, self.host, sleep_interval=0.05)

    def _limit(self, seconds):
        """Patch the server's ``limit_time_real`` for the rest of the test.

        :param int seconds: the limit; 0 for none
        """
        patcher = patch.object(
            full_setup_module, "config", {"limit_time_real": seconds},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _log(self):
        """The job's log, as one text."""
        return "\n".join(self.env["cloud.job.log.chunk"].search(
            [("job_id", "=", self.job.id)], order="id",
        ).mapped("content"))


class TestFullSetupInstallsItsToolsApart(_FullSetupCase):
    """Which step runs apart, with which options."""

    def test_only_the_install_runs_apart(self):
        """«Install host tools» marked, with no cap of its own (3600 s as
        attached); every other step keeps the options it had."""
        self._limit(0)
        options = {
            item[0]: (item[2] if len(item) == 3 else {})
            for item in self._executor().get_commands()
        }
        self.assertEqual(options.pop(_INSTALL), {"detached": True})
        self.assertFalse([
            label for label, opts in options.items() if opts.get("detached")
        ])

    def test_attached_its_waits_for_apt_end_before_the_request(self):
        """Run in the request, the install's waits for the upgrade and for
        apt's locks are half of what a step there may take each (0.4 ×
        ``limit_time_real``), not the 2400 s and 1800 s it has apart: 180 s
        on Odoo.sh's 900, 240 s with our production's 1200."""
        for limit, wait in ((900, 180), (1200, 240)):
            with self.subTest(limit=limit):
                self._limit(limit)
                plan = self._executor().get_commands()
                command, opts = next(
                    (item[1], item[2]) for item in plan if item[0] == _INSTALL
                )
                attached = opts["attached_command"]
                self.assertTrue(opts["detached"])
                self.assertIn(f"IC_APT_UPGRADE_WAIT={wait} ", attached)
                self.assertIn(f"IC_APT_LOCK_TIMEOUT={wait} ", attached)
                self.assertTrue(attached.endswith(command), attached)
                self.assertNotIn("IC_APT_", command)

    def test_a_server_without_a_tool_runs_it_attached_and_says_why(self):
        """79: the install runs in the request, with the waits for apt
        that fit in it, and the log names the tools the server lacks."""
        self._limit(900)
        executor = self._executor()
        plan = executor.get_commands()
        install = next(item[2] for item in plan if item[0] == _INSTALL)[
            "attached_command"
        ]
        self.assertIn("IC_APT_UPGRADE_WAIT=180 ", install)

        async def _run(command, timeout=3600):
            """The server's answers: 79 to the start, nothing else."""
            if "detached_step.sh start" in command:
                return CommandResult(
                    "[incubacloud] ERROR: this server lacks pgrep pkill:"
                    " the step cannot run apart",
                    DETACHED_EXIT_MISSING_TOOLS,
                )
            return CommandResult("", 0)

        transport = MagicMock(spec=SSHTransport)
        take_the_tar(transport)
        transport.run.side_effect = _run
        transport.execute = AsyncMock(return_value=CommandResult("ok", 0))
        transport.upload_text_files = AsyncMock()

        async def _go():
            """The step loop, then the staging removed as a run removes it."""
            try:
                return await executor._run_steps(transport, plan)
            finally:
                await executor._discard_staging(transport)

        results, _skipped = asyncio.run(_go())
        install_result = dict(results[_INSTALL])
        # What the step took (``seconds``) is not compared.
        install_result.pop("seconds", None)
        self.assertEqual(install_result, {"stdout": "ok", "exit_status": 0})
        self.assertIn(
            install, [call.args[0] for call in transport.execute.await_args_list],
        )
        self.assertTrue(executor._detached_attached)
        executor._flush_logs()
        log = self._log()
        self.assertIn("lacks pgrep pkill", log)
        self.assertIn(f"'{_INSTALL}' runs attached", log)


class TestFullSetupResumed(_FullSetupCase):
    """An attempt that takes the job up after a park reads what the first set."""

    def test_the_certificates_retired_are_carried(self):
        """``parse_results`` checks the store read back for the names the
        first attempt retired, which only its ``before_execute`` knew."""
        first = self._executor()
        first._acme_retired = ("old.fs-apart.example.com",)
        row = self.env["cloud.job.checkpoint"].sudo().create({
            "job_id": self.job.id,
            "queue_job_uuid": self.job.queue_job_uuid,
            "host_id": self.host.id,
            "next_index": 3,
            "parked": True,
            "data": json.dumps({"plan": [], "carried": first._carried_state()}),
        })
        again = self._executor()
        again._adopt_checkpoint(row)
        self.assertEqual(list(again._acme_retired), ["old.fs-apart.example.com"])
        self.assertTrue(again._acme_prune_errors({}))


class TestFullSetupStopsWithoutDocker(_FullSetupCase):
    """A server the install left without Docker is not taken any further.

    unattended-upgrades held dpkg's lock right after hardening, Docker's
    installer failed, and the run went on to the proxy, which failed with
    127, with every step after it (QA, a server bought at OVH, 28-nov-2026).
    """

    def _run_plan(self, has_docker):
        """Run the Full Setup's steps on a server whose install fails.

        The install runs attached (the server answers 79 to the start).

        :param bool has_docker: whether the server has Docker all the same
        :return: the executor, and ``(results, skipped)`` of ``_run_steps``
        """
        executor = self._executor()
        plan = executor.get_commands()

        async def _run(command, timeout=3600):
            """The server's answers: 79 to the start, nothing else."""
            if "detached_step.sh start" in command:
                return CommandResult("", DETACHED_EXIT_MISSING_TOOLS)
            return CommandResult("", 0)

        async def _execute(command, *args, **kwargs):
            """The install fails; without Docker, whatever asks for it too."""
            if "full_setup_install.sh" in command:
                return CommandResult("", 1)
            if "docker" in command and not has_docker:
                if "FAILED" in command:
                    return CommandResult("FAILED", 0)
                return CommandResult("", 127)
            return CommandResult("ok", 0)

        transport = MagicMock(spec=SSHTransport)
        take_the_tar(transport)
        transport.run.side_effect = _run
        transport.execute = AsyncMock(side_effect=_execute)
        transport.upload_text_files = AsyncMock()

        async def _go():
            """The step loop, then the staging removed as a run removes it."""
            try:
                return await executor._run_steps(transport, plan)
            finally:
                await executor._discard_staging(transport)

        return executor, asyncio.run(_go())

    def test_the_run_stops_before_the_proxy(self):
        """The Docker check stops it: nothing of Traefik's runs, and the
        tools it lacks are the job's errors."""
        executor, (results, skipped) = self._run_plan(has_docker=False)
        self.assertIn("Start Traefik", skipped)
        self.assertNotIn("Start Traefik", results)
        self.assertNotIn("Create traefik directory", results)
        for label in ("Verify docker", "Verify compose", "Verify zip"):
            with self.subTest(label=label):
                self.assertIn(label, results)
        results["check:os"]["stdout"] = "Linux"
        results["check:disk"]["stdout"] = str(100 * 1024 ** 3)
        errors = executor._outcome_errors(results, skipped)
        self.assertIn("docker installation failed", errors)
        self.assertIn("compose installation failed", errors)

    def test_a_server_with_docker_goes_on_to_the_proxy(self):
        """An install that failed elsewhere (a third-party apt source, say)
        still updates the proxy of a server that has Docker, as before."""
        _executor, (results, skipped) = self._run_plan(has_docker=True)
        self.assertEqual(skipped, [])
        self.assertIn("Start Traefik", results)
