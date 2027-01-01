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

from ..models.transport import CommandResult, SSHTransport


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
            # Before the drop, and large backups take longer than an hour
            # to come back from the store (31-dec-2026).
            "Restore from backup": {
                "stop_on_failure": True, "detached": True, "timeout": 21600,
            },
            "Import SQL": {
                "stop_on_failure": True, "detached": True, "timeout": 21600,
            },
            # Past the drop a stop is refused: it keeps the hour, so that a
            # hung update does not hold the job for six.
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
        self.assertEqual(labels[-2:], ["Start instance", "Let the daily copy run"])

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


class TestBackupRestoreHoldsTheDailyCopy(BaseCase):
    """The daily copy waits until the update and the start are over.

    ``Import SQL`` removed the mark it waits for, and the dump began with
    the update: an ``ALTER TABLE`` waited for the dump, or a deadlock
    aborted the update, with the database already loaded.
    """

    _LABEL = "Let the daily copy run"

    def test_the_last_step_lets_it_run(self):
        for auto_update in (True, False):
            with self.subTest(auto_update=auto_update):
                cmds = _make_executor(
                    dbname="main", auto_update=auto_update,
                ).get_commands()
                self.assertEqual(
                    [step[0] for step in cmds[-2:]],
                    ["Start instance", self._LABEL],
                )
                argv = shlex.split(cmds[-1][1])
                # Exits 0 when the container does not answer: its log
                # does not say a restore that went well has a failed step.
                self.assertTrue(argv[1].endswith("/restore.sh"))
                self.assertEqual(
                    argv[2:], ["release-daily-copy", "~/projects/inst"],
                )

    def test_it_never_fails_the_restore(self):
        """The mark it could not remove expires."""
        ex = _make_executor()
        step = _find(ex.get_commands(), self._LABEL)
        self.assertFalse(any(opts.get("stop_on_failure") for opts in step[2:]))
        self.assertEqual(ex.parse_results({
            "Start instance": {"exit_status": 0, "stdout": ""},
            self._LABEL: {"exit_status": 1, "stdout": ""},
        }), [])

    def test_the_steps_after_the_load_fit_in_the_wait(self):
        """The mark is touched when the load ends, and not after."""
        from odoo.addons.incubacloud.models._restore_left import (
            DATABASE_LOAD_CAP_S,
        )
        from odoo.addons.incubacloud.models.transport import (
            DEFAULT_SSH_COMMAND_TIMEOUT,
        )
        ex = _make_executor()
        ex.job.payload["reset_base_url"] = True
        with patch.object(
            type(ex), "_base_url", autospec=True,
            return_value="https://own.example.com",
        ):
            cmds = ex.get_commands()
        labels = [step[0] for step in cmds]
        after = cmds[labels.index("Import SQL") + 1:labels.index(self._LABEL)]
        self.assertEqual(len(after), 4)
        longest = sum(
            (step[2] if len(step) == 3 else {}).get("timeout")
            or DEFAULT_SSH_COMMAND_TIMEOUT for step in after
        )
        self.assertLess(longest, DATABASE_LOAD_CAP_S)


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
            BackupRestoreExecutor, "_discard_dump_set_apart", autospec=True,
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


