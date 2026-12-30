"""Where a backup asked for download goes (9-dec-2026, ``backup_delivery``).

The setting Backup downloads, how ``auto`` resolves, the panel's way (the
archive in pieces straight into the filestore, never a temporary file nor
the whole archive in memory), the filestore's garbage collector against
that publication, the one check every way out makes before ``sudo()``,
and the instance's server's way: the archive handed over and served
there, an attachment of type ``url``, the router's labels, the
credential and the hourly cleanup that stops it (10-dec-2026).
"""
import asyncio
import collections
import contextlib
import errno
import fcntl
import hashlib
import io
import json
import os
import stat
import time
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from odoo import SUPERUSER_ID, api, fields
from odoo.exceptions import AccessError, MissingError, UserError
from odoo.modules.registry import Registry
from odoo.tests import new_test_user, tagged
from odoo.tests.common import BaseCase, HttpCase, TransactionCase, get_db_name

from ..models import backup_delivery, ir_attachment
from ..models.backup_create_executor import BackupCreateExecutor
from ..models.abstract_executor import handoff_dir
from ..models.backup_delivery import (
    ATTACHMENT_MAX_BYTES,
    DOWNLOAD_SERVER_IMAGE,
    DOWNLOAD_TTL,
    PANEL_DISK_RESERVE,
    BackupFileRefused,
    authorized_backup_file,
    backup_file_path,
    download_container,
    download_labels,
    download_path,
    download_token,
    resolve_delivery,
    room_refusal,
    server_download_url,
)
from ..models.backup_download_executor import BackupDownloadExecutor
from ..models.backup_download_neutralized_executor import (
    BackupDownloadNeutralizedExecutor,
)
from ..models.ir_attachment import PART_STALE_S
from ..models.restore_instance_executor import DiscardHandoffExecutor
from ..models.transport import CommandResult, SSHTransport
from ..restore_space import GIB
from .test_cloud_security import CloudSecurityBase

#: A job directory pinned for the tests: it is random in a run.
_JOB_DIR = "/tmp/.incubacloud-job-00112233aabbccdd"

#: What ``shutil.disk_usage`` answers.
_Usage = collections.namedtuple("_Usage", "total used free")

#: Plenty of room on the filestore's disk.
_ROOMY = 100 * GIB

#: A disk large enough to keep the whole reserve of 5 GiB.
_LARGE_DISK = 1000 * GIB


class _DeliveryCase(TransactionCase):
    """A staging deployed on a host; the filestore's disk and Odoo.sh
    as each test says."""

    def setUp(self):
        """The host, the staging, room on the disk, not on Odoo.sh."""
        super().setUp()
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        self.host = self.env["cloud.host"].create({
            "name": "delivery", "ip_address": "192.0.2.96",
            "user": "ubuntu", "wildcard_domain": "delivery.example.com",
        })
        project = self.env["cloud.project"].create({"name": "delivery"})
        self.staging = self.env["cloud.instance"].create({
            "name": "delivery-staging", "project_id": project.id,
            "environment": "staging", "host_id": self.host.id,
            "state": "deployed", "odoo_version": "19.0",
        })
        self.settings = self.env["cloud.settings"].sudo()._get()
        self.free = _ROOMY
        self.total = _LARGE_DISK
        usage = patch.object(
            backup_delivery.shutil, "disk_usage", autospec=True,
            side_effect=lambda _path: _Usage(
                self.total, self.total - self.free, self.free,
            ),
        )
        usage.start()
        self.addCleanup(usage.stop)
        environ = patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("ODOO_STAGE", None)
        self.ran = []
        self.lines = []

    def _executor(self, cls=BackupDownloadExecutor, payload=None, job=None):
        """An executor of *cls* for a job of its type on the staging.

        :param job: the job to run again, as another worker does; a new
            one by default
        :rtype: AbstractExecutor
        """
        job = job or self.env["cloud.job"].sudo().create({
            "name": cls._job_type, "host_id": self.host.id,
            "instance_id": self.staging.id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", cls._job_type)], limit=1,
            ).id,
            "payload": payload or {"time": "live", "download_type": "all"},
        })
        executor = cls(job, self.host)
        executor._job_dir_path = _JOB_DIR
        executor._sys = self.lines.append
        return executor

    def _transport(self, data, size=None, fault=None, after=None):
        """A transport whose archive is *data*, sent in pieces of 4 bytes.

        :param bytes data: the archive
        :param int size: what ``stat`` measures, ``len(data)`` by default
        :param Exception fault: raised once *after* bytes were sent
        :param int after: where *fault* is raised
        :rtype: MagicMock
        """
        transport = MagicMock(spec=SSHTransport)
        measured = len(data) if size is None else size

        async def run(command, *_args, **_kwargs):
            """Answer every check, and ``stat`` with the archive's size."""
            self.ran.append(command)
            if command.startswith("stat -c %s "):
                return CommandResult(f"{measured}\n", 0)
            return CommandResult("", 0)

        async def chunks(_path, *_args, **_kwargs):
            """The archive, in pieces of 4 bytes."""
            for start in range(0, len(data), 4):
                if fault is not None and start >= after:
                    raise fault
                yield data[start:start + 4]

        transport.run.side_effect = run
        transport.read_chunks.side_effect = chunks
        return transport

    def _attachments(self, job):
        """The files attached to *job*."""
        return self.env["ir.attachment"].sudo().search([
            ("res_model", "=", "cloud.job"), ("res_id", "=", job.id),
        ])

    def _parts(self, job):
        """The parts of *job* left in the filestore."""
        parts = Path(self.env["ir.attachment"]._ic_parts_dir())
        return sorted(p.name for p in parts.glob(f"{job.id}-*"))

    def _left_part(self, job_id, size, content=b""):
        """A part of *job_id* that a worker that died left: no one holds it.

        :param int job_id: the job in its name
        :param int size: the size in its name
        :param bytes content: what it holds
        :return: its path
        :rtype: Path
        """
        path = Path(
            self.env["ir.attachment"]._ic_parts_dir(),
            f"{job_id}-{size}-{os.urandom(4).hex()}",
        )
        path.write_bytes(content)
        self.addCleanup(path.unlink, missing_ok=True)
        return path


class TestTheSetting(_DeliveryCase):
    """Backup downloads: Automatic unless set."""

    def test_automatic_by_default(self):
        self.assertEqual(
            self.env["cloud.settings"].default_get(["backup_download_delivery"]),
            {"backup_download_delivery": "auto"},
        )
        self.assertEqual(
            self.settings._fields["backup_download_delivery"].get_values(self.env),
            ["auto", "panel", "server"],
        )


class TestAutoResolves(_DeliveryCase):
    """``resolve_delivery``: the table of the plan (part B §1)."""

    def test_a_backup_that_fits_stays_on_the_panel_off_odoo_sh(self):
        plan = resolve_delivery(self.env, GIB)
        self.assertEqual((plan.modes, plan.refused), (("panel", "server"), {}))

    def test_on_odoo_sh_the_server_first_then_the_panel(self):
        os.environ["ODOO_STAGE"] = "production"
        plan = resolve_delivery(self.env, GIB)
        self.assertEqual(plan.modes, ("server", "panel"))
        self.assertEqual(plan.refused, {"panel": "this panel runs on Odoo.sh"})

    def test_two_gib_or_more_goes_to_the_server(self):
        for odoo_sh in (False, True):
            with self.subTest(odoo_sh=odoo_sh):
                if odoo_sh:
                    os.environ["ODOO_STAGE"] = "production"
                plan = resolve_delivery(self.env, ATTACHMENT_MAX_BYTES + 1)
                self.assertEqual(plan.modes, ("server",))
                self.assertEqual(plan.refused, {"panel": "it is 2 GiB or larger"})
        os.environ.pop("ODOO_STAGE")
        self.assertEqual(
            resolve_delivery(self.env, ATTACHMENT_MAX_BYTES).modes[0], "panel",
        )

    def test_without_room_goes_to_the_server(self):
        self.free = PANEL_DISK_RESERVE + GIB - 1
        plan = resolve_delivery(self.env, GIB)
        self.assertEqual(plan.modes, ("server",))
        self.assertIn("its disk has", plan.refused["panel"])
        self.free = PANEL_DISK_RESERVE + GIB
        self.assertEqual(resolve_delivery(self.env, GIB).modes[0], "panel")

    def test_what_another_part_still_needs_counts(self):
        """A part of 2 GiB of which 4 bytes are written takes what it
        still needs: 4 bytes are left above the reserve."""
        self.free = PANEL_DISK_RESERVE + 2 * GIB
        with self.env["ir.attachment"]._ic_part(
            999999, 2 * GIB, reserve=False,
        ) as (_part, fp):
            fp.write(b"PK..")
            fp.flush()
            self.assertEqual(
                self.env["ir.attachment"]._ic_reserved_bytes(), 2 * GIB - 4,
            )
            self.assertEqual(resolve_delivery(self.env, 5).modes, ("server",))
            self.assertEqual(resolve_delivery(self.env, 4).modes[0], "panel")

    def test_files_kept_off_its_disk_go_to_the_server(self):
        """In the database, or in any store but the filestore."""
        for location in ("db", "s3"):
            with self.subTest(location=location):
                self.env["ir.config_parameter"].sudo().set_param(
                    "ir_attachment.location", location,
                )
                plan = resolve_delivery(self.env, 10)
                self.assertEqual(plan.modes, ("server",))
                self.assertEqual(
                    plan.refused,
                    {"panel": "it does not keep its files on its own disk"},
                )

    def test_a_small_disk_keeps_a_fifth_free(self):
        """Odoo.sh's disk: 11 GB with 6.5 free keeps 2.2 GB, not 5 GiB, and
        takes a backup of 4 GB; with 5 GiB fixed it took 1.5 at most."""
        self.total, self.free = 11 * 10 ** 9, 6.5 * 10 ** 9
        reserve = backup_delivery.panel_disk_reserve
        self.assertEqual(reserve(self.total), 2.2 * 10 ** 9)
        self.assertEqual(reserve(_LARGE_DISK), PANEL_DISK_RESERVE)
        self.assertIsNone(room_refusal(self.env, 4 * 10 ** 9))
        self.assertIsNotNone(room_refusal(self.env, int(4.4 * 10 ** 9)))
        # Under 5 GiB free, the downloads still go on.
        self.free = 4 * 10 ** 9
        self.assertIsNone(room_refusal(self.env, GIB))

    def test_a_refusal_says_a_small_archive_s_size(self):
        """An export of a few MiB is not said as 0.0 GiB."""
        self.free = PANEL_DISK_RESERVE
        why = room_refusal(self.env, 3 * 1024 ** 2)
        self.assertIn("the archive needs 3.0 MiB with 5.0 GiB kept free", why)

    def test_a_refusal_says_an_archive_of_kib_in_kib(self):
        """Nor one of a few KiB as 0.0 MiB."""
        self.free = PANEL_DISK_RESERVE
        why = room_refusal(self.env, 3 * 1024)
        self.assertIn("the archive needs 3.0 KiB with 5.0 GiB kept free", why)

    def test_a_disk_without_hard_links_keeps_no_backup(self):
        """A FUSE without ``link``, or a disk that refuses one: the panel
        is refused before anything is fetched, saying why."""
        for code in (errno.ENOSYS, errno.EPERM, errno.EXDEV, errno.EOPNOTSUPP):
            with self.subTest(errno=errno.errorcode[code]), patch.object(
                os, "link", autospec=True, side_effect=OSError(code, os.strerror(code)),
            ):
                plan = resolve_delivery(self.env, 10)
                self.assertEqual(plan.modes, ("server",))
                self.assertIn("makes no hard links", plan.refused["panel"])
        parts = Path(self.env["ir.attachment"]._ic_parts_dir())
        self.assertEqual(list(parts.glob(".link-probe-*")), [])
        self.assertIsNone(backup_delivery.attachment_refusal(self.env, 10))

    def test_set_by_hand(self):
        self.settings.backup_download_delivery = "panel"
        self.assertEqual(resolve_delivery(self.env, 10).modes, ("panel",))
        plan = resolve_delivery(self.env, ATTACHMENT_MAX_BYTES + 1)
        self.assertEqual(plan.modes, ())
        self.settings.backup_download_delivery = "server"
        self.assertEqual(resolve_delivery(self.env, 10).modes, ("server",))


