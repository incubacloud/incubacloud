"""Where a backup asked for download goes (9-dec-2026, ``backup_delivery``).

The setting Backup downloads, how ``auto`` resolves, the panel's way (the
archive in pieces straight into the filestore, never a temporary file nor
the whole archive in memory), the filestore's garbage collector against
that publication, and the one check every way out makes before
``sudo()``. The instance's server's way is not in this version: it is
refused before anything moves.
"""
import asyncio
import collections
import errno
import hashlib
import os
import time
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from odoo import SUPERUSER_ID, api, fields
from odoo.exceptions import UserError
from odoo.modules.registry import Registry
from odoo.tests.common import BaseCase, TransactionCase, get_db_name

from ..models import backup_delivery
from ..models.backup_create_executor import BackupCreateExecutor
from ..models.backup_delivery import (
    ATTACHMENT_MAX_BYTES,
    PANEL_DISK_RESERVE,
    BackupFileRefused,
    authorized_backup_file,
    backup_file_path,
    resolve_delivery,
)
from ..models.backup_download_executor import BackupDownloadExecutor
from ..models.backup_download_neutralized_executor import (
    BackupDownloadNeutralizedExecutor,
)
from ..models.ir_attachment import PART_STALE_S
from ..models.transport import CommandResult, SSHTransport
from ..restore_space import GIB
from .test_cloud_security import CloudSecurityBase

#: A job directory pinned for the tests: it is random in a run.
_JOB_DIR = "/tmp/.incubacloud-job-00112233aabbccdd"

#: What ``shutil.disk_usage`` answers.
_Usage = collections.namedtuple("_Usage", "total used free")

#: Plenty of room on the filestore's disk.
_ROOMY = 100 * GIB


class _DeliveryCase(TransactionCase):
    """A staging deployed on a host; the filestore's disk and Odoo.sh
    as each test says."""

    def setUp(self):
        """The host, the staging, room on the disk, not on Odoo.sh."""
        super().setUp()
        self.registry_enter_test_mode()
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
        usage = patch.object(
            backup_delivery.shutil, "disk_usage", autospec=True,
            side_effect=lambda _path: _Usage(self.free * 2, self.free, self.free),
        )
        usage.start()
        self.addCleanup(usage.stop)
        environ = patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("ODOO_STAGE", None)
        self.ran = []
        self.lines = []

    def _executor(self, cls=BackupDownloadExecutor, payload=None):
        """An executor of *cls* for a job of its type on the staging.

        :rtype: AbstractExecutor
        """
        job = self.env["cloud.job"].sudo().create({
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
        part = self.env["ir.attachment"]._ic_part_path(999999, 2 * GIB)
        self.addCleanup(os.unlink, part)
        Path(part).write_bytes(b"PK..")
        self.assertEqual(
            self.env["ir.attachment"]._ic_reserved_bytes(), 2 * GIB - 4,
        )
        self.assertEqual(resolve_delivery(self.env, 5).modes, ("server",))
        self.assertEqual(resolve_delivery(self.env, 4).modes[0], "panel")

    def test_files_kept_in_the_database_go_to_the_server(self):
        self.env["ir.config_parameter"].sudo().set_param("ir_attachment.location", "db")
        plan = resolve_delivery(self.env, 10)
        self.assertEqual(plan.modes, ("server",))
        self.assertEqual(
            plan.refused, {"panel": "it keeps its files in the database"},
        )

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
        sha = hashlib.sha1(self._DATA).hexdigest()  # noqa: S324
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

    def _existing(self, content):
        """Put *content* where the archive's file goes; return its path."""
        sha = hashlib.sha1(self._DATA).hexdigest()  # noqa: S324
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

    def test_the_sweep_takes_an_old_part_and_leaves_a_new_one(self):
        attachments = self.env["ir.attachment"]
        old = attachments._ic_part_path(999998, 10)
        new = attachments._ic_part_path(999997, 10)
        self.addCleanup(lambda: [Path(p).unlink(missing_ok=True) for p in (old, new)])
        past = time.time() - PART_STALE_S - 60
        os.utime(old, (past, past))
        self.assertGreaterEqual(attachments._ic_sweep_parts(), 1)
        self.assertFalse(Path(old).exists())
        self.assertTrue(Path(new).exists())

    def test_the_hourly_cleanup_sweeps_the_parts(self):
        old = self.env["ir.attachment"]._ic_part_path(999996, 10)
        self.addCleanup(Path(old).unlink, missing_ok=True)
        past = time.time() - PART_STALE_S - 60
        os.utime(old, (past, past))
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
        self.settings.backup_download_delivery = "server"
        self._fails(
            2,
            r"the instance's server cannot serve it \(this version of the "
            r"panel does not offer it yet\)",
        )

    def test_automatic_without_room_gives_both_reasons(self):
        self.free = GIB
        self._fails(
            GIB,
            r"cannot serve it \(this version of the panel does not offer it "
            r"yet\) and the panel cannot keep it \(its disk has",
        )

    def test_on_odoo_sh_the_panel_keeps_what_fits(self):
        """The server's way is not there yet: the panel keeps it, saying why."""
        os.environ["ODOO_STAGE"] = "production"
        executor = self._executor()
        asyncio.run(executor._download_zip(self._transport(b"PK\x03\x04")))
        self.assertEqual(self._attachments(executor.job).raw, b"PK\x03\x04")
        self.assertIn(
            "The instance's server cannot serve this backup (this version of "
            "the panel does not offer it yet): the panel keeps it.",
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

    def test_odoo_sh_fetches_while_the_server_cannot_serve(self):
        os.environ["ODOO_STAGE"] = "production"
        self.assertEqual(set(self._needs().values()), {True})
        with patch.object(backup_delivery, "SERVER_MODE_READY", True):
            self.assertEqual(set(self._needs().values()), {False})


class TestTheOneCheck(CloudSecurityBase):
    """``authorized_backup_file``: every refusal is a 404, an expired file
    the instance's server serves a 410, and nothing is read as the
    superuser (part B §5)."""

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
        self.job = self._job(host, instance, "backup_download")
        self.binary = self.env["ir.attachment"].create({
            "name": "delivery-backup.zip", "raw": b"PK",
            "res_model": "cloud.job", "res_id": self.job.id,
        })
        self.generation = "ab" * 16
        self.served = self.env["ir.attachment"].create({
            "name": "delivery-backup-served.zip", "type": "url",
            "url": backup_file_path(self.job.id, self.generation),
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
        self.dev.group_ids = [(3, self.group_developer.id)]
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
        part = attachments._ic_part_path(0, len(data))
        self.addCleanup(Path(part).unlink, missing_ok=True)
        Path(part).write_bytes(data)
        sha = hashlib.sha1(data).hexdigest()  # noqa: S324
        return attachments._ic_create_from_file(
            part, sha, len(data), {"name": "collector-probe.zip"},
        )

    def test_the_collector_waits_then_collects(self):
        publisher, collector = self._env(), self._env()
        attachment = self._publish(publisher)
        full = Path(attachment._full_path(attachment.store_fname))
        self.assertTrue(full.exists())
        # It waits for the publishing transaction, gives up, keeps the file.
        self.assertFalse(collector["ir.attachment"]._gc_file_store())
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
