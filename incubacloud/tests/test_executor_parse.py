"""
Tier 1 — Pure-Python unit tests for executor parse_results() methods.

Tests use object.__new__() to bypass __init__ so no Odoo ORM is needed.
All ORM/SSH interaction is excluded from parse_results() by design.
"""
import subprocess
import tempfile
import unittest
from pathlib import Path

from odoo.tests.common import BaseCase

from unittest.mock import MagicMock, patch


def _make_executor(executor_class):
    """Create an executor instance without calling __init__ or SSH setup."""
    executor = object.__new__(executor_class)
    executor.job = MagicMock()
    executor._log_buffer = []
    return executor


# ── InstanceHealthExecutor.parse_results ──────────────────────────────────────

class TestInstanceHealthParseResults(BaseCase):

    def setUp(self):
        from odoo.addons.incubacloud.models.instance_health_executor import InstanceHealthExecutor
        self.executor = _make_executor(InstanceHealthExecutor)
        # A cycle of the cron's: no ``state_only`` in its payload (a
        # MagicMock's would read as one, and ask for two readings only).
        self.executor.job.payload = {}
        # ``get_commands`` asks the ORM when the last job that stopped
        # the database ended; there is no ORM here, and no such job.
        self.startPatcher(patch.object(
            InstanceHealthExecutor, "_stop_jobs_tail_end",
            autospec=True, return_value=None,
        ))

    def _results(self, *, container_state="", cpu_mem="0.0\t0.0",
                 http="exit:0", error_lines=""):
        return {
            "container_state":   {"stdout": container_state},
            "cpu_mem_snapshot":  {"stdout": cpu_mem},
            "http_health":       {"stdout": http},
            "error_lines":       {"stdout": error_lines},
        }

    def _instance(self):
        """A strict stand-in for the probed instance, never probed before.

        Production-like: no gatekeeper, so ``get_commands`` adds no
        reading of odoo's network.
        """
        from odoo.addons.incubacloud.models.cloud_instance import CloudInstance
        inst = MagicMock(spec=CloudInstance)
        inst.last_health_check = False
        inst.expected_services.return_value = ["odoo", "db"]
        return inst

    def test_returns_empty_list_always(self):
        """parse_results never hard-fails — always returns []."""
        errors = self.executor.parse_results(self._results())
        self.assertEqual(errors, [])

    def test_container_running_when_odoo_running(self):
        results = self._results(container_state="odoo\trunning\ndb\trunning")
        self.executor.parse_results(results)
        self.assertTrue(self.executor._container_running)

    def test_container_not_running_when_odoo_exited(self):
        results = self._results(container_state="odoo\texited\ndb\trunning")
        self.executor.parse_results(results)
        self.assertFalse(self.executor._container_running)

    def test_container_not_running_when_odoo_absent(self):
        results = self._results(container_state="db\trunning")
        self.executor.parse_results(results)
        self.assertFalse(self.executor._container_running)

    def test_container_running_case_insensitive(self):
        results = self._results(container_state="odoo\tRunning")
        self.executor.parse_results(results)
        self.assertTrue(self.executor._container_running)

    def test_cpu_current_parsed(self):
        results = self._results(cpu_mem="42.5\t30.0")
        self.executor.parse_results(results)
        self.assertAlmostEqual(self.executor._cpu_current, 42.5)

    def test_mem_current_parsed(self):
        results = self._results(cpu_mem="10.0\t88.3")
        self.executor.parse_results(results)
        self.assertAlmostEqual(self.executor._mem_current, 88.3)

    def test_cpu_mem_defaults_to_zero_on_bad_data(self):
        results = self._results(cpu_mem="bad\tdata")
        self.executor.parse_results(results)
        self.assertEqual(self.executor._cpu_current, 0.0)
        self.assertEqual(self.executor._mem_current, 0.0)

    def test_cpu_mem_missing_key_defaults_to_zero(self):
        results = self._results()
        results.pop("cpu_mem_snapshot")
        self.executor.parse_results(results)
        self.assertEqual(self.executor._cpu_current, 0.0)
        self.assertEqual(self.executor._mem_current, 0.0)

    def test_http_ok_when_exit_zero(self):
        results = self._results(http="exit:0")
        self.executor.parse_results(results)
        self.assertTrue(self.executor._http_ok)

    def test_http_not_ok_when_exit_nonzero(self):
        results = self._results(http="exit:1")
        self.executor.parse_results(results)
        self.assertFalse(self.executor._http_ok)

    def _probe_http(self, version, answer, status=0):
        """Run the ``http_health`` step of *version* against a stub docker.

        :param str version: the instance's series
        :param str answer: what curl prints inside the container
        :param int status: curl's exit status
        :return: whether the probe read Odoo as answering, and the
            arguments docker got
        :rtype: tuple
        """
        inst = self._instance()
        inst.odoo_version = version
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp, "docker")
            stub.write_text(
                '#!/bin/sh\nprintf "%s\\n" "$*" >> "$STUB_CALLS"\n'
                'printf "%s" "$STUB_ANSWER"\nexit "$STUB_STATUS"\n',
            )
            stub.chmod(0o755)
            with patch.object(
                type(self.executor), "_inst", autospec=True, return_value=inst,
            ), patch.object(
                type(self.executor), "_inst_dir", autospec=True, return_value=tmp,
            ):
                command = dict(self.executor.get_commands())["http_health"]
            done = subprocess.run(  # noqa: S603
                ["/bin/sh", "-c", command], capture_output=True, text=True,
                check=False, timeout=30, env={
                    "PATH": f"{tmp}:/usr/bin:/bin", "STUB_ANSWER": answer,
                    "STUB_STATUS": str(status), "STUB_CALLS": f"{tmp}/calls",
                },
            )
            calls = Path(tmp, "calls").read_text()
        self.executor.parse_results(self._results(http=done.stdout))
        return self.executor._http_ok, calls

    def test_every_health_probe_has_its_request(self):
        """A probe a card may name and the health check cannot send would
        fail the check of every instance of that series."""
        from odoo.addons.incubacloud.models._odoo_versions import HEALTH_PROBES
        from odoo.addons.incubacloud.models.instance_health_executor import (
            _HTTP_HEALTH,
        )
        self.assertEqual(set(_HTTP_HEALTH), set(HEALTH_PROBES))

    def test_http_asks_web_health_where_the_series_has_it(self):
        ok, calls = self._probe_http("15.0", '{"status": "pass"}')
        self.assertTrue(ok)
        self.assertIn("http://localhost:8069/web/health", calls)
        self.assertNotIn("version_info", calls)
        self.assertFalse(self._probe_http("19.0", "", status=22)[0])

    def test_http_asks_version_info_before_fifteen(self):
        """``/web/health`` is a 404 up to 14.0: every probe of those series
        failed, and the second one raised ``instance_unresponsive``."""
        for version in ("8.0", "14.0"):
            with self.subTest(version=version):
                ok, calls = self._probe_http(
                    version, '{"result": {"server_version": "%s"}}' % version,
                )
                self.assertTrue(ok)
                self.assertIn("/web/webclient/version_info", calls)
                self.assertNotIn("/web/health", calls)

    def test_http_before_fifteen_counts_only_odoo_s_own_answer(self):
        """A 502 (curl's 22), a refused connection (7), and a 200 that is
        an error of JSON-RPC or a page of something else are not Odoo
        answering."""
        for answer, status in (
            ("", 22), ("", 7), ("", 0),
            ('{"jsonrpc": "2.0", "error": {"code": 200}}', 0),
            ("<html>Bad Gateway</html>", 0),
        ):
            with self.subTest(answer=answer, status=status):
                self.assertFalse(self._probe_http("14.0", answer, status)[0])

    def test_http_not_ok_when_empty(self):
        results = self._results(http="")
        self.executor.parse_results(results)
        self.assertFalse(self.executor._http_ok)

    def test_error_lines_empty_yields_no_groups(self):
        results = self._results(error_lines="")
        self.executor.parse_results(results)
        self.assertEqual(self.executor._error_groups, [])
        self.assertEqual(self.executor._error_total, 0)

    def test_error_lines_single_line_yields_one_group(self):
        line = "2026-05-17 18:30:21,415 1 ERROR devel odoo.http: boom"
        self.executor.parse_results(self._results(error_lines=line))
        self.assertEqual(len(self.executor._error_groups), 1)
        self.assertEqual(self.executor._error_total, 1)
        self.assertEqual(self.executor._error_groups[0]['count'], 1)

    def test_error_lines_dedupe_identical_messages(self):
        line = "2026-05-17 18:30:21,415 1 ERROR devel odoo.http: boom"
        # Same message at three different timestamps + PIDs → one group.
        blob = "\n".join([
            line,
            "2026-05-17 18:30:22,415 2 ERROR devel odoo.http: boom",
            "2026-05-17 18:30:23,415 99 ERROR devel odoo.http: boom",
        ])
        self.executor.parse_results(self._results(error_lines=blob))
        self.assertEqual(len(self.executor._error_groups), 1)
        self.assertEqual(self.executor._error_groups[0]['count'], 3)
        self.assertEqual(self.executor._error_total, 3)

    def test_error_lines_dedupe_masks_numeric_ids(self):
        """Same error template with different record ids should fold together."""
        blob = "\n".join([
            "2026-05-17 18:30:21,415 1 ERROR devel mod.x: Record 42 not found",
            "2026-05-17 18:30:22,415 1 ERROR devel mod.x: Record 9123 not found",
            "2026-05-17 18:30:23,415 1 ERROR devel mod.x: Record 5500001 not found",
        ])
        self.executor.parse_results(self._results(error_lines=blob))
        self.assertEqual(len(self.executor._error_groups), 1)
        self.assertEqual(self.executor._error_groups[0]['count'], 3)

    def test_error_lines_multiple_distinct_groups(self):
        blob = "\n".join([
            "2026-05-17 18:30:21,415 1 ERROR devel mod.a: boom",
            "2026-05-17 18:30:22,415 1 ERROR devel mod.a: boom",
            "2026-05-17 18:30:23,415 1 ERROR devel mod.b: kaboom",
        ])
        self.executor.parse_results(self._results(error_lines=blob))
        self.assertEqual(len(self.executor._error_groups), 2)
        # Sorted by count desc → mod.a (2) first.
        self.assertEqual(self.executor._error_groups[0]['count'], 2)
        self.assertEqual(self.executor._error_groups[1]['count'], 1)
        self.assertEqual(self.executor._error_total, 3)

    def test_error_lines_samples_capped_per_group(self):
        line = "2026-05-17 18:30:21,415 1 ERROR devel odoo.http: boom"
        # Send 10 identical lines — samples should be capped to 3 (the
        # executor's _ERROR_SAMPLE_PER_GRP constant).
        blob = "\n".join([line] * 10)
        self.executor.parse_results(self._results(error_lines=blob))
        self.assertEqual(self.executor._error_groups[0]['count'], 10)
        self.assertLessEqual(len(self.executor._error_groups[0]['samples']), 3)

    def test_empty_results_dict_uses_defaults(self):
        self.executor.parse_results({})
        self.assertFalse(self.executor._container_running)
        self.assertEqual(self.executor._cpu_current, 0.0)
        self.assertEqual(self.executor._mem_current, 0.0)
        self.assertFalse(self.executor._http_ok)
        self.assertEqual(self.executor._error_groups, [])
        self.assertEqual(self.executor._error_total, 0)

    def test_parse_results_short_circuits_when_skipped(self):
        """When the cycle was skipped (intrusive job active), parse_results
        returns immediately without computing any health fields."""
        self.executor._skipped = True
        errors = self.executor.parse_results({"noop": {"stdout": ""}})
        self.assertEqual(errors, [])
        # No health state should have been computed.
        self.assertFalse(hasattr(self.executor, '_cpu_current'))
        self.assertFalse(hasattr(self.executor, '_error_groups'))

    def test_duplicate_service_lines_prefer_running(self):
        """``ps -a`` may list a stale one-off ``run`` container next to
        the live one under the same service name; a running container
        must win regardless of line order."""
        for state_out in (
            "odoo\texited\nodoo\trunning",
            "odoo\trunning\nodoo\texited",
        ):
            self.executor.parse_results(self._results(
                container_state=state_out + "\ndb\trunning",
            ))
            self.assertTrue(
                self.executor._container_running,
                f"odoo must count as running for {state_out!r}",
            )

    def test_container_state_command_includes_stopped(self):
        """``-a`` is what tells a slept container apart from a pruned
        one — without it both present as 'no line for the service'."""
        self.executor._skipped = False
        inst = self._instance()
        self.executor._inst = MagicMock(return_value=inst)
        self.executor._inst_dir = MagicMock(return_value="~/foo/bar")
        cmds = dict(self.executor.get_commands())
        self.assertIn("docker compose ps -a", cmds["container_state"])

    def test_container_state_command_leaves_one_offs_out(self):
        """From compose 2.29 on ``ps -a`` lists a one-off under its
        service's name: a running ``odoo shell`` passed for a stopped
        odoo, its failing healthcheck for an unhealthy one. The listing
        keeps the stack's own containers by their oneoff label."""
        from odoo.addons.incubacloud.models.abstract_executor import NOT_ONEOFF
        self.executor._skipped = False
        inst = self._instance()
        self.executor._inst = lambda: inst
        self.executor._inst_dir = lambda _inst: "~/foo/bar"
        cmd = dict(self.executor.get_commands())["container_state"]
        self.assertIn(NOT_ONEOFF, cmd)
        self.assertNotIn("--format", cmd)

    def test_error_lines_command_anchors_and_strips_ansi(self):
        """The shell command for the error_lines step must:

        1. Anchor the ERROR keyword to the Odoo log-level field via
           ``grep -aP`` with a strict PCRE — otherwise INFO/DEBUG lines
           that happen to contain the substring "ERROR" (notably asyncssh
           logging the very command this step runs) are harvested as if
           they were errors and trigger a self-referential alert loop.
        2. Cover ``CRITICAL`` in addition to ``ERROR`` — a worker crash
           logs CRITICAL and would otherwise be missed.
        3. Strip ANSI color codes from output via ``sed`` so the samples
           stored in the alert payload render as plain text.
        """
        self.executor._skipped = False
        inst = self._instance()
        self.executor._inst = MagicMock(return_value=inst)
        self.executor._inst_dir = MagicMock(return_value="~/foo/bar")
        cmds = dict(self.executor.get_commands())
        error_cmd = cmds["error_lines"]
        self.assertIn("grep -aP", error_cmd)
        self.assertIn("(ERROR|CRITICAL)", error_cmd)
        self.assertIn("sed -E", error_cmd)
        self.assertIn(r"\x1b\[[0-9;]*m", error_cmd)


