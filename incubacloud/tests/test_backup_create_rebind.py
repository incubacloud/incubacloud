"""A production's copy takes over a chain broken by a renamed container.

Before 1.0.249 a new main domain renamed the backup container, and over
SFTP duplicity refused the next copy ("Backup source host has changed",
job 300). ``backup_create`` runs ``scripts/backup_create.sh``, which runs
the job runner once more with ``--allow-source-mismatch`` when the panel
says the copies under the path can only be the instance's own; otherwise
the copy is refused and says why. duplicity's own cause is the job's error
rather than the runner's status, and a restore left behind by a failed copy
says why nothing was restored.
"""
import asyncio
import shlex

from odoo.tests.common import TransactionCase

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

    def test_one_sharing_its_path_may_not(self):
        other = self._instance("rebindother")
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE cloud_instance SET custom_backup_dst = %s WHERE id = %s",
            (self.inst.instance_backup_dst, other.id),
        )
        self.env.invalidate_all()
        self.assertEqual(self._argv(self._executor())[2], "0")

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

    def test_a_failure_that_said_nothing_keeps_its_status(self):
        executor = self._executor()
        self._said(executor, "Executing: duplicity …")
        self.assertEqual(executor.parse_results({
            "Create backup": {"exit_status": 1, "stdout": ""},
        }), ["'Create backup' exited with status 1"])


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

    def test_another_step_failing_says_only_that(self):
        backup, restore = self._chain(["backup_list", "backup_restore"])
        _run_after_commit(self.env)
        self._fail(backup, "boom")
        self.assertNotIn("Nothing was restored", self._log(restore))
