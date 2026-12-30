"""A production's copy takes over a chain broken by a renamed container.

Before 1.0.249 a new main domain renamed the backup container, and over
SFTP duplicity refused the next copy ("Backup source host has changed",
job 300). ``backup_create`` runs ``scripts/backup_create.sh``, which runs
the job runner once more with ``--allow-source-mismatch`` when the panel
says the copies under the path can only be the instance's own; otherwise
the copy is refused and says why. duplicity's own cause is the job's error
rather than the runner's status, and a restore left behind by a failed copy
says why nothing was restored. A copy refused because another one was
running in the backup container says so, and so does one refused because
the database could not be dumped.
"""
import asyncio
import json
import shlex
from unittest.mock import patch

from odoo.tests.common import TransactionCase

from ..models import _config_snapshot_diff as _snapshot_diff
from ..models.abstract_executor import _LOG_OFFSET
from ..models.backup_create_executor import BackupCreateExecutor
from .test_cloud_job import _run_after_commit
from .test_job_queue import _QueueCase

_MISMATCH = (
    "Fatal Error: Backup source host has changed.",
    "Current hostname: backup.new.example.com",
    "Previous hostname: backup.old.example.com",
)


class _ProductionCase(TransactionCase):

    def setUp(self):
        super().setUp()
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.backup_backend_id", "0",
        )
        self.host = self.env["cloud.host"].create({
            "name": "rebind-host", "ip_address": "192.0.2.151", "user": "ubuntu",
            "wildcard_domain": "rebind.example.com",
        })
        self.backend = self.env["cloud.backup.backend"].create({
            "name": "rebind-sftp", "backend_type": "sftp",
            "sftp_host": "backup.example.com", "sftp_port": 23,
            "sftp_user": "u1", "sftp_path": "backups",
        })
        self.inst = self._instance("rebindprod")
        self._apply(self.inst)

    def _apply(self, inst, backup_dst=None):
        """Record a last build of *inst*, as its snapshot keeps it.

        :param backup_dst: the path that build gave the server; the
            instance's now when None
        """
        inst.sudo().write({
            "applied_config_snapshot": _snapshot_diff.normalize({"answers": {
                "backup_dst": (
                    inst.instance_backup_dst if backup_dst is None else backup_dst
                ),
                "project_name": inst.doodba_project_name,
                "domains_prod": inst._copier_domain_entries(cert_resolver=False),
            }}),
        })

    def _instance(self, name):
        """A deployed production of a project of its own, backing up to the SFTP destination."""
        project = self.env["cloud.project"].create({
            "name": f"Rebind {name}", "remote_folder": f"{name}p",
        })
        return self.env["cloud.instance"].create({
            "name": name, "project_id": project.id,
            "environment": "production", "host_id": self.host.id,
            "state": "deployed", "backup_backend_id": self.backend.id,
        })

    def _executor(self):
        """A ``backup_create`` executor for the production."""
        job = self.env["cloud.job"].sudo().create({
            "name": "backup_create", "host_id": self.host.id,
            "instance_id": self.inst.id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", "backup_create")], limit=1,
            ).id,
        })
        return BackupCreateExecutor(job, self.host)

    def _argv(self, executor):
        """The arguments the copy's one step gives its script."""
        ((label, cmd, opts),) = executor.get_commands()
        self.assertEqual(label, "Create backup")
        self.assertEqual(opts, {"detached": True})
        argv = shlex.split(cmd)
        script = next(i for i, arg in enumerate(argv) if arg.endswith("/backup_create.sh"))
        return argv[script + 1:]

    def _said(self, executor, *lines):
        """Hand *lines* to *executor* as the running step's output."""
        executor._running_step = "Create backup"
        for line in lines:
            asyncio.run(executor.on_stdout(line))


