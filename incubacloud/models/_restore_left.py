"""What a restore that failed left in the database's place, and what it says.

``restore.sh restore-db`` and ``backup_restore.sh`` end a load that failed
with a line that says which database is there now (their headers say what
each state is). The words for the person are here, in their language, the
same for both restores; the script's own line, with Odoo's or PostgreSQL's
error, stays in the step's log. And why ``restore.sh`` did not keep a database
that was loaded: not whole, or not checked (``_load_refusal``).
"""
import re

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

#: What ``restore.sh`` writes before why it refused a load, and before each
#: statement that failed in it, with its error after a colon.
_REFUSED_MARK = "[incubacloud] load refused: "
_FAILED_MARK = "[incubacloud] load failed: "

#: A statement's name in that line: up to a colon outside its quotes.
_FAILED_NAME_RE = re.compile(r'((?:"[^"]*"|[^":])*)(?:: |$)')

#: The statements the error names, and the characters it takes of each.
_NAMES_SHOWN = 10
_NAME_LENGTH = 200


def _failed_name(line):
    """Return the name of a statement that failed, as the error shows it.

    It comes from the archive, a file of somebody else's: one line, without
    control characters, and cut.

    :param str line: what follows ``_FAILED_MARK``
    :rtype: str
    """
    match = _FAILED_NAME_RE.match(line)
    name = match.group(1) if match else line
    return "".join(c for c in name if c.isprintable())[:_NAME_LENGTH]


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

    def _load_refusal(self, step):
        """Return why ``restore.sh`` did not keep what it loaded, and what to do.

        The server's disk first, whatever else it found. The statements that
        failed are the archive's words: shown as text, never as HTML.

        :param dict step: what the step answered, or None
        :return: the translated text, or None when the script refused nothing
        :rtype: str | None
        """
        lines = [
            line.strip()
            for line in ((step or {}).get("stdout") or "").splitlines()
        ]
        refused = [
            line[len(_REFUSED_MARK):] for line in lines
            if line.startswith(_REFUSED_MARK)
        ]
        if not refused:
            return None
        found = dict(part.partition("=")[::2] for part in refused[-1].split("; "))
        if found.get("disk") == "full":
            return _(
                "The server's disk filled up while the backup was loading, and"
                " not all of it could be loaded. Free up space on the server or"
                " enlarge its disk, then restore again."
            )
        if found.get("odoo") == "none":
            return _(
                "The backup was loaded, but it holds no Odoo database that can"
                " be used: its table of modules (ir_module_module) is missing"
                " or empty. Make the backup again at its source, then restore"
                " it."
            )
        if "unread" in (found.get("log"), found.get("odoo")):
            return _(
                "It could not be checked that the backup was loaded whole, so"
                " none of it was kept. Restore again."
            )
        names = [
            _failed_name(line[len(_FAILED_MARK):]) for line in lines
            if line.startswith(_FAILED_MARK)
        ]
        said = self._failed_statements_text(names, int(found.get("failed") or 0))
        extensions = [
            name.rpartition(" ")[2] for name in names
            if name.startswith("CREATE EXTENSION ")
        ]
        if extensions:
            said += " " + _(
                "This server could not create the extensions %(extensions)s. If"
                " the database does not use them, remove them at its source"
                " (DROP EXTENSION) and make the backup again. If it does use"
                " them, it cannot be restored here.",
                extensions=", ".join(dict.fromkeys(extensions)),
            )
        return said

    def _failed_statements_text(self, names, failed):
        """Return that the archive was not loaded whole, naming what failed.

        :param list names: the statements the script named, one each
        :param int failed: how many failed, those without a name included
        :return: the translated text
        :rtype: str
        """
        shown = list(dict.fromkeys(names))[:_NAMES_SHOWN]
        if not shown:
            return _(
                "The backup could not be loaded whole on this database server,"
                " so none of it was kept. The same file will fail again: fix"
                " this at its source and make the backup again."
            )
        listed = ", ".join(shown)
        more = failed - sum(name in shown for name in names)
        if more > 0:
            listed = _("%(names)s and %(more)s more", names=listed, more=more)
        return _(
            "The backup could not be loaded whole on this database server, so"
            " none of it was kept. Statements that failed: %(names)s. The same"
            " file will fail again: fix this at its source and make the backup"
            " again.",
            names=listed,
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
