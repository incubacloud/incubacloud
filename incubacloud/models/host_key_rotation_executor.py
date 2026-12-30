"""Rotate the SSH key the panel signs in to a server with.

``host_key_rotation``, a button of the server's page and ``manage_host``'s
``rotate_key`` in the MCP. Only for a server that signs in with a key the
panel can read and whose host key it trusts
(``cloud.host._key_rotation_refusal``, asked again as the job starts).

The state is the host's, so that every attempt of the job, and the next
job, goes on from where the last one stopped:

- nothing half done: the next run starts at step 1;
- ``key_file_pending``, a new key installed or being installed: it goes on
  from step 2 with that key;
- ``previous_key_public``, an old key replaced and still on the server
  (its private half kept encrypted in ``key_file_previous``, to check the
  server refuses it): it only removes it (step 5), and never replaces the
  key again;
- ``discarded_key_public``, a new key given up and maybe still on the
  server: it is removed first, and the rotation goes on;
- none of them, and this job's own rotation in the audit: an earlier
  attempt of this job finished it, and nothing is done again.

Every change of the server runs under a lock of the host's rotation, held
until the script ended, once the database read under it still says what
this attempt expects, on the server (address, port, user and host key)
this attempt connected to (:meth:`_change_server`): two attempts of the
job never change the server at once, nor one on a state another moved. A
lock another attempt holds puts this one back in the queue.

The steps:

1. A new Ed25519 key, stored encrypted in ``key_file_pending`` and
   committed before anything reaches the server.
2. With the old key, ``rotate_panel_key.sh add``: the new key beside the
   old one in every account that lists it, with the same options. Only as
   root (the panel's account, or its ``sudo`` without a password, measured
   here): the key changes in every account, and step 5 puts the old one
   back in all of them should the new one fail. Without it the rotation is
   refused here, nothing changed (a new key an earlier attempt installed is
   given up, as in step 3).
3. A connection of its own with the new key only (same user, port and
   pinned host key): ``true``, and ``sudo -n true`` where the old key had
   sudo. A refused login or sudo undoes steps 1 and 2: the pending key is
   cleared in the database first, its public half kept as
   ``discarded_key_public``, and only once the database says the panel
   signs in with the old key is the new line removed from the server. A
   connection that cannot be made is tried again; if it never is, the new
   key stays installed beside the old one and the job fails.
4. One transaction: ``key_file`` takes the new key, ``key_file_pending`` is
   cleared, ``previous_key_public`` and ``key_file_previous`` take the old
   one, ``key_switch_undated`` is set, and the audit and the notice say so.
   Written only when the database still holds what step 3 tested; a commit
   that raised is read back before anything else. Once committed, the
   change is dated again (``security_key_changed_at``) and
   ``key_switch_undated`` cleared: a job that started before that instant
   may have read the old key. A worker that died before leaves the next
   attempt to date it, and so does an attempt that could not date it,
   which parks the job without removing the old key.
5. Once no job of the panel whose attempt started before step 4 still
   runs (they read the old key as they started and may connect with it
   again), and at least :data:`OLD_KEY_GRACE_S` after it:
   ``rotate_panel_key.sh list`` prints a record of each line of the old key
   the removal would take off, which the host keeps
   (``previous_key_records``, added to by every attempt, cleared with the
   rest of the rotation's state): a line ``put-back`` could not write back
   as it is (a tab in it) fails the job with nothing removed, the warning
   naming its file. ``rotate_panel_key.sh drop`` then removes the old
   key's lines from every account that has the new key beside them,
   through the job's session, which stays open for the whole job, and
   prints a record of each line it removed, kept too; then a new
   connection with the new key alone. If that fails, and the database
   still holds the state this step started from (read under the host's
   row lock, held until the script ended), ``rotate_panel_key.sh
   put-back`` puts the recorded lines back as they were, in the files they
   were in, through that same session, whether or not the new key's lines
   are still there; whatever it answered, a new connection with the old
   key alone then tries it, before the session closes; and the job fails
   with ``host_key_rotation_failed`` (:class:`NewKeyLost`). Once the old
   key signs in, one transaction gives the panel the old key back
   (``key_file``) and the new key up (``discarded_key_public``, removed
   first by the next run), and the alert says the rotation can be run
   again; an old key that does not sign in leaves the fields as they were,
   and the alert names both keys and asks for the provider's console. A
   removal that raised said nothing of what it took off: the new key is
   tried on a connection of its own, and when it does not sign in the
   recorded lines go back through the session while it still runs a
   command; with the session gone, the old key is tried on a connection of
   its own and switched back to when it signs in, and neither signing in
   is the critical alert. The removal of a key given up
   (``discarded_key_public``) lists the lines of the key in use first, and
   proves that key on a connection of its own after it: one refused gets
   them put back the same way, and still refused fails the job with the
   critical alert.
   The old key's own connection must then be refused at authentication
   (``key_file_previous``) for the account the panel connects as.
   ``previous_key_public`` and ``key_file_previous`` are cleared, the change
   dated then (``security_key_changed_at``), and the alerts settled, in one
   transaction.

   The case nothing covers: the job's session itself dies (its connection,
   or the worker) after a removal that left the new key refused and before
   the old key's return. The old key is gone and the new one is not
   accepted, and no session is left to put either back: the server's owner
   signs in from the provider's console and puts the panel's key back. A
   worker that dies after a removal that left the new key in is no such
   case: the panel signs in with it.

The server accepts a key the panel has not stored in two cases only, both
written in the alerts and the documentation: between steps 4 and 5 the old
key, which the panel still holds then (``key_file_previous``); and a line
the panel could not remove (a file it must not change, an account without
the new key, a key let in from elsewhere, a rotation given up by hand).

A failure in steps 1 to 4 raises ``host_key_rotation_failed`` (critical), as
does a new key that does not sign in once the old key is removed (the old
key put back). Any other end of step 5 raises ``host_key_old_not_removed``
(warning), as the panel signs in with the new key. Where a new run can do
better (a wait past :data:`OLD_KEY_WAIT_MAX`, a removal that stopped,
another server of the panel that signs in to the same machine with the
old key, which nothing is removed for) ``previous_key_public`` stays, and
Rotate SSH Key again repeats step 5; where it cannot (a file that cannot
be changed, an account without the new key, a key let in from elsewhere)
the rotation ends and the alert says what is left by hand. A
rotation that completes closes both alerts, its warning the one of its
old key's fingerprint (a warning is raised a key, by its fingerprint, so
that another key's is never closed with it). No private key, plain or
encrypted, goes to the job's log, payload or checkpoint, the audit or an
alert, and an error the panel did not word itself is told by its type.
"""
import asyncio
import base64
import errno
import logging
from contextlib import asynccontextmanager
from datetime import timedelta

import asyncssh
from psycopg2.errors import LockNotAvailable

from odoo import fields
from odoo.tools.translate import LazyTranslate

from odoo.addons.queue_job.exception import RetryableJobError

from ._concurrency import is_concurrency_error
from .abstract_executor import (
    CANCELLED_WHILE_RUNNING,
    AbstractSSHExecutor,
    JobCancelled,
    JobParked,
    JobRefused,
    JobWorkerLost,
    is_transient_connection_error,
)
from .cloud_alert import alert_join, alert_text
from .cloud_host import OLD_KEY_LEFT_ALERT, PUBLIC_KEY_COMMENT
from .transport import SSHTransport

_logger = logging.getLogger(__name__)
_lt = LazyTranslate(__name__)

#: A failure of steps 1 to 4: critical, the panel still signs in with the
#: old key or the rotation stopped half way.
ROTATION_FAILED_ALERT = "host_key_rotation_failed"
#: The server's side, in ``scripts/``.
SCRIPT = "rotate_panel_key.sh"
#: ``rotate_panel_key.sh``: the key to keep is not in the account's own
#: file, and nothing was touched.
EXIT_KEEP_MISSING = 3
#: ``rotate_panel_key.sh drop``: a file changed meanwhile; a new run may
#: finish it.
EXIT_AGAIN = 7
#: Exit statuses of ``rotate_panel_key.sh`` after which nothing was
#: touched: a wrong argument (2), the key to keep missing from the
#: account's own file (3).
UNTOUCHED = (2, EXIT_KEEP_MISSING)
#: Seconds from step 4 before the old key may go: a connection that read
#: the old key just before it is given 30 s to connect and 30 s to sign in
#: (``cloud.host.ssh_connect_kwargs``), and 15 s more.
OLD_KEY_GRACE_S = 75
#: Seconds between two looks at the jobs that still run with the old key.
OLD_KEY_WAIT_RETRY_S = 30
#: How long the removal waits for them, from step 4. Past it the old key
#: is left, with ``host_key_old_not_removed``: a job of the panel runs for
#: hours at most (a restore of a large database), and a key replaced must
#: not stay valid for days because a job hangs.
OLD_KEY_WAIT_MAX = timedelta(hours=6)
#: An attempt that started this long after step 4's time counts as one
#: started before it. The time is written again once step 4 committed,
#: and this covers the clocks of the panel's other workers and a worker
#: that died before it was (Fable's review of 9-dec-2026: 45 to 60 s).
STARTED_BEFORE_MARGIN = timedelta(seconds=60)
#: Seconds before each new try to reach the server with the new key (step
#: 3, and the check after step 5): a timeout or a network error only.
TEST_CONNECT_DELAYS = (5, 10, 20)
#: Seconds one such try waits for the server.
TEST_CONNECT_TIMEOUT = 20
#: Seconds the commands of such a try (``true``, ``sudo -n true``) may run.
TEST_COMMAND_TIMEOUT = 30
#: Seconds ``rotate_panel_key.sh`` may run: it reads a few small files.
SCRIPT_TIMEOUT = 300
#: The advisory lock of a host's rotation (``pg_advisory_xact_lock``, with
#: the host's id), held while an attempt changes the server.
ROTATION_LOCK_NS = 0x0C10D112
#: How ``rotate_panel_key.sh drop`` begins the record of a line it removed
#: (``@line <file> <line>``, each in base64), which ``put-back`` reads back.
RECORD_PREFIX = "@line "
#: How ``rotate_panel_key.sh list`` names a file with a line of the key
#: ``put-back`` could not write back as it is (``@unsafe <file>``, in
#: base64).
UNSAFE_PREFIX = "@unsafe "
#: ``rotate_panel_key.sh list``: such a line was found, and nothing may be
#: removed.
EXIT_UNSAFE = 5
#: Exit statuses of ``rotate_panel_key.sh drop`` after which a removal is
#: over: everything it could remove is gone, and what is left (4) a new run
#: would leave too.
DROP_OVER = (0, 4)
#: What a try of a key that did not sign in says (:meth:`_try_key`), as a
#: clause.
TRY_REASONS = {
    "denied": "the server refused it",
    "command": "it signed in, and could not run a command",
    "sudo": "it signed in, and could not run sudo",
    "none": "the panel no longer held it",
}


