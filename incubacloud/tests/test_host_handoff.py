"""Tests for the host-handoff data path (``backup_download`` with
``handoff='host'`` → ``restore_instance`` mode ``'from_host'``).

The archive a chained restore consumes never round-trips through the
core's disk or an ``ir.attachment``: on the same host it is restored (and
removed) in place, cross-host it is relayed piece by piece from the
source host to the target through the panel's memory. What is worth
pinning here:

  * the path contract — job-keyed, identical on both sides, so the
    consumer recomputes it from ``source_job_id`` alone, and named with
    the panel's secret, so no account on the host can tell it in
    advance (28-oct-2026: it was ``/tmp/.incubacloud-handoff-<id>.zip``,
    0644, a production database any account could read);
  * the producer builds the archive in its own job directory and hands
    it over at the end, into a directory of its own, 0700;
  * the transfer wiring per topology (no transfer same-host; cross-host
    a relay that measures first, resumes a cut, checks the SHA-256 on
    both servers and never stages on the panel);
  * the cleanup rules — the source copy is only removed after success,
    which keeps a failed restore retryable; a cancelled chain and a day
    old handoff take it with them;
  * that the attachment relay (``from_job``) still works, now reading
    ``att.raw`` instead of decoding base64.
"""

import asyncio
import hashlib
import hmac
import os
import shlex
import subprocess
import tempfile
import time
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import create_autospec, patch

import asyncssh

from odoo import fields
from odoo.tests.common import TransactionCase

from odoo.addons.incubacloud.models import abstract_executor
from odoo.addons.incubacloud.models.abstract_executor import (
    CANCELLED_WHILE_RUNNING,
    HANDOFF_SWEEP,
    JobCancelled,
    JobParked,
    handoff_archive_path,
    handoff_dir,
)
from odoo.addons.incubacloud.models import restore_instance_executor
from odoo.addons.incubacloud.models._odoo_versions import script_env
from odoo.addons.incubacloud.models.registry import executor_registry
from odoo.addons.incubacloud.models.restore_instance_executor import (
    LABEL_RELAY,
    RELAY_RESUME_WAIT_S,
    RELAY_RESUMES,
    RestoreInstanceExecutor,
)
from odoo.addons.incubacloud.models.transport import CommandResult, SSHTransport
from odoo.addons.incubacloud.restore_space import GIB, disks_command, room_needed
from ._transport import take_the_tar


def _make_download_executor(payload, env=None):
    """Return a BackupDownloadExecutor over lightweight doubles.

    :param env: the environment a handoff's name is read with
    """
    from odoo.addons.incubacloud.models.backup_download_executor import (
        BackupDownloadExecutor,
    )

    inst = SimpleNamespace(
        id=7,
        name="demo-inst",
        odoo_version="19.0",
        environment="production",
        postgres_dbname="prod",
    )
    job = SimpleNamespace(
        id=1234, instance_id=inst, payload=payload,
        host_id=SimpleNamespace(id=0),
    )

    ex = object.__new__(BackupDownloadExecutor)
    ex.job = job
    ex.env = env
    ex._inst_dir = lambda i: "~/projects/demo-inst"
    ex._scripts_requested = False
    ex._script_overlay_cache = None
    return ex


def _ran(job):
    """Give *job* a queue job that started, as a download that ran has.

    :param job: a ``cloud.job``
    """
    uuid = f"handoff-ran-{job.id}"
    job.env["queue.job"].sudo().create({
        "uuid": uuid, "name": uuid, "state": "done",
        "method_name": "execute", "model_name": "cloud.job",
        "func_string": "execute()",
        "date_started": fields.Datetime.now(),
    })
    job.queue_job_uuid = uuid


def _discards(env, source):
    """Return the jobs queued to remove *source*'s handoff.

    :param source: the ``backup_download`` job that handed it over
    """
    return env["cloud.job"].sudo().search([
        ("job_type_id.code", "=", "discard_handoff"),
    ]).filtered(
        lambda job: (job.payload or {}).get("source_job_id") == source.id
    )


class _RestoreExecutorMixin:
    """Shared builders for restore-executor tests over real records."""

    def _make_restore_executor(self, job):
        from odoo.addons.incubacloud.models.restore_instance_executor import (
            RestoreInstanceExecutor,
        )

        ex = object.__new__(RestoreInstanceExecutor)
        ex.job = job
        ex.env = job.env
        ex._log_buffer = []
        ex._scripts_requested = False
        ex._scripts_uploaded = False
        ex._script_overlay_cache = None
        return ex

    def _create_job(self, code, host, instance):
        job_type = self.env["cloud.job.type"].search(
            [("code", "=", code)], limit=1,
        )
        return self.env["cloud.job"].create({
            "host_id": host.id,
            "instance_id": instance.id,
            "job_type_id": job_type.id,
            "name": f"{code} test job",
        })

    def _transport(self, free=100 * GIB, size=GIB):
        """Return a host link whose commands all succeed.

        A restore measures the disk before it takes an archive
        (``restore_space``): the host answers that it has *free* bytes
        free on one disk, and that any archive it is asked the size of
        has *size* bytes.

        :param int free: bytes free on the host's one disk
        :param int size: bytes of an archive on the host
        """
        transport = create_autospec(SSHTransport, instance=True)
        take_the_tar(transport)

        def run(command, *_args, **_kwargs):
            """Answer *command* as the host would."""
            if command.startswith("m() {"):
                return CommandResult(f"30 {free}\n30 {free}\n", 0)
            if command.startswith("stat -c %s -- "):
                return CommandResult(f"{size}\n", 0)
            return CommandResult("", 0)

        transport.run.side_effect = run
        return transport


class _HandoffBase(_RestoreExecutorMixin, TransactionCase):

    def setUp(self):
        super().setUp()
        self.project = self.env["cloud.project"].create({"name": "ho-proj"})
        self.host_a = self.env["cloud.host"].create({
            "name": "ho-host-a", "ip_address": "10.0.3.1", "port": 22,
            "user": "root", "login_type": "ssh_key",
            "wildcard_domain": "hoa.example.com",
            "status": "compatible", "traefik_deployed": True,
        })
        self.host_b = self.env["cloud.host"].create({
            "name": "ho-host-b", "ip_address": "10.0.3.2", "port": 22,
            "user": "root", "login_type": "ssh_key",
            "wildcard_domain": "hob.example.com",
            "status": "compatible", "traefik_deployed": True,
        })
        self.prod = self.env["cloud.instance"].create({
            "name": "ho-prod", "project_id": self.project.id,
            "environment": "production", "host_id": self.host_a.id,
            "state": "deployed",
        })
        self.staging = self.env["cloud.instance"].create({
            "name": "ho-staging", "project_id": self.project.id,
            "environment": "staging", "host_id": self.host_a.id,
            "state": "deployed",
        })

    def _restore_pair(self, restore_host, payload_extra=None):
        """Create a source download job on host A and a from_host restore
        job for the staging on *restore_host*; return (source, executor).
        """
        source = self._create_job("backup_download", self.host_a, self.prod)
        restore = self._create_job(
            "restore_instance", restore_host, self.staging,
        )
        restore.payload = {
            "mode": "from_host",
            "source_job_id": source.id,
            **(payload_extra or {}),
        }
        # Two steps of one chain, as every from_host restore is asked for.
        (source | restore).write({"queue_chain_key": f"chain-{source.id}"})
        return source, self._make_restore_executor(restore)


# ── Producer: backup_download with handoff='host' ────────────────────────────


class TestBackupDownloadHandoff(_RestoreExecutorMixin, TransactionCase):

    def _download(self, payload):
        """Return the producer for *payload*, with this test's environment."""
        return _make_download_executor(payload, env=self.env)

    def test_the_handoff_is_named_with_the_panel_s_secret(self):
        """Recomputable from the job id by the panel, not by the host."""
        secret = self.env["ir.config_parameter"].sudo().get_param(
            "database.secret",
        )
        expected = hmac.new(
            secret.encode(), b"handoff:1234", hashlib.sha256,
        ).hexdigest()[:16]
        self.assertEqual(
            handoff_dir(self.env, 1234),
            f"/var/tmp/.incubacloud-handoff-{expected}",
        )
        self.assertEqual(
            handoff_archive_path(self.env, 1234),
            f"{handoff_dir(self.env, 1234)}/archive.zip",
        )
        self.assertNotEqual(
            handoff_dir(self.env, 1234), handoff_dir(self.env, 1235),
        )
        self.assertNotIn("1234", handoff_dir(self.env, 1234))

    def test_without_handoff_it_lands_in_the_job_drop_directory(self):
        ex = self._download({"time": "live", "download_type": "all"})
        self.assertEqual(ex._tmp_archive(), f"{ex._drop_dir()}/backup.zip")

    def _handover(self, cmds, ex):
        """Assert the last step hands the built archive over."""
        label, command, opts = cmds[-1]
        self.assertEqual(label, "Hand the archive over")
        self.assertEqual(opts, {"stop_on_failure": True})
        argv = shlex.split(command)
        self.assertTrue(argv[1].endswith("/backup_download.sh"), argv[1])
        self.assertEqual(argv[2:], [
            "handover", "~/projects/demo-inst", ex._tmp_archive(),
            handoff_dir(self.env, 1234),
        ])

    def test_a_live_handoff_is_dumped_in_the_job_then_handed_over(self):
        """The dump's container sees the job's drop directory alone."""
        ex = self._download({
            "time": "live", "download_type": "all", "handoff": "host",
        })
        cmds = ex.get_commands()
        self.assertEqual(ex._tmp_archive(), f"{ex._drop_dir()}/backup.zip")
        self.assertIn(ex._tmp_archive(), shlex.split(cmds[0][1]))
        self._handover(cmds, ex)

    def test_a_stored_handoff_is_packaged_in_the_job_then_handed_over(self):
        ex = self._download({
            "time": "latest", "download_type": "all", "handoff": "host",
        })
        cmds = ex.get_commands()
        self.assertEqual(cmds[0][0], "Restore full from backup")
        self.assertEqual(ex._tmp_archive(), ex._job_path("backup.zip"))
        self.assertIn(ex._tmp_archive(), shlex.split(cmds[1][1]))
        self._handover(cmds, ex)

    def test_a_download_stages_on_the_disk_of_the_instances(self):
        """Not in /tmp, a tmpfs of half the memory on Debian 13 and Ubuntu
        since 24.10: a clone, a refresh and a move dump production there
        and hand it over there (18-nov-2026). Every step that writes the
        archive is told the reserve to leave free, and refuses without
        it (``backup_download.sh``)."""
        from odoo.addons.incubacloud.restore_space import RESERVE_BYTES

        for payload, steps in (
            ({"time": "live", "download_type": "all", "handoff": "host"},
             ("Create live backup",)),
            ({"time": "latest", "download_type": "all", "handoff": "host"},
             ("Restore full from backup", "Extract and package")),
            ({"time": "latest", "download_type": "dump"},
             ("Restore SQL from backup", "Extract and package")),
        ):
            with self.subTest(payload=payload):
                ex = self._download(payload)
                self.assertTrue(ex._job_dir().startswith("/var/tmp/.incubacloud-job-"))
                commands = {label: command for label, command, *_ in ex.get_commands()}
                for label in steps:
                    self.assertTrue(commands[label].startswith(
                        f"IC_RESERVE_BYTES={RESERVE_BYTES} ",
                    ) or f" IC_RESERVE_BYTES={RESERVE_BYTES} " in commands[label])
        self.assertTrue(handoff_dir(self.env, 1234).startswith("/var/tmp/"))
        # The handoffs releases before 1.0.239 left in /tmp are swept too.
        self.assertIn("find /var/tmp -maxdepth 1", HANDOFF_SWEEP)
        self.assertIn("find /tmp -maxdepth 1", HANDOFF_SWEEP)

    def test_no_handoff_no_handover(self):
        cmds = self._download(
            {"time": "live", "download_type": "all"},
        ).get_commands()
        self.assertNotIn("Hand the archive over", [c[0] for c in cmds])

    def test_a_handoff_sweeps_this_account_s_old_ones_first(self):
        """A day old: a chain whose restore never came for it."""
        ex = self._download({
            "time": "live", "download_type": "all", "handoff": "host",
        })
        transport = self._transport()
        asyncio.run(ex.before_execute(transport))
        runs = [c.args[0] for c in transport.run.await_args_list]
        self.assertEqual(runs[0], HANDOFF_SWEEP)
        self.assertIn(f"mkdir -m 777 {ex._drop_dir()}", runs)
        self.assertIn('-user "$(id -u)"', HANDOFF_SWEEP)
        self.assertIn("-mmin +1440", HANDOFF_SWEEP)

    def test_bad_handoff_value_is_rejected(self):
        ex = self._download({
            "time": "live", "download_type": "all", "handoff": "attachment",
        })
        transport = self._transport()
        with self.assertRaises(ValueError):
            asyncio.run(ex.before_execute(transport))
        transport.run.assert_not_awaited()

    def test_handoff_host_is_accepted(self):
        ex = self._download({
            "time": "live", "download_type": "all", "handoff": "host",
        })
        asyncio.run(ex.before_execute(self._transport()))  # must not raise