class TestTheCopyMayTakeOverItsOwnChain(_ProductionCase):

    def test_an_instance_alone_on_its_path_may(self):
        argv = self._argv(self._executor())
        self.assertEqual(argv[0], "run")
        self.assertEqual(argv[2], "1")
        # With the names its container may have had, the script's to check.
        self.assertEqual(argv[3:], self.inst._possible_backup_hostnames())
        self.assertIn(
            f"backup.{self.inst.doodba_project_name.replace('.', '-')}", argv[3:],
        )

    def test_a_path_changed_and_not_applied_may_not(self):
        """The container still copies to the path of its last build."""
        self._apply(self.inst, backup_dst="sftp://u1@backup.example.com:23/backups/old")
        executor = self._executor()
        self.assertEqual(self._argv(executor)[2:], ["0"])
        self._said(
            executor, *_MISMATCH, "[incubacloud] FOREIGN backup.old.example.com",
        )
        (error,) = executor.parse_results({
            "Create backup": {"exit_status": 27, "stdout": ""},
        })
        self.assertIn("another source (backup.old.example.com)", error)
        self.assertIn("cannot confirm that the server copies", error)
        self.assertIn("Rebuild the instance", error)

    def test_an_instance_never_built_with_its_path_may_not(self):
        self.inst.sudo().write({"applied_config_snapshot": False})
        self.assertEqual(self._argv(self._executor())[2:], ["0"])

    def test_a_previous_name_the_panel_cannot_attribute_is_said_so(self):
        """The panel let it; the script found the name none it knows the
        container by. Not that the instance never had it: a domain
        replaced and removed before 1.0.249 named the container too."""
        executor = self._executor()
        self.assertEqual(self._argv(executor)[2], "1")
        self._said(
            executor, *_MISMATCH, "[incubacloud] FOREIGN backup.old.example.com",
        )
        (error,) = executor.parse_results({
            "Create backup": {"exit_status": 27, "stdout": ""},
        })
        self.assertIn("another source (backup.old.example.com)", error)
        self.assertIn("a name the panel cannot attribute to this instance", error)
        self.assertIn("Contact support.", error)
        self.assertNotIn("never had", error)
        self.assertNotIn("backup path of its own", error)

    def test_one_sharing_its_path_may_not(self):
        other = self._instance("rebindother")
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE cloud_instance SET custom_backup_dst = %s WHERE id = %s",
            (self.inst.instance_backup_dst, other.id),
        )
        self.env.invalidate_all()
        executor = self._executor()
        self.assertEqual(self._argv(executor)[2:], ["0"])
        self._said(
            executor, *_MISMATCH, "[incubacloud] FOREIGN backup.old.example.com",
        )
        (error,) = executor.parse_results({
            "Create backup": {"exit_status": 27, "stdout": ""},
        })
        self.assertIn("does not have that path to itself", error)
        self.assertIn("Give the instance a backup path of its own", error)

    def test_a_chain_taken_over_is_said_and_audited(self):
        executor = self._executor()
        self._said(
            executor, *_MISMATCH,
            "[incubacloud] REBIND backup.new.example.com backup.old.example.com",
        )
        self.assertEqual(executor.parse_results({
            "Create backup": {"exit_status": 0, "stdout": ""},
        }), [])
        asyncio.run(executor.on_success({}))
        lines = [line for line, _source in executor._log_buffer]
        self.assertTrue(any(
            "backup.old.example.com; now backup.new.example.com" in line
            and "taken again once" in line
            for line in lines
        ), lines)
        audit = self.env["cloud.audit.log"].search([
            ("instance_id", "=", self.inst.id),
            ("action", "=", "Backup chain taken over"),
        ])
        self.assertEqual(len(audit), 1)
        self.assertIn("--allow-source-mismatch", audit.details)
        self.assertEqual(audit.job_id, executor.job)

    def test_the_audit_outlives_the_job_s_transaction(self):
        """``on_success`` runs on the hooks' durable cursor: the audit is
        there once the runner drops what the job's transaction holds,
        read by SQL. In test mode that cursor rides on the test's own
        transaction (``test_executor_durable_writes``)."""
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        executor = self._executor()
        self.env.flush_all()
        self._said(
            executor, *_MISMATCH,
            "[incubacloud] REBIND backup.new.example.com backup.old.example.com",
        )
        with patch.object(
            BackupCreateExecutor, "_refresh_host_disk", autospec=True,
        ), patch.object(
            BackupCreateExecutor, "_as_durable", autospec=True,
            side_effect=BackupCreateExecutor._as_durable,
        ) as durable:
            asyncio.run(executor._dispatch_outcome({
                "Create backup": {"exit_status": 0, "stdout": ""},
            }))
        durable.assert_called_once()
        self.env.clear()
        self.env.cr.execute(
            "SELECT job_id, details FROM cloud_audit_log"
            " WHERE instance_id = %s AND action = %s",
            (self.inst.id, "Backup chain taken over"),
        )
        rows = self.env.cr.fetchall()
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0][0], executor.job.id)
        self.assertIn("--allow-source-mismatch", rows[0][1])

    def test_a_copy_without_a_takeover_audits_nothing(self):
        executor = self._executor()
        asyncio.run(executor.on_success({}))
        self.assertFalse(self.env["cloud.audit.log"].search([
            ("instance_id", "=", self.inst.id),
            ("action", "=", "Backup chain taken over"),
        ]))


