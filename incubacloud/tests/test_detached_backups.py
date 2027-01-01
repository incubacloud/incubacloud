"""The copies and downloads run their long steps apart on their server.

Phase 3 (12-nov-2026): the dump, duplicity's restore and the packaging
of a copy or a download run apart, as the restores' long steps do. What
follows them fetches the archive through the panel (SFTP, then an
attachment): it cannot run apart, so an attempt that ran long leaves it
to a fresh one (``_outcome_needs_room``). A download handed over on its
server for a chained restore fetches nothing, and a copy of a production
goes to the backup store. A neutralized download that is stopped drops
its throwaway database in the job's own directory, the one its checkpoint
names, whoever closes it.
"""
import asyncio
import collections
import contextlib
import json
import re
import shlex
import time
from unittest.mock import MagicMock, patch

from odoo.tests.common import TransactionCase

from ..models import backup_delivery
from ..models.abstract_executor import (
    CANCELLED_WHILE_RUNNING,
    JobCancelled,
    JobWorkerLost,
    handoff_dir,
)
from ..models.backup_create_executor import BackupCreateExecutor
from ..models.backup_download_executor import BackupDownloadExecutor
from ..models.backup_download_neutralized_executor import (
    BackupDownloadNeutralizedExecutor,
)
from ..models.transport import CommandResult, SSHTransport
from ..restore_space import RESERVE_BYTES

#: A job directory pinned for the tests: it is random in a run.
_JOB_DIR = "/tmp/.incubacloud-job-00112233aabbccdd"

#: What ``shutil.disk_usage`` answers.
_DiskUsage = collections.namedtuple("_DiskUsage", "total used free")


class _BackupCase(TransactionCase):
    """A host with a deployed production and a deployed staging."""

    def setUp(self):
        """The host and the two instances."""
        super().setUp()
        self.host = self.env["cloud.host"].create({
            "name": "apart-backups", "ip_address": "192.0.2.97",
            "user": "ubuntu", "wildcard_domain": "apart-backups.example.com",
        })
        project = self.env["cloud.project"].create({"name": "apart-backups"})
        self.prod, self.staging = self.env["cloud.instance"].create([
            {
                "name": f"apart-{environment}", "project_id": project.id,
                "environment": environment, "host_id": self.host.id,
                "state": "deployed", "odoo_version": "19.0",
            }
            for environment in ("production", "staging")
        ])

    def _executor(self, cls, inst, payload):
        """An executor of *cls* for a job of its type on *inst*.

        :rtype: AbstractExecutor
        """
        job = self.env["cloud.job"].sudo().create({
            "name": cls._job_type, "host_id": self.host.id,
            "instance_id": inst.id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", cls._job_type)], limit=1,
            ).id,
            "payload": payload,
            "queue_job_uuid": f"apart-{cls._job_type}-{inst.id}",
        })
        executor = cls(job, self.host)
        executor._job_dir_path = _JOB_DIR
        return executor

    @staticmethod
    def _apart(commands):
        """Return ``{label: options}`` of the steps marked ``detached``."""
        return {
            step[0]: step[2] for step in commands
            if len(step) == 3 and step[2].get("detached")
        }