# ── Consumer: restore_instance mode 'from_host' ──────────────────────────────


class TestFromHostPaths(_HandoffBase):

    def test_same_host_restores_the_handoff_archive_in_place(self):
        source, ex = self._restore_pair(self.host_a)
        self.assertEqual(
            ex._remote_path(), handoff_archive_path(self.env, source.id),
        )

    def test_cross_host_stages_in_the_job_s_own_directory(self):
        _, ex = self._restore_pair(self.host_b)
        self.assertEqual(ex._remote_path(), ex._job_path("restore.zip"))

    def test_the_cleanup_step_removes_the_same_path_it_restored(self):
        # The trailing "Remove remote backup file" step is what deletes a
        # same-host handoff archive — it must point at the handoff path.
        source, ex = self._restore_pair(self.host_a)
        ex._inst_dir = lambda i: "~/projects/ho-staging"
        cmds = ex.get_commands()
        rm = next(c for c in cmds if c[0] == "Remove remote backup file")
        # The handoff's whole directory: the restore made its archive the
        # odoo user's, and only the directory's owner removes it.
        self.assertEqual(rm[1], f"rm -rf {handoff_dir(self.env, source.id)}")

    def test_missing_source_job_is_refused(self):
        _, ex = self._restore_pair(self.host_a)
        ex.job.payload = {"mode": "from_host"}
        with self.assertRaises(ValueError):
            asyncio.run(ex.before_execute(self._transport()))

    def test_unknown_source_job_is_refused(self):
        _, ex = self._restore_pair(self.host_a)
        ex.job.payload = {"mode": "from_host", "source_job_id": 99999999}
        with self.assertRaises(ValueError):
            asyncio.run(ex.before_execute(self._transport()))


class TestFromHostTransfer(_HandoffBase):

    def _patch_source_transport(self, src_transport, calls=None):
        """Patch ``cloud.host.get_transport`` to yield *src_transport*,
        recording each opening host in *calls*."""

        @asynccontextmanager
        async def fake_get_transport(host_self):
            if calls is not None:
                calls.append(host_self)
            yield src_transport

        return patch.object(
            type(self.env["cloud.host"]), "get_transport", fake_get_transport,
        )

    def test_a_handoff_the_disk_cannot_unpack_is_not_restored(self):
        """19-nov-2026: a clone, a refresh or a move unpacked the handoff
        however little was free; the archive is measured first, and the
        disk of the handoff's own directory, on its host."""
        source, ex = self._restore_pair(self.host_a)
        size = 4 * GIB
        own = self._transport(free=room_needed(size) - 1, size=size)
        with self.assertRaisesRegex(RuntimeError, "Not enough free disk"):
            asyncio.run(ex.before_execute(own))
        runs = [c.args[0] for c in own.run.await_args_list]
        self.assertIn(
            f"stat -c %s -- {handoff_archive_path(self.env, source.id)}", runs,
        )
        self.assertIn(disks_command(handoff_dir(self.env, source.id)), runs)
        own = self._transport(free=room_needed(size), size=size)
        asyncio.run(ex.before_execute(own))  # must not raise

    def test_same_host_transfers_nothing(self):
        _, ex = self._restore_pair(self.host_a)
        own = self._transport()
        calls = []
        with self._patch_source_transport(self._transport(), calls):
            asyncio.run(ex.before_execute(own))
        self.assertFalse(calls)
        own.download_file.assert_not_called()
        own.upload_file.assert_not_called()
        own.write_chunks.assert_not_called()

    def test_cross_host_success_removes_the_source_copy(self):
        source, ex = self._restore_pair(self.host_b)
        src = self._transport()
        calls = []
        with self._patch_source_transport(src, calls):
            asyncio.run(ex.on_success({}))
        self.assertEqual(calls, [source.host_id])
        (cmd,), _kw = src.run.call_args
        self.assertEqual(cmd, f"rm -rf {handoff_dir(self.env, source.id)}")

    def test_a_restore_from_a_handoff_sweeps_this_host_first(self):
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, b"PK-archive")
        with relay.hosts():
            asyncio.run(ex.before_execute(relay.own))
        self.assertEqual(relay.own.run.await_args_list[0].args[0], HANDOFF_SWEEP)

    def test_a_restore_cancelled_in_the_queue_queues_the_handoff_s_removal(self):
        """The download ran; its restore never will. Wherever the restore
        was to run, the handoff is on the download's host: a hidden job
        there removes it. The cancellation itself reaches no host."""
        for restore_host in (self.host_a, self.host_b):
            source, ex = self._restore_pair(restore_host)
            _ran(source)
            calls = []
            with self._patch_source_transport(self._transport(), calls):
                ex.on_cancelled_queued()
            with self.subTest(same_host=restore_host == self.host_a):
                self.assertFalse(calls)
                (discard,) = _discards(self.env, source)
                self.assertEqual(discard.host_id, source.host_id)
                self.assertFalse(discard.instance_id)

    def test_a_cancelled_restore_of_another_kind_queues_nothing(self):
        source, ex = self._restore_pair(self.host_a)
        _ran(source)
        ex.job.payload = {"mode": "browser", "local_path": "/nowhere.zip"}
        calls = []
        with self._patch_source_transport(self._transport(), calls):
            ex.on_cancelled_queued()
        self.assertFalse(calls)
        self.assertFalse(_discards(self.env, source))

    def test_nothing_is_queued_for_a_download_that_never_ran(self):
        """A chain cancelled whole in the queue handed nothing over."""
        source, ex = self._restore_pair(self.host_b)
        ex.on_never_run()
        ex.on_cancelled_queued()
        self.assertFalse(_discards(self.env, source))

    def test_same_host_success_opens_no_extra_session(self):
        # The trailing rm step already removed the archive; a second SSH
        # session to "clean up" would be pure overhead.
        _, ex = self._restore_pair(self.host_a)
        calls = []
        with self._patch_source_transport(self._transport(), calls):
            asyncio.run(ex.on_success({}))
        self.assertFalse(calls)


def _digest(data):
    """Return the SHA-256 of *data*, as ``sha256sum`` prints it.

    :param bytes data: the file's content
    :rtype: str
    """
    return hashlib.sha256(bytes(data)).hexdigest()


#: The piece the source's link yields in these tests, in bytes: the relay's
#: own piece (``RELAY_CHUNK``) is patched to it where a resume is checked.
_PIECE = 4