class TestThePanelKeepsItInPieces(_DeliveryCase):
    """The panel's way: the pieces into a part of the filestore, the part
    into the attachment's file (part B §3)."""

    _DATA = b"PK\x03\x04" + os.urandom(6) + b"zz"

    def _deliver(self, executor, transport):
        """Run the download's delivery, closing hook as it runs."""
        asyncio.run(executor._download_zip(transport))

    def test_three_pieces_become_the_attachment(self):
        """Its file is the filestore's own, by SHA-1, and nothing went
        through a temporary file, ``download_file`` or ``read_bytes``."""
        executor = self._executor()
        transport = self._transport(self._DATA)
        with patch("tempfile.mkstemp", autospec=True) as mkstemp, patch.object(
            Path, "read_bytes", autospec=True,
        ) as read_bytes:
            self._deliver(executor, transport)
        mkstemp.assert_not_called()
        read_bytes.assert_not_called()
        transport.download_file.assert_not_called()
        attachment = self._attachments(executor.job)
        sha = hashlib.sha1(self._DATA, usedforsecurity=False).hexdigest()
        self.assertEqual(attachment.store_fname, f"{sha[:2]}/{sha}")
        self.assertEqual(attachment.checksum, sha)
        self.assertEqual(attachment.file_size, len(self._DATA))
        self.assertEqual(attachment.raw, self._DATA)
        self.assertEqual(attachment.mimetype, "application/zip")
        self.assertTrue(attachment.name.endswith("-full.zip"), attachment.name)
        self.assertEqual(self._parts(executor.job), [])
        archive = executor._tmp_archive()
        self.assertIn(f"rm -f {archive}", self.ran)
        self.assertLess(
            self.ran.index(f"stat -c %s -- {archive}"), self.ran.index(f"rm -f {archive}"),
        )
        self.assertIn("Downloading backup to Odoo server…", self.lines)
        self.assertNotIn("✓ Downloaded. Storing as attachment…", self.lines)

    def test_a_cut_or_a_full_disk_leaves_nothing_and_the_archive_stays(self):
        """Nothing attached, no part, the archive still on the server."""
        for fault in (
            ConnectionResetError("cut"),
            OSError(errno.ENOSPC, "No space left on device"),
        ):
            with self.subTest(fault=type(fault).__name__):
                self.ran.clear()
                executor = self._executor()
                transport = self._transport(self._DATA, fault=fault, after=4)
                with self.assertRaises(type(fault)):
                    self._deliver(executor, transport)
                self.assertFalse(self._attachments(executor.job))
                self.assertEqual(self._parts(executor.job), [])
                self.assertFalse(any(c.startswith("rm -f") for c in self.ran))

    def test_a_size_other_than_measured_fails(self):
        executor = self._executor()
        transport = self._transport(self._DATA, size=len(self._DATA) + 5)
        with self.assertRaisesRegex(RuntimeError, "came short"):
            self._deliver(executor, transport)
        self.assertFalse(self._attachments(executor.job))
        self.assertEqual(self._parts(executor.job), [])

    def test_an_archive_that_grew_is_refused_and_stays(self):
        """Read to its end: a byte past the size measured fails it before
        anything is kept, rather than a prefix taken for the archive."""
        executor = self._executor()
        transport = self._transport(self._DATA, size=len(self._DATA) - 5)
        with self.assertRaisesRegex(RuntimeError, "grew while it was fetched"):
            self._deliver(executor, transport)
        self.assertFalse(self._attachments(executor.job))
        self.assertEqual(self._parts(executor.job), [])
        self.assertFalse(any(c.startswith("rm -f") for c in self.ran))

    def _full_disk_part(self, where):
        """Patch the parts so that their file fails with ``ENOSPC`` on *where*.

        The part is the real one, created and held as always; only its
        file's *where* fails.

        :param str where: ``write`` or ``flush``
        :return: the patch
        """
        model = type(self.env["ir.attachment"])
        create = model._ic_part

        @contextlib.contextmanager
        def failing(attachments, job_id, size, reserve=True):
            """The real part, its file failing on *where*."""
            with create(attachments, job_id, size, reserve) as (path, fp):
                part = MagicMock(spec=io.BufferedWriter, wraps=fp)
                getattr(part, where).side_effect = OSError(
                    errno.ENOSPC, "No space left on device",
                )
                yield path, part

        return patch.object(model, "_ic_part", autospec=True, side_effect=failing)

    def test_a_full_disk_on_write_flush_or_link_leaves_nothing(self):
        """Wherever the disk fills, no attachment, no part, the archive
        still on the server."""
        for where in ("write", "flush", "link"):
            with self.subTest(where=where):
                self.ran.clear()
                executor = self._executor()
                transport = self._transport(self._DATA)
                if where == "link":
                    fault = patch.object(
                        os, "link", autospec=True,
                        side_effect=OSError(errno.ENOSPC, "No space left on device"),
                    )
                else:
                    fault = self._full_disk_part(where)
                with fault, self.assertRaises(OSError) as raised:
                    self._deliver(executor, transport)
                self.assertEqual(raised.exception.errno, errno.ENOSPC)
                self.assertFalse(self._attachments(executor.job))
                self.assertEqual(self._parts(executor.job), [])
                self.assertFalse(any(c.startswith("rm -f") for c in self.ran))

    def test_no_room_for_the_part_s_blocks_moves_nothing(self):
        """The part takes its blocks when it is admitted: a disk, or a
        quota, that cannot give them refuses before a byte is read."""
        for code in (errno.ENOSPC, errno.EDQUOT):
            with self.subTest(errno=errno.errorcode[code]):
                executor = self._executor()
                transport = self._transport(self._DATA)
                with patch.object(
                    os, "posix_fallocate", autospec=True,
                    side_effect=OSError(code, os.strerror(code)),
                ), self.assertRaisesRegex(RuntimeError, "could not be delivered"):
                    self._deliver(executor, transport)
                transport.read_chunks.assert_not_called()
                self.assertFalse(self._attachments(executor.job))
                self.assertEqual(self._parts(executor.job), [])

    def test_a_disk_error_taking_the_blocks_fails_and_leaves_nothing(self):
        """``EIO`` is not a filesystem without the call: the fetch fails,
        and no part is left."""
        executor = self._executor()
        transport = self._transport(self._DATA)
        with patch.object(
            os, "posix_fallocate", autospec=True,
            side_effect=OSError(errno.EIO, "Input/output error"),
        ), self.assertRaises(OSError) as raised:
            self._deliver(executor, transport)
        self.assertEqual(raised.exception.errno, errno.EIO)
        transport.read_chunks.assert_not_called()
        self.assertFalse(self._attachments(executor.job))
        self.assertEqual(self._parts(executor.job), [])

    def test_a_filesystem_that_cannot_take_blocks_ahead_still_keeps_it(self):
        """Without the call, or a filesystem that does not offer it, the
        part is written without its blocks taken."""
        for code in (errno.EOPNOTSUPP, errno.ENOSYS, None):
            with self.subTest(errno=code and errno.errorcode[code]):
                executor = self._executor()
                if code is None:
                    # As on a system whose ``os`` has no such function.
                    fault = patch.object(os, "posix_fallocate", None)
                else:
                    fault = patch.object(
                        os, "posix_fallocate", autospec=True,
                        side_effect=OSError(code, os.strerror(code)),
                    )
                with fault:
                    self._deliver(executor, self._transport(self._DATA))
                self.assertEqual(self._attachments(executor.job).raw, self._DATA)

    def test_the_room_is_measured_under_the_admission_lock(self):
        """Two downloads are admitted one after the other: when the fetch
        measures the room, another process cannot take the lock."""
        lock = Path(self.env["ir.attachment"]._ic_parts_dir(), ".admission.lock")
        held = []
        measure = backup_delivery.room_refusal

        def measured(env, size):
            """Note whether the lock is held, then measure."""
            with open(lock, "ab") as other:
                try:
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    held.append(True)
                else:
                    fcntl.flock(other, fcntl.LOCK_UN)
                    held.append(False)
            return measure(env, size)

        with patch.object(
            backup_delivery, "room_refusal", autospec=True, side_effect=measured,
        ):
            self._deliver(self._executor(), self._transport(self._DATA))
        self.assertIs(held[-1], True)

    def test_a_part_an_attempt_before_left_is_removed(self):
        executor = self._executor()
        left = self._left_part(executor.job.id, 10 ** 6)
        self._deliver(executor, self._transport(self._DATA))
        self.assertFalse(left.exists())
        self.assertEqual(self._parts(executor.job), [])

    def test_a_part_of_its_own_does_not_refuse_the_first_measure(self):
        """A part this job left, claiming 1 GiB more than the disk has,
        is removed before the room is first measured: the panel keeps it."""
        executor = self._executor()
        self.free = PANEL_DISK_RESERVE + GIB
        left = self._left_part(executor.job.id, 2 * GIB)
        self._deliver(executor, self._transport(self._DATA))
        self.assertFalse(left.exists())
        self.assertEqual(self._attachments(executor.job).raw, self._DATA)

    def test_a_part_still_held_is_not_removed_by_a_retry(self):
        """An attempt that overlaps another of the same job leaves the
        part the other is writing."""
        attachments = self.env["ir.attachment"]
        with attachments._ic_part(999995, 10) as (path, _fp):
            with attachments._ic_admission():
                self.assertEqual(attachments._ic_drop_parts(999995), 0)
            self.assertTrue(Path(path).exists())
        self.assertFalse(Path(path).exists())

    def _existing(self, content):
        """Put *content* where the archive's file goes; return its path."""
        sha = hashlib.sha1(self._DATA, usedforsecurity=False).hexdigest()
        full = Path(self.env["ir.attachment"]._full_path(f"{sha[:2]}/{sha}"))
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(content)
        self.addCleanup(full.unlink, missing_ok=True)
        return full

    def test_the_same_file_there_already_is_used(self):
        full = self._existing(self._DATA)
        executor = self._executor()
        self._deliver(executor, self._transport(self._DATA))
        attachment = self._attachments(executor.job)
        self.assertEqual(attachment._full_path(attachment.store_fname), str(full))
        self.assertEqual(attachment.raw, self._DATA)

    def test_another_file_there_is_not_written_over(self):
        full = self._existing(b"another file, same name")
        executor = self._executor()
        with self.assertRaisesRegex(UserError, "collides with an existing file"):
            self._deliver(executor, self._transport(self._DATA))
        self.assertEqual(full.read_bytes(), b"another file, same name")
        self.assertFalse(self._attachments(executor.job))
        self.assertEqual(self._parts(executor.job), [])

    def test_a_file_of_the_same_length_differing_at_its_end_is_not_used(self):
        """Compared to the last block, not by size and time."""
        other = self._DATA[:-1] + bytes([self._DATA[-1] ^ 1])
        full = self._existing(other)
        executor = self._executor()
        with patch.object(ir_attachment, "_COMPARE_BLOCK", 4), self.assertRaisesRegex(
            UserError, "collides with an existing file",
        ):
            self._deliver(executor, self._transport(self._DATA))
        self.assertEqual(full.read_bytes(), other)
        self.assertFalse(self._attachments(executor.job))

    def test_a_disk_without_hard_links_writes_nothing_under_the_name(self):
        """Should the link fail once the archive is fetched, nothing is
        written under its file's name: the delivery fails saying why."""
        # Bytes of its own: a file another test published stays on disk.
        data = b"PK\x03\x04" + os.urandom(8)
        executor = self._executor()
        sha = hashlib.sha1(data, usedforsecurity=False).hexdigest()
        full = Path(self.env["ir.attachment"]._full_path(f"{sha[:2]}/{sha}"))
        with patch.object(
            type(self.env["ir.attachment"]), "_ic_links_refusal", autospec=True,
            return_value=None,
        ), patch.object(
            os, "link", autospec=True,
            side_effect=OSError(errno.ENOSYS, "Function not implemented"),
        ), self.assertRaisesRegex(UserError, "makes no hard links"):
            self._deliver(executor, self._transport(data))
        self.assertFalse(full.exists())
        self.assertFalse(self._attachments(executor.job))
        self.assertEqual(self._parts(executor.job), [])
        self.assertFalse(any(c.startswith("rm -f") for c in self.ran))

    def test_the_file_is_on_the_disk_before_the_archive_leaves(self):
        """The file and its directory are synced before the archive is
        removed from its server."""
        executor = self._executor()
        sha = hashlib.sha1(self._DATA, usedforsecurity=False).hexdigest()
        full = self.env["ir.attachment"]._full_path(f"{sha[:2]}/{sha}")
        synced = []
        sync = ir_attachment._sync

        def noted(path, directory=False):
            """Note *path*, and how many commands ran before."""
            synced.append((str(path), len(self.ran)))
            sync(path, directory)

        with patch.object(ir_attachment, "_sync", autospec=True, side_effect=noted):
            self._deliver(executor, self._transport(self._DATA))
        self.assertEqual(
            [path for path, _ran in synced],
            [full, os.path.dirname(full), os.path.dirname(os.path.dirname(full))],
        )
        removal = self.ran.index(f"rm -f {executor._tmp_archive()}")
        self.assertTrue(all(ran <= removal for _path, ran in synced))

    def test_a_directory_that_cannot_be_synced_is_left(self):
        """A filesystem whose directories answer ``EINVAL`` to ``fsync``
        still keeps the backup; a file that cannot be synced fails it."""
        fsync = os.fsync

        def no_directories(fd):
            """``EINVAL`` for a directory, the real ``fsync`` otherwise."""
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(errno.EINVAL, "Invalid argument")
            fsync(fd)

        executor = self._executor()
        with patch.object(os, "fsync", autospec=True, side_effect=no_directories):
            self._deliver(executor, self._transport(self._DATA))
        self.assertEqual(self._attachments(executor.job).raw, self._DATA)
        with patch.object(
            os, "fsync", autospec=True,
            side_effect=OSError(errno.EINVAL, "Invalid argument"),
        ), self.assertRaises(OSError):
            ir_attachment._sync(self._left_part(999993, 1))

    def test_a_lock_that_cannot_be_taken_leaves_the_part(self):
        """On NFS a ``flock`` may fail with ``EBADF``: the part stays,
        and neither the sweep, the hourly cleanup nor a retry fail."""
        job = self._executor().job
        job.state = "failed"
        left = self._left_part(job.id, 10)
        flock = fcntl.flock

        def no_try_lock(fd, operation):
            """``EBADF`` for a lock tried without waiting."""
            if operation & fcntl.LOCK_NB:
                raise OSError(errno.EBADF, "Bad file descriptor")
            return flock(fd, operation)

        attachments = self.env["ir.attachment"]
        with patch.object(
            fcntl, "flock", autospec=True, side_effect=no_try_lock,
        ), patch.object(
            type(attachments), "_gc_file_store", autospec=True,
        ):
            self.assertEqual(attachments._ic_sweep_parts(), 0)
            self.env["cloud.job"].cron_cleanup_backup_attachments()
            with attachments._ic_admission():
                self.assertEqual(attachments._ic_drop_parts(job.id), 0)
        self.assertTrue(left.exists())

    def test_other_attachments_are_written_by_odoo_s_own_writer(self):
        """Without hard links, an attachment of anything else is written
        as Odoo writes it: only a backup's part is published by a link."""
        self.assertNotIn("_file_write", vars(ir_attachment.IrAttachment))
        data = os.urandom(64)
        with patch.object(
            os, "link", autospec=True,
            side_effect=OSError(errno.ENOSYS, "Function not implemented"),
        ):
            attachment = self.env["ir.attachment"].create(
                {"name": "no-links.bin", "raw": data},
            )
        self.assertEqual(attachment.raw, data)

    def test_the_sweep_takes_an_old_part_and_leaves_a_new_one(self):
        """Of a job still running, only the part unwritten for hours."""
        executor = self._executor()
        executor.job.state = "started"
        old = self._left_part(executor.job.id, 10)
        new = self._left_part(executor.job.id, 10)
        past = time.time() - PART_STALE_S - 60
        os.utime(old, (past, past))
        self.assertGreaterEqual(self.env["ir.attachment"]._ic_sweep_parts(), 1)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())

    def test_the_sweep_takes_the_part_of_an_ended_job_at_once(self):
        """Its job done, failed, cancelled or deleted: a fresh part is
        what a worker that died left."""
        for state in ("done", "failed", "cancelled", "deleted"):
            with self.subTest(state=state):
                job = self._executor().job
                left = self._left_part(job.id, 10)
                if state == "deleted":
                    job.unlink()
                else:
                    job.state = state
                self.env["ir.attachment"]._ic_sweep_parts()
                self.assertFalse(left.exists())

    def test_the_sweep_leaves_a_part_someone_holds(self):
        """Even of an ended job, even unwritten for hours."""
        attachments = self.env["ir.attachment"]
        job = self._executor().job
        job.state = "failed"
        with attachments._ic_part(job.id, 10) as (path, _fp):
            past = time.time() - PART_STALE_S - 60
            os.utime(path, (past, past))
            attachments._ic_sweep_parts()
            self.assertTrue(Path(path).exists())

    def test_the_hourly_cleanup_sweeps_the_parts(self):
        old = self._left_part(999996, 10)
        past = time.time() - PART_STALE_S - 60
        os.utime(old, (past, past))
        with patch.object(
            type(self.env["ir.attachment"]), "_gc_file_store", autospec=True,
        ):
            self.env["cloud.job"].cron_cleanup_backup_attachments()
        self.assertFalse(Path(old).exists())

    def test_a_staging_s_copy_records_its_size_and_file(self):
        executor = self._executor(BackupCreateExecutor, {"with_filestore": False})
        asyncio.run(executor._download_backup(self._transport(self._DATA)))
        attachment = self._attachments(executor.job)
        backup = self.env["cloud.instance.backup"].sudo().search(
            [("instance_id", "=", self.staging.id)],
        )
        self.assertEqual(backup.attachment_id, attachment)
        self.assertEqual(backup.size, len(self._DATA))
        self.assertEqual(attachment.raw, self._DATA)
        self.assertIn("✓ Backup ready for download (expires in 2 hours).", self.lines)

    def test_a_staging_s_copy_whose_row_fails_keeps_nothing(self):
        """The row is written with the attachment: when it fails, neither
        is kept, and the archive stays on the server."""
        executor = self._executor(BackupCreateExecutor, {"with_filestore": False})
        with patch.object(
            type(self.env["cloud.instance.backup"]), "create", autospec=True,
            side_effect=UserError("row refused"),
        ), self.assertRaisesRegex(UserError, "row refused"):
            asyncio.run(executor._download_backup(self._transport(self._DATA)))
        self.assertFalse(self._attachments(executor.job))
        self.assertEqual(self._parts(executor.job), [])
        self.assertFalse(any(c.startswith("rm -f") for c in self.ran))

    def test_a_neutralized_copy_says_its_own_line(self):
        executor = self._executor(
            BackupDownloadNeutralizedExecutor,
            {"time": "live", "with_filestore": True},
        )
        asyncio.run(executor._download_zip(self._transport(self._DATA)))
        self.assertEqual(self._attachments(executor.job).raw, self._DATA)
        self.assertIn("Downloading neutralized backup to Odoo server…", self.lines)


