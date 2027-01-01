"""A backup is taken only with a dump of this run, and a complete one.

The backup image's job runner goes on with the next job when one fails:
with the database down at the nightly run, the dump (``JOB_200``) failed
and the copy (``JOB_300``, the Sunday's ``JOB_500``) went out with the
previous day's dump, or with none once the container had been made again,
and the panel listed it as a good copy (16-dec-2026). The override puts a
guard in front of both copies: the dump must be younger than 60 minutes
and end with ``pg_dump``'s «dump complete», or nothing is copied and the
job fails with a line ``backup_create.sh`` recognises.

Before the dump, the runner waits while one of the instance's backups is
being restored (``JOB_100``), and never for longer than a restore's step may
take.
"""
import os
import re
import subprocess
import tempfile
from pathlib import Path

from odoo.tests.common import BaseCase
from odoo.tools import file_open

from odoo.addons.incubacloud.models import cloud_instance
from odoo.addons.incubacloud.models._restore_left import DATABASE_LOAD_CAP_S
from odoo.addons.incubacloud.models.deploy_instance_executor import (
    DeployInstanceExecutor,
)
from odoo.addons.incubacloud.models.rebuild_instance_executor import (
    RebuildInstanceExecutor,
)

from ._template import pin_template
from .test_backup_backend_sftp_password import _known_hosts
from .test_backup_dst_shell import _compose_env
from .test_deploy_override_logging import _OverrideCase

#: The guard, word for word as it ran in the backup image (4.1.0) on ci-1,
#: as the container's environment holds it.
_GUARD = (
    "find $SRC/$PGDATABASE.sql -mmin -60 2>/dev/null | grep -q . && "
    "tail -c 300 $SRC/$PGDATABASE.sql | grep -q 'dump complete' || "
    "{ echo '[incubacloud] ERROR: no fresh complete dump of the database: "
    "nothing was copied' >&2; exit 1; }; "
)

#: The daily copy and the weekly full one, each behind the guard.
_JOBS = {
    "JOB_300_WHAT": _GUARD + "backup",
    "JOB_500_WHAT": _GUARD + "dup full $SRC $DST",
}

#: The wait in front of the dump, word for word: 370 minutes are the six
#: hours a restore's step may take and ten more.
_GATE = (
    "if find /tmp/ic-restore-mark -mmin -370 2>/dev/null | grep -q .; then "
    "echo '[incubacloud] a restore of this instance is running: "
    "the daily copy waits until it ends'; fi; "
    "while find /tmp/ic-restore-mark -mmin -370 2>/dev/null | grep -q .; "
    "do sleep 60; done"
)

#: What the override adds for it.
_GATE_JOBS = {"JOB_100_WHAT": _GATE, "JOB_100_WHEN": "daily weekly"}


class TestTheArchiveHasTheSameCheck(BaseCase):

    def test_both_conditions_are_the_guards(self):
        """The copy an archive leaves alone is taken with the same dump:
        as fresh, and with the same end (review of 30-dec-2026)."""
        with file_open("incubacloud/scripts/backup_archive.sh") as f:
            script = f.read()
        self.assertIn('find "$dump" -mmin -60 ', script)
        self.assertIn('tail -c 300 "$dump" | grep -q "dump complete"', script)
        self.assertIn("-mmin -60 ", cloud_instance.BACKUP_DUMP_GUARD)
        self.assertIn("tail -c 300 ", cloud_instance.BACKUP_DUMP_GUARD)
        self.assertIn("'dump complete'", cloud_instance.BACKUP_DUMP_GUARD)


