"""The move between hosts that freezes, verifies, measures and may wait.

``test_cloud_instance_move`` pins the chain's order; here each new step
does what it promises: the deploy builds no database and leaves
unstarted what carries the routers, the quiet check
postpones a busy instance without stopping it, the fingerprint and the
restore compare what crossed, the stop and the cutover measure the cut,
the old copy is frozen, gives its networks back and is removed later,
the rollback hook hears why
the move did not happen, a moving instance counts on both hosts, and a
priority weighs a stack against its neighbours.
"""
import asyncio
import os
import shlex
import subprocess
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, create_autospec, patch

import yaml

from odoo import fields
from odoo.tests.common import BaseCase, TransactionCase
from odoo.tools.misc import file_path

from ..models._running_heads import LABEL_RUNNING_HEADS
from ..models.abstract_executor import (
    CANCELLED_WHILE_RUNNING,
    COMPOSE_OP_EXIT_SHARED_PROJECT,
    JobCancelled,
    JobRefused,
)
from ..models.delete_instance_executor import (
    PROJECT_CHECK_LABEL,
    SHARED_PROJECT_ALERT_CODE,
)
from ..models.deploy_instance_executor import DeployInstanceExecutor, _half_memory
from ..models.move_steps_executor import parse_fingerprint
from ..models.registry import executor_registry
from ..models.restore_instance_executor import RestoreInstanceExecutor
from ..models.move_cutover_executor import reduce_cut_parts
from ..models.transport import CommandResult, SSHTransport
from ._template import pin_template
from .test_executor_features import _make_deploy_executor

#: The cutover's step that starts the destination's ``backup`` container
#: (``move_cutover_executor.LABEL_START_BACKUP``).
LABEL_START_BACKUP = "Start backup"

_SKIPPED = (
    "Start database", "Initialize database",
    "Initialize module checksums", "Replace the default admin password",
    "Set system parameters",
)


class _MoveCase(TransactionCase):
    """A deployed instance on one host, a second host to move it to."""

    def setUp(self):
        super().setUp()
        self.project = self.env["cloud.project"].create({"name": "v2-proj"})
        hosts = [
            self.env["cloud.host"].create({
                "name": name, "ip_address": ip, "port": 22, "user": "root",
                "login_type": "ssh_key", "wildcard_domain": f"{name}.example.com",
                "status": "compatible", "traefik_deployed": True,
            })
            for name, ip in (("v2-src", "192.0.2.71"), ("v2-tgt", "192.0.2.72"),
                             ("v2-third", "192.0.2.73"))
        ]
        self.source, self.target, self.third = hosts
        self.inst = self.env["cloud.instance"].create({
            "name": "v2-movable", "project_id": self.project.id,
            "environment": "production", "host_id": self.source.id,
            "state": "deployed",
        })
        self.Job = self.env["cloud.job"]

    def _job(self, code, host, payload=None, state=None, inst=None):
        """Create a *code* job on *host* for the instance, as the queue would."""
        job = self.Job.create({
            "name": code, "host_id": host.id,
            "instance_id": (inst or self.inst).id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", code)], limit=1,
            ).id,
            "payload": payload or False,
        })
        if state:
            job.write({"state": state})
        return job

    def _executor(self, job):
        """The executor the runner builds for *job*."""
        return executor_registry.get(job.job_type_id.code)(job, job.host_id)

    def _chain(self, **options):
        """Move the instance to the target; return the chain's jobs, in order."""
        self.inst.move_to_host(self.target, move_options=options or None)
        return self.inst._get_move_chain_jobs()

    def _step(self, chain, code):
        """The first step of *chain* of type *code*."""
        return chain.filtered(lambda j: j.job_type_id.code == code)[:1]

    def _running(self, chain, code):
        """Make *chain* look dispatched, with its *code* step running.

        :return: that step
        """
        chain.write({"state": "wait_dependencies"})
        step = self._step(chain, code)
        step.write({"state": "started"})
        return step


class TestDeployForAMove(TransactionCase):
    """The destination is built without a database of its own."""

    def test_a_moves_deploy_builds_no_database(self):
        labels = [
            c[0] for c in
            _make_deploy_executor(move_origin_host_id=7).get_commands()
        ]
        for label in _SKIPPED:
            self.assertNotIn(label, labels)
        self.assertIn("Pull images", labels)
        self.assertIn("Start instance", labels)

    def test_a_deploy_outside_a_move_keeps_every_step(self):
        labels = [c[0] for c in _make_deploy_executor().get_commands()]
        for label in (*_SKIPPED, "Pull images", "Start instance"):
            self.assertIn(label, labels)

    def _start(self, services=None, **inst):
        """The command of «Start instance» in a deploy.

        :param tuple services: what the stack renders, when given
        :param inst: the instance's fields (``move_origin_host_id``)
        :return: the command
        :rtype: str
        """
        executor = _make_deploy_executor(**inst)
        if services is not None:
            executor._prod_services = lambda: services
        return dict(c[:2] for c in executor.get_commands())["Start instance"]

    def _held(self, services):
        """What «Start instance» of a move's destination leaves unstarted.

        :param tuple services: what the stack renders
        :return: the services after the directory, or None when the
            step is not ``move_steps.sh start-destination``
        :rtype: list | None
        """
        argv = shlex.split(self._start(services, move_origin_host_id=7))
        if not (len(argv) > 3 and argv[1].endswith("/move_steps.sh")
                and argv[2] == "start-destination"):
            return None
        self.assertEqual(argv[3], "~/projects/test-inst")
        return argv[4:]

    def test_a_moves_destination_starts_all_but_odoo(self):
        """Traefik sees no router of a container that never ran: the
        destination asks for no certificate while its name still points
        at the source. The restore starts ``odoo`` within the cut."""
        self.assertEqual(self._held(("odoo", "db", "smtp", "backup")), ["odoo"])

    def test_with_a_gatekeeper_it_holds_the_gatekeeper_too(self):
        """Template v10's gatekeeper carries a staging's routers."""
        self.assertEqual(
            self._held(("odoo", "db", "smtp", "gatekeeper")),
            ["odoo", "gatekeeper"],
        )

    def test_with_the_old_sidecar_it_holds_the_sidecar_too(self):
        """``odoo_net_setup`` depends on ``odoo``: started, it would
        start ``odoo`` with it."""
        self.assertEqual(
            self._held(("odoo", "db", "smtp", "proxy_general", "odoo_net_setup")),
            ["odoo", "odoo_net_setup"],
        )

    def test_a_deploy_outside_a_move_starts_the_whole_stack(self):
        """Its own names point at it: nothing to hold back."""
        self.assertEqual(
            self._start(("odoo", "db", "smtp", "gatekeeper")),
            "cd ~/projects/test-inst && docker compose up -d",
        )