# ── InstanceHealthExecutor pure helpers ───────────────────────────────────────

class TestInstanceHealthFingerprint(BaseCase):
    """Direct coverage for ``_fingerprint`` — the function that maps a
    raw Odoo log line to a dedupe key. Going through parse_results
    exercises it indirectly; these tests pin the contract explicitly so
    a regression on the regex does not silently break grouping.
    """

    def setUp(self):
        from odoo.addons.incubacloud.models.instance_health_executor import InstanceHealthExecutor
        self.executor = _make_executor(InstanceHealthExecutor)

    def test_strips_odoo_log_prefix(self):
        fp = self.executor._fingerprint(
            "2026-05-17 18:30:21,415 1 ERROR devel mod.x: boom"
        )
        self.assertFalse(fp.startswith("2026"))
        self.assertIn("ERROR devel mod.x: boom", fp)

    def test_masks_pointer_like_hex(self):
        fp = self.executor._fingerprint(
            "ERROR foo: at address 0xdeadbeef in handler"
        )
        self.assertIn("<HEX>", fp)
        self.assertNotIn("0xdeadbeef", fp)

    def test_masks_digit_runs(self):
        fp_short = self.executor._fingerprint("ERROR foo: record 42 missing")
        fp_long  = self.executor._fingerprint("ERROR foo: record 999999 missing")
        self.assertEqual(fp_short, fp_long)
        self.assertIn("<N>", fp_short)

    def test_truncates_to_max_length(self):
        long_msg = "ERROR foo: " + ("x" * 500)
        fp = self.executor._fingerprint(long_msg)
        # _FINGERPRINT_MAX_LEN is 160 — anything beyond is dropped.
        self.assertLessEqual(len(fp), 160)