class TestTheCopyNamesItsCause(_ProductionCase):

    def test_a_refusal_for_a_shared_path_says_what_to_do(self):
        executor = self._executor()
        self._said(
            executor, *_MISMATCH,
            "[incubacloud] FOREIGN backup.old.example.com",
            "[incubacloud] ERROR: the backup destination keeps copies of another source",
        )
        (error,) = executor.parse_results({
            "Create backup": {"exit_status": 27, "stdout": ""},
        })
        self.assertIn("another source (backup.old.example.com)", error)
        self.assertIn("Nothing was written", error)
        self.assertNotIn("exited with status", error)

    def test_duplicity_s_cause_rather_than_the_status(self):
        executor = self._executor()
        self._said(executor, "Fatal Error: Backup source host has changed.")
        self.assertEqual(executor.parse_results({
            "Create backup": {"exit_status": 1, "stdout": ""},
        }), ["'Create backup' failed: Backup source host has changed."])

    def test_the_last_cause_counts(self):
        executor = self._executor()
        self._said(
            executor, "Fatal Error: first", "noise", "Fatal Error: second one",
        )
        self.assertEqual(executor.parse_results({
            "Create backup": {"exit_status": 1, "stdout": ""},
        }), ["'Create backup' failed: second one"])

    def test_a_retry_that_fails_says_its_own_cause(self):
        """The first run's changed source is not the retry's failure."""
        executor = self._executor()
        self._said(
            executor, *_MISMATCH,
            "[incubacloud] REBIND backup.new.example.com backup.old.example.com",
            "Executing: duplicity --allow-source-mismatch",
        )
        self.assertEqual(executor.parse_results({
            "Create backup": {"exit_status": 1, "stdout": ""},
        }), ["'Create backup' exited with status 1"])

    def test_a_retry_s_own_fatal_error_is_its_cause(self):
        executor = self._executor()
        self._said(
            executor, *_MISMATCH,
            "[incubacloud] REBIND backup.new.example.com backup.old.example.com",
            "Fatal Error: the bucket is full",
        )
        self.assertEqual(executor.parse_results({
            "Create backup": {"exit_status": 1, "stdout": ""},
        }), ["'Create backup' failed: the bucket is full"])

    def test_a_failure_that_said_nothing_keeps_its_status(self):
        executor = self._executor()
        self._said(executor, "Executing: duplicity …")
        self.assertEqual(executor.parse_results({
            "Create backup": {"exit_status": 1, "stdout": ""},
        }), ["'Create backup' exited with status 1"])


_BUSY = (
    "Another backup of this instance is running now. Nothing was copied:"
    " try again when it ends."
)


class TestACopyWithAnotherRunning(_ProductionCase):
    """``backup_create.sh`` exits 28, before dumping, when another copy
    (the container's own nightly one) runs in the backup container: two
    dumps to the same file leave the first copy with a truncated one."""

    def test_the_refusal_says_so(self):
        executor = self._executor()
        self._said(
            executor,
            "[incubacloud] ERROR: another backup of this instance is running:"
            " nothing was copied",
        )
        self.assertEqual(executor.parse_results({
            "Create backup": {"exit_status": 28, "stdout": ""},
        }), [_BUSY])

    def test_the_refusal_is_said_without_the_script_s_line(self):
        """A resumed attempt may not have read the line: the status is enough."""
        self.assertEqual(self._executor().parse_results({
            "Create backup": {"exit_status": 28, "stdout": ""},
        }), [_BUSY])