class TestQuietCheck(_MoveCase):

    def _postponed_outcome(self):
        """What the postponement's cleanup will tell the hook, or None."""
        cleanup = self.Job.search([
            ("instance_id", "=", self.inst.id),
            ("job_type_id.code", "=", "move_rollback_cleanup"),
        ], order="id desc", limit=1)
        return (cleanup.payload or {}).get("move_outcome")

    def test_a_job_of_the_panel_running_postpones_the_move(self):
        chain = self._chain()
        check = self._running(chain, "move_quiet_check")
        other = self._job("rebuild_instance", self.source, state="started")
        asyncio.run(self._executor(check).on_success({}))
        # Nothing on its own row: its hook's cursor commits before the
        # job's transaction stores it done (test_move_own_job_row).
        self.assertFalse(check.result)
        # What waited of the chain is gone; the check itself goes on.
        rest = chain - check
        self.assertEqual(set(rest.mapped("state")), {"cancelled"})
        self.assertNotEqual(check.state, "cancelled")
        cleanup = self.Job.search([
            ("instance_id", "=", self.inst.id),
            ("job_type_id.code", "=", "move_rollback_cleanup"),
        ])
        self.assertEqual(cleanup.host_id, self.target)
        self.assertTrue(cleanup.payload["move_postponed"])
        self.assertEqual(cleanup.payload["move_outcome"], {
            "kind": "postponed", "reason": "busy",
            "detail": "1 jobs running", "job_id": check.id,
            "trigger": "manual",
        })
        # The source never stopped: nothing starts it, nothing alerts.
        self.assertFalse(self.Job.search([
            ("instance_id", "=", self.inst.id),
            ("job_type_id.code", "=", "start_instance"),
        ]))
        self.assertTrue(self.inst.move_rollback_in_progress)
        self.assertFalse(self.env["cloud.alert"].search([
            ("instance_id", "=", self.inst.id),
            ("code", "in", ("move_stuck", "job_failed")),
        ]))
        self.assertNotIn(other, chain)

    def test_the_watchdog_leaves_a_postponed_move_to_its_cleanup(self):
        chain = self._chain()
        check = self._running(chain, "move_quiet_check")
        other = self._job("rebuild_instance", self.source, state="started")
        asyncio.run(self._executor(check).on_success({}))
        # Only the cleanup is left to run.
        (other | check).write({"state": "done"})
        self.env["cloud.instance"].cron_recover_stuck_moves()
        self.assertTrue(self.inst.move_origin_host_id)
        self.assertFalse(self.env["cloud.alert"].search([
            ("instance_id", "=", self.inst.id), ("code", "=", "move_stuck"),
        ]))

    def test_a_postponed_moves_cleanup_tells_the_hook_why(self):
        chain = self._chain()
        check = self._running(chain, "move_quiet_check")
        self._job("rebuild_instance", self.source, state="started")
        asyncio.run(self._executor(check).on_success({}))
        cleanup = self.Job.search([
            ("instance_id", "=", self.inst.id),
            ("job_type_id.code", "=", "move_rollback_cleanup"),
        ])
        with patch.object(
            type(self.inst), "_on_move_rolled_back", autospec=True,
        ) as hook:
            asyncio.run(self._executor(cleanup).on_success({}))
        hook.assert_called_once()
        self.assertEqual(hook.call_args.kwargs["target_host"], self.target)
        self.assertEqual(hook.call_args.kwargs["outcome"]["kind"], "postponed")
        self.assertFalse(self.inst.move_origin_host_id)
        self.assertFalse(self.inst.move_rollback_in_progress)
        self.assertEqual(self.inst.host_id, self.source)

    def test_a_quiet_instance_lets_the_move_go_on(self):
        chain = self._chain()
        check = self._running(chain, "move_quiet_check")
        asyncio.run(self._executor(check).on_success({}))
        self.assertFalse(check.result)
        self.assertFalse(self.inst.move_rollback_in_progress)
        self.assertNotIn("cancelled", (chain - check).mapped("state"))

    def test_a_layers_count_inside_the_instance_postpones_too(self):
        chain = self._chain()
        check = self._running(chain, "move_quiet_check")
        results = {
            "Count what runs inside the instance": {
                "stdout": "2\n", "exit_status": 0,
            },
        }
        asyncio.run(self._executor(check).on_success(results))
        self.assertEqual(self._postponed_outcome()["detail"], "2 jobs running")

    def test_a_count_that_could_not_be_read_postpones_without_failing(self):
        """The source has not stopped: no failure, no watchdog, no pause."""
        chain = self._chain(trigger="window")
        check = self._running(chain, "move_quiet_check")
        executor = self._executor(check)
        for results in (
            {"Count what runs inside the instance": {
                "stdout": "", "exit_status": 1,
            }},
            {"Count what runs inside the instance": {
                "stdout": "ERROR: relation does not exist\n", "exit_status": 0,
            }},
        ):
            with self.subTest(results=results):
                self.assertEqual(executor.parse_results(results), [])
                self.assertEqual(executor._verdict(results)[0], "unknown")
        asyncio.run(executor.on_success({
            "Count what runs inside the instance": {
                "stdout": "", "exit_status": 1,
            },
        }))
        outcome = self._postponed_outcome()
        self.assertEqual(outcome["reason"], "unknown")
        self.assertEqual(outcome["trigger"], "window")
        self.assertIn("status 1", outcome["detail"])
        self.assertTrue(self.inst.move_rollback_in_progress)
        self.assertFalse(self.Job.search([
            ("instance_id", "=", self.inst.id),
            ("job_type_id.code", "=", "start_instance"),
        ]))

    def test_the_count_inside_runs_only_when_a_layer_gives_its_sql(self):
        chain = self._chain()
        check = self._running(chain, "move_quiet_check")
        (mark,) = self._executor(check).get_commands()
        self.assertEqual(mark[0], "Look for a rebuild left unapplied")
        with patch.object(
            type(self.inst), "_move_quiet_sql", autospec=True,
            return_value="SELECT 0;",
        ):
            (mark, step) = self._executor(check).get_commands()
        self.assertIn("rebuild.sh check-unapplied", mark[1])
        self.assertIn("move_steps.sh", step[1])
        self.assertIn("quiet", step[1])

    def test_a_rebuild_left_unapplied_postpones_the_move_before_the_source_stops(self):
        """#96, M1: the destination would come from that rebuild's
        configuration and its restore update the database to an untried
        image. Postponed, not failed: no alert, no pause, the source never
        stopped, and the hook hears why."""
        chain = self._chain(trigger="window")
        check = self._running(chain, "move_quiet_check")
        executor = self._executor(check)
        results = {"Look for a rebuild left unapplied": {
            "stdout": "IC_UNAPPLIED job=400 kind=build\n", "exit_status": 26,
        }}
        self.assertEqual(executor.parse_results(results), [])
        asyncio.run(executor.on_success(results))
        outcome = self._postponed_outcome()
        self.assertEqual(outcome["reason"], "unapplied")
        self.assertIn("rebuild #400", outcome["detail"])
        self.assertEqual(outcome["trigger"], "window")
        self.assertEqual(set((chain - check).mapped("state")), {"cancelled"})
        self.assertFalse(self.Job.search([
            ("instance_id", "=", self.inst.id),
            ("job_type_id.code", "=", "start_instance"),
        ]))
        self.assertFalse(self.env["cloud.alert"].search([
            ("instance_id", "=", self.inst.id),
            ("code", "in", ("move_stuck", "job_failed")),
        ]))

    def test_a_plan_changes_mark_lets_the_move_go_on(self):
        """#96, M2: a ``files`` mark left no image nothing tried."""
        chain = self._chain()
        check = self._running(chain, "move_quiet_check")
        results = {"Look for a rebuild left unapplied": {
            "stdout": "IC_UNAPPLIED job=401 kind=files\n", "exit_status": 26,
        }}
        asyncio.run(self._executor(check).on_success(results))
        self.assertFalse(self._postponed_outcome())
        self.assertFalse(self.inst.move_rollback_in_progress)

    def test_a_mark_that_could_not_be_read_postpones_as_unknown(self):
        chain = self._chain()
        check = self._running(chain, "move_quiet_check")
        results = {"Look for a rebuild left unapplied": {
            "stdout": "", "exit_status": 255,
        }}
        self.assertEqual(self._executor(check)._verdict(results)[0], "unknown")

    def test_requests_postpone_through_the_layers_answer(self):
        chain = self._chain(trigger="idle")
        check = self._running(chain, "move_quiet_check")
        with patch.object(
            type(self.inst), "_move_requests_check", autospec=True,
            return_value=("active", "3 requests in 2 min"),
        ) as asked:
            asyncio.run(self._executor(check).on_success({}))
        asked.assert_called_once_with(self.inst, "idle")
        self.assertEqual(self._postponed_outcome()["reason"], "active")
        self.assertEqual(self._postponed_outcome()["trigger"], "idle")


class TestRollbackOutcome(_MoveCase):
    """The hook hears why, read before the markers that name the chain go."""

    def _hooked(self):
        return patch.object(
            type(self.inst), "_on_move_rolled_back", autospec=True,
        )

    def _run_cleanup(self):
        cleanup = self.Job.search([
            ("instance_id", "=", self.inst.id),
            ("job_type_id.code", "=", "move_rollback_cleanup"),
        ], order="id desc", limit=1)
        with self._hooked() as hook:
            asyncio.run(self._executor(cleanup).on_success({}))
        return hook.call_args.kwargs["outcome"]

    def _dispatched(self, chain):
        """Make *chain* look dispatched, its steps no longer in the queue."""
        chain.write({"state": "wait_dependencies"})

    def test_a_failed_step_found_by_the_watchdog(self):
        chain = self._chain()
        self._dispatched(chain)
        deploy = chain[0]
        deploy.write({"state": "failed"})
        (chain - deploy).write({"state": "cancelled"})
        self.env["cloud.instance"].cron_recover_stuck_moves()
        outcome = self._run_cleanup()
        self.assertEqual(outcome["kind"], "failed")
        self.assertEqual(outcome["job_id"], deploy.id)
        self.assertEqual(outcome["job_type"], deploy.job_type_id.code)

    def test_a_chain_that_died_without_a_failure_is_stuck(self):
        chain = self._chain()
        self._dispatched(chain)
        chain.write({"state": "cancelled"})
        self.env["cloud.instance"].cron_recover_stuck_moves()
        self.assertEqual(self._run_cleanup()["kind"], "stuck")

    def test_an_operators_rollback(self):
        chain = self._chain()
        self._dispatched(chain)
        self.inst.rollback_move()
        self.assertEqual(self._run_cleanup()["kind"], "manual")

    def test_a_chain_cancelled_in_the_queue(self):
        chain = self._chain()
        chain.write({"state": "queued"})
        with self._hooked() as hook:
            chain[0].cancel_job()
        self.assertEqual(hook.call_args.kwargs["outcome"]["kind"], "cancelled")