class _Relay:
    """Two hosts' links for a relay, over files of their own.

    The source (host A) holds the handoff, *data*; its link answers
    ``stat`` and ``sha256sum`` of it and yields it in pieces of
    ``_PIECE`` from the offset asked for (``read_chunks``), followed by
    ``grown``, what the file took on after it was measured. The target
    (host B) keeps what is written to it in ``disk``, by path, and
    answers ``stat``, ``sha256sum``, ``mv`` and ``rm`` from there: the
    job's own link (``own``) and every connection the relay opens to it
    share that disk. Both links are spec'd against ``SSHTransport``.
    """

    def __init__(self, case, data, free=100 * GIB):
        """Build the two links.

        :param case: the running test, whose hosts and environment are used
        :param bytes data: the handed-over archive
        :param int free: bytes free on the target's disk
        """
        self.case = case
        self.data = data
        self.disk = {}
        self.events = []
        self.reads_closed = 0
        self.grown = b""
        # Set once a write hangs (``hang``).
        self.hanging = None
        # Each a list of what a call of ``write_chunks`` does instead of
        # writing it all: ("cut", bytes) writes that many, then the link
        # is lost, or raises the exception given third; ("hang", bytes)
        # writes that many, sets ``hanging`` and waits for ever;
        # ("cancel", bytes) writes that many, then the job is
        # stopped; ("cancel-cut", bytes) writes that many, then the job is
        # stopped and the link's clean-up raises the cut in its place;
        # ("cut-of-a-stop", bytes) writes that many, then raises the cut
        # with the stop's ``CancelledError`` as its context, the task not
        # marked (Python 3.10); ("timeout", bytes) writes that many, then
        # raises a ``TimeoutError`` from a ``CancelledError``, as
        # ``asyncio.wait_for`` does.
        self.faults = []
        self.corrupt = False
        self.src = self._link(source=True, free=free)
        self.own = self._link(source=False, free=free)

    def _link(self, source, free):
        """Return one host's link.

        :param bool source: whether it is the source's
        :param int free: bytes free on its one disk
        """
        link = create_autospec(SSHTransport, instance=True)
        take_the_tar(link)
        # Its connection stays open.
        link.renew.return_value = False

        def run(command, *_args, **_kwargs):
            """Answer *command* from the host's files."""
            self.events.append(("run", source, command))
            if command.startswith("m() {"):
                return CommandResult(f"30 {free}\n30 {free}\n", 0)
            argv = shlex.split(command)
            if source and argv[0] in ("stat", "sha256sum"):
                answer = len(self.data) if argv[0] == "stat" else _digest(self.data)
                return CommandResult(f"{answer}\n", 0)
            if not source and argv[:3] == ["stat", "-c", "%s"]:
                held = self.disk.get(argv[-1])
                return CommandResult(
                    "" if held is None else f"{len(held)}\n",
                    1 if held is None else 0,
                )
            if not source and argv[0] == "sha256sum":
                held = self.disk.get(argv[-1])
                if held is None:
                    return CommandResult("", 1)
                return CommandResult(f"{_digest(held)}  {argv[-1]}\n", 0)
            if not source and argv[:2] == ["mv", "-f"]:
                self.disk[argv[-1]] = self.disk.pop(argv[-2])
            if not source and argv[:2] == ["rm", "-f"]:
                self.disk.pop(argv[-1], None)
            return CommandResult("", 0)

        def read_chunks(_path, offset=0, **_kwargs):
            """The handoff from *offset*, piece by piece."""

            async def pieces():
                """Yield the pieces; count the reads closed."""
                held = self.data + self.grown
                try:
                    for start in range(offset, len(held), _PIECE):
                        yield held[start:start + _PIECE]
                finally:
                    self.reads_closed += 1
                    self.events.append(("read-closed",))

            self.events.append(("read", offset))
            return pieces()

        async def write_chunks(path, chunks, offset=0):
            """Write *chunks* into the disk, or what the next fault says."""
            fault = self.faults.pop(0) if self.faults else None
            self.events.append(("write", offset))
            held = self.disk.setdefault(path, bytearray())
            if offset == 0:
                held.clear()
            position = offset
            async for data in chunks:
                if fault and position - offset + len(data) > fault[1]:
                    keep = fault[1] - (position - offset)
                    held[position:position + keep] = data[:keep]
                    if fault[0] == "hang":
                        self.hanging.set()
                        await asyncio.Event().wait()
                    if fault[0] == "cancel":
                        raise asyncio.CancelledError()
                    if fault[0] == "cancel-cut":
                        asyncio.current_task().cancel()
                    if fault[0] == "cut-of-a-stop":
                        try:
                            raise asyncio.CancelledError()
                        except asyncio.CancelledError:
                            raise asyncssh.ConnectionLost("cut for the test")
                    if fault[0] == "timeout":
                        raise TimeoutError(
                            "timed out for the test",
                        ) from asyncio.CancelledError()
                    if fault[2:]:
                        raise fault[2]
                    raise asyncssh.ConnectionLost("cut for the test")
                held[position:position + len(data)] = data
                position += len(data)
            if self.corrupt:
                held[0] ^= 0xFF
            return position - offset

        link.run.side_effect = run
        if source:
            link.read_chunks.side_effect = read_chunks
        else:
            link.write_chunks.side_effect = write_chunks
        return link

    def hosts(self):
        """Patch ``cloud.host.get_transport``: host A is the source's link,
        host B the target's; each opening and closing goes to ``events``.
        """
        links = {self.case.host_a.id: self.src, self.case.host_b.id: self.own}

        @asynccontextmanager
        async def connect(host):
            """One connection to *host*."""
            self.events.append(("open", host.id))
            try:
                yield links[host.id]
            finally:
                self.events.append(("close", host.id))

        return patch.object(
            type(self.case.env["cloud.host"]), "get_transport", connect,
        )

    def source_commands(self):
        """Return the first word of every command run on the source."""
        return [
            event[2].split()[0] for event in self.events
            if event[0] == "run" and event[1]
        ]

    def reads_open_at_source_close(self):
        """Return how many reads were open each time a connection to the
        source closed: a read is closed before its connection, never
        left to the garbage collector.

        :rtype: list[int]
        """
        open_reads, counts = 0, []
        for event in self.events:
            if event[0] == "read":
                open_reads += 1
            elif event[0] == "read-closed":
                open_reads -= 1
            elif event == ("close", self.case.host_a.id):
                counts.append(open_reads)
        return counts


async def _prepare_and_relay(ex, own):
    """Run *ex*'s ``before_execute``, then its relay step, as its run does.

    :param ex: a cross-host ``from_host`` restore
    :param own: the link to its server
    :return: the relay step's result
    """
    await ex.before_execute(own)
    return await ex._run_in_panel(own, 0, LABEL_RELAY, {"in_panel": True})