_NO_DUMP = (
    "The backup was not taken: the instance's database could not be dumped."
    " Nothing was copied and the earlier backups are as they were. Check"
    " that the instance is running and try again; if it happens again,"
    " contact support."
)


class TestACopyWithoutAFreshDump(_ProductionCase):
    """``backup_create.sh`` exits 30 when the override's guard refused the
    copy: the database could not be dumped in this run, and the previous
    dump, or none, would have gone out as a good copy."""

    def test_the_refusal_says_so(self):
        executor = self._executor()
        self._said(
            executor,
            "[incubacloud] ERROR: no fresh complete dump of the database:"
            " nothing was copied",
        )
        self.assertEqual(executor.parse_results({
            "Create backup": {"exit_status": 30, "stdout": ""},
        }), [_NO_DUMP])

    def test_the_refusal_is_said_without_the_script_s_line(self):
        """A resumed attempt may not have read the line: the status is enough."""
        self.assertEqual(self._executor().parse_results({
            "Create backup": {"exit_status": 30, "stdout": ""},
        }), [_NO_DUMP])


class TestAResumedAttemptKnowsWhatTheStepSaid(_ProductionCase):
    """The copy runs apart on the server and the job may park while it
    runs: the attempt that resumes reads the step's log from where the
    last one stopped, so what the lines before said travels in the
    checkpoint (``_carried``)."""

    def _resumed(self, *lines):
        """An attempt that adopted the checkpoint of one that read *lines*.

        :return: the fresh executor
        """
        first = self._executor()
        ((label, cmd, opts),) = first.get_commands()
        self._said(first, *lines)
        row = self.env["cloud.job.checkpoint"].sudo().create({
            "job_id": first.job.id, "host_id": self.host.id,
            "next_index": 0, "detached_started": True, "parked": True,
            "data": json.dumps({
                "plan": [[label, cmd, opts]],
                "results": {}, "job_dir": None, "private_uploads": [],
                "carried": first._carried_state(),
            }),
        })
        fresh = BackupCreateExecutor(first.job, self.host)
        fresh._adopt_checkpoint(row)
        return fresh

    def test_a_takeover_read_before_the_park_is_said_and_audited(self):
        fresh = self._resumed(
            *_MISMATCH,
            "[incubacloud] REBIND backup.new.example.com backup.old.example.com",
        )
        self.assertEqual(fresh.parse_results({
            "Create backup": {"exit_status": 0, "stdout": ""},
        }), [])
        asyncio.run(fresh.on_success({}))
        lines = [line for line, _source in fresh._log_buffer]
        self.assertTrue(any("taken again once" in line for line in lines), lines)
        self.assertEqual(len(self.env["cloud.audit.log"].search([
            ("instance_id", "=", self.inst.id),
            ("action", "=", "Backup chain taken over"),
        ])), 1)

    def test_a_retry_that_failed_after_the_park_gives_its_own_status(self):
        fresh = self._resumed(
            *_MISMATCH,
            "[incubacloud] REBIND backup.new.example.com backup.old.example.com",
        )
        self.assertEqual(fresh.parse_results({
            "Create backup": {"exit_status": 1, "stdout": ""},
        }), ["'Create backup' exited with status 1"])

    def test_a_refusal_read_before_the_park(self):
        self._apply(self.inst, backup_dst="sftp://u1@backup.example.com:23/backups/old")
        fresh = self._resumed(
            *_MISMATCH, "[incubacloud] FOREIGN backup.old.example.com",
        )
        (error,) = fresh.parse_results({
            "Create backup": {"exit_status": 27, "stdout": ""},
        })
        self.assertIn("another source (backup.old.example.com)", error)
        self.assertIn("cannot confirm that the server copies", error)

    def test_a_takeover_flushed_before_the_worker_died(self):
        """The step's lines were read and their offset written, and the
        worker died before the job parked: the next attempt reads the
        step past that offset, and learns the takeover from the
        checkpoint the offset was written with."""
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        first = self._executor()
        ((label, cmd, opts),) = first.get_commands()
        first._checkpoint_data = {
            "plan": [[label, cmd, opts]], "results": {}, "job_dir": None,
            "private_uploads": [], "carried": first._carried_state(),
        }
        first._write_checkpoint({
            "host_id": self.host.id, "next_index": 0, "detached_started": True,
            "data": json.dumps(first._checkpoint_data),
        })
        first._checkpoint = True
        self._said(
            first, *_MISMATCH,
            "[incubacloud] REBIND backup.new.example.com backup.old.example.com",
        )
        first._log_buffer.append((512, _LOG_OFFSET))
        first._flush_logs()
        self.env.invalidate_all()
        row = self.env["cloud.job.checkpoint"].sudo().search(
            [("job_id", "=", first.job.id)],
        )
        fresh = BackupCreateExecutor(first.job, self.host)
        fresh._adopt_checkpoint(row)
        self.assertEqual(fresh._resumed_log_offset, 512)
        self.assertEqual(
            fresh._rebound, ["backup.new.example.com", "backup.old.example.com"],
        )
        self.assertEqual(fresh.parse_results({
            "Create backup": {"exit_status": 0, "stdout": ""},
        }), [])
        asyncio.run(fresh.on_success({}))
        self.assertEqual(len(self.env["cloud.audit.log"].search([
            ("instance_id", "=", self.inst.id),
            ("action", "=", "Backup chain taken over"),
        ])), 1)

    def test_duplicity_s_cause_read_before_the_park(self):
        fresh = self._resumed("Fatal Error: Backup source host has changed.")
        self.assertEqual(fresh.parse_results({
            "Create backup": {"exit_status": 1, "stdout": ""},
        }), ["'Create backup' failed: Backup source host has changed."])