class TestBackupRestoreDiscardsTheDumpSetApart(BaseCase):
    """A restore that ends before its import leaves no dump in $SRC.

    ``Restore from backup`` sets the backup's dump apart as
    ``<database>.sql.restored``; the container's next copies carry whatever
    is in $SRC. ``Import SQL`` removes it itself, so the end hook asks for
    it only when the import never started. Stopped or cut during ``Restore
    from backup``, duplicity goes on in the container: the discard is asked
    too, and the script then sets nothing apart.
    """

    _DONE = {"exit_status": 0, "stdout": ""}

    _RUN_DIR = "/var/tmp/incubacloud-job-run"

    def _end(self, results, fails=False, exit_status=0, hook="on_failure",
             running="Create database"):
        """End a restore with *results*, as its end hooks do.

        :param dict results: what the steps answered
        :param bool fails: whether the server cannot be reached
        :param int exit_status: what the script answers
        :param str hook: ``on_failure``; or ``on_abort`` or
            ``on_cancelled_running``, with *running* never ended after
            *results*
        :param str running: the step a cut or a stop found running
        :return: the commands the host was given, the job's log, and the
            events of the staging (upload of the scripts, their removal)
        """
        from odoo.addons.incubacloud.models.abstract_executor import JobCancelled
        from odoo.addons.incubacloud.models.backup_restore_executor import (
            BackupRestoreExecutor,
        )
        from odoo.addons.incubacloud.models.cloud_host import CloudHost
        from odoo.addons.incubacloud.models.cloud_instance import CloudInstance

        ex = _make_executor()
        inst = MagicMock(spec=CloudInstance)
        inst.name = "inst"
        inst.environment = "production"
        inst.postgres_dbname = "prod"
        ex.job.instance_id = inst
        transport = MagicMock(spec=SSHTransport)
        transport.run.return_value = CommandResult(
            stdout="", exit_status=exit_status,
        )
        host = MagicMock(spec=CloudHost)
        opened = host.get_transport.return_value
        if fails:
            opened.__aenter__.side_effect = OSError("host down")
        else:
            opened.__aenter__.return_value = transport
        ex._host_record = host
        # As the run left it: its directory, with the scripts in it. A step
        # that failed finds it still there, for the run to remove after
        # ``on_failure``; a cut or a stop, already removed.
        ex._job_dir_path = self._RUN_DIR
        ex._job_dir_created = True
        ex._scripts_requested = ex._scripts_uploaded = True
        ex._private_uploads = ()
        events, lines = [], []
        with patch.object(
            BackupRestoreExecutor, "_sys", autospec=True,
            side_effect=lambda _self, line: lines.append(line),
        ), patch.object(
            BackupRestoreExecutor, "_upload_scripts", autospec=True,
            side_effect=lambda executor, _t: events.append(
                ("upload", executor._job_dir_path, executor._scripts_uploaded),
            ),
        ), patch.object(
            BackupRestoreExecutor, "_discard_staging", autospec=True,
            side_effect=lambda executor, _t: events.append(
                ("discard", executor._job_dir_path),
            ),
        ), patch.object(
            BackupRestoreExecutor, "_say_backup_taken_first", autospec=True,
        ):
            if hook == "on_failure":
                asyncio.run(ex.on_failure(results, ["failed"]))
            else:
                ex._step_results = results
                ex._running_step = running
                if hook == "on_abort":
                    asyncio.run(ex.on_abort(RuntimeError("cut")))
                else:
                    asyncio.run(ex.on_cancelled_running(
                        results, JobCancelled("stopped"),
                    ))
        commands = [c.args[0] for c in transport.run.call_args_list]
        # What the run does after ``on_failure`` (``_async_entry``).
        transport.run.reset_mock()
        asyncio.run(ex._discard_staging(transport))
        self.removed_after = [c.args[0] for c in transport.run.call_args_list]
        return commands, lines, events

    def test_a_drop_that_failed_discards_the_dump(self):
        commands, _lines, events = self._end({
            "Restore from backup": self._DONE,
            "Drop database": {"exit_status": 1, "stdout": ""},
        })
        self.assertEqual(len(commands), 1)
        self.assertEqual(
            shlex.split(commands[0])[2:],
            ["discard-dump", "~/projects/inst", "prod"],
        )
        self.assertEqual(
            [event[0] for event in events], ["upload", "discard"],
        )

    def test_the_scripts_go_up_again_to_a_directory_of_their_own(self):
        """The run's may be gone: the script would be found no more."""
        commands, _lines, events = self._end({"Restore from backup": self._DONE})
        _kind, directory, uploaded = events[0]
        self.assertNotEqual(directory, self._RUN_DIR)
        self.assertFalse(uploaded)
        self.assertIn(f"bash {directory}/scripts/backup_restore.sh", commands[0])
        self.assertEqual(events[1], ("discard", directory))

    def test_a_stop_or_a_cut_before_the_import_discards_it_too(self):
        for steps in (
            {"Restore from backup": self._DONE},
            {"Restore from backup": self._DONE, "Drop database": self._DONE},
            {"Restore from backup": self._DONE, "Drop database": self._DONE,
             "Create database": {"exit_status": 3, "stdout": ""}},
        ):
            with self.subTest(ran=list(steps)):
                commands, _lines, _events = self._end(steps, hook="on_abort")
                self.assertEqual(len(commands), 1)
                self.assertIn("discard-dump", commands[0])

    def test_the_run_still_removes_its_own_directory(self):
        """A step that failed with a status: the run cleans up after the hook."""
        steps = {
            "Restore from backup": self._DONE,
            "Drop database": {"exit_status": 1, "stdout": ""},
        }
        for fails in (False, True):
            with self.subTest(fails=fails):
                self._end(steps, fails=fails)
                self.assertEqual(self.removed_after, [f"rm -rf {self._RUN_DIR}"])

    def test_a_stop_or_a_cut_during_the_restore_discards_it_too(self):
        """The step is not among the results of a stop; duplicity goes on."""
        for hook in ("on_cancelled_running", "on_abort"):
            with self.subTest(hook=hook):
                commands, lines, _events = self._end(
                    {"Stop Odoo": self._DONE}, hook=hook,
                    running="Restore from backup",
                )
                self.assertEqual(len(commands), 1)
                self.assertIn("discard-dump", commands[0])
                self.assertIn("keeps the database it had", lines[-1])

    def test_a_stop_before_the_restore_discards_nothing(self):
        commands, _lines, _events = self._end(
            {}, hook="on_cancelled_running", running="Stop Odoo",
        )
        self.assertEqual(commands, [])

    def test_an_import_that_started_removes_its_own_dump(self):
        """It removes the file whichever way it ends, and may still run."""
        for imported in (
            self._DONE, {"exit_status": 1, "stdout": ""},
            {"exit_status": None, "stdout": ""},
        ):
            with self.subTest(import_=imported):
                commands, _lines, events = self._end({
                    "Restore from backup": self._DONE,
                    "Drop database": self._DONE,
                    "Create database": self._DONE,
                    "Import SQL": imported,
                })
                self.assertEqual(commands, [])
                self.assertEqual(events, [])

    def test_a_restore_that_set_nothing_apart_discards_nothing(self):
        """No dump, or a copy that ran meanwhile: it exits before the move."""
        for exit_status in (1, 28, 30):
            with self.subTest(exit_status=exit_status):
                commands, _lines, _events = self._end({"Restore from backup": {
                    "exit_status": exit_status, "stdout": "",
                }})
                self.assertEqual(commands, [])
        commands, _lines, _events = self._end({})
        self.assertEqual(commands, [])

    def test_a_server_that_cannot_be_reached_says_so(self):
        for fails, exit_status in ((True, 0), (False, 1)):
            with self.subTest(fails=fails, exit_status=exit_status):
                _commands, lines, _events = self._end(
                    {"Restore from backup": self._DONE},
                    fails=fails, exit_status=exit_status,
                )
                said = [line for line in lines if "could not be removed" in line]
                self.assertEqual(len(said), 1)
                self.assertIn("next restore", said[0])

    def test_a_dump_removed_says_nothing(self):
        _commands, lines, _events = self._end({"Restore from backup": self._DONE})
        self.assertFalse(any("could not be removed" in line for line in lines))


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