class TestFingerprint(_MoveCase):

    def test_the_fingerprint_is_kept_on_its_job(self):
        chain = self._chain()
        job = self._step(chain, "move_fingerprint")
        out = '{"tables": {"res_users": 3, "ir_attachment": 9}, "files": 12}\n'
        executor = self._executor(job)
        results = {"Count rows and files": {"stdout": out, "exit_status": 0}}
        self.assertEqual(executor.parse_results(results), [])
        asyncio.run(executor.on_success(results))
        self.assertEqual(job.result, {
            "tables": {"res_users": 3, "ir_attachment": 9}, "files": 12,
        })

    def test_it_counts_the_tables_the_layers_name(self):
        chain = self._chain()
        (step,) = self._executor(self._step(chain, "move_fingerprint")).get_commands()
        for table in self.inst._move_fingerprint_tables():
            self.assertIn(table, step[1])
        self.assertIn("fingerprint", step[1])

    def test_a_count_that_printed_nothing_usable_fails(self):
        chain = self._chain()
        executor = self._executor(self._step(chain, "move_fingerprint"))
        for stdout in ("", "not json", '{"tables": [], "files": 1}'):
            with self.subTest(stdout=stdout):
                self.assertTrue(executor.parse_results({
                    "Count rows and files": {"stdout": stdout, "exit_status": 0},
                }))
        self.assertIsNone(parse_fingerprint('{"tables": {"t": "x"}, "files": 1}'))

    def test_the_script_skips_a_table_the_database_lacks(self):
        with open(file_path("incubacloud/scripts/move_steps.sh")) as handle:
            self.assertIn("to_regclass", handle.read())

    def test_a_fingerprint_once_the_move_is_over_is_refused(self):
        chain = self._chain()
        job = self._step(chain, "move_fingerprint")
        self.inst.write({"host_id": self.target.id})
        with self.assertRaises(JobRefused):
            self._executor(job).pre_run_checks()


class TestRestoreVerifies(_MoveCase):

    def setUp(self):
        super().setUp()
        self.inst.move_origin_host_id = self.source
        self.inst.move_target_host_id = self.target
        key = "v2-chain"
        self.fingerprint = self._job("move_fingerprint", self.source)
        self.download = self._job("backup_download", self.source)
        (self.fingerprint | self.download).write({"queue_chain_key": key})
        self.fingerprint.result = {
            "tables": {"res_users": 3, "ir_config_parameter": 40}, "files": 5,
        }

    def _restore(self, **payload):
        job = self._job("restore_instance", self.target, payload={
            "mode": "from_host", "source_job_id": self.download.id,
        } | payload)
        job.queue_chain_key = "v2-chain"
        executor = self._executor(job)
        # What ``before_execute`` measures on the source server and the
        # plan then checks on arrival; these tests skip that hook.
        executor._relay_expected = [1, "a" * 64]
        return executor

    def _commands(self, executor):
        Restore = RestoreInstanceExecutor
        with patch.object(
            Restore, "_remote_path", autospec=True, return_value="/tmp/r.zip",
        ), patch.object(
            Restore, "_local_handoff_dir", autospec=True, return_value="",
        ):
            return executor.get_commands()

    def test_the_check_runs_between_the_restore_and_odoos_start(self):
        executor = self._restore(verify_job=self.fingerprint.id)
        executor.pre_run_checks()
        labels = [c[0] for c in self._commands(executor)]
        verify = labels.index("Verify integrity")
        self.assertEqual(labels[verify - 1], "Restore database")
        self.assertLess(verify, labels.index("Start Odoo service"))
        command = self._commands(executor)[verify][1]
        for part in ("verify", "5", "ir_config_parameter=40", "res_users=3"):
            self.assertIn(part, command)

    def test_a_difference_fails_before_odoo_starts(self):
        executor = self._restore(verify_job=self.fingerprint.id)
        # Attached, every one: what is checked is the integrity step,
        # which is not marked ``detached``, and what it stops. Without the
        # relay, the panel's own step that needs a real second server and
        # has its own tests (``TestTheRelayParks``).
        commands = [
            (step[0], step[1], {
                key: value for key, value in step[2].items() if key != "detached"
            }) if len(step) == 3 else step
            for step in self._commands(executor)
            if not (len(step) == 3 and step[2].get("in_panel"))
        ]
        mismatch = "Integrity check failed: res_users source 3, target 2\n"

        async def run(command, on_stdout, on_stderr, timeout=None):
            """Answer each command, the integrity check with a difference."""
            if "move_steps.sh" in command and "verify" in command:
                return SimpleNamespace(exit_status=1, stdout=mismatch)
            return SimpleNamespace(exit_status=0, stdout="")

        transport = MagicMock(spec=SSHTransport)
        transport.execute.side_effect = run
        results, skipped = asyncio.run(executor._run_steps(transport, commands))
        self.assertIn("Start Odoo service", skipped)
        self.assertNotIn("Start Odoo service", results)
        errors = executor._outcome_errors(results, skipped)
        self.assertEqual(
            errors, ["Integrity check failed: res_users source 3, target 2"],
        )

    def test_a_restore_outside_a_move_checks_nothing(self):
        labels = [c[0] for c in self._commands(self._restore())]
        self.assertNotIn("Verify integrity", labels)

    def test_a_restore_without_its_fingerprint_is_refused(self):
        self.fingerprint.result = {}
        with self.assertRaises(JobRefused):
            self._restore(verify_job=self.fingerprint.id).pre_run_checks()

    def test_a_fingerprint_of_another_chain_is_not_taken(self):
        self.fingerprint.queue_chain_key = "another"
        with self.assertRaises(JobRefused):
            self._restore(verify_job=self.fingerprint.id).pre_run_checks()


def _host_transport():
    """A transport whose commands, the scripts' tar included, all succeed."""
    transport = MagicMock(spec=SSHTransport)
    transport.run.return_value = CommandResult("", 0)
    transport.run_with_stdin.return_value = CommandResult("", 0)
    return transport


