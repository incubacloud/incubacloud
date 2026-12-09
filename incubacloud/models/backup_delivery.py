"""Where a backup asked for download is delivered (9-dec-2026).

A download used to fetch the whole archive into a temporary file of the
panel, read it into memory and store it as an attachment: three times its
size on the panel, which on Odoo.sh's disk failed with ``[Errno 28]`` for
an archive of 2.9 GB. The setting ``cloud.settings.backup_download_delivery``
picks one of two ways instead (planes-mejoras/plan-copia-previa-restaurar.md,
part B):

* ``panel``: the panel keeps it. The pieces read by SFTP go straight to a
  part in the filestore, with their SHA-1 taken as they pass, and the part
  becomes the attachment's file (``ir_attachment.py``). Only under 2 GiB,
  the most ``ir.attachment.file_size`` (an ``int4``) holds, and only with
  room left on the filestore's disk.
* ``server``: the instance's server serves it, and the panel only
  authorizes and redirects. Not in this version: it comes in a branch of
  its own after a spike on a disposable server (:data:`SERVER_MODE_READY`,
  ``BackupDeliveryMixin._serve_from_server``).

``auto``, the default, decides for each download with the archive's size
as the server measured it (:func:`resolve_delivery`).
"""
import contextlib
import errno
import hashlib
import os
import shlex
import shutil
from contextlib import aclosing
from datetime import timedelta
from typing import NamedTuple

from odoo import fields
from odoo.exceptions import AccessError, MissingError

from ..restore_space import GIB, RESERVE_BYTES, in_gib, parse_free

#: The values of the setting, in the order the page offers them.
DELIVERY = ("auto", "panel", "server")

#: The largest file an attachment holds: ``ir.attachment.file_size`` is an
#: ``int4`` (Odoo 19, ``ir_attachment.py``), and the core's column is not
#: redefined here. A larger archive fails to save there, as it did before
#: 9-dec-2026; it is now refused before anything is fetched.
ATTACHMENT_MAX_BYTES = 2 ** 31 - 1

#: The most the panel's filestore disk keeps free after a backup lands
#: there: the reserve the servers keep (``restore_space.RESERVE_BYTES``,
#: 5 GiB), for the same reason, the rest of what the disk holds
#: (9-dec-2026). A small disk keeps :data:`PANEL_DISK_RESERVE_PCT` of its
#: size instead (:func:`panel_disk_reserve`).
PANEL_DISK_RESERVE = RESERVE_BYTES

#: The share of its size, in percent, a disk smaller than 25 GiB keeps
#: free instead of :data:`PANEL_DISK_RESERVE` (9-dec-2026). With 5 GiB
#: fixed, Odoo.sh's disk of 11 GB with 6.5 free took backups of 1.5 GiB at
#: most, and below 5 GiB free refused every download, export and nightly
#: copy of the free servers; a fifth of it, 2.2 GB, still leaves the
#: database and the rest of the filestore room to grow.
PANEL_DISK_RESERVE_PCT = 20

#: How long a backup fetched for download stays: the attachment's age the
#: hourly cleanup removes it at (``cron_cleanup_backup_attachments``), as
#: the job's last line says it.
DOWNLOAD_TTL = timedelta(hours=2)

#: Whether the instance's server can serve a backup (``server``). False
#: until that mode lands, after its spike (planes-mejoras/
#: plan-copia-previa-restaurar.md, part B §4, §5 and §9): until then
#: :meth:`BackupDeliveryMixin._serve_from_server` refuses before anything
#: moves, ``auto`` keeps every backup that fits on the panel, Odoo.sh's
#: too, and ``server`` set by hand fails saying so.
SERVER_MODE_READY = False

#: The job types whose files :func:`authorized_backup_file` hands out:
#: the downloads of a backup and the copy of an instance outside
#: production.
BACKUP_FILE_JOBS = ("backup_download", "backup_download_neutralized", "backup_create")

#: The job types whose files ``/web/content`` hands out only through
#: :func:`authorized_backup_file` (``ir_binary.py``): the backups and the
#: export of an instance, as the agents' link (9-dec-2026).
JOB_FILE_JOBS = (*BACKUP_FILE_JOBS, "export_instance")