class TestTheStepsApart(_BackupCase):
    """Which steps of each copy and download run apart, with their options."""

    def test_a_copy(self):
        """The dump of a staging, and the backup store's run of a production."""
        staging = self._executor(BackupCreateExecutor, self.staging, {})
        self.assertEqual(self._apart(staging.get_commands()), {
            "Create backup": {"stop_on_failure": True, "detached": True},
        })
        prod = self._executor(BackupCreateExecutor, self.prod, {})
        self.assertEqual(self._apart(prod.get_commands()), {
            "Create backup": {"detached": True},
        })

    def test_a_download(self):
        """The dump, the restore from the store and the packaging; never
        the handover, a ``mv``."""
        live = self._executor(
            BackupDownloadExecutor, self.staging,
            {"time": "live", "download_type": "all", "handoff": "host"},
        )
        self.assertEqual(self._apart(live.get_commands()), {
            "Create live backup": {"stop_on_failure": True, "detached": True},
        })
        handover = live.get_commands()[-1]
        self.assertEqual(handover[0], "Hand the archive over")
        self.assertNotIn("detached", handover[2])
        for mode, restore in (("dump", "Restore SQL from backup"),
                              ("all", "Restore full from backup")):
            stored = self._executor(
                BackupDownloadExecutor, self.prod,
                {"time": "latest", "download_type": mode},
            )
            self.assertEqual(self._apart(stored.get_commands()), {
                restore: {"stop_on_failure": True, "detached": True},
                "Extract and package": {"detached": True},
            }, mode)

    def test_a_neutralized_download(self):
        """The source, its neutralization and the dump; not the cleanup."""
        for inst, time_, source in (
            (
                self.prod, "latest",
                "Restore source dump from the backup destination",
            ),
            (self.staging, "live", "Dump live database"),
        ):
            for with_filestore, dump in (
                (True, "Create neutralized backup (DB + filestore)"),
                (False, "Create neutralized backup (SQL only)"),
            ):
                executor = self._executor(
                    BackupDownloadNeutralizedExecutor, inst,
                    {"time": time_, "with_filestore": with_filestore},
                )
                apart = {"stop_on_failure": True, "detached": True}
                sources = {source: apart}
                if inst == self.prod and with_filestore:
                    # The whole backup, its files with it.
                    sources = {
                        "Restore source backup from the backup destination": apart,
                        "Package source backup": apart,
                        "Load source backup": apart,
                    }
                self.assertEqual(self._apart(executor.get_commands()), {
                    **sources,
                    "Restore and neutralize in temp DB": apart,
                    dump: apart,
                }, (inst.environment, with_filestore))


class TestTheFetchGetsAFreshAttempt(_BackupCase):
    """An attempt that ran long leaves the fetch through the panel to a
    fresh one; nothing else asks for room."""

    def _ran(self, executor, elapsed_s=200, limit_s=900):
        """Make *executor* an attempt with a checkpoint that ran *elapsed_s*.

        :return: whether it would leave its outcome to a fresh attempt
        :rtype: bool
        """
        executor._checkpoint = True
        executor._attempt_limit = limit_s
        executor._attempt_started = time.monotonic() - elapsed_s
        return executor._outcome_wants_fresh_attempt(1)

    def test_the_downloads_to_the_panel_ask_for_room(self):
        """A staging's copy, a download and a neutralized download."""
        for cls, inst, payload in (
            (BackupCreateExecutor, self.staging, {}),
            (BackupDownloadExecutor, self.prod,
             {"time": "latest", "download_type": "dump"}),
            (BackupDownloadNeutralizedExecutor, self.staging, {"time": "live"}),
        ):
            executor = self._executor(cls, inst, payload)
            self.assertTrue(executor._outcome_needs_room, cls.__name__)
            self.assertTrue(self._ran(executor), cls.__name__)
            # Short, or with most of the request left: it fetches now.
            self.assertFalse(self._ran(executor, elapsed_s=30), cls.__name__)
            self.assertFalse(
                self._ran(executor, elapsed_s=100, limit_s=3600), cls.__name__,
            )

    def test_the_attempt_that_resumed_at_the_fetch_does_not_park_again(self):
        """It is the fresh one."""
        executor = self._executor(BackupCreateExecutor, self.staging, {})
        executor._resumed = True
        executor._resume_index = 1
        self.assertFalse(self._ran(executor))

    def test_what_fetches_nothing_through_the_panel_asks_none(self):
        """A production's copy goes to the store; a handoff stays on its
        server for the restore."""
        for cls, inst, payload in (
            (BackupCreateExecutor, self.prod, {}),
            (BackupDownloadExecutor, self.staging,
             {"time": "live", "download_type": "dump", "handoff": "host"}),
        ):
            executor = self._executor(cls, inst, payload)
            self.assertFalse(executor._outcome_needs_room, cls.__name__)
            self.assertFalse(self._ran(executor), cls.__name__)