class TestTheRelayBetweenServers(_HandoffBase):
    """A handoff on another host comes to this one through the panel's
    memory, a piece at a time, never through its disk (8-dec-2026: an
    archive of 3 GB filled Odoo.sh's temporary disk, ``[Errno 28]``)."""

    _ARCHIVE = b"PK" + bytes(range(1, 31))

    def _run(self, relay, ex, sleep_effect=None):
        """Run *ex*'s preparation, then its relay step, with *relay*'s hosts
        and no temporary file.

        Outside a job's run: no checkpoint, so the relay never parks
        (``TestTheRelayParks`` runs it in one). The waits between two tries
        are not waited: what they would have been, in seconds, is left in
        ``self.waits``.

        :param sleep_effect: what a wait does instead, as a mock's
            ``side_effect``; nothing when None
        :return: the exception it raised, or None
        """
        with relay.hosts(), patch.object(
            restore_instance_executor.tempfile, "mkstemp",
            side_effect=AssertionError("a temporary file of the panel"),
        ), patch.object(
            restore_instance_executor.asyncio, "sleep", autospec=True,
            side_effect=sleep_effect,
        ) as sleep:
            try:
                asyncio.run(_prepare_and_relay(ex, relay.own))
            except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001
                return exc
            finally:
                self.waits = [call.args[0] for call in sleep.await_args_list]
        return None

    def _log(self, ex):
        """Return what *ex* wrote to its log, one string."""
        return "\n".join(msg for msg, _src in ex._log_buffer)

    def _part(self, ex):
        """Return where *ex*'s relay writes the archive on this server."""
        return f"{ex._job_path('restore.zip')}.part"

    def test_the_archive_goes_from_one_server_to_the_other(self):
        """Measured on the source, room checked here before anything is
        sent, written as a part, left to «Verify backup file» to check
        and rename (``_arrived_check``) against what the source said."""
        source, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        self.assertIsNone(self._run(relay, ex))
        archive = ex._job_path("restore.zip")
        self.assertEqual(bytes(relay.disk[f"{archive}.part"]), self._ARCHIVE)
        self.assertNotIn(archive, relay.disk)
        self.assertEqual(
            ex._relay_expected, [len(self._ARCHIVE), _digest(self._ARCHIVE)],
        )
        self.assertEqual(
            relay.src.read_chunks.call_args.args,
            (handoff_archive_path(self.env, source.id),),
        )
        self.assertEqual(
            relay.own.write_chunks.await_args.args[0], f"{archive}.part",
        )
        # The room, with the source's size, before the first write.
        order = [
            "room" if e[0] == "run" and e[2] == disks_command(ex._job_dir())
            else e[0] for e in relay.events
        ]
        self.assertLess(order.index("room"), order.index("write"))
        self.assertFalse([
            e for e in relay.events
            if e[0] == "run" and not e[1] and e[2] == f"stat -c %s -- {archive}"
        ])
        for link in (relay.src, relay.own):
            link.download_file.assert_not_called()
            link.upload_file.assert_not_called()
        # Nothing of what arrived is read here: «Verify backup file» does.
        self.assertFalse([
            e for e in relay.events
            if e[0] == "run" and not e[1] and e[2].startswith("sha256sum")
        ])
        self.assertNotIn(handoff_dir(self.env, source.id), self._log(ex))
        # The source keeps its copy until on_success.
        self.assertEqual(relay.source_commands(), ["stat", "sha256sum"])

    def test_without_room_here_nothing_is_sent(self):
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(
            self, self._ARCHIVE,
            free=room_needed(len(self._ARCHIVE), copies=1) - 1,
        )
        exc = self._run(relay, ex)
        self.assertIsInstance(exc, RuntimeError)
        self.assertIn("Not enough free disk", str(exc))
        relay.src.read_chunks.assert_not_called()
        relay.own.write_chunks.assert_not_called()
        self.assertEqual(relay.disk, {})

    def test_an_archive_the_source_cannot_measure_sends_nothing(self):
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        relay.src.run.side_effect = lambda *_a, **_k: CommandResult("", 1)
        exc = self._run(relay, ex)
        self.assertIsInstance(exc, RuntimeError)
        self.assertIn("could not be read there", str(exc))
        relay.own.write_chunks.assert_not_called()

    def test_an_archive_that_arrives_different_is_left_to_its_check(self):
        """The relay reads nothing of what arrived: the part waits for
        «Verify backup file», which refuses it (``TestWhatArrivedIsChecked``),
        and the source keeps its copy."""
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        relay.corrupt = True
        self.assertIsNone(self._run(relay, ex))
        self.assertNotEqual(bytes(relay.disk[self._part(ex)]), self._ARCHIVE)
        self.assertEqual(
            ex._relay_expected, [len(self._ARCHIVE), _digest(self._ARCHIVE)],
        )
        self.assertEqual(relay.source_commands(), ["stat", "sha256sum"])

    def test_a_cut_goes_on_from_the_piece_it_was_writing(self):
        """Both connections opened again; the piece being written when it
        was cut is written again, from its start."""
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        # Two pieces and half of the third, then the link is lost.
        relay.faults = [("cut", 2 * _PIECE + 2)]
        with patch.object(restore_instance_executor, "RELAY_CHUNK", _PIECE):
            self.assertIsNone(self._run(relay, ex))
        self.assertEqual(
            bytes(relay.disk[self._part(ex)]), self._ARCHIVE,
        )
        self.assertEqual(
            [e[1] for e in relay.events if e[0] in ("read", "write")],
            [0, 0, 2 * _PIECE, 2 * _PIECE],
        )
        opened = [e[1] for e in relay.events if e[0] == "open"]
        self.assertEqual(opened, [
            self.host_a.id,
            self.host_a.id, self.host_b.id,
            self.host_a.id, self.host_b.id,
        ])
        self.assertEqual(relay.reads_open_at_source_close(), [0, 0, 0])
        self.assertIn(
            "The transfer was cut (ConnectionLost); it goes on from where it"
            f" stopped in {RELAY_RESUME_WAIT_S} s (1 of {RELAY_RESUMES})",
            self._log(ex),
        )
        self.assertEqual(self.waits, [RELAY_RESUME_WAIT_S])
        # No probe of the job's own connection before the resume
        # (16-dec-2026): the new connection to this server is the probe.
        self.assertNotIn(("run", False, "true"), relay.events)

    def test_a_part_larger_than_the_archive_is_written_over(self):
        """Not this archive's: the next try starts from the beginning."""
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        part = self._part(ex)
        write = relay.own.write_chunks.side_effect
        offsets = []

        async def grown_then_written(path, chunks, offset=0):
            """The first try leaves a part past the archive's size and is
            cut; the next writes as the target does."""
            offsets.append(offset)
            if len(offsets) == 1:
                relay.disk[part] = bytearray(b"x" * (len(self._ARCHIVE) + 9))
                raise asyncssh.ConnectionLost("cut for the test")
            return await write(path, chunks, offset=offset)

        relay.own.write_chunks.side_effect = grown_then_written
        # Pieces smaller than the part: without the check of its size the
        # next try would go on from its last piece.
        with patch.object(restore_instance_executor, "RELAY_CHUNK", _PIECE):
            self.assertIsNone(self._run(relay, ex))
        self.assertEqual(offsets, [0, 0])
        self.assertEqual(
            bytes(relay.disk[self._part(ex)]), self._ARCHIVE,
        )

    def test_a_start_from_the_beginning_removes_the_part_first(self):
        """A part that holds less than a piece is written from the start,
        and removed before: a late write of the try that was cut must not
        leave it longer than the archive."""
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        part = self._part(ex)
        relay.disk[part] = bytearray(b"PK")
        write = relay.own.write_chunks.side_effect
        present = []

        async def seen_then_written(path, chunks, offset=0):
            """Note whether the part is there when the write starts."""
            present.append((offset, path in relay.disk))
            return await write(path, chunks, offset=offset)

        relay.own.write_chunks.side_effect = seen_then_written
        with patch.object(restore_instance_executor, "RELAY_CHUNK", _PIECE):
            self.assertIsNone(self._run(relay, ex))
        self.assertEqual(present, [(0, False)])
        self.assertIn(("run", False, f"rm -f -- {part}"), relay.events)
        self.assertEqual(
            bytes(relay.disk[self._part(ex)]), self._ARCHIVE,
        )

    def test_a_relay_cut_every_time_fails_after_its_resumes(self):
        """Three tries in all, the plan's «three cuts, it fails», each
        after a wait longer than the last; the error says so, and where
        the backup stays."""
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        relay.faults = [("cut", 3)] * 4
        exc = self._run(relay, ex)
        self.assertIsInstance(exc, RuntimeError)
        self.assertIsInstance(exc.__cause__, asyncssh.ConnectionLost)
        self.assertEqual(str(exc), (
            f"The transfer from {self.host_a.name} was cut 3 times: not"
            f" restored. The backup stays on {self.host_a.name}; run the"
            " restore again."
        ))
        self.assertEqual(relay.own.write_chunks.await_count, 3)
        self.assertEqual(
            self.waits, [RELAY_RESUME_WAIT_S, 2 * RELAY_RESUME_WAIT_S],
        )
        self.assertNotIn(ex._job_path("restore.zip"), relay.disk)
        self.assertEqual(relay.source_commands(), ["stat", "sha256sum"])

    def test_a_stop_during_the_wait_after_a_cut_tries_nothing_more(self):
        """A person stops the job while it waits to go on after a cut: no
        connection is opened again and nothing more is written."""
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        relay.faults = [("cut", 3)]
        exc = self._run(relay, ex, sleep_effect=asyncio.CancelledError)
        self.assertIsInstance(exc, asyncio.CancelledError)
        relay.own.write_chunks.assert_awaited_once()
        self.assertEqual(
            [e[1] for e in relay.events if e[0] == "open"],
            [self.host_a.id, self.host_a.id, self.host_b.id],
        )
        self.assertEqual(self.waits, [RELAY_RESUME_WAIT_S])
        self.assertNotIn(("run", False, "true"), relay.events)

    def test_a_connection_here_closed_by_the_end_of_the_relay_is_opened_again(self):
        """The job's own connection to this server closed while the
        archive was sent: it is opened again before what arrived is
        checked and renamed, instead of failing the restore, which would
        then send it all again."""
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        write = relay.own.write_chunks.side_effect
        answer = relay.own.run.side_effect
        state = {"closed": False}

        async def written_then_closed(path, chunks, offset=0):
            """Write as the target does; the job's connection closes."""
            written = await write(path, chunks, offset=offset)
            state["closed"] = True
            return written

        def closed_or_answer(command, *args, **kwargs):
            """Refuse every command while the connection is closed."""
            if state["closed"]:
                raise asyncssh.ChannelOpenError(
                    asyncssh.OPEN_CONNECT_FAILED, "SSH connection closed",
                )
            return answer(command, *args, **kwargs)

        async def renew():
            """Open it again when it closed, as ``SSHTransport`` does."""
            closed, state["closed"] = state["closed"], False
            return closed

        relay.own.write_chunks.side_effect = written_then_closed
        relay.own.run.side_effect = closed_or_answer
        relay.own.renew.side_effect = renew
        self.assertIsNone(self._run(relay, ex))
        relay.own.renew.assert_awaited_once_with()
        self.assertEqual(
            bytes(relay.disk[self._part(ex)]), self._ARCHIVE,
        )
        self.assertIn(
            f"The connection to {self.host_b.name} closed while the backup"
            " was sent: opened again.", self._log(ex),
        )

    def test_a_lost_sftp_session_or_channel_is_a_cut(self):
        """The SFTP session that lost its connection, and the one asked
        for while its connection closed, are gone on from; a channel the
        server refused is not."""
        for error in (
            asyncssh.SFTPConnectionLost("lost for the test"),
            asyncssh.SFTPNoConnection("not open for the test"),
            asyncssh.ChannelOpenError(
                asyncssh.OPEN_CONNECT_FAILED, "SSH connection closed",
            ),
        ):
            with self.subTest(error=type(error).__name__):
                _, ex = self._restore_pair(self.host_b)
                relay = _Relay(self, self._ARCHIVE)
                relay.faults = [("cut", 2 * _PIECE + 2, error)]
                with patch.object(
                    restore_instance_executor, "RELAY_CHUNK", _PIECE,
                ):
                    self.assertIsNone(self._run(relay, ex))
                self.assertEqual(relay.own.write_chunks.await_count, 2)
                self.assertEqual(
                    bytes(relay.disk[self._part(ex)]),
                    self._ARCHIVE,
                )
                self.assertIn(
                    f"The transfer was cut ({type(error).__name__})",
                    self._log(ex),
                )
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        refused = asyncssh.ChannelOpenError(
            asyncssh.OPEN_ADMINISTRATIVELY_PROHIBITED, "refused for the test",
        )
        relay.faults = [("cut", 3, refused)]
        self.assertIs(self._run(relay, ex), refused)
        relay.own.write_chunks.assert_awaited_once()

    def test_a_source_that_grew_since_it_was_measured_sends_what_was(self):
        """Not past the size read before anything was sent: what the file
        took on since does not reach this server's disk."""
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        relay.grown = b"y" * (3 * _PIECE)
        self.assertIsNone(self._run(relay, ex))
        self.assertEqual(
            bytes(relay.disk[self._part(ex)]), self._ARCHIVE,
        )
        self.assertEqual(relay.reads_closed, 1)

    def test_a_refusal_of_the_server_is_not_tried_again(self):
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        relay.own.write_chunks.side_effect = asyncssh.SFTPPermissionDenied("no")
        exc = self._run(relay, ex)
        self.assertIsInstance(exc, asyncssh.SFTPPermissionDenied)
        relay.own.write_chunks.assert_awaited_once()

    @skipUnless(
        hasattr(asyncio.Task, "cancelling"),
        "the stop is read from Task.cancelling(), from Python 3.11 on;"
        " 3.10 has its own test",
    )
    def test_a_stop_that_comes_as_a_cut_is_not_resumed(self):
        """A person cancels the job while its link here is stuck, and the
        clean-up of that link raises the cut in place of the stop: the
        stop goes on, nothing is tried again."""
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        relay.faults = [("cancel-cut", _PIECE + 1)]
        exc = self._run(relay, ex)
        self.assertIsInstance(exc, asyncio.CancelledError)
        relay.own.write_chunks.assert_awaited_once()
        self.assertNotIn(ex._job_path("restore.zip"), relay.disk)
        self.assertNotIn("The transfer was cut", self._log(ex))

    def _without_cancelling(self):
        """Patch ``asyncio.current_task`` to give a task without
        ``cancelling``, as Python 3.10's: a ``Future`` spec'd mock."""
        return patch.object(
            restore_instance_executor.asyncio, "current_task",
            return_value=create_autospec(asyncio.Future, instance=True),
        )

    def test_a_stop_that_comes_as_a_cut_is_not_resumed_on_3_10(self):
        """No ``Task.cancelling``: the stop is read in the cut's context."""
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        relay.faults = [("cut-of-a-stop", _PIECE + 1)]
        with self._without_cancelling():
            exc = self._run(relay, ex)
        self.assertIsInstance(exc, asyncio.CancelledError)
        relay.own.write_chunks.assert_awaited_once()
        self.assertNotIn("The transfer was cut", self._log(ex))

    def test_a_cut_goes_on_without_task_cancelling(self):
        """No ``Task.cancelling`` and no stop in its context: a cut is
        still gone on from."""
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        relay.faults = [("cut", 2 * _PIECE + 2)]
        with self._without_cancelling(), patch.object(
            restore_instance_executor, "RELAY_CHUNK", _PIECE,
        ):
            self.assertIsNone(self._run(relay, ex))
        self.assertEqual(relay.own.write_chunks.await_count, 2)
        self.assertEqual(
            bytes(relay.disk[self._part(ex)]), self._ARCHIVE,
        )
        self.assertIn("The transfer was cut (ConnectionLost)", self._log(ex))

    def test_a_timeout_is_gone_on_from(self):
        """A timeout raised from ``asyncio.wait_for``'s own
        ``CancelledError`` is a cut, not a stop: with ``Task.cancelling``
        and without it (Python 3.10)."""
        for cancelling in (True, False):
            with self.subTest(cancelling=cancelling):
                _, ex = self._restore_pair(self.host_b)
                relay = _Relay(self, self._ARCHIVE)
                relay.faults = [("timeout", 2 * _PIECE + 2)]
                with ExitStack() as stack:
                    stack.enter_context(patch.object(
                        restore_instance_executor, "RELAY_CHUNK", _PIECE,
                    ))
                    if not cancelling:
                        stack.enter_context(self._without_cancelling())
                    self.assertIsNone(self._run(relay, ex))
                self.assertEqual(relay.own.write_chunks.await_count, 2)
                self.assertEqual(
                    bytes(relay.disk[self._part(ex)]),
                    self._ARCHIVE,
                )
                self.assertIn(
                    "The transfer was cut (TimeoutError)", self._log(ex),
                )

    def test_a_digest_is_the_last_line_s_64_hexadecimal_digits(self):
        """What a server prints before ``sha256sum``'s line is not the
        digest, nor is a word of 64 characters that are not hexadecimal."""
        digest = _digest(self._ARCHIVE)
        for stdout, status, expected in (
            (f"{digest}  restore.zip\n", 0, digest),
            (f"Welcome to the server\n{digest}  restore.zip\n", 0, digest),
            (f"{digest}  restore.zip\nBye\n", 0, None),
            (f"{'z' * 64}  restore.zip\n", 0, None),
            (f"{digest[:63]}  restore.zip\n", 0, None),
            (f"{digest}  restore.zip\n", 1, None),
            ("", 0, None),
        ):
            with self.subTest(stdout=stdout, status=status):
                self.assertEqual(
                    restore_instance_executor._sha256_of(
                        CommandResult(stdout, status),
                    ),
                    expected,
                )

    def test_a_source_that_prints_no_digest_sends_nothing(self):
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        answer = relay.src.run.side_effect

        def no_digest(command, *args, **kwargs):
            """Answer ``sha256sum`` with 64 characters that are no digest."""
            if command.startswith("sha256sum"):
                return CommandResult(f"{'z' * 64}  restore.zip\n", 0)
            return answer(command, *args, **kwargs)

        relay.src.run.side_effect = no_digest
        exc = self._run(relay, ex)
        self.assertIsInstance(exc, RuntimeError)
        self.assertIn("could not be read there", str(exc))
        relay.own.write_chunks.assert_not_called()

    def test_a_relay_stopped_halfway_closes_both_connections(self):
        """A person cancels the job while it relays: the read and both
        connections close, nothing is tried again, the source keeps it."""
        _, ex = self._restore_pair(self.host_b)
        relay = _Relay(self, self._ARCHIVE)
        relay.faults = [("cancel", _PIECE + 1)]
        exc = self._run(relay, ex)
        self.assertIsInstance(exc, asyncio.CancelledError)
        relay.own.write_chunks.assert_awaited_once()
        self.assertEqual(relay.reads_closed, 1)
        relay_events = [
            e for e in relay.events if e[0] in ("open", "close")
        ][2:]
        self.assertEqual(sorted(relay_events), sorted([
            ("open", self.host_a.id), ("open", self.host_b.id),
            ("close", self.host_a.id), ("close", self.host_b.id),
        ]))
        self.assertEqual(relay_events[-2:], [
            ("close", self.host_b.id), ("close", self.host_a.id),
        ])
        self.assertEqual(relay.reads_open_at_source_close(), [0, 0])
        self.assertEqual(relay.source_commands(), ["stat", "sha256sum"])

    def test_a_stop_reaches_a_write_that_hangs(self):
        """A person stops the job while a write to this server hangs. The
        job's run cancels its attempt's task (``run``), and that reaches
        the write: the read and both connections of the relay close, the
        read before its connection, nothing is tried again, and no other
        step of the restore starts, its «Restore database» among them. The
        stop closes it as one before its steps: the job's directory goes
        and the instance keeps its status (the relay touched none of it)."""
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        self.staging.sudo().write({"status": "ok"})
        _, ex = self._restore_pair(self.host_b)
        ex = RestoreInstanceExecutor(ex.job, ex.job.host_id)
        relay = _Relay(self, self._ARCHIVE)
        relay.faults = [("hang", _PIECE + 1)]

        async def stopped_while_it_hangs():
            """Start the attempt, and stop it once its write hangs.

            :return: the attempt's task, done
            """
            relay.hanging = asyncio.Event()
            attempt = asyncio.ensure_future(ex._async_entry())
            await asyncio.wait_for(relay.hanging.wait(), 10)
            attempt.cancel()
            await asyncio.wait({attempt}, timeout=10)
            return attempt

        with relay.hosts(), patch.object(
            RestoreInstanceExecutor, "_close_stale_checkpoint", autospec=True,
        ), patch.object(
            RestoreInstanceExecutor, "_run_detached", autospec=True,
        ) as apart:
            attempt = asyncio.run(stopped_while_it_hangs())
            asyncio.run(ex._dispatch_cancel(JobCancelled(CANCELLED_WHILE_RUNNING)))
        self.assertTrue(attempt.cancelled())
        apart.assert_not_called()
        relay.own.execute.assert_not_called()
        relay.own.write_chunks.assert_awaited_once()
        self.assertEqual(relay.reads_closed, 1)
        self.assertEqual(relay.reads_open_at_source_close(), [0, 0])
        a, b = self.host_a.id, self.host_b.id
        self.assertEqual(
            [e for e in relay.events if e[0] in ("open", "close")],
            [
                ("open", b),  # the job's own
                ("open", a), ("close", a),  # the archive measured
                ("open", a), ("open", b), ("close", b), ("close", a),
                ("close", b),
            ],
        )
        self.assertIn(("run", False, f"rm -rf {ex._job_dir()}"), relay.events)
        self.assertNotIn(ex._job_path("restore.zip"), relay.disk)
        ex._flush_logs()
        log = "\n".join(self.env["cloud.job.log.chunk"].search(
            [("job_id", "=", ex.job.id)],
        ).mapped("content"))
        self.assertNotIn("The transfer was cut", log)
        self.assertIn(f"✗ JobCancelled: {CANCELLED_WHILE_RUNNING}", log)
        # Written by the hook, on a cursor of its own.
        self.staging.invalidate_recordset(["status"])
        self.assertEqual(self.staging.status, "ok")
        self.assertEqual(relay.source_commands(), ["stat", "sha256sum"])


