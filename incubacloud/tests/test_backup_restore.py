"""Tier 1 — the ordering + abort contract of BackupRestoreExecutor.

Since Phase 3 the container-side steps run ``scripts/backup_restore.sh``
instead of composing bash, so this pins the *wiring*: the restore step
aborts before the destructive dropdb/createdb steps, each destructive
step stops on failure, and each step invokes the right script operation.
The shell behaviour (the ON_ERROR_STOP import, the ``$SRC``/``$DST``
isolation) is covered by ``tests/shell/backup_restore.bats``.
"""
import asyncio
import shlex
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from odoo.tests.common import BaseCase


def _make_executor(time='2026-01-01T00:00:00', dbname='prod',
                   auto_update=True):
    from odoo.addons.incubacloud.models.backup_restore_executor import (
        BackupRestoreExecutor,
    )
    inst = SimpleNamespace(
        name='inst',
        postgres_dbname=dbname,
        postgres_username='odoo',
        environment='production',
        auto_update=auto_update,
    )
    job = SimpleNamespace(id=99, instance_id=inst, payload={'time': time})
    ex = object.__new__(BackupRestoreExecutor)
    ex.job = job
    ex._inst_dir = lambda i: f"~/projects/{i.name}"
    ex._scripts_requested = False
    ex._scripts_uploaded = False
    ex._script_overlay_cache = None
    return ex


def _find(cmds, label_substring):
    for tup in cmds:
        if label_substring in tup[0]:
            return tup
    raise AssertionError(f"No command labelled like {label_substring!r}")


def _op(tup):
    """Return the script operation a command invokes."""
    return shlex.split(tup[1])[2]