class TestAStoppedNeutralizedDownloadDropsItsDatabase(_BackupCase):
    """Closed from its checkpoint, it cleans in the checkpoint's directory."""

    def test_the_stop_drops_the_temp_db_and_the_job_s_files(self):
        """The executor that closes it is a new one: the directory is the
        one the job ran in, not a new random one."""
        executor = self._executor(
            BackupDownloadNeutralizedExecutor, self.prod, {"time": "latest"},
        )
        apart = {"stop_on_failure": True, "detached": True}
        row = self.env["cloud.job.checkpoint"].sudo().create({
            "job_id": executor.job.id, "host_id": self.host.id,
            "next_index": 1, "detached_started": True, "parked": True,
            "queue_job_uuid": executor.job.queue_job_uuid,
            "data": json.dumps({
                "plan": [
                    [
                        "Restore source dump from the backup destination",
                        "src", apart,
                    ],
                    ["Restore and neutralize in temp DB", "neutralize", apart],
                ],
                "results": {
                    "Restore source dump from the backup destination": {
                        "stdout": "", "exit_status": 0,
                    },
                },
                "job_dir": _JOB_DIR, "private_uploads": [], "carried": {},
            }),
        })
        closing = BackupDownloadNeutralizedExecutor(executor.job, self.host)
        closing._adopt_checkpoint(row)
        ran = []

        @contextlib.asynccontextmanager
        async def connect(_host):
            """A connection that records what it is sent and says 0."""
            transport = MagicMock(spec=SSHTransport)

            async def answer(command, *_args, **_kwargs):
                """Record *command*; answer as a command that worked."""
                ran.append(command)
                return CommandResult("", 0)

            transport.run.side_effect = answer
            yield transport

        Host = type(self.env["cloud.host"])
        with patch.object(
            Host, "get_transport", autospec=True, side_effect=connect,
        ), patch.object(BackupDownloadNeutralizedExecutor, "_sys", autospec=True):
            asyncio.run(closing.on_cancelled_running(
                dict(closing._checkpoint_data["results"]), JobCancelled("stop"),
            ))
        self.assertEqual(len(ran), 1, ran)
        self.assertIn(f"dropdb --if-exists __ic_neutral_{executor.job.id}", ran[0])
        self.assertIn(
            f"rm -rf {_JOB_DIR}/bkneu {_JOB_DIR}/bkneu-src.zip {_JOB_DIR}/neutralized.zip", ran[0],
        )