class TestTheCutIsMeasured(_MoveCase):

    def test_the_sources_stop_stamps_the_start_of_the_cut(self):
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        self.inst.move_cut_parts = {"started": 1.0, "jobs": {"1": {"end": 2.0}}}
        # In the database, where the stop's own cursor reads and writes.
        self.env.flush_all()
        stop = self._job("stop_instance", self.source, payload={
            "services": ["odoo"], "move_cut": True,
        })
        before = time.time()
        asyncio.run(self._executor(stop).before_execute(_host_transport()))
        self.inst.invalidate_recordset(["move_cut_started_at", "move_cut_parts"])
        self.assertTrue(self.inst.move_cut_started_at)
        # The parts of an earlier chain are gone with the new stamp.
        self.assertEqual(self.inst.move_cut_parts["jobs"], {})
        self.assertGreaterEqual(self.inst.move_cut_parts["started"], before)

    def test_the_stamp_follows_the_upload_of_the_scripts(self):
        """The drain comes right after it: the upload is not the cut."""
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        stop = self._job("stop_instance", self.source, payload={
            "services": ["odoo"], "move_cut": True,
        })
        executor = self._executor(stop)
        seen = []

        def _upload(executor_self, transport):
            """Record whether the cut was stamped when the scripts went up."""
            self.inst.invalidate_recordset(["move_cut_started_at"])
            seen.append(bool(self.inst.move_cut_started_at))
            executor_self._scripts_uploaded = True

        with patch.object(
            type(executor), "_upload_scripts", autospec=True, side_effect=_upload,
        ):
            asyncio.run(executor.before_execute(_host_transport()))
        self.assertEqual(seen, [False])
        self.assertTrue(executor._scripts_requested)
        self.inst.invalidate_recordset(["move_cut_started_at"])
        self.assertTrue(self.inst.move_cut_started_at)

    def test_another_stop_stamps_nothing(self):
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        stop = self._job("stop_instance", self.source, payload={
            "services": ["odoo"], "move_target": True,
        })
        transport = _host_transport()
        asyncio.run(self._executor(stop).before_execute(transport))
        self.inst.invalidate_recordset(["move_cut_started_at"])
        self.assertFalse(self.inst.move_cut_started_at)
        # Nor uploads anything ahead of ``_async_entry``.
        transport.run_with_stdin.assert_not_called()

    def _cut_over(self, seconds):
        """Cut over a move whose cut started *seconds* ago; return the hook."""
        self.inst.write({
            "host_id": self.source.id,
            "move_origin_host_id": self.source.id,
            "move_target_host_id": self.target.id,
            "move_cut_started_at": fields.Datetime.now() - timedelta(seconds=seconds),
        })
        cutover = self._job("move_cutover", self.target)
        with patch.object(
            type(self.inst), "_on_move_cutover", autospec=True,
        ) as hook:
            asyncio.run(self._executor(cutover).on_success({}))
        return hook

    def _slow_cut_alert(self):
        return self.env["cloud.alert"].search([
            ("instance_id", "=", self.inst.id), ("code", "=", "move_slow_cut"),
            ("state", "=", "active"),
        ])

    def test_the_cutover_keeps_the_cut_and_passes_it_on(self):
        hook = self._cut_over(30)
        self.assertAlmostEqual(self.inst.move_last_cut_seconds, 30, delta=5)
        self.assertFalse(self.inst.move_cut_started_at)
        self.assertEqual(hook.call_args.args[1], self.source)
        self.assertAlmostEqual(hook.call_args.kwargs["cut_seconds"], 30, delta=5)
        # No chain to read it from: what an operator's move says.
        self.assertEqual(hook.call_args.kwargs["trigger"], "manual")

    def _cut_over_chain(self, **options):
        """Cut over a whole move asked with *options*; return the hook."""
        chain = self._chain(**options)
        with patch.object(
            type(self.inst), "_on_move_cutover", autospec=True,
        ) as hook:
            asyncio.run(
                self._executor(self._step(chain, "move_cutover")).on_success({}),
            )
        return hook

    def test_the_cutover_hands_the_trigger_of_its_own_chain(self):
        """Read from the chain before the cutover clears its markers."""
        # An older move's check, last by id, says something else.
        older = self._job("move_quiet_check", self.source, payload={
            "move_options": {"trigger": "now"},
        })
        hook = self._cut_over_chain(trigger="window")
        self.assertEqual(hook.call_args.kwargs["trigger"], "window")
        self.assertFalse(self.inst.move_chain_job_ids)
        self.assertTrue(older.exists())

    def test_a_move_asked_with_no_trigger_was_an_operators(self):
        hook = self._cut_over_chain()
        self.assertEqual(hook.call_args.kwargs["trigger"], "manual")

    def test_a_layer_that_predates_the_trigger_still_cuts_over(self):
        """Its override is called without it, during a deploy of both."""

        def before_the_trigger(self, origin_host, cut_seconds=None):
            """The hook's signature before ``trigger``."""

        chain = self._chain(trigger="idle")
        with patch.object(
            type(self.inst), "_on_move_cutover",
            new=create_autospec(before_the_trigger),
        ) as hook:
            asyncio.run(
                self._executor(self._step(chain, "move_cutover")).on_success({}),
            )
        self.assertEqual(self.inst.host_id, self.target)
        self.assertEqual(hook.call_args.args[1], self.source)
        self.assertNotIn("trigger", hook.call_args.kwargs)

    def test_a_slow_cut_alerts_until_one_is_under_budget(self):
        self.env["cloud.settings"].sudo()._get().move_cut_alert_seconds = 20
        self._cut_over(30)
        self.assertEqual(len(self._slow_cut_alert()), 1)
        self.assertEqual(self._slow_cut_alert().level, "warning")
        self._cut_over(5)
        self.assertFalse(self._slow_cut_alert())


class TestTheCutIsBrokenDown(_MoveCase):
    """Each job of the cut notes its part; the cutover adds them up."""

    def setUp(self):
        super().setUp()
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        self.job = self._job("move_fingerprint", self.source)
        self.started = time.time() - 30
        self.inst.write({
            "move_chain_job_ids": f"1,{self.job.id}",
            "move_cut_started_at": fields.Datetime.now(),
            "move_cut_parts": {"started": self.started, "jobs": {}},
        })
        # In the database, where the note's own cursor reads them.
        self.env.flush_all()
        self.executor = self._executor(self.job)
        self.marks = {
            "start": self.started + 1, "connected": self.started + 2,
            "prepared": self.started + 3, "uploaded": self.started + 4,
        }
        self.executor._cut_marks = dict(self.marks)

    def _noted(self):
        """What the job noted, by job id."""
        self.inst.invalidate_recordset(["move_cut_parts"])
        return (self.inst.move_cut_parts or {}).get("jobs") or {}

    def test_a_job_of_the_cut_notes_its_marks_then_its_end(self):
        self.executor._note_move_cut_part()
        entry = self._noted()[str(self.job.id)]
        self.assertEqual(entry, {**self.marks, "type": "move_fingerprint"})
        self.executor._note_move_cut_part({
            "Fingerprint": {"stdout": "", "exit_status": 0, "seconds": 1.5},
        })
        entry = self._noted()[str(self.job.id)]
        self.assertEqual(entry["steps"], {"Fingerprint": 1.5})
        self.assertGreater(entry["end"], entry["uploaded"])
        self.assertNotIn("resumed", entry)

    def test_a_resumed_attempt_keeps_the_marks_of_the_first(self):
        self.executor._note_move_cut_part()
        self.executor._resumed = True
        self.executor._cut_marks = {"start": self.started + 20}
        self.executor._note_move_cut_part({})
        entry = self._noted()[str(self.job.id)]
        self.assertEqual(entry["start"], self.marks["start"])
        self.assertTrue(entry["resumed"])

    def test_a_job_outside_the_chain_notes_nothing(self):
        self.inst.move_chain_job_ids = "1,2"
        self.executor._note_move_cut_part()
        self.assertEqual(self._noted(), {})

    def test_nothing_is_noted_before_the_cut(self):
        self.inst.move_cut_started_at = False
        self.env.flush_all()
        self.executor._note_move_cut_part()
        self.assertEqual(self._noted(), {})

    def test_a_note_that_fails_never_fails_the_job(self):
        with patch.object(
            type(self.executor), "_durable_env", autospec=True,
            side_effect=RuntimeError("lock timeout"),
        ), self.assertLogs(level="WARNING"):
            self.executor._note_move_cut_part()

    def test_the_cutover_keeps_the_breakdown_and_clears_the_parts(self):
        self.inst.write({
            "host_id": self.source.id,
            "move_origin_host_id": self.source.id,
            "move_target_host_id": self.target.id,
            "move_cut_parts": {"started": self.started, "jobs": {
                "1": {"type": "stop_instance", **self.marks,
                      "end": self.started + 5},
            }},
        })
        cutover = self._job("move_cutover", self.target)
        with patch.object(type(self.inst), "_on_move_cutover", autospec=True):
            asyncio.run(self._executor(cutover).on_success({}))
        breakdown = self.inst.move_last_cut_breakdown
        self.assertAlmostEqual(breakdown["drain"], 2, delta=0.1)
        self.assertAlmostEqual(breakdown["total"], 30, delta=5)
        self.assertTrue(breakdown["incomplete"])
        self.assertFalse(self.inst.move_cut_parts)

    def test_a_cutover_with_nothing_noted_clears_the_last_breakdown(self):
        self.inst.write({
            "host_id": self.source.id,
            "move_origin_host_id": self.source.id,
            "move_target_host_id": self.target.id,
            "move_cut_parts": False,
            "move_last_cut_breakdown": {"total": 9},
        })
        cutover = self._job("move_cutover", self.target)
        with patch.object(type(self.inst), "_on_move_cutover", autospec=True):
            asyncio.run(self._executor(cutover).on_success({}))
        self.assertFalse(self.inst.move_last_cut_breakdown)