class TestWhatCannotBeDeliveredMovesNothing(_DeliveryCase):
    """A backup no way can take fails before a byte is read, and says why
    each way refused it."""

    def _fails(self, size, pattern):
        """Deliver an archive of *size*; assert it fails saying *pattern*."""
        executor = self._executor()
        transport = self._transport(b"PK", size=size)
        with self.assertRaisesRegex(RuntimeError, pattern):
            asyncio.run(executor._download_zip(transport))
        transport.read_chunks.assert_not_called()
        self.assertFalse(any(c.startswith("rm -f") for c in self.ran))
        self.assertFalse(self._attachments(executor.job))
        self.assertEqual(self._parts(executor.job), [])

    def test_the_panel_set_by_hand_and_two_gib(self):
        self.settings.backup_download_delivery = "panel"
        self._fails(
            ATTACHMENT_MAX_BYTES + 1,
            r"the panel cannot keep it \(it is 2 GiB or larger\)\. Nothing was "
            r"downloaded\. Set Backup downloads to Automatic",
        )

    def test_the_server_set_by_hand(self):
        """Without a proxy on the server, or without a domain with a
        certificate, it fails saying so."""
        self.settings.backup_download_delivery = "server"
        self._fails(
            2,
            r"the instance's server cannot serve it \(its server has no "
            r"proxy\)\. Nothing was downloaded\.",
        )
        self.host.traefik_deployed = True
        self.staging.domain_ids.unlink()
        self._fails(
            2,
            r"the instance's server cannot serve it \(the instance has no "
            r"domain with a certificate\)",
        )

    def test_automatic_without_room_gives_both_reasons(self):
        self.free = GIB
        self._fails(
            GIB,
            r"cannot serve it \(its server has no proxy\) and the panel cannot "
            r"keep it \(its disk has",
        )

    def test_on_odoo_sh_the_panel_keeps_what_fits(self):
        """The server cannot serve it: the panel keeps it, saying why."""
        os.environ["ODOO_STAGE"] = "production"
        self.host.traefik_deployed = True
        self.staging.domain_ids.unlink()
        executor = self._executor()
        asyncio.run(executor._download_zip(self._transport(b"PK\x03\x04")))
        self.assertEqual(self._attachments(executor.job).raw, b"PK\x03\x04")
        self.assertIn(
            "The instance's server cannot serve this backup (the instance has "
            "no domain with a certificate): the panel keeps it.",
            self.lines,
        )