class TestTheRelayParks(_HandoffBase):
    """The relay is the first step of the restore's plan (16-dec-2026):
    once the attempt's budget is spent it parks as any step does, and the
    next attempt goes on from what the part holds. Before, it ran in
    ``before_execute``, where nothing parks: on Odoo.sh a relay past the
    request's 900 s took the panel's process down with every job in it,
    and the next attempt started from nothing.

    Each attempt runs as the job runner runs it (``_async_entry``), with
    the durable cursors on the test's transaction. The steps apart are
    answered without a server (``_apart``): «Verify backup file» checks
    and renames what arrived on the target's disk as its command would.
    The budget is spent once the part holds ``self.limit`` bytes."""

    _ARCHIVE = b"PK" + bytes(range(1, 31))

    def setUp(self):
        """Registry test mode, the instance in a known status."""
        super().setUp()
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        self.staging.sudo().write({"status": "ok"})
        self.limit = None
        self.waits = []
        self.apart = []

    def _spent(self, ex):
        """Whether *ex*'s budget is spent: its part holds ``self.limit``."""
        if self.limit is None:
            return False
        held = self.relay.disk.get(f"{ex._job_path('restore.zip')}.part")
        return len(held or b"") >= self.limit

    async def _apart(self, ex, _transport, _index, label, command, _opts,
                     resume=False):
        """Answer a step apart as its server would, recording it.

        «Verify backup file» checks what arrived against what the source
        said, and renames it, as ``_arrived_check`` does there.

        :return: its result
        :rtype: CommandResult
        """
        self.apart.append((label, command))
        if label != "Verify backup file":
            return CommandResult("", 0)
        archive = ex._job_path("restore.zip")
        held = self.relay.disk.get(f"{archive}.part")
        size, digest = ex._relay_expected
        if held is None or len(held) != size or _digest(held) != digest:
            return CommandResult("", restore_instance_executor._EXIT_RELAYED_DIFFERS)
        self.relay.disk[archive] = self.relay.disk.pop(f"{archive}.part")
        return CommandResult("✓ SHA-256 the same on both servers", 0)

    def _attempt(self, ex, limit=None, closing=True):
        """Run one attempt of *ex*; return what it raised, or None.

        :param int limit: the part's bytes that spend the budget; None
            for an attempt whose budget is never spent
        :param bool closing: whether ``on_success`` is stood in for
        """
        self.limit = limit
        with ExitStack() as stack:
            stack.enter_context(self.relay.hosts())
            stack.enter_context(patch.object(
                RestoreInstanceExecutor, "_budget_spent", autospec=True,
                side_effect=self._spent,
            ))
            stack.enter_context(patch.object(
                RestoreInstanceExecutor, "_run_detached", autospec=True,
                side_effect=self._apart,
            ))
            stack.enter_context(patch.object(
                RestoreInstanceExecutor, "_close_stale_checkpoint", autospec=True,
            ))
            if closing:
                self.success = stack.enter_context(patch.object(
                    RestoreInstanceExecutor, "on_success", autospec=True,
                ))
            stack.enter_context(patch.object(
                restore_instance_executor, "RELAY_CHUNK", _PIECE,
            ))
            sleep = stack.enter_context(patch.object(
                restore_instance_executor.asyncio, "sleep", autospec=True,
            ))
            try:
                asyncio.run(ex._async_entry())
            except Exception as exc:  # noqa: BLE001 — returned
                return exc
            finally:
                self.waits += [call.args[0] for call in sleep.await_args_list]
                # What ``run`` writes at the end of every attempt.
                ex._flush_logs()
        return None

    def _first(self):
        """A cross-host restore, its relay of ``_ARCHIVE`` ready to run."""
        _, pair = self._restore_pair(self.host_b)
        self.relay = _Relay(self, self._ARCHIVE)
        self.relay.own.execute.return_value = CommandResult("", 0)
        return RestoreInstanceExecutor(pair.job, self.host_b)

    def _row(self, job):
        """The job's checkpoint."""
        return self.env["cloud.job.checkpoint"].sudo().search(
            [("job_id", "=", job.id)],
        )

    def _resumed(self, job):
        """The executor of the next attempt, taken up from the checkpoint."""
        ex = RestoreInstanceExecutor(job, self.host_b)
        ex._resume(self._row(job))
        return ex

    def _log(self, job):
        """The job's log, one string."""
        return "\n".join(self.env["cloud.job.log.chunk"].search(
            [("job_id", "=", job.id)], order="id",
        ).mapped("content"))

    def _writes(self):
        """The offset of each write to the target."""
        return [e[1] for e in self.relay.events if e[0] == "write"]

    def test_its_time_up_halfway_parks_at_the_relay(self):
        """The checkpoint parked at the relay, the job's directory and its
        part kept, both connections closed, the line with what was sent."""
        ex = self._first()
        exc = self._attempt(ex, limit=2 * _PIECE)
        self.assertIsInstance(exc, JobParked)
        row = self._row(ex.job)
        self.assertTrue(row.parked)
        self.assertEqual(row.next_index, 0)
        data = row._data()
        self.assertEqual(data["plan"][0], [LABEL_RELAY, "", {"in_panel": True}])
        self.assertEqual(data["plan"][1][0], "Verify backup file")
        self.assertEqual(
            data["carried"]["_relay_expected"],
            [len(self._ARCHIVE), _digest(self._ARCHIVE)],
        )
        # The count of parks without progress travels in the checkpoint.
        self.assertEqual(data["carried"]["_relay_stalls"], 1)
        self.assertEqual(data["job_dir"], ex._job_dir())
        part = f"{ex._job_path('restore.zip')}.part"
        self.assertEqual(bytes(self.relay.disk[part]), self._ARCHIVE[:2 * _PIECE])
        self.assertNotIn(
            ("run", False, f"rm -rf {ex._job_dir()}"), self.relay.events,
        )
        self.assertEqual(self.relay.reads_closed, 1)
        self.assertEqual(self.relay.reads_open_at_source_close(), [0, 0])
        a, b = self.host_a.id, self.host_b.id
        # The relay's two, then the job's own as the attempt ends.
        self.assertEqual(
            [e for e in self.relay.events if e[0] in ("open", "close")][-5:],
            [("open", a), ("open", b), ("close", b), ("close", a), ("close", b)],
        )
        self.assertEqual(self.apart, [])
        log = self._log(ex.job)
        self.assertIn(
            "This attempt's time is up with 0.0 GiB of 0.0 GiB sent: the"
            " transfer goes on in a few seconds.", log,
        )
        self.assertRegex(
            log, r"This attempt sent 0\.0 GiB from ho-host-a in [\d.]+ s"
            r" \([\d.]+ MiB/s\), [\d.]+ s of the panel's CPU\.",
        )
        self.assertIn(f"Read on {self.host_a.name}: 0.0 GiB, SHA-256 in", log)

    def test_the_next_attempt_goes_on_from_the_part_to_verify_file(self):
        """No ``before_execute`` nor ``get_commands`` again, so no second
        SHA-256 on the source; the piece written last is written again,
        and «Verify backup file» checks the whole."""
        ex = self._first()
        self.assertIsInstance(self._attempt(ex, limit=2 * _PIECE), JobParked)
        again = self._resumed(ex.job)
        with patch.object(
            RestoreInstanceExecutor, "before_execute", autospec=True,
            side_effect=AssertionError("before_execute again"),
        ), patch.object(
            RestoreInstanceExecutor, "get_commands", autospec=True,
            side_effect=AssertionError("get_commands again"),
        ):
            self.assertIsNone(self._attempt(again))
        self.assertEqual(self._writes(), [0, _PIECE])
        self.assertEqual(self.relay.source_commands(), ["stat", "sha256sum"])
        archive = ex._job_path("restore.zip")
        self.assertEqual(bytes(self.relay.disk[archive]), self._ARCHIVE)
        self.assertEqual(self.apart[0][0], "Verify backup file")
        self.assertIn(
            f"[ \"$s\" = {len(self._ARCHIVE)} ]", self.apart[0][1],
        )
        self.success.assert_called_once()
        self.assertIn("Going on from 0.0 GiB…", self._log(ex.job))

    def test_a_worker_lost_in_the_relay_is_taken_up_alike(self):
        """The checkpoint at the relay, not parked: the attempt that ran it
        died with it. The next one goes on from the part all the same."""
        ex = self._first()
        self.assertIsInstance(self._attempt(ex, limit=3 * _PIECE), JobParked)
        self._row(ex.job).write({"parked": False, "parked_until": False})
        again = self._resumed(ex.job)
        self.assertEqual(again._running_step, LABEL_RELAY)
        self.assertIsNone(self._attempt(again))
        self.assertEqual(self._writes(), [0, 2 * _PIECE])
        self.assertEqual(
            bytes(self.relay.disk[ex._job_path("restore.zip")]), self._ARCHIVE,
        )

    def test_a_cut_with_the_time_up_parks_without_waiting(self):
        """Neither a wait nor a resume: the next attempt goes on."""
        ex = self._first()
        self.relay.faults = [("cut", _PIECE + 2)]
        exc = self._attempt(ex, limit=_PIECE + 2)
        self.assertIsInstance(exc, JobParked)
        self.assertEqual(self.waits, [])
        self.assertEqual(self._writes(), [0])
        log = self._log(ex.job)
        self.assertIn(
            "The transfer was cut (ConnectionLost) as this attempt's time ran"
            " out.", log,
        )
        self.assertIn(
            "This attempt's time is up: the transfer goes on from where it"
            " stopped in a few seconds.", log,
        )
        self.assertIsNone(self._attempt(self._resumed(ex.job)))
        self.assertEqual(self._writes(), [0, _PIECE])

    def test_three_cuts_fail_and_the_instance_keeps_its_status(self):
        """The error says it, the job's directory and its checkpoint go,
        and the instance keeps its status: only the relay ran, which
        touched nothing of it."""
        ex = self._first()
        self.relay.faults = [("cut", 3)] * 3
        exc = self._attempt(ex, closing=False)
        self.assertIsInstance(exc, RuntimeError)
        self.assertEqual(self.waits, [RELAY_RESUME_WAIT_S, 2 * RELAY_RESUME_WAIT_S])
        self.assertIn(
            f"✗ RuntimeError: The transfer from {self.host_a.name} was cut 3"
            " times: not restored.", self._log(ex.job),
        )
        # Written by the hook, on a cursor of its own.
        self.staging.invalidate_recordset(["status"])
        self.assertEqual(self.staging.status, "ok")
        self.assertFalse(self._row(ex.job))
        self.assertIn(("run", False, f"rm -rf {ex._job_dir()}"), self.relay.events)
        self.assertEqual(self.apart, [])

    def test_a_stop_while_parked_removes_the_job_s_directory(self):
        """The job comes back cancelled: what it left on the server goes,
        and the instance keeps its status."""
        ex = self._first()
        self.assertIsInstance(self._attempt(ex, limit=2 * _PIECE), JobParked)
        later = RestoreInstanceExecutor(ex.job, self.host_b)
        with self.relay.hosts():
            ex.job._close_stopped_before_run(
                later, JobCancelled(CANCELLED_WHILE_RUNNING),
                checkpoint=self._row(ex.job),
            )
        self.assertIn(("run", False, f"rm -rf {ex._job_dir()}"), self.relay.events)
        self.assertFalse(self._row(ex.job))
        # Written by the hook, on a cursor of its own.
        self.staging.invalidate_recordset(["status"])
        self.assertEqual(self.staging.status, "ok")

    def test_an_archive_that_arrived_different_leaves_the_instance_as_it_was(self):
        """«Verify backup file» found the copy different, Odoo still up: the
        job fails with its message, the instance keeps its status, and the
        part goes with the job's directory."""
        ex = self._first()
        self.relay.corrupt = True
        exc = self._attempt(ex, closing=False)
        self.assertIsInstance(exc, RuntimeError)
        self.assertIn(
            f"The backup that arrived from {self.host_a.name} is not the one"
            " handed over there", self._log(ex.job),
        )
        # Written by the hook, on a cursor of its own.
        self.staging.invalidate_recordset(["status"])
        self.assertEqual(self.staging.status, "ok")
        self.assertIn(("run", False, f"rm -rf {ex._job_dir()}"), self.relay.events)

    def test_what_the_job_left_reads_the_step_without_a_command(self):
        """The reconciliation's reading of the checkpoint takes the relay,
        its command empty, as a step with nothing on the server."""
        ex = self._first()
        self.assertIsInstance(self._attempt(ex, limit=2 * _PIECE), JobParked)
        row = self._row(ex.job)
        step, directory, paths, left = self.env["cloud.job"]._left_on_server(
            ex.job, row, row._data()["plan"],
        )
        self.assertEqual(step, [LABEL_RELAY, "", {"in_panel": True}])
        self.assertIsNone(directory)
        self.assertEqual(paths, [ex._job_dir()])
        self.assertEqual(len(left), 1)