class TestTheWaitForARestore(BaseCase):
    """The command itself, run by a shell with ``sleep`` replaced."""

    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.mark = self.dir / "mark"
        (self.dir / "bin").mkdir()

    def _stub(self, name, body):
        """Put a command of the test's own ahead of the system's.

        :param str name: the command replaced
        :param str body: what it runs, with ``$MARK`` the mark's path
        """
        stub = self.dir / "bin" / name
        stub.write_text(f"#!/bin/sh\n{body}\n")
        stub.chmod(0o755)

    def _run(self, on_sleep):
        """Run the wait and return what it wrote and how often it slept.

        :param str on_sleep: what happens each time it sleeps
        :return: the finished process and the number of sleeps
        :rtype: tuple
        """
        self._stub("sleep", f'echo "$1" >> "$SLEPT"\n{on_sleep}')
        slept = self.dir / "slept"
        slept.write_text("")
        done = subprocess.run(
            ["sh", "-c", cloud_instance.backup_restore_gate(str(self.mark))],
            env=os.environ | {
                "MARK": str(self.mark), "SLEPT": str(slept),
                "PATH": f"{self.dir / 'bin'}:{os.environ['PATH']}",
            },
            capture_output=True, text=True, timeout=20, check=False,
        )
        return done, slept.read_text().split()

    def _age(self, minutes):
        """Leave a mark last touched *minutes* ago."""
        self.mark.touch()
        then = self.mark.stat().st_mtime - minutes * 60
        os.utime(self.mark, (then, then))

    def test_no_mark_no_wait(self):
        done, slept = self._run("exit 1")
        self.assertEqual((done.returncode, done.stdout, slept), (0, "", []))

    def test_an_expired_mark_holds_nothing(self):
        for minutes in (371, 7 * 60, 3 * 24 * 60):
            with self.subTest(minutes=minutes):
                self._age(minutes)
                done, slept = self._run("exit 1")
                self.assertEqual(
                    (done.returncode, done.stdout, slept), (0, "", []),
                )

    def test_a_find_that_fails_holds_nothing(self):
        self._age(0)
        self._stub("find", "echo broken >&2; exit 1")
        done, slept = self._run("exit 1")
        self.assertEqual((done.returncode, done.stdout, slept), (0, "", []))

    def test_it_waits_until_the_mark_goes(self):
        self._age(0)
        done, slept = self._run('[ "$(wc -l < "$SLEPT")" -lt 3 ] || rm "$MARK"')
        self.assertEqual(done.returncode, 0)
        self.assertEqual(
            done.stdout,
            "[incubacloud] a restore of this instance is running:"
            " the daily copy waits until it ends\n",
        )
        self.assertEqual(slept, ["60"] * 3)

    def test_a_mark_nobody_removes_ends_the_wait_by_its_age(self):
        """What a server that went down mid-restore leaves behind."""
        self._age(360)
        done, slept = self._run('touch -d "371 minutes ago" "$MARK"')
        self.assertEqual((done.returncode, slept), (0, ["60"]))
        self.assertTrue(self.mark.exists())

    def test_the_limit_is_a_step_s_cap_and_ten_minutes(self):
        self.assertEqual(DATABASE_LOAD_CAP_S // 60 + 10, 370)
        self.assertEqual(cloud_instance.backup_restore_gate(), _GATE)

    def test_the_scripts_mark_is_the_one_waited_for(self):
        for name in ("backup_restore.sh", "restore.sh"):
            with self.subTest(script=name), \
                    file_open(f"incubacloud/scripts/{name}") as f:
                self.assertEqual(
                    set(re.findall(r"/tmp/[\w.-]+", f.read())),
                    {cloud_instance.RESTORE_MARK},
                )


class TestBackupDumpGuard(_OverrideCase):

    def setUp(self):
        super().setUp()
        pin_template(self.env, "v10.0.8")
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.backup_backend_id", "0",
        )

    def _with_backend(self, owner="cron", backend_type="s3"):
        """Give the instance a backup destination of *backend_type*/*owner*."""
        values = {
            "name": f"guard-{backend_type}-{owner}",
            "backend_type": backend_type,
            "retention_owner": owner,
        }
        if backend_type == "sftp":
            values.update({
                "sftp_host": "backup.example.com", "sftp_user": "u1",
                "sftp_path": "backups", "sftp_auth_method": "password",
                "sftp_password": "guard-pw",
            })
        else:
            values["s3_bucket"] = "guard-bucket"
        backend = self.env["cloud.backup.backend"].create(values)
        if backend_type == "sftp":
            backend.sudo().write({"sftp_known_hosts": _known_hosts()})
        self.instance.backup_backend_id = backend

    def _backup_env(self, executor_cls=DeployInstanceExecutor,
                    job_type="deploy_instance", inst=None):
        """Return the backup service's override ``environment``, or None."""
        _raw, data = self._override(self._executor(executor_cls, job_type, inst))
        service = data["services"].get("backup")
        return None if service is None else service.get("environment", {})

    def test_the_guard_word_for_word(self):
        self.assertEqual(getattr(cloud_instance, "BACKUP_DUMP_GUARD", None), _GUARD)
        self._with_backend()
        self.assertEqual(self.instance._backup_copy_jobs(), _JOBS)

    def test_no_jobs_without_backups(self):
        self.assertEqual(self.instance._backup_copy_jobs(), {})

    def test_both_copies_ride_the_override_for_every_owner(self):
        """Whoever deletes the old copies, and on either image."""
        for backend_type, owner in (
            ("s3", "cron"), ("s3", "lifecycle"), ("s3", "none"),
            ("sftp", "cron"), ("sftp", "none"),
        ):
            with self.subTest(backend_type=backend_type, owner=owner):
                self._with_backend(owner, backend_type)
                env = self._backup_env()
                for name, job in _JOBS.items():
                    self.assertEqual(env[name], job.replace("$", "$$"))

    def test_the_rebuild_carries_them(self):
        """Instances already deployed take the guard on their next rebuild."""
        self._with_backend()
        env = self._backup_env(RebuildInstanceExecutor, "rebuild_instance")
        for name, job in _JOBS.items():
            self.assertEqual(env[name], job.replace("$", "$$"))

    def test_compose_hands_the_container_the_command_as_it_ran(self):
        """Read as compose reads ``$$``, the container gets one ``$`` each."""
        self._with_backend()
        env = self._backup_env()
        for name, job in _JOBS.items():
            with self.subTest(job=name):
                self.assertEqual(_compose_env(f"X={env[name]}")["X"], job)

    def test_no_dollar_but_the_container_s_own_and_no_double_quote(self):
        """The job runner substitutes its environment before the shell reads
        the command: no ``$( )``, no other variable, no double quote."""
        self._with_backend()
        for name, job in self.instance._backup_copy_jobs().items():
            with self.subTest(job=name):
                rest = job
                for var in ("$SRC", "$PGDATABASE", "$DST"):
                    rest = rest.replace(var, "")
                self.assertNotIn("$", rest)
                for text in ('"', " #", "\n"):
                    self.assertNotIn(text, job)

    def test_the_wait_rides_the_override_ahead_of_the_dump(self):
        """On a deploy and on the rebuild of an instance already deployed."""
        self._with_backend()
        self.assertEqual(self.instance._backup_restore_gate_jobs(), _GATE_JOBS)
        for executor_cls, job_type in (
            (DeployInstanceExecutor, "deploy_instance"),
            (RebuildInstanceExecutor, "rebuild_instance"),
        ):
            with self.subTest(job_type=job_type):
                env = self._backup_env(executor_cls, job_type)
                for name, value in _GATE_JOBS.items():
                    self.assertEqual(_compose_env(f"X={env[name]}")["X"], value)

    def test_the_wait_has_nothing_the_job_runner_or_compose_reads(self):
        for text in ("$", '"', " #", "\n", "`"):
            self.assertNotIn(text, _GATE)

    def test_no_wait_without_backups(self):
        self.assertEqual(self.instance._backup_restore_gate_jobs(), {})
        raw, _data = self._override(
            self._executor(DeployInstanceExecutor, "deploy_instance"),
        )
        self.assertNotIn("JOB_100", raw)

    def test_the_dump_job_is_the_image_s(self):
        """``JOB_200_WHAT`` stays the image's: ``backup_archive.sh`` reuses it."""
        self._with_backend()
        self.assertNotIn("JOB_200_WHAT", self._backup_env())

    def test_backup_env_does_not_carry_them(self):
        self._with_backend()
        content = self._executor(
            DeployInstanceExecutor, "deploy_instance",
        )._backup_env_content()
        self.assertNotIn("JOB_100_WH", content)
        self.assertNotIn("JOB_300_WHAT", content)
        self.assertNotIn("JOB_500_WHAT", content)

    def test_no_backup_service_no_entry(self):
        """Without a destination there is no backup service to override."""
        self.assertIsNone(self._backup_env())

    def test_a_staging_with_a_destination_renders_no_backup_service(self):
        """A destination does not make a staging run backups: nothing to guard."""
        staging = self.env["cloud.instance"].create({
            "name": "guardstaging",
            "project_id": self.project.id,
            "environment": "staging",
            "host_id": self.host.id,
        })
        staging.backup_backend_id = self.env["cloud.backup.backend"].create({
            "name": "guard-staging", "backend_type": "s3", "s3_bucket": "gs",
        })
        self.assertNotIn("backup", staging.expected_services())
        self.assertIsNone(self._backup_env(inst=staging))