#: The parameter that keeps a run of the filestore's garbage collector
#: owed by the hourly cleanup of backups, when the run gave up on a busy
#: table (``cloud.job.cron_cleanup_backup_attachments``, 10-dec-2026).
GC_PENDING_PARAM = "incubacloud.backup_files_gc_pending"

#: What the disk answers when it, or the account's quota on it, has no
#: room for a part: the fetch is refused as without room, before a byte
#: is read (10-dec-2026).
NO_ROOM = frozenset({errno.ENOSPC, errno.EDQUOT})


def panel_disk_reserve(total):
    """Return what a filestore disk of *total* bytes keeps free.

    :data:`PANEL_DISK_RESERVE`, or :data:`PANEL_DISK_RESERVE_PCT` of the
    disk when that is less.

    :param int total: the disk's size
    :rtype: int
    """
    return min(PANEL_DISK_RESERVE, int(total) * PANEL_DISK_RESERVE_PCT // 100)


def size_text(size):
    """Return *size* as the messages say it: in GiB from 1 GiB, MiB from 1 MiB, KiB below.

    ``in_gib`` alone says 0.0 GiB of an export of a few MiB, and MiB alone
    0.0 MiB of one of a few KiB.

    :param int size: bytes
    :rtype: str
    """
    if size >= GIB:
        return in_gib(size)
    if size >= 1024 ** 2:
        return f"{size / 1024 ** 2:.1f} MiB"
    return f"{size / 1024:.1f} KiB"


class DeliveryRefused(Exception):
    """A way of delivering this backup that cannot take it.

    Raised before anything is fetched or moved, so the next way may be
    tried.

    :param str why: the reason, translated, as the job's log says it
    """

    def __init__(self, why):
        super().__init__(why)
        self.why = why


class BackupFileRefused(Exception):
    """A request for a backup's file that is refused.

    :param int status: ``404`` for every refusal, so a file the user may
        not read cannot be told from one that does not exist; ``410`` for
        a file the user may read whose time is over
    """

    def __init__(self, status=404):
        super().__init__(status)
        self.status = status


class Plan(NamedTuple):
    """How one backup is delivered (:func:`resolve_delivery`).

    :ivar str choice: the setting, ``auto``, ``panel`` or ``server``
    :ivar tuple modes: the ways to try, in order
    :ivar dict refused: why a way cannot take the backup, known before
        trying it, by way
    """

    choice: str
    modes: tuple
    refused: dict


def offered_deliveries():
    """Return the values of the setting this version offers.

    The three of :data:`DELIVERY` once the instance's server serves
    backups (:data:`SERVER_MODE_READY`); until then, not ``server``.

    :rtype: tuple
    """
    if SERVER_MODE_READY:
        return DELIVERY
    return tuple(value for value in DELIVERY if value != "server")


def on_odoo_sh():
    """Return whether this panel runs on Odoo.sh.

    Odoo.sh sets ``ODOO_STAGE`` in production, staging and development
    (read by the owner on his production, 9-dec-2026).

    :rtype: bool
    """
    return bool(os.environ.get("ODOO_STAGE"))


def delivery_choice(env):
    """Return the setting Backup downloads: ``auto``, ``panel`` or ``server``.

    :param env: an environment
    :rtype: str
    """
    value = env["cloud.settings"].sudo()._get().backup_download_delivery
    return value if value in DELIVERY else "auto"


def attachment_refusal(env, size):
    """Return why the panel cannot hold *size* bytes as an attachment, or None.

    Its files must be kept on its own disk, the archive under 2 GiB, and
    that disk must make hard links, which publish a part as its file
    (``ir.attachment._ic_links_refusal``).

    :param env: an environment
    :param int size: the archive's size
    :rtype: str | None
    """
    attachments = env["ir.attachment"]
    if attachments._storage() != "file":
        return env._("it does not keep its files on its own disk")
    if size > ATTACHMENT_MAX_BYTES:
        return env._("it is 2 GiB or larger")
    return attachments._ic_links_refusal()


def room_refusal(env, size):
    """Return why the filestore's disk cannot take *size* bytes more, or None.

    Its free bytes less what the parts other jobs are writing still need
    (``ir.attachment._ic_reserved_bytes``) must hold the archive and what
    the disk keeps free (:func:`panel_disk_reserve`). A fetch measures it
    again under the lock of the admissions
    (``BackupDeliveryMixin._fetched_part``), so two downloads never count
    the same bytes.

    :param env: an environment
    :param int size: the archive's size
    :rtype: str | None
    """
    attachments = env["ir.attachment"]
    usage = shutil.disk_usage(attachments._ic_parts_dir())
    free = usage.free - attachments._ic_reserved_bytes()
    reserve = panel_disk_reserve(usage.total)
    if free >= size + reserve:
        return None
    return attachments._ic_no_room(max(free, 0), size, reserve)


def panel_refusal(env, size):
    """Return why the panel cannot keep a backup of *size* bytes, or None.

    :param env: an environment
    :param int size: the archive's size
    :rtype: str | None
    """
    return attachment_refusal(env, size) or room_refusal(env, size)


def resolve_delivery(env, size):
    """Return how a backup of *size* bytes is delivered.

    ``panel`` and ``server`` are tried alone. ``auto`` keeps the backup on
    the panel when it fits and the panel is not on Odoo.sh, and has the
    instance's server serve it otherwise; when that way cannot be set up,
    the panel keeps it after all if it fits, also on Odoo.sh. A way
    refused before it is tried has its reason in the plan.

    :param env: an environment
    :param int size: the archive's size, measured on the server
    :rtype: Plan
    """
    choice = delivery_choice(env)
    if choice == "server":
        return Plan(choice, ("server",), {})
    why = panel_refusal(env, size)
    refused = {"panel": why} if why else {}
    if choice == "panel":
        return Plan(choice, () if why else ("panel",), refused)
    if why:
        return Plan(choice, ("server",), refused)
    if on_odoo_sh():
        return Plan(
            choice, ("server", "panel"),
            {"panel": env._("this panel runs on Odoo.sh")},
        )
    return Plan(choice, ("panel", "server"), {})


def backup_file_path(job_id, generation):
    """Return the panel's address of a backup the instance's server serves.

    :param int job_id: the job that delivered it
    :param str generation: the delivery's random generation
    :rtype: str
    """
    return f"/cloud/job/{int(job_id)}/backup_file/{generation}"


def authorized_backup_file(
    env, job_id, *, attachment_id=None, generation=None, job_types=BACKUP_FILE_JOBS,
):
    """Return the backup file of job *job_id* that ``env.user`` may download.

    The one check every way out of the panel makes before anything is read
    with ``sudo()``, all of it as the user: an internal user with a role
    in the panel; that role, as it is now, Developer or higher
    (``_check_can_manage_backups``, the role that asks for a download);
    the job, read as the user, so the rule that keeps a project's jobs to
    its members applies; its instance, read as the user; a finished job of
    one of *job_types*; and the exact attachment, of that job, read as the
    user, so the rule that hides a job's files below Developer applies.
    That is the attachment *attachment_id*, or the one the instance's
    server serves under *generation*. A file the instance's server serves
    is refused as expired :data:`DOWNLOAD_TTL` after it was made; a file
    the panel keeps expires by the hourly cleanup, as before.

    :param env: the environment of the user who asks, not a superuser one
    :param int job_id: the job
    :param int attachment_id: the attachment asked for
    :param str generation: the delivery the instance's server serves
    :param tuple job_types: the job types whose files may be handed out
    :return: the attachment, in the user's environment
    :raise BackupFileRefused: 404 for any refusal, 410 for an expired file
    """
    if env.su or bool(attachment_id) == bool(generation):
        raise BackupFileRefused()
    user = env.user
    security = env["cloud.security.mixin"]
    if (
        not user.active
        or not user._is_internal()
        or not security._has_cloud_group("group_cloud_developer")
    ):
        raise BackupFileRefused()
    try:
        job = env["cloud.job"].browse(int(job_id)).exists()
        if not job:
            raise BackupFileRefused()
        job.check_access("read")
        instance = job.instance_id
        if not instance:
            raise BackupFileRefused()
        instance.check_access("read")
        if job.job_type_id.code not in job_types or job.state != "done":
            raise BackupFileRefused()
        attachments = env["ir.attachment"]
        if generation:
            attachment = attachments.search([
                ("res_model", "=", "cloud.job"),
                ("res_id", "=", job.id),
                ("type", "=", "url"),
                ("url", "=", backup_file_path(job.id, generation)),
            ], limit=1)
        else:
            attachment = attachments.browse(int(attachment_id)).exists()
            if attachment:
                attachment.check_access("read")
        if (
            not attachment
            or attachment.res_model != "cloud.job"
            or attachment.res_id != job.id
        ):
            raise BackupFileRefused()
    except (AccessError, MissingError, TypeError, ValueError):
        raise BackupFileRefused() from None
    if (
        attachment.type == "url"
        and attachment.create_date + DOWNLOAD_TTL <= fields.Datetime.now()
    ):
        raise BackupFileRefused(410)
    return attachment


async def _no_more_than(chunks, size, archive):
    """Yield *chunks* to their end, failing on a byte past *size*.

    An archive that grew after it was measured would otherwise be cut at
    *size* (``_relay_progress`` sends no more), its SHA-1 that of a
    prefix, and the archive on the server removed as if it had arrived.
    Read to the end, a growth shows before the part is handed over.

    :param chunks: the pieces read on the server, to the end of the file
    :param int size: the archive's size, measured on the server
    :param str archive: its path there, for the error
    :raise RuntimeError: when more than *size* bytes come
    """
    received = 0
    async for data in chunks:
        received += len(data)
        if received > size:
            raise RuntimeError(
                f"{archive} grew while it was fetched: more than the {size}"
                " bytes measured. Nothing was kept."
            )
        yield data


class BackupDeliveryMixin:
    """How the download jobs deliver the archive they made.

    Inherited by ``backup_download``, ``backup_download_neutralized`` and
    ``backup_create`` (outside production), which deliver as the setting
    says (:meth:`_deliver`), and by ``export_instance``, which keeps its
    archive on the panel (:meth:`_store_in_panel`). None of them stages
    the archive on the panel's ``/tmp`` or holds it whole in memory.
    """

    #: What the log says before the archive is fetched into the panel.
    _fetch_line = "Downloading backup to Odoo server…"

    def _may_fetch_into_panel(self):
        """Whether the closing hooks may fetch the archive into the panel.

        Read by ``_outcome_needs_room``: only then does an attempt that
        ran long leave the closing hooks to a fresh one. Not with
        ``server`` set, nor where the panel does not keep its files on
        its own disk, nor with ``auto`` on Odoo.sh once the instance's server
        serves backups.

        :rtype: bool
        """
        choice = delivery_choice(self.env)
        if choice == "server" or self.env["ir.attachment"]._storage() != "file":
            return False
        return not (choice == "auto" and on_odoo_sh() and SERVER_MODE_READY)

    async def _measure_archive(self, transport, archive):
        """Return the size of *archive* on the job's server, a regular file.

        :param transport: the job's open transport
        :param str archive: the archive's path there
        :rtype: int
        :raise RuntimeError: when it is not a regular file, or cannot be
            measured
        """
        await self._check_regular_file(transport, archive)
        result = await transport.run(f"stat -c %s -- {shlex.quote(archive)}")
        size = parse_free(result.stdout) if result.exit_status == 0 else None
        if size is None:
            raise RuntimeError(
                f"{archive} could not be measured on the host: not downloaded."
            )
        return size

    async def _deliver(self, transport, archive, filename):
        """Deliver *archive* as the setting Backup downloads says.

        Measured first; each way of :func:`resolve_delivery` is tried in
        turn, and one that refuses before anything moved
        (:class:`DeliveryRefused`) gives way to the next, the log saying
        why. A way that fails once it started fails the job.

        :param transport: the job's open transport
        :param str archive: the archive on the job's server
        :param str filename: the name the file is downloaded under
        :return: the attachment's id and the archive's size
        :rtype: tuple
        :raise RuntimeError: when no way can take it; nothing was fetched
        """
        size = await self._measure_archive(transport, archive)
        self._drop_own_parts()
        plan = resolve_delivery(self.env, size)
        refused = dict(plan.refused)
        for mode in plan.modes:
            try:
                if mode == "panel":
                    if "server" in refused:
                        self._sys(self.env._(
                            "The instance's server cannot serve this backup "
                            "(%(why)s): the panel keeps it.",
                            why=refused["server"],
                        ))
                    self._sys(self._fetch_line)
                    attachment_id = await self._store_in_panel(
                        transport, archive, filename, size,
                    )
                else:
                    attachment_id = await self._serve_from_server(
                        transport, archive, filename, size,
                    )
                    if "panel" in refused:
                        self._sys(self.env._(
                            "The panel does not keep this backup (%(why)s): "
                            "the instance's server serves it.",
                            why=refused["panel"],
                        ))
            except DeliveryRefused as exc:
                refused[mode] = exc.why
                continue
            return attachment_id, size
        raise RuntimeError(self._undelivered(plan.choice, refused))

    def _drop_own_parts(self):
        """Remove the parts this job left in an attempt before, under the lock.

        Before the room is first measured (:func:`resolve_delivery`): a
        part of the job's own, left by a worker that died, would refuse
        the panel's way by the room it still claims. Under the lock of
        the admissions (``ir.attachment._ic_admission``), and only the
        parts no one holds (``ir.attachment._ic_drop_parts``).
        """
        attachments = self.env["ir.attachment"]
        if attachments._storage() != "file":
            return
        with attachments._ic_admission():
            attachments._ic_drop_parts(self.job.id)

    def _undelivered(self, choice, refused):
        """Return the error of a backup no way could take.

        :param str choice: the setting
        :param dict refused: why each way refused it
        :rtype: str
        """
        if choice == "panel":
            return self.env._(
                "This backup could not be delivered: the panel cannot keep it "
                "(%(why)s). Nothing was downloaded. Set Backup downloads to "
                "Automatic in Settings.",
                why=refused.get("panel", "?"),
            )
        if choice == "server":
            return self.env._(
                "This backup could not be delivered: the instance's server "
                "cannot serve it (%(why)s). Nothing was downloaded. Set Backup "
                "downloads to Automatic in Settings.",
                why=refused.get("server", "?"),
            )
        return self.env._(
            "This backup could not be delivered. The instance's server cannot "
            "serve it (%(server_why)s) and the panel cannot keep it "
            "(%(panel_why)s). Nothing was downloaded.",
            server_why=refused.get("server", "?"),
            panel_why=refused.get("panel", "?"),
        )

    async def _serve_from_server(self, transport, archive, filename, size):
        """Have the instance's server serve *archive* (the mode ``server``).

        Not in this version (:data:`SERVER_MODE_READY`): refused before
        anything moves. The branch that brings the mode replaces this
        body with the handover, the file server and the attachment of type
        ``url`` under :func:`backup_file_path` (planes-mejoras/
        plan-copia-previa-restaurar.md, part B §4), and returns that
        attachment's id.

        :param transport: the job's open transport
        :param str archive: the archive on the job's server
        :param str filename: the name the file is downloaded under
        :param int size: the archive's size
        :raise DeliveryRefused: always, for now
        """
        raise DeliveryRefused(
            self.env._("this version of the panel does not offer it yet")
        )

    async def _store_in_panel(
        self, transport, archive, filename, size, mimetype="application/zip",
    ):
        """Keep *archive* on the panel, as an attachment of the job.

        Refused, before anything is fetched, when the attachment cannot
        hold it or the filestore's disk has no room (:func:`panel_refusal`).
        Fetched into a part of the filestore (:meth:`_fetched_part`), the
        part becomes the attachment's file on a durable cursor, in the
        transaction that writes the rows that record it
        (:meth:`_delivery_rows`); only once that is committed is the
        archive removed from the server.

        :param transport: the job's open transport
        :param str archive: the archive on the job's server
        :param str filename: the attachment's name
        :param int size: the archive's size, measured on the server
        :param str mimetype: the attachment's type
        :return: the attachment's id
        :rtype: int
        :raise DeliveryRefused: when the panel cannot keep it
        """
        why = attachment_refusal(self.env, size)
        if why:
            raise DeliveryRefused(why)
        async with self._fetched_part(transport, archive, size) as (part, checksum):
            with self._durable_env() as env:
                attachment_id = env["ir.attachment"]._ic_create_from_file(
                    part, checksum, size, {
                        "name": filename,
                        "mimetype": mimetype,
                        "res_model": "cloud.job",
                        "res_id": self.job.id,
                    },
                ).id
                for model, vals in self._delivery_rows(attachment_id, size):
                    env[model].create(vals)
        await transport.run(f"rm -f {shlex.quote(archive)}")
        return attachment_id

    def _delivery_rows(self, attachment_id, size):
        """Return the rows that record a backup delivered, with its attachment.

        None by default. The copy of a staging records its backup row
        here: it is written in the attachment's transaction, so both are
        committed together, before the archive leaves the server. The
        instance's server's way, when it lands, writes them the same way.

        :param int attachment_id: the attachment
        :param int size: the archive's size, measured on the server
        :return: ``(model, values)`` pairs, to create in that order
        :rtype: list
        """
        return []

    @contextlib.asynccontextmanager
    async def _fetched_part(self, transport, archive, size, progress=True):
        """Fetch *archive* into a part of the filestore's disk.

        Admitted one at a time (``ir.attachment._ic_admission``): the
        parts this job left in an attempt before are removed, the room is
        measured (:func:`room_refusal`), and the part is created with its
        blocks taken (``ir.attachment._ic_part``); without room, or
        without quota (:data:`NO_ROOM`), it is refused before a byte is
        read. The part is written through the file that created it, and
        held by it until the block ends, so no retry nor sweep removes it
        meanwhile. Its pieces go to the part and to a SHA-1 as they come,
        and with *progress* the log says every tenth
        (``_relay_progress``): the panel holds one piece at a time. A
        transfer that comes short fails, and so does an archive that grew
        after it was measured (:func:`_no_more_than`): it is read to its
        end, and one byte past *size* fails it before the part is handed
        over, its bytes flushed. The part is removed when the block ends,
        however it ends, a full disk included; the archive on the server
        is left as it is.

        :param transport: the job's open transport
        :param str archive: the archive on the job's server
        :param int size: its size, measured there
        :param bool progress: whether the log says every tenth
        :return: an asynchronous context manager yielding the part's path
            and its SHA-1, in hexadecimal
        :raise DeliveryRefused: without room on the filestore's disk
        :raise RuntimeError: when fewer or more bytes than *size* came
        """
        attachments = self.env["ir.attachment"]
        with contextlib.ExitStack() as held:
            with attachments._ic_admission():
                attachments._ic_drop_parts(self.job.id)
                why = room_refusal(self.env, size)
                if why:
                    raise DeliveryRefused(why)
                try:
                    part, fp = held.enter_context(
                        attachments._ic_part(self.job.id, size),
                    )
                except OSError as exc:
                    if exc.errno not in NO_ROOM:
                        raise
                    # Another writer of the disk took the room since.
                    usage = shutil.disk_usage(attachments._ic_parts_dir())
                    raise DeliveryRefused(attachments._ic_no_room(
                        usage.free, size, panel_disk_reserve(usage.total),
                    )) from None
            digest = hashlib.sha1()  # noqa: S324 — the filestore's own key
            written = 0
            async with aclosing(
                transport.read_chunks(archive),
            ) as chunks, aclosing(
                _no_more_than(chunks, size, archive),
            ) as exact, aclosing(
                self._relay_progress(exact, 0, size, say=progress),
            ) as relayed:
                async for data in relayed:
                    fp.write(data)
                    digest.update(data)
                    written += len(data)
            if written != size:
                raise RuntimeError(
                    f"{archive} came short: {written} of {size} bytes."
                    " Nothing was kept."
                )
            fp.flush()
            yield part, digest.hexdigest()

    def _ready_line(self, neutralized=False):
        """Return the job's last line for a backup the panel keeps.

        :param bool neutralized: whether it is a neutralized copy
        :rtype: str
        """
        if neutralized:
            return self.env._(
                "✓ Neutralized backup ready for download (expires in 2 hours)."
            )
        return self.env._("✓ Backup ready for download (expires in 2 hours).")