class TestAFreshAttemptOnlyForAFetch(_DeliveryCase):
    """``_outcome_needs_room``: only when the closing hooks may fetch the
    archive into the panel."""

    def _needs(self):
        """What the three downloads say, by class."""
        return {
            cls.__name__: self._executor(cls, payload)._outcome_needs_room
            for cls, payload in (
                (BackupDownloadExecutor, {"time": "live", "download_type": "all"}),
                (BackupDownloadNeutralizedExecutor, {"time": "live"}),
                (BackupCreateExecutor, {}),
            )
        }

    def test_automatic_and_the_panel_fetch(self):
        for choice in ("auto", "panel"):
            self.settings.backup_download_delivery = choice
            self.assertEqual(set(self._needs().values()), {True}, choice)

    def test_the_server_and_files_in_the_database_fetch_nothing(self):
        self.settings.backup_download_delivery = "server"
        self.assertEqual(set(self._needs().values()), {False})
        self.settings.backup_download_delivery = "auto"
        self.env["ir.config_parameter"].sudo().set_param("ir_attachment.location", "db")
        self.assertEqual(set(self._needs().values()), {False})

    def test_automatic_on_odoo_sh_fetches_nothing(self):
        """The instance's server serves it there, with its proxy and a
        domain with a certificate: no fresh attempt for a fetch that does
        not come first."""
        os.environ["ODOO_STAGE"] = "production"
        self.host.traefik_deployed = True
        self.staging.domain_ids.unlink()
        self.env["cloud.instance.domain"].create({
            "instance_id": self.staging.id,
            "hostname": "shop.example.com",
            "cert_resolver": "letsencrypt",
        })
        self.assertEqual(set(self._needs().values()), {False})
        self.settings.backup_download_delivery = "panel"
        self.assertEqual(set(self._needs().values()), {True})


class _JobFileCase(CloudSecurityBase):
    """A developer and a stakeholder of a project, a finished download of
    one of its instances, its file and the file its server serves."""

    def setUp(self):
        """A developer, a stakeholder, a finished download and its file."""
        super().setUp()
        self.dev = self._create_user("delivery_dev", "group_cloud_developer")
        self.stakeholder = self._create_user("delivery_sh", "group_cloud_user")
        project = self._create_project(
            "Delivery check", members=[self.dev, self.stakeholder],
        )
        host = self.env["cloud.host"].create({
            "name": "delivery-check", "ip_address": "10.0.0.85",
            "user": "ubuntu", "wildcard_domain": "delivery-check.example.com",
        })
        instance = self._create_instance(project, host_id=host.id)
        self.domain = self.env["cloud.instance.domain"].create({
            "instance_id": instance.id, "hostname": "shop.example.com",
        })
        self.job = self._job(host, instance, "backup_download")
        self.binary = self.env["ir.attachment"].create({
            "name": "delivery-backup.zip", "raw": b"PK",
            "res_model": "cloud.job", "res_id": self.job.id,
        })
        self.generation = "ab" * 16
        self.served = self.env["ir.attachment"].create({
            "name": "delivery-backup-served.zip", "type": "url",
            "url": backup_file_path(self.job.id, self.generation),
            "description": "shop.example.com",
            "res_model": "cloud.job", "res_id": self.job.id,
        })

    def _job(self, host, instance, code, state="done"):
        """A job of type *code* on *instance*."""
        return self.env["cloud.job"].sudo().create({
            "name": code, "host_id": host.id, "instance_id": instance.id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", code)], limit=1,
            ).id,
            "state": state,
        })


class TestTheOneCheck(_JobFileCase):
    """``authorized_backup_file``: every refusal is a 404, an expired file
    the instance's server serves a 410, and nothing is read as the
    superuser (part B §5)."""

    def _as(self, user, **kwargs):
        """Run the check as *user*; return the attachment or the status."""
        try:
            return authorized_backup_file(
                self.env(user=user), kwargs.pop("job_id", self.job.id), **kwargs,
            )
        except BackupFileRefused as refused:
            return refused.status

    def test_a_developer_gets_the_exact_file(self):
        self.assertEqual(self._as(self.dev, attachment_id=self.binary.id), self.binary)
        self.assertEqual(
            self._as(self.dev, generation=self.generation), self.served,
        )
        self.assertFalse(self._as(self.dev, generation=self.generation).env.su)

    def test_below_developer_it_is_404(self):
        self.assertEqual(self._as(self.stakeholder, attachment_id=self.binary.id), 404)

    def test_a_user_who_lost_the_role_gets_404(self):
        self.dev.groups_id = [(3, self.group_developer.id)]
        self.assertEqual(self._as(self.dev, attachment_id=self.binary.id), 404)

    def test_a_job_unfinished_or_of_another_type_is_404(self):
        self.job.state = "started"
        self.assertEqual(self._as(self.dev, attachment_id=self.binary.id), 404)
        self.job.state = "done"
        self.job.job_type_id = self.env["cloud.job.type"].search(
            [("code", "=", "export_instance")], limit=1,
        )
        self.assertEqual(self._as(self.dev, attachment_id=self.binary.id), 404)
        self.assertEqual(
            self._as(
                self.dev, attachment_id=self.binary.id,
                job_types=("export_instance",),
            ),
            self.binary,
        )

    def test_another_job_s_file_or_generation_is_404(self):
        other = self._job(self.job.host_id, self.job.instance_id, "backup_download")
        self.assertEqual(
            self._as(self.dev, job_id=other.id, attachment_id=self.binary.id), 404,
        )
        self.assertEqual(self._as(self.dev, generation="cd" * 16), 404)
        self.assertEqual(
            self._as(self.dev, job_id=other.id, generation=self.generation), 404,
        )

    def test_a_binary_file_has_no_generation(self):
        self.served.unlink()
        self.binary.sudo().url = backup_file_path(self.job.id, self.generation)
        self.assertEqual(self._as(self.dev, generation=self.generation), 404)

    def test_an_address_that_is_not_a_delivery_is_404(self):
        """An attachment of type ``url`` that is not the route of one of
        the job's deliveries, or whose domain the instance no longer has,
        is refused by its id too (10-dec-2026)."""
        for url in (
            "https://elsewhere.example.com/backup.zip",
            backup_file_path(self.job.id + 1, self.generation),
        ):
            with self.subTest(url=url):
                other = self.env["ir.attachment"].sudo().create({
                    "name": "other.zip", "type": "url", "url": url,
                    "description": "shop.example.com",
                    "res_model": "cloud.job", "res_id": self.job.id,
                })
                self.assertEqual(self._as(self.dev, attachment_id=other.id), 404)
        self.assertEqual(self._as(self.dev, attachment_id=self.served.id), self.served)
        self.served.sudo().description = "elsewhere.example.com"
        self.assertEqual(self._as(self.dev, attachment_id=self.served.id), 404)
        self.assertEqual(self._as(self.dev, generation=self.generation), 404)
        self.served.sudo().description = "shop.example.com"
        self.domain.unlink()
        self.assertEqual(self._as(self.dev, generation=self.generation), 404)

    def test_the_superuser_or_no_file_named_is_404(self):
        with self.assertRaises(BackupFileRefused):
            authorized_backup_file(self.env, self.job.id, attachment_id=self.binary.id)
        self.assertEqual(self._as(self.dev), 404)

    def test_a_served_file_past_two_hours_is_410(self):
        self.env.cr.execute(
            "UPDATE ir_attachment SET create_date = %s WHERE id = %s",
            (fields.Datetime.now() - timedelta(hours=2, minutes=1), self.served.id),
        )
        self.served.invalidate_recordset(["create_date"])
        self.assertEqual(self._as(self.dev, generation=self.generation), 410)
        # The panel's own file expires by the hourly cleanup, as before.
        self.env.cr.execute(
            "UPDATE ir_attachment SET create_date = %s WHERE id = %s",
            (fields.Datetime.now() - timedelta(hours=3), self.binary.id),
        )
        self.binary.invalidate_recordset(["create_date"])
        self.assertEqual(self._as(self.dev, attachment_id=self.binary.id), self.binary)