class TestTheRelayGivesUp(_HandoffBase):
    """Attempts that park without going further fail as the cuts do
    (Codex's review, 16-dec-2026): cuts that spend the time of every
    attempt before its resumes are used would park the job for ever."""

    _ARCHIVE = b"PK" + bytes(range(1, 31))

    def _relay(self, ex, relay, spent=True):
        """Run *ex*'s relay step once, its checkpoint open.

        ``_park`` stands in for the checkpoint's write.

        :param bool spent: what ``_budget_spent`` answers; None leaves it
            to read the attempt's budget
        :return: what it raised
        """
        ex._checkpoint = True
        with ExitStack() as stack:
            stack.enter_context(relay.hosts())
            if spent is not None:
                stack.enter_context(patch.object(
                    RestoreInstanceExecutor, "_budget_spent", autospec=True,
                    return_value=spent,
                ))
            stack.enter_context(patch.object(
                RestoreInstanceExecutor, "_park", autospec=True,
                side_effect=lambda _ex, _index, reason: JobParked(reason),
            ))
            stack.enter_context(patch.object(
                restore_instance_executor, "RELAY_CHUNK", _PIECE,
            ))
            try:
                asyncio.run(
                    ex._run_in_panel(relay.own, 0, LABEL_RELAY, {"in_panel": True}),
                )
            except Exception as exc:  # noqa: BLE001 — returned
                return exc
        return None

    def test_attempts_that_send_nothing_more_fail_after_the_resumes(self):
        _, ex = self._restore_pair(self.host_b)
        ex._relay_expected = [len(self._ARCHIVE), _digest(self._ARCHIVE)]
        relay = _Relay(self, self._ARCHIVE)
        for attempt in range(RELAY_RESUMES):
            with self.subTest(attempt=attempt):
                self.assertIsInstance(self._relay(ex, relay), JobParked)
                self.assertEqual(ex._relay_stalls, attempt + 1)
        exc = self._relay(ex, relay)
        self.assertIsInstance(exc, RuntimeError)
        self.assertIn(f"The transfer from {self.host_a.name} was cut 3 times", str(exc))

    def test_an_attempt_that_goes_further_clears_the_count(self):
        _, ex = self._restore_pair(self.host_b)
        ex._relay_expected = [len(self._ARCHIVE), _digest(self._ARCHIVE)]
        ex._relay_stalls = RELAY_RESUMES
        relay = _Relay(self, self._ARCHIVE)
        relay.disk[f"{ex._job_path('restore.zip')}.part"] = bytearray(
            self._ARCHIVE[:3 * _PIECE],
        )
        self.assertIsInstance(self._relay(ex, relay), JobParked)
        self.assertEqual(ex._relay_reached, 2 * _PIECE)
        self.assertEqual(ex._relay_stalls, 1)

    def test_without_a_budget_or_with_steps_attached_it_never_parks(self):
        """No checkpoint's budget to spend (``limit_time_real`` 0), or a
        step apart that ran attached to the request: the relay goes to
        its end in the attempt."""
        for attached in (False, True):
            with self.subTest(attached=attached):
                _, ex = self._restore_pair(self.host_b)
                ex._relay_expected = [len(self._ARCHIVE), _digest(self._ARCHIVE)]
                ex._detached_attached = attached
                relay = _Relay(self, self._ARCHIVE)
                ex._budget_ends = None
                self.assertIsNone(
                    self._relay(ex, relay, spent=True if attached else None),
                )
                self.assertEqual(
                    bytes(relay.disk[f"{ex._job_path('restore.zip')}.part"]),
                    self._ARCHIVE,
                )