class TestTheFreshAttemptFetchesWhatTheFirstMade(_BackupCase):
    """The attempt that resumes at the fetch runs neither ``before_execute``
    nor ``get_commands``: what ``after_commands`` and ``on_success`` read
    comes from the job's payload, its instance and the checkpoint's
    directory, none of it set before the steps (no ``_carried``)."""

    def setUp(self):
        """Room on the filestore's disk, whatever the machine that runs
        the test has left: the archive is fetched into a part there."""
        super().setUp()
        usage = patch.object(
            backup_delivery.shutil, "disk_usage", autospec=True,
            return_value=_DiskUsage(1000 * 2 ** 30, 0, 1000 * 2 ** 30),
        )
        usage.start()
        self.addCleanup(usage.stop)

    def _resumed_at_the_fetch(self, cls, inst, payload):
        """An attempt of *cls* that resumed a job at its fetch.

        :return: the executor, and the paths its fetch read and fetched
        :rtype: tuple
        """
        self.registry_enter_test_mode()
        first = self._executor(cls, inst, payload)
        plan = [
            [step[0], step[1], step[2] if len(step) == 3 else {}]
            for step in first.get_commands()
        ]
        row = self.env["cloud.job.checkpoint"].sudo().create({
            "job_id": first.job.id, "host_id": self.host.id,
            "next_index": len(plan), "parked": True,
            "queue_job_uuid": first.job.queue_job_uuid,
            "data": json.dumps({
                "plan": plan,
                "results": {
                    step[0]: {"stdout": "", "exit_status": 0} for step in plan
                },
                "job_dir": _JOB_DIR, "private_uploads": [], "carried": {},
            }),
        })
        fresh = cls(first.job, self.host)
        fresh._adopt_checkpoint(row)
        self.assertGreaterEqual(fresh._resume_index, len(plan))
        fetched = []
        transport = MagicMock(spec=SSHTransport)

        async def run(command, *_args, **_kwargs):
            """Answer every check as a regular file of three bytes."""
            if command.startswith("stat -c %s "):
                return CommandResult("3\n", 0)
            return CommandResult("", 0)

        async def chunks(remote, *_args, **_kwargs):
            """Record what is fetched; send a small archive."""
            fetched.append(remote)
            yield b"zip"

        transport.run.side_effect = run
        transport.read_chunks.side_effect = chunks
        lines = []
        with patch.object(
            cls, "_sys", autospec=True,
            side_effect=lambda _self, line: lines.append(line),
        ):
            asyncio.run(fresh.after_commands(transport, row._data()["results"]))
            asyncio.run(fresh.on_success(row._data()["results"]))
        return fresh, fetched, lines

    def _attachments(self, job):
        """The archives attached to *job*."""
        return self.env["ir.attachment"].sudo().search([
            ("res_model", "=", "cloud.job"), ("res_id", "=", job.id),
        ])

    def test_a_staging_s_copy(self):
        """Its dump, from the drop directory of the first attempt."""
        fresh, fetched, lines = self._resumed_at_the_fetch(
            BackupCreateExecutor, self.staging, {"with_filestore": False},
        )
        self.assertEqual(fetched, [f"{_JOB_DIR}/out/backup.zip"])
        self.assertEqual(len(self._attachments(fresh.job)), 1)
        backup = self.env["cloud.instance.backup"].sudo().search(
            [("instance_id", "=", self.staging.id)],
        )
        self.assertFalse(backup.with_filestore)
        self.assertTrue(any("ready for download" in line for line in lines))

    def test_a_download(self):
        """Packaged from the store, in the first attempt's directory."""
        fresh, fetched, _lines = self._resumed_at_the_fetch(
            BackupDownloadExecutor, self.prod,
            {"time": "latest", "download_type": "all"},
        )
        self.assertEqual(fetched, [f"{_JOB_DIR}/backup.zip"])
        attachment = self._attachments(fresh.job)
        self.assertEqual(len(attachment), 1)
        self.assertTrue(attachment.name.endswith("-full.zip"), attachment.name)

    def test_a_neutralized_download(self):
        """Its archive, from the first attempt's directory."""
        fresh, fetched, _lines = self._resumed_at_the_fetch(
            BackupDownloadNeutralizedExecutor, self.staging,
            {"time": "live", "with_filestore": True},
        )
        self.assertEqual(fetched, [f"{_JOB_DIR}/neutralized.zip"])
        attachment = self._attachments(fresh.job)
        self.assertTrue(attachment.name.endswith("-full.zip"), attachment.name)