class TestAJobFileIsReadOnlyWhenItsJobIsDone(_JobFileCase):
    """``ir.attachment._check_access``: the file of a backup or an export
    is not read through the ORM while its job is not done, by RPC, by
    Mail's zip of attachments, nor by a copy; the lists offer it only
    then (10-dec-2026)."""

    def _failed(self):
        """Fail the job; return the developer's view of its file."""
        self.job.state = "failed"
        return self.binary.with_user(self.dev)

    def test_a_done_job_s_file_is_read(self):
        self.assertEqual(self.binary.with_user(self.dev).raw, b"PK")

    def test_rpc_does_not_read_a_failed_job_s_file(self):
        mine = self._failed()
        with self.assertRaises(AccessError):
            mine.read(["name", "datas"])
        self.assertEqual(self.binary.sudo().raw, b"PK")

    def test_mail_s_zip_does_not_stream_it(self):
        """What ``/mail/attachment/zip`` runs for each file, as the user
        who asks (``mail.controllers.attachment._make_zip``)."""
        mine = self._failed()
        with self.assertRaises(AccessError):
            self.env["ir.binary"].with_user(self.dev)._get_stream_from(mine, "raw")

    def test_a_copy_does_not_take_its_bytes(self):
        mine = self._failed()
        with self.assertRaises(AccessError):
            mine.copy({"res_model": False, "res_id": False})

    def test_a_job_that_hands_out_no_file_keeps_odoo_s_rules(self):
        other = self._job(self.job.host_id, self.job.instance_id, "rebuild_instance")
        other.state = "failed"
        log = self.env["ir.attachment"].create({
            "name": "rebuild.log", "raw": b"LOG",
            "res_model": "cloud.job", "res_id": other.id,
        })
        self.assertEqual(log.with_user(self.dev).raw, b"LOG")

    def test_the_jobs_list_offers_it_only_once_done(self):
        """Without failing on the file it may not read."""
        # The list offers the job's newest file: the panel's own here.
        self.served.unlink()
        job = self.job.with_user(self.dev)
        url = f"/web/content/{self.binary.id}?download=true"
        self.assertEqual(job._format()[0]["download_url"], url)
        for state in ("failed", "started"):
            self.job.state = state
            self.assertIsNone(job._format()[0]["download_url"], state)

    def test_the_backups_list_offers_it_only_once_done(self):
        row = self.env["cloud.instance.backup"].create({
            "instance_id": self.job.instance_id.id, "kind": "archive",
            "backup_type": "Full", "backup_time": fields.Datetime.now(),
            "attachment_id": self.binary.id,
        })
        self.assertEqual(row._offered_attachment(), self.binary)
        self.job.state = "failed"
        self.assertFalse(row._offered_attachment())

    def test_the_job_stores_its_file_while_it_runs(self):
        """The job, as its creator, stores the file before it is done;
        its file is read once it is."""
        self.job.state = "started"
        attachments = self.env["ir.attachment"].with_user(self.dev)
        data = os.urandom(16)
        sha = hashlib.sha1(data, usedforsecurity=False).hexdigest()
        with attachments._ic_part(self.job.id, len(data)) as (part, fp):
            fp.write(data)
            fp.flush()
            stored = attachments._ic_create_from_file(part, sha, len(data), {
                "name": "running.zip", "res_model": "cloud.job",
                "res_id": self.job.id,
            })
        with self.assertRaises(AccessError):
            stored.read(["datas"])
        self.job.state = "done"
        self.assertEqual(stored.raw, data)


class TestTheCollectorWaitsForThePublish(BaseCase):
    """The filestore's garbage collector against a file published from a
    part, with two real connections (part B §3): while the transaction
    that publishes is open the collector does not remove the file; once it
    is rolled back, it does; once the attachment is deleted, too."""

    def setUp(self):
        """Two cursors of their own on the test database."""
        super().setUp()
        self.registry = Registry(get_db_name())

    def _env(self):
        """A superuser environment on a cursor of its own; closed after."""
        cr = self.registry.cursor()
        self.addCleanup(cr.close)
        return api.Environment(cr, SUPERUSER_ID, {})

    def _publish(self, env):
        """Publish a part of fresh bytes in *env*; return the attachment."""
        data = os.urandom(32)
        attachments = env["ir.attachment"]
        sha = hashlib.sha1(data, usedforsecurity=False).hexdigest()
        with attachments._ic_part(0, len(data)) as (part, fp):
            fp.write(data)
            fp.flush()
            return attachments._ic_create_from_file(
                part, sha, len(data), {"name": "collector-probe.zip"},
            )

    def test_the_collector_waits_then_collects(self):
        publisher, collector = self._env(), self._env()
        attachment = self._publish(publisher)
        full = Path(attachment._full_path(attachment.store_fname))
        self.assertTrue(full.exists())
        # It waits for the publishing transaction, gives up, keeps the file.
        self.assertIs(collector["ir.attachment"]._gc_file_store(), False)
        self.assertTrue(full.exists())
        publisher.cr.rollback()
        collector["ir.attachment"]._gc_file_store()
        self.assertFalse(full.exists())

        attachment = self._publish(publisher)
        full = Path(attachment._full_path(attachment.store_fname))
        publisher.cr.commit()
        collector["ir.attachment"]._gc_file_store()
        self.assertTrue(full.exists())
        attachment.unlink()
        publisher.cr.commit()
        collector["ir.attachment"]._gc_file_store()
        self.assertFalse(full.exists())


@tagged("post_install", "-at_install")
class TestAJobFileByItsAddress(HttpCase):
    """``/web/content`` hands out a job's backup only through the panel's
    check (``ir_binary.py``): the role now, and a finished job."""

    def setUp(self):
        """A developer of the project, a finished download and its file."""
        super().setUp()
        self.dev = new_test_user(
            self.env, login="delivery-web-dev", password="delivery-web-dev-pw",
            groups="base.group_user,incubacloud.group_cloud_developer",
        )
        host = self.env["cloud.host"].create({
            "name": "delivery-web", "ip_address": "10.0.0.86",
            "user": "ubuntu", "wildcard_domain": "delivery-web.example.com",
        })
        project = self.env["cloud.project"].create({
            "name": "Delivery web", "member_ids": [(4, self.dev.id)],
        })
        self.instance = self.env["cloud.instance"].create({
            "name": "delivery-web-staging", "project_id": project.id,
            "environment": "staging", "host_id": host.id, "state": "deployed",
        })
        self.job = self._job("backup_download")
        self.file = self._file(self.job, b"PK-WEB")
        self.authenticate("delivery-web-dev", "delivery-web-dev-pw")

    def _job(self, code):
        """A finished job of type *code* on the staging."""
        return self.env["cloud.job"].sudo().create({
            "name": code, "host_id": self.instance.host_id.id,
            "instance_id": self.instance.id, "state": "done",
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", code)], limit=1,
            ).id,
        })

    def _file(self, job, content):
        """An attachment of *job* holding *content*."""
        return self.env["ir.attachment"].sudo().create({
            "name": "delivery-web.zip", "raw": content,
            "res_model": "cloud.job", "res_id": job.id,
        })

    def _get(self, attachment):
        """GET the file's address on the developer's session."""
        return self.url_open(f"/web/content/{attachment.id}?download=true")

    def test_a_finished_download_s_file_is_served(self):
        response = self._get(self.file)
        self.assertEqual((response.status_code, response.content), (200, b"PK-WEB"))

    def test_a_job_no_longer_finished_serves_nothing(self):
        self.job.state = "failed"
        self.env.flush_all()
        self.assertEqual(self._get(self.file).status_code, 404)

    def test_a_user_who_lost_the_role_gets_nothing(self):
        self.dev.groups_id = [(3, self.env.ref("incubacloud.group_cloud_developer").id)]
        self.env.flush_all()
        self.assertEqual(self._get(self.file).status_code, 404)

    def test_the_superuser_s_find_is_not_checked(self):
        self.job.state = "failed"
        self.assertEqual(
            self.env["ir.binary"]._find_record(res_id=self.file.id), self.file,
        )
        # Odoo 18's _find_record lets an internal user's attachment through
        # (``validate_access``): the panel's check refuses it.
        with self.assertRaises(MissingError):
            self.env["ir.binary"].with_user(self.dev)._find_record(res_id=self.file.id)

    def test_another_job_s_file_is_served_as_before(self):
        """A job that hands out no backup keeps Odoo's rules alone."""
        other = self._job("rebuild_instance")
        other.state = "failed"
        attachment = self._file(other, b"NOT-A-BACKUP")
        self.assertEqual(self._get(attachment).content, b"NOT-A-BACKUP")


class _WorkerDied(BaseException):
    """The worker's process ends here: nothing after it runs."""


class _ServerCase(_DeliveryCase):
    """The staging with a domain of its own and a proxy on its server;
    the setting on the instance's server. ``handover`` and ``serve`` exit
    as :attr:`exits` says, print what :attr:`said` says, and the worker
    dies in those of :attr:`dies`."""

    def setUp(self):
        """A domain, the proxy, the setting, and what each script answers.

        The staging's own name under the server's wildcard goes: the tests
        name the domain it is served under.
        """
        super().setUp()
        self.host.traefik_deployed = True
        self.staging.domain_ids.unlink()
        self.env["cloud.instance.domain"].create({
            "instance_id": self.staging.id,
            "hostname": "shop.example.com",
            "cert_resolver": "letsencrypt",
        })
        self.settings.backup_download_delivery = "server"
        self.exits = {}
        self.said = {}
        self.dies = set()
        self.timeouts = {}

    def _transport(self, data, size=None, fault=None, after=None):
        """The archive's transport; ``backup_download.sh`` exits as told.

        :rtype: MagicMock
        """
        transport = super()._transport(data, size, fault, after)
        measured = len(data) if size is None else size

        async def run(command, *_args, **kwargs):
            """Answer ``stat``, and each operation of the script."""
            self.ran.append(command)
            if command.startswith("stat -c %s "):
                return CommandResult(f"{measured}\n", 0)
            for op in ("handover", "serve", "unserve"):
                if f"backup_download.sh {op} " in command:
                    self.timeouts[op] = kwargs.get("timeout")
                    if op in self.dies:
                        raise _WorkerDied()
                    return CommandResult(self.said.get(op, ""), self.exits.get(op, 0))
            return CommandResult("", 0)

        transport.run.side_effect = run
        return transport

    def _executor(self, cls=BackupDownloadExecutor, payload=None, job=None):
        """An executor whose uploads are recorded, not sent.

        :rtype: AbstractExecutor
        """
        executor = super()._executor(cls, payload, job)
        self.uploaded = {}
        self.private = {}

        async def upload_files(_transport, files):
            """Keep what would go to the job's directory."""
            self.uploaded.update(files)

        async def upload_private_files(_transport, files):
            """Keep what would go to the job's directory owner-only."""
            self.private.update(files)

        for name, side_effect in (
            ("_upload_scripts", None), ("_upload_files", upload_files),
            ("_upload_private_files", upload_private_files),
        ):
            patcher = patch.object(
                executor, name, autospec=True, side_effect=side_effect,
            )
            patcher.start()
            self.addCleanup(patcher.stop)
        return executor

    def _op(self, op):
        """The commands that ran ``backup_download.sh <op>``."""
        return [c for c in self.ran if f"backup_download.sh {op} " in c]

    def _served(self, job):
        """The attachment of type ``url`` of *job*, and its generation."""
        attachment = self._attachments(job).filtered(lambda a: a.type == "url")
        return attachment, (attachment.url or "").rsplit("/", 1)[-1]


