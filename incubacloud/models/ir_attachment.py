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

A file is published only where none is (``os.link``), never written over:
the core's own writer (``_file_write``) is overridden to do the same, so
neither can truncate a file the other published (9-dec-2026).
"""
import contextlib
import errno
import fcntl
import os
import re
import secrets
import time
from pathlib import Path

from odoo import api, models
from odoo.exceptions import UserError

from odoo.addons.base.models.ir_attachment import IrAttachment as BaseIrAttachment

from .backup_delivery import size_text

#: The directory of the filestore the parts are written in: on the same
#: disk as the files they become, so publishing one is a link.
PARTS_DIR = "incubacloud-parts"

#: How long a part may go unwritten before the hourly cleanup removes it,
#: in seconds. A part being written grows every few seconds, and no job
#: lasts this long; one older was left by a worker that died.
PART_STALE_S = 6 * 3600

#: A part's name: the job, the size it will have, and a random tail, so
#: the room still owed to it can be read from the directory alone.
_PART_NAME = re.compile(r"(\d+)-(\d+)-[0-9a-f]{8}")

#: The file the admissions of parts lock, one at a time, in
#: :data:`PARTS_DIR` (``_ic_admission``). Its name is not a part's.
_ADMISSION_LOCK = ".admission.lock"

#: How many bytes the comparison of two files reads at a time.
_COMPARE_BLOCK = 1024 * 1024

#: What ``os.link`` raises where the filesystem has no hard links: the
#: core's writer is then used as it is (``_file_write``).
_NO_LINK = frozenset({errno.EPERM, errno.EXDEV, errno.EOPNOTSUPP, errno.ENOTSUP})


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


class IrAttachment(models.Model):
    """Attachments stored from a file of the filestore's disk."""

    _inherit = "ir.attachment"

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
        (``backup_delivery.BackupDeliveryMixin._fetched_part``).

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
    def _ic_part_path(self, job_id, size, reserve=True):
        """Create a part for an archive of *size* bytes; return its path.

        Its name says how large it will be: from the moment it exists, the
        other downloads count the room it still needs
        (:meth:`_ic_reserved_bytes`). With *reserve*, its blocks are
        taken on the disk at once (``posix_fallocate``), so no other
        writer of the disk can take them; where the filesystem cannot,
        the part starts empty and its name keeps the count.

        :param int job_id: the job that fetches the archive
        :param int size: the archive's size
        :param bool reserve: whether to take its blocks now
        :rtype: str
        :raise OSError: ``ENOSPC`` when the disk has no room for it; no
            part is left
        """
        path = os.path.join(
            self._ic_parts_dir(),
            f"{int(job_id)}-{int(size)}-{secrets.token_hex(4)}",
        )
        with open(path, "xb") as fp:
            if not (reserve and size):
                return path
            try:
                os.posix_fallocate(fp.fileno(), 0, int(size))
            except OSError as exc:
                if exc.errno != errno.ENOSPC:
                    return path
                fp.close()
                Path(path).unlink(missing_ok=True)
                raise
        return path

    @api.model
    def _ic_drop_parts(self, job_id):
        """Remove the parts of job *job_id* that an attempt before left.

        Called when the job starts a fetch: the parts of an attempt whose
        worker died would otherwise hold room until the sweep.

        :param int job_id: the job
        :return: how many were removed
        :rtype: int
        """
        removed = 0
        with os.scandir(self._ic_parts_dir()) as entries:
            for entry in entries:
                match = _PART_NAME.fullmatch(entry.name)
                if not match or int(match[1]) != int(job_id):
                    continue
                with contextlib.suppress(FileNotFoundError):
                    Path(entry.path).unlink()
                    removed += 1
        return removed

    @api.model
    def _ic_no_room(self, free, size, reserve):
        """Return why the filestore's disk cannot take an archive, as the log says it.

        A tenant's panel shares its server's disk with others, and says it
        without the figures (``incubacloud_tenant``).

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
    def _ic_create_from_file(self, path, checksum, size, vals):
        """Create an attachment whose file is the finished part at *path*.

        In the core's order: the row without content, then its
        ``store_fname``, ``checksum`` and ``file_size`` written and
        flushed, then the file marked for the garbage collector and
        published with ``os.link``, which never writes over a file. When
        the file is there already, the two are compared block by block:
        the same content is used as it is; another fails as the core
        fails on a SHA-1 collision.

        :param str path: the part, in :data:`PARTS_DIR`
        :param str checksum: its SHA-1, in hexadecimal
        :param int size: its size in bytes, under 2 GiB
        :param dict vals: the attachment's other values (``name``,
            ``mimetype``, ``res_model``, ``res_id``), without content
        :return: the attachment
        :raise UserError: when another file has the same SHA-1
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
        """Make the file at *path* the filestore's file *full_path*.

        With ``os.link``, which never writes over a file: a file that is
        there already is compared to *path* to its last byte, and used
        when it holds the same bytes. The caller has marked *full_path*
        for the garbage collector.

        :param str path: the finished file, on the filestore's disk
        :param str full_path: where the filestore keeps it
        :raise UserError: when another file has the same SHA-1
        :raise OSError: when the link cannot be made
        """
        Path(full_path).parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(path, full_path)
        except FileExistsError:
            if not _same_file(path, full_path):
                raise UserError(
                    self.env._("The attachment collides with an existing file.")
                ) from None

    @api.model
    def _file_write(self, bin_value, checksum):
        """Write *bin_value* into the filestore as the core does, never over a file.

        The core checks that the file is not there, then opens it with
        ``wb``. A file published between the two (:meth:`_ic_publish`, or
        another worker's write of the same bytes) would be emptied and
        written again, and a write cut then would leave a committed
        attachment truncated. Here the bytes go to a part of the
        filestore's disk and the part is published with a link: a file is
        never there half written, and one that is there is compared, not
        written over. Elsewhere than in the filestore, or where the
        filesystem has no hard links, the core's writer runs as it is.

        :param bytes bin_value: the content
        :param str checksum: its SHA-1, in hexadecimal
        :return: the file's name in the filestore
        :rtype: str
        :raise UserError: when another file has the same SHA-1
        """
        if self._storage() != "file":
            return super()._file_write(bin_value, checksum)
        fname, full_path = self._get_path(bin_value, checksum)
        if Path(full_path).exists():
            return fname
        self._mark_for_gc(fname)
        part = self._ic_part_path(0, len(bin_value), reserve=False)
        try:
            Path(part).write_bytes(bin_value)
            self._ic_publish(part, full_path)
        except OSError as exc:
            if exc.errno not in _NO_LINK:
                raise
            return super()._file_write(bin_value, checksum)
        finally:
            Path(part).unlink(missing_ok=True)
        return fname

    @api.model
    def _ic_sweep_parts(self):
        """Remove the parts unwritten for :data:`PART_STALE_S` seconds.

        What a worker that died while it fetched left behind. Called by
        the hourly cleanup of backup attachments.

        :return: how many were removed
        :rtype: int
        """
        removed = 0
        stale = time.time() - PART_STALE_S
        with os.scandir(self._ic_parts_dir()) as entries:
            for entry in entries:
                if not _PART_NAME.fullmatch(entry.name):
                    continue
                try:
                    if entry.stat(follow_symlinks=False).st_mtime >= stale:
                        continue
                    Path(entry.path).unlink()
                except FileNotFoundError:
                    continue
                removed += 1
        return removed
