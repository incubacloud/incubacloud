"""An archive written into the filestore piece by piece (9-dec-2026).

A backup fetched for download used to land in a temporary file of the
panel, then in memory, then in the filestore: three times its size, which
on Odoo.sh's disk of a few GB failed with ``[Errno 28]``. Here its pieces
go straight to a part file in the filestore's own disk, and the finished
part becomes the attachment's file with a hard link, never written twice.

Nothing of Odoo's core is changed: the model is inherited, and the
attachment is stored with the same calls the core uses for itself
(``_set_attachment_data``, ``_file_write``), in its order: the row is
written and flushed before the file is published, so the filestore's
garbage collector waits for this transaction, and the file is marked for
it, so a transaction rolled back leaves nothing behind. The write of
``store_fname`` goes through the base model's ``write``, as the core's
does: the core's own ``write`` drops those fields. That is not public
API: a port to another series checks its ``ir_attachment.py`` again.

Only the files of backups and exports are published this way
(:meth:`IrAttachment._ic_create_from_file`): with ``os.link``, which
never writes over a file, and synced to the disk before the archive
leaves its server. Every other attachment is written by Odoo's own
writer, as it is (10-dec-2026).

The file of a backup or an export is refused to ``read``, a copy and
Mail's zip while its job is not done (:meth:`IrAttachment._check_access`).
On Odoo 18 a search leaves it out too (:meth:`IrAttachment._search`), a
``search_read`` filtered on ``res_model`` included.

An attachment of type ``url`` of a job is the address of a backup the
instance's server serves: only the panel writes one, as the superuser
(:meth:`IrAttachment._ic_check_job_url`). Written by a user who may write
the job, it would put any address in the jobs list's link (10-dec-2026).
"""
import contextlib
import errno
import fcntl
import logging
import os
import re
import secrets
import time
from pathlib import Path

from odoo import api, models
from odoo.exceptions import AccessError, UserError
from odoo.osv import expression

from odoo.addons.base.models.ir_attachment import IrAttachment as BaseIrAttachment

from .backup_delivery import JOB_FILE_JOBS, size_text

_logger = logging.getLogger(__name__)

#: The directory of the filestore the parts are written in: on the same
#: disk as the files they become, so publishing one is a link.
PARTS_DIR = "incubacloud-parts"

#: How long a part may go unwritten before the hourly cleanup removes it,
#: in seconds, when its job has not ended. A part being written grows
#: every few seconds, and no job lasts this long; one older was left by a
#: worker that died.
PART_STALE_S = 6 * 3600

#: A part's name: the job, the size it will have, and a random tail, so
#: the room still owed to it can be read from the directory alone.
_PART_NAME = re.compile(r"(\d+)-(\d+)-[0-9a-f]{8}")

#: The file the admissions of parts lock, one at a time, in
#: :data:`PARTS_DIR` (``_ic_admission``). Its name is not a part's.
_ADMISSION_LOCK = ".admission.lock"

#: How many bytes the comparison of two files reads at a time.
_COMPARE_BLOCK = 1024 * 1024

#: What ``os.link`` raises where the filesystem has no hard links. The
#: panel then keeps no backup (``backup_delivery.attachment_refusal``).
_NO_LINK = frozenset({
    errno.EPERM, errno.EXDEV, errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOSYS,
})

#: What ``posix_fallocate`` raises where the filesystem cannot take a
#: file's blocks ahead: the part is then written without them.
_NO_FALLOCATE = frozenset({errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOSYS})


def _same_file(first, second):
    """Return whether the files at *first* and *second* hold the same bytes.

    Read block by block, both of them to the end. ``filecmp.cmp`` is not
    used: it keeps answers by size and modification time, and two files
    of one length written in the same instant would be taken for the
    same.

    :param str first: a path
    :param str second: another path
    :rtype: bool
    """
    with open(first, "rb") as one, open(second, "rb") as other:
        while True:
            block = one.read(_COMPARE_BLOCK)
            if block != other.read(_COMPARE_BLOCK):
                return False
            if not block:
                return True