class TestTheServerServesIt(_ServerCase):
    """Mode ``server``: the archive is handed over and served on the
    instance's server; the panel reads none of it (part B §4 and §6)."""

    def test_the_backup_is_handed_over_and_served_there(self):
        executor = self._executor()
        transport = self._transport(b"PK\x03\x04")
        asyncio.run(executor._download_zip(transport))
        transport.read_chunks.assert_not_called()
        attachment, generation = self._served(executor.job)
        self.assertEqual(len(attachment), 1)
        self.assertEqual(len(self._attachments(executor.job)), 1)
        self.assertRegex(generation, r"^[0-9a-f]{32}$")
        self.assertEqual(attachment.url, backup_file_path(executor.job.id, generation))
        self.assertEqual(attachment.description, "shop.example.com")
        directory = handoff_dir(self.env, executor.job.id, generation)
        self.assertNotEqual(directory, handoff_dir(self.env, executor.job.id))
        (handover,) = self._op("handover")
        self.assertIn(f"{executor._tmp_archive()} {directory}", handover)
        (serve,) = self._op("serve")
        token = download_token(self.env, executor.job.id, generation)
        address = f"{_JOB_DIR}/download-{generation[:16]}.path"
        self.assertIn(
            f"serve {directory} {download_container(generation)} "
            f"{DOWNLOAD_SERVER_IMAGE} {address} 7320 21600 ",
            serve,
        )
        self.assertLess(self.ran.index(handover), self.ran.index(serve))
        self.assertEqual(
            self.private[address],
            f"/.incubacloud/dl/{generation[:16]}/{token}/archive.zip\n",
        )
        labels = self.private[f"{_JOB_DIR}/download-{generation[:16]}.labels"]
        self.assertIn(f"PathPrefix(`/.incubacloud/dl/{generation[:16]}/`)", labels)
        self.assertEqual(self._op("unserve"), [])
        self.assertFalse(any(c.startswith("rm -f") for c in self.ran))
        self.assertEqual(self._parts(executor.job), [])
        self.assertFalse(executor._outcome_needs_room)
        executor.job.state = "done"
        self.assertEqual(
            executor.job._format()[0]["download_url"], attachment.url,
        )
        self.assertNotIn(token, str(executor.job._format()))

    def test_the_last_line_says_the_server_sends_it(self):
        executor = self._executor()
        asyncio.run(executor._download_zip(self._transport(b"PK", size=3 * GIB)))
        asyncio.run(executor.on_success({}))
        self.assertEqual(
            self.lines[-1],
            "✓ Backup ready for download (3.0 GiB, expires in 2 hours). The "
            "instance's server sends it straight to your browser.",
        )

    def test_a_neutralized_copy_says_its_own_line(self):
        executor = self._executor(BackupDownloadNeutralizedExecutor, {"time": "live"})
        asyncio.run(executor._download_zip(self._transport(b"PK", size=1024 ** 2)))
        self.assertTrue(self._served(executor.job)[0])
        asyncio.run(executor.on_success({}))
        self.assertEqual(
            self.lines[-1],
            "✓ Neutralized backup ready for download (1.0 MiB, expires in 2 "
            "hours). The instance's server sends it straight to your browser.",
        )

    def test_a_staging_s_copy_records_its_size_and_file(self):
        executor = self._executor(BackupCreateExecutor, {})
        asyncio.run(executor._download_backup(self._transport(b"PK", size=3 * GIB)))
        attachment, _generation = self._served(executor.job)
        row = self.env["cloud.instance.backup"].search([
            ("instance_id", "=", self.staging.id),
        ])
        self.assertEqual((row.attachment_id, row.size), (attachment, 3 * GIB))

    def test_two_deliveries_of_a_job_share_nothing(self):
        """Two attempts that each deliver, the second not resuming the
        first's closing hooks."""
        executor = self._executor()
        asyncio.run(executor._download_zip(self._transport(b"PK")))
        executor = self._executor(job=executor.job)
        asyncio.run(executor._download_zip(self._transport(b"PK")))
        served = self._attachments(executor.job)
        generations = {a.url.rsplit("/", 1)[-1] for a in served}
        self.assertEqual(len(generations), 2)
        first, second = generations
        job_id = executor.job.id
        for named in (
            lambda g: handoff_dir(self.env, job_id, g),
            download_container,
            lambda g: download_token(self.env, job_id, g),
        ):
            self.assertNotEqual(named(first), named(second))

    def test_a_file_server_that_does_not_start_leaves_the_server_as_it_was(self):
        """``unserve`` puts the archive back; set by hand, the job fails
        saying why, with nothing kept."""
        self.exits["serve"] = 27
        executor = self._executor()
        transport = self._transport(b"PK")
        with self.assertRaisesRegex(
            RuntimeError,
            r"the instance's server cannot serve it \(the file server did not "
            r"start\)",
        ):
            asyncio.run(executor._download_zip(transport))
        (unserve,) = self._op("unserve")
        (serve,) = self._op("serve")
        directory = serve.split(" serve ", 1)[1].split(" ", 1)[0]
        self.assertTrue(unserve.endswith(f" {directory} {executor._tmp_archive()}"))
        self.assertFalse(self._attachments(executor.job))
        transport.read_chunks.assert_not_called()

    def test_automatic_falls_back_to_the_panel_when_it_does_not_start(self):
        """On Odoo.sh the server comes first; when its file server fails
        the panel keeps the backup, the archive put back first."""
        os.environ["ODOO_STAGE"] = "production"
        self.settings.backup_download_delivery = "auto"
        self.exits["serve"] = 27
        executor = self._executor()
        asyncio.run(executor._download_zip(self._transport(b"PK\x03\x04")))
        self.assertEqual(self._attachments(executor.job).raw, b"PK\x03\x04")
        self.assertIn(
            "The instance's server cannot serve this backup (the file server "
            "did not start): the panel keeps it.",
            self.lines,
        )
        self.assertLess(
            self.ran.index(self._op("unserve")[0]),
            next(i for i, c in enumerate(self.ran) if c.startswith("rm -f")),
        )

    def test_a_failure_after_the_handover_stops_serving(self):
        """The attachment cannot be written: the file server stops and the
        job fails with the first error, not the cleanup's."""
        executor = self._executor()
        with patch.object(
            type(executor), "_delivery_rows", autospec=True,
            side_effect=RuntimeError("the row failed"),
        ), self.assertRaisesRegex(RuntimeError, "the row failed"):
            asyncio.run(executor._download_zip(self._transport(b"PK")))
        self.assertEqual(len(self._op("unserve")), 1)

    def test_a_handover_that_fails_serves_nothing(self):
        self.exits["handover"] = 1
        executor = self._executor()
        with self.assertRaisesRegex(RuntimeError, "the archive could not be handed over"):
            asyncio.run(executor._download_zip(self._transport(b"PK")))
        self.assertEqual((self._op("serve"), self._op("unserve")), ([], []))

    def test_only_a_domain_with_a_certificate_serves_it(self):
        """A redirect, or a domain without TLS, is not one."""
        domain = self.staging.domain_ids
        domain.cert_resolver = "none"
        self.env["cloud.instance.domain"].create({
            "instance_id": self.staging.id, "hostname": "old.example.com",
            "redirect_to": "shop.example.com", "sequence": 1,
        })
        executor = self._executor()
        with self.assertRaisesRegex(
            RuntimeError, r"the instance has no domain with a certificate",
        ):
            asyncio.run(executor._download_zip(self._transport(b"PK")))
        self.assertEqual(self._op("handover"), [])
        domain.cert_resolver = "custom"
        asyncio.run(executor._download_zip(self._transport(b"PK")))
        attachment, generation = self._served(executor.job)
        self.assertEqual(attachment.description, "shop.example.com")
        labels = download_labels(
            executor.job.id, generation, "shop.example.com", True, "b.zip",
        )
        self.assertNotIn(
            f"traefik.http.routers.{download_container(generation)}.tls.certresolver",
            labels,
        )


    def test_the_address_and_the_labels_go_up_owner_only(self):
        """The address holds the credential: the job's directory keeps it
        0600, and the labels with it."""
        executor = self._executor()
        asyncio.run(executor._download_zip(self._transport(b"PK")))
        _attachment, generation = self._served(executor.job)
        self.assertEqual(self.uploaded, {})
        self.assertEqual(
            sorted(self.private),
            [
                f"{_JOB_DIR}/download-{generation[:16]}.labels",
                f"{_JOB_DIR}/download-{generation[:16]}.path",
            ],
        )

    def test_the_credential_is_in_no_command_nor_label(self):
        """``ps`` shows the commands, ``docker inspect`` the labels: only
        the file of the address holds the credential (10-dec-2026)."""
        executor = self._executor()
        asyncio.run(executor._download_zip(self._transport(b"PK")))
        _attachment, generation = self._served(executor.job)
        token = download_token(self.env, executor.job.id, generation)
        self.assertFalse([c for c in self.ran if token in c])
        holding = [path for path, text in self.private.items() if token in text]
        self.assertEqual(holding, [f"{_JOB_DIR}/download-{generation[:16]}.path"])

    def test_nginx_serves_two_minutes_past_the_two_hours(self):
        """The route says 410 before nginx takes no new request."""
        executor = self._executor()
        asyncio.run(executor._download_zip(self._transport(b"PK")))
        (serve,) = self._op("serve")
        self.assertIn(f" {int(DOWNLOAD_TTL.total_seconds()) + 120} 21600 ", serve)

    def test_a_handover_or_a_server_that_fails_says_why(self):
        """The script's last line reaches the job log, the handoff's
        directory masked, and the handover has a reason of its own."""
        self.settings.backup_download_delivery = "auto"
        os.environ["ODOO_STAGE"] = "production"
        self.exits["handover"] = 1
        self.said["handover"] = (
            "[incubacloud] ERROR: could not move the archive into the "
            "handoff's directory\n"
        )
        executor = self._executor()
        asyncio.run(executor._download_zip(self._transport(b"PK")))
        self.assertIn(
            "[incubacloud] ERROR: could not move the archive into the "
            "handoff's directory",
            self.lines,
        )
        self.assertIn(
            "The instance's server cannot serve this backup (the archive "
            "could not be handed over): the panel keeps it.",
            self.lines,
        )
        self.assertTrue(self._op("handover")[0].endswith(" 2>&1"))
        del self.exits["handover"], self.said["handover"]
        self.exits["serve"] = 27
        directory = "/tmp/.incubacloud-handoff-0123456789abcdef"
        self.said["serve"] = f"[incubacloud] ERROR: the file server did not start: {directory}\n"
        executor = self._executor()
        with patch.object(
            backup_delivery, "handoff_dir", autospec=True, return_value=directory,
        ):
            asyncio.run(executor._download_zip(self._transport(b"PK")))
        self.assertIn(
            "[incubacloud] ERROR: the file server did not start: <directory>",
            self.lines,
        )
        self.assertFalse(any(directory in line for line in self.lines))
        self.assertTrue(self._op("serve")[-1].endswith(" 2>&1"))

    def test_the_file_server_has_two_minutes_to_start(self):
        """Within an attempt's time on Odoo.sh (360 s)."""
        executor = self._executor()
        asyncio.run(executor._download_zip(self._transport(b"PK")))
        self.assertEqual(self.timeouts["serve"], 120)

    def test_a_file_server_that_takes_too_long_refuses_the_way(self):
        """Past its two minutes, the way is refused like a file server
        that does not start: it is stopped and the archive put back, and
        Automatic leaves the backup to the panel."""
        self.dies = set()
        executor = self._executor()
        transport = self._transport(b"PK\x03\x04")
        answer = transport.run.side_effect

        async def slow_serve(command, *args, **kwargs):
            """``serve`` outlasts its timeout; the rest answers as always."""
            if "backup_download.sh serve " in command:
                self.ran.append(command)
                raise asyncio.TimeoutError()
            return await answer(command, *args, **kwargs)

        transport.run.side_effect = slow_serve
        with self.assertRaisesRegex(
            RuntimeError,
            r"the instance's server cannot serve it \(the file server did not "
            r"start\)",
        ):
            asyncio.run(executor._download_zip(transport))
        (unserve,) = self._op("unserve")
        self.assertTrue(unserve.endswith(f" {executor._tmp_archive()}"))
        self.assertFalse(self._attachments(executor.job))
        os.environ["ODOO_STAGE"] = "production"
        self.settings.backup_download_delivery = "auto"
        executor = self._executor()
        transport = self._transport(b"PK\x03\x04")
        answer = transport.run.side_effect
        transport.run.side_effect = slow_serve
        asyncio.run(executor._download_zip(transport))
        self.assertEqual(self._attachments(executor.job).raw, b"PK\x03\x04")

    def test_a_worker_that_died_while_serving_leaves_the_next_attempt_a_way(self):
        """The generation is in the checkpoint before the handover; the
        attempt that resumes the closing hooks stops that file server and
        puts the archive back before it measures it, then serves it anew."""
        first = self._executor()
        first._checkpoint = True
        first._checkpoint_data = {
            "plan": [], "results": {}, "job_dir": _JOB_DIR, "private_uploads": [],
            "carried": first._carried_state(),
        }
        row = self.env["cloud.job.checkpoint"].sudo().create({
            "job_id": first.job.id, "host_id": self.host.id,
            "next_index": 0, "data": json.dumps(first._checkpoint_data),
        })
        self.dies = {"serve", "unserve"}
        # Not ``assertRaises``: Odoo's rolls its savepoint back, and the
        # durable writes of the tests ride on the test's transaction.
        died = False
        try:
            asyncio.run(first._download_zip(self._transport(b"PK")))
        except _WorkerDied:
            died = True
        self.assertTrue(died)
        (serve,) = self._op("serve")
        directory = serve.split(" serve ", 1)[1].split(" ", 1)[0]
        self.assertFalse(self._attachments(first.job))
        self.dies = set()
        self.ran.clear()
        row.invalidate_recordset()
        self.assertEqual(
            row._data()["carried"].get("_serving_generation"),
            first._serving_generation,
        )
        second = self._executor(job=first.job)
        second._adopt_checkpoint(row)
        self.assertEqual(second._serving_generation, first._serving_generation)
        asyncio.run(second._download_zip(self._transport(b"PK")))
        (unserve,) = self._op("unserve")
        self.assertIn(f" {directory} {second._tmp_archive()}", unserve)
        stat = next(i for i, c in enumerate(self.ran) if c.startswith("stat -c %s "))
        self.assertLess(self.ran.index(unserve), stat)
        attachment, generation = self._served(second.job)
        self.assertEqual(len(attachment), 1)
        self.assertNotEqual(handoff_dir(self.env, first.job.id, generation), directory)

    def test_an_earlier_delivery_that_cannot_be_undone_fails_the_job(self):
        """``unserve`` refuses on resuming (something already where the
        archive goes back): the job fails with its last line, before the
        archive is measured, handed over or served again."""
        first = self._executor()
        first._checkpoint = True
        first._checkpoint_data = {
            "plan": [], "results": {}, "job_dir": _JOB_DIR, "private_uploads": [],
            "carried": first._carried_state(),
        }
        row = self.env["cloud.job.checkpoint"].sudo().create({
            "job_id": first.job.id, "host_id": self.host.id,
            "next_index": 0, "data": json.dumps(first._checkpoint_data),
        })
        self.dies = {"serve", "unserve"}
        died = False
        try:
            asyncio.run(first._download_zip(self._transport(b"PK")))
        except _WorkerDied:
            died = True
        self.assertTrue(died)
        self.dies = set()
        self.ran.clear()
        row.invalidate_recordset()
        second = self._executor(job=first.job)
        second._adopt_checkpoint(row)
        self.exits["unserve"] = 1
        self.said["unserve"] = (
            "[incubacloud] ERROR: something is where the archive goes back: "
            "nothing removed\n"
        )
        # Not ``assertRaises``: Odoo's rolls its savepoint back, and the
        # durable writes of the tests ride on the test's transaction.
        failed = None
        try:
            asyncio.run(second._download_zip(self._transport(b"PK")))
        except RuntimeError as exc:
            failed = str(exc)
        self.assertEqual(
            failed,
            "The delivery an earlier attempt left on the host could not be "
            "undone: not downloaded.",
        )
        self.assertEqual(len(self._op("unserve")), 1)
        self.assertIn(
            "[incubacloud] ERROR: something is where the archive goes back: "
            "nothing removed",
            self.lines,
        )
        self.assertFalse(any(c.startswith("stat -c %s ") for c in self.ran))
        self.assertEqual(self._op("handover"), [])
        self.assertEqual(self._op("serve"), [])
        self.assertFalse(self._attachments(second.job))

    def test_a_worker_that_died_once_it_was_served_leaves_it_served(self):
        """The attachment was committed before the worker died: the
        attempt that resumes the closing hooks adopts that delivery, with
        its size, and stops nothing."""
        first = self._executor()
        first._checkpoint = True
        first._checkpoint_data = {
            "plan": [], "results": {}, "job_dir": _JOB_DIR, "private_uploads": [],
            "carried": first._carried_state(),
        }
        row = self.env["cloud.job.checkpoint"].sudo().create({
            "job_id": first.job.id, "host_id": self.host.id,
            "next_index": 0, "data": json.dumps(first._checkpoint_data),
        })
        asyncio.run(first._download_zip(self._transport(b"PK", size=3 * GIB)))
        attachment, _generation = self._served(first.job)
        self.ran.clear()
        row.invalidate_recordset()
        second = self._executor(job=first.job)
        second._adopt_checkpoint(row)
        asyncio.run(second._download_zip(self._transport(b"PK", size=5)))
        self.assertEqual(self._op("unserve"), [])
        self.assertEqual(self._op("handover"), [])
        self.assertEqual(self._op("serve"), [])
        self.assertFalse(any(c.startswith("stat -c %s ") for c in self.ran))
        self.assertEqual(self._served(second.job)[0], attachment)
        asyncio.run(second.on_success({}))
        self.assertEqual(
            self.lines[-1],
            "✓ Backup ready for download (3.0 GiB, expires in 2 hours). The "
            "instance's server sends it straight to your browser.",
        )

    def test_on_odoo_sh_a_server_that_cannot_serve_leaves_the_panel_room(self):
        """Automatic on Odoo.sh: without a domain with a certificate the
        panel keeps the backup, so a long attempt leaves it to a fresh one."""
        os.environ["ODOO_STAGE"] = "production"
        self.settings.backup_download_delivery = "auto"
        executor = self._executor()
        self.assertFalse(executor._outcome_needs_room)
        self.staging.domain_ids.cert_resolver = "none"
        self.assertTrue(executor._outcome_needs_room)
        self.staging.domain_ids.cert_resolver = "letsencrypt"
        self.host.traefik_deployed = False
        self.assertTrue(executor._outcome_needs_room)