class TestACopyOfNoDatabase(_ProductionCase):
    """The empty database a failed restore leaves takes no connections:
    there is nothing to copy, and the restore the copy precedes is the way
    out of it, so it ends well and says so (30-dec-2026)."""

    _RESULTS = {"Create backup": {"exit_status": 0, "stdout": ""}}

    def _ended(self, executor):
        """Close *executor*'s step, which ended well; return the log."""
        self.assertEqual(executor.parse_results(self._RESULTS), [])
        asyncio.run(executor.on_success(self._RESULTS))
        return [line for line, _source in executor._log_buffer]

    def test_it_ends_well_and_is_no_copy(self):
        executor = self._executor()
        self._said(executor, "[incubacloud] NO-DATABASE")
        lines = self._ended(executor)
        self.assertIn(
            "No backup was taken: the instance has no database, because its"
            " last restore failed. The earlier backups are as they were.",
            lines,
        )
        self.assertFalse(any("Backup created" in line for line in lines))
        self.assertEqual(executor.job.result, {"nothing_copied": True})

    def test_a_copy_is_one(self):
        executor = self._executor()
        self._said(executor, "[incubacloud] a line that says NO-DATABASE")
        self.assertTrue(any("Backup created" in line for line in self._ended(executor)))
        self.assertFalse(executor.job.result)

    def test_the_mark_travels_in_the_checkpoint(self):
        self.assertIn("_no_database", self._executor()._carried_names())