def _diagnosis(exc):
    """Return what may be said of *exc*: its type, and a code for a few.

    An exception the panel did not word itself may carry anything it was
    given (a row's values, a command's output): the log, the alerts and
    the audit get its type, the code of an SSH disconnection and the name
    of an OS error, never its text.

    :param Exception exc: the exception
    :rtype: str
    """
    name = type(exc).__name__
    if isinstance(exc, asyncssh.DisconnectError):
        return f"{name}, code {exc.code}"
    if isinstance(exc, OSError) and exc.errno:
        return f"{name}, {errno.errorcode.get(exc.errno, exc.errno)}"
    return name


class KeyRotationFailed(JobRefused):
    """The rotation stopped at one of its steps, and says where and why.

    A verdict of the job's own, logged as a warning like a refusal: its
    message is the whole story, and the alert carries it.
    """

    def __init__(self, step, message):
        """Keep the step and the message.

        :param int step: the step, 1 to 5
        :param str message: what happened, and what is left
        """
        super().__init__(message)
        self.step = step


class NewKeyLost(KeyRotationFailed):
    """Step 5: the new key does not sign in once the old one is removed.

    The old key is put back first, through the session that removed it,
    and a connection of its own proves it; once proven, the panel signs in
    with it again. Otherwise the panel signs in with the new key since step
    4, so it may have lost its way in: critical, whatever step 4 did.
    """


def _new_key_file():
    """Return a new Ed25519 private key as ``key_file`` stores one.

    :return: base64 of the OpenSSH private key
    :rtype: str
    """
    key = asyncssh.generate_private_key("ssh-ed25519", comment=PUBLIC_KEY_COMMENT)
    return base64.b64encode(key.export_private_key("openssh")).decode()


def _import(key_file):
    """Return the ``asyncssh`` key of a ``key_file`` value.

    :param str key_file: base64 of an OpenSSH or PEM private key
    """
    return asyncssh.import_private_key(base64.b64decode(key_file))