class TestADownloadWithoutRoomSaysWhy(_BackupCase):
    """A step refused for want of free disk (``backup_download.sh``'s 26)
    fails the job with what the step said, how much it needs and has, not
    with its exit status: that is what the dialogs of a download, a clone,
    a refresh and a move, and the agents, show (the review of 18-nov-2026,
    L1)."""

    _SAID = (
        "Not enough free disk on the server for the backup of prod: it takes "
        "about 3.0 GiB, and the download needs 11.0 GiB free (the archive and "
        "its copies while it is made, and 5.0 GiB the server's other instances "
        "keep), with 8.0 GiB free. Nothing was downloaded: free space on the "
        "server and try again."
    )

    def _failed(self, status, lines):
        """Run *lines* through a step that exits *status*; return the errors.

        :param int status: the step's exit status
        :param lines: what the step wrote, as a step apart hands it over
        :rtype: list
        """
        executor = self._executor(
            BackupDownloadExecutor, self.prod,
            {"time": "latest", "download_type": "all"},
        )
        executor._running_step = "Extract and package"
        for line in lines:
            asyncio.run(executor.on_stdout(line))
        return executor.parse_results({
            "Restore full from backup": {"exit_status": 0, "stdout": ""},
            "Extract and package": {"exit_status": status, "stdout": ""},
        })

    def test_the_step_s_own_words(self):
        errors = self._failed(26, [
            "measuring", f"[incubacloud] ERROR: {self._SAID}", "",
        ])
        self.assertEqual(errors, [self._SAID])

    def test_a_restore_from_the_store_says_it_too(self):
        """Measured before the store sends anything (19-nov-2026): the
        restore's own refusal fails the job in its words."""
        executor = self._executor(
            BackupDownloadExecutor, self.prod,
            {"time": "latest", "download_type": "all"},
        )
        executor._running_step = "Restore full from backup"
        asyncio.run(executor.on_stderr(f"[incubacloud] ERROR: {self._SAID}"))
        self.assertEqual(executor.parse_results({
            "Restore full from backup": {"exit_status": 26, "stdout": ""},
        }), [self._SAID])

    def test_a_staging_s_copy_is_told_the_reserve_and_says_it_too(self):
        """Its dump is the download's live dump: it leaves the reserve
        free, and a refusal fails the copy in the step's words
        (19-nov-2026); before, the copy was told no reserve at all."""
        executor = self._executor(BackupCreateExecutor, self.staging, {})
        (step,) = executor.get_commands()
        self.assertIn(f"IC_RESERVE_BYTES={RESERVE_BYTES} ", step[1])
        executor._running_step = "Create backup"
        asyncio.run(executor.on_stdout(f"[incubacloud] ERROR: {self._SAID}"))
        self.assertEqual(executor.parse_results({
            "Create backup": {"exit_status": 26, "stdout": ""},
        }), [self._SAID])
        self.assertEqual(executor.parse_results({
            "Create backup": {"exit_status": 1, "stdout": ""},
        }), ["'Create backup' exited with status 1"])
        # A production's copy is the backup store's own run: no reserve.
        (step,) = self._executor(BackupCreateExecutor, self.prod, {}).get_commands()
        self.assertNotIn("IC_RESERVE_BYTES", step[1])

    def test_another_failure_keeps_its_status(self):
        """Another exit, or a 26 that said nothing, names the step's status."""
        self.assertEqual(
            self._failed(1, [f"[incubacloud] ERROR: {self._SAID}"]),
            ["'Extract and package' exited with status 1"],
        )
        self.assertEqual(
            self._failed(26, ["no error line"]),
            ["'Extract and package' exited with status 26"],
        )