class TestTheCutoverWaitsForTheCertificate(_MoveCase):
    """The destination orders the certificates anew: the cutover queues their check.

    Apart from the chain, as after a deploy: a hidden job of the
    destination, which no step of the chain waits for and whose failure
    fails none of them.
    """

    def setUp(self):
        super().setUp()
        self.inst.write({
            "domain_ids": [(0, 0, {"hostname": "erp.v2-tgt.example.com"})],
        })
        self.inst._certificate_record({
            "state": "valid", "names": ["erp.v2-tgt.example.com"],
        })

    def _cut_over(self):
        """Cut over a whole move; return its chain."""
        chain = self._chain()
        with patch.object(type(self.inst), "_on_move_cutover", autospec=True):
            asyncio.run(
                self._executor(self._step(chain, "move_cutover")).on_success({}),
            )
        return chain

    def test_the_check_is_queued_on_the_destination_apart_from_the_chain(self):
        chain = self._cut_over()
        check = self.Job.search([("job_type_id.code", "=", "check_certificates")])
        self.assertEqual(len(check), 1)
        self.assertEqual(check.host_id, self.target)
        self.assertFalse(check.instance_id)
        self.assertNotIn(check, chain)
        self.assertEqual(check.payload["instance_ids"], [self.inst.id])
        self.assertTrue(check.payload["wait"])
        # Not the source's «valid» any more, and the minute's retry is its.
        self.assertTrue(check.payload["retry"])
        self.assertEqual(self.inst.certificate_state, "checking")
        self.assertFalse(self.inst._certificate_ready())

    def test_a_check_that_cannot_be_queued_does_not_fail_the_cutover(self):
        with patch.object(
            type(self.inst), "_certificate_watch", autospec=True,
            side_effect=RuntimeError("queue refused"),
        ):
            self._cut_over()
        self.assertEqual(self.inst.host_id, self.target)
        self.assertFalse(self.inst.move_target_host_id)
        self.assertEqual(self.inst.certificate_state, "valid")


class TestReduceCutParts(BaseCase):
    """``reduce_cut_parts``: seconds by part, from what the jobs noted."""

    def _job(self, kind, start, end, steps=None, **marks):
        """A noted job, its marks one second apart unless given."""
        return {
            "type": kind, "start": start,
            "connected": marks.get("connected", start + 1),
            "prepared": marks.get("prepared", start + 2),
            "uploaded": marks.get("uploaded", start + 3),
            "end": end, "steps": steps or {},
        }

    def test_a_whole_chain(self):
        parts = {"started": 100, "jobs": {
            # Connected and uploaded before the stamp: not the cut.
            "1": self._job("stop_instance", 90, 104, prepared=99, uploaded=100),
            "2": self._job("move_fingerprint", 105, 108),
            "3": self._job("backup_download", 108, 118),
            "4": self._job(
                "restore_instance", 119, 140, {"Start Odoo service": 4},
                prepared=128, uploaded=129,
            ),
            "5": self._job("move_cutover", 141, 150),
        }}
        result = reduce_cut_parts(parts, 151)
        self.assertEqual(result["drain"], 4)
        self.assertEqual(result["fingerprint"], 1)
        self.assertEqual(result["dump"], 1 + 7)
        self.assertEqual(result["relay"], 8)
        self.assertEqual(result["restore"], 11 - 4)
        self.assertEqual(result["start"], 4)
        self.assertEqual(result["health"], 1 + 6)
        self.assertEqual(result["queue"], 1 + 1 + 1)
        self.assertEqual(result["overhead"], 4 * 2)
        self.assertEqual(result["total"], 51)
        self.assertEqual(result["other"], 51 - 50)
        self.assertFalse(result["incomplete"])
        self.assertNotIn("resumed", result)

    def test_the_restore_s_relay_step_is_the_relay(self):
        """A step of the restore since 16-dec-2026: its seconds go from
        «restore» to «relay», with its ``before_execute``; with no marks,
        from what its steps took."""
        relay_step = "Bring the backup from the other server"
        parts = {"started": 0, "jobs": {
            "1": self._job(
                "restore_instance", 0, 30,
                {relay_step: 6, "Start Odoo service": 4},
                connected=1, prepared=3, uploaded=4,
            ),
        }}
        result = reduce_cut_parts(parts, 30)
        self.assertEqual(result["relay"], 2 + 6)
        self.assertEqual(result["restore"], 26 - 6 - 4)
        self.assertEqual(result["start"], 4)
        parts = {"started": 0, "jobs": {
            "1": {"type": "restore_instance", "end": 30, "resumed": True,
                  "steps": {relay_step: 6, "Restore database": 9,
                            "Start Odoo service": 4}},
        }}
        result = reduce_cut_parts(parts, 30)
        self.assertEqual(result["relay"], 6)
        self.assertEqual(result["restore"], 9)
        self.assertEqual(result["start"], 4)

    def test_a_layers_job_is_a_part_of_its_own_name(self):
        parts = {"started": 0, "jobs": {
            "1": self._job("move_dns_repoint", 0, 4),
            "2": self._job("layer_step", 4, 8),
        }}
        result = reduce_cut_parts(parts, 8)
        self.assertEqual(result["dns"], 2)
        self.assertEqual(result["layer_step"], 2)
        self.assertTrue(result["incomplete"])

    def test_a_resumed_job_without_marks_counts_its_steps(self):
        parts = {"started": 0, "jobs": {
            "1": {"type": "backup_download", "end": 30, "resumed": True,
                  "steps": {"Dump": 12, "Odd": "x"}},
        }}
        result = reduce_cut_parts(parts, 30)
        self.assertEqual(result["dump"], 12)
        self.assertEqual(result["resumed"], ["dump"])
        self.assertTrue(result["incomplete"])
        self.assertNotIn("queue", result)

    def test_a_job_that_never_ended_makes_it_incomplete(self):
        parts = {"started": 0, "jobs": {"1": {"type": "move_fingerprint"}}}
        result = reduce_cut_parts(parts, 10)
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["other"], 10)

    def test_nothing_to_measure_from(self):
        for parts in (None, False, [], {}, {"started": "x"}, {"started": True}):
            with self.subTest(parts=parts):
                self.assertIsNone(reduce_cut_parts(parts, 10))

    def test_a_start_that_is_not_a_number_never_raises(self):
        parts = {"started": 0, "jobs": {
            "1": self._job("move_fingerprint", 1, 5),
            "2": {"type": "backup_download", "start": "x", "end": 9,
                  "steps": {"Dump": 3}},
        }}
        result = reduce_cut_parts(parts, 10)
        self.assertEqual(result["dump"], 3)
        self.assertTrue(result["incomplete"])

    def test_a_resumed_restore_without_marks_keeps_its_start_apart(self):
        parts = {"started": 0, "jobs": {
            "1": {"type": "restore_instance", "end": 20, "resumed": True,
                  "steps": {"Restore database": 12, "Start Odoo service": 3}},
        }}
        result = reduce_cut_parts(parts, 20)
        self.assertEqual(result["restore"], 12)
        self.assertEqual(result["start"], 3)

    def test_malformed_jobs_never_raise(self):
        result = reduce_cut_parts({"started": 0, "jobs": ["x"]}, 5)
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["total"], 5)