class TestWhatArrivedIsChecked(_HandoffBase):
    """What a relay brought is checked on this server by «Verify backup
    file», apart from the panel's request, before anything is restored
    (16-dec-2026: its ``sha256sum`` ran in that request, at the end of a
    transfer of unknown length)."""

    _ARCHIVE = b"PK" + bytes(range(1, 31))

    def _check(self, held, size=None, digest=None):
        """Run ``_arrived_check`` with ``bash`` over a part holding *held*.

        :param bytes held: the part's content, or None for no part
        :param int size: the size the source said; the archive's by default
        :param str digest: the SHA-256 it said; the archive's by default
        :return: the exit status, the stdout, and what the directory holds
            afterwards, by name
        :rtype: tuple
        """
        with tempfile.TemporaryDirectory() as tmp:
            part, archive = Path(tmp, "restore.zip.part"), Path(tmp, "restore.zip")
            if held is not None:
                part.write_bytes(held)
            check = restore_instance_executor._arrived_check(
                str(part), str(archive),
                len(self._ARCHIVE) if size is None else size,
                digest or _digest(self._ARCHIVE), "✓ arrived whole",
            )
            done = subprocess.run(
                ["bash", "-c", check], capture_output=True, text=True,
                check=False,
            )
            left = {p.name: p.read_bytes() for p in Path(tmp).iterdir()}
        return done.returncode, done.stdout, left

    def test_the_same_archive_is_put_in_place_and_said(self):
        status, out, left = self._check(self._ARCHIVE)
        self.assertEqual(status, 0)
        self.assertEqual(out.strip(), "✓ arrived whole")
        self.assertEqual(left, {"restore.zip": self._ARCHIVE})

    def test_another_size_or_digest_exits_with_its_own_status(self):
        """Only a difference found says «different»; the part stays for
        the job's directory to take, and nothing is put in place."""
        for case, held, size, digest in (
            ("content", b"PK" + bytes(30), None, None),
            ("size", self._ARCHIVE, len(self._ARCHIVE) + 1, None),
            ("digest", self._ARCHIVE, None, "0" * 64),
        ):
            with self.subTest(case=case):
                status, out, left = self._check(held, size, digest)
                self.assertEqual(
                    status, restore_instance_executor._EXIT_RELAYED_DIFFERS,
                )
                self.assertEqual(out, "")
                self.assertEqual(list(left), ["restore.zip.part"])

    def test_a_part_that_cannot_be_read_is_not_called_different(self):
        """No part, or one ``sha256sum`` cannot read: a plain failure, not
        the exit that says the copy differs."""
        status, _out, left = self._check(None)
        self.assertEqual(status, 1)
        self.assertEqual(left, {})

    def _restore(self, host, expected=None):
        """A ``from_host`` restore on *host* whose relay read *expected*.

        :return: the executor and its «Verify backup file» step
        """
        _, ex = self._restore_pair(host)
        ex._inst_dir = lambda _inst: "~/projects/ho-staging"
        ex._relay_expected = expected
        verify = next(
            step for step in ex.get_commands() if step[0] == "Verify backup file"
        )
        return ex, verify

    def test_between_servers_the_check_goes_before_verify_file(self):
        size, digest = len(self._ARCHIVE), _digest(self._ARCHIVE)
        ex, verify = self._restore(self.host_b, [size, digest])
        archive = ex._job_path("restore.zip")
        plain = ex.run_script(
            "restore.sh", ["verify-file", "~/projects/ho-staging", archive, "copy"],
            env=script_env(ex._inst().odoo_version),
        )
        self.assertEqual(verify[1], "; ".join((
            restore_instance_executor._arrived_check(
                f"{archive}.part", archive, size, digest,
                f"✓ Backup transferred to this host (0.0 GiB; SHA-256 the same"
                f" on both servers: {digest[:12]}…).",
            ),
            plain,
        )))
        self.assertEqual(verify[2], {"stop_on_failure": True, "detached": True})
        # The line two walks of the QA read, whatever writes it.
        self.assertIn("SHA-256 the same on both servers", verify[1])

    def test_on_the_same_server_verify_file_is_as_it_was(self):
        source, ex = self._restore_pair(self.host_a)
        ex._inst_dir = lambda _inst: "~/projects/ho-staging"
        verify = next(
            step for step in ex.get_commands() if step[0] == "Verify backup file"
        )
        self.assertEqual(verify[1], ex.run_script("restore.sh", [
            "verify-file", "~/projects/ho-staging",
            handoff_archive_path(self.env, source.id), "copy",
        ], env=script_env(ex._inst().odoo_version)))

    def test_the_relay_is_the_first_step_between_servers_only(self):
        """The panel's own step, before «Verify backup file»; on the same
        server the plan is as it was, without it."""
        ex, _verify = self._restore(self.host_b, [1, "a" * 64])
        labels = [step[0] for step in ex.get_commands()]
        self.assertEqual(ex.get_commands()[0], (LABEL_RELAY, "", {"in_panel": True}))
        self.assertEqual(labels[1], "Verify backup file")
        _, same = self._restore_pair(self.host_a)
        same._inst_dir = lambda _inst: "~/projects/ho-staging"
        labels = [step[0] for step in same.get_commands()]
        self.assertNotIn(LABEL_RELAY, labels)
        self.assertEqual(labels[0], "Verify backup file")

    def test_a_relay_that_measured_nothing_plans_nothing(self):
        with self.assertRaisesRegex(RuntimeError, "was not measured"):
            self._restore(self.host_b)

    def test_a_copy_that_arrived_different_says_so(self):
        """Its own exit is the message of a copy that differs; any other
        failure of the step, or that exit on the same server, says its
        status."""
        ex, _verify = self._restore(self.host_b, [1, "a" * 64])
        differs = restore_instance_executor._EXIT_RELAYED_DIFFERS
        self.assertEqual(ex.parse_results({
            "Verify backup file": {"stdout": "", "exit_status": differs},
        }), [
            f"The backup that arrived from {self.host_a.name} is not the one"
            " handed over there (its SHA-256 or size differs): not restored."
            f" The backup stays on {self.host_a.name}; run the restore again."
        ])
        self.assertEqual(ex.parse_results({
            "Verify backup file": {"stdout": "", "exit_status": 1},
        }), ["'Verify backup file' exited with status 1"])
        _, same = self._restore_pair(self.host_a)
        self.assertEqual(same.parse_results({
            "Verify backup file": {"stdout": "", "exit_status": differs},
        }), [f"'Verify backup file' exited with status {differs}"])


# ── The attachment relay still works (and reads bytes, not base64) ──────────


class TestFromJobStillWorks(_HandoffBase):

    def test_from_job_uploads_the_attachment_bytes(self):
        source = self._create_job("backup_download", self.host_a, self.prod)
        self.env["ir.attachment"].create({
            "name": "ho-prod-backup-x-full.zip",
            "type": "binary",
            "raw": b"zip-bytes",
            "res_model": "cloud.job",
            "res_id": source.id,
        })
        restore = self._create_job(
            "restore_instance", self.host_a, self.staging,
        )
        restore.payload = {"mode": "from_job", "source_job_id": source.id}
        ex = self._make_restore_executor(restore)
        own = self._transport()
        asyncio.run(ex.before_execute(own))
        (up_local, up_remote), _kw = own.upload_file.call_args
        self.assertEqual(up_remote, ex._job_path("restore.zip"))

    def test_from_job_without_attachment_is_refused(self):
        source = self._create_job("backup_download", self.host_a, self.prod)
        restore = self._create_job(
            "restore_instance", self.host_a, self.staging,
        )
        restore.payload = {"mode": "from_job", "source_job_id": source.id}
        ex = self._make_restore_executor(restore)
        with self.assertRaises(ValueError):
            asyncio.run(ex.before_execute(self._transport()))

    def test_from_job_refuses_a_download_the_instance_s_server_serves(self):
        """A download the instance's server serves (Backup downloads,
        ``server``) leaves the job an attachment of type ``url``: the panel
        holds no copy, and the restore says so before it sends anything."""
        source = self._create_job("backup_download", self.host_a, self.prod)
        self.env["ir.attachment"].create({
            "name": "ho-prod-backup-x-full.zip",
            "type": "url",
            "url": f"/cloud/job/{source.id}/backup_file/{'a' * 32}",
            "res_model": "cloud.job",
            "res_id": source.id,
        })
        restore = self._create_job(
            "restore_instance", self.host_a, self.staging,
        )
        restore.payload = {"mode": "from_job", "source_job_id": source.id}
        ex = self._make_restore_executor(restore)
        own = self._transport()
        with self.assertRaisesRegex(
            ValueError, "served from the instance's server and the panel holds no copy",
        ):
            asyncio.run(ex.before_execute(own))
        own.upload_file.assert_not_called()


class TestARestoreRetriedAfterAFailure(_HandoffBase):
    """A restore that fails keeps the handoff; the next attempt uses it
    and removes it."""

    def _run(self, ex, fail_restore):
        """Run *ex*'s whole job on host A; ``Restore database`` fails if
        *fail_restore*.

        :return: the commands the steps ran, and the exception, if any
        """
        transport = self._transport()

        def _answer(command, *_args, **_kwargs):
            """Exit 1 for the database restore when asked to fail."""
            failed = fail_restore and " restore-db " in command
            return CommandResult("", 1 if failed else 0)

        transport.execute.side_effect = _answer
        real_commands = type(ex).get_commands

        def _attached(executor):
            """The job's steps, every one attached: what is checked is the
            archive each run uses, not where a step marked ``detached``
            runs."""
            return [
                (step[0], step[1], {
                    key: value for key, value in step[2].items()
                    if key != "detached"
                }) if len(step) == 3 else step
                for step in real_commands(executor)
            ]

        exc = None
        with patch.object(
            type(self.host_a), "get_transport", autospec=True,
        ) as get_transport, patch.object(
            type(ex), "on_failure", autospec=True,
        ), patch.object(type(ex), "on_success", autospec=True), patch.object(
            type(ex), "get_commands", autospec=True, side_effect=_attached,
        ):
            get_transport.return_value.__aenter__.return_value = transport
            try:
                asyncio.run(ex._async_entry())
            except RuntimeError as error:
                exc = error
        return [c.args[0] for c in transport.execute.await_args_list], exc

    def test_the_archive_survives_the_failure_and_goes_after_success(self):
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        source, pair = self._restore_pair(self.host_a)
        first = RestoreInstanceExecutor(pair.job, self.host_a)
        handoff = handoff_dir(self.env, source.id)
        archive = handoff_archive_path(self.env, source.id)
        ran, exc = self._run(first, fail_restore=True)
        self.assertIsInstance(exc, RuntimeError)
        self.assertTrue(any(f" {archive}" in c for c in ran))
        self.assertNotIn(f"rm -rf {handoff}", ran)
        again = RestoreInstanceExecutor(first.job, self.host_a)
        ran, exc = self._run(again, fail_restore=False)
        self.assertIsNone(exc)
        self.assertTrue(any(f" {archive}" in c for c in ran))
        self.assertEqual(ran[-1], f"rm -rf {handoff}")