class TestAFailedDownloadLeavesNothingInTheBackupContainer(_BackupCase):
    """What a restore from the store left in the ``backup`` container goes
    when the download fails, as a neutralized copy's does; a job that never
    restored there removes nothing, which may be another job's."""

    #: What ends what still runs there of a download, then removes it.
    _REMOVAL = (
        "docker compose exec -T backup sh -c 'pkill -KILL -f"
        ' "[-]-archive-dir /tmp/bkdl-archive";'
        " rm -rf /tmp/bkdl /tmp/bkdl-archive'"
    )

    def _cleaned(self, inst, results, payload=None, stopped_in=None):
        """Fail a download on *inst* with *results*; return what ran there.

        :param inst: the instance the download is of
        :param dict results: what the steps answered, by label
        :param dict payload: the job's payload, a latest dump by default
        :param str stopped_in: the step a person stopped the job in, for a
            stop instead of a failure: it is not among *results*
        :return: the commands the failure sent to the host
        :rtype: list
        """
        executor = self._executor(
            BackupDownloadExecutor, inst,
            payload or {"time": "latest", "download_type": "all"},
        )
        ran = []

        @contextlib.asynccontextmanager
        async def connect(_host):
            """A connection that records what it is sent and says 0."""
            transport = MagicMock(spec=SSHTransport)

            async def answer(command, *_args, **_kwargs):
                """Record *command*; answer as a command that worked."""
                ran.append(command)
                return CommandResult("", 0)

            transport.run.side_effect = answer
            yield transport

        Host = type(self.env["cloud.host"])
        with patch.object(
            Host, "get_transport", autospec=True, side_effect=connect,
        ), patch.object(BackupDownloadExecutor, "_sys", autospec=True) as said:
            if stopped_in:
                executor._running_step = stopped_in
                asyncio.run(executor.on_cancelled_running(
                    results, JobCancelled("stop"),
                ))
            else:
                asyncio.run(executor.on_failure(results, ["'step' failed"]))
        said.assert_called_once_with(
            executor,
            f"✗ {CANCELLED_WHILE_RUNNING}" if stopped_in else "✗ 'step' failed",
        )
        return ran

    def test_a_restore_that_failed_leaves_the_container(self):
        for label in ("Restore SQL from backup", "Restore full from backup"):
            with self.subTest(label=label):
                (command,) = self._cleaned(
                    self.prod, {label: {"stdout": "", "exit_status": 1}},
                )
                self.assertIn(self._REMOVAL, command)

    def test_so_does_one_a_person_stopped(self):
        """duplicity goes on in the container when the client is stopped:
        it wrote the whole backup there, and nothing removed it (1-jan-2027)."""
        for label in ("Restore SQL from backup", "Restore full from backup"):
            with self.subTest(label=label):
                (command,) = self._cleaned(self.prod, {}, stopped_in=label)
                self.assertIn(self._REMOVAL, command)

    def test_only_a_download_is_ended(self):
        """Its processes, from the shell that holds the lock to duplicity;
        not the night's copy, a restore, a neutralized copy's dump, nor the
        shell that looks for them."""
        (command,) = self._cleaned(
            self.prod, {}, stopped_in="Restore full from backup",
        )
        program = shlex.split(command.split(" && ", 1)[1])[-1]
        pattern = shlex.split(program.split(";")[0])[-1]
        store = "file:///store"
        for line, ended in (
            (f"sh -c exec 9>/tmp/bkdl.lock; dup restore"
             f" --archive-dir /tmp/bkdl-archive {store} /tmp/bkdl/", True),
            (f"duplicity restore --archive-dir /tmp/bkdl-archive"
             f" --path-to-restore prod.sql {store} /tmp/bkdl/prod.sql", True),
            (f"duplicity incremental /mnt/backup/src {store}", False),
            (f"duplicity full /mnt/backup/src {store}", False),
            (f"duplicity restore {store} /mnt/backup/src", False),
            (f"duplicity restore --archive-dir /tmp/bkneu-7/archive {store}"
             " /tmp/bkneu-7/src.sql", False),
            (f"sh -c {program}", False),
        ):
            with self.subTest(line=line):
                self.assertEqual(bool(re.search(pattern, line)), ended)

    def test_so_does_a_package_that_failed_after_its_restore(self):
        (command,) = self._cleaned(self.prod, {
            "Restore full from backup": {"stdout": "", "exit_status": 0},
            "Extract and package": {"stdout": "", "exit_status": 1},
        })
        self.assertIn(self._REMOVAL, command)

    def test_a_restore_refused_for_want_of_room_removes_nothing(self):
        """It wrote nothing and emptied nothing: what is there is not its."""
        self.assertEqual(self._cleaned(self.prod, {
            "Restore full from backup": {"stdout": "", "exit_status": 26},
        }), [])

    def test_a_job_that_never_restored_removes_nothing(self):
        self.assertEqual(self._cleaned(self.prod, {}), [])

    def test_a_live_dump_that_was_stopped_has_no_backup_container(self):
        self.assertEqual(self._cleaned(
            self.prod, {}, {"time": "live", "download_type": "all"},
            stopped_in="Create live backup",
        ), [])

    def test_a_live_dump_has_no_backup_container(self):
        self.assertEqual(self._cleaned(
            self.staging,
            {"Create live backup": {"stdout": "", "exit_status": 1}},
            {"time": "live", "download_type": "all"},
        ), [])
        self.assertEqual(self._cleaned(
            self.prod,
            {"Create live backup": {"stdout": "", "exit_status": 1}},
            {"time": "live", "download_type": "dump"},
        ), [])