class TestTheOldCopyIsFrozen(_MoveCase):

    def setUp(self):
        super().setUp()
        # Cut over: the instance lives on the target now.
        self.inst.host_id = self.target

    def test_the_freeze_stops_the_stack_and_keeps_it_for_a_while(self):
        freeze = self._job("move_freeze_source", self.source)
        executor = self._executor(freeze)
        executor.pre_run_checks()
        (step,) = executor.get_commands()
        self.assertIn("freeze", step[1])
        asyncio.run(executor.on_success({}))
        self.assertEqual(self.inst.move_frozen_source_host_id, self.source)
        expected = fields.Datetime.now() + timedelta(hours=48)
        self.assertAlmostEqual(
            self.inst.move_frozen_until, expected, delta=timedelta(minutes=1),
        )

    def test_the_freeze_never_stops_the_live_copy(self):
        with self.assertRaises(JobRefused):
            self._executor(self._job("move_freeze_source", self.target)).pre_run_checks()

    def _frozen(self, until_hours=-1, host=None):
        self.inst.write({
            "move_frozen_source_host_id": (host or self.source).id,
            "move_frozen_until": fields.Datetime.now() + timedelta(hours=until_hours),
        })

    def _cleanup_jobs(self):
        return self.Job.search([
            ("instance_id", "=", self.inst.id),
            ("job_type_id.code", "=", "move_cleanup_source"),
        ])

    def test_the_cron_removes_a_copy_whose_time_is_up(self):
        self._frozen()
        self.inst.active = False
        self.assertEqual(self.env["cloud.instance"].cron_clean_frozen_move_sources(), 1)
        self.assertEqual(self._cleanup_jobs().host_id, self.source)

    def test_the_cron_leaves_a_copy_whose_time_is_not_up(self):
        self._frozen(until_hours=5)
        self.env["cloud.instance"].cron_clean_frozen_move_sources()
        self.assertFalse(self._cleanup_jobs())

    def test_the_cron_forgets_a_copy_on_a_retired_host(self):
        self._frozen()
        self.source.active = False
        self.env["cloud.instance"].cron_clean_frozen_move_sources()
        self.assertFalse(self._cleanup_jobs())
        self.assertFalse(self.inst.move_frozen_source_host_id)
        note = self.env["cloud.audit.log"].search([
            ("action", "=", "Frozen copy forgotten"),
            ("instance_id", "=", self.inst.id),
        ])
        self.assertIn(f"Frozen copy on host {self.source.name} forgotten", note.details)

    def test_the_cron_leaves_a_copy_whose_cleanup_met_a_shared_project(self):
        """Its cleanup stopped on a Docker project another directory's
        containers share, and alerted: queued again every pass, it would
        stop the same way, with nobody told. It goes again once the
        alert is gone."""
        self._frozen()
        cleanup = self._job("move_cleanup_source", self.source)
        asyncio.run(self._executor(cleanup).on_failure(
            {PROJECT_CHECK_LABEL: {
                "stdout": "", "exit_status": COMPOSE_OP_EXIT_SHARED_PROJECT,
            }},
            ["stopped"],
        ))
        cleanup.write({"state": "failed"})
        alert = self.env["cloud.alert"].search([
            ("instance_id", "=", self.inst.id),
            ("code", "=", SHARED_PROJECT_ALERT_CODE),
            ("state", "=", "active"),
        ])
        self.assertEqual(alert.host_id, self.source)
        Instance = self.env["cloud.instance"]
        self.assertEqual(Instance.cron_clean_frozen_move_sources(), 0)
        self.assertEqual(self._cleanup_jobs(), cleanup)
        alert.write({"state": "dismissed"})
        self.assertEqual(Instance.cron_clean_frozen_move_sources(), 1)
        # Removed at last: an alert raised again meanwhile goes with it.
        retry = self._cleanup_jobs() - cleanup
        alert.write({"state": "active"})
        asyncio.run(self._executor(retry).on_success({}))
        self.assertEqual(alert.state, "dismissed")

    def test_the_cron_forgets_a_copy_on_a_retired_host_whose_alert_is_active(self):
        """The alert makes the cron wait for a person to untangle the
        projects, but a host that is gone will never run the cleanup:
        the copy is forgotten as on any other retired host."""
        self._frozen()
        self.env["cloud.alert"].sudo().raise_alert(
            SHARED_PROJECT_ALERT_CODE, "shared", level="warning",
            host=self.source, instance=self.inst,
        )
        self.source.active = False
        self.assertEqual(
            self.env["cloud.instance"].cron_clean_frozen_move_sources(), 0,
        )
        self.assertFalse(self._cleanup_jobs())
        self.assertFalse(self.inst.move_frozen_source_host_id)
        self.assertTrue(self.env["cloud.audit.log"].search([
            ("action", "=", "Frozen copy forgotten"),
            ("instance_id", "=", self.inst.id),
        ]))

    def test_the_cleanup_removes_an_archived_instances_copy(self):
        self._frozen()
        self.inst.write({"active": False, "removal_finalized": True})
        executor = self._executor(self._job("move_cleanup_source", self.source))
        labels = [c[0] for c in executor.get_commands()]
        self.assertIn("Remove instance directory", labels)
        asyncio.run(executor.on_success({}))
        self.assertFalse(self.inst.move_frozen_source_host_id)
        self.assertFalse(self.inst.move_frozen_until)

    def test_a_new_move_removes_the_copy_first(self):
        """Back to the host of the frozen copy, or to any other: the old
        copy goes before the chain, in the instance's queue."""
        for target in (self.source, self.third):
            with self.subTest(target=target.name):
                self.inst.write({
                    "host_id": self.target.id, "move_origin_host_id": False,
                    "move_target_host_id": False, "move_chain_job_ids": False,
                })
                self._frozen(until_hours=5, host=self.source)
                self.inst.move_to_host(target)
                chain = self.inst._get_move_chain_jobs()
                cleanup = self._cleanup_jobs().filtered(
                    lambda j: j.state not in ("done", "cancelled"),
                )[-1:]
                self.assertEqual(cleanup.host_id, self.source)
                self.assertLess(cleanup.id, min(chain.ids))
                self.assertFalse(cleanup.queue_chain_key)
                (chain | cleanup).write({"state": "cancelled"})

    def test_the_deploy_refuses_a_destination_that_still_holds_the_copy(self):
        """A failed removal must not let ``compose up`` start the old copy."""
        self.inst.write({
            "move_origin_host_id": self.target.id,
            "move_target_host_id": self.source.id,
        })
        self._frozen(until_hours=5, host=self.source)
        deploy = self._job("deploy_instance", self.source)
        self.inst.move_chain_job_ids = str(deploy.id)
        with self.assertRaises(JobRefused) as refused:
            self._executor(deploy).pre_run_checks()
        self.assertIn("froze", str(refused.exception))
        # Removed: the move's deploy goes on there.
        self.inst.write({
            "move_frozen_source_host_id": False, "move_frozen_until": False,
        })
        self._executor(deploy).pre_run_checks()

    def test_the_deploy_leaves_a_copy_frozen_elsewhere_alone(self):
        self.inst.write({
            "move_origin_host_id": self.target.id,
            "move_target_host_id": self.third.id,
        })
        self._frozen(until_hours=5, host=self.source)
        deploy = self._job("deploy_instance", self.third)
        self.inst.move_chain_job_ids = str(deploy.id)
        self._executor(deploy).pre_run_checks()

    def test_a_freeze_that_failed_still_records_the_copy_and_alerts(self):
        """Possibly running, and removed by the clean-up all the same."""
        freeze = self._job("move_freeze_source", self.source)
        asyncio.run(self._executor(freeze).on_failure({}, ["exit 1"]))
        self.assertEqual(self.inst.move_frozen_source_host_id, self.source)
        self.assertTrue(self.inst.move_frozen_until)
        alert = self.env["cloud.alert"].search([
            ("instance_id", "=", self.inst.id),
            ("code", "=", "move_freeze_failed"),
            ("state", "=", "active"),
        ])
        self.assertEqual(alert.level, "warning")
        self.assertIn(self.source.name, alert.message)
        # Removed later: the alert goes with it.
        cleanup = self._job("move_cleanup_source", self.source)
        asyncio.run(self._executor(cleanup).on_success({}))
        self.assertFalse(self.inst.move_frozen_source_host_id)
        self.assertEqual(alert.state, "dismissed")

    def test_a_freeze_cancelled_while_it_ran_still_records_the_copy_and_alerts(self):
        """Stopped by hand, before its step or during it: the copy may run
        all the same, and its alert is the one word that says so, raised
        although a cancelled job's alerts are not (``ic_job_cancelled``)."""
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        for results in (None, {}):
            with self.subTest(started=results is not None):
                executor = self._executor(self._job("move_freeze_source", self.source))
                executor._step_results = results
                asyncio.run(executor._dispatch_cancel(
                    JobCancelled(CANCELLED_WHILE_RUNNING),
                ))
                self.inst.invalidate_recordset()
                self.assertEqual(self.inst.move_frozen_source_host_id, self.source)
                alert = self.env["cloud.alert"].search([
                    ("instance_id", "=", self.inst.id),
                    ("code", "=", "move_freeze_failed"),
                    ("state", "=", "active"),
                ])
                self.assertEqual(alert.level, "warning")
                self.env["cloud.alert"].resolve_alert(
                    "move_freeze_failed", instance=self.inst,
                )

    def test_the_instances_delete_removes_the_copy_first(self):
        self._frozen(until_hours=5)
        delete_id = self.Job.enqueue(self.target.id, self.inst.id, "delete_instance")
        cleanup = self._cleanup_jobs()
        self.assertEqual(cleanup.host_id, self.source)
        self.assertLess(cleanup.id, delete_id)

    def test_the_operators_button(self):
        self._frozen(until_hours=5)
        result = self.inst.action_clean_frozen_copy()
        self.assertEqual(result["job_id"], self._cleanup_jobs().id)

    def test_deleting_the_record_forgets_the_copy_with_a_note(self):
        draft = self.env["cloud.instance"].create({
            "name": "v2-draft", "project_id": self.project.id,
            "host_id": self.target.id,
        })
        draft.write({"move_frozen_source_host_id": self.source.id})
        draft.unlink()
        self.assertTrue(self.env["cloud.audit.log"].search([
            ("action", "=", "Frozen copy forgotten"),
            ("host_id", "=", self.source.id),
        ]))


