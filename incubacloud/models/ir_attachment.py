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
"""
import filecmp
import os
import re
import secrets
import time
from pathlib import Path

from odoo import api, models
from odoo.exceptions import UserError

from odoo.addons.base.models.ir_attachment import IrAttachment as BaseIrAttachment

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
    def _ic_part_path(self, job_id, size):
        """Create an empty part for an archive of *size* bytes; return its path.

        Its name says how large it will be: from the moment it exists, the
        other downloads count the room it still needs
        (:meth:`_ic_reserved_bytes`).

        :param int job_id: the job that fetches the archive
        :param int size: the archive's size
        :rtype: str
        """
        path = os.path.join(
            self._ic_parts_dir(),
            f"{int(job_id)}-{int(size)}-{secrets.token_hex(4)}",
        )
        with open(path, "xb"):
            pass
        return path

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
        full_path = self._full_path(fname)
        Path(full_path).parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(path, full_path)
        except FileExistsError:
            if not filecmp.cmp(path, full_path, shallow=False):
                raise UserError(
                    self.env._("The attachment collides with an existing file.")
                ) from None
        return attachment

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