class TestADownloadCutOffLeavesNothingInTheContainers(_BackupCase):
    """A download that ends with no outcome cleans as one that failed.

    A step out of its time, or a worker that died, ended the job through
    ``on_abort``, which neither download had: duplicity went on in the
    ``backup`` container, and the copies and the restores of the instance
    were refused meanwhile (1-jan-2027).
    """

    def _aborted(self, executor, exc):
        """Abort *executor* with *exc*; return what it sent and what it said.

        :param executor: the job's executor, with what its steps left
        :param Exception exc: what stopped the run
        :return: the commands sent to the host, and the job log's lines
        :rtype: tuple
        """
        ran, lines = [], []

        @contextlib.asynccontextmanager
        async def connect(_host):
            """A connection that records what it is sent and says 0."""
            transport = MagicMock(spec=SSHTransport)

            async def answer(command, *_args, **_kwargs):
                """Record *command*; answer as a command that worked."""
                ran.append(command)
                return CommandResult("", 0)

            transport.run.side_effect = answer
            yield transport

        Host = type(self.env["cloud.host"])
        with patch.object(
            Host, "get_transport", autospec=True, side_effect=connect,
        ), patch.object(
            type(executor), "_sys", autospec=True,
            side_effect=lambda _self, line: lines.append(line),
        ):
            asyncio.run(executor.on_abort(exc))
        return ran, lines

    def _cut(self, cls, inst, payload, running, results=None):
        """Return an executor of *cls* cut off while *running* ran.

        :param dict results: what the steps before it answered
        :rtype: AbstractExecutor
        """
        executor = self._executor(cls, inst, payload)
        executor._step_results = dict(results or {})
        executor._running_step = running
        return executor

    def test_an_exact_download_out_of_its_time(self):
        for kind, label in (
            ("dump", "Restore SQL from backup"),
            ("all", "Restore full from backup"),
        ):
            with self.subTest(label=label):
                ran, lines = self._aborted(self._cut(
                    BackupDownloadExecutor, self.prod,
                    {"time": "latest", "download_type": kind}, label,
                ), TimeoutError("3600 s"))
                self.assertEqual(len(ran), 1, ran)
                self.assertIn(
                    '"[-]-archive-dir /tmp/bkdl-archive";'
                    " rm -rf /tmp/bkdl /tmp/bkdl-archive", ran[0],
                )
                self.assertEqual(
                    lines, [f"✗ '{label}' did not end: TimeoutError: 3600 s"],
                )

    def test_a_neutralized_download_out_of_its_time(self):
        label = "Restore source dump from the backup destination"
        executor = self._cut(
            BackupDownloadNeutralizedExecutor, self.prod, {"time": "latest"},
            label, {"Check that Odoo is running": {"stdout": "", "exit_status": 0}},
        )
        ran, lines = self._aborted(executor, TimeoutError("3600 s"))
        job_id = executor.job.id
        self.assertEqual(len(ran), 1, ran)
        self.assertIn(f"dropdb --if-exists __ic_neutral_{job_id}", ran[0])
        self.assertIn(
            f'"[-]-archive-dir /tmp/bkneu-{job_id}/archive";'
            f" rm -rf /tmp/bkneu-{job_id}", ran[0],
        )
        self.assertEqual(
            lines, [f"✗ '{label}' did not end: TimeoutError: 3600 s"],
        )

    def test_one_whose_worker_died(self):
        """Closed from its checkpoint, by an executor that ran nothing."""
        label = "Restore full from backup"
        job = self._executor(
            BackupDownloadExecutor, self.prod,
            {"time": "latest", "download_type": "all"},
        ).job
        row = self.env["cloud.job.checkpoint"].sudo().create({
            "job_id": job.id, "host_id": self.host.id, "next_index": 0,
            "detached_started": True, "queue_job_uuid": job.queue_job_uuid,
            "data": json.dumps({
                "plan": [[label, "restore", {"detached": True}]],
                "results": {}, "job_dir": _JOB_DIR, "private_uploads": [],
                "carried": {},
            }),
        })
        closing = BackupDownloadExecutor(job, self.host)
        closing._adopt_checkpoint(row)
        closing._step_results = dict(closing._checkpoint_data["results"])
        ran, _lines = self._aborted(closing, JobWorkerLost("lost"))
        self.assertEqual(len(ran), 1, ran)
        self.assertIn("rm -rf /tmp/bkdl /tmp/bkdl-archive", ran[0])

    def test_one_whose_delivery_failed_keeps_the_archive(self):
        """Only what the container holds goes, not what was packaged."""
        done = {"stdout": "", "exit_status": 0}
        executor = self._cut(
            BackupDownloadExecutor, self.prod,
            {"time": "latest", "download_type": "all", "handoff": "host"},
            "Hand the archive over", {
                "Restore full from backup": done, "Extract and package": done,
                "Hand the archive over": done,
            },
        )
        (command,), _lines = self._aborted(executor, RuntimeError("no room"))
        self.assertNotIn(_JOB_DIR, command)
        self.assertNotIn(handoff_dir(self.env, executor.job.id), command)

    def test_one_that_never_reached_its_steps_touches_nothing(self):
        """What is in the containers then is not this job's."""
        for cls in (BackupDownloadExecutor, BackupDownloadNeutralizedExecutor):
            with self.subTest(cls=cls.__name__):
                ran, lines = self._aborted(
                    self._executor(cls, self.prod, {"time": "latest"}),
                    RuntimeError("no host"),
                )
                self.assertEqual(ran, [])
                self.assertEqual(lines, ["✗ RuntimeError: no host"])


