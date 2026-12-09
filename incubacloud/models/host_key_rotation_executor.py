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
- ``previous_key_public``, an old key replaced and still on the server: it
  only removes it (step 5), and never replaces the key again.

The steps:

1. A new Ed25519 key, stored encrypted in ``key_file_pending`` and
   committed before anything reaches the server.
2. With the old key, ``rotate_panel_key.sh add``: the new key beside the
   old one in every account that lists it, with the same options. Whether
   the panel's account runs ``sudo`` without a password is measured here.
3. A connection of its own with the new key only (same user, port and
   pinned host key): ``true``, and ``sudo -n true`` where the old key had
   sudo. A refused login or sudo undoes steps 1 and 2: the pending key is
   cleared in the database first, and only once the database says the
   panel signs in with the old key is the new line removed from the
   server. A connection that cannot be made is tried again; if it never
   is, the new key stays installed beside the old one and the job fails.
4. One transaction: ``key_file`` takes the new key, ``key_file_pending`` is
   cleared, ``previous_key_public`` takes the old one, and the audit and the
   notice say so. Written only when the database still holds what step 3
   tested; a commit that raised is read back before anything else.
5. Once no job of the panel that started before step 4 still runs (they
   read the old key as they started and may connect with it again), and
   at least :data:`OLD_KEY_GRACE_S` after it: ``rotate_panel_key.sh drop``
   removes the old key from every account, the copy of each file kept;
   then a new connection with the new key, before the session that removed
   it closes; if that fails, the files are put back from that session. The
   old key's own connection is then refused, when this attempt still
   holds it. ``previous_key_public`` is cleared and the change dated then
   (``security_key_changed_at``).

At no point does the server accept a key the panel has not stored: the new
one is stored before it is installed, and the old one goes only once the
new one is stored and tested.