def _sync(path, directory=False):
    """Write the file or directory at *path* to the disk (``fsync``).

    A filesystem that cannot sync a directory answers ``EINVAL``; then the
    directory is left as it is, as Odoo leaves every one. A file's
    ``fsync`` fails on any error.

    :param str path: a file, or a directory
    :param bool directory: whether *path* is a directory
    """
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError as exc:
        if not (directory and exc.errno == errno.EINVAL):
            raise
    finally:
        os.close(fd)


def _remove_unheld(path):
    """Remove the part at *path* when no one holds it; return whether it went.

    A part is held, with ``flock``, for as long as the fetch that writes
    it lives (``IrAttachment._ic_part``): one this takes without waiting
    is no one's any more, and is removed while it is held here. Opened
    for writing: on NFS an exclusive ``flock`` needs it. A lock that
    cannot be taken for any other reason leaves the part as it is, for
    the sweep after the job ends to try again, rather than failing the
    hourly cleanup or the job's retry.

    :param str path: the part
    :rtype: bool
    """
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        except OSError as exc:
            _logger.warning("Part %s left: its lock cannot be taken (%s)", path, exc)
            return False
        try:
            Path(path).unlink()
        except FileNotFoundError:
            return False
        return True
    finally:
        os.close(fd)


class IrAttachment(models.Model):
    """Attachments stored from a file of the filestore's disk."""

    _inherit = "ir.attachment"

    @api.model_create_multi
    def create(self, vals_list):
        """Create the attachments; one of type ``url`` of a job only as the superuser.

        :raise AccessError: for such an attachment asked by anyone else
        """
        context = self.env.context
        for vals in vals_list:
            self._ic_check_job_url(
                vals.get("type", context.get("default_type")),
                vals.get("res_model", context.get("default_res_model")),
            )
        return super().create(vals_list)

    def write(self, vals):
        """Write the attachments; one of type ``url`` of a job only as the superuser.

        Refused when an attachment is one before the write or would be
        one after it.

        :raise AccessError: for such an attachment written by anyone else
        """
        if not self.env.su:
            for attachment in self.sudo():
                self._ic_check_job_url(attachment.type, attachment.res_model)
                self._ic_check_job_url(
                    vals.get("type", attachment.type),
                    vals.get("res_model", attachment.res_model),
                )
        return super().write(vals)

    def _ic_check_job_url(self, att_type, res_model):
        """Refuse an attachment of type ``url`` of a ``cloud.job`` but as the superuser.

        Such an attachment is the address of a backup the instance's
        server serves, which only the panel writes
        (``backup_delivery.BackupDeliveryMixin._serve_from_server``).

        :param str att_type: the attachment's type
        :param str res_model: the model it is attached to
        :raise AccessError: when it is one and the caller is not the superuser
        """
        if not self.env.su and att_type == "url" and res_model == "cloud.job":
            raise AccessError(self.env._(
                "Only the panel writes the address of a job's file."
            ))

    def _check_access(self, operation):
        """Refuse, besides Odoo's rules, to read the file of a job not done.

        The file of a backup or an export (a ``cloud.job`` of
        :data:`JOB_FILE_JOBS`) is handed out only while its job is done:
        read by RPC, zipped by Mail (``/mail/attachment/zip``) or copied
        into another attachment, the file of a job that failed after
        storing it is refused as the panel's own addresses refuse it
        (``ir_binary.py``). The superuser is not checked.

        For the rules (``rule_attachment_job_files_hidden``) it reads
        ``res_model`` alone, and leaves the cache as it was.

        :param str operation: ``read``, ``write``, ``create`` or ``unlink``
        :return: as Odoo's: ``None``, or the forbidden attachments and a
            function that makes their error
        """
        cache, res_model = self.env.cache, self._fields["res_model"]
        unread = list(cache.get_missing_ids(self, res_model))
        result = super(
            IrAttachment, self.with_context(prefetch_fields=False),
        )._check_access(operation)
        cache.invalidate([(res_model, unread)])
        if operation != "read" or self.env.su or not self:
            return result
        forbidden = self._ic_unfinished_job_files()
        if not forbidden:
            return result
        if result:
            return result[0] | forbidden, result[1]

        def error():
            """The error for the files of jobs not done."""
            return self.env["ir.rule"]._make_access_error("read", forbidden)

        return forbidden, error

    @api.model
    def _search(self, domain, offset=0, limit=None, order=None):
        """Leave out the files of jobs not done for anyone but the superuser.

        Odoo 18 reads an attachment's stored fields through ``_search``
        (``BaseModel.fetch``) and filters it there by the linked record,
        where Odoo 19 asks :meth:`_check_access` of each attachment: the
        same files :meth:`_ic_unfinished_job_files` names are left out
        here, so RPC, Mail's zip and a copy are refused their bytes as in
        19, with the AccessError ``fetch`` raises for what it could not
        read.

        :return: as Odoo's: the query of the attachments found
        """
        if not self.env.su:
            unfinished = self.env["cloud.job"].sudo()._search([
                ("job_type_id.code", "in", list(JOB_FILE_JOBS)),
                ("state", "!=", "done"),
            ])
            domain = expression.AND([domain, [
                "|", ("res_model", "!=", "cloud.job"), ("res_id", "not in", unfinished),
            ]])
        return super()._search(domain, offset, limit, order)

    def _ic_unfinished_job_files(self):
        """Return those of these attachments whose job, of a file, is not done.

        The jobs of :data:`JOB_FILE_JOBS` only; searched for in the
        database as the superuser.

        :rtype: ir.attachment recordset
        """
        unfinished = self.env["cloud.job"].sudo()._search([
            ("job_type_id.code", "in", list(JOB_FILE_JOBS)),
            ("state", "!=", "done"),
        ])
        return self.browse(self.sudo().search([
            ("id", "in", self.ids),
            ("res_model", "=", "cloud.job"),
            ("res_id", "in", unfinished),
        ]).ids)

    @api.model
    def _ic_parts_dir(self):
        """Return the directory of the parts, created if missing.

        :rtype: str
        """
        path = os.path.join(self._filestore(), PARTS_DIR)
        Path(path).mkdir(parents=True, exist_ok=True)
        return path

    @api.model
    @contextlib.contextmanager
    def _ic_admission(self):
        """Hold the lock of the admissions of parts while the block runs.

        An exclusive ``flock`` on a file of :data:`PARTS_DIR`, which the
        workers of every process of this filestore share: two downloads
        that measure the room at the same instant are admitted one after
        the other, each seeing the part of the one before
        (``backup_delivery.BackupDeliveryMixin._fetched_part``). The
        removals of parts left behind hold it too, so a part is never
        taken between its creation and its own lock.

        :return: a context manager
        """
        path = os.path.join(self._ic_parts_dir(), _ADMISSION_LOCK)
        with open(path, "ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    @api.model
    @contextlib.contextmanager
    def _ic_part(self, job_id, size, reserve=True):
        """Create a part for an archive of *size* bytes, held while the block runs.

        Its name says how large it will be: from the moment it exists, the
        other downloads count the room it still needs
        (:meth:`_ic_reserved_bytes`). It is opened once, to be created,
        and held with ``flock`` by that file until the block ends, when
        it is removed and closed: a retry or the hourly sweep removes
        only a part no one holds. With *reserve*, its blocks are taken on
        the disk at once (``posix_fallocate``), so no other writer of the
        disk can take them; where the filesystem cannot, the part starts
        empty and its name keeps the count.

        :param int job_id: the job that fetches the archive
        :param int size: the archive's size
        :param bool reserve: whether to take its blocks now
        :return: a context manager yielding the part's path and its file,
            open for writing from its start
        :raise OSError: ``ENOSPC`` or ``EDQUOT`` when the disk has no room
            for it, or what else the disk answers; no part is left
        """
        path = os.path.join(
            self._ic_parts_dir(),
            f"{int(job_id)}-{int(size)}-{secrets.token_hex(4)}",
        )
        fp = open(path, "xb")  # noqa: SIM115 — closed below, or when the block ends
        try:
            fcntl.flock(fp, fcntl.LOCK_EX)
            allocate = getattr(os, "posix_fallocate", None)
            if reserve and size and allocate is not None:
                try:
                    allocate(fp.fileno(), 0, int(size))
                except OSError as exc:
                    if exc.errno not in _NO_FALLOCATE:
                        raise
        except BaseException:
            Path(path).unlink(missing_ok=True)
            fp.close()
            raise
        try:
            yield path, fp
        finally:
            Path(path).unlink(missing_ok=True)
            # Its bytes are no one's: a disk full now loses nothing.
            with contextlib.suppress(OSError):
                fp.close()

    @api.model
    def _ic_drop_parts(self, job_id):
        """Remove the parts of job *job_id* that an attempt before left.

        Called, under the lock of the admissions, when the job starts a
        fetch: the parts of an attempt whose worker died would otherwise
        hold room until the sweep. One still held, by an attempt that
        overlaps this one, is left.

        :param int job_id: the job
        :return: how many were removed
        :rtype: int
        """
        removed = 0
        with os.scandir(self._ic_parts_dir()) as entries:
            for entry in entries:
                match = _PART_NAME.fullmatch(entry.name)
                if match and int(match[1]) == int(job_id) and _remove_unheld(entry.path):
                    removed += 1
        return removed

    @api.model
    def _ic_no_room(self, free, size, reserve):
        """Return why the filestore's disk cannot take an archive, as the log says it.

        A module that extends the panel may override it: a managed panel
        that shares its server's disk with others says it without the
        figures.

        :param int free: the bytes free, less what other parts still need
        :param int size: the archive's size
        :param int reserve: what the disk keeps free
        :rtype: str
        """
        return self.env._(
            "its disk has %(free)s free and the archive needs %(size)s with "
            "%(reserve)s kept free",
            free=size_text(free),
            size=size_text(size),
            reserve=size_text(reserve),
        )

    @api.model
    def _ic_reserved_bytes(self):
        """Return the bytes the parts being written still need.

        For each part, the size its name gives less what it holds. A
        part removed while it is read counts nothing.

        :rtype: int
        """
        total = 0
        with os.scandir(self._ic_parts_dir()) as entries:
            for entry in entries:
                match = _PART_NAME.fullmatch(entry.name)
                if not match:
                    continue
                try:
                    held = entry.stat(follow_symlinks=False).st_size
                except FileNotFoundError:
                    continue
                total += max(int(match[2]) - held, 0)
        return total

    @api.model
    def _ic_links_refusal(self):
        """Return why the filestore cannot publish a part, or None.

        A part becomes its file with a hard link (:meth:`_ic_publish`),
        and nothing is ever written under a file's final name: where the
        filesystem makes none (a FUSE without ``link``, some network
        disks), the panel keeps no backup. Tried on a probe, from
        :data:`PARTS_DIR` to the filestore, before anything is fetched.
        Another failure of the probe is left to the fetch, which meets it
        again.

        :rtype: str | None
        """
        tail = secrets.token_hex(4)
        probe = os.path.join(self._ic_parts_dir(), f".link-probe-{tail}")
        target = os.path.join(self._filestore(), f".incubacloud-link-probe-{tail}")
        try:
            Path(probe).touch(exist_ok=False)
            os.link(probe, target)
        except OSError as exc:
            if exc.errno in _NO_LINK:
                return self.env._(
                    "its filestore's disk makes no hard links (%(error)s)",
                    error=os.strerror(exc.errno),
                )
            return None
        finally:
            Path(target).unlink(missing_ok=True)
            Path(probe).unlink(missing_ok=True)
        return None

    @api.model
    def _ic_create_from_file(self, path, checksum, size, vals):
        """Create an attachment whose file is the finished part at *path*.

        In the core's order: the row without content, then its
        ``store_fname``, ``checksum`` and ``file_size`` written and
        flushed, then the file marked for the garbage collector and
        published (:meth:`_ic_publish`), which never writes over a file
        and syncs it to the disk before the caller commits.

        :param str path: the part, in :data:`PARTS_DIR`, its bytes flushed
        :param str checksum: its SHA-1, in hexadecimal
        :param int size: its size in bytes, under 2 GiB
        :param dict vals: the attachment's other values (``name``,
            ``mimetype``, ``res_model``, ``res_id``), without content
        :return: the attachment
        :raise UserError: when another file has the same SHA-1, or the
            filesystem makes no hard links
        """
        attachment = self.create({**vals, "type": "binary"})
        fname = f"{checksum[:2]}/{checksum}"
        super(BaseIrAttachment, attachment.sudo()).write({
            "store_fname": fname,
            "checksum": checksum,
            "file_size": size,
            "db_datas": False,
        })
        # Before the filestore is touched: the garbage collector then
        # waits for this transaction (``_set_attachment_data``).
        attachment.flush_recordset(["store_fname", "checksum", "file_size"])
        self._mark_for_gc(fname)
        self._ic_publish(path, self._full_path(fname))
        return attachment

    @api.model
    def _ic_publish(self, path, full_path):
        """Make the file at *path* the filestore's file *full_path*, on the disk.

        With ``os.link``, which never writes over a file: one there
        already, however it came there, is compared to *path* to its last
        byte, and used when it holds the same bytes. Either way the file
        and its directory are synced to the disk (``fsync``) before this
        returns: the archive on the server is removed once the caller
        commits, and a crash of the host then must not lose its only
        copy. Where the filesystem makes no hard links, nothing is
        written under *full_path*: the delivery fails, saying so. The
        caller has marked *full_path* for the garbage collector.

        :param str path: the finished file, on the filestore's disk
        :param str full_path: where the filestore keeps it
        :raise UserError: when another file has the same SHA-1, or the
            filesystem makes no hard links
        :raise OSError: when the link cannot be made for another reason
        """
        directory = Path(full_path).parent
        directory.mkdir(parents=True, exist_ok=True)
        try:
            os.link(path, full_path)
        except FileExistsError:
            if not _same_file(path, full_path):
                raise UserError(
                    self.env._("The attachment collides with an existing file.")
                ) from None
        except OSError as exc:
            if exc.errno not in _NO_LINK:
                raise
            raise UserError(self.env._(
                "The panel cannot keep this file: its filestore's disk makes "
                "no hard links (%(error)s). Nothing was kept.",
                error=os.strerror(exc.errno),
            )) from None
        _sync(full_path)
        _sync(str(directory), directory=True)
        _sync(str(directory.parent), directory=True)

    @api.model
    def _ic_ended_jobs(self, job_ids):
        """Return those of *job_ids* whose job ended, or no longer exists.

        :param set job_ids: ids of ``cloud.job``
        :rtype: set
        """
        Job = self.env["cloud.job"].sudo()
        jobs = Job.browse(job_ids).exists()
        live = {job.id for job in jobs if job.state not in Job._terminal_states}
        return set(job_ids) - live

    @api.model
    def _ic_sweep_parts(self):
        """Remove the parts no one holds whose job ended or that went stale.

        A part's job is in its name: once that job is done, failed,
        cancelled or deleted, its part is what a worker that died left
        behind. A part of a job still running is removed only when it
        went unwritten for :data:`PART_STALE_S` seconds. Either way only
        a part no one holds is removed (:func:`_remove_unheld`), under
        the lock of the admissions. Called by the hourly cleanup of
        backup attachments.

        :return: how many were removed
        :rtype: int
        """
        removed = 0
        stale = time.time() - PART_STALE_S
        with self._ic_admission():
            parts = []
            with os.scandir(self._ic_parts_dir()) as entries:
                for entry in entries:
                    match = _PART_NAME.fullmatch(entry.name)
                    if not match:
                        continue
                    try:
                        mtime = entry.stat(follow_symlinks=False).st_mtime
                    except FileNotFoundError:
                        continue
                    parts.append((entry.path, int(match[1]), mtime))
            ended = self._ic_ended_jobs({job for _path, job, _mtime in parts if job})
            for path, job, mtime in parts:
                if (job in ended or mtime < stale) and _remove_unheld(path):
                    removed += 1
        return removed