@tagged("post_install", "-at_install")
class TestAStagingsCopyIsRecordedForWhoAsked(_ServerCase):
    """The job runs with a Developer's rights, which do not reach the
    backup's row: the product writes it, and it still names who asked.

    ``post_install``: a user made ``at_install`` on the master trips over a
    column of ``account``, which loads later."""

    def _copy(self, delivery):
        """Deliver by *delivery* the copy a Developer asked for.

        :param str delivery: the setting Backup downloads
        :return: the copy's attachment
        """
        self.settings.backup_download_delivery = delivery
        dev = new_test_user(
            self.env, login="delivery_copy_dev",
            groups="base.group_user,incubacloud.group_cloud_developer",
        )
        self.staging.project_id.member_ids = [(4, dev.id)]
        job = self._executor(BackupCreateExecutor, {}).job.with_user(dev)
        self.assertFalse(job.env.su)
        self.assertFalse(job.env["cloud.instance.backup"].has_access("create"))
        executor = self._executor(BackupCreateExecutor, job=job)
        asyncio.run(executor._download_backup(self._transport(b"PK\x03\x04")))
        row = self.env["cloud.instance.backup"].search([
            ("instance_id", "=", self.staging.id),
        ])
        attachment = self._attachments(job)
        self.assertEqual(len(attachment), 1)
        self.assertEqual(
            (row.create_uid, attachment.create_uid, row.attachment_id, row.size),
            (dev, dev, attachment, 4),
        )
        return attachment

    def test_kept_by_the_panel(self):
        self.assertEqual(self._copy("panel").type, "binary")

    def test_served_by_the_server(self):
        self.assertEqual(self._copy("server").type, "url")

    def test_no_role_records_changes_or_deletes_a_copy_directly(self):
        """Developer and Administrator read the copies, no more."""
        for group in ("developer", "manager"):
            user = new_test_user(
                self.env, login=f"delivery_copy_{group}",
                groups=f"base.group_user,incubacloud.group_cloud_{group}",
            )
            model = self.env["cloud.instance.backup"].with_user(user)
            self.assertTrue(model.has_access("read"), group)
            for operation in ("write", "create", "unlink"):
                self.assertFalse(model.has_access(operation), (group, operation))


