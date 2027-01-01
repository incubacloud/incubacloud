"""What a restore that failed left in the database's place, and what it says.

``restore.sh restore-db`` and ``backup_restore.sh`` end a load that failed
with a line that says which database is there now (their headers say what
each state is). The words for the person are here, in their language, the
same for both restores; the script's own line, with Odoo's or PostgreSQL's
error, stays in the step's log.
"""
from odoo import _

from .backup_create_executor import backup_taken_first

#: The cap of the steps of a restore that grow with the size of what it
#: restores, in seconds: the load of the database, and the steps before it
#: that a stop can still cut (the download of the archive, its reading, the
#: restore of a backup from its store). Six hours, as the rebuild's test of a
#: copy of it (``BOOT_TEST_CAP_S``), the longest a step is given: past the
#: hour a step has by default a large database is still loading, and cut
#: there the instance is left without one every time. Well under the day
#: after which a handed-over archive is swept (``HANDOFF_SWEEP``). Not the
#: update of the modules after the load: from the load on a stop is refused,
#: and a hung update would hold the job for as long as its cap.
DATABASE_LOAD_CAP_S = 6 * 3600

#: The step of a restore that loaded its database and started Odoo on it:
#: the daily copy of the instance's backup container, which waited for it
#: (``cloud_instance.backup_restore_gate``), may run.
LABEL_LET_COPY_RUN = "Let the daily copy run"

#: What the scripts write before the state.
_LEFT_MARK = "[incubacloud] left: "


class RestoreLeftMixin:
    """For the executors of the two restores of a copy."""

    def _left_by(self, step):
        """Return what the script said is in the database's place.

        :param dict step: what the step answered, or None
        :return: ``"none"``, ``"intact"``, ``"unknown"``, or None when it
            said nothing
        :rtype: str | None
        """
        said = [
            line.strip()[len(_LEFT_MARK):]
            for line in ((step or {}).get("stdout") or "").splitlines()
            if line.strip().startswith(_LEFT_MARK)
        ]
        return said[-1] if said else None

    def _left_text(self, left):
        """Return what a failed restore left, and what to do about it.

        :param str left: a state of :meth:`_left_by`; any other than
            ``"none"`` and ``"intact"`` is worded as not known
        :return: the translated text
        :rtype: str
        """
        if left == "none":
            return _(
                "The restore failed once the instance's database had been"
                " replaced: the instance was left without a database, with"
                " Odoo stopped. Restore again."
            )
        if left == "intact":
            return _(
                "The restore failed before the instance's database was"
                " replaced: the instance keeps the database it had. Odoo was"
                " left stopped: start the instance."
            )
        return _(
            "The restore failed, and what it left in the database's place"
            " could not be read. Odoo was left stopped: do not start the"
            " instance; restore again."
        )

    def _say_backup_taken_first(self):
        """Say where the database a failed restore replaced is, on a production.

        The backup its chain took before it (``backup_taken_first``); says
        nothing when there is none, or outside production, whose copies are
        not the instance's backups.
        """
        if self._inst().environment != "production":
            return
        backup = backup_taken_first(self.job)
        if backup:
            self._sys(_(
                "The backup taken before this restore (job %(job)s) holds the"
                " database as it was: restore it from the Backups tab.",
                job=backup.id,
            ))