A failure in steps 1 to 4 raises ``host_key_rotation_failed`` (critical). A
step 5 that could not remove the old key raises ``host_key_old_not_removed``
(warning) and ends the job done, as the panel signs in with the new key.
Where a new run can do better (a wait past :data:`OLD_KEY_WAIT_MAX`, a new
key that did not sign in after the removal) ``previous_key_public`` stays,
and Rotate SSH Key again repeats step 5; where it cannot (no sudo, a file
that cannot be changed or is a link, a key let in from elsewhere) the
rotation ends and the alert says what is left by hand. A rotation that
completes closes both alerts. No private key, plain or encrypted, goes to
the job's log, payload or checkpoint, the audit or an alert.
"""
import asyncio
import base64
import logging
import shlex
from contextlib import asynccontextmanager
from datetime import timedelta

import asyncssh

from odoo import fields

from odoo.addons.queue_job.exception import RetryableJobError

from ._concurrency import is_concurrency_error
from .abstract_executor import (
    CANCELLED_WHILE_RUNNING,
    AbstractSSHExecutor,
    JobCancelled,
    JobParked,
    JobRefused,
    is_transient_connection_error,
)
from .cloud_host import PUBLIC_KEY_COMMENT
from .transport import SSHTransport

_logger = logging.getLogger(__name__)

#: A failure of steps 1 to 4: critical, the panel still signs in with the
#: old key or the rotation stopped half way.
ROTATION_FAILED_ALERT = "host_key_rotation_failed"
#: The panel signs in with the new key, and the old one is still on the
#: server: a warning.
OLD_KEY_LEFT_ALERT = "host_key_old_not_removed"
#: The server's side, in ``scripts/``.
SCRIPT = "rotate_panel_key.sh"
#: ``rotate_panel_key.sh``: the key to keep is not in the account's own
#: file, and nothing was touched.
EXIT_KEEP_MISSING = 3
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
#: started before it: the time is read before the commit, and an attempt
#: whose transaction began in between still read the old key.
STARTED_BEFORE_MARGIN = timedelta(seconds=10)
#: Seconds before each new try to reach the server with the new key (step
#: 3, and the check after step 5): a timeout or a network error only.
TEST_CONNECT_DELAYS = (5, 10, 20)
#: Seconds one such try waits for the server.
TEST_CONNECT_TIMEOUT = 20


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

    @staticmethod
    def _enqueue_refusal(env, host_id, instance_id):
        """Return why a rotation of *host_id*'s key cannot be queued, or None.

        Asked by ``cloud.job.enqueue``: a host that cannot rotate is
        refused there (``cloud.host._key_rotation_refusal``).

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
            ``changed_at`` and ``user``
        :rtype: dict
        """
        with self.env["cloud.job"]._fresh_env() as env:
            host = env["cloud.host"].browse(self._host().id)
            return {
                "key": host.key_file or "",
                "pending": host.key_file_pending or "",
                "previous": host.previous_key_public or "",
                "changed_at": host.security_key_changed_at,
                "user": host.user,
            }

    def _locked_host(self, env):
        """Return the job's host on *env*, its row locked until *env* commits.

        :param env: a durable environment
        """
        env.cr.execute(
            "SELECT id FROM cloud_host WHERE id = %s FOR UPDATE",
            (self._host().id,),
        )
        return env["cloud.host"].sudo().browse(self._host().id)

    def _public_line(self, key_file):
        """Return the OpenSSH public line of a ``key_file`` value.

        :param str key_file: base64 of a private key
        :rtype: str
        """
        return self.env["cloud.host"]._openssh_public_line(_import(key_file))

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
        This job is not counted.

        :param datetime changed_at: when step 4 replaced the key; None
            when the database does not say, and nothing is waited for
        :rtype: list[int]
        """
        if not changed_at:
            return []
        with self.env["cloud.job"]._fresh_env() as env:
            return env["cloud.job"].search([
                ("state", "=", "started"),
                ("id", "!=", self.job.id),
                ("queue_job_id.date_started", "<", changed_at + STARTED_BEFORE_MARGIN),
            ]).ids

    def _wait_for_old_key_users(self):
        """Put the job back while the old key may still be in use.

        Only with an old key to remove: until :data:`OLD_KEY_GRACE_S` after
        step 4, and while a job that started before it still runs, every
        :data:`OLD_KEY_WAIT_RETRY_S`, off the retry budget. Past
        :data:`OLD_KEY_WAIT_MAX` the job goes on, and step 5 leaves the old
        key (``_wait_over``).

        :raises RetryableJobError: while it waits
        """
        state = self._read_state()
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
            " removing it: tried again every 30 s.",
        ))
        raise RetryableJobError(
            f"Jobs {blockers} may still use the old key; deferring.",
            seconds=OLD_KEY_WAIT_RETRY_S, ignore_retry=True,
        )

    # ── The run ───────────────────────────────────────────────────────────

    def get_commands(self):
        """No steps of their own: ``before_execute`` rotates."""
        return []

    async def before_execute(self, transport):
        """Go on with the rotation from where the host's state says.

        :param transport: the job's connection, signed in with
            ``key_file`` as this attempt read it
        :raises KeyRotationFailed: when a step failed
        :raises JobParked: once the new key is in use, while the old one
            waits for the jobs that read it
        """
        state = self._read_state()
        if state["previous"]:
            await self._remove_old_key(transport, state)
            return
        old = self._host().sudo().key_file or ""
        if state["key"] != old:
            raise JobRefused(
                "The server's SSH key changed while this job waited: nothing "
                "was rotated. Run Rotate SSH Key again."
            )
        self._old_key_file = old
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
            if host.previous_key_public or host.key_file != old:
                raise JobRefused(
                    "The server's SSH key changed while this job started: "
                    "nothing was rotated. Run Rotate SSH Key again."
                )
            if host.key_file_pending:
                return host.key_file_pending
            pending = _new_key_file()
            host.write({"key_file_pending": pending})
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

    async def _run_script(self, transport, *args):
        """Run ``rotate_panel_key.sh`` *args* and copy what it said to the log.

        :return: its exit status
        :rtype: int
        """
        command = self._script(*args)
        await self._upload_scripts(transport)
        result = await transport.run(command)
        for line in (result.stdout or "").splitlines():
            if line.strip():
                self._sys(line.strip())
        return result.exit_status

    async def _install(self, transport, old, pending):
        """Step 2: put the new key beside the old one on the server.

        A script that refused (the old key is not in the account's own
        file) touched nothing: the pending key is discarded. One that did
        part of it is undone (:meth:`_discard`).

        :raises KeyRotationFailed: when the new key is not installed
        """
        self._step = 2
        self._sudo = await self._measure_sudo(transport)
        user = self._read_state()["user"]
        if self._sudo is False:
            self._sys(
                f"⚠ {user} cannot run sudo without a password: only its own "
                "keys are rotated, other accounts keep the old one."
            )
        status = await self._run_script(
            transport, "add", user, self._public_line(old), self._public_line(pending),
        )
        if status == 0:
            return
        refused = status == EXIT_KEEP_MISSING
        left = await self._discard(
            transport, old, pending, signed_in=False, on_server=not refused,
        )
        if refused:
            raise KeyRotationFailed(2, (
                f"The panel's key is not in the authorized_keys of {user}: "
                "the server lets the panel in some other way, so the key "
                "cannot be rotated from the panel. Nothing was changed."
            ))
        raise KeyRotationFailed(2, (
            f"The new key could not be installed (exit {status}, see the "
            f"job's log): the panel still signs in with the old one.{left}"
        ))

    @asynccontextmanager
    async def _connect_with(self, key_file):
        """Open a connection to the server signed in with *key_file* alone.

        The server's address, port, user and trusted host key are the
        job's; no password and no other key is offered.

        :param str key_file: the private key, as ``key_file`` stores one
        :return: an async context manager yielding an ``SSHTransport``
        """
        kwargs = dict(self._host().sudo().ssh_connect_kwargs())
        kwargs.pop("password", None)
        kwargs["client_keys"] = [base64.b64decode(key_file)]
        kwargs["connect_timeout"] = TEST_CONNECT_TIMEOUT
        async with asyncssh.connect(**kwargs) as conn:
            yield SSHTransport(conn)

    async def _try_key(self, key_file, sudo, attempts=len(TEST_CONNECT_DELAYS) + 1):
        """Sign in with *key_file* alone and run what the panel needs.

        :param str key_file: the private key to try
        :param bool sudo: whether ``sudo -n true`` must pass too
        :param int attempts: tries for a connection that cannot be made
        :return: ``ok``, ``denied`` (the login was refused), ``sudo`` (it
            signed in without sudo) or ``unreachable``
        :rtype: str
        """
        for attempt in range(1, attempts + 1):
            try:
                async with self._connect_with(key_file) as conn:
                    if (await conn.run("true")).exit_status != 0:
                        return "denied"
                    if sudo and (await conn.run("sudo -n true")).exit_status != 0:
                        return "sudo"
                    return "ok"
            except asyncssh.PermissionDenied:
                return "denied"
            except Exception as exc:  # noqa: BLE001 — only a cut is tried again
                if not is_transient_connection_error(exc) or attempt == attempts:
                    _logger.info(
                        "host_key_rotation: job %s could not sign in to test a "
                        "key: %r", self.job.id, exc,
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
        left = await self._discard(transport, old, pending, signed_in=verdict == "sudo")
        if verdict == "sudo":
            raise KeyRotationFailed(3, (
                "The new key signs in, but cannot run sudo without a password "
                "as the old one can: it was removed, and the panel still signs "
                f"in with the old one.{left}"
            ))
        raise KeyRotationFailed(3, (
            "The server refused the new key: it was removed, and the panel "
            f"still signs in with the old one.{left}"
        ))

    async def _discard(self, transport, old, pending, signed_in, on_server=True):
        """Undo steps 1 and 2: the database first, then the server.

        The pending key is cleared only while it is the one this attempt
        installed. Its line is removed from the server only once the
        database, read on a fresh cursor, says the panel signs in with
        another key. When the new key signed in, its sign-ins until now
        stay the panel's (``security_previous_key_fingerprint``): it was
        the panel's own test.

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
                if signed_in:
                    vals.update({
                        "security_previous_key_fingerprint":
                            _import(pending).get_fingerprint("sha256"),
                        "security_key_changed_at": fields.Datetime.now(),
                    })
                host.write(vals)
        if not on_server:
            return ""
        if self._read_state()["key"] == pending:
            return ""
        status = await self._run_script(
            transport, "drop", self._read_state()["user"],
            self._public_line(old), self._public_line(pending),
        )
        if status == 0:
            return ""
        return (
            " Its line may still be in an authorized_keys of the server (see "
            "the job's log): nobody holds that key any more, and it can be "
            "removed by hand."
        )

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
                if host.key_file != old or host.key_file_pending != pending:
                    return
                self._sys(f"The panel signs in with the new key {new_fingerprint} from now on.")
                host.write({
                    "key_file": pending,
                    "key_file_pending": False,
                    "previous_key_public": self._public_line(old),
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
                    f"not store it ({type(exc).__name__}): it still signs in "
                    "with the old one. Run Rotate SSH Key again to go on."
                )) from exc
            _logger.warning(
                "host_key_rotation: job %s, the commit of the new key raised "
                "and was stored: %r", self.job.id, exc,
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
                Notice._session_notify(recipients, "panel_key", {
                    "server": host.name, "actor": actor.name or actor.login,
                    "by": actor.id,
                })
        except Exception as exc:  # noqa: BLE001 - the rotation stands
            if is_concurrency_error(exc):
                raise
            _logger.exception(
                "host_key_rotation: could not tell of the rotation on "
                "cloud.host(id=%s)", host.id,
            )

    # ── Step 5 ────────────────────────────────────────────────────────────

    async def _wait_then_remove(self, transport, state):
        """Remove the old key in this attempt if nothing may still use it.

        The old key stays valid :data:`OLD_KEY_GRACE_S` more, for the
        connections that read it just before step 4. A job that started
        before step 4 and still runs leaves the removal to a later attempt,
        once it ended.

        :raises JobParked: while such a job runs
        """
        if not self._jobs_with_old_key(state["changed_at"]):
            self._sys(
                f"Waiting {OLD_KEY_GRACE_S} s before removing the old key, for "
                "the connections that read it just before."
            )
            await asyncio.sleep(OLD_KEY_GRACE_S)
            if not self._jobs_with_old_key(state["changed_at"]):
                await self._remove_old_key(transport, self._read_state())
                return
        self._sys(
            "Jobs that started with the old key still run: it is removed once "
            "they end."
        )
        await self._discard_staging(transport)
        raise JobParked(
            "The old key waits for the jobs that read it.",
            seconds=OLD_KEY_GRACE_S,
        )

    async def _remove_old_key(self, transport, state):
        """Step 5: take the old key off the server's accounts.

        The rotation is over (``_finish``) once the new key signs in after
        the removal, whatever could not be removed: a new run would not
        remove it either, and the alert says what is left. It is not when
        the wait ran out, the new key failed, or the removal stopped half
        way (a connection lost): a new run repeats this step. The panel
        signs in with the new key in every case, so none fails the job.

        :param transport: a session on the server
        :param dict state: the rotation's state
        """
        self._step = 5
        if self._wait_over:
            self._old_key_left = (
                f"jobs {', '.join(f'#{i}' for i in self._wait_over)} started with "
                f"it and still run after {OLD_KEY_WAIT_MAX.total_seconds() / 3600:g} "
                "hours. Run Rotate SSH Key again once they end."
            )
            return
        try:
            over = await self._remove_from_server(transport, state)
        except JobCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 — the new key is in use
            if is_concurrency_error(exc):
                raise
            _logger.warning(
                "host_key_rotation: job %s, the removal of the old key "
                "stopped: %r", self.job.id, exc,
            )
            self._old_key_left = (
                f"its removal stopped ({type(exc).__name__}: {exc}). Run "
                "Rotate SSH Key again to remove it."
            )
            return
        if over:
            self._finish(state)

    async def _remove_from_server(self, transport, state):
        """Remove the old key, prove the new one, put the files back if not.

        Through *transport*, whose session outlives the removal; then a new
        connection with the new key, before that session closes; a failure
        puts the files back from it.

        :param transport: a session on the server
        :param dict state: the rotation's state
        :return: whether the rotation is over
        :rtype: bool
        """
        new, old_line = state["key"], state["previous"]
        user = state["user"]
        self._sudo = await self._measure_sudo(transport)
        backup = self._job_path("keys-before")
        await self._ensure_job_dir(transport)
        made = await transport.run(f"mkdir -m 700 {shlex.quote(backup)}")
        if made.exit_status != 0:
            backup = ""
        self._pass_no_return("Remove the old key")
        # Read again on a fresh cursor, just before: the old key leaves the
        # server only while the database says the panel signs in with the
        # new one.
        current = self._read_state()
        if current["key"] != new or current["previous"] != old_line:
            self._sys("Another run of this job changed the rotation: nothing removed.")
            return False
        status = await self._run_script(
            transport, "drop", user, self._public_line(new), old_line,
            *([backup] if backup else []),
        )
        if status == EXIT_KEEP_MISSING:
            self._old_key_left = (
                f"the new key is not in the authorized_keys of {user}, so the "
                "server lets the panel in some other way: the old key was not "
                "removed. Remove it where the server lists it."
            )
            return True
        if await self._try_key(new, bool(self._sudo)) != "ok":
            if backup:
                await self._run_script(transport, "restore", backup)
            self._old_key_left = (
                "the new key did not sign in after the old one was removed, "
                "so the server's files were put back with both. Run Rotate SSH "
                "Key again to remove it."
            )
            return False
        left = []
        if status != 0:
            left.append(
                "a file the panel could not change still lists it (see the "
                "job's log)"
            )
        if self._sudo is False:
            left.append(
                f"{user} cannot run sudo without a password, so only its own "
                "keys were changed and other accounts may still list it"
            )
        if self._old_key_file:
            verdict = await self._try_key(self._old_key_file, False, attempts=1)
            if verdict == "ok":
                left.append(
                    "the server still lets it in, from somewhere other than an "
                    "account's authorized_keys"
                )
        if left:
            self._old_key_left = "; ".join(left) + ". Remove it by hand."
        return True

    def _finish(self, state):
        """End the rotation: the old key no longer counts as on the server.

        Under the host's row lock, only while the database holds the state
        this step started from. The change is dated now
        (``security_key_changed_at``): the old key's sign-ins until its
        removal are the panel's jobs'.

        :param dict state: the rotation's state step 5 started from
        """
        with self._durable_env() as env:
            host = self._locked_host(env)
            if (
                host.previous_key_public != state["previous"]
                or host.key_file != state["key"]
            ):
                return
            host.write({
                "previous_key_public": False,
                "security_key_changed_at": fields.Datetime.now(),
            })
        if not self._old_key_left:
            self._sys("✓ The old key was removed from the server.")

    # ── The end ───────────────────────────────────────────────────────────

    async def on_success(self, results):
        """Close the rotation's alerts, or say the old key is left.

        :param dict results: unused, the job has no steps of its own
        """
        Alert = self.env["cloud.alert"]
        host = self._host()
        Alert.resolve_alert(ROTATION_FAILED_ALERT, host=host)
        if not self._old_key_left:
            Alert.resolve_alert(OLD_KEY_LEFT_ALERT, host=host)
            return
        message = (
            f"The panel signs in to {host.name} with its new SSH key, but the "
            f"old one may still sign in there: {self._old_key_left}"
        )
        self._sys(f"⚠ {message}")
        Alert.raise_alert(
            OLD_KEY_LEFT_ALERT, message, level="warning", host=host, job=self.job,
        )

    async def on_abort(self, exc):
        """Say where the rotation stopped, in the alert and the audit.

        A host refused before anything ran raises nothing of its own.

        :param Exception exc: what stopped the run
        """
        self._sys(f"✗ {exc}")
        if isinstance(exc, JobRefused) and not isinstance(exc, KeyRotationFailed):
            return
        step = getattr(exc, "step", None) or self._step
        host = self._host()
        reason = str(exc) if isinstance(exc, KeyRotationFailed) else (
            f"{type(exc).__name__}: {exc}"
        )
        self.env["cloud.alert"].raise_alert(
            ROTATION_FAILED_ALERT,
            f"The rotation of the SSH key of {host.name} failed"
            + (f" at step {step}" if step else "") + f": {reason}",
            level="critical", host=host, job=self.job,
        )
        self.env["cloud.audit.log"].sudo().create({
            "action": "Host SSH key rotation failed",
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