class TestTheServedLabels(_ServerCase):
    """``download_labels`` and ``download_token`` (part B §4 and §5)."""

    def test_the_router_the_headers_and_the_service(self):
        generation = "ab" * 16
        name = download_container(generation)
        labels = download_labels(
            7, generation, "shop.example.com", "letsencrypt", 'a"b;c\nd.zip',
        )
        router = f"traefik.http.routers.{name}"
        self.assertEqual(
            labels[f"{router}.rule"],
            "Host(`shop.example.com`) && PathPrefix(`/.incubacloud/dl/"
            + "ab" * 8 + "/`) && (Method(`GET`) || Method(`HEAD`))",
        )
        token = download_token(self.env, 7, generation)
        self.assertFalse(any(token in k or token in v for k, v in labels.items()))
        self.assertLess(1000, int(labels[f"{router}.priority"]))
        self.assertLess(int(labels[f"{router}.priority"]), 2000)
        self.assertEqual(labels[f"{router}.entrypoints"], "https")
        self.assertEqual(labels[f"{router}.tls.certresolver"], "letsencrypt")
        headers = f"traefik.http.middlewares.{name}-headers.headers.customresponseheaders"
        self.assertEqual(labels[f"{headers}.Cache-Control"], "private, no-store")
        self.assertEqual(
            labels[f"{headers}.Content-Disposition"],
            'attachment; filename="a_b_c_d.zip"',
        )
        self.assertEqual(labels["incubacloud.download"], "7")
        # The way ``serve`` sees that the proxy routes to it: one exact
        # path on the loopback's metrics entry point, without TLS.
        ready = f"{router}-ready"
        self.assertEqual(
            labels[f"{ready}.rule"],
            "Path(`/.incubacloud/dl/" + "ab" * 8 + "/ready`) && Method(`GET`)",
        )
        self.assertEqual(labels[f"{ready}.entrypoints"], "metrics")
        self.assertEqual(labels[f"{ready}.service"], name)
        self.assertFalse([
            key for key in labels
            if key.startswith((f"{ready}.tls", f"{ready}.middlewares"))
        ])
        self.assertFalse(any("buffering" in v or "compress" in v for v in labels.values()))
        self.assertFalse(any("\n" in k or "\n" in v for k, v in labels.items()))

    def test_recent_requests_do_not_show_it(self):
        """The router and the service are not named after the instance."""
        name = download_container("cd" * 16)
        for field in ("RouterName", "ServiceName"):
            self.assertFalse(
                self.staging._access_log_matches({field: f"{name}@docker"}),
            )

    def test_the_credential_changes_with_the_job_the_generation_and_the_secret(self):
        token = download_token(self.env, 1, "ab" * 16)
        self.assertRegex(token, r"^[0-9a-f]{64}$")
        self.assertNotEqual(token, download_token(self.env, 2, "ab" * 16))
        self.assertNotEqual(token, download_token(self.env, 1, "cd" * 16))
        self.env["ir.config_parameter"].sudo().set_param("database.secret", "other")
        self.assertNotEqual(token, download_token(self.env, 1, "ab" * 16))

    def test_the_address_is_the_server_s(self):
        executor = self._executor()
        asyncio.run(executor._download_zip(self._transport(b"PK")))
        attachment, generation = self._served(executor.job)
        self.assertEqual(
            server_download_url(self.env, executor.job, attachment),
            f"https://shop.example.com/.incubacloud/dl/{generation[:16]}/"
            f"{download_token(self.env, executor.job.id, generation)}/archive.zip",
        )
        self.assertEqual(
            download_path(self.env, executor.job.id, generation),
            server_download_url(self.env, executor.job, attachment)[
                len("https://shop.example.com"):
            ],
        )
        binary = self.env["ir.attachment"].create({
            "name": "b.zip", "raw": b"PK", "res_model": "cloud.job",
            "res_id": executor.job.id,
        })
        with self.assertRaises(ValueError):
            server_download_url(self.env, executor.job, binary)


class TestTheCleanupStopsServing(_ServerCase):
    """The hourly cleanup queues the stop of an expired backup the
    instance's server serves; ``discard_handoff`` stops it (part B §4)."""

    def setUp(self):
        """The filestore's collector, which commits, is not run."""
        super().setUp()
        collector = patch.object(
            type(self.env["ir.attachment"]), "_gc_file_store", autospec=True,
            return_value=None,
        )
        collector.start()
        self.addCleanup(collector.stop)

    def _served_backup(self, age):
        """Serve a backup and age its attachment by *age*; return both."""
        executor = self._executor()
        asyncio.run(executor._download_zip(self._transport(b"PK")))
        attachment, generation = self._served(executor.job)
        self.env.cr.execute(
            "UPDATE ir_attachment SET create_date = %s WHERE id = %s",
            (fields.Datetime.now() - age, attachment.id),
        )
        attachment.invalidate_recordset(["create_date"])
        return executor.job, attachment, generation

    def _discards(self):
        """The ``discard_handoff`` jobs queued."""
        return self.env["cloud.job"].sudo().search([
            ("job_type_id.code", "=", "discard_handoff"),
        ])

    def test_an_expired_one_is_stopped_and_removed(self):
        job, attachment, generation = self._served_backup(
            DOWNLOAD_TTL + timedelta(minutes=1),
        )
        self.env["cloud.job"].cron_cleanup_backup_attachments()
        self.assertFalse(attachment.exists())
        (discard,) = self._discards()
        self.assertEqual(discard.host_id, self.host)
        self.assertEqual(
            (discard.payload["source_job_id"], discard.payload["generation"]),
            (job.id, generation),
        )

    def test_one_not_expired_is_left(self):
        _job, attachment, _generation = self._served_backup(timedelta(minutes=5))
        self.env["cloud.job"].cron_cleanup_backup_attachments()
        self.assertTrue(attachment.exists())
        self.assertFalse(self._discards())

    def test_a_staging_s_copy_row_is_stopped_too(self):
        """Pass A: the backup row and its served file."""
        executor = self._executor(BackupCreateExecutor, {})
        asyncio.run(executor._download_backup(self._transport(b"PK")))
        row = self.env["cloud.instance.backup"].search([
            ("instance_id", "=", self.staging.id),
        ])
        row.backup_time = fields.Datetime.now() - timedelta(hours=3)
        self.env["cloud.job"].cron_cleanup_backup_attachments()
        self.assertFalse(row.exists())
        self.assertEqual(len(self._discards()), 1)

    def test_the_panel_s_own_file_goes_as_before(self):
        self.settings.backup_download_delivery = "panel"
        executor = self._executor()
        asyncio.run(executor._download_zip(self._transport(b"PK")))
        self.env.cr.execute(
            "UPDATE ir_attachment SET create_date = %s WHERE res_id = %s"
            " AND res_model = 'cloud.job'",
            (fields.Datetime.now() - timedelta(hours=3), executor.job.id),
        )
        self.env["cloud.job"].cron_cleanup_backup_attachments()
        self.assertFalse(self._attachments(executor.job))
        self.assertFalse(self._discards())

    def test_a_stop_that_cannot_be_queued_does_not_stop_the_cleanup(self):
        """The next backup's stop is queued and the expired files go."""
        served = [
            self._served_backup(DOWNLOAD_TTL + timedelta(minutes=1))
            for _backup in range(2)
        ]
        Job = type(self.env["cloud.job"])
        enqueue = Job.enqueue
        calls = []

        def enqueue_once_failing(job_model, *args, **kwargs):
            """The first enqueue fails; the next ones queue as always."""
            calls.append(args)
            if len(calls) == 1:
                raise RuntimeError("the queue refused it")
            return enqueue(job_model, *args, **kwargs)

        with patch.object(
            Job, "enqueue", autospec=True, side_effect=enqueue_once_failing,
        ):
            self.env["cloud.job"].cron_cleanup_backup_attachments()
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(self._discards()), 1)
        for _job, attachment, _generation in served:
            self.assertFalse(attachment.exists())

    def _discard_executor(self, payload):
        """A ``discard_handoff`` executor with *payload*."""
        job = self.env["cloud.job"].sudo().create({
            "name": "discard_handoff", "host_id": self.host.id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", "discard_handoff")], limit=1,
            ).id,
            "payload": payload,
        })
        return DiscardHandoffExecutor(job, self.host)

    def test_discard_handoff_unserves_a_generation(self):
        generation = "ab" * 16
        ((_label, command),) = self._discard_executor(
            {"source_job_id": 41, "generation": generation},
        ).get_commands()
        self.assertIn(
            f"backup_download.sh unserve {download_container(generation)} "
            f"{handoff_dir(self.env, 41, generation)}",
            command,
        )
        ((_label, command),) = self._discard_executor(
            {"source_job_id": 41},
        ).get_commands()
        self.assertEqual(command, f"rm -rf {handoff_dir(self.env, 41)}")
        self.assertEqual(
            self._discard_executor(
                {"source_job_id": 41, "generation": "../../etc"},
            ).get_commands(),
            [],
        )
