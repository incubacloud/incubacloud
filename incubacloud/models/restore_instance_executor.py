import asyncio
import logging
import os
import posixpath
import re
import shlex
import tempfile
import time
from contextlib import aclosing, suppress
from pathlib import Path
from urllib.parse import urlsplit

from ..net.outbound import OutboundError
from ..net.restore_source import (
    ALLOWED_SCHEMES,
    curl_resolve_argument,
    curl_url,
)
from ..net.restore_source import validate as validate_restore_url
from ..restore_space import (
    STAGING_ROOT,
    described,
    disks_command,
    in_gib,
    largest_archive,
    parse_disks,
    parse_free,
    room_refusal,
)
from ..restore_staging import is_staged_upload
from ._concurrency import is_concurrency_error
from ._odoo_versions import headless_flag, script_env
from .backup_create_executor import failed_backup_note
from .backup_delivery import GENERATION_RE, download_container
from .abstract_executor import (
    COMPOSE_OP_EXIT_UNCHECKED,
    STAGING_JOB_DIR_PREFIX,
    UPDATE_RESTORED_MODULES_LABEL,
    AbstractSSHExecutor,
    JobRefused,
    handoff_archive_path,
    handoff_dir,
    handoff_sweep,
    is_connection_cut,
    same_chain,
    sql_escape_literal,
)
from .cloud_instance import RESTORE_MARK
from .cloud_restore_upload_grant import SAFE_UPLOAD_NAME
from .move_steps_executor import parse_fingerprint
from .password_utils import merge_secret_key_lines
from ._admin_password import LABEL_ADMIN_PASSWORD, AdminPasswordMixin
from ._restore_left import (
    DATABASE_LOAD_CAP_S,
    LABEL_LET_COPY_RUN,
    RestoreLeftMixin,
)
from .secret_key_escrow import SecretKeyEscrowMixin
from .transport import RELAY_CHUNK, CommandResult

_logger = logging.getLogger(__name__)