class TestARestoreLeftBehindSaysWhy(_QueueCase):
    """The restore after a failed copy says the copy failed, why, and that
    nothing changed, rather than only that a step failed."""

    def _chain(self, codes):
        """``enqueue_chain`` *codes* on the instance; return the steps."""
        return self.Job.browse(self.Job.enqueue_chain([
            {"host_id": self.host.id, "instance_id": self.inst.id,
             "job_type_code": code}
            for code in codes
        ]))

    def _fail(self, job, message):
        """Fail *job* as the runner does, with *message* as its error."""
        job.queue_job_id.write({"state": "started"})
        job.queue_job_id.write({"state": "failed", "exc_message": message})

    def _log(self, job):
        """Every line of *job*'s log."""
        return "\n".join(job.log_chunk_ids.mapped("content"))

    def test_a_backup_restore(self):
        backup, restore = self._chain(["backup_create", "backup_restore"])
        _run_after_commit(self.env)
        self._fail(backup, "'Create backup' failed: Backup source host has changed.")
        self.assertEqual(restore.state, "cancelled")
        self.assertIn(
            f"Nothing was restored: the backup taken first failed (job {backup.id}):"
            " 'Create backup' failed: Backup source host has changed."
            " Your data is as it was.",
            self._log(restore),
        )

    def test_a_restore_of_an_uploaded_archive(self):
        backup, download, restore = self._chain(
            ["backup_create", "backup_download", "restore_instance"],
        )
        _run_after_commit(self.env)
        self._fail(backup, "'Create backup' exited with status 1")
        self.assertIn(f"(job {backup.id})", self._log(restore))
        self.assertIn("Your data is as it was.", self._log(restore))

    def test_a_backup_refused_for_another_running(self):
        """The restore does not run without the backup taken first, and
        says the backup found another one running."""
        prod = self._instance("queue-prod", environment="production")
        backup, restore = self.Job.browse(self.Job.enqueue_chain([
            {"host_id": self.host.id, "instance_id": prod.id,
             "job_type_code": code}
            for code in ("backup_create", "backup_restore")
        ]))
        _run_after_commit(self.env)
        errors = BackupCreateExecutor(backup, self.host).parse_results({
            "Create backup": {"exit_status": 28, "stdout": ""},
        })
        self._fail(backup, "; ".join(errors))
        self.assertEqual(restore.state, "cancelled")
        self.assertIn(
            f"Nothing was restored: the backup taken first failed (job {backup.id}):"
            " Another backup of this instance is running now. Nothing was"
            " copied: try again when it ends. Your data is as it was.",
            self._log(restore),
        )

    def test_a_backup_refused_without_a_fresh_dump(self):
        """The restore does not run without the backup taken first, and
        says the database could not be dumped."""
        prod = self._instance("queue-prod", environment="production")
        backup, restore = self.Job.browse(self.Job.enqueue_chain([
            {"host_id": self.host.id, "instance_id": prod.id,
             "job_type_code": code}
            for code in ("backup_create", "backup_restore")
        ]))
        _run_after_commit(self.env)
        errors = BackupCreateExecutor(backup, self.host).parse_results({
            "Create backup": {"exit_status": 30, "stdout": ""},
        })
        self._fail(backup, "; ".join(errors))
        self.assertEqual(restore.state, "cancelled")
        self.assertIn(
            f"Nothing was restored: the backup taken first failed (job {backup.id}):"
            " The backup was not taken: the instance's database could not be"
            " dumped. Nothing was copied and the earlier backups are as they"
            " were. Check that the instance is running and try again; if it"
            " happens again, contact support. Your data is as it was.",
            self._log(restore),
        )

    def test_the_restore_after_a_copy_of_no_database_runs(self):
        """The copy ends well with nothing copied, so its chain goes on: the
        restore is given to the runner, and names no copy as its own."""
        from odoo.addons.queue_job.job import Job

        from ..models.backup_create_executor import backup_taken_first

        prod = self._instance("queue-prod", environment="production")
        for code in ("backup_restore", "restore_instance"):
            with self.subTest(restore=code):
                backup, restore = self.Job.browse(self.Job.enqueue_chain([
                    {"host_id": self.host.id, "instance_id": prod.id,
                     "job_type_code": step}
                    for step in ("backup_create", code)
                ]))
                _run_after_commit(self.env)
                self.assertNotEqual(restore.queue_job_id.state, "pending")
                executor = BackupCreateExecutor(backup, self.host)
                results = {"Create backup": {"exit_status": 0, "stdout": ""}}
                executor._running_step = "Create backup"
                asyncio.run(executor.on_stdout("[incubacloud] NO-DATABASE"))
                self.assertEqual(executor.parse_results(results), [])
                asyncio.run(executor.on_success(results))
                backup.queue_job_id.write({"state": "started"})
                backup.queue_job_id.write({"state": "done"})
                self.env.flush_all()
                # What the runner does once a job ended well.
                Job.load(self.env, backup.queue_job_id.uuid).enqueue_waiting()
                _run_after_commit(self.env)
                self.assertEqual(backup.state, "done")
                self.assertEqual(restore.queue_job_id.state, "pending")
                self.assertFalse(backup_taken_first(restore))
                restore.queue_job_id.write({"state": "started"})
                restore.queue_job_id.write({"state": "done"})
                _run_after_commit(self.env)

    def test_another_step_failing_says_only_that(self):
        backup, restore = self._chain(["backup_list", "backup_restore"])
        _run_after_commit(self.env)
        self._fail(backup, "boom")
        self.assertNotIn("Nothing was restored", self._log(restore))