#: A ``docker`` that records its calls, one argument line each, and
#: answers the reads of ``move_steps.sh freeze``: the stack's containers
#: (``STUB_IDS``), their compose project (``STUB_PROJECT``) and that
#: project's networks (``STUB_NETS``). Removing ``STUB_RM_FAILS`` fails.
#: Starting ``backup`` exits ``STUB_START_EXIT`` (0 unless set).
_FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$STUB_LOG"
case "$*" in
    "compose start backup") exit "${STUB_START_EXIT:-0}" ;;
    "compose config --services")
        printf '%s' "$STUB_SERVICES"; exit "${STUB_CONFIG_EXIT:-0}" ;;
    "compose up --no-start") exit "${STUB_CREATE_EXIT:-0}" ;;
    "compose up -d "*) exit "${STUB_UP_EXIT:-0}" ;;
    "compose ps -aq") printf '%s' "$STUB_IDS" ;;
    "inspect -f "*) echo "$STUB_PROJECT" ;;
    "network ls -q --filter label=com.docker.compose.project=$STUB_PROJECT")
        printf '%s' "$STUB_NETS" ;;
    "network rm $STUB_RM_FAILS") exit 1 ;;
esac
exit 0
"""


class TestTheFreezeReleasesTheNetworks(BaseCase):
    """The frozen copy keeps its containers, volumes and directory, not
    its networks: each held one of the host's address pools for as long
    as the copy is kept, which no capacity of the host counts (#103).
    """

    def _freeze(self, ids="c1\nc2\n", nets="n1\nn2\n", rm_fails="none"):
        """Run ``move_steps.sh freeze`` on an empty directory, docker faked.

        :param str ids: the containers ``compose ps -aq`` lists
        :param str nets: the networks of the stack's project
        :param str rm_fails: the network whose removal fails
        :return: the exit status, the error output and the ``docker`` calls
        :rtype: tuple[int, str, list[str]]
        """
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp, "docker")
            fake.write_text(_FAKE_DOCKER, encoding="utf-8")
            fake.chmod(0o755)
            stack = Path(tmp, "stack")
            stack.mkdir()
            log = Path(tmp, "calls")
            env = os.environ | {
                "PATH": f"{tmp}:{os.environ.get('PATH', '')}",
                "STUB_LOG": str(log), "STUB_IDS": ids,
                "STUB_PROJECT": "v2proj", "STUB_NETS": nets,
                "STUB_RM_FAILS": rm_fails,
            }
            done = subprocess.run(
                ["bash", file_path("incubacloud/scripts/move_steps.sh"),
                 "freeze", str(stack)],
                capture_output=True, text=True, env=env, timeout=30, check=False,
            )
            calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return done.returncode, done.stderr, calls

    def test_the_stack_is_stopped_then_its_own_networks_removed(self):
        status, _err, calls = self._freeze()
        self.assertEqual(status, 0)
        self.assertEqual(calls[:3], [
            "compose ps -aq", "update --restart=no c1 c2", "compose stop",
        ])
        self.assertIn(
            "network ls -q --filter label=com.docker.compose.project=v2proj",
            calls,
        )
        self.assertEqual(calls[-2:], ["network rm n1", "network rm n2"])

    def test_a_network_that_will_not_go_fails_nothing(self):
        status, err, calls = self._freeze(rm_fails="n1")
        self.assertEqual(status, 0)
        self.assertIn("network rm n2", calls)
        self.assertIn("could not remove network n1", err)

    def test_a_stack_without_containers_removes_no_network(self):
        status, _err, calls = self._freeze(ids="")
        self.assertEqual(status, 0)
        self.assertFalse([call for call in calls if call.startswith("network")])


class TestTheDestinationsBackupStarts(BaseCase):
    """``move_steps.sh start-backup`` starts the destination's ``backup``
    container at the cutover, and fails with compose's status."""

    def _start(self, exit_status=0):
        """Run ``move_steps.sh start-backup`` on an empty directory, docker faked.

        :param int exit_status: what ``docker compose start backup`` exits
        :return: the exit status and the ``docker`` calls
        :rtype: tuple[int, list[str]]
        """
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp, "docker")
            fake.write_text(_FAKE_DOCKER, encoding="utf-8")
            fake.chmod(0o755)
            stack = Path(tmp, "stack")
            stack.mkdir()
            log = Path(tmp, "calls")
            env = os.environ | {
                "PATH": f"{tmp}:{os.environ.get('PATH', '')}",
                "STUB_LOG": str(log), "STUB_START_EXIT": str(exit_status),
            }
            done = subprocess.run(
                ["bash", file_path("incubacloud/scripts/move_steps.sh"),
                 "start-backup", str(stack)],
                capture_output=True, text=True, env=env, timeout=30, check=False,
            )
            calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return done.returncode, calls

    def test_it_starts_the_backup_container_alone(self):
        self.assertEqual(self._start(), (0, ["compose start backup"]))

    def test_it_exits_with_composes_status(self):
        self.assertEqual(self._start(3), (3, ["compose start backup"]))


class TestTheDestinationStartsAllButTheHeld(BaseCase):
    """``move_steps.sh start-destination`` creates every container of a
    move's destination and starts all but those it is given: Traefik
    sees no router of a container that never ran, so the destination
    asks for no certificate before the cut. It fails with compose's
    status."""

    _STACK = "odoo\ndb\nsmtp\ngatekeeper\nbackup\n"

    def _start(self, held, services=_STACK, create_exit=0, up_exit=0,
               config_exit=0):
        """Run ``move_steps.sh start-destination`` on an empty directory, docker faked.

        :param list held: the services to leave unstarted
        :param str services: what ``compose config --services`` lists
        :param int config_exit: what ``docker compose config`` exits
        :param int create_exit: what ``docker compose up --no-start`` exits
        :param int up_exit: what ``docker compose up -d …`` exits
        :return: the exit status and the ``docker`` calls
        :rtype: tuple[int, list[str]]
        """
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp, "docker")
            fake.write_text(_FAKE_DOCKER, encoding="utf-8")
            fake.chmod(0o755)
            stack = Path(tmp, "stack")
            stack.mkdir()
            log = Path(tmp, "calls")
            env = os.environ | {
                "PATH": f"{tmp}:{os.environ.get('PATH', '')}",
                "STUB_LOG": str(log), "STUB_SERVICES": services,
                "STUB_CREATE_EXIT": str(create_exit),
                "STUB_UP_EXIT": str(up_exit),
                "STUB_CONFIG_EXIT": str(config_exit),
            }
            done = subprocess.run(
                ["bash", file_path("incubacloud/scripts/move_steps.sh"),
                 "start-destination", str(stack), *held],
                capture_output=True, text=True, env=env, timeout=30, check=False,
            )
            calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return done.returncode, calls

    def test_it_creates_everything_and_starts_all_but_the_held(self):
        """The rest is named to compose, in the compose's order."""
        self.assertEqual(
            self._start(["odoo", "gatekeeper"]),
            (0, [
                "compose config --services",
                "compose up --no-start",
                "compose up -d db smtp backup",
            ]),
        )

    def test_it_exits_with_composes_status(self):
        """A start that fails fails the deploy."""
        rc, calls = self._start(["odoo"], up_exit=3)
        self.assertEqual(rc, 3)
        self.assertEqual(calls[-1], "compose up -d db smtp gatekeeper backup")

    def test_a_creation_that_fails_starts_nothing(self):
        """A stack not created whole is left as compose left it."""
        self.assertEqual(
            self._start(["odoo"], create_exit=4),
            (4, ["compose config --services", "compose up --no-start"]),
        )

    def test_a_stack_of_only_the_held_is_created_and_left(self):
        """Nothing else to start: no ``up -d`` without services, which
        would start them all."""
        self.assertEqual(
            self._start(["odoo"], services="odoo\n"),
            (0, ["compose config --services", "compose up --no-start"]),
        )

    def test_a_compose_it_cannot_read_creates_nothing(self):
        """Without the list it cannot tell the rest from the held."""
        rc, calls = self._start(["odoo"], config_exit=1)
        self.assertNotEqual(rc, 0)
        self.assertNotIn("compose up --no-start", calls)