def _curl_quoted(value):
    """Return *value* as a quoted string of a curl config file.

    ``\\``, ``"`` and line breaks escaped: curl has read a config file
    that way in every release a host may carry.

    :param str value: the option's value
    :rtype: str
    """
    escaped = (
        value.replace("\\", "\\\\").replace('"', '\\"')
        .replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _curl_config(login, password):
    """Return the curl config file that logs a download in.

    One ``user`` line, its value a quoted string (``_curl_quoted``). A
    netrc file would not do: quoted tokens came with curl 7.84, and
    Ubuntu 22.04 ships 7.81, which read the quotes as part of the
    password (28-oct-2026). curl splits the value at its first colon, so
    the login must not hold one (``restore_from_url`` refuses it).

    :param str login: the user name
    :param str password: the password, possibly empty
    :rtype: str
    """
    return f"user = {_curl_quoted(f'{login}:{password}')}\n"


def _curl_url_config(url):
    """Return the curl config line that names the link to download.

    In the config file, never in the command line: a presigned link's
    signature, or a share link's token, downloads the archive by itself,
    and ``ps`` shows a command line to every account of the host.

    :param str url: the link, as ``curl_url`` rebuilt it
    :rtype: str
    """
    return f"url = {_curl_quoted(url)}\n"


#: Exit statuses of a download that hit its size limit: curl's own
#: (``--max-filesize``, 63), and what a write past the shell's file size
#: limit ends with (curl's write error, 23).
_DOWNLOAD_TOO_LARGE = (63, 23)

#: The step that drops the instance's database (``--force``) and loads
#: the dump in its place: stopped there, the database is left empty or
#: half loaded, where a load left alone ran on to its end. From it on a
#: stop is refused (``_no_return_from``).
_LABEL_RESTORE_DB = "Restore database"

#: The step that neutralizes a copy again after its modules were updated.
LABEL_NEUTRALIZE_AGAIN = "Neutralize again after the update"

#: The exit of ``restore.sh restore-db`` when a copy failed to load or to
#: neutralize, or when what was loaded is not the archive's database, whole
#: (``_load_refusal``): the script dropped what the load put in the
#: database's place, or could not, and says which database is there
#: (``_left_by``), which is the job's error, and why in its last line
#: (``_SCRIPT_ERROR_MARK``). Of a move, nothing is dropped.
_EXIT_COPY_LOAD_FAILED = 76

#: What a script's error line begins with (``lib/common.sh``).
_SCRIPT_ERROR_MARK = "[incubacloud] ERROR: "

#: How long a move's restore waits for its server once it cannot reach it
#: while a step runs there, in seconds, instead of
#: ``DETACHED_CONTACT_GRACE_S`` (12-nov-2026, Fable's review of phase 3):
#: the instance is down on its old server while it waits, and the move's
#: rollback starts only once it failed. Two minutes still ride out a
#: short cut of the network.
MOVE_CONTACT_GRACE_S = 120

#: What every step marked ``detached`` of a restore runs with: apart on the
#: server, the run stopped when it fails.
_APART = {"stop_on_failure": True, "detached": True}

#: How many times a relay between two servers that was cut goes on from
#: where it stopped before the restore fails (8-dec-2026): each time both
#: connections are opened again, and the piece being written when it was
#: cut is written again. Three tries in all, as the plan has it: the third
#: cut fails the restore (9-dec-2026: 3 gave four).
RELAY_RESUMES = 2

#: How long the relay waits before it goes on after a cut, in seconds,
#: times the resumes so far: 5 s, then 10 s (9-dec-2026: a server that
#: refused the connection, its ``sshd`` restarting, had every resume spent
#: within milliseconds).
RELAY_RESUME_WAIT_S = 5

#: The step that brings the archive of a restore from a link.
_LABEL_DOWNLOAD = "Download the archive"

#: The step that checks the archive on this host before anything is done
#: with it: between two servers, what arrived first (``_arrived_check``).
_LABEL_VERIFY_FILE = "Verify backup file"

#: The first step of a restore that brings its archive from another
#: server: the relay, which the panel runs itself (``in_panel``,
#: ``_relay_step``) and which parks like any step (16-dec-2026). Read by
#: the breakdown of a move's cut (``move_cutover_executor``).
LABEL_RELAY = "Bring the backup from the other server"

#: Bytes in a MiB, for the relay's measure line.
_MIB = 1024 * 1024

#: The exit of «Verify backup file» when what arrived from another server
#: is not, in size or SHA-256, what was read there (16-dec-2026). Free
#: among ``restore.sh``'s (76, 77) and ``detached_step.sh``'s (73 to 79).
#: Only a difference found says it: a ``stat`` or a ``sha256sum`` that
#: could not read the file exits 1.
_EXIT_RELAYED_DIFFERS = 72

#: The exit of ``restore.sh verify-file`` on an archive the loader could not
#: load, read to its end before Odoo stops and the database is dropped. The
#: script names why (``_archive_refusal``) after ``_ARCHIVE_REFUSED_MARK``.
_EXIT_ARCHIVE_REFUSED = 71
_ARCHIVE_REFUSED_MARK = "[incubacloud] archive refused: "


def _relay_gave_up(name):
    """Return why a relay from *name* failed: its cuts used up the resumes.

    :param str name: the server the archive is relayed from
    :rtype: str
    """
    return (
        f"The transfer from {name} was cut {RELAY_RESUMES + 1} times: not"
        f" restored. The backup stays on {name}; run the restore again."
    )


def _arrived_check(part, archive, size, digest, said):
    """Return the shell that checks what a relay brought, then puts it in place.

    Run ahead of ``restore.sh verify-file`` in «Verify backup file», apart
    on the server like it, not in the panel's request (16-dec-2026): the
    ``sha256sum`` of a large archive took that request's time. Its size
    and SHA-256 must be those read on the source's server before it was
    sent; only then is it renamed to *archive*, and *said* printed. A
    difference exits ``_EXIT_RELAYED_DIFFERS``; a file that could not be
    read, or renamed, exits 1. A failure leaves the part where it is, for
    the job's directory to take with it.

    :param str part: where the relay wrote it
    :param str archive: where the restore reads it
    :param int size: its size on the source's server, in bytes
    :param str digest: its SHA-256 there, 64 hexadecimal digits
    :param str said: the line printed once it is in place
    :rtype: str
    """
    quoted_part, quoted_archive = shlex.quote(part), shlex.quote(archive)
    return (
        f"s=$(stat -c %s -- {quoted_part})"
        f" && d=$(sha256sum -- {quoted_part}) || exit 1"
        f'; [ "$s" = {int(size)} ] && [ "${{d%% *}}" = {shlex.quote(digest)} ]'
        f" || exit {_EXIT_RELAYED_DIFFERS}"
        f"; mv -f -- {quoted_part} {quoted_archive} || exit 1"
        f"; echo {shlex.quote(said)}"
    )


def _relay_cut(exc):
    """Whether *exc* cut a relay between two servers, worth going on from.

    A connection lost, refused or timed out, an SFTP session asked for
    while its connection closed (``is_transient_connection_error``), or
    an SFTP session that lost its connection (``is_connection_cut``);
    never a server's refusal of
    a file, which a second try would meet again.

    :param Exception exc: what the relay raised
    :rtype: bool
    """
    return is_connection_cut(exc)


def _relay_stopped(exc):
    """Whether *exc*, raised by a relay, stands in for a stop of the job.

    The clean-up of a connection that hangs can raise a cut in place of
    the ``CancelledError`` of a stop. From Python 3.11 on the task says
    whether it is being cancelled (``Task.cancelling``), and that alone
    is read. Python 3.10 has no such method: there the ``CancelledError``
    is looked for in the cut's chain of causes and contexts, never below
    a timeout, as ``asyncio.wait_for`` raises every timeout from a
    ``CancelledError`` of its own (9-dec-2026, Fable: a connection that
    timed out became a stop nobody asked for).

    :param Exception exc: what the relay raised
    :rtype: bool
    """
    cancelling = getattr(asyncio.current_task(), "cancelling", None)
    if cancelling is not None:
        return bool(cancelling())
    seen, chain = set(), [exc]
    while chain:
        link = chain.pop()
        if link is None or id(link) in seen:
            continue
        if isinstance(link, asyncio.CancelledError):
            return True
        seen.add(id(link))
        if not isinstance(link, (TimeoutError, asyncio.TimeoutError)):
            chain += [link.__cause__, link.__context__]
    return False


#: What ``sha256sum`` prints for a file: 64 lowercase hexadecimal digits.
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _sha256_of(result):
    """Return the digest a ``sha256sum`` printed, or None.

    Read on the output's last line, which ``sha256sum`` writes last: what a
    server prints before it (a shell's banner) is not the digest. Only 64
    hexadecimal digits are one.

    :param result: the ``CommandResult`` of ``sha256sum -- <file>``
    :rtype: str or None
    """
    lines = (result.stdout or "").strip().splitlines()
    found = lines[-1].split()[:1] if lines else []
    if result.exit_status != 0 or not found or not _SHA256.fullmatch(found[0]):
        return None
    return found[0]


def rsync_path(instance_id):
    """Return where an ``rsync`` restore of an instance takes its archive.

    One path per instance, fixed before any job exists, and never one the
    caller names: whoever asks for the restore copies the archive there
    as the host's SSH account, and the restore reads no other file. On
    the disk every restore lands its archive on
    (``restore_space.STAGING_ROOT``), not in a ``/tmp`` that may be a
    small tmpfs.

    :param int instance_id: the instance restored
    :rtype: str
    """
    return f"{STAGING_ROOT}/incubacloud-restore-{int(instance_id)}.zip"


def _where_its_name_says(path):
    """Return a shell test that *path* exists and resolves to itself.

    No link on the way to it, nor at its end: what is moved is the file
    its name says, inside the directory its name says.

    :param str path: an absolute path without a trailing slash
    :rtype: str
    """
    quoted = shlex.quote(path)
    return f'[ "$(realpath -e -- {quoted})" = {quoted} ]'


def _take_upload(granted, received, local):
    """Return the shell that takes an uploaded archive as a copy of its own.

    The file is first linked out of the grant's directory, under
    *received* (a hard link: the job's directory is on the same disk),
    and an empty file then renamed over its name there, in one step: the
    name is then this job's, and the grant's directory never lacks it. A
    session of the key held open since before would otherwise find the
    name free, and rsync makes a directory of it for any number of files
    (``restore_door.sh``); with an empty file there it refuses a second
    one, and what it writes in place of the first stays one file, under
    the key's limit (18-nov-2026). Only a regular file is read — a pipe
    would hold the copy forever. Then it is copied to *local*, a file no
    other name leads to, and the linked one removed. The key stays open
    until its revocation runs, after the restore, and a hard link sent
    beside the archive still names the linked file: whatever is written
    through it, in place, never reaches the copy, whose digest is the one
    checked (``_check_upload_digest``). A copy that fails leaves the
    linked file at *local*, to be given back over the empty one.

    :param str granted: the archive in the grant's directory
    :param str received: where it is linked, in the job's directory
    :param str local: the copy restored, in the job's directory
    :rtype: str
    """
    src, moved, dst = (shlex.quote(p) for p in (granted, received, local))
    empty = shlex.quote(posixpath.join(posixpath.dirname(granted), ".taken.XXXXXX"))
    return (
        f"{_where_its_name_says(granted)}"
        f" && ln -T -- {src} {moved}"
        f" && test -f {moved} && ! test -L {moved}"
        f" && e=$(mktemp -- {empty})"
        f' && {{ mv -fT -- "$e" {src} || {{ rm -f -- "$e"; false; }}; }}'
        f" && {{ cp --reflink=auto -- {moved} {dst}"
        f" || {{ rm -f -- {dst}; mv -fT -- {moved} {dst}; false; }}; }}"
        f" && rm -f -- {moved}"
    )


class RestoreInstanceExecutor(
    AdminPasswordMixin, RestoreLeftMixin, SecretKeyEscrowMixin,
    AbstractSSHExecutor,
):
    """Restore a doodba instance database from a .zip backup.

    Payload:
        mode: 'browser' | 'from_job' | 'from_host' | 'rsync' — where the
            zip comes from. ``from_host`` consumes the archive a chained
            ``backup_download`` with ``handoff='host'`` handed over on
            its host, in a directory of its own (``handoff_dir``): same
            host → the archive is restored in place and the directory
            removed, nothing crosses the wire; different host → it is
            relayed source host → this host piece by piece through the
            panel's memory, never its disk nor an ``ir.attachment``, by
            the plan's first step, which parks (``_relay_step``), and the
            directory removed on the source once the restore succeeded. A failed restore leaves it
            for the next attempt; a restore that will not run any more —
            cancelled while it waited, or left behind by its chain — has
            a hidden job of the download's host remove it
            (``discard_handoff``); one a day old is swept, daily and when
            a handoff or a restore from one starts. ``from_job`` (the
            attachment relay) stays for operator-facing flows and old
            queued jobs.
            ``rsync`` takes ``/var/tmp/incubacloud-restore-<instance id>.zip``:
            a path agreed before the job exists, where whoever runs the
            restore copied the archive themselves as the host's SSH
            account. Any account could have created that path first, so
            only a regular file of this account's is taken from there,
            into the job's own directory, as ``ssh_upload`` takes its
            archive; a restore that does not get to its end gives it
            back.
        local_path / source_job_id: source, per mode
        neutralize: run ``click-odoo-restoredb --neutralize`` so the
            restored copy comes up with scheduled actions and outgoing
            mail disabled and the test banner on. Callers that copy a
            production database into another instance (clone to staging,
            refresh from production) set it; a host move must not, since
            that is the same production instance changing machines. On an
            instance other than production it is on whatever the payload
            says, a move's restore aside (``_neutralizes``). On a
            staging, the placeholder server the neutralization inserts is
            then removed, so mail falls back to the stack's MailHog
            instead of failing; the real servers stay archived. A copy
            that fails to load or to neutralize, neutralized or not, is not
            left under the instance's name: the script drops it and says so
            (``_left_by``), and one to neutralize whose load never ended is
            dropped from here (``_drop_copy_left_unfinished``). The instance
            is then left stopped without a database.
        reset_base_url: write this instance's own domain as
            ``web.base.url`` (a copy comes up with Odoo's localhost one:
            the address does not travel in the dump), and drop
            the ``web.base.url.freeze`` of another address. Skipped when
            the instance has no domain — writing an empty parameter would
            be worse than leaving the inherited one. Unsaid, a copy takes it and a
            move does not (21-dec-2026): the Import dialog's restores
            said nothing, and a production restored from outside kept
            Odoo's ``http://localhost:8069`` in its mail, portal links
            and reports until its next rebuild.
        verify_job: the ``move_fingerprint`` of the move this restore
            belongs to. Between the restore of the database and the
            start of Odoo, the same tables and the filestore are counted
            here and compared with what it counted on the source; any
            difference fails the restore before Odoo starts, and the
            move's cutover never runs.
        share_secret_key: give this instance the encryption keys of the
            instance the data comes from (a refresh from production): the
            restored database was encrypted with them. Odoo is
            recreated at the end, as in every restore, so it reads the
            new file.
        as_move: the archive is this same database changing hosts (a
            move), not a copy of it: it is loaded with ``--move``, so the
            database keeps its ``database.secret`` (the links it signed
            stay valid), ``database.uuid`` and ``web.base.url``. A copy has
            Odoo regenerate the three, the base URL as
            ``http://localhost:8069``. Sessions are not carried: they live
            in the data dir's ``sessions/``, which the archive does not
            hold, so users sign in again on the new host. Only
            ``move_to_host`` sets it, and it is honoured only while the
            instance is moving to this job's host (``_loads_as_move``):
            a restore anyone else queues loads a copy.
    """

    _job_type = "restore_instance"

    #: Its working directory, where every archive it restores is put, on
    #: the disk of :data:`restore_space.STAGING_ROOT` rather than in
    #: ``/tmp``: the archive the size of the database and its files,
    #: copied out of an upload door on the same disk.
    _job_dir_prefix = STAGING_JOB_DIR_PREFIX

    #: Set by ``before_execute`` when the instance takes the keys of the
    #: one whose data it receives; ``get_commands`` then writes them.
    _writes_secret_key = False

    #: ``(url, pin)`` of a ``from_url`` restore, once checked here
    #: (``_checked_link``).
    _link = None

    #: The largest archive a ``from_url`` restore may download, from what
    #: ``before_execute`` measured free on the host (``restore_space``).
    _download_limit = None

    #: Whether the archive is loaded as moved (``_as_move``), decided once
    #: per job, or None before that.
    _moved = None

    #: ``[size, sha256]`` of the archive a relay brings from another
    #: server, as read there by ``before_execute`` (``_relay_measure``);
    #: None before, and for every other restore. «Verify backup file»
    #: checks what arrived against it (``_arrived_check``).
    _relay_expected = None

    #: The furthest a try of the relay went on from, in bytes, over the
    #: job's attempts (``_relay_once``).
    _relay_reached = 0

    #: Attempts in a row whose relay parked without going on from further
    #: than ``_relay_reached`` (``_relay_step``): past ``RELAY_RESUMES`` the
    #: restore fails, as when the cuts use up the resumes within one
    #: attempt. Cleared as a try goes on from further (Codex's review,
    #: 16-dec-2026: cuts that spent the time every attempt would otherwise
    #: park the job for ever).
    _relay_stalls = 0

    #: Bytes this attempt's relay handed on (``_relay_in_budget``), for its
    #: measure line.
    _relay_sent = 0

    #: Whether the daily copy was asked to wait for this restore
    #: (``_hold_daily_copy``).
    _copy_held = False

    #: Set before the steps and read by the end hooks: a job that resumes
    #: from its checkpoint takes them from the attempt that set them.
    #: ``_moved`` too, for whoever closes the job later: a move's rollback
    #: clears the target ``_loads_as_move`` reads.
    _carried = (
        "_download_limit", "_writes_secret_key", "_moved", "_relay_expected",
        "_relay_reached", "_relay_stalls", "_copy_held",
    )

    @property
    def _no_return_from(self):
        """The step a stop must not cut: the load of the database.

        None for a move's restore (``_loads_as_move``): it loads a copy on
        the new host that nothing uses yet, which a rollback removes, the
        source untouched; refusing its stop would only keep the instance
        down until a load nobody wants ends.

        :rtype: str | None
        """
        if self._as_move():
            return None
        return _LABEL_RESTORE_DB

    def _as_move(self):
        """Return whether this job loads its archive as moved, decided once.

        ``_loads_as_move`` the first time it is asked; then what it said,
        which the checkpoint carries (``_moved``): the attempt that resumes
        the job and whoever closes it later decide as the job ran, even
        once a rollback of the move cleared its target.

        :rtype: bool
        """
        if self._moved is None:
            self._moved = self._loads_as_move(self._inst(), self.job.payload or {})
        return self._moved

    def _neutralizes(self):
        """Return whether this restore neutralizes what it loads.

        Every database that reaches an instance other than production is
        neutralized, whatever the payload says (owner's rule,
        21-dec-2026): the Import dialog's restores (a browser upload, an
        upload key, a link) never asked for it, and a ZIP of production
        restored on a staging came up with production's scheduled
        actions and mail servers on. A production is neutralized only
        when its payload asks, and so is a move's restore, on either,
        whose payload never does (``move_to_host``): it loads the
        instance's own database on its new host, not a copy
        (``_as_move``), and a staging keeps what its own holds.

        :rtype: bool
        """
        asked = bool((self.job.payload or {}).get('neutralize'))
        if self._as_move():
            return asked
        return asked or self._inst().environment != 'production'

    def _takes_daily_copy(self):
        """Return whether a daily copy is to wait for this restore.

        Only a production's stack takes one, and a move's restore loads
        into a stack whose ``backup`` is stopped until the cutover.

        :rtype: bool
        """
        return not self._as_move() and self._inst().environment == "production"

    def _mark_command(self, order):
        """Return the command that runs *order* on the mark the copy waits for.

        :param str order: ``touch`` or ``rm -f``
        :rtype: str
        """
        return (
            f"cd {self._inst_dir(self._inst())} && docker compose exec -T"
            f" backup {order} {RESTORE_MARK} </dev/null"
        )

    async def _hold_daily_copy(self, transport):
        """Make the daily copy wait from before the archive is brought.

        Its download and its reading may take hours, Odoo running: a copy
        that began then would still run when the load replaces the database
        and its files, and duplicity ends well on the files it no longer
        finds. ``restore.sh`` touches the mark again as the reading and the
        load begin. Without a backup container running there is nothing to
        hold, and a mark that cannot be laid never fails the restore.

        :param transport: the job's open transport
        """
        if not self._takes_daily_copy():
            return
        self._copy_held = True
        with suppress(Exception):
            await transport.run(self._mark_command("touch"), timeout=120)

    async def _begin_on_host(self, transport):
        """Do what a restore does first on its host, its payload accepted.

        The daily copy waits (``_hold_daily_copy``), then the job's
        directory is made, where the archive is brought.

        :param transport: the job's open transport
        """
        await self._hold_daily_copy(transport)
        await self._ensure_job_dir(transport)

    async def _release_daily_copy(self, results):
        """Let the daily copy run when the restore ended before its load.

        From the load on the mark is ``restore.sh restore-db``'s, which
        removes it when it fails: a load cut off may still run. Through a
        connection of its own, as the run's may be closed. Best effort: a
        mark that stays expires.

        :param dict results: what the steps answered, or None before them
        :raise Exception: only a serialisation failure of the transaction,
            for the job to be run again
        """
        if not self._copy_held or self._running_step == _LABEL_RESTORE_DB \
                or _LABEL_RESTORE_DB in (results or {}):
            return
        try:
            async with self._host_record.get_transport() as transport:
                await transport.run(self._mark_command("rm -f"), timeout=120)
        except Exception as exc:
            if is_concurrency_error(exc):
                raise
            _logger.warning(
                "Restore of %s: its daily copy waits until the mark expires: %s",
                self._inst().name, exc,
            )

    def _contact_grace_s(self):
        """Return how long the job waits for the server of its running step.

        ``MOVE_CONTACT_GRACE_S`` for a move's restore, whose instance is
        down meanwhile; the default otherwise.

        :rtype: int
        """
        if self._as_move():
            return MOVE_CONTACT_GRACE_S
        return super()._contact_grace_s()

    def _inst(self):
        return self.job.instance_id

    def _loads_as_move(self, inst, payload):
        """Return whether this restore loads its archive as moved.

        ``as_move`` keeps the archive's ``database.uuid`` and
        ``database.secret``. Asked by anyone but a move — a restore
        queued straight through ``cloud.job.enqueue`` with it in the
        payload — a staging could take production's: two databases
        claiming to be one, and signed links valid in both. So it counts
        only while *inst* is moving to the host this job runs on, which
        ``move_to_host`` marks before it queues the chain and nobody
        else may write.

        :param inst: the instance restored.
        :param dict payload: this job's payload.
        :rtype: bool
        """
        if not payload.get('as_move'):
            return False
        target = inst.move_target_host_id
        return bool(target) and target.id == self.job.host_id.id

    def _verify_fingerprint(self):
        """Return the source's fingerprint this restore checks against.

        Only that of a step of its own chain (``same_chain``): the ID in
        the payload is the caller's to write.

        :return: the fingerprint (``parse_fingerprint``'s shape), or None
            when the payload names none, or one that cannot be used
        :rtype: dict | None
        """
        verify_id = (self.job.payload or {}).get('verify_job')
        if not str(verify_id or '').isdigit():
            return None
        source = self.job.sudo().browse(int(verify_id)).exists()
        if not source or not same_chain(self.job, source):
            return None
        result = source.result or {}
        if not isinstance(result.get('tables'), dict) \
                or not isinstance(result.get('files'), int):
            return None
        return result

    def pre_run_checks(self):
        """Refuse a restore that must verify and has nothing to verify with.

        Before connecting: the database is not touched.

        :raises JobRefused: when the payload names a ``verify_job`` whose
            fingerprint is missing
        """
        if (self.job.payload or {}).get('verify_job') \
                and self._verify_fingerprint() is None:
            raise JobRefused(
                "Refused: the fingerprint of the source this restore checks "
                "against is missing, so the copy could not be verified."
            )
        super().pre_run_checks()

    def _verify_step(self, d, inst, dbname):
        """Return the integrity check against the source, or nothing.

        :param str d: the instance's directory
        :param inst: the ``cloud.instance``
        :param str dbname: its database
        :return: a tuple of zero or one command
        """
        fingerprint = self._verify_fingerprint()
        if fingerprint is None:
            return ()
        tables = fingerprint['tables']
        return ((
            "Verify integrity",
            self.run_script("move_steps.sh", [
                "verify", d, inst.postgres_username or 'odoo', dbname,
                str(fingerprint['files']),
                *(f"{name}={count}" for name, count in sorted(tables.items())),
            ]),
            {"stop_on_failure": True},
        ),)

    def _source_job(self):
        """Return the chained job referenced by ``source_job_id``, or an
        empty recordset when the payload carries none.

        Read in the job's environment: a job asked for without superuser
        rights runs without them (``cloud.job._dispatch_single``), and
        takes its data only from a job its creator may read — the record
        rules of ``cloud.job`` decide, as they do in the panel. ``exists``
        alone would not: it ignores them.

        :raises AccessError: when the source is a job the creator cannot
            read
        """
        source_job_id = (self.job.payload or {}).get('source_job_id')
        if not source_job_id:
            return self.job.browse()
        source = self.job.browse(int(source_job_id)).exists()
        source.check_access('read')
        return source

    def _remote_path(self):
        """Path of the archive on this job's host.

        ``from_host`` on the producer's own host restores the handoff
        archive in place (the trailing cleanup step then removes it).
        Every other archive — uploaded, relayed or downloaded by this
        job, or taken from where an ``ssh_upload`` key or an ``rsync``
        copy put it — is in the job's own directory under a name of its
        own, where no other account can read it or put one of its own
        first, and its uploader can no longer change it. Computed from
        the payload alone so it needs no ordering with
        ``before_execute``.
        """
        payload = self.job.payload or {}
        if payload.get('mode') == 'from_host':
            source = self._source_job()
            if source and source.host_id == self.job.host_id:
                return handoff_archive_path(self.env, source.id)
        return self._job_path("restore.zip")

    def _rsync_path(self):
        """Return where an ``rsync`` restore expects its archive copied.

        Agreed before the job exists, so in a directory open to every
        account (``restore_space.STAGING_ROOT``) under a name anybody
        can tell: read only to take a regular file of this account's
        from it (``before_execute``) and to give it back
        (``_discard_staging``).

        :rtype: str
        """
        return rsync_path(self._inst().id)

    def _curl_config_path(self):
        """Return where a ``from_url`` restore stages its credential.

        :rtype: str
        """
        return self._job_path("download.curlrc")

    def _granted_path(self):
        """Return the file the ``ssh_upload`` key wrote, or None.

        Inside the grant's own directory: that is the only place its key
        could have written, so reading anywhere else would mean reading
        something it did not put there. Its name is the uploader's: only
        one safe component (``SAFE_UPLOAD_NAME``) is ever used — anything
        else, a ``..`` or a name carrying a line of the listing, names
        no file — and it is only ever passed quoted, to take the file
        into the job's directory (``before_execute``) or give it back
        (``_discard_staging``).

        :return: the path, or None when the mode is another, the grant
            is gone or its name is not one the restore may use
        :rtype: str | None
        """
        if (self.job.payload or {}).get('mode') != 'ssh_upload':
            return None
        grant = self._grant()
        if not grant:
            return None
        name = grant.received_filename or 'restore.zip'
        if not SAFE_UPLOAD_NAME.fullmatch(name):
            return None
        path = grant._remote_path(name)
        if posixpath.dirname(posixpath.normpath(path)) != grant._directory():
            return None
        return path

    async def _discard_staging(self, transport):
        """Give an uploaded archive back before the job's directory goes.

        A restore that did not get to its end leaves the archive where the
        key or the copy put it, so the next attempt needs no second
        upload; one that did removed it already. Then the job's directory
        goes as usual. Best effort, never raising: it runs on the way out
        of every run.

        Made this account's again first: ``verify-file`` handed it to the
        container's user, and this account could neither read it to
        check it again nor, for ``rsync``, take it next time. In the
        job's own directory nobody else can swap it for a link before
        that ``sudo``. ``ssh_upload``: back into the grant's directory,
        if that is still where its name says. ``rsync``: back to the
        agreed path.
        """
        mode = (self.job.payload or {}).get('mode')
        if self._job_dir_created and mode in ('ssh_upload', 'rsync'):
            with suppress(Exception):
                await transport.run(self._give_back_command(mode))
        await super()._discard_staging(transport)

    def _give_back_command(self, mode):
        """Return the command that puts an uploaded archive back, or ``true``.

        :param str mode: ``ssh_upload`` or ``rsync``
        :rtype: str
        """
        local = shlex.quote(self._job_path("restore.zip"))
        granted = self._granted_path()
        if granted:
            directory = posixpath.dirname(granted)
            back = (
                f"{_where_its_name_says(directory)}"
                f" && mv -fT -- {local} {shlex.quote(granted)}"
            )
        elif mode == 'rsync':
            back = f"mv -fT -- {local} {shlex.quote(self._rsync_path())}"
        else:
            return "true"
        return (
            f"test -f {local} && ! test -L {local}"
            f" && {{ test -O {local}"
            f' || sudo -n chown "$(id -u):$(id -g)" -- {local}; }}'
            f" && {back}"
        )

    def _local_handoff_dir(self):
        """Return the handoff directory this job restores in place, or None.

        Only for ``from_host`` on the producer's own host.

        :rtype: str | None
        """
        payload = self.job.payload or {}
        if payload.get('mode') != 'from_host':
            return None
        source = self._source_job()
        if source and source.host_id == self.job.host_id:
            return handoff_dir(self.env, source.id)
        return None

    def on_cancelled_queued(self):
        """A restore cancelled in the queue takes its handoff with it.

        The download that produced it ran; this restore never will, and
        the archive — a production database — would otherwise wait for
        the day-old sweep. Queued as a hidden job of the download's host
        (``discard_handoff``), never removed from here: this runs in the
        transaction that cancels, a dispatcher's with the queues' locks
        held among them, and a host that is slow or down must not hold
        those. A host that cannot be reached keeps it for the sweep.
        """
        source = self._handoff_to_discard()
        if source:
            self.env['cloud.job'].sudo().enqueue(
                source.host_id.id, False, 'discard_handoff',
                payload={'source_job_id': source.id},
            )

    def on_never_run(self):
        """A restore its chain left behind takes its handoff with it, as
        one cancelled in the queue does (``on_cancelled_queued``), and says
        why when the backup taken first failed (``failed_backup_note``)."""
        self.on_cancelled_queued()
        note = failed_backup_note(self.job)
        if note:
            self.env["cloud.job.log.chunk"].sudo().create({
                "job_id": self.job.id, "content": note, "source": "system",
            })

    def _handoff_to_discard(self):
        """Return the download whose handoff this restore leaves behind.

        Only for ``from_host``, only when the download ran — a chain
        cancelled whole handed nothing over — and only a download of
        this restore's own chain. The hooks that ask run as the
        superuser, so reading the download proves nothing: anyone who
        may queue a restore could otherwise name another chain's
        download, cancel the restore, and have that chain's archive
        removed under its restore (28-oct-2026).

        :return: the ``backup_download`` job, with ``sudo``, or an empty
            recordset
        """
        payload = self.job.payload or {}
        # A chain never dispatched still names its steps by position.
        if payload.get('mode') != 'from_host' \
                or not str(payload.get('source_job_id') or '').isdigit():
            return self.job.browse()
        source = self._source_job().sudo()
        if not source.host_id or not source.queue_job_id.date_started \
                or not same_chain(self.job, source):
            return self.job.browse()
        return source


    def _curl_config_content(self):
        """Return the config a ``from_url`` restore downloads with.

        The link (``_curl_url_config``) and, when it logs in, its
        credential (``_curl_config``): both secrets, staged owner-only.

        :rtype: str
        :raise ValueError: when the link is not one a host may fetch
        """
        url, _resolve = self._checked_link()
        config = _curl_url_config(url)
        credential = self.job._restore_url_credential()
        if credential:
            _machine, user, password = credential
            config += _curl_config(user, password)
        return config

    def _checked_link(self):
        """Return the link to download and the address curl must dial.

        Checked again here, whoever queued the job: the payload is what
        its caller wrote, and only ``restore_from_url`` checks a link
        before queuing it. The pin is computed here too; the payload's
        is never used. Checked once per run, so every step uses the
        same answer. The link returned is rebuilt from the name checked
        (``curl_url``): its host is the pin's, byte for byte, so curl
        never looks the name up itself. An agent's link
        (``link_policy``) is held to its rules again here: port 443, an
        IPv4 address, and no server of this panel's — a name may resolve
        to one by now.
        The link is read where ``restore_from_url`` keeps it, encrypted
        (``cloud.job._restore_url_link``).

        :return: ``(url, resolve)``, the latter in ``--resolve``'s shape
        :rtype: tuple[str, str]
        :raise ValueError: when the link is not one a host may fetch
        """
        if self._link is None:
            url = self.job._restore_url_link()
            options = {}
            if (self.job.payload or {}).get('link_policy') == 'agent':
                options = {
                    'only_port': 443,
                    'refused': self.env['cloud.host']._panel_own_networks(),
                    'ipv4_only': True,
                }
            try:
                if options and urlsplit(url).scheme != 'https':
                    raise OutboundError("an agent gives an https link only")
                parts, address, port = validate_restore_url(url, **options)
            except OutboundError as exc:
                raise ValueError(
                    f"The link cannot be used: {exc}. Nothing was "
                    "downloaded."
                ) from exc
            self._link = (
                curl_url(parts), curl_resolve_argument(parts, address, port),
            )
        return self._link

    def _download_command(self, remote):
        """Return the step that fetches the archive onto the host.

        Deliberate choices. curl reads no configuration of the host's:
        ``-q`` (first, or it is ignored) skips the account's ``.curlrc``,
        and ``--noproxy '*'`` any proxy its environment names — either
        could send the download elsewhere than the pinned address. No
        ``-C -``: each attempt downloads into a job directory of its own,
        removed when it fails, so there is never a partial file to
        resume. Redirects are *not* followed:
        the address was validated and pinned here, and a redirect is
        precisely how that validation would be escaped. And the
        link and its credentials, if any, are in a curl config file
        ``before_execute`` staged owner-only in the job's directory — a
        password, or a link that downloads by itself, in the command line
        would be readable in ``ps`` by anyone on the host. The step opens
        it, removes it and hands curl the open file as its standard input
        (``--config -``), so it is gone from the disk before curl starts
        and a step stopped at any later point leaves nothing behind: a
        ``rm`` after curl never ran when the stop's TERM killed the shell
        (#118). The TERMs are ignored for the two commands between the
        opening and the removal, and given back to curl before it is
        executed (an ignored signal would stay ignored in it). Sent only
        to the address the link names: no redirect is followed. Every
        value is one quoted word: the address is the requester's, and a
        quote in it ended the quoting it was written in (28-oct-2026).

        And it writes no more than ``_download_limit``, what the disk
        free leaves (``restore_space``): curl refuses a larger file it
        is told the size of (``--max-filesize``), and a file size limit
        of the shell (``ulimit -f``, in KiB in bash) stops a server that
        does not say it, or never stops sending, which ``--max-filesize``
        lets through before curl 8.4 (Ubuntu 22.04 ships 7.81). Past it
        the write fails rather than the signal killing curl
        (``trap '' XFSZ``).

        :param remote: path the archive must land on.
        :return: an executor command tuple.
        """
        _url, resolve = self._checked_link()
        if self._download_limit is None:
            raise ValueError(
                "The free disk on the server was not measured: nothing was "
                "downloaded."
            )
        limit = self._download_limit
        # Only the schemes a link may name, and no redirect but to https
        # should one ever be followed. No globbing: the address is one.
        # An ftp server's PASV answer names the address of its data
        # connection, which before curl 7.74 was dialled as given: any
        # address, past the pin. ``--ftp-skip-pasv-ip`` keeps the data
        # connection on the pinned one (other schemes ignore it).
        config = self._curl_config_path()
        args = [
            "bash", "-c", 'trap "" XFSZ; ulimit -f "$1" && shift && exec "$@"',
            "download", str(limit // 1024 + 1),
            "curl", "-q", "-fsS", "--max-time", "86400", "--globoff",
            "--noproxy", "*", "--ftp-skip-pasv-ip",
            "--proto", "=" + ",".join(ALLOWED_SCHEMES),
            "--proto-redir", "=https",
            "--resolve", resolve,
            "--max-filesize", str(limit),
            "--config", "-",
            "-o", remote,
        ]
        quoted = shlex.quote(config)
        command = (
            "trap '' TERM INT HUP"
            f"; exec 3< {quoted} && rm -f -- {quoted}"
            " && trap - TERM INT HUP"
            f" && exec {shlex.join(args)} 0<&3 3<&-"
        )
        # Apart on the server: an archive of several GB downloads past the
        # time a request is given. Its command names the config file, never
        # the link nor its credential (12-nov-2026). Its cap is the load's
        # (31-dec-2026), not the hour a step has by default: the link's
        # server may send for longer (``--max-time`` is a day), and a stop
        # still cuts it, as it does until the load begins.
        return (
            _LABEL_DOWNLOAD, command, _APART | {"timeout": DATABASE_LOAD_CAP_S},
        )

    def _grant(self):
        """Return the upload grant this job consumes, if it names one."""
        grant_id = (self.job.payload or {}).get('grant_id')
        if not grant_id:
            return self.env['cloud.restore.upload.grant'].browse()
        return self.env['cloud.restore.upload.grant'].browse(
            int(grant_id),
        ).exists()

    async def _disks(self, transport, where=None):
        """Return what is free on the two disks a restore writes on.

        The disk of this job's directory, where the archive lands, and
        the one Docker keeps the instances on, where it is unpacked and
        loaded (``restore_space.Disks``): one disk on most servers, two
        where Docker keeps its data on a disk of its own.

        :param transport: the job's open transport, its directory made
        :param str where: the directory the archive lies in, when not the
            job's own (a handoff restored in place)
        :rtype: restore_space.Disks
        :raise RuntimeError: when the host does not say
        """
        answer = await transport.run(disks_command(where or self._job_dir()))
        disks = parse_disks(answer.stdout) if answer.exit_status == 0 else None
        if disks is None:
            raise RuntimeError(
                "The free disk on the server could not be measured: nothing "
                "was restored."
            )
        return disks

    async def _check_room(self, transport, archive, copies, size=None,
                          where=None):
        """Refuse an archive on the host the disk free cannot restore.

        :param transport: the job's open transport, its directory made
        :param str archive: the archive's path on the host
        :param int copies: further copies of it the restore makes
            (``restore_space.room_needed``); an archive still to be sent
            to the host counts as one
        :param int size: the archive's size when it is not on the host
            yet; read there otherwise
        :param str where: the directory the archive lies in, when not the
            job's own (``_disks``)
        :raise RuntimeError: without room, or when its size or the space
            free cannot be read
        """
        if size is None:
            sized = await transport.run(
                f"stat -c %s -- {shlex.quote(archive)}",
            )
            size = parse_free(sized.stdout) if sized.exit_status == 0 else None
        if size is None:
            raise RuntimeError(
                "The size of the archive on the server could not be read: "
                "not restored."
            )
        refusal = room_refusal(
            await self._disks(transport, where), size, copies,
            f"an archive of {in_gib(size)}",
        )
        if refusal:
            raise RuntimeError(refusal)

    async def _relay_measure(self, transport, source, src_path):
        """Read the archive handed over on another server; check room here.

        Nothing is sent: the relay is the first step of the plan
        (``LABEL_RELAY``, ``_relay_step``), which may park. Its size and
        SHA-256 are read on its server, once per job, at the start of the
        first attempt with all of its time (a resumed attempt does not run
        ``before_execute``), and kept for the relay and for «Verify backup
        file» (``_relay_expected``, carried); the log says how long the
        SHA-256 took. Then the job's directory is made here and the size
        checked against the free disk (``_check_room``). No message names a
        path of the handoff.

        :param transport: the job's open transport (this job's server)
        :param source: the ``backup_download`` job that handed it over
        :param str src_path: the archive on the source's server
        :raise RuntimeError: without room here, or when the archive cannot
            be read there
        """
        quoted_src = shlex.quote(src_path)
        name = source.host_id.name
        self._sys(f"Reading the backup handed over on {name}…")
        async with source.host_id.get_transport() as src_transport:
            sized = await src_transport.run(f"stat -c %s -- {quoted_src}")
            size = (
                parse_free(sized.stdout) if sized.exit_status == 0 else None
            )
            started = time.monotonic()
            digest = _sha256_of(
                await src_transport.run(f"sha256sum -- {quoted_src}"),
            )
            took = time.monotonic() - started
        if size is None or digest is None:
            raise RuntimeError(
                f"The backup handed over on {name} could not be read there:"
                " not restored."
            )
        self._sys(f"Read on {name}: {in_gib(size)}, SHA-256 in {took:.0f} s.")
        self._relay_expected = [size, digest]
        await self._ensure_job_dir(transport)
        # Not sent without room for it and its unpacking
        # (``restore_space``).
        await self._check_room(
            transport, self._remote_path(), copies=1, size=size,
        )

    async def _run_in_panel(self, transport, index, label, opts):
        """Run the one step of the plan the panel runs itself: the relay.

        :param transport: the job's open transport (this job's server)
        :param int index: position of the step in the plan
        :param str label: the step's label, ``LABEL_RELAY``
        :param dict opts: the step's options
        :return: its result, exit status 0: a relay that fails raises
        :rtype: CommandResult
        :raise JobParked: when the attempt's time is up first
        """
        return await self._relay_step(transport, index)

    def _relay_size_and_digest(self):
        """Return the size and SHA-256 ``before_execute`` read on the source.

        :rtype: tuple[int, str]
        :raise RuntimeError: when it read none (``_relay_expected``)
        """
        if not self._relay_expected:
            raise RuntimeError(
                "The backup on the other server was not measured: not"
                " restored."
            )
        size, digest = self._relay_expected
        return int(size), digest

    def _relay_out_of_time(self):
        """Whether this attempt's time is up and the relay may park.

        :rtype: bool
        """
        return self._may_park() and self._budget_spent()

    async def _relay_step(self, transport, index):
        """Bring the archive handed over on another server into this job's.

        The panel reads it there and writes it here piece by piece
        (``transport.read_chunks`` and ``write_chunks``), so nothing of it
        touches the panel's disk and its memory holds one piece
        (8-dec-2026: through a temporary file of the panel, an archive of
        3 GB filled Odoo.sh's disk and the refresh of a staging on another
        server failed with ``[Errno 28]``). It lands as ``<archive>.part``,
        which «Verify backup file» checks and renames (``_arrived_check``).

        A step of the plan since 16-dec-2026: once the attempt's budget is
        spent (``_relay_out_of_time``, asked before each piece) it parks as
        any step does (``_park``), and the next attempt comes back to it
        and goes on from what the part holds (``_relay_once``). A cut goes
        on within the attempt as before (``_relay_with_resumes``); one with
        the time up parks instead. ``RELAY_RESUMES`` + 1 attempts in a row
        that park without the part growing (``_relay_stalls``, carried) fail
        the restore as the cuts that use up the resumes do. Each attempt
        writes to the log what it sent, in how long, and the panel's CPU
        it took (``time.thread_time``: the relay runs whole in the job's
        thread). At the end the job's own connection, found closed, is
        opened again (``transport.renew``) for the next step. The source's
        copy is not touched here: it goes in ``on_success`` alone, so a
        restore that fails can be run again.

        :param transport: the job's open transport (this job's server)
        :param int index: position of the step in the plan
        :return: exit status 0
        :rtype: CommandResult
        :raise JobParked: when the attempt's time is up before the end
        :raise RuntimeError: when the cuts used up the resumes
        """
        size, _digest = self._relay_size_and_digest()
        source = self._source_job()
        name = source.host_id.name
        part = f"{self._remote_path()}.part"
        started, cpu = time.monotonic(), time.thread_time()
        self._relay_sent = 0
        try:
            held = await self._relay_with_resumes(
                source, handoff_archive_path(self.env, source.id), part, size,
            )
        finally:
            took = time.monotonic() - started
            self._sys(
                f"This attempt sent {in_gib(self._relay_sent)} from {name} in"
                f" {took:.1f} s ({self._relay_sent / _MIB / max(took, 0.001):.1f}"
                f" MiB/s), {time.thread_time() - cpu:.1f} s of the panel's CPU."
            )
        if held is None or (held < size and self._relay_out_of_time()):
            self._relay_stalls += 1
            if self._relay_stalls > RELAY_RESUMES:
                raise RuntimeError(_relay_gave_up(name))
            raise self._park(index, (
                "This attempt's time is up: the transfer goes on from where"
                " it stopped in a few seconds." if held is None else
                f"This attempt's time is up with {in_gib(held)} of"
                f" {in_gib(size)} sent: the transfer goes on in a few seconds."
            ))
        # Idle while the archive was sent, the job's own connection may
        # have closed: «Verify backup file» goes through a new one.
        if await transport.renew():
            self._sys(
                f"The connection to {self.job.host_id.name} closed while the"
                " backup was sent: opened again."
            )
        return CommandResult(stdout="", exit_status=0)

    async def _relay_with_resumes(self, source, src_path, part, size):
        """Relay the archive into *part*, going on after a cut.

        A cut goes on from where it stopped, up to ``RELAY_RESUMES`` times,
        each after a wait longer than the last (``RELAY_RESUME_WAIT_S``),
        both connections opened again: a server that does not answer cuts
        the next try as well. With the attempt's time up, at the cut or
        after the wait, it stops there for the attempt to park. A stop that
        comes as a cut is still a stop (``_relay_stopped``).

        :param source: the ``backup_download`` job that handed it over
        :param str src_path: the archive on the source's server
        :param str part: where it lands on this job's server
        :param int size: the archive's size on the source's server
        :return: the bytes *part* holds, or None when a cut came with the
            time up
        :rtype: int | None
        :raise RuntimeError: when the cuts used up the resumes
        """
        name = source.host_id.name
        for resumed in range(RELAY_RESUMES + 1):
            try:
                return await self._relay_once(source, src_path, part, size)
            except Exception as exc:
                # A stop whose cut connection's clean-up raised the cut in
                # place of ``CancelledError`` is still a stop, never a cut
                # to go on from.
                if _relay_stopped(exc):
                    raise asyncio.CancelledError() from exc
                if not _relay_cut(exc):
                    raise
                if self._relay_out_of_time():
                    self._sys(
                        f"The transfer was cut ({type(exc).__name__}) as this"
                        " attempt's time ran out."
                    )
                    return None
                if resumed == RELAY_RESUMES:
                    raise RuntimeError(_relay_gave_up(name)) from exc
                wait = RELAY_RESUME_WAIT_S * (resumed + 1)
                self._sys(
                    f"The transfer was cut ({type(exc).__name__}); it goes on"
                    f" from where it stopped in {wait} s ({resumed + 1} of"
                    f" {RELAY_RESUMES})…"
                )
            await asyncio.sleep(wait)
            if self._relay_out_of_time():
                return None

    async def _relay_in_budget(self, chunks):
        """Yield *chunks* while the attempt has time, counting what goes.

        Asked before each piece (``_relay_out_of_time``): once the time is
        up no piece more is asked for, and the write ends by its normal
        way, both connections closed by theirs. What is handed on adds to
        ``_relay_sent``.

        :param chunks: the pieces read on the source's server
        """
        while not self._relay_out_of_time():
            try:
                data = await chunks.__anext__()
            except StopAsyncIteration:
                return
            self._relay_sent += len(data)
            yield data

    async def _relay_once(self, source, src_path, part, size):
        """Relay the archive into *part* once, from what *part* holds.

        Both servers through connections of their own, closed when it
        ends, is cut, is cancelled or the attempt's time is up
        (``_relay_in_budget``). A part larger than the archive is
        not this archive's: it is written over from the start, as is one
        that holds less than a piece, each removed first so a late write
        of the try that was cut cannot leave it longer. Otherwise the
        piece being written when an earlier try was cut is written again:
        its requests run in parallel, so what follows its start may have
        holes. A line reaches the job's log every tenth. Going on from
        further than any try of the job before, it clears ``_relay_stalls``.

        :param source: the ``backup_download`` job that handed it over
        :param str src_path: the archive on the source's server
        :param str part: where it lands on this job's server
        :param int size: the archive's size on the source's server
        :return: the bytes *part* holds once the write ends
        :rtype: int
        """
        async with source.host_id.get_transport() as src_transport, \
                self.job.host_id.get_transport() as dst_transport:
            held = await dst_transport.run(
                f"stat -c %s -- {shlex.quote(part)}",
            )
            have = parse_free(held.stdout) if held.exit_status == 0 else None
            offset = 0
            if have and have <= size:
                offset = (have - 1) // RELAY_CHUNK * RELAY_CHUNK
            if offset > self._relay_reached:
                self._relay_reached, self._relay_stalls = offset, 0
            if offset:
                self._sys(f"Going on from {in_gib(offset)}…")
            else:
                # Removed first: a write of a try that was cut, still
                # landing, would otherwise leave the part longer.
                await dst_transport.run(f"rm -f -- {shlex.quote(part)}")
            # Closed whatever ends the write: the source's file and its
            # SFTP session go with it.
            async with aclosing(
                src_transport.read_chunks(src_path, offset=offset),
            ) as chunks, aclosing(
                self._relay_progress(chunks, offset, size),
            ) as relayed, aclosing(
                self._relay_in_budget(relayed),
            ) as allowed:
                written = await dst_transport.write_chunks(
                    part, allowed, offset=offset,
                )
            return offset + written

    # ── AbstractSSHExecutor hooks ──────────────────────────────────────────

    async def before_execute(self, transport):
        payload = self.job.payload or {}
        mode = payload.get('mode')

        if mode == 'browser':
            local_path = payload.get('local_path')
            if not local_path:
                raise ValueError(
                    "Backup file not found on Odoo server. "
                    "Please re-upload and try again."
                )
            # Defense-in-depth: ``local_path`` must name a file the
            # /cloud/instance/<id>/restore controller staged for *this*
            # instance. Anything else (e.g. ``/etc/odoo/odoo.conf`` passed
            # directly via JSON-RPC) is rejected — the executor would
            # otherwise both upload and unlink the target file.
            if not is_staged_upload(local_path, self._inst().id):
                raise ValueError(
                    "local_path must be an upload staged by the restore "
                    "controller for this instance (got %r)." % (local_path,)
                )
            resolved = str(Path(local_path).resolve())
            if not Path(resolved).exists():
                raise ValueError(
                    "Backup file not found on Odoo server. "
                    "Please re-upload and try again."
                )
            # ``finally``: the archive is up to 2 GiB and this is the only
            # code that deletes it. Leaving it behind on a failed transfer
            # (host down, disk full, connection dropped) would pin that
            # much disk until the container is recreated, and the operator
            # retries by uploading again anyway.
            try:
                await self._begin_on_host(transport)
                await self._check_room(
                    transport, self._remote_path(), copies=1,
                    size=Path(resolved).stat().st_size,
                )
                self._sys("Uploading backup to remote host via SFTP...")
                await transport.upload_file(resolved, self._remote_path())
                self._sys("✓ Backup transferred to remote host.")
            finally:
                with suppress(OSError):
                    Path(resolved).unlink()

        elif mode == 'from_job':
            source_job_id = payload.get('source_job_id')
            if not source_job_id:
                raise ValueError("Missing source_job_id in payload")
            # The attachment is read with ``sudo``: the job it hangs off
            # is read first, as the job's creator may (``_source_job``).
            self._source_job()
            att = self.env['ir.attachment'].sudo().search([
                ('res_model', '=', 'cloud.job'),
                ('res_id', '=', int(source_job_id)),
            ], limit=1, order='id desc')
            if att.type == 'url':
                # Served by the instance's server (the setting Backup
                # downloads): the panel holds no copy to send.
                raise ValueError(self.env._(
                    "That download is served from the instance's server and "
                    "the panel holds no copy of it: it cannot be restored "
                    "from the job."
                ))
            # ``raw`` reads the filestore bytes directly; ``datas`` would
            # materialise a second, base64 copy of the archive in RAM.
            data = att.raw if att else b""
            if not data:
                raise ValueError(
                    "Backup attachment not found from source job"
                )
            self._sys("Retrieving backup from previous job…")
            fd, local_path = tempfile.mkstemp(
                prefix=".incubacloud-restore-", suffix=".zip",
            )
            os.close(fd)
            try:
                Path(local_path).write_bytes(data)
                await self._begin_on_host(transport)
                await self._check_room(
                    transport, self._remote_path(), copies=1, size=len(data),
                )
                self._sys("Uploading backup to remote host via SFTP…")
                await transport.upload_file(local_path, self._remote_path())
                self._sys("✓ Backup transferred to remote host.")
            finally:
                with suppress(OSError):
                    Path(local_path).unlink()

        elif mode == 'from_host':
            source = self._source_job()
            if not source:
                raise ValueError(
                    "Missing or unknown source_job_id in payload"
                )
            if not source.host_id:
                raise ValueError("Source job has no host")
            # What chains that never reached their restore left on this
            # host: a day old, this account's, best effort.
            with suppress(Exception):
                await transport.run(handoff_sweep(self.env, self.job.host_id))
            src_path = handoff_archive_path(self.env, source.id)
            if source.host_id == self.job.host_id:
                # Producer and consumer share the host: the archive is
                # already where _remote_path() points. The "Verify backup
                # file" step confirms it exists.
                # Not its path: no other account should learn it.
                # No ``return`` here: what follows the modes (the mark's
                # refusal, the source's keys) holds for this one too; a
                # staging refreshed on production's host skipped both.
                # Not without room to unpack it (``restore_space``), on
                # the disk of the handoff, which is not the job's
                # directory.
                await self._check_room(
                    transport, src_path, copies=0,
                    where=handoff_dir(self.env, source.id),
                )
                self._sys("Using the backup handed over on this host.")
            else:
                await self._relay_measure(transport, source, src_path)

        elif mode == 'rsync':
            agreed = self._rsync_path()
            self._sys(f"Using the archive copied to {agreed}…")
            # Anybody can create a path in that directory first: only a regular
            # file of this account's is taken, into the job's directory,
            # before ``verify-file`` hands it to ``sudo``.
            await self._begin_on_host(transport)
            local = self._remote_path()
            quoted = shlex.quote(agreed)
            taken = await transport.run(
                f"test -f {quoted} && ! test -L {quoted} && test -O {quoted}"
                f" && mv -fT -- {quoted} {shlex.quote(local)}"
            )
            if taken.exit_status != 0:
                raise RuntimeError(
                    f"{agreed} is not a regular file of the account this "
                    "panel connects as: not restored. Copy the archive "
                    "there as that account and try again."
                )
            await self._check_regular_file(transport, local)
            await self._check_room(transport, local, copies=0)

        elif mode == 'ssh_upload':
            grant = self._grant()
            if not grant:
                raise ValueError(
                    "The upload grant for this restore no longer exists."
                )
            grant._check_job(self.job)
            # The digest the operator confirmed, checked again here: a
            # check run since the restore was asked for recorded another
            # file, and nothing is taken.
            expected = payload.get('expected_sha256')
            if not expected or expected != grant.received_sha256:
                raise ValueError(
                    "The uploaded archive is not the one shown when this "
                    "restore was asked for: not restored. Check what "
                    "arrived again, then restore it."
                )
            granted = self._granted_path()
            if not granted:
                raise ValueError(
                    f"The uploaded file's name ({grant.received_filename!r}) "
                    "cannot be restored: only letters, digits, dots, dashes "
                    "and underscores, starting with a letter or a digit. "
                    "Send the archive again as restore.zip and check it."
                )
            self._sys(
                f"Using the archive uploaded through the temporary key "
                f"({grant.received_filename or 'restore.zip'})…"
            )
            # The key has done its job. Closing it here rather than at the
            # end means a restore that fails still leaves no door open —
            # the archive is already on the host, so a retry needs no
            # second upload. Both writes on one durable cursor: from the
            # job's own transaction a failure took them back, and even on
            # success the runner's final ``clear()`` drops whatever was
            # never flushed — measured, it dropped the revocation's link
            # to its queue job. Queued with ``sudo``, as every head of a
            # queue is: a restore asked for without superuser rights runs
            # without them (``_check_internal_queue_flags``).
            with self._durable_env() as env:
                grant.with_env(env)._mark_used()
                env['cloud.job'].sudo().enqueue(
                    grant.host_id.id, grant.instance_id.id,
                    'revoke_restore_upload_key',
                    payload={'grant_id': grant.id, 'keep_directory': True},
                    bypass_running_check=True,
                )
            # Copied into the job's own directory, under a name of its
            # own (``_take_upload``): a session the uploader still holds
            # can no longer change it, and the name it chose — passed
            # quoted here, nowhere else — never reaches a step. Only if
            # it is where its name says, in the grant's directory with no
            # link on the way. Then it must be a file: ``verify-file``
            # hands it to the odoo user with ``sudo``, which would follow
            # a link to whatever the uploader named. Not without room for
            # that copy and what follows (``restore_space``).
            await self._begin_on_host(transport)
            await self._check_room(transport, granted, copies=1)
            local = self._remote_path()
            taken = await transport.run(_take_upload(
                granted, self._job_path("upload.received"), local,
            ))
            if taken.exit_status != 0:
                raise RuntimeError(
                    "The uploaded archive could not be taken from the "
                    f"grant's directory (exit {taken.exit_status})."
                )
            await self._check_regular_file(transport, local)
            await self._check_upload_digest(transport, local, expected)

        elif mode == 'from_url':
            # Before the host is told anything.
            self._checked_link()
            # The download step writes it into the job's directory, and
            # reads the link and its credential, if any, from a file only
            # this account can read there. No larger than the disk free
            # leaves, measured there first.
            await self._begin_on_host(transport)
            disks = await self._disks(transport)
            self._download_limit = largest_archive(disks, on_job_disk=1)
            if not self._download_limit:
                raise RuntimeError(room_refusal(
                    disks, 1, 1, "an archive from a link",
                ) or "Not enough free disk on the server for an archive "
                     "from a link: nothing was restored.")
            await self._upload_private_files(
                transport, {self._curl_config_path(): self._curl_config_content()},
            )
            self._sys(
                "Downloading the archive on the host (at most "
                f"{in_gib(self._download_limit)}, with {described(disks)})…"
            )

        else:
            raise ValueError(f"Unknown restore mode: {mode!r}")

        # Before any step, which stops, loads and updates with the image
        # and the files the server holds: over what a rebuild left
        # unapplied there, refused (#96). After the payload's own checks,
        # which refuse without asking the host, and after the archive came
        # into the job's directory, which touches nothing of the instance
        # and goes with the job's staging; a browser upload's copy on the
        # panel is already gone (its ``finally`` above).
        await self._refuse_unapplied_rebuild(
            transport, self._inst_dir(self._inst()), "restoring it",
        )
        if payload.get('share_secret_key'):
            await self._take_source_secret_key(transport)
        inst = self._inst()
        if self._updates_modules(inst, self._load_as()):
            self._say_update_target(inst)

    def _load_as(self):
        """Return how the archive is loaded: ``"move"`` or ``"copy"``.

        :rtype: str
        """
        return "move" if self._as_move() else "copy"

    async def _check_upload_digest(self, transport, local, expected):
        """Refuse an archive other than the one whose digest was shown.

        The key stays open until its revocation runs, after this job:
        between the check the operator confirmed and the copy into the
        job's directory, the uploader could send another file under the
        same name, or write through another name of the same file. The
        copy is a file of its own, out of the key's reach, so its digest
        is the one that counts.

        :param transport: the job's open transport
        :param str local: the archive in the job's directory
        :param str expected: the SHA-256 the check recorded
        :raise RuntimeError: when it is not that one, or none was recorded
        """
        result = await transport.run(f"sha256sum -- {shlex.quote(local)}")
        found = (result.stdout or "").split()[:1]
        if result.exit_status != 0 or not expected or found != [expected]:
            raise RuntimeError(
                "The uploaded archive changed after it was checked, or was "
                "never checked: not restored. Check what arrived again, "
                "then restore it."
            )

    async def _take_source_secret_key(self, transport):
        """Give this instance the keys of the instance its data comes from.

        A staging refreshed from production receives a database encrypted
        with production's key; with its own, its Odoo could not read a
        secret of it. Production's chain comes first, then what the
        staging's host holds and the panel's copy, so nothing is lost.
        Production's chain is the panel's copy, or what its host holds
        when the panel has none yet.

        :param transport: the job's open transport (this instance's host)
        """
        source = self._source_job().instance_id
        if not source or source == self._inst():
            return
        theirs = source.sudo().secret_key or ""
        if not theirs and source.host_id:
            async with source.host_id.get_transport() as src_transport:
                theirs = await self._read_host_secret_key(
                    src_transport, source,
                )
        if not merge_secret_key_lines(theirs):
            self._sys(
                f"⚠ The encryption key of '{source.name}' is not known: "
                f"this instance keeps its own, and may not read the "
                f"secrets its new data holds."
            )
            return
        held = await self._read_host_secret_key(transport)
        chain = self._keep_secret_key(theirs, held)
        if chain == merge_secret_key_lines(held):
            return
        await self._stage_secret_key(transport, chain)
        self._writes_secret_key = True
        self._sys(
            f"This instance takes the encryption keys of '{source.name}', "
            f"whose data it receives."
        )

    def get_commands(self):
        inst = self._inst()
        d = self._inst_dir(inst)
        remote = self._remote_path()
        dbname = inst.postgres_dbname or 'prod'
        payload = self.job.payload or {}
        neutralize = "1" if self._neutralizes() else "0"
        load_as = self._load_as()

        cmds = []
        if payload.get('mode') == 'from_url':
            cmds.append(self._download_command(remote))
        # The panel's own step (16-dec-2026): the relay from the other
        # server parks and resumes as the steps apart do.
        relays = self._relays()
        if relays:
            cmds.append((LABEL_RELAY, "", {"in_panel": True}))
        # Apart on the server (12-nov-2026): the check of the archive, its
        # load, the update and the connector's install, each of which may
        # outlast a request with a large archive or a database from
        # elsewhere. The other steps take seconds. The check is told the
        # PostgreSQL the archive will be loaded on: a dump of 18 or later
        # does not load whole on an earlier one. And its database: one of
        # ``pg_dump --create`` may load into another.
        verify = self.run_script("restore.sh", [
            "verify-file", d, remote, load_as, inst.postgres_version or "",
            dbname,
        ])
        if relays:
            verify = f"{self._arrived_check_of(remote)}; {verify}"
        cmds += [
            # The reading of a large archive to its end, and the SHA-256 of
            # one that came from another server, outlast the default hour:
            # the load's cap (31-dec-2026). Before the load: a stop cuts it.
            (
                _LABEL_VERIFY_FILE, verify,
                _APART | {"timeout": DATABASE_LOAD_CAP_S},
            ),
            (
                "Stop Odoo service",
                self.run_script("compose_op.sh", [d, "stop", "odoo"]),
                {"stop_on_failure": True},
            ),
            (
                _LABEL_RESTORE_DB,
                self.run_script(
                    "restore.sh",
                    ["restore-db", d, dbname, remote, neutralize, load_as],
                    env=script_env(inst.odoo_version),
                ),
                _APART | {"timeout": DATABASE_LOAD_CAP_S},
            ),
            # Right after the restore, before anything writes to the
            # database (the base URL, the connector) and before Odoo
            # starts: what is compared is what the dump brought.
            *self._verify_step(d, inst, dbname),
        ]

        # Before "Ensure incubacloud_connect" on purpose: that step boots
        # an Odoo which reads web.base.url. ``db`` stays up throughout the
        # restore (only ``odoo`` is stopped), so psql over compose works.
        reset = payload.get('reset_base_url', not self._as_move())
        base_url = self._base_url() if reset else ""
        if base_url:
            cmds.append((
                "Reset base URL",
                self.run_script(
                    "restore.sh",
                    [
                        "set-base-url", d,
                        inst.postgres_username or "odoo",
                        dbname,
                        sql_escape_literal(base_url),
                        "http://localhost:8069",
                    ],
                ),
            ))

        if self._writes_secret_key:
            cmds.append(self._write_secret_key_step(d))
        # After the key (the update's container reads the instance's
        # environment, the key in it) and before anything boots an Odoo
        # on the database: the archive was made by other code, and this
        # code's modules are applied to it as a rebuild would.
        if self._updates_modules(inst, load_as):
            cmds.append(self._update_restored_modules_step(d, inst))
            # The update rewrites the records its data files leave
            # unprotected (``noupdate`` off), scheduled actions and mail
            # servers among them: the copy is neutralized once more
            # before anything starts on it.
            if neutralize == "1":
                cmds.append((
                    LABEL_NEUTRALIZE_AGAIN,
                    self.run_script(
                        "restore.sh", ["neutralize", d, dbname],
                        env=script_env(inst.odoo_version),
                    ),
                    {"stop_on_failure": True},
                ))
        # Only where ``smtplocal`` is the mail catcher: a production
        # stack resolves the same name to the real relay. After every
        # neutralization: each inserts the placeholder server it removes.
        if neutralize == "1" and inst.environment != "production":
            cmds.append((
                "Route mail to the mail catcher",
                self.run_script(
                    "restore.sh",
                    [
                        "use-mail-catcher", d,
                        inst.postgres_username or "odoo",
                        dbname,
                    ],
                ),
            ))
        cmds += [
            (
                "Ensure incubacloud_connect",
                self.run_script(
                    "restore.sh",
                    [
                        "ensure-connect", d, inst.postgres_username or "odoo",
                        dbname, headless_flag(inst.odoo_version),
                    ],
                ),
                # Boots an Odoo on the database when the module is
                # missing, minutes on one from elsewhere (Fable's review,
                # 12-nov-2026); its result is not read.
                {"detached": True},
            ),
            # The last write before Odoo starts on what was loaded: a
            # database that still has Odoo's default admin password gets
            # a random one. Not fatal: Odoo starts on the restored
            # database all the same, and the instance is checked again
            # once it runs.
            *(
                [self._admin_password_step(d, inst, "stopped", loads=True)]
                if self._checks_admin_password(inst) else []
            ),
            # ``up``, never ``start``: the load, the update and the
            # neutralization ran with ``docker compose run``, on the
            # compose and the image the server has now, and ``start``
            # would put the container that was there back on that
            # database, with the environment it was created with (a new
            # key unread) and, after a rebuild that stopped on the empty
            # database, the previous build (16-dec-2026). ``odoo`` alone,
            # and what it depends on: a move's cut runs this step too.
            (
                "Start Odoo service",
                self.run_script("compose_op.sh", [d, "up", "odoo"]),
                {"continue_on": (COMPOSE_OP_EXIT_UNCHECKED,)},
            ),
            # The load left the daily copy waiting, so that its dump does
            # not meet the update (``restore.sh``). Not fatal: the wait
            # ends by itself, as after a failed update.
            *(
                [(
                    LABEL_LET_COPY_RUN,
                    self.run_script("restore.sh", ["release-daily-copy", d]),
                )]
                if self._takes_daily_copy() else []
            ),
            # Left inline: a lone ``rm`` is not worth a versioned
            # script, and unquoted the remote shell expands any ``~``.
            # A handoff restored in place goes with its directory: the
            # restore made the archive the odoo user's, and only the
            # directory's owner can remove it.
            (
                "Remove remote backup file",
                f"rm -rf {self._local_handoff_dir()}"
                if self._local_handoff_dir() else f"rm -f {remote}",
            ),
        ]
        return cmds

    def _relays(self):
        """Return whether this restore brings its archive from another server.

        A ``from_host`` restore whose handoff is on a server other than
        this job's.

        :rtype: bool
        """
        if (self.job.payload or {}).get('mode') != 'from_host':
            return False
        source = self._source_job()
        return bool(
            source and source.host_id and source.host_id != self.job.host_id
        )

    def _arrived_check_of(self, archive):
        """Return the check of what the relay brought, for «Verify backup file».

        :param str archive: where the restore reads the archive
        :rtype: str
        :raise RuntimeError: when ``before_execute`` did not read the
            archive on its server (``_relay_expected``)
        """
        size, digest = self._relay_size_and_digest()
        return _arrived_check(
            f"{archive}.part", archive, size, digest,
            f"✓ Backup transferred to this host ({in_gib(size)}; SHA-256"
            f" the same on both servers: {digest[:12]}…).",
        )

    def _checks_admin_password(self, inst):
        """Return whether this restore checks the admin's default password.

        Every restore, but a move's of an instance already checked: it
        loads the same database on the new host, inside the cut the
        customer waits through, and what was checked holds.

        :param inst: the instance restored
        :rtype: bool
        """
        return not (self._as_move() and inst.admin_password_state)

    def _loaded_unchecked(self, results):
        """Return whether this job loaded a database it was to check.

        :param dict results: the job's step results
        :rtype: bool
        """
        return _LABEL_RESTORE_DB in (results or {}) \
            and self._checks_admin_password(self._inst())

    def _updates_modules(self, inst, load_as):
        """Return whether this restore updates the modules it loads.

        A copy, yes: whatever made the archive — production's branch
        for a pull request preview or a staging, a backup's day, another
        server — ran other code than this instance's. A move, no: it is
        the same instance on a new host, built from the same code, in a
        cutover whose window the customer waits through. Nor an instance
        whose rebuilds leave its modules alone (``auto_update`` off):
        whoever manages them updates this database too.

        :param inst: the instance restored
        :param str load_as: ``"copy"`` or ``"move"``
        :rtype: bool
        """
        return load_as == "copy" and bool(inst.auto_update)

    def parse_results(self, results):
        # Odoo is up on the restored database when only the check after
        # its start failed: a warning, not a failed restore.
        results = self._accept_unchecked_compose_op(results, "Start Odoo service")
        errors = []
        for label, data in results.items():
            if label in ("Remove remote backup file",
                         "Ensure incubacloud_connect",
                         LABEL_ADMIN_PASSWORD, LABEL_LET_COPY_RUN):
                continue
            if label == "Verify integrity" and data.get('exit_status', 1) != 0:
                # The script names each difference: that is the error.
                found = [
                    line.strip() for line in (data.get('stdout') or '').splitlines()
                    if line.startswith("Integrity check failed")
                ]
                errors.extend(found or [
                    f"'{label}' exited with status {data.get('exit_status')}"
                ])
                continue
            # Why the load was refused goes before what it left, in one
            # error: the job's card shows the last one.
            refusal = ""
            if label == _LABEL_RESTORE_DB and data.get('exit_status') != 0:
                refusal = self._load_refusal(data) or ""
                refusal += " " if refusal else ""
            if label == _LABEL_RESTORE_DB \
                    and data.get('exit_status') == _EXIT_COPY_LOAD_FAILED:
                left = self._left_by(data)
                if left:
                    errors.append(refusal + self._left_text(left))
                    continue
                said = [
                    line.strip()[len(_SCRIPT_ERROR_MARK):]
                    for line in (data.get('stdout') or '').splitlines()
                    if line.strip().startswith(_SCRIPT_ERROR_MARK)
                ]
                if said:
                    errors.append(refusal + said[-1])
                    continue
            if label == _LABEL_VERIFY_FILE \
                    and data.get('exit_status') == _EXIT_RELAYED_DIFFERS \
                    and self._relays():
                name = self._source_job().host_id.name
                errors.append(
                    f"The backup that arrived from {name} is not the one"
                    " handed over there (its SHA-256 or size differs): not"
                    f" restored. The backup stays on {name}; run the restore"
                    " again."
                )
                continue
            if label == _LABEL_VERIFY_FILE \
                    and data.get('exit_status') == _EXIT_ARCHIVE_REFUSED:
                errors.append(self._archive_refusal(data.get('stdout')))
                continue
            if label == _LABEL_DOWNLOAD \
                    and data.get('exit_status') in _DOWNLOAD_TOO_LARGE:
                errors.append(
                    "The download stopped at the largest archive the free "
                    f"disk of the server takes ({in_gib(self._download_limit or 0)}"
                    "), or could not write on it (curl status "
                    f"{data.get('exit_status')}). Nothing was restored: free "
                    "space on the server, or restore a smaller archive."
                )
                continue
            if data.get('exit_status', 1) != 0:
                errors.append(
                    f"{refusal}'{label}' exited with status"
                    f" {data.get('exit_status')}"
                )
        return errors

    def _archive_refusal(self, output):
        """Return why «Verify backup file» refused the archive, and what to do.

        :param str output: what the step printed; the line that begins with
            ``_ARCHIVE_REFUSED_MARK`` ends with one of the reasons of
            ``scripts/lib/check_archive.sh``
        :return: the translated error
        :rtype: str
        """
        _ = self.env._
        reason = ""
        for line in (output or "").splitlines():
            if line.strip().startswith(_ARCHIVE_REFUSED_MARK):
                reason = line.strip()[len(_ARCHIVE_REFUSED_MARK):]
        said = {
            "empty": _(
                "The backup file is empty. If it came from a link, the link may"
                " have expired or lead to another address: get a new one that"
                " downloads the file directly. If you sent it, send it again."
            ),
            "web-page": _(
                "What arrived is a web page, not a backup: the link has"
                " probably expired, asks to sign in or opens a download page."
                " Get a new link that downloads the file directly, and restore"
                " from it."
            ),
            "not-archive": _(
                "The file is not a backup Odoo can load. Restore a ZIP with"
                " dump.sql at its top and the filestore folder beside it, as"
                " Odoo's database manager makes it in the zip format."
            ),
            "needs-zip": _(
                "The file is a pg_dump archive, and only a ZIP can be restored."
                " Restore a ZIP with dump.sql, in plain SQL, at its top and the"
                " filestore folder beside it."
            ),
            "damaged": _(
                "The backup is cut or damaged: it could not be read to its"
                " end. Download it or send it again; if it is refused again,"
                " make a new backup at its source."
            ),
            "unreadable": _(
                "The ZIP has a password or a compression Odoo does not read."
                " Make it again as an ordinary ZIP without a password."
            ),
            "no-dump": _(
                "The ZIP has no dump.sql at its top. It must be there, not"
                " inside another folder, with the filestore folder beside it."
            ),
            "no-database": _(
                "The backup holds no Odoo database in plain SQL. Make it again"
                " with Odoo's database manager, in the zip format, or with"
                " pg_dump in its plain format."
            ),
            "cut-dump": _(
                "The database in the backup is cut: dump.sql does not reach its"
                " end. Make a new backup at its source, and check there that"
                " the disk is not full."
            ),
            "newer-server": _(
                "The backup was made on PostgreSQL 18 or later, and this"
                " instance runs PostgreSQL %(version)s, which cannot create"
                " some of Odoo's own tables from it. Restore it into an"
                " instance that runs PostgreSQL 18.",
                version=self._inst().postgres_version,
            ),
            "other-database": _(
                "This backup was made with pg_dump's --create option, which"
                " loads the data into another database instead of the"
                " instance's. Make the backup again without that option and"
                " restore it."
            ),
        }.get(reason) or _("The backup cannot be loaded.")
        return _(
            "%(reason)s Nothing was restored: the instance goes on with the"
            " database it had.",
            reason=said,
        )

    async def on_success(self, results):
        self._sys("✓ Database restored successfully.")
        await self._cleanup_cross_host_handoff()
        inst = self._inst()
        inst.write({"status": "ok", **inst._running_confirmed_vals()})
        if inst.pr_update_error or inst.pr_update_cut_off:
            # The platform's fields (``_PLATFORM_FIELDS``).
            inst.sudo().write({
                "pr_update_error": False, "pr_update_cut_off": False,
            })
        self._record_admin_password(results, loaded=self._loaded_unchecked(results))
        self._call_addon_hook(inst, "_after_restore_hook", "restore")
        self._follow_preview_restore(inst)

    def _follow_preview_restore(self, inst):
        """Queue what a preview's request hears after its restore.

        A request closed with nothing deleting its preview (the delete
        was cancelled, or never queued): the preview goes now, with no
        note saying it is ready. Otherwise its comment or note, written
        by a job of its own queued in this transaction (the provider may
        be away now): «ready», or that its modules could not be updated
        (``pr_update_error``).

        :param inst: the restored ``cloud.instance``
        """
        if not inst.pr_number:
            return
        if inst.pr_state == "closed":
            self._queue_preview_follow_up(inst._remove_closed_preview)
        else:
            self._queue_preview_follow_up(inst._enqueue_preview_note)

    def _queue_preview_follow_up(self, queue):
        """Queue what follows a preview's restore, in a savepoint of its own.

        The restore succeeded whatever happens here: a note or a delete
        that cannot be queued is written to the log, and must not cost
        the restore its outcome.

        :param queue: a callable that queues it
        """
        try:
            with self.env.cr.savepoint():
                queue()
        except Exception as exc:
            if is_concurrency_error(exc):
                raise
            _logger.exception(
                "Restore of %s: what follows it was not queued", self._inst().name,
            )

    async def _cleanup_cross_host_handoff(self):
        """Best-effort removal of the handoff on the *source* host after
        a successful cross-host restore.

        Same-host needs nothing here: ``_remote_path()`` is in the handoff
        itself and the trailing "Remove remote backup file" step already
        removed its directory. On failure the archive is left in place on
        purpose — a retried restore fetches it again instead of dying on
        a missing file; the day-old sweep (``handoff_sweep``) takes it if
        none comes.
        """
        payload = self.job.payload or {}
        if payload.get('mode') != 'from_host':
            return
        source = self._source_job()
        if not source or not source.host_id \
                or source.host_id == self.job.host_id:
            return
        with suppress(Exception):
            async with source.host_id.get_transport() as src_transport:
                await src_transport.run(
                    f"rm -rf {handoff_dir(self.env, source.id)}"
                )
            self._sys("✓ Staged backup removed from the source host.")

    async def on_failure(self, results, errors):
        for err in errors:
            self._sys(f"✗ {err}")
        await self._release_daily_copy(results)
        # The instance still runs on its own database, and keeps its status.
        if not self._as_move() and self._touched_nothing(results):
            return
        await self._drop_copy_left_unfinished(results)
        self._say_what_the_load_left(results)
        reason = self._report_failed_module_update(results)
        self._record_admin_password(results, loaded=self._loaded_unchecked(results))
        inst = self._inst()
        if not inst.pr_number:
            inst.write({"status": "error"})
            return
        # A preview's request hears why its preview did not come up, and
        # the push of a fix to its branch rebuilds it past the alert
        # (``cloud.job._supersedes_hold``). Not past an update that never
        # answered: it may still run on the host, and the rebuild's would
        # run beside it (``pr_update_cut_off``).
        update = (results or {}).get(UPDATE_RESTORED_MODULES_LABEL) or {}
        cut_off = bool(reason) and update.get("exit_status", 0) is None
        inst.write({"status": "error"})
        # The platform's fields (``_PLATFORM_FIELDS``).
        inst.sudo().write({
            "pr_update_error": reason or False, "pr_update_cut_off": cut_off,
        })
        if cut_off:
            self._sys(
                "The update may still be running on the server: a push to"
                " the request's branch rebuilds the preview only once this"
                " job's alert is dismissed, so that two updates never run on"
                " its database at once."
            )
            self._follow_preview_restore(inst)
        elif reason:
            self._sys(
                "Pushing a fix to the request's branch rebuilds the preview"
                " without dismissing the alert."
            )
            self._follow_preview_restore(inst)

    def _say_what_the_load_left(self, results):
        """Say what the error of a load that failed does not.

        A load of a copy not neutralized that never ended answered nothing:
        it may have ended well, or it may be half loaded, so what is there
        is not touched, and nobody is to start it. One to neutralize was
        dropped (``_drop_copy_left_unfinished``). And a production left
        without a database, or with one nobody could read, hears which
        backup holds the one it had. A move is undone by its rollback.

        :param dict results: what the steps answered, by label
        """
        step = (results or {}).get(_LABEL_RESTORE_DB)
        if step is None or self._as_move():
            return
        never_ended = step.get("exit_status", 0) is None
        if never_ended and not self._neutralizes():
            self._sys(f"⚠ {self._left_text('unknown')}")
        if never_ended or self._left_by(step) in ("none", "unknown"):
            self._say_backup_taken_first()

    async def _drop_copy_left_unfinished(self, results):
        """Drop what a load to neutralize left when its step never ended.

        ``restore.sh restore-db`` drops a copy itself when its load or
        its neutralization fails, or when it is stopped. A step that died
        with its process (a KILL, the server restarting) or that the panel
        lost sight of said nothing: what is in the database's place may be
        the copy, not neutralized, for a Start or a rebuild to serve with
        production's scheduled actions and mail on (12-dec-2026). So it is
        dropped, with its filestore, an empty database left in its place
        (``restore.sh drop-copy``), and the log says the instance was left
        without a database; or, when that
        could not be done, that nobody is to start it. A load that is not
        neutralized (a move, a restore of a production that did not ask
        for it, ``_neutralizes``) is never dropped: it is the instance's
        own data.

        :param dict results: what the steps answered
            (``{label: {'stdout': str, 'exit_status': int}}``)
        """
        step = (results or {}).get(_LABEL_RESTORE_DB)
        if not self._neutralizes() or step is None \
                or step.get("exit_status", 0) is not None:
            return
        inst = self._inst()
        dbname = inst.postgres_dbname or "prod"
        # By the end hooks the run's directory, its scripts in it, may be
        # gone (``_discard_staging``), or this attempt adopted a
        # checkpoint that says they were uploaded: a directory of its own
        # for this command, its scripts uploaded again, removed after. The
        # run's is known again then: after a step that ended with no
        # status it is still there, for the run to remove.
        run_dir = (
            self._job_dir_path, self._job_dir_created, self._scripts_uploaded,
        )
        self._job_dir_path = None
        self._job_dir_created = False
        self._scripts_uploaded = False
        dropped = False
        try:
            command = self.run_script(
                "restore.sh", ["drop-copy", self._inst_dir(inst), dbname],
            )
            async with self._host_record.get_transport() as transport:
                try:
                    await self._upload_scripts(transport)
                    answer = await transport.run(command)
                finally:
                    await self._discard_staging(transport)
            dropped = answer.exit_status == 0
        except Exception as exc:
            if is_concurrency_error(exc):
                raise
            _logger.warning(
                "Restore of %s: the copy its load left was not dropped: %s",
                inst.name, exc,
            )
        finally:
            (
                self._job_dir_path, self._job_dir_created,
                self._scripts_uploaded,
            ) = run_dir
        if dropped:
            self._sys(
                f"✗ '{_LABEL_RESTORE_DB}' never ended: what it loaded, not"
                " neutralized, was dropped; the instance was left without a"
                " database. Restore again."
            )
        else:
            self._sys(
                f"✗ '{_LABEL_RESTORE_DB}' never ended, and what it loaded"
                f" could not be dropped: the database {dbname} may hold the"
                " copy, not neutralized. Odoo was left stopped: do not start"
                " it; restore again."
            )

    async def on_abort(self, exc):
        """A restore cut off halfway fails as one whose step failed.

        A connection to the host that dropped, or a step out of its time
        (its cap), ends the run with no outcome:
        the instance stayed as the cut left it, Odoo stopped from the
        load on, with nothing saying so. Once a step ran the restore
        closes as ``on_failure`` closes it, the step that never answered
        counted as failed. Before its steps nothing changed on the host
        and the instance keeps its status.

        Nor when only the steps before Odoo's stop ran, or were cut
        (``_touched_nothing``): the restore closes as one that failed before
        its steps.

        :param Exception exc: what stopped the run
        """
        if self._touched_nothing(self._step_results):
            self._sys(f"✗ {type(exc).__name__}: {exc}")
            await self._release_daily_copy(self._step_results)
            return
        await self._fail_cut_off_run(exc)

    async def on_cancelled_running(self, results, exc):
        """A restore stopped before it stopped Odoo keeps the instance's status.

        Closed as one stopped before its steps (``on_abort``): what ran
        touched nothing of the instance (``_touched_nothing``). Otherwise as
        any job's stop.

        :param results: what the steps answered, or None before them
        :param JobCancelled exc: the stop
        """
        if results is not None and self._touched_nothing(results):
            results = None
        await super().on_cancelled_running(results, exc)

    def _touched_nothing(self, results):
        """Whether nothing of the instance was touched when the restore ended.

        The steps that bring the archive and read it write into the job's
        directory alone, Odoo running meanwhile; «Stop Odoo service» comes
        after them. Of a move, whose Odoo is down already on its old server,
        only the relay that begins its plan counts.

        :param dict results: what the steps answered, those of the job's
            earlier attempts among them, or None before them
        :return: whether no other step ran or was cut (``_running_step``)
        :rtype: bool
        """
        ran = set(results or ())
        if self._running_step:
            ran.add(self._running_step)
        if self._as_move():
            plan = (self._checkpoint_data or {}).get("plan") or []
            return bool(plan) and plan[0][0] == LABEL_RELAY \
                and ran <= {LABEL_RELAY}
        return ran <= {_LABEL_DOWNLOAD, LABEL_RELAY, _LABEL_VERIFY_FILE}


class DiscardHandoffExecutor(AbstractSSHExecutor):
    """Remove the archive a ``backup_download`` handed over, on its host.

    Queued by a ``from_host`` restore that will not run any more
    (``RestoreInstanceExecutor.on_cancelled_queued`` and
    ``on_never_run``): the transaction that says so never reaches a host
    itself. Hidden, so it waits for nothing on the host and nothing
    waits for it; a host that cannot be reached keeps the archive for
    the day-old sweep.

    Also queued by the hourly cleanup of backups for a backup the
    instance's server served (``cloud.job.cron_cleanup_backup_attachments``):
    then its file server is stopped and its directory removed
    (``backup_download.sh unserve``).

    Payload:
        source_job_id: the download whose handoff goes. Its directory is
            recomputed from it (``handoff_dir``), on the host only: it is
            neither stored nor logged.
        generation: the delivery the instance's server served, when it
            is one; its directory and its file server are named from it.
    """

    _job_type = "discard_handoff"
    # A job of the host, queued from a restore's own transaction: it
    # waits for nothing (see above).
    _waits_for_instance_jobs = False

    # A host away for a moment is tried again rather than given up on.
    _retry_on_connection_loss = True

    def get_commands(self):
        """Return the one step that removes the handoff, or nothing.

        With a generation, the step stops the file server that served it
        and removes its directory (``unserve``); a generation that is not
        one the panel makes removes nothing.
        """
        payload = self.job.payload or {}
        source_id = payload.get('source_job_id')
        if not str(source_id or '').isdigit():
            return []
        generation = payload.get('generation')
        if generation is not None:
            if not GENERATION_RE.match(str(generation)):
                return []
            return [(
                "Stop serving the backup and remove it",
                self.run_script("backup_download.sh", [
                    "unserve", download_container(generation),
                    handoff_dir(self.env, int(source_id), generation),
                ]),
            )]
        return [(
            "Remove the handed-over archive",
            f"rm -rf {handoff_dir(self.env, int(source_id))}",
        )]

    async def on_success(self, results):
        """Say it is done, without saying where it was."""
        self._sys("✓ The handed-over archive is gone.")