class HostKeyRotationExecutor(AbstractSSHExecutor):
    """Replace the server's SSH key with a new one, on the server and in the panel."""

    _job_type = "host_key_rotation"
    _failure_alert_code = ROTATION_FAILED_ALERT

    #: The old key's private half, while this attempt holds it (steps 1 to
    #: 5 in one attempt): step 5 checks that the server refuses it.
    _old_key_file = None
    #: Whether the panel's account runs ``sudo`` without a password, as the
    #: last measure said; ``None`` for root, which needs none.
    _sudo = None
    #: Why the old key is still on the server after step 5, or ``""``.
    _old_key_left = ""
    #: Jobs that started before step 4 and still run past
    #: :data:`OLD_KEY_WAIT_MAX`, as ``pre_run_checks`` found them.
    _wait_over = ()
    #: The step this attempt is at, for the alert of an error no step
    #: words itself (a connection lost while the script ran).
    _step = None
    #: Whether this attempt ended the rotation (``_finish``), its alerts
    #: settled in the same transaction.
    _finished = False
    #: Whether an earlier attempt of this job finished the rotation.
    _done_before = False
    #: The server this attempt connected to (address, port, user, host
    #: key), as the job's transaction read it to open the session: every
    #: change of the server and of the rotation's state is checked
    #: against it.
    _target = None
    #: The fingerprint of the key this rotation replaces: its warning's.
    _old_fingerprint = None
    #: The key in use and the old key to remove (``key_file``,
    #: ``previous_key_public``) as ``pre_run_checks`` waited for them, or
    #: None when it did not run: the run goes on only from that pair.
    _waited_for = None
    #: The pending key this attempt made (step 1), which no earlier attempt
    #: can have installed; a pending key read from the host's state may be
    #: on the server already.
    _pending_made = None
    #: The records the last run of ``rotate_panel_key.sh`` printed
    #: (:data:`RECORD_PREFIX`): public key lines, never copied to the log.
    _script_records = ()
    #: The files the last run of ``rotate_panel_key.sh list`` named as
    #: holding a line ``put-back`` could not write back
    #: (:data:`UNSAFE_PREFIX`), decoded.
    _script_unsafe = ()
    #: The records of the old key's lines step 5's removal printed, which
    #: ``put-back`` restores with the host's (``previous_key_records``)
    #: should the new key not sign in.
    _removed_records = ()

    @staticmethod
    def _enqueue_refusal(env, host_id, instance_id):
        """Return why a rotation of *host_id*'s key cannot be queued, or None.

        Asked by ``cloud.job.enqueue`` and ``retry_job``: a host that cannot
        rotate is refused there (``cloud.host._key_rotation_refusal``), never
        one whose rotation is half done.

        :param env: the caller's environment
        :param int host_id: the job's host
        :param instance_id: unused, the job is the host's
        :rtype: str | None
        """
        host = env["cloud.host"].browse(host_id)
        return host._key_rotation_refusal() if host.exists() else None

    # ── The host's state ──────────────────────────────────────────────────

    def _read_state(self):
        """Return the rotation's state as the database holds it now.

        Read on a cursor of its own, READ COMMITTED: what another attempt
        committed since this one started is seen.

        :return: ``key`` (``key_file``), ``pending``, ``previous``,
            ``previous_key`` (``key_file_previous``), ``records``
            (``previous_key_records``), ``discarded``, ``changed_at``,
            ``undated``, ``user`` and ``target``
        :rtype: dict
        """
        with self.env["cloud.job"]._fresh_env() as env:
            host = env["cloud.host"].sudo().browse(self._host().id)
            return {
                "key": host.key_file or "",
                "pending": host.key_file_pending or "",
                "previous": host.previous_key_public or "",
                "previous_key": host.key_file_previous or "",
                "records": host.previous_key_records or "",
                "discarded": host.discarded_key_public or "",
                "changed_at": host.security_key_changed_at,
                "undated": host.key_switch_undated,
                "user": host.user,
                "target": self._target_of(host),
            }

    @staticmethod
    def _target_of(host):
        """Return the server *host* signs in to: address, port, user, host key.

        :param host: a ``cloud.host``
        :rtype: tuple
        """
        return (
            host.ip_address or "", host.port, host.user or "",
            host._known_hosts_material(host.known_hosts_key),
        )

    def _on_target(self, target):
        """Return whether *target* is still the server this attempt began on.

        :param tuple target: as :meth:`_target_of` returns it
        :rtype: bool
        """
        return self._target is None or target == self._target

    def _fingerprint_of_line(self, line):
        """Return the SHA256 fingerprint of a public line, or None.

        :param str line: an OpenSSH public line
        :rtype: str | None
        """
        try:
            return asyncssh.import_public_key(line).get_fingerprint("sha256")
        except Exception:  # noqa: BLE001 — a line that cannot be read has none
            return None

    def _locked_host(self, env):
        """Return the job's host on *env*, its row locked until *env* commits.

        ``FOR NO KEY UPDATE``: the rows that point at the host (metrics,
        instances) take a key-share lock on it, which ``FOR UPDATE`` would
        make fail to serialize in their REPEATABLE READ transactions (the
        rule of the incident of 7-nov-2026, ``cloud_instance_metrics.py``).

        :param env: a durable environment
        """
        env.cr.execute(
            "SELECT id FROM cloud_host WHERE id = %s FOR NO KEY UPDATE",
            (self._host().id,),
        )
        return env["cloud.host"].sudo().browse(self._host().id)

    def _public_line(self, key_file):
        """Return the OpenSSH public line of a ``key_file`` value.

        :param str key_file: base64 of a private key
        :rtype: str
        """
        return self.env["cloud.host"]._openssh_public_line(_import(key_file))

    def _rotated_before(self):
        """Return whether this job already switched the host or ended a rotation.

        Its audit row of step 4, committed with the switch, or of the end
        (``_finish``), committed with it: with nothing half done on the
        host, an earlier attempt of this job finished the rotation, its own
        or one another job had left half way, and this one must not start
        another.

        :rtype: bool
        """
        with self.env["cloud.job"]._fresh_env() as env:
            return bool(env["cloud.audit.log"].search_count([
                ("job_id", "=", self.job.id),
                ("action", "in", ("Host SSH key rotated", "Host SSH key rotation finished")),
            ], limit=1))

    # ── Before the run ────────────────────────────────────────────────────

    def pre_run_checks(self):
        """Refuse a host that cannot rotate, and wait before removing an old key.

        A rotation half done goes on (``cloud.host._key_rotation_refusal``):
        what it left on the server is the job's to finish or undo. One with
        an old key to remove waits (:meth:`_wait_for_old_key_users`).

        :raises JobRefused: when the host cannot rotate its key
        :raises RetryableJobError: while jobs that read the old key run
        """
        super().pre_run_checks()
        refusal = self._host()._key_rotation_refusal()
        if refusal:
            self._write_system_direct(f"⚠ {refusal}")
            raise JobRefused(refusal)
        self._wait_for_old_key_users()

    def _jobs_with_old_key(self, changed_at):
        """Return the panel's jobs that run an attempt started before *changed_at*.

        Any job of the panel, on any server: a restore from another server
        connects to this one, and so does a job of each of its instances.
        Read from queue_job, whose ``started`` is an attempt that runs now:
        a job parked or waiting reads the key again as its next attempt
        starts. This job is not counted.

        :param datetime changed_at: when step 4 replaced the key; None
            when the database does not say, and nothing is waited for
        :rtype: list[int]
        """
        if not changed_at:
            return []
        with self.env["cloud.job"]._fresh_env() as env:
            return env["cloud.job"].search([
                ("queue_job_id.state", "=", "started"),
                ("id", "!=", self.job.id),
                ("queue_job_id.date_started", "<", changed_at + STARTED_BEFORE_MARGIN),
            ]).ids

    def _wait_for_old_key_users(self):
        """Put the job back while the old key may still be in use.

        Only with an old key to remove: until :data:`OLD_KEY_GRACE_S` after
        step 4, and while a job that started before it still runs, every
        :data:`OLD_KEY_WAIT_RETRY_S`, off the retry budget. Past
        :data:`OLD_KEY_WAIT_MAX` the job goes on, and step 5 leaves the old
        key (``_wait_over``). The pair it judged, the key in use and the
        old one, is kept (``_waited_for``): ``before_execute`` goes on only
        from it.

        :raises RetryableJobError: while it waits
        """
        state = self._read_state()
        if state["previous"] and state["undated"]:
            self._date_the_switch_late(state)
            state = self._read_state()
        self._waited_for = (state["key"], state["previous"])
        changed_at = state["changed_at"]
        if not state["previous"] or not changed_at:
            return
        now = fields.Datetime.now()
        blockers = self._jobs_with_old_key(changed_at)
        if now >= changed_at + timedelta(seconds=OLD_KEY_GRACE_S) and not blockers:
            return
        if blockers and now >= changed_at + OLD_KEY_WAIT_MAX:
            self._wait_over = blockers
            return
        self.job._note_once(self.job.env._(
            "Waiting for the jobs that started with the old key to end before"
            " removing it: tried again every 30 s, for 6 hours at most. The"
            " server's other jobs wait behind this one meanwhile.",
        ))
        raise RetryableJobError(
            f"Jobs {blockers} may still use the old key; deferring.",
            seconds=OLD_KEY_WAIT_RETRY_S, ignore_retry=True,
        )

    def _date_the_switch_late(self, state):
        """Date step 4 now, for an attempt that died before it dated it.

        ``key_switch_undated``, set with step 4 and cleared once it was
        dated after its commit: still set, the worker died in between, and
        a job may have started with the old key after the date step 4
        wrote. Dating it now makes the removal wait for every job that
        started before this instant (:meth:`_wait_for_old_key_users`).

        :param dict state: the rotation's state, as read
        """
        with self._durable_env() as env:
            host = self._locked_host(env)
            if (
                host.key_switch_undated and host.key_file == state["key"]
                and host.previous_key_public == state["previous"]
            ):
                host.write({
                    "security_key_changed_at": fields.Datetime.now(),
                    "key_switch_undated": False,
                })
                self._sys("The switch to the new key was dated now: the attempt that made it stopped before.")

    # ── The run ───────────────────────────────────────────────────────────

    def get_commands(self):
        """No steps of their own: ``before_execute`` rotates."""
        return []

    async def before_execute(self, transport):
        """Go on with the rotation from where the host's state says.

        :param transport: the job's connection, signed in with
            ``key_file`` as this attempt read it
        :raises JobRefused: when the database names another server than
            the one the session signed in to, nothing touched
        :raises RetryableJobError: when the key in use or the old key to
            remove changed since ``pre_run_checks`` waited for them,
            nothing touched: the next attempt waits for the new pair
        :raises KeyRotationFailed: when a step failed
        :raises JobParked: once the new key is in use, while the old one
            waits for the jobs that read it, or for step 4 to be dated
        """
        state = self._read_state()
        # The server the session signed in to: the job's transaction, as
        # the session and _connect_with read it.
        self._target = self._target_of(self._host().sudo())
        if state["target"] != self._target:
            raise JobRefused(
                "The server's address, port, user or host key changed while "
                "this job started: nothing was done. Run Rotate SSH Key again."
            )
        if (
            self._waited_for is not None
            and (state["key"], state["previous"]) != self._waited_for
        ):
            self._sys("The rotation moved on since this attempt began: it tries again.")
            raise RetryableJobError(
                "The rotation's keys changed since the wait; trying again.",
                seconds=OLD_KEY_WAIT_RETRY_S, ignore_retry=True,
            )
        if state["previous"]:
            await self._remove_old_key(transport, state)
            return
        if state["discarded"]:
            self._sys("A key a rotation gave up may still be on the server: removing it first.")
            await self._drop_discarded(transport)
            if self._read_state()["discarded"]:
                raise KeyRotationFailed(1, (
                    "A key an earlier rotation gave up could not be removed from "
                    "the server yet (see the job's log): nothing was rotated. "
                    "Run Rotate SSH Key again, which removes it first."
                ))
        if not state["pending"] and self._rotated_before():
            self._done_before = True
            self._sys("✓ An earlier attempt of this job finished the rotation.")
            return
        old = self._host().sudo().key_file or ""
        if state["key"] != old:
            raise JobRefused(
                "The server's SSH key changed while this job waited: nothing "
                "was rotated. Run Rotate SSH Key again."
            )
        self._old_key_file = old
        self._old_fingerprint = _import(old).get_fingerprint("sha256")
        self._step = 1
        pending = state["pending"] or self._store_pending(old)
        self._sys(
            "New key: "
            f"{_import(pending).get_fingerprint('sha256')}; it replaces "
            f"{_import(old).get_fingerprint('sha256')}."
        )
        await self._install(transport, old, pending)
        await self._test(transport, old, pending)
        self._switch(old, pending)
        self._date_the_switch(old, pending)
        state = self._read_state()
        if state["key"] != pending:
            raise KeyRotationFailed(4, (
                "The rotation was undone by another run of this job while it "
                "tested the new key: the panel signs in with the old one."
            ))
        if not state["previous"]:
            # Another run of this job got here first and removed the old key.
            self._sys("✓ Another run of this job finished the rotation.")
            return
        if state["undated"]:
            # Not dated after its commit: a job may have read the old key
            # since the date step 4 wrote. The next attempt dates it
            # (_date_the_switch_late) and waits from then.
            self._sys(
                "The switch to the new key could not be dated: the old key is "
                "removed by the next attempt."
            )
            await self._discard_staging(transport)
            raise JobParked(
                "The switch to the new key waits to be dated.",
                seconds=OLD_KEY_WAIT_RETRY_S,
            )
        await self._wait_then_remove(transport, state)

    # ── Steps 1 to 4 ──────────────────────────────────────────────────────

    def _store_pending(self, old):
        """Step 1: generate the new key and commit it as the pending one.

        Under the host's row lock: another attempt that stored one first
        has its key used, and a key changed meanwhile stops the job.

        :param str old: ``key_file`` as this attempt signs in with it
        :return: the pending key, as ``key_file`` stores one
        :rtype: str
        :raises JobRefused: when the key or the state moved, nothing done
        """
        with self._durable_env() as env:
            host = self._locked_host(env)
            if (
                host.previous_key_public or host.key_file != old
                or not self._on_target(self._target_of(host))
            ):
                raise JobRefused(
                    "The server's SSH key changed while this job started: "
                    "nothing was rotated. Run Rotate SSH Key again."
                )
            if host.key_file_pending:
                return host.key_file_pending
            pending = _new_key_file()
            host.write({"key_file_pending": pending})
        self._pending_made = pending
        return pending

    async def _measure_sudo(self, transport):
        """Read whether the panel's account runs ``sudo`` without a password.

        :param transport: a connection signed in as that account
        :return: None for root, else whether ``sudo -n true`` passed
        :rtype: bool | None
        """
        if self._read_state()["user"] == "root":
            return None
        result = await transport.run("sudo -n true")
        return result.exit_status == 0

    def _script(self, *args):
        """Return the command that runs ``rotate_panel_key.sh`` *args*, as root when it can.

        :rtype: str
        """
        command = self.run_script(SCRIPT, [str(a) for a in args])
        return f"sudo -n {command}" if self._sudo else command

    async def _run_script(self, transport, *args, data=None):
        """Run ``rotate_panel_key.sh`` *args* and copy what it said to the log.

        Its records (:data:`RECORD_PREFIX`) are kept in
        :attr:`_script_records` instead: whole key lines, which the log
        does without; the files ``list`` names (:data:`UNSAFE_PREFIX`) in
        :attr:`_script_unsafe`.

        :param bytes data: what the script reads on its input, or None
        :return: its exit status
        :rtype: int
        """
        command = self._script(*args)
        await self._upload_scripts(transport)
        if data is None:
            result = await transport.run(command, timeout=SCRIPT_TIMEOUT)
        else:
            result = await transport.run_with_stdin(command, data, timeout=SCRIPT_TIMEOUT)
        records, unsafe = [], []
        for line in (result.stdout or "").splitlines():
            if line.startswith(RECORD_PREFIX):
                records.append(line.strip())
            elif line.startswith(UNSAFE_PREFIX):
                try:
                    unsafe.append(base64.b64decode(
                        line[len(UNSAFE_PREFIX):].strip(), validate=True,
                    ).decode())
                except ValueError:
                    unsafe.append("?")
            elif line.strip():
                self._sys(line.strip())
        self._script_records = tuple(records)
        self._script_unsafe = tuple(unsafe)
        return result.exit_status

    async def _change_server(self, transport, expect, *args, data=None, lock_row=False):
        """Run ``rotate_panel_key.sh`` *args* while the database says *expect*.

        Under the advisory lock of the host's rotation
        (:data:`ROTATION_LOCK_NS`), on a cursor of its own held until the
        script ended: no other attempt changes the server meanwhile. The
        state is read again once the lock is held, on a fresh cursor; one
        that no longer is what this attempt expects, or no longer names the
        server this attempt connected to, runs nothing: another run moved
        the rotation on, and it is its own. A lock that another attempt
        holds past ``DURABLE_LOCK_TIMEOUT`` is not that: this attempt is
        put back in the queue, and the next one reads where it stands.

        :param transport: a session on the server
        :param expect: called with :meth:`_read_state`; True to go on
        :param bytes data: what the script reads on its input, or None
        :param bool lock_row: whether the host's row is locked too, before
            the state is read: no step of another attempt (``_finish``,
            ``_switch_back``) commits until the script ended
        :return: the script's exit status, or None when nothing ran
        :rtype: int | None
        :raises RetryableJobError: when another attempt holds the lock
        """
        try:
            with self._durable_env() as env:
                env.cr.execute(
                    "SELECT pg_advisory_xact_lock(%s, %s)",
                    (ROTATION_LOCK_NS, self._host().id),
                )
                if lock_row:
                    self._locked_host(env)
                state = self._read_state()
                if not expect(state) or not self._on_target(state["target"]):
                    self._sys("Another run of this job changed the rotation: the server was left as it is.")
                    return None
                return await self._run_script(transport, *args, data=data)
        except LockNotAvailable as exc:
            self._sys("Another run of this job is changing the server: this one tries again later.")
            raise RetryableJobError(
                "Another attempt holds the rotation's lock; trying again.",
                seconds=OLD_KEY_WAIT_RETRY_S,
            ) from exc

    async def _install(self, transport, old, pending):
        """Step 2: put the new key beside the old one on the server.

        A script that refused (the old key is not in the account's own
        file), or an account without ``sudo``, touched nothing in this
        attempt: the pending key is discarded. One that did part of it is
        undone (:meth:`_discard`), and so is a pending key an earlier
        attempt stored, which it may have installed: only a key this
        attempt made (:attr:`_pending_made`) is surely not on the server.

        :raises KeyRotationFailed: when the new key is not installed
        """
        self._step = 2
        self._sudo = await self._measure_sudo(transport)
        user = self._read_state()["user"]
        earlier = pending != self._pending_made
        if self._sudo is False:
            left = await self._discard(
                transport, old, pending, signed_in=False, on_server=earlier,
            )
            raise KeyRotationFailed(2, (
                f"{user} cannot run sudo without a password: the rotation "
                "needs root on the server, to change the key in every "
                "account that lists it. "
            ) + (
                f"The new key an earlier attempt installed was given up.{left}"
                if earlier else "Nothing was changed."
            ))
        status = await self._change_server(
            transport,
            lambda state: state["key"] == old and state["pending"] == pending,
            "add", user, self._public_line(old), self._public_line(pending),
        )
        if status == 0:
            return
        if status is None:
            raise KeyRotationFailed(2, (
                "Another run of this job changed the rotation while this one "
                "installed the new key: this one stopped there."
            ))
        refused = status == EXIT_KEEP_MISSING
        left = await self._discard(
            transport, old, pending, signed_in=False,
            on_server=earlier or not refused,
        )
        if refused:
            raise KeyRotationFailed(2, (
                f"The panel's key is not in the authorized_keys of {user}: "
                "the server lets the panel in some other way, so the key "
                "cannot be rotated from the panel. "
            ) + (
                f"The new key an earlier attempt installed was given up.{left}"
                if earlier else "Nothing was changed."
            ))
        raise KeyRotationFailed(2, (
            f"The new key could not be installed (exit {status}, see the "
            f"job's log): the panel still signs in with the old one.{left}"
        ))

    @asynccontextmanager
    async def _connect_with(self, key_file):
        """Open a connection to the server signed in with *key_file* alone.

        The server's address, port, user and trusted host key are the
        job's; no password, no agent and no other key or way of signing in
        is offered, so that a login proves *key_file* alone.

        :param str key_file: the private key, as ``key_file`` stores one
        :return: an async context manager yielding an ``SSHTransport``
        """
        kwargs = dict(self._host().sudo().ssh_connect_kwargs())
        kwargs.pop("password", None)
        kwargs.update({
            "client_keys": [base64.b64decode(key_file)],
            "agent_path": None,
            "password_auth": False,
            "kbdint_auth": False,
            "gss_auth": False,
            "host_based_auth": False,
            "connect_timeout": TEST_CONNECT_TIMEOUT,
        })
        async with asyncssh.connect(**kwargs) as conn:
            yield SSHTransport(conn)

    async def _try_key(self, key_file, sudo, attempts=len(TEST_CONNECT_DELAYS) + 1):
        """Sign in with *key_file* alone and run what the panel needs.

        :param str key_file: the private key to try
        :param bool sudo: whether ``sudo -n true`` must pass too
        :param int attempts: tries for a connection that cannot be made
        :return: ``ok``, ``denied`` (refused at authentication, the one
            proof that the server does not take the key), ``command`` (it
            signed in, and ``true`` failed), ``sudo`` (it signed in without
            sudo) or ``unreachable``
        :rtype: str
        """
        for attempt in range(1, attempts + 1):
            try:
                async with self._connect_with(key_file) as conn:
                    if (await conn.run("true", timeout=TEST_COMMAND_TIMEOUT)).exit_status != 0:
                        return "command"
                    if sudo and (
                        await conn.run("sudo -n true", timeout=TEST_COMMAND_TIMEOUT)
                    ).exit_status != 0:
                        return "sudo"
                    return "ok"
            except asyncssh.PermissionDenied:
                return "denied"
            except Exception as exc:  # noqa: BLE001 — only a cut is tried again
                if not is_transient_connection_error(exc) or attempt == attempts:
                    _logger.info(
                        "host_key_rotation: job %s could not sign in to test a "
                        "key: %s", self.job.id, _diagnosis(exc),
                    )
                    return "unreachable"
                delay = TEST_CONNECT_DELAYS[attempt - 1]
                self._sys(f"… The server did not answer; trying again in {delay} s.")
                await asyncio.sleep(delay)
        return "unreachable"

    async def _test(self, transport, old, pending):
        """Step 3: sign in with the new key alone, as the old one did.

        A refused login, or a refused sudo where the old key had it, undoes
        the rotation; a server that cannot be reached leaves it as it is.

        :raises KeyRotationFailed: when the new key is not proven
        """
        self._step = 3
        verdict = await self._try_key(pending, bool(self._sudo))
        if verdict == "ok":
            self._sys("✓ The new key signs in.")
            return
        if verdict == "unreachable":
            raise KeyRotationFailed(3, (
                "The server could not be reached to test the new key. It is "
                "installed beside the old one, which the panel still signs in "
                "with: run Rotate SSH Key again to go on."
            ))
        left = await self._discard(
            transport, old, pending, signed_in=verdict in ("sudo", "command"),
        )
        if verdict == "sudo":
            raise KeyRotationFailed(3, (
                "The new key signs in, but cannot run sudo without a password "
                "as the old one can: it was removed, and the panel still signs "
                f"in with the old one.{left}"
            ))
        if verdict == "command":
            raise KeyRotationFailed(3, (
                "The new key signs in, but the server does not let it run a "
                "command: it was removed, and the panel still signs in with "
                f"the old one.{left}"
            ))
        raise KeyRotationFailed(3, (
            "The server refused the new key: it was removed, and the panel "
            f"still signs in with the old one.{left}"
        ))

    async def _discard(self, transport, old, pending, signed_in, on_server=True):
        """Undo steps 1 and 2: the database first, then the server.

        The pending key is cleared only while it is the one this attempt
        installed, and in the same transaction its public half becomes
        ``discarded_key_public``: a worker that dies before the line left
        the server leaves the next run what to remove. The line is removed
        only once the database, read under the lock of the rotation, says
        the panel signs in with another key (:meth:`_drop_discarded`).
        When the new key signed in, its sign-ins until now stay the panel's
        (``security_previous_key_fingerprint``): it was the panel's own
        test.

        :param bool signed_in: whether the server let the new key in
        :param bool on_server: whether step 2 may have changed the server
        :return: what was left on the server, as a sentence to append, or
            ``""``
        :rtype: str
        """
        with self._durable_env() as env:
            host = self._locked_host(env)
            if host.key_file_pending == pending:
                vals = {"key_file_pending": False}
                if on_server and host.discarded_key_public:
                    # Another key given up still waits for its removal
                    # (before_execute removes it first): kept, and this
                    # one named in the log for a person to remove.
                    _logger.warning(
                        "host_key_rotation: job %s gave up the key %s while another "
                        "one given up was still on cloud.host(id=%s)",
                        self.job.id, _import(pending).get_fingerprint("sha256"),
                        host.id,
                    )
                elif on_server:
                    vals["discarded_key_public"] = self._public_line(pending)
                if signed_in:
                    vals.update({
                        "security_previous_key_fingerprint":
                            _import(pending).get_fingerprint("sha256"),
                        "security_key_changed_at": fields.Datetime.now(),
                    })
                host.write(vals)
        if not on_server:
            return ""
        return await self._drop_discarded(transport)

    async def _drop_discarded(self, transport):
        """Remove from the server the key a rotation gave up.

        ``discarded_key_public``, kept beside the key the panel signs in
        with: removed while the database says the panel signs in with
        another, then cleared once the removal is over
        (:data:`DROP_OVER`) as root. One that stopped stays, for the next
        run, and so does one removed without ``sudo``: only the panel's
        own account was looked at, and the others may still list it.

        The lines of the key in use are listed first
        (``rotate_panel_key.sh list``), and nothing is removed when one of
        them could not be written back as it is; after the removal, the key
        in use is proven on a connection of its own
        (:meth:`_prove_the_key_in_use`), its lines put back from that list
        when it does not sign in.

        :param transport: a session on the server
        :return: what was left on the server, as a sentence to append, or
            ``""``
        :rtype: str
        :raises KeyRotationFailed: when the key in use does not sign in
            after the removal, even with its lines put back
        """
        state = self._read_state()
        line = state["discarded"]
        if not line or not state["key"]:
            return ""
        self._sudo = await self._measure_sudo(transport)
        active = self._public_line(state["key"])

        def unchanged(now):
            """Whether the key given up and the key in use are still the ones read."""
            return (
                now["discarded"] == line and now["key"] == state["key"]
                and active.split()[1] != line.split()[1]
            )

        listed = await self._change_server(
            transport, unchanged, "list", state["user"], active,
        )
        if listed is None:
            return ""
        if listed != 0:
            return (
                " Its line may still be in an authorized_keys of the server: "
                "the lines of the key in use could not be listed before its "
                + (
                    f"removal ({', '.join(self._script_unsafe)} has a line of it "
                    "with a tab or another control character, which the panel "
                    "could not write back as it is)."
                    if listed == EXIT_UNSAFE else
                    f"removal (exit {listed}, see the job's log)."
                )
            )
        records = self._script_records
        try:
            status = await self._change_server(
                transport, unchanged, "drop", state["user"], active, line,
            )
        except (JobCancelled, RetryableJobError):
            raise
        except Exception as exc:
            if not is_concurrency_error(exc):
                await self._prove_the_key_in_use(transport, state, records)
            raise
        if status not in (None, *UNTOUCHED):
            await self._prove_the_key_in_use(transport, state, records)
        as_root = self._sudo is not False
        if status in DROP_OVER and as_root:
            with self._durable_env() as env:
                host = self._locked_host(env)
                if host.discarded_key_public == line:
                    host.write({"discarded_key_public": False})
        if status is None or (status == 0 and as_root):
            return ""
        return (
            " Its line may still be in an authorized_keys of the server (see "
            "the job's log): nobody holds that key any more, and it can be "
            "removed by hand."
        )

    async def _prove_the_key_in_use(self, transport, state, records):
        """Prove the key in use still signs in after a key given up was removed.

        A new connection with ``key_file`` alone. One that does not sign in
        gets that key's lines put back as ``list`` printed them before the
        removal (*records*), through *transport*, while the database still
        says the panel signs in with it, and is tried again.

        :param transport: the session that removed the key given up
        :param dict state: the rotation's state the removal started from
        :param records: ``@line`` records of the key in use, from ``list``
        :raises KeyRotationFailed: critical, when it still does not sign in
        """
        key = state["key"]
        verdict = await self._try_key(key, bool(self._sudo))
        if verdict == "ok":
            return
        user = state["user"]
        fingerprint = _import(key).get_fingerprint("sha256")
        self._sys(
            f"The key in use {fingerprint} did not sign in once the key given up "
            f"was removed: putting back its {len(records)} line(s) through the "
            "job's session."
        )
        status = None
        try:
            status = await self._change_server(
                transport, lambda now: now["key"] == key, "put-back", user,
                self._public_line(key),
                data="".join(f"{record}\n" for record in records).encode(),
                lock_row=True,
            )
        except JobCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 — the key is tried all the same
            _logger.warning(
                "host_key_rotation: job %s could not put the key in use back: %s",
                self.job.id, _diagnosis(exc),
            )
        proof = await self._try_key(key, bool(self._sudo))
        if proof == "ok":
            self._sys("✓ The lines of the key in use were put back, and it signs in again.")
            return
        raise KeyRotationFailed(self._step or 1, (
            f"The key the panel signs in with ({fingerprint}) did not sign in "
            "once the key a rotation gave up was removed "
            f"({TRY_REASONS.get(verdict, 'the server could not be reached')}), "
            "and still did not once its lines were "
            + ("put back" if status == 0 else
               f"being put back, which ended with exit {status} (see the job's log)"
               if status is not None else "being put back (see the job's log)")
            + f": {TRY_REASONS.get(proof, 'the server could not be reached')}. "
            "The panel may have no way into the server left: sign in from the "
            "provider's console, put the panel's key back in the authorized_keys "
            f"of {user} and look at the SSH server, then run Rotate SSH Key again."
        ))

    def _switch(self, old, pending):
        """Step 4: the panel signs in with the new key from now on.

        One transaction, under the host's row lock, only when the database
        still holds *old* in use and *pending* installed: ``key_file``,
        ``key_file_pending``, ``previous_key_public``, the audit's row and
        the notice. A commit that raised is read back: done, the run goes
        on; not done, the job fails and nothing is undone, the next run
        going on from step 2. When the database holds something else,
        another run of this job moved it: nothing is written, and the
        caller reads where it stands.

        :raises KeyRotationFailed: when the commit did not happen
        """
        self._step = 4
        old_fingerprint = _import(old).get_fingerprint("sha256")
        new_fingerprint = _import(pending).get_fingerprint("sha256")
        try:
            with self._durable_env() as env:
                host = self._locked_host(env)
                if (
                    host.key_file != old or host.key_file_pending != pending
                    or not self._on_target(self._target_of(host))
                ):
                    return
                self._sys(f"The panel signs in with the new key {new_fingerprint} from now on.")
                host._write_key_rotation_step({
                    "key_file": pending,
                    "key_file_pending": False,
                    "previous_key_public": self._public_line(old),
                    "key_file_previous": old,
                    "key_switch_undated": True,
                })
                env["cloud.audit.log"].sudo().create({
                    "action": "Host SSH key rotated",
                    "host_id": host.id,
                    "job_id": self.job.id,
                    "details": f"{old_fingerprint} → {new_fingerprint}",
                })
                self._tell_rotation(env, host)
        except Exception as exc:
            if is_concurrency_error(exc) or self._read_state()["key"] != pending:
                raise KeyRotationFailed(4, (
                    "The new key is installed and tested, but the panel could "
                    f"not store it ({_diagnosis(exc)}): it still signs in "
                    "with the old one. Run Rotate SSH Key again to go on."
                )) from exc
            _logger.warning(
                "host_key_rotation: job %s, the commit of the new key raised "
                "and was stored: %s", self.job.id, _diagnosis(exc),
            )

    def _date_the_switch(self, old, pending):
        """Date step 4 again, now that it is committed.

        ``security_key_changed_at`` was read as step 4 wrote, before its
        commit: a job that started in between read the old key. Written
        again here, after the commit, it is the instant from which every
        job reads the new one (:meth:`_jobs_with_old_key`). Not written
        when the database no longer holds the switch; one that fails
        leaves ``key_switch_undated`` set, and ``before_execute`` parks the
        job for the next attempt to date it (:meth:`_date_the_switch_late`).

        :param str old: the key replaced
        :param str pending: the key in use since step 4
        """
        old_line = self._public_line(old)
        try:
            with self._durable_env() as env:
                host = self._locked_host(env)
                if host.key_file == pending and host.previous_key_public == old_line:
                    host.write({
                        "security_key_changed_at": fields.Datetime.now(),
                        "key_switch_undated": False,
                    })
        except Exception as exc:  # noqa: BLE001 — the next attempt dates it
            if is_concurrency_error(exc):
                raise
            _logger.warning(
                "host_key_rotation: job %s could not date the switch again: %s",
                self.job.id, _diagnosis(exc),
            )

    def _tell_rotation(self, env, host):
        """Email the Administrators, the account's holder and whoever asked.

        As an added known key is told (``cloud.host.known.key``), with no
        daily quota. One that fails is logged and rolled back to its
        savepoint: the rotation stands.

        :param env: the durable environment of step 4
        :param host: the ``cloud.host`` on *env*
        """
        Notice = env["cloud.session.notice"].sudo()
        actor = env.user
        managers = env.ref("incubacloud.group_cloud_manager").sudo().all_user_ids
        recipients = (managers | Notice._session_notice_holders() | actor).filtered(
            lambda user: user.active and not user.share,
        )
        try:
            with env.cr.savepoint():
                # No origin: a job has no request to read a country or a
                # browser from.
                Notice._session_notify(recipients, "panel_key", {
                    "server": host.name, "actor": actor.name or actor.login,
                    "by": actor.id,
                }, origin={})
        except Exception as exc:  # noqa: BLE001 - the rotation stands
            if is_concurrency_error(exc):
                raise
            _logger.warning(
                "host_key_rotation: could not tell of the rotation on "
                "cloud.host(id=%s): %s", host.id, _diagnosis(exc),
            )

    # ── Step 5 ────────────────────────────────────────────────────────────

    async def _wait_then_remove(self, transport, state):
        """Remove the old key in this attempt if nothing may still use it.

        The old key stays valid :data:`OLD_KEY_GRACE_S` more, for the
        connections that read it just before step 4; the worker waits it
        out, as a later attempt would no longer hold the old key to prove
        it refused (:meth:`_remove_from_server`). A job that started before
        step 4 and still runs leaves the removal to a later attempt, once
        it ended. The removal goes on from *state*, the one step 4 left:
        one that moved meanwhile is another run's.

        :param dict state: the rotation's state after step 4
        :raises JobParked: while such a job runs
        """
        if not self._jobs_with_old_key(state["changed_at"]):
            self._sys(
                f"Waiting {OLD_KEY_GRACE_S} s before removing the old key, for "
                "the connections that read it just before."
            )
            await asyncio.sleep(OLD_KEY_GRACE_S)
            if not self._jobs_with_old_key(state["changed_at"]):
                await self._remove_old_key(transport, state)
                return
        self._sys(
            "Jobs that started with the old key still run: it is removed once "
            "they end. The server's other jobs wait behind this one meanwhile."
        )
        await self._discard_staging(transport)
        raise JobParked(
            "The old key waits for the jobs that read it.",
            seconds=OLD_KEY_GRACE_S,
        )

    async def _remove_old_key(self, transport, state):
        """Step 5: take the old key off the server's accounts.

        The rotation is over (``_finish``) once the new key signs in after
        a removal that ended (:data:`DROP_OVER`), whatever it could not
        remove: a new run would not remove it either, and the alert says
        what is left. It is not when the wait ran out, the removal did not
        run or stopped half way, or another server of the panel signs in to
        the same machine with the old key (``cloud.host._key_rotation_twins``,
        which the warning names): a new run repeats this step. None of these
        fails the job, as the panel signs in with the new key; a new key
        that does not sign in after the removal does (:class:`NewKeyLost`),
        the old key put back first, and so does a line of the old key that
        could not be put back as it is, nothing removed.

        :param transport: a session on the server
        :param dict state: the rotation's state
        """
        self._step = 5
        self._old_fingerprint = self._fingerprint_of_line(state["previous"])
        if self._wait_over:
            self._old_key_left = _lt(
                "jobs %(jobs)s started with it and still run after %(hours)s "
                "hours. Run Rotate SSH Key again once they end.",
                jobs=", ".join(f"#{i}" for i in self._wait_over),
                hours=f"{OLD_KEY_WAIT_MAX.total_seconds() / 3600:g}",
            )
            return
        try:
            over = await self._remove_from_server(transport, state)
        except (JobCancelled, KeyRotationFailed, RetryableJobError):
            raise
        except Exception as exc:  # noqa: BLE001 — the new key is in use
            if is_concurrency_error(exc):
                raise
            _logger.warning(
                "host_key_rotation: job %s, the removal of the old key "
                "stopped: %s", self.job.id, _diagnosis(exc),
            )
            self._old_key_left = _lt(
                "its removal stopped (%(reason)s). Run Rotate SSH Key again to "
                "remove it.",
                reason=_diagnosis(exc),
            )
            return
        if over:
            self._finish(state)

    async def _remove_from_server(self, transport, state):
        """Remove the old key and prove the new one, or put the old one back.

        Through *transport*, the job's session, which stays open for the
        whole job: the old key's lines are listed through it first and
        their records stored on the host (:meth:`_store_records`), then
        removed through it, the records the removal printed stored too; a
        new connection then tries the new key alone, and a failure puts
        those lines back through the same session
        (:meth:`_put_the_old_key_back`), which fails the job. A removal
        that raised is looked at first (:meth:`_after_a_drop_that_raised`).

        :param transport: a session on the server
        :param dict state: the rotation's state
        :return: whether the rotation is over
        :rtype: bool
        :raises KeyRotationFailed: when a line of the old key could not be
            put back as it is, nothing removed
        :raises NewKeyLost: when the new key does not sign in after the
            removal
        :raises RetryableJobError: when a file changed while the old key
            was removed: the next attempt finishes it
        """
        new, old_line = state["key"], state["previous"]
        user = state["user"]
        self._sudo = await self._measure_sudo(transport)
        if self._sudo is False:
            self._old_key_left = _lt(
                "%(user)s cannot run sudo without a password, so only its own "
                "keys could be changed: nothing was removed. Run Rotate SSH "
                "Key again once it can, to remove it.",
                user=user,
            )
            return False
        # Another server of the panel that signs in to this machine with
        # the old key, given it since the rotation began, would lose its
        # access with it.
        with self.env["cloud.job"]._fresh_env() as env:
            twins = env["cloud.host"].browse(self._host().id)._key_rotation_twins(
                old_line.split()[1],
            )
            names = ", ".join(f"'{twin.name}'" for twin in twins)
        if names:
            self._old_key_left = _lt(
                "the panel also signs in to this machine with it as %(names)s, "
                "so it was not removed: that access would go with it. Give "
                "each server its own key, then run Rotate SSH Key again to "
                "remove it.",
                names=names,
            )
            return False
        self._pass_no_return("Remove the old key")

        def unchanged(now):
            """Whether the database still holds the state step 5 started from."""
            return now["key"] == new and now["previous"] == old_line

        new_line = self._public_line(new)
        self._removed_records = ()
        listed = await self._change_server(
            transport, unchanged, "list", user, old_line, new_line,
        )
        if listed is None:
            return False
        if listed == EXIT_UNSAFE:
            raise KeyRotationFailed(5, (
                f"A line of the old key {self._old_fingerprint or '?'} in "
                f"{', '.join(self._script_unsafe) or '?'} has a tab or another "
                "control character, which the panel could not write back as it "
                "is should the new key not sign in once the old one is removed: "
                "nothing was removed. Write that line without it, then run "
                "Rotate SSH Key again."
            ))
        if listed != 0:
            self._old_key_left = _lt(
                "its lines could not be listed before its removal (exit "
                "%(status)s, see the job's log), so nothing was removed. Run "
                "Rotate SSH Key again to remove it.",
                status=listed,
            )
            return False
        if not self._store_records(state, self._script_records):
            self._sys("Another run of this job changed the rotation: the server was left as it is.")
            return False
        try:
            status = await self._change_server(
                transport, unchanged, "drop", user, new_line, old_line,
            )
        except (JobCancelled, RetryableJobError):
            raise
        except Exception as exc:
            if not is_concurrency_error(exc):
                await self._after_a_drop_that_raised(transport, state)
            raise
        if status is None:
            return False
        self._removed_records = self._script_records
        try:
            self._store_records(state, self._removed_records)
        except Exception as exc:  # noqa: BLE001 — the new key is proven first
            _logger.warning(
                "host_key_rotation: job %s could not store the records of the "
                "removal: %s", self.job.id, _diagnosis(exc),
            )
        verdict = await self._try_key(new, bool(self._sudo))
        if verdict != "ok":
            await self._put_the_old_key_back(transport, state, verdict)
        if status == EXIT_AGAIN:
            self._sys("A file changed while the old key was removed: trying again.")
            raise RetryableJobError(
                "A file changed while the old key was removed; trying again.",
                seconds=OLD_KEY_WAIT_RETRY_S,
            )
        if status not in DROP_OVER:
            self._old_key_left = _lt(
                "the new key is not in the authorized_keys of %(user)s, so the "
                "server lets the panel in some other way: nothing was removed. "
                "Remove it where the server lists it, or run Rotate SSH Key "
                "again.",
                user=user,
            ) if status == EXIT_KEEP_MISSING else _lt(
                "its removal stopped (exit %(status)s, see the job's log). Run "
                "Rotate SSH Key again to remove it.",
                status=status,
            )
            return False
        left = []
        if status != 0:
            left.append(_lt(
                "a file the panel must not change, or an account without the "
                "new key beside it, still lists it (see the job's log)"
            ))
        left.append(await self._old_key_refused(state))
        left = [item for item in left if item]
        if left:
            self._old_key_left = _lt(
                "%(why)s. Remove it by hand.", why=alert_join("; ", left),
            )
        return True

    def _store_records(self, state, records):
        """Add *records* to the old key's lines the host keeps, each once.

        ``previous_key_records``, written under the host's row lock only
        while the database holds the state step 5 started from: what one
        attempt listed or removed, another one puts back should its
        removal's answer have been lost.

        :param dict state: the rotation's state step 5 started from
        :param records: ``@line`` records, as the script prints them
        :return: whether the database still holds that state
        :rtype: bool
        """
        with self._durable_env() as env:
            host = self._locked_host(env)
            if (
                host.key_file != state["key"]
                or host.previous_key_public != state["previous"]
                or not self._on_target(self._target_of(host))
            ):
                return False
            kept = (host.previous_key_records or "").splitlines()
            merged = list(dict.fromkeys([*kept, *records]))
            if merged != kept:
                host._write_key_rotation_step({"previous_key_records": "\n".join(merged)})
        return True

    def _records_to_put_back(self):
        """Return the records of the old key's lines to put back.

        The host's (``previous_key_records``), then those this attempt's
        removal printed, each once; a database that cannot be read leaves
        this attempt's alone.

        :rtype: list[str]
        """
        try:
            stored = self._read_state()["records"].splitlines()
        except Exception as exc:  # noqa: BLE001 — this attempt's are still put back
            _logger.warning(
                "host_key_rotation: job %s could not read the records of the old "
                "key's lines: %s", self.job.id, _diagnosis(exc),
            )
            stored = []
        return list(dict.fromkeys([*stored, *self._removed_records]))

    def _lost_clause(self, state, verdict):
        """Return the clause that the new key did not sign in after the removal.

        :param dict state: the rotation's state step 5 started from
        :param str verdict: what :meth:`_try_key` said of the new key
        :rtype: str
        """
        return (
            f"The new key {_import(state['key']).get_fingerprint('sha256')} did "
            f"not sign in once the old one {self._old_fingerprint or '?'} was "
            f"removed ({TRY_REASONS.get(verdict, 'the server could not be reached')})"
        )

    async def _after_a_drop_that_raised(self, transport, state):
        """Find the key that signs in when the removal raised.

        A removal that raised or timed out did not say what it took off.
        The new key is tried first, on a connection of its own: one that
        signs in leaves the caller's error to end the step as before. While
        the job's session still runs a command, the old key's lines go back
        through it from the records the host keeps, ``list``'s before the
        removal (:meth:`_put_the_old_key_back`). With the session gone, the
        old key is tried on a connection of its own: one that signs in gives
        the panel it back (:meth:`_switch_back`), and neither signing in is
        the critical alert, as the panel may have lost its way in.

        :param transport: the job's session, which ran the removal
        :param dict state: the rotation's state step 5 started from
        :raises NewKeyLost: when the new key does not sign in
        """
        verdict = await self._try_key(state["key"], bool(self._sudo))
        if verdict == "ok":
            return
        try:
            await transport.run("true", timeout=TEST_COMMAND_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 — the session is gone
            _logger.info(
                "host_key_rotation: job %s, the session did not run a command "
                "after the removal raised: %s", self.job.id, _diagnosis(exc),
            )
        else:
            await self._put_the_old_key_back(transport, state, verdict)
        lost = (
            f"{self._lost_clause(state, verdict)}, and the job's session ended "
            "with the removal, so nothing could be put back through it"
        )
        old = state["previous_key"] or self._old_key_file
        proof = await self._try_key(old, bool(self._sudo)) if old else "none"
        if proof == "ok":
            if self._switch_back(state, old):
                self._sys("The old key still signs in, and the panel signs in with it again.")
                raise NewKeyLost(5, (
                    f"{lost}; a new connection signs in with the old key. The "
                    "panel is back on its previous key, and the new one was given "
                    "up: the next run removes it from the server first. Run "
                    "Rotate SSH Key again to retry the rotation."
                ))
            raise NewKeyLost(5, (
                f"{lost}; a new connection signs in with the old key, but another "
                "run of this job changed the rotation meanwhile: sign in with a "
                "key of yours and look at its authorized_keys and its SSH server, "
                "then run Rotate SSH Key again."
            ))
        raise NewKeyLost(5, (
            f"{lost}; a new connection could not sign in with the old key either "
            f"({TRY_REASONS.get(proof, 'the server could not be reached')}). The "
            "panel may have no way into the server left: sign in from the "
            "provider's console, put the panel's key back in the authorized_keys "
            f"of {state['user']} and look at the SSH server, then run Rotate SSH "
            "Key again."
        ))

    async def _put_the_old_key_back(self, transport, state, verdict):
        """Put the old key's lines back as they were, try it, then fail the job.

        ``rotate_panel_key.sh put-back`` fed the records of the lines the
        removal took off (:meth:`_records_to_put_back`), through
        *transport*, the session that removed them: each line returns as it
        was, with its options, in the file it was in, whether or not the new
        key's line is still there. Only while the database, read under the
        host's row lock held until the script ended, still holds the state
        step 5 started from: a rotation another run moved on is its own, and
        this attempt puts nothing back. Whatever ``put-back`` answered, all
        put back, part of it or an answer lost, a new connection with the
        old key alone (``true``, and ``sudo -n true`` where the panel's
        account is not root) then tries it, while *transport* is still
        open, and the panel signs in with the old key again once it signs in
        (:meth:`_switch_back`). One that does not leaves the rotation half
        done (``previous_key_public``), and the message names both keys.

        :param transport: the session that removed the old key
        :param dict state: the rotation's state step 5 started from
        :param str verdict: what :meth:`_try_key` said of the new key
        :raises NewKeyLost: always, saying whether the old key is back and
            signs in, and asking for the provider's console when not
        """
        user = state["user"]
        records = self._records_to_put_back()
        self._sys(
            f"Putting back {len(records)} line(s) of the old key "
            f"{self._old_fingerprint or '?'} through the session that removed them."
        )

        def unchanged(now):
            """Whether the database still holds the state step 5 started from."""
            return now["key"] == state["key"] and now["previous"] == state["previous"]

        status = moved = None
        try:
            status = await self._change_server(
                transport, unchanged, "put-back", user, state["previous"],
                data="".join(f"{record}\n" for record in records).encode(),
                lock_row=True,
            )
            moved = status is None
        except JobCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 — the old key is tried all the same
            _logger.warning(
                "host_key_rotation: job %s could not put the old key back: %s",
                self.job.id, _diagnosis(exc),
            )
        lost = self._lost_clause(state, verdict)
        if moved:
            raise NewKeyLost(5, (
                f"{lost}, and another run of this job changed the rotation "
                "meanwhile: this one did not put the old key back. That run's "
                "log says where the rotation stands."
            ))
        if status == 0:
            put = "the old key was put back as it was through the session that removed it"
        elif status is None:
            put = (
                "the old key was being put back through the session that removed "
                "it, and its answer was lost (see the job's log)"
            )
        else:
            put = (
                "the old key was put back in part through the session that "
                f"removed it (exit {status}, see the job's log)"
            )
        old = state["previous_key"] or self._old_key_file
        proof = await self._try_key(old, bool(self._sudo)) if old else "none"
        if proof == "ok":
            if self._switch_back(state, old):
                self._sys("The old key was put back, signs in again, and the panel signs in with it again.")
                raise NewKeyLost(5, (
                    f"{lost}: {put}, and a new connection signs in with it. The "
                    "panel is back on its previous key, and the new one was "
                    "given up: the next run removes it from the server first. "
                    "Run Rotate SSH Key again to retry the rotation."
                ))
            self._sys("The old key was put back, and signs in again.")
            raise NewKeyLost(5, (
                f"{lost}: {put}, and a new connection signs in with it. The panel "
                "signs in with the new key, so it may have lost its access to the "
                "server: sign in with a key of yours and look at its "
                "authorized_keys and its SSH server, then run Rotate SSH Key again."
            ))
        raise NewKeyLost(5, (
            f"{lost}: {put}, but a new connection could not sign in with it "
            f"({TRY_REASONS.get(proof, 'the server could not be reached')}). The "
            "panel may have no way into the server left: sign in from the "
            "provider's console, put the panel's key back in the authorized_keys "
            "of the account it signs in as and look at the SSH server, then run "
            "Rotate SSH Key again."
        ))

    def _switch_back(self, state, old):
        """Make the panel sign in with the old key again, the new one given up.

        Once the old key is back on the server and a connection of its own
        proved it: one transaction, under the host's row lock, only while
        the database still holds the state step 5 started from. ``key_file``
        takes the old key back, the rest of the rotation's state is cleared,
        and the new key, which may still be on the server, becomes
        ``discarded_key_public``, removed first by the next run, as
        :meth:`_discard` leaves a key given up. The audit says so. A commit
        that raised is read back.

        :param dict state: the rotation's state step 5 started from
        :param str old: the old key's private half, as ``key_file`` stores one
        :return: whether the panel signs in with the old key now
        :rtype: bool
        """
        new_fingerprint = _import(state["key"]).get_fingerprint("sha256")
        try:
            with self._durable_env() as env:
                host = self._locked_host(env)
                if (
                    host.key_file != state["key"]
                    or host.previous_key_public != state["previous"]
                    or not self._on_target(self._target_of(host))
                ):
                    return False
                vals = {
                    "key_file": old,
                    "previous_key_public": False,
                    "previous_key_records": False,
                    "key_file_previous": False,
                    "key_switch_undated": False,
                }
                if host.discarded_key_public:
                    # As in _discard: the other key given up is kept, and
                    # this one named in the log for a person to remove.
                    _logger.warning(
                        "host_key_rotation: job %s gave up the key %s while another "
                        "one given up was still on cloud.host(id=%s)",
                        self.job.id, new_fingerprint, host.id,
                    )
                else:
                    vals["discarded_key_public"] = self._public_line(state["key"])
                host._write_key_rotation_step(vals)
                env["cloud.audit.log"].sudo().create({
                    "action": "Host SSH key rotation undone",
                    "host_id": host.id,
                    "job_id": self.job.id,
                    "details": f"{new_fingerprint} → {self._old_fingerprint or '?'}",
                })
        except Exception as exc:  # noqa: BLE001 — read back below
            _logger.warning(
                "host_key_rotation: job %s, the switch back to the old key "
                "raised: %s", self.job.id, _diagnosis(exc),
            )
            try:
                return self._read_state()["key"] == old
            except Exception:  # noqa: BLE001 — not known: not switched
                return False
        return True

    async def _old_key_refused(self, state):
        """Prove the server refuses the old key, or say why it is not proven.

        Only a refusal at authentication proves it, and only for the
        account the panel connects as: other accounts, and an
        ``AuthorizedKeysCommand``, may still take it. Tried with the old
        key's private half, kept since step 4 (``key_file_previous``).

        :param dict state: the rotation's state
        :return: ``""`` when refused, else what is left, as a clause
        :rtype: str
        """
        old = state["previous_key"] or self._old_key_file
        user = state["user"]
        if not old:
            return _lt(
                "the panel no longer held it to check that the server refuses "
                "it for %(user)s", user=user,
            )
        verdict = await self._try_key(old, False, attempts=1)
        if verdict == "denied":
            return ""
        if verdict == "unreachable":
            return _lt(
                "the server could not be reached to check that it refuses it "
                "for %(user)s", user=user,
            )
        return _lt(
            "the server still lets it in as %(user)s, from a file or a command "
            "the panel did not change", user=user,
        )

    def _finish(self, state):
        """End the rotation: the old key no longer counts as on the server.

        Under the host's row lock, only while the database holds the state
        this step started from. The change is dated now
        (``security_key_changed_at``): the old key's sign-ins until its
        removal are the panel's jobs'. The alerts are settled in the same
        transaction, so that a worker that dies before ``on_success`` loses
        neither the warning nor the end; and so is the audit's row of the
        end, under this job, which its next attempt reads
        (:meth:`_rotated_before`).

        :param dict state: the rotation's state step 5 started from
        """
        with self._durable_env() as env:
            host = self._locked_host(env)
            if (
                host.previous_key_public != state["previous"]
                or host.key_file != state["key"]
                or not self._on_target(self._target_of(host))
            ):
                return
            host.write({
                "previous_key_public": False,
                "previous_key_records": False,
                "key_file_previous": False,
                "security_key_changed_at": fields.Datetime.now(),
            })
            env["cloud.audit.log"].sudo().create({
                "action": "Host SSH key rotation finished",
                "host_id": host.id,
                "job_id": self.job.id,
                "details": f"{self._old_fingerprint or '?'} "
                + ("may still be on the server" if self._old_key_left else "removed"),
            })
            Alert = env["cloud.alert"].sudo()
            job = env["cloud.job"].browse(self.job.id)
            Alert.resolve_alert(ROTATION_FAILED_ALERT, host=host)
            if self._old_key_left:
                Alert.raise_alert(
                    OLD_KEY_LEFT_ALERT, self._old_key_left_message(host),
                    level="warning", host=host, job=job, key=self._old_fingerprint,
                )
            else:
                Alert.resolve_alert(OLD_KEY_LEFT_ALERT, host=host, key=self._old_fingerprint)
        self._finished = True
        if self._old_key_left:
            self._sys(f"⚠ {self.env._(self._old_key_left_message(self._host()))}")
        else:
            self._sys(
                "✓ The old key was removed from the authorized_keys the panel "
                f"could change, and the server refuses it for {state['user']}."
            )

    def _old_key_left_message(self, host, kept=False):
        """Return the warning that the old key may still sign in.

        :param host: the ``cloud.host``
        :param bool kept: whether the rotation stays half done (step 5 is
            repeated), the old key still counting as the panel's
        :return: a lazy text, for ``raise_alert``
        :rtype: odoo.tools.translate.LazyGettext
        """
        if self._old_fingerprint:
            message = _lt(
                "The panel signs in to %(host)s with its new SSH key, but the "
                "old one (%(key)s) may still sign in there: %(why)s",
                host=host.name, key=self._old_fingerprint, why=self._old_key_left,
            )
        else:
            message = _lt(
                "The panel signs in to %(host)s with its new SSH key, but the "
                "old one may still sign in there: %(why)s",
                host=host.name, why=self._old_key_left,
            )
        if kept:
            message = alert_text("%s %s", message, _lt(
                "Until it is removed, a sign-in with it from the panel's "
                "addresses counts as the panel's."
            ))
        return message

    # ── The end ───────────────────────────────────────────────────────────

    async def on_success(self, results):
        """Close the failure alert, and say the old key is left when it is.

        A rotation that this attempt ended settled its alerts as it ended
        (``_finish``); one an earlier attempt ended, or another run moved,
        is left as they are.

        :param dict results: unused, the job has no steps of its own
        """
        Alert = self.env["cloud.alert"]
        host = self._host()
        Alert.resolve_alert(ROTATION_FAILED_ALERT, host=host)
        if self._finished or self._done_before or not self._old_key_left:
            return
        message = self._old_key_left_message(
            host, kept=bool(self._read_state()["previous"]),
        )
        self._sys(f"⚠ {self.env._(message)}")
        Alert.raise_alert(
            OLD_KEY_LEFT_ALERT, message, level="warning", host=host, job=self.job,
            key=self._old_fingerprint,
        )

    async def on_abort(self, exc):
        """Say where the rotation stopped, in the alert and the audit.

        A host refused before anything ran raises nothing of its own. Once
        step 4 is done the panel signs in with the new key: a stop then
        (an error of step 5, a worker lost) is the warning that the old key
        is left, unless the new key itself stopped signing in
        (:class:`NewKeyLost`). An error the panel did not word itself is
        told by its type (:func:`_diagnosis`).

        :param Exception exc: what stopped the run
        """
        if isinstance(exc, JobWorkerLost):
            reason = "the job's worker was lost"
        elif isinstance(exc, JobRefused):
            reason = str(exc)
        else:
            reason = _diagnosis(exc)
        self._sys(f"✗ {reason}")
        why = (
            _lt("the job's worker was lost") if isinstance(exc, JobWorkerLost)
            else reason
        )
        if isinstance(exc, JobRefused) and not isinstance(exc, KeyRotationFailed):
            return
        step = getattr(exc, "step", None) or self._step
        host = self._host()
        state = self._read_state()
        switched = bool(state["previous"])
        if switched and not self._old_fingerprint:
            self._old_fingerprint = self._fingerprint_of_line(state["previous"])
        if switched and not isinstance(exc, NewKeyLost) and (
            step in (None, 5) or not isinstance(exc, KeyRotationFailed)
        ):
            self._old_key_left = _lt(
                "the rotation stopped while removing it (%(reason)s). Run "
                "Rotate SSH Key again to remove it.",
                reason=why,
            )
            self.env["cloud.alert"].raise_alert(
                OLD_KEY_LEFT_ALERT, self._old_key_left_message(host, kept=True),
                level="warning", host=host, job=self.job, key=self._old_fingerprint,
            )
            action = "Host SSH key rotation stopped"
        else:
            self.env["cloud.alert"].raise_alert(
                ROTATION_FAILED_ALERT,
                _lt(
                    "The rotation of the SSH key of %(host)s failed at step "
                    "%(step)s: %(reason)s",
                    host=host.name, step=step, reason=why,
                ) if step else _lt(
                    "The rotation of the SSH key of %(host)s failed: %(reason)s",
                    host=host.name, reason=why,
                ),
                level="critical", host=host, job=self.job,
            )
            action = "Host SSH key rotation failed"
        self.env["cloud.audit.log"].sudo().create({
            "action": action,
            "host_id": host.id,
            "job_id": self.job.id,
            "details": (f"step {step}: " if step else "") + reason[:200],
        })

    async def on_cancelled_running(self, results, exc):
        """Say where a stopped rotation stays: the next run goes on from there.

        :param results: unused
        :param JobCancelled exc: the stop
        """
        state = self._read_state()
        if state["pending"]:
            note = (
                "The new key may be installed beside the old one, which the "
                "panel still signs in with: Rotate SSH Key again goes on."
            )
        elif state["previous"]:
            note = (
                "The panel signs in with the new key; the old one may still be "
                "on the server: Rotate SSH Key again removes it."
            )
        else:
            note = "Nothing of the rotation is left half done."
        self._sys(f"✗ {CANCELLED_WHILE_RUNNING} {note}")