class TestTheDestinationsBackupWaitsForTheCut(_MoveCase):
    """The move stops the destination's ``backup`` with its ``odoo``
    (``test_cloud_instance_move``); the cutover starts it once the
    destination answers, and only then. A destination that never answers
    starts nothing; a backup that will not start fails no move.
    """

    def _cutover(self, renders_backup):
        """A cutover of the instance's move to the target.

        :param bool renders_backup: whether the stack has a ``backup``
        :return: the executor and the steps it runs
        """
        self.inst.write({
            "move_origin_host_id": self.source.id,
            "move_target_host_id": self.target.id,
        })
        job = self._job("move_cutover", self.target)
        self.env.flush_all()
        with patch.object(
            type(self.inst), "_renders_backup_service", autospec=True,
            return_value=renders_backup,
        ):
            executor = self._executor(job)
            commands = list(executor.get_commands())
        return executor, commands

    def _run(self, executor, commands, exits):
        """Run *executor*'s *commands* and dispatch their outcome.

        The host is an ``SSHTransport`` mock answering each step with the
        exit *exits* gives its label (0 when absent); the health check
        says ``health:ok`` when it answers 0. A failed outcome is caught
        by hand: ``assertRaises`` would roll back what ``on_failure``
        wrote.

        :param executor: from :meth:`_cutover`
        :param list commands: the steps :meth:`_cutover` returned
        :param dict exits: ``{label: exit_status}`` for the non-zero steps
        :return: the steps that ran, those cut off, and the error raised
        """
        answers = {}
        for step in commands:
            status = exits.get(step[0], 0)
            out = "health:ok" if step[0] == "health_wait" and not status else ""
            answers[step[1]] = CommandResult(out, status)
        transport = MagicMock(spec=SSHTransport)
        transport.execute.side_effect = (
            lambda command, *_handlers, **_kw: answers[command]
        )
        results, skipped = asyncio.run(executor._run_steps(transport, commands))
        error = None
        with patch.object(type(self.inst), "_on_move_cutover", autospec=True):
            try:
                asyncio.run(executor._dispatch_outcome(results, skipped=skipped))
            except RuntimeError as exc:
                error = exc
        self.inst.invalidate_recordset()
        return results, skipped, error

    def _log(self, executor):
        """The system lines *executor* wrote, joined."""
        return "\n".join(
            msg for msg, source in executor._log_buffer if source == "system"
        )

    def test_the_backup_starts_after_the_health_check(self):
        executor, commands = self._cutover(True)
        self.assertEqual(
            [step[0] for step in commands],
            [LABEL_RUNNING_HEADS, "health_wait", LABEL_START_BACKUP],
        )
        self.assertIs(commands[1][2].get("stop_on_failure"), True)
        argv = shlex.split(commands[2][1])
        self.assertTrue(argv[1].endswith("/move_steps.sh"), argv)
        self.assertEqual(argv[2:], ["start-backup", executor._inst_dir(self.inst)])

    def test_the_health_check_asks_what_the_series_answers(self):
        """Up to 14.0 there is no ``/web/health``: the wait ran out and
        every move of those series was undone."""
        for version, probe in (("14.0", "version-info"), ("19.0", "web-health")):
            with self.subTest(version=version):
                self.inst.write({"odoo_version": version, "postgres_version": "16"})
                _executor, commands = self._cutover(False)
                argv = shlex.split(commands[1][1])
                self.assertEqual(argv[:2], [f"IC_HEALTH={probe}", "bash"])
                self.assertTrue(argv[2].endswith("/move_health_wait.sh"), argv)

    def test_a_stack_without_backup_starts_nothing(self):
        _executor, commands = self._cutover(False)
        self.assertEqual(
            [step[0] for step in commands],
            [LABEL_RUNNING_HEADS, "health_wait"],
        )

    def test_a_destination_that_never_answers_starts_no_backup(self):
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        executor, commands = self._cutover(True)
        results, skipped, error = self._run(executor, commands, {"health_wait": 1})
        self.assertNotIn(LABEL_START_BACKUP, results)
        self.assertEqual(skipped, [LABEL_START_BACKUP])
        self.assertIn("did not become healthy", str(error))
        # The move failed: the instance stays on its source.
        self.assertEqual(self.inst.host_id, self.source)
        self.assertEqual(self.inst.move_target_host_id, self.target)

    def test_a_backup_that_starts_says_nothing(self):
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        executor, commands = self._cutover(True)
        results, _skipped, error = self._run(executor, commands, {})
        self.assertIsNone(error)
        self.assertEqual(results[LABEL_START_BACKUP]["exit_status"], 0)
        self.assertEqual(self.inst.host_id, self.target)
        self.assertNotIn("backup container did not start", self._log(executor))

    def test_a_backup_that_will_not_start_fails_no_move(self):
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        executor, commands = self._cutover(True)
        _results, skipped, error = self._run(
            executor, commands, {LABEL_START_BACKUP: 1},
        )
        self.assertIsNone(error)
        self.assertEqual(skipped, [])
        self.assertEqual(self.inst.host_id, self.target)
        self.assertFalse(self.inst.move_origin_host_id)
        self.assertIn(
            "⚠ The backup container did not start on 'v2-tgt': this instance "
            "takes no nightly backup until it is started. Restart the "
            "instance.",
            self._log(executor),
        )


class TestCapacityDuringAMove(_MoveCase):

    def test_a_moving_instance_counts_on_both_hosts(self):
        self.inst.write({"odoo_cpus": 1.5, "db_cpus": 0.5, "backup_cpus": 0,
                         "smtp_cpus": 0})
        before = self.target.allocated_cpus
        self.inst.move_target_host_id = self.target
        self.assertAlmostEqual(self.target.allocated_cpus, before + 2.0)
        self.assertAlmostEqual(self.source.allocated_cpus, 2.0)


class TestSchedulingPriority(TransactionCase):

    def setUp(self):
        super().setUp()
        pin_template(self.env)
        project = self.env["cloud.project"].create({"name": "prio-proj"})
        self.host = self.env["cloud.host"].create({
            "name": "prio-host", "ip_address": "192.0.2.75", "user": "ubuntu",
            "wildcard_domain": "prio.example.com",
        })
        self.inst = self.env["cloud.instance"].create({
            "name": "prioinst", "project_id": project.id,
            "environment": "production", "host_id": self.host.id,
            "odoo_memory_limit": "1280m", "db_memory_limit": "1g",
        })

    def _services(self):
        job = self.env["cloud.job"].create({
            "name": "prio deploy", "host_id": self.host.id,
            "instance_id": self.inst.id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", "deploy_instance")], limit=1,
            ).id,
        })
        executor = DeployInstanceExecutor(job, self.host)
        return yaml.safe_load(executor._resource_override_content())["services"]

    def test_normal_is_dockers_default_weight_and_nothing_else(self):
        services = self._services()
        for svc in ("odoo", "db"):
            self.assertEqual(services[svc]["cpu_shares"], 1024)
            self.assertNotIn("mem_reservation", services[svc])
        for svc, entry in services.items():
            if svc not in ("odoo", "db"):
                self.assertNotIn("cpu_shares", entry)

    def test_each_priority_weighs_its_stack(self):
        for priority, shares in (("low", 512), ("high", 2048)):
            with self.subTest(priority=priority):
                self.inst.scheduling_priority = priority
                services = self._services()
                self.assertEqual(services["odoo"]["cpu_shares"], shares)
                self.assertEqual(services["db"]["cpu_shares"], shares)

    def test_only_high_reserves_half_the_memory(self):
        self.inst.scheduling_priority = "low"
        self.assertNotIn("mem_reservation", self._services()["odoo"])
        self.inst.scheduling_priority = "high"
        services = self._services()
        self.assertEqual(services["odoo"]["mem_reservation"], "640m")
        self.assertEqual(services["db"]["mem_reservation"], "512m")

    def test_half_of_a_memory_value(self):
        for limit, half in (("1280m", "640m"), ("2g", "1g"), ("1g", "512m"),
                            ("896m", "448m"), ("", ""), ("lots", "")):
            with self.subTest(limit=limit):
                self.assertEqual(_half_memory(limit), half)