class TestBackupRestoreCommands(BaseCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cmds = _make_executor().get_commands()

    def test_latest_reaches_duplicity_as_now(self):
        # ``dup restore --time latest`` is refused: every revive of an
        # archived copy, which asks for 'latest', failed on it.
        cmds = _make_executor(time='latest').get_commands()
        step = _find(cmds, "Restore from backup")[1]
        self.assertNotIn('latest', step)
        self.assertIn('now', step)

    def test_the_base_url_is_written_only_when_asked(self):
        """An archived instance back without a domain another one uses: its
        copy still names it, and its mails would link to the other one."""
        ex = _make_executor(time='latest')
        self.assertNotIn("Reset base URL", [tup[0] for tup in ex.get_commands()])
        ex.job.payload['reset_base_url'] = True
        for url, told in (("https://own.example.com", True), ("", False)):
            with self.subTest(url=url), patch.object(
                type(ex), "_base_url", autospec=True, return_value=url,
            ):
                cmds = ex.get_commands()
                labels = [tup[0] for tup in cmds]
                self.assertEqual("Reset base URL" in labels, told)
                if told:
                    self.assertEqual(
                        shlex.split(_find(cmds, "Reset base URL")[1])[2:],
                        [
                            "set-base-url", "~/projects/inst", "odoo", "prod",
                            url, "http://localhost:8069",
                        ],
                    )
                    at = labels.index("Reset base URL")
                    self.assertEqual(labels[at - 1], "Import SQL")
                    self.assertEqual(labels[at + 1], "Update changed modules")

    def test_the_health_probe_waits_for_a_restore(self):
        # It stops Odoo; graded then, an instance being revived goes to draft.
        from odoo.addons.incubacloud.models.instance_health_executor import (
            _BLOCKING_JOB_TYPES,
        )
        self.assertIn('backup_restore', _BLOCKING_JOB_TYPES)

    def test_restore_step_has_stop_on_failure(self):
        # A failed dup restore must abort before dropdb/createdb, or the
        # production database is destroyed and a stale/absent dump imported.
        tup = _find(self.cmds, "Restore from backup")
        self.assertEqual(len(tup), 3, "restore step is missing its opts dict")
        self.assertTrue(tup[2].get("stop_on_failure"))

    def test_each_step_invokes_its_script_operation(self):
        self.assertEqual(_op(_find(self.cmds, "Restore from backup")), "restore")
        self.assertEqual(_op(_find(self.cmds, "Drop database")), "dropdb")
        self.assertEqual(_op(_find(self.cmds, "Create database")), "createdb")
        self.assertEqual(_op(_find(self.cmds, "Import SQL")), "import-sql")

    def test_dropdb_createdb_import_stop_on_failure(self):
        for label in ("Drop database", "Create database", "Import SQL"):
            tup = _find(self.cmds, label)
            self.assertTrue(
                tup[2].get("stop_on_failure"),
                f"{label} must stop on failure",
            )

    def test_restore_precedes_dropdb(self):
        labels = [t[0] for t in self.cmds]
        self.assertLess(
            labels.index("Restore from backup"),
            labels.index("Drop database"),
        )

    def test_the_long_steps_run_apart(self):
        """Phase 3 (12-nov-2026): duplicity's restore, the import and the
        update run apart on the server; the short ones stay attached."""
        apart = {
            label: opts for label, _cmd, *rest in self.cmds
            for opts in rest if opts.get("detached")
        }
        self.assertEqual(apart, {
            "Restore from backup": {"stop_on_failure": True, "detached": True},
            "Import SQL": {
                "stop_on_failure": True, "detached": True, "timeout": 21600,
            },
            "Update changed modules": {"stop_on_failure": True, "detached": True},
        })



class TestBackupRestoreUpdatesModules(BaseCase):
    """A restored backup gets its modules updated to the instance's code.

    The backup was taken under the code of its day, and a revive rebuilds
    the instance from its branch: Odoo started on it as it came served
    today's code over that day's schema until the next rebuild.
    """

    _LABEL = "Update changed modules"

    def test_the_update_runs_between_the_import_and_the_start(self):
        labels = [t[0] for t in _make_executor().get_commands()]
        self.assertLess(labels.index("Import SQL"), labels.index(self._LABEL))
        self.assertLess(
            labels.index(self._LABEL), labels.index("Start instance"),
        )

    def test_it_is_the_rebuild_s_update_and_stops_the_job(self):
        step = _find(_make_executor(dbname='main').get_commands(), self._LABEL)
        argv = shlex.split(step[1])
        self.assertTrue(argv[1].endswith("/cron_guard.sh"))
        self.assertEqual(argv[2:], ["update", "~/projects/inst", "main", "odoo"])
        self.assertTrue(step[2].get("stop_on_failure"))

    def test_an_instance_without_auto_update_is_left_alone(self):
        labels = [
            t[0] for t in _make_executor(auto_update=False).get_commands()
        ]
        self.assertNotIn(self._LABEL, labels)
        self.assertEqual(labels[-1], "Start instance")

    def test_a_failed_update_leaves_the_instance_in_error_saying_why(self):
        from odoo.addons.incubacloud.models.backup_restore_executor import (
            BackupRestoreExecutor,
        )
        from odoo.addons.incubacloud.models.cloud_instance import CloudInstance

        ex = _make_executor()
        inst = MagicMock(spec=CloudInstance)
        ex.job.instance_id = inst
        lines = []
        with patch.object(
            BackupRestoreExecutor, "_sys", autospec=True,
            side_effect=lambda _self, line: lines.append(line),
        ):
            asyncio.run(ex.on_failure(
                {self._LABEL: {"exit_status": 1, "stdout": ""}},
                [f"'{self._LABEL}' exited with status 1"],
            ))
        inst.write.assert_called_once_with({'status': 'error'})
        self.assertTrue(any("Odoo was left stopped" in line for line in lines))
        self.assertFalse(any("inconsistent state" in line for line in lines))


class TestBackupRestorePointOfNoReturn(BaseCase):
    """From the drop of the database on, a stop of a backup's restore is refused.

    Stopped there the database is left missing, half loaded or half
    updated, and the stop only kills the ``docker compose exec`` client:
    ``psql`` goes on inside the container.
    """

    def test_the_drop_is_the_point(self):
        ex = _make_executor()
        self.assertEqual(ex._no_return_from, "Drop database")
        labels = [t[0] for t in ex.get_commands()]
        self.assertIn(ex._no_return_from, labels)


class TestBackupRestoreCutOff(BaseCase):
    """A backup's restore cut off halfway ends in error, saying where.

    A connection that dropped, or a step out of its time, ended the run
    with no outcome: Odoo stopped, the instance said nothing of it.
    """

    def _abort(self, ran, running, exc=None):
        """Run ``on_abort`` after *ran*, with *running* cut off."""
        from odoo.addons.incubacloud.models.backup_restore_executor import (
            BackupRestoreExecutor,
        )
        from odoo.addons.incubacloud.models.cloud_instance import CloudInstance

        ex = _make_executor()
        inst = MagicMock(spec=CloudInstance)
        ex.job.instance_id = inst
        ex._step_results = ran
        ex._running_step = running
        lines = []
        with patch.object(
            BackupRestoreExecutor, "_sys", autospec=True,
            side_effect=lambda _self, line: lines.append(line),
        ):
            asyncio.run(ex.on_abort(exc or TimeoutError("3600 s")))
        return inst, lines

    def test_an_update_cut_off_leaves_the_instance_in_error(self):
        inst, lines = self._abort(
            {"Import SQL": {"exit_status": 0, "stdout": ""}},
            "Update changed modules",
        )
        inst.write.assert_called_once_with({'status': 'error'})
        self.assertTrue(any("did not end" in line for line in lines))
        self.assertTrue(any("Odoo was left stopped" in line for line in lines))

    def test_an_import_cut_off_says_not_to_start_the_instance(self):
        """It may go on in its container: what is there is not known."""
        inst, lines = self._abort(
            {"Drop database": {"exit_status": 0, "stdout": ""}}, "Import SQL",
        )
        inst.write.assert_called_once_with({'status': 'error'})
        self.assertTrue(any("'Import SQL' did not end" in line for line in lines))
        self.assertIn(
            "⚠ The restore failed, and what it left in the database's place"
            " could not be read. Odoo was left stopped: do not start the"
            " instance; restore again.", lines,
        )

    def test_a_run_cut_before_its_steps_leaves_the_instance_alone(self):
        inst, lines = self._abort(None, None, exc=RuntimeError("no host"))
        inst.write.assert_not_called()
        self.assertEqual(lines[0], "✗ RuntimeError: no host")

    def test_a_run_cut_before_its_steps_says_it_did_not_start(self):
        """No step ran: the log says so, that nothing changed, and what to do."""
        inst, lines = self._abort(None, None, exc=RuntimeError("no host"))
        self.assertEqual(len(lines), 2)
        said = lines[1]
        self.assertIn("did not start", said)
        self.assertIn("as it was", said)
        self.assertIn("try the restore again", said.lower())
        self.assertIn("contact", said.lower())

    def test_a_run_cut_after_a_step_started_does_not_say_it_did_not_start(self):
        for ran, running in (({}, "Stop Odoo"), ({}, "Import SQL")):
            inst, lines = self._abort(ran, running)
            self.assertFalse(any("did not start" in line for line in lines))


class TestBackupRestoreSaysWhatIsLeft(BaseCase):
    """A backup's restore that failed says which database is there.

    Never to start the instance once the database was dropped: the way out
    is to restore again (30-dec-2026).
    """

    _DONE = {"exit_status": 0, "stdout": ""}

    def _fail(self, results):
        """Run ``parse_results`` and ``on_failure`` on *results*.

        :return: the job's log, and whether the backup taken first was
            looked for
        """
        from odoo.addons.incubacloud.models import _restore_left
        from odoo.addons.incubacloud.models.backup_restore_executor import (
            BackupRestoreExecutor,
        )
        from odoo.addons.incubacloud.models.cloud_instance import CloudInstance

        ex = _make_executor()
        inst = MagicMock(spec=CloudInstance)
        inst.environment = "production"
        ex.job.instance_id = inst
        lines = []
        with patch.object(
            BackupRestoreExecutor, "_sys", autospec=True,
            side_effect=lambda _self, line: lines.append(line),
        ), patch.object(
            _restore_left, "backup_taken_first", autospec=True,
            return_value=SimpleNamespace(id=41),
        ) as taken:
            asyncio.run(ex.on_failure(results, ex.parse_results(results)))
        inst.write.assert_called_with({'status': 'error'})
        self.assertFalse(any("manually" in line for line in lines))
        return lines, taken.called

    def test_a_failure_before_the_drop_keeps_the_database(self):
        lines, taken = self._fail({"Restore from backup": {
            "exit_status": 1, "stdout": "",
        }})
        self.assertEqual(lines[1:], [
            "⚠ The restore failed before the instance's database was"
            " replaced: the instance keeps the database it had. Odoo was left"
            " stopped: start the instance.",
        ])
        self.assertFalse(taken)

    def test_a_drop_that_failed_keeps_the_database(self):
        lines, _taken = self._fail({
            "Restore from backup": self._DONE,
            "Drop database": {"exit_status": 1, "stdout": ""},
        })
        self.assertIn("keeps the database it had", lines[1])

    def test_a_backup_without_a_complete_dump_says_so_and_nothing_else(self):
        lines, _taken = self._fail({"Restore from backup": {
            "exit_status": 30, "stdout": "",
        }})
        self.assertEqual(lines, [
            "✗ The backup of that date holds no complete dump of the"
            " database. Nothing was restored: the instance keeps the database"
            " it had. Odoo was left stopped: start the instance, and restore"
            " the backup of another date.",
        ])

    def test_a_failed_duplicity_does_not_talk_of_the_dump(self):
        """Any exit but 30 is a plain failure: the dump text is for 30 only."""
        lines, _taken = self._fail({"Restore from backup": {
            "exit_status": 1, "stdout": "",
        }})
        self.assertEqual(lines[0], "✗ 'Restore from backup' exited with status 1")
        self.assertFalse(any("dump" in line for line in lines))

    def test_a_backup_that_ran_during_the_restore_says_so(self):
        lines, _taken = self._fail({"Restore from backup": {
            "exit_status": 28, "stdout": "",
        }})
        self.assertEqual(lines[0], (
            "✗ A backup of this instance is running on its server."
            " Nothing was restored: wait until it ends."
        ))
        self.assertFalse(any("exited with status" in line for line in lines))

    def test_a_load_that_failed_leaves_no_database_and_names_the_backup(self):
        failed = {"exit_status": 3, "stdout": "x\n[incubacloud] left: none\n"}
        for steps in (
            {"Create database": failed},
            {"Create database": self._DONE, "Import SQL": failed},
        ):
            with self.subTest(failed=list(steps)[-1]):
                lines, _taken = self._fail({"Drop database": self._DONE, **steps})
                self.assertEqual(lines[1:], [
                    "⚠ The restore failed once the instance's database had"
                    " been replaced: the instance was left without a database,"
                    " with Odoo stopped. Restore again.",
                    "The backup taken before this restore (job 41) holds the"
                    " database as it was: restore it from the Backups tab.",
                ])

    def test_what_is_not_known_is_said_so(self):
        """The locked database could not be put, or the step never ended."""
        for step in (
            {"exit_status": 3, "stdout": "[incubacloud] left: unknown\n"},
            {"exit_status": None, "stdout": ""},
        ):
            lines, taken = self._fail({
                "Drop database": self._DONE, "Create database": self._DONE,
                "Import SQL": step,
            })
            self.assertIn("do not start the instance; restore again", lines[1])
            self.assertIn("(job 41) holds the database as it was", lines[2])
            self.assertTrue(taken)
        lines, _taken = self._fail({"Drop database": {
            "exit_status": None, "stdout": "",
        }})
        self.assertIn("do not start the instance", lines[1])

    def test_a_start_that_failed_on_the_restored_database_says_only_that(self):
        lines, taken = self._fail({
            "Drop database": self._DONE, "Create database": self._DONE,
            "Import SQL": self._DONE,
            "Start instance": {"exit_status": 1, "stdout": ""},
        })
        self.assertEqual(lines, ["✗ 'Start instance' exited with status 1"])
        self.assertFalse(taken)


class TestARestoreWaitsForNoBackup(BaseCase):
    """A restore is refused, Odoo still up, while a copy of the instance runs.

    The backup container's own cron dumps today's database into the file
    the restore loads (review of 30-dec-2026).
    """

    def _before(self, exit_status):
        """Run ``before_execute`` with a server that answers *exit_status*.

        :return: the commands it was asked
        """
        from odoo.addons.incubacloud.models.backup_restore_executor import (
            BackupRestoreExecutor,
        )
        from odoo.addons.incubacloud.models.transport import (
            CommandResult, SSHTransport,
        )
        ex = _make_executor(auto_update=False)
        transport = MagicMock(spec=SSHTransport)
        transport.run = AsyncMock(
            return_value=CommandResult(stdout="", exit_status=exit_status),
        )
        with patch.object(
            BackupRestoreExecutor, "_refuse_unapplied_rebuild", autospec=True,
        ), patch.object(BackupRestoreExecutor, "_upload_scripts", autospec=True):
            asyncio.run(ex.before_execute(transport))
        return [call.args[0] for call in transport.run.call_args_list]

    def test_it_is_refused_while_one_runs(self):
        from odoo.addons.incubacloud.models.abstract_executor import JobRefused

        with self.assertRaisesRegex(JobRefused, "backup of this instance is running"):
            self._before(28)

    def test_it_goes_on_without_one(self):
        (command,) = self._before(0)
        self.assertEqual(shlex.split(command)[2], "refuse-busy")

    def test_the_dump_loaded_is_the_one_restored(self):
        """The restore is told the database, whose dump it sets apart."""
        argv = shlex.split(_find(
            _make_executor(dbname="acme").get_commands(), "Restore from backup",
        )[1])
        self.assertEqual(argv[2], "restore")
        self.assertEqual(argv[4], "acme")


class TestBackupRestoreSaysWhichCode(BaseCase):
    """The log says which code a restored backup's modules are updated to.

    Restoring production to undo a bad deployment, with the code still the
    deployment's, migrates the database again: the log names the branches
    and pinned commits before the restore starts.
    """

    def _said(self, auto_update=True):
        """Run ``before_execute``; return what it wrote to the log."""
        from odoo.addons.incubacloud.models.backup_restore_executor import (
            BackupRestoreExecutor,
        )
        ex = _make_executor(auto_update=auto_update)
        inst = ex.job.instance_id
        inst.odoo_version = '17.0'
        inst.odoo_commit_sha = False
        inst.repo_ids = [
            SimpleNamespace(
                url='https://github.com/acme/addons.git', branch='17.0',
                commit_sha=False,
            ),
            SimpleNamespace(
                url='https://gitlab.example.com/acme/sub/extra', branch='main',
                commit_sha='0123456789abcdef',
            ),
        ]
        lines = []
        # The server's answer on a rebuild left unapplied is not this
        # test's (test_rebuild_unapplied_mark).
        with patch.object(
            BackupRestoreExecutor, "_sys", autospec=True,
            side_effect=lambda _self, line: lines.append(line),
        ), patch.object(
            BackupRestoreExecutor, "_refuse_unapplied_rebuild", autospec=True,
        ), patch.object(
            BackupRestoreExecutor, "_refuse_running_backup", autospec=True,
        ):
            asyncio.run(ex.before_execute(None))
        return lines

    def test_it_names_the_branches_and_pins(self):
        said = self._said()
        self.assertEqual(len(said), 1)
        self.assertIn("Odoo 17.0", said[0])
        self.assertIn("acme/addons on 17.0", said[0])
        self.assertIn("acme/sub/extra on main pinned to 0123456789ab", said[0])
        self.assertIn("revert its code first", said[0])

    def test_without_auto_update_it_says_nothing(self):
        self.assertEqual(self._said(auto_update=False), [])