class TestInstanceHealthBlockingJobs(BaseCase):
    """Coverage for ``_is_blocked_by_active_job`` — the gate that skips
    the entire health pass when an intrusive job is running on the same
    instance. Mocks the ``cloud.job`` model directly; full ORM-level
    integration belongs in a Tier-2 test if/when one is added.
    """

    def setUp(self):
        from odoo.api import Environment
        from odoo.addons.incubacloud.models.cloud_job import CloudJob
        from odoo.addons.incubacloud.models.instance_health_executor import InstanceHealthExecutor
        self.executor = _make_executor(InstanceHealthExecutor)
        # Mock job + instance + env
        self.executor.job = MagicMock(spec=CloudJob)
        self.executor.job.id = 42
        self.executor.job.instance_id.id = 7
        self.JobModel = MagicMock(spec=CloudJob)
        self.JobModel._active_states = ['pending', 'enqueued', 'started']
        # What addons add to the probe's own list (none here).
        self.JobModel._get_health_blocking_job_types.return_value = set()
        # Nor host jobs that stop the instance.
        self.JobModel._get_health_blocking_host_job_types.return_value = set()
        # __getitem__ on env yields the model
        self.executor.env = MagicMock(spec=Environment)
        self.executor.env.__getitem__.return_value = self.JobModel

    def test_blocked_when_intrusive_job_active(self):
        self.JobModel.search_count.return_value = 1
        self.assertTrue(self.executor._is_blocked_by_active_job())
        # Verify the search domain includes the right job_type codes.
        domain = self.JobModel.search_count.call_args[0][0]
        domain_dict = {tup[0]: tup for tup in domain if isinstance(tup, tuple)}
        self.assertIn('job_type_id.code', domain_dict)
        codes = domain_dict['job_type_id.code'][2]
        self.assertIn('deploy_instance', codes)
        self.assertIn('rebuild_instance', codes)
        self.assertIn('full_setup', codes)
        self.assertIn('restore_instance', codes)

    def test_not_blocked_when_no_active_job(self):
        self.JobModel.search_count.return_value = 0
        self.assertFalse(self.executor._is_blocked_by_active_job())

    def test_not_blocked_when_instance_missing(self):
        self.executor.job.instance_id = False
        self.assertFalse(self.executor._is_blocked_by_active_job())
        # search_count must not have been called when there's no instance.
        self.JobModel.search_count.assert_not_called()

    def test_excludes_own_job_id_from_search(self):
        self.JobModel.search_count.return_value = 0
        self.executor._is_blocked_by_active_job()
        domain = self.JobModel.search_count.call_args[0][0]
        # ('id', '!=', 42) must be in the domain — otherwise the executor
        # would always block itself.
        self.assertIn(('id', '!=', 42), domain)