class TestTheCopyNamesItsDestination(_BackupCase):
    """A production's copy says in its log the destination it went to.

    By the destination's name and its type, as the destination form shows
    it: a copy on an SFTP server does not say it went to S3.
    """

    def _line(self, backend):
        """Return the last line a production's copy on *backend* logs.

        :param backend: the ``cloud.backup.backend`` of the production's
            project, or an empty one
        :rtype: str
        """
        self.prod.project_id.backup_backend_id = backend
        executor = self._executor(BackupCreateExecutor, self.prod, {})
        asyncio.run(executor.on_success({}))
        return executor._log_buffer[-1][0]

    def test_an_sftp_destination(self):
        """Its name and SFTP; no S3."""
        backend = self.env["cloud.backup.backend"].create({
            "name": "Offsite", "backend_type": "sftp",
            "sftp_host": "backup.example.com", "sftp_port": 23,
            "sftp_user": "u1", "sftp_path": "backups",
        })
        line = self._line(backend)
        self.assertEqual(
            line, "✓ Backup created in the backup destination 'Offsite' (SFTP).",
        )
        self.assertNotIn("S3", line)

    def test_an_s3_destination(self):
        """Its name and the type's label."""
        backend = self.env["cloud.backup.backend"].create({
            "name": "Bucket copies", "backend_type": "s3",
            "s3_bucket": "copies", "s3_access_key_id": "AKCOPY",
            "s3_secret_access_key": "sk-copy",
        })
        self.assertEqual(
            self._line(backend),
            "✓ Backup created in the backup destination 'Bucket copies' "
            "(S3 Compatible).",
        )

    def test_no_destination(self):
        """Nothing named that is not there."""
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.backup_backend_id", "0",
        )
        self.assertEqual(
            self._line(self.env["cloud.backup.backend"]), "✓ Backup created.",
        )