class TestTheHandoffGoesWithItsChain(_HandoffBase):
    """A restore that will not run takes its handoff with it, without
    reaching a host from the transaction that says so.

    The cancellation runs in a request, in the dispatcher with the
    queues' locks held, or in the transaction recording the end of a
    chain's step; a host that is slow or down would hold them all
    (28-oct-2026: it opened an SSH session from there). A hidden job of
    the download's host removes the archive instead.
    """

    def setUp(self):
        """A download that ran on host A, and its restore on host B, the
        two steps of one chain."""
        super().setUp()
        self.source, ex = self._restore_pair(self.host_b)
        self.restore = ex.job
        (self.source | self.restore).write({"queue_chain_key": "handoff-chain"})
        _ran(self.source)

    def _no_host(self):
        """Patch the hosts' transport to fail the test if anything opens it."""
        return patch.object(
            type(self.env["cloud.host"]), "get_transport", autospec=True,
            side_effect=AssertionError("a host was reached"),
        )

    def _graph(self, job, state, graph="handoff-graph"):
        """Put *job* in a queue_job graph, in *state*."""
        uuid = f"{graph}-{job.id}"
        self.env["queue.job"].sudo().create({
            "uuid": uuid, "name": uuid, "state": state,
            "method_name": "execute", "model_name": "cloud.job",
            "func_string": "execute()", "graph_uuid": graph,
        })
        job.write({"queue_job_uuid": uuid, "state": state})
        return job.queue_job_id

    def test_cancelling_it_in_the_queue_makes_no_ssh_call(self):
        self.restore.write({"state": "queued"})
        with self._no_host() as get_transport:
            cancelled = self.env["cloud.job"]._cancel_queued(
                self.restore, "Cancelled for the test.",
            )
        self.assertEqual(cancelled, self.restore)
        get_transport.assert_not_called()
        (discard,) = _discards(self.env, self.source)
        self.assertEqual(discard.host_id, self.host_a)
        self.assertNotIn("handoff", str(discard.payload))

    def test_a_chain_that_ends_before_the_restore_takes_the_handoff(self):
        """A step between the download and the restore fails: the restore
        is cancelled with the rest of the chain, and the handoff goes."""
        step = self._create_job("restart_instance", self.host_b, self.staging)
        restore = self._create_job(
            "restore_instance", self.host_b, self.staging,
        )
        restore.payload = {"mode": "from_host", "source_job_id": self.source.id}
        (step | restore).write({"queue_chain_key": "handoff-chain"})
        failing = self._graph(step, "started")
        self._graph(restore, "wait_dependencies")
        with self._no_host() as get_transport:
            failing.write({"state": "failed"})
        get_transport.assert_not_called()
        restore.invalidate_recordset(["state"])
        self.assertEqual(restore.state, "cancelled")
        (discard,) = _discards(self.env, self.source)
        self.assertEqual(discard.host_id, self.host_a)

    def test_a_restore_cancelled_before_it_started_takes_the_handoff(self):
        """Dispatched, not started, cancelled through its queue job."""
        queued = self._graph(self.restore, "pending")
        with self._no_host() as get_transport:
            queued.write({"state": "cancelled"})
        get_transport.assert_not_called()
        (discard,) = _discards(self.env, self.source)
        self.assertEqual(discard.host_id, self.host_a)

    def test_a_restore_of_another_chain_leaves_it_alone(self):
        """A restore asked for by hand (``cloud.job.enqueue``) naming a
        download it did not chain with: cancelling it removes nothing.
        The hook runs as the superuser, so reading the download is no
        proof the restore may name it (28-oct-2026: anyone who may queue
        a restore removed the archive another chain was restoring)."""
        for key in (False, "another-chain"):
            with self.subTest(chain=key):
                foreign = self._create_job(
                    "restore_instance", self.host_b, self.staging,
                )
                foreign.write({
                    "payload": {
                        "mode": "from_host", "source_job_id": self.source.id,
                    },
                    "queue_chain_key": key,
                    "state": "queued",
                })
                with self._no_host():
                    self.env["cloud.job"]._cancel_queued(
                        foreign, "Cancelled for the test.",
                    )
                self.assertFalse(_discards(self.env, self.source))

    def test_the_retry_of_its_restore_still_takes_it(self):
        """A retry is not in the chain, but the job it retries is."""
        retry = self._create_job("restore_instance", self.host_b, self.staging)
        retry.write({
            "payload": dict(self.restore.payload),
            "retry_of_id": self.restore.id,
            "state": "queued",
        })
        with self._no_host():
            self.env["cloud.job"]._cancel_queued(retry, "Cancelled for the test.")
        (discard,) = _discards(self.env, self.source)
        self.assertEqual(discard.host_id, self.host_a)

    def test_a_restore_that_failed_keeps_it_for_its_retry(self):
        """Its retry restores the same archive; the sweep takes it if no
        retry comes."""
        queued = self._graph(self.restore, "started")
        queued.write({"state": "failed"})
        self.assertFalse(_discards(self.env, self.source))

    def test_the_hidden_job_removes_the_handoff_on_the_download_s_host(self):
        """It names the directory only on the host, recomputed from the
        download, and waits for nothing there."""
        self.env["cloud.job"].sudo().enqueue(
            self.host_a.id, False, "discard_handoff",
            payload={"source_job_id": self.source.id},
        )
        (discard,) = _discards(self.env, self.source)
        self.assertIn(
            "discard_handoff", self.env["cloud.job"]._get_hidden_job_types(),
        )
        self.assertEqual(
            self.env["cloud.job"]._get_job_type_min_group()["discard_handoff"],
            "group_cloud_manager",
        )
        executor = executor_registry.get("discard_handoff")(
            discard, self.host_a,
        )
        self.assertEqual(
            [step[:2] for step in executor.get_commands()],
            [("Remove the handed-over archive",
              f"rm -rf {handoff_dir(self.env, self.source.id)}")],
        )


class TestAHandoffNobodyWaitsFor(_HandoffBase):
    """A handoff goes when no restore will come for it, and stays while
    one may (28-oct-2026).

    A restore cancelled while its download still ran had its removal
    queued before there was anything to remove: the download handed the
    archive over afterwards, and it stayed until the day-old sweep. And
    that sweep took a handoff whose restore was still waiting its turn.
    """

    def setUp(self):
        """A download on host A that ran, and its restore on host B, the
        two steps of one chain."""
        super().setUp()
        # The download reads its chain on a cursor of its own.
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        self.source, ex = self._restore_pair(self.host_b)
        self.restore = ex.job
        (self.source | self.restore).write({
            "queue_chain_key": "awaited-chain",
        })
        self.source.payload = {
            "time": "live", "download_type": "all", "handoff": "host",
        }
        _ran(self.source)

    def _hand_over(self):
        """Run the download's last hook; return what it ran on the host."""
        ex = executor_registry.get("backup_download")(self.source, self.host_a)
        transport = self._transport()
        asyncio.run(ex.after_commands(transport, {}))
        return [c.args[0] for c in transport.run.await_args_list]

    def test_a_handoff_whose_restore_was_cancelled_meanwhile_goes(self):
        self.restore.write({"state": "cancelled"})
        self.assertIn(
            f"rm -rf {handoff_dir(self.env, self.source.id)}", self._hand_over(),
        )

    def test_a_connection_lost_removing_it_does_not_fail_the_download(self):
        """The archive was handed over; if the removal cannot reach the
        host the day's sweep takes it, and the job stays done (N5)."""
        self.restore.write({"state": "cancelled"})
        ex = executor_registry.get("backup_download")(self.source, self.host_a)
        transport = self._transport()
        transport.run.side_effect = ConnectionResetError("lost")
        asyncio.run(ex.after_commands(transport, {}))  # must not raise
        transport.run.assert_awaited_once()
        logged = " ".join(msg for msg, _src in ex._log_buffer)
        self.assertNotIn("was removed from the host", logged)
        self.assertIn("sweep", logged)

    def test_a_handoff_its_restore_waits_for_stays(self):
        self.restore.write({"state": "wait_dependencies"})
        self.assertEqual(self._hand_over(), [])

    def test_a_handoff_nobody_is_known_to_wait_for_stays(self):
        """Without a chain there is no telling: the sweep decides."""
        self.restore.write({"state": "cancelled", "queue_chain_key": False})
        self.source.write({"queue_chain_key": False})
        self.assertEqual(self._hand_over(), [])

    def test_the_sweep_spares_what_a_restore_still_waits_for(self):
        """On the download's host only, and only while the restore may
        still run."""
        name = handoff_dir(self.env, self.source.id).rsplit("/", 1)[1]
        self.restore.write({"state": "wait_dependencies"})
        sweep = abstract_executor.handoff_sweep(self.env, self.host_a)
        self.assertIn(f"! -name {name}", sweep)
        self.assertNotIn(name, abstract_executor.handoff_sweep(
            self.env, self.host_b,
        ))
        self.restore.write({"state": "cancelled"})
        self.assertEqual(
            abstract_executor.handoff_sweep(self.env, self.host_a),
            HANDOFF_SWEEP,
        )

    def test_lab_the_sweep_keeps_the_awaited_one_only(self):
        """Real directories, a day and more old."""
        self.restore.write({"state": "queued"})
        name = handoff_dir(self.env, self.source.id).rsplit("/", 1)[1]
        old = time.time() - 2 * 86400
        with tempfile.TemporaryDirectory() as tmp:
            for each in (name, ".incubacloud-handoff-0000000000000000"):
                Path(tmp, each).mkdir()
                os.utime(Path(tmp, each), (old, old))
            done = subprocess.run(
                ["sh", "-c", abstract_executor.handoff_sweep(
                    self.env, self.host_a, roots=(tmp,),
                )],
                check=False,
            )
            self.assertEqual(done.returncode, 0)
            self.assertEqual([p.name for p in Path(tmp).iterdir()], [name])