# ── Default (base) parse_results is fail-closed ────────────────────────────────

class TestDefaultParseResultsFailClosed(BaseCase):
    """The base AbstractExecutor.parse_results must fail-closed.

    The lifecycle executors (start/stop/restart/delete_*) leave their
    success to the base default (start and restart only take compose_op's
    "ran, not checked" exit out first). It must flag any non-zero exit as
    an error; otherwise a failed ``docker compose up -d`` would report the
    job done and leave the instance state falsely 'ok'.
    """

    def setUp(self):
        from odoo.addons.incubacloud.models.start_instance_executor import (
            StartInstanceExecutor,
        )
        self.executor = _make_executor(StartInstanceExecutor)

    def test_all_zero_exit_returns_no_errors(self):
        results = {"Start": {"exit_status": 0, "stdout": ""}}
        self.assertEqual(self.executor.parse_results(results), [])

    def test_nonzero_exit_returns_error(self):
        results = {"Start": {"exit_status": 1, "stdout": ""}}
        errors = self.executor.parse_results(results)
        self.assertEqual(len(errors), 1)
        self.assertIn("Start", errors[0])

    def test_missing_exit_status_treated_as_failure(self):
        # A step with no recorded exit_status must not pass silently.
        results = {"Start": {"stdout": ""}}
        self.assertEqual(len(self.executor.parse_results(results)), 1)
