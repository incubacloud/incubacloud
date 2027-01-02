"""The rotation of the SSH key the panel signs in to a server with.

``host_key_rotation`` (``models/host_key_rotation_executor.py``) runs here
against a server played by the test: its accounts' ``authorized_keys``
are lists of key bodies, ``rotate_panel_key.sh`` acts on them as the
script does (``tests/shell/rotate_panel_key.bats`` tests the script
itself), and a connection signed in with a key the server does not list
is refused. The durable cursors ride on the test's transaction
(``registry_enter_test_mode``), so what a step committed is read back as
the next attempt reads it.
"""
import asyncio
import base64
import errno
import shlex
from contextlib import asynccontextmanager, contextmanager
from datetime import timedelta
from unittest.mock import MagicMock, patch

import asyncssh
from psycopg2 import OperationalError
from psycopg2.errors import LockNotAvailable

from odoo import api, fields
from odoo.exceptions import AccessError, UserError
from odoo.sql_db import Cursor
from odoo.tests.common import TransactionCase, new_test_user
from odoo.tools.misc import file_open

from odoo.addons.queue_job.exception import RetryableJobError
from odoo.addons.queue_job.job import Job as QueueJob

from ..models import host_key_rotation_executor as rotation
from ..models.abstract_executor import JobParked, JobRefused, JobWorkerLost
from ..models.cloud_host import KEY_ROTATION_STEP
from ..models.cloud_security_events import CODE_FOREIGN, _Pass
from ..models.delete_host_executor import DeleteHostExecutor
from ..models.host_key_rotation_executor import (
    OLD_KEY_GRACE_S,
    OLD_KEY_LEFT_ALERT,
    OLD_KEY_WAIT_MAX,
    ROTATION_FAILED_ALERT,
    HostKeyRotationExecutor,
    KeyRotationFailed,
    NewKeyLost,
    _import,
    _new_key_file,
)
from ..models.transport import CommandResult, SSHTransport

_OK = CommandResult(stdout="", exit_status=0)
#: The real ``_connect_with``, which the cases below replace by their server.
_CONNECT_WITH = HostKeyRotationExecutor._connect_with


def _body(key_file):
    """Return the base64 of the public half of a ``key_file`` value.

    :param str key_file: base64 of a private key
    :rtype: str
    """
    return _import(key_file).export_public_key("openssh").decode().split()[1]


def _fingerprint(key_file):
    """Return the SHA256 fingerprint of a ``key_file`` value.

    :rtype: str
    """
    return _import(key_file).get_fingerprint("sha256")


def _record(home, body):
    """Return the record ``rotate_panel_key.sh drop`` prints of a line it removed.

    :param str home: the account whose file it was removed from
    :param str body: the base64 of the key removed
    :rtype: str
    """
    encoded = [base64.b64encode(text.encode()).decode() for text in (home, body)]
    return f"@line {encoded[0]} {encoded[1]}"


def _known_hosts(address):
    """Return a ``known_hosts`` line of a new host key at *address*.

    :rtype: str
    """
    key = asyncssh.generate_private_key("ssh-ed25519")
    return f"{address} {key.export_public_key('openssh').decode().strip()}"


def _ns(moment):
    """Return a naive UTC *moment* as Loki's nanoseconds.

    :rtype: int
    """
    return int((moment - fields.Datetime.from_string("1970-01-01 00:00:00")).total_seconds()) * 10**9


class _WorkerDied(BaseException):
    """The worker's process ending under a step: nothing of the job catches it."""


class RotationCase(TransactionCase):
    """A key server with a trusted host key, its rotation job, and the server."""

    #: The account the panel connects as.
    USER = "root"

    def setUp(self):
        """The host, the job, and a server whose root, operator and ubuntu
        accounts list the panel's key (ubuntu also the owner's)."""
        super().setUp()
        self.registry_enter_test_mode()
        self.old = _new_key_file()
        self.host = self.env["cloud.host"].create({
            "name": "rotate-host",
            "ip_address": "192.0.2.90",
            "user": self.USER,
            "wildcard_domain": "rotate.example.com",
            "login_type": "ssh_key",
            "key_file": self.old,
            "known_hosts_key": _known_hosts("192.0.2.90"),
        })
        self.job = self._new_job()
        self.accounts = {
            "root": [_body(self.old)],
            "incubacloud": [_body(self.old)],
            "ubuntu": ["OwnerKeyOwnerKey", _body(self.old)],
        }
        # Keys whose sessions run sudo without a password.
        self.sudo_bodies = {_body(self.old)}
        # Exceptions raised by the next connections, one each.
        self.cuts = []
        # Accounts whose file the script cannot change.
        self.stuck = set()
        # Whether the next drop leaves the server refusing every key until
        # an add puts a key back; with ``for_good``, even then. With
        # ``drop_takes_new``, a fault of the removal takes the key kept off
        # too.
        self.break_on_drop = False
        self.for_good = False
        self.broken = False
        self.drop_takes_new = False
        # The exit status the next drop ends with instead of its own.
        self.drop_exit = None
        # Accounts the next drop leaves for now, as a file that changed
        # meanwhile (exit 7).
        self.drop_skips = set()
        # Accounts whose line of a key put-back could not write back as it
        # is (a tab in it): list names them and ends with 5.
        self.unsafe = set()
        # put-back: with ``put_back_fails`` it puts nothing back and ends
        # with 4; ``put_back_exit`` is the status it ends with once it put
        # the lines back, and ``put_back_raises`` what it raises then, as an
        # answer lost would.
        self.put_back_fails = False
        self.put_back_exit = None
        self.put_back_raises = None
        # What the next drop raises once it removed the key, as a timeout
        # would; with ``dead_after_drop``, the job's session runs nothing
        # after it.
        self.drop_raises = None
        self.dead_after_drop = False
        self.dead = False
        # Keys the server lets in from somewhere other than the files, and
        # keys it lets in without letting them run a command.
        self.elsewhere = set()
        self.no_commands = set()
        self.signed_in = []
        self.script_calls = []
        # Whether each script ran in a session the executor opened to try a
        # key (True) or in the job's own (False).
        self.script_fresh = []
        self.env.flush_all()
        self.startPatcher(patch.object(
            HostKeyRotationExecutor, "_upload_scripts", autospec=True,
        ))
        self.startPatcher(patch.object(
            HostKeyRotationExecutor, "_connect_with", autospec=True,
            side_effect=self._connect,
        ))
        self.sleep = self.startPatcher(patch.object(
            rotation.asyncio, "sleep", autospec=True,
        ))

    # ── The server ────────────────────────────────────────────────────────

    def _new_job(self):
        """A job of the type on the host, as the queue creates it."""
        job_type = self.env["cloud.job.type"].search(
            [("code", "=", "host_key_rotation")], limit=1,
        )
        self.assertTrue(job_type)
        return self.env["cloud.job"].create({
            "name": "Rotate SSH Key", "host_id": self.host.id,
            "job_type_id": job_type.id,
        })

    def _transport(self, key_file, fresh=False):
        """A connection signed in with *key_file*: the job's own, or with
        *fresh* one the executor opened to try a key.

        :rtype: SSHTransport
        """
        transport = MagicMock(spec=SSHTransport)
        body = _body(key_file)
        transport.run.side_effect = (
            lambda command, timeout=None: self._run(command, body, fresh)
        )
        transport.run_with_stdin.side_effect = (
            lambda command, data, timeout=None: self._run(command, body, fresh, data)
        )
        return transport

    @asynccontextmanager
    async def _connect(self, _executor, key_file):
        """Stand in for ``_connect_with``: the server lets *key_file* in or not."""
        if self.cuts:
            raise self.cuts.pop(0)
        body = _body(key_file)
        if body not in self.elsewhere and (
            self.broken or body not in self.accounts[self.USER]
        ):
            raise asyncssh.PermissionDenied("Permission denied")
        self.signed_in.append(body)
        yield self._transport(key_file, fresh=True)

    def _run(self, command, body, fresh=False, data=None):
        """Answer *command* run in a session signed in with the key *body*,
        fed *data* on its input when given."""
        words = shlex.split(command)
        as_root = self.USER == "root"
        if self.dead and not fresh:
            raise asyncssh.ConnectionLost("Connection lost")
        if fresh and body in self.no_commands:
            return CommandResult(stdout="This account is not available.", exit_status=1)
        if words[:2] == ["sudo", "-n"]:
            if body not in self.sudo_bodies:
                return CommandResult(stdout="sudo: a password is required", exit_status=1)
            words, as_root = words[2:], True
        if words == ["true"] or words[0] in ("mkdir", "rm"):
            return _OK
        if words[:2] == ["getent", "passwd"]:
            home = "/root" if words[2] == "root" else f"/home/{words[2]}"
            return CommandResult(stdout=f"{words[2]}:x:0:0::{home}:/bin/bash\n", exit_status=0)
        self.assertEqual(words[0], "bash", command)
        self.assertTrue(words[1].endswith("/rotate_panel_key.sh"), command)
        self.script_fresh.append(fresh)
        return self._script(words[2:], as_root, data)

    def _put_back(self, args, as_root, data):
        """Do what ``rotate_panel_key.sh put-back`` *args* does with the
        records *data*: each line back in its account, whatever is beside it."""
        self.assertEqual(len(args), 3, args)
        account, gone = args[1], args[2].split()[1]
        homes = list(self.accounts) if as_root else [account]
        if self.put_back_fails:
            return CommandResult(stdout="Not put back.", exit_status=4)
        for record in data.decode().splitlines():
            prefix, home, body = record.split(" ")
            home, body = (base64.b64decode(text).decode() for text in (home, body))
            if home.startswith("/"):
                # A record of the account's file by its path, and the
                # whole public line.
                self.assertTrue(home.endswith("/.ssh/authorized_keys"), home)
                home, body = home.split("/")[-3], body.split()[1]
            self.assertEqual((prefix, body), ("@line", gone), record)
            keys = self.accounts[home]
            if home in homes and home not in self.stuck and body not in keys:
                keys.append(body)
        if self.broken:
            self.broken = self.for_good
        if self.put_back_raises:
            raised, self.put_back_raises = self.put_back_raises, None
            raise raised
        if self.put_back_exit is not None:
            return CommandResult(stdout="Put back.", exit_status=self.put_back_exit)
        return CommandResult(stdout="Put back.", exit_status=0 if (
            gone in self.accounts[account]
        ) else 4)

    def _list(self, args, as_root):
        """Do what ``rotate_panel_key.sh list`` *args* does: print a record
        of each line of the key, where the key kept is beside it when given,
        or name the files whose line could not be put back as it is."""
        self.assertIn(len(args), (3, 4), args)
        account, gone = args[1], args[2].split()[1]
        keep = args[3].split()[1] if len(args) == 4 else None
        homes = list(self.accounts) if as_root else [account]
        records, unsafe = [], []
        for home in homes:
            keys = self.accounts[home]
            if home in self.stuck or gone not in keys or (keep and keep not in keys):
                continue
            if home in self.unsafe:
                path = f"/home/{home}/.ssh/authorized_keys"
                unsafe.append(f"@unsafe {base64.b64encode(path.encode()).decode()}")
            else:
                records.append(_record(home, gone))
        return CommandResult(
            stdout="\n".join(["Listed."] + records + unsafe),
            exit_status=5 if unsafe else 0,
        )

    def _script(self, args, as_root, data=None):
        """Do what ``rotate_panel_key.sh`` *args* does to the accounts."""
        mode = args[0]
        self.script_calls.append(mode)
        if mode == "put-back":
            return self._put_back(args, as_root, data)
        if mode == "list":
            return self._list(args, as_root)
        self.assertEqual(len(args), 4, args)
        account, keep = args[1], args[2].split()[1]
        homes = list(self.accounts) if as_root else [account]
        if keep not in self.accounts[account]:
            return CommandResult(stdout="not in the file", exit_status=3)
        other = args[3].split()[1]
        if mode == "add":
            for home in homes:
                keys = self.accounts[home]
                if home not in self.stuck and keep in keys and other not in keys:
                    keys.append(other)
            if self.broken:
                self.broken = self.for_good
            return CommandResult(stdout="Added.", exit_status=0 if (
                other in self.accounts[account]
            ) else 4)
        self.assertEqual(mode, "drop")
        if self.drop_exit is not None:
            return CommandResult(stdout="Stopped.", exit_status=self.drop_exit)
        gone = {other, keep} if self.drop_takes_new else {other}
        records = []
        skips, self.drop_skips = self.drop_skips, set()
        for home in homes:
            # Only where the key kept is beside it.
            if home in skips:
                continue
            if home not in self.stuck and keep in self.accounts[home]:
                if other in self.accounts[home]:
                    records.append(_record(home, other))
                self.accounts[home] = [k for k in self.accounts[home] if k not in gone]
        if self.break_on_drop:
            self.broken = True
        if self.drop_raises:
            raised, self.drop_raises = self.drop_raises, None
            self.dead = self.dead_after_drop
            raise raised
        left = any(
            other in self.accounts[home] for home in homes if home not in skips
        )
        return CommandResult(
            stdout="\n".join(["Removed."] + records),
            exit_status=7 if skips else 4 if left else 0,
        )

    # ── Running the job ───────────────────────────────────────────────────

    def _attempt(self, executor=None):
        """Run one attempt's checks and rotation, as a fresh attempt reads them.

        :return: the executor
        """
        self.env.invalidate_all()
        executor = executor or HostKeyRotationExecutor(self.job, self.host)
        executor.pre_run_checks()
        key = self.host.sudo().key_file
        asyncio.run(executor.before_execute(self._transport(key)))
        return executor

    def _raises(self, exception, call):
        """Return the *exception* that *call* raises.

        Not Odoo's ``assertRaises``: it rolls back a savepoint around its
        block, and the durable cursors ride on this test's transaction, so
        it would undo what the job committed before it raised.

        :param type exception: the exception expected
        :param call: a callable without arguments
        :rtype: Exception
        """
        try:
            call()
        except exception as exc:
            return exc
        self.fail(f"{exception.__name__} not raised")

    def _state(self):
        """The host's rotation fields, as the database holds them."""
        self.env.invalidate_all()
        host = self.host.sudo()
        return {
            "key": host.key_file, "pending": host.key_file_pending or False,
            "previous": host.previous_key_public or False,
            "discarded": host.discarded_key_public or False,
        }

    def _everywhere(self, key_file):
        """The accounts that list *key_file*."""
        return sorted(
            home for home, keys in self.accounts.items() if _body(key_file) in keys
        )

    def _alert(self, code):
        """The host's active alert *code*, if any."""
        return self.env["cloud.alert"].sudo().search([
            ("code", "=", code), ("host_id", "=", self.host.id),
            ("state", "=", "active"),
        ])

    def _logged(self, executor):
        """What the executor wrote to the job's log."""
        return "\n".join(str(line) for line, _source in executor._log_buffer)

    def _age_the_change(self, seconds=OLD_KEY_GRACE_S + 5):
        """Put step 4 *seconds* in the past, as time passing would."""
        self.env.invalidate_all()
        self.host.sudo().security_key_changed_at = (
            fields.Datetime.now() - timedelta(seconds=seconds)
        )
        self.env.flush_all()

    def _switched(self):
        """Steps 1 to 4 done by an attempt that ended, the change past its
        grace; return the new key."""
        first = HostKeyRotationExecutor(self.job, self.host)
        pending = first._store_pending(self.old)
        transport = self._transport(self.old)
        asyncio.run(first._install(transport, self.old, pending))
        asyncio.run(first._test(transport, self.old, pending))
        first._switch(self.old, pending)
        first._date_the_switch(self.old, pending)
        self._age_the_change()
        self.env.invalidate_all()
        return pending

    def _started_job(self, started, host=None, code="restore_instance", state="started"):
        """A job of the panel whose queue job is *state*, its attempt
        started at *started*."""
        host = host or self.host
        uuid = f"rotation-{code}-{host.id}-{started.timestamp()}"
        qjob = self.env["queue.job"].sudo().create({
            "uuid": uuid, "name": uuid, "state": state,
            "date_started": started, "method_name": "noop",
            "model_name": "cloud.job", "func_string": "noop()",
        })
        return self.env["cloud.job"].sudo().create({
            "name": code, "host_id": host.id, "state": "started",
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", code)], limit=1,
            ).id,
            "queue_job_uuid": uuid, "queue_job_id": qjob.id,
        })


class TestTheRotation(RotationCase):
    """A rotation that goes through, and what it leaves."""

    def test_the_whole_rotation_leaves_one_key_the_panel_holds(self):
        """Steps 1 to 5 in one attempt: the new key on every account that
        had the old, the old gone, the panel on the new one, told and
        audited."""
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.session_guard.notices", "on",
        )
        new_test_user(
            self.env, login="rotation-admin", email="rotation-admin@example.com",
            groups="base.group_user,incubacloud.group_cloud_manager",
        )
        executor = self._attempt()
        state = self._state()
        new = state["key"]
        self.assertNotEqual(new, self.old)
        self.assertFalse(state["pending"])
        self.assertFalse(state["previous"])
        self.assertEqual(self._everywhere(new), ["incubacloud", "root", "ubuntu"])
        self.assertEqual(self._everywhere(self.old), [])
        self.assertIn("OwnerKeyOwnerKey", self.accounts["ubuntu"])
        self.assertEqual(self.script_calls, ["add", "list", "drop"])
        self.sleep.assert_any_await(OLD_KEY_GRACE_S)
        # The new key alone, before step 4 and after step 5; the old one
        # was refused at the end.
        self.assertEqual(self.signed_in, [_body(new), _body(new)])
        host = self.host.sudo()
        self.assertFalse(host.key_file_previous)
        self.assertFalse(host.key_switch_undated)
        self.assertEqual(host.security_previous_key_fingerprint, _fingerprint(self.old))
        self.assertTrue(host.security_key_changed_at)
        audit = self.env["cloud.audit.log"].sudo().search([
            ("host_id", "=", self.host.id), ("action", "=", "Host SSH key rotated"),
        ])
        self.assertEqual(
            audit.details, f"{_fingerprint(self.old)} → {_fingerprint(new)}",
        )
        mails = self.env["mail.mail"].sudo().search([
            ("subject", "=", "The panel's SSH key for rotate-host was rotated"),
        ])
        self.assertTrue(mails)
        addresses = " ".join(
            mails.mapped("email_to") + mails.mapped("recipient_ids.email"),
        )
        self.assertIn("rotation-admin@example.com", addresses)
        body = " ".join(mails.mapped("body_html"))
        self.assertIn("rotated the SSH key the panel signs in to the server", body)
        self.assertIn("rotate-host", body)
        asyncio.run(executor.on_success({}))
        self.assertFalse(self._alert(OLD_KEY_LEFT_ALERT))
        self.assertFalse(self._alert(ROTATION_FAILED_ALERT))

    def test_the_jobs_behind_it_sign_in_with_the_new_key(self):
        """What a job queued after the rotation connects with."""
        self._attempt()
        self.env.invalidate_all()
        kwargs = self.host.sudo().ssh_connect_kwargs()
        self.assertEqual(
            _import(self._state()["key"]).export_public_key("openssh"),
            asyncssh.import_private_key(kwargs["client_keys"][0]).export_public_key("openssh"),
        )

    def test_no_private_key_reaches_the_log_the_audit_or_an_alert(self):
        """Neither PEM nor an encrypted value, in the job's log, payload or
        checkpoint, the audit or the alerts, a failure's included."""
        executor = self._attempt()
        new = self._state()["key"]
        logged = [self._logged(executor)]
        failing = self._new_job()
        self.cuts = [asyncssh.PermissionDenied("Permission denied")]
        failed = HostKeyRotationExecutor(failing, self.host)
        caught = self._raises(KeyRotationFailed, lambda: self._attempt(failed))
        asyncio.run(failed.on_abort(caught))
        logged.append(self._logged(failed))
        self.env.invalidate_all()
        texts = logged + [
            str(job.payload or "") for job in (self.job, failing)
        ] + self.env["cloud.job.checkpoint"].sudo().search([]).mapped(
            lambda row: str(row.data or ""),
        ) + self.env["cloud.audit.log"].sudo().search([
            ("host_id", "=", self.host.id),
        ]).mapped(lambda row: f"{row.action} {row.details or ''}") + [
            f"{alert.message} {alert.payload or ''}"
            for alert in self.env["cloud.alert"].sudo().search([
                ("host_id", "=", self.host.id),
            ])
        ]
        self.assertTrue(any("rotation" in text for text in texts))
        secrets = [self.old, new] + [
            k.decode() for k in (
                _import(self.old).export_private_key("openssh"),
                _import(new).export_private_key("openssh"),
            )
        ]
        for text in texts:
            self.assertNotIn("PRIVATE KEY", text)
            self.assertNotIn("enc:", text)
            for secret in secrets:
                for line in secret.splitlines():
                    if len(line) > 20 and not line.startswith("-----"):
                        self.assertNotIn(line[:40], text)


class TestAStepThatFails(RotationCase):
    """A step that fails leaves a key the server accepts in the panel."""

    def test_a_new_key_the_server_refuses_is_taken_off_and_the_old_one_kept(self):
        """Step 3 refused: the pending key goes from the database, then its
        line from the server; the alert and the audit say where."""
        self.cuts = [asyncssh.PermissionDenied("Permission denied")]
        executor = HostKeyRotationExecutor(self.job, self.host)
        caught = self._raises(KeyRotationFailed, lambda: self._attempt(executor))
        self.assertEqual(caught.step, 3)
        state = self._state()
        self.assertEqual(state["key"], self.old)
        self.assertFalse(state["pending"])
        self.assertEqual(self.script_calls, ["add", "list", "drop"])
        self.assertEqual(
            self.accounts,
            {
                "root": [_body(self.old)], "incubacloud": [_body(self.old)],
                "ubuntu": ["OwnerKeyOwnerKey", _body(self.old)],
            },
        )
        asyncio.run(executor.on_abort(caught))
        alert = self._alert(ROTATION_FAILED_ALERT)
        self.assertEqual(alert.level, "critical")
        self.assertIn("at step 3", alert.message)
        self.assertTrue(self.env["cloud.audit.log"].sudo().search([
            ("host_id", "=", self.host.id),
            ("action", "=", "Host SSH key rotation failed"),
        ]))

    def test_a_server_that_cannot_be_reached_keeps_both_keys_and_the_pending_one(self):
        """Step 3 cut: tried again, then the job fails with nothing undone;
        the next run goes on with the same new key."""
        self.cuts = [TimeoutError()] * 4
        caught = self._raises(KeyRotationFailed, self._attempt)
        self.assertEqual(caught.step, 3)
        self.assertEqual(self.sleep.await_count, 3)
        state = self._state()
        pending = state["pending"]
        self.assertTrue(pending)
        self.assertEqual(state["key"], self.old)
        self.assertEqual(self._everywhere(pending), ["incubacloud", "root", "ubuntu"])
        self.assertEqual(self._everywhere(self.old), ["incubacloud", "root", "ubuntu"])
        self._attempt()
        state = self._state()
        self.assertEqual(state["key"], pending)
        self.assertEqual(self._everywhere(self.old), [])

    def test_the_old_key_kept_out_of_the_account_s_file_changes_nothing(self):
        """Step 2 refused by the script: the server lets the panel in some
        other way, and nothing was touched."""
        self.accounts["root"] = ["SomewhereElse"]
        caught = self._raises(KeyRotationFailed, self._attempt)
        self.assertEqual(caught.step, 2)
        self.assertEqual(self.script_calls, ["add"])
        self.assertEqual(self._state()["key"], self.old)
        self.assertFalse(self._state()["pending"])

    def test_a_key_kept_out_after_an_earlier_attempt_installed_it_is_given_up(self):
        """Codex's round 4, M1: an earlier attempt installed the pending
        key, and the panel's key has left the account's file since: the
        pending key may be on the server, so it is given up as one to
        remove (``discarded_key_public``), never just forgotten."""
        first = HostKeyRotationExecutor(self.job, self.host)
        pending = first._store_pending(self.old)
        asyncio.run(first._install(self._transport(self.old), self.old, pending))
        self.accounts["root"] = [_body(pending)]
        self.script_calls = []
        caught = self._raises(KeyRotationFailed, self._attempt)
        self.assertEqual(caught.step, 2)
        self.assertIn("an earlier attempt installed was given up", str(caught))
        self.assertEqual(self.script_calls, ["add", "list", "drop"])
        state = self._state()
        self.assertEqual(state["key"], self.old)
        self.assertFalse(state["pending"])
        self.assertEqual(state["discarded"], first._public_line(pending))

    def test_a_commit_that_raised_is_read_back(self):
        """Step 4: a commit that raised and was stored goes on; one that was
        not fails the job and undoes nothing."""
        executor = HostKeyRotationExecutor(self.job, self.host)
        pending = executor._store_pending(self.old)
        real = HostKeyRotationExecutor._durable_env

        @contextmanager
        def committed_then_lost(self_executor):
            """Commit, then say the connection was lost."""
            with real(self_executor) as env:
                yield env
            raise OperationalError("server closed the connection unexpectedly")

        with patch.object(
            HostKeyRotationExecutor, "_durable_env", autospec=True,
            side_effect=committed_then_lost,
        ):
            executor._switch(self.old, pending)
        self.assertEqual(self._state()["key"], pending)

        self.host._write_key_rotation_step({
            "key_file": self.old, "key_file_pending": pending,
            "previous_key_public": False,
        })
        self.env.flush_all()
        with patch.object(
            HostKeyRotationExecutor, "_tell_rotation", autospec=True,
            side_effect=OperationalError("server closed the connection unexpectedly"),
        ):
            caught = self._raises(
                KeyRotationFailed, lambda: executor._switch(self.old, pending),
            )
        self.assertEqual(caught.step, 4)
        state = self._state()
        self.assertEqual(state["key"], self.old)
        self.assertEqual(state["pending"], pending)


class TestSudo(RotationCase):
    """A panel that connects as an account of its own, with sudo or without."""

    USER = "incubacloud"

    def test_a_new_key_without_the_old_one_s_sudo_is_taken_off(self):
        """Step 3: the new key signs in but cannot sudo; its sign-in stays
        the panel's for the security events."""
        executor = HostKeyRotationExecutor(self.job, self.host)
        caught = self._raises(KeyRotationFailed, lambda: self._attempt(executor))
        self.assertEqual(caught.step, 3)
        self.assertIn("sudo", str(caught))
        self.assertEqual(self._state()["key"], self.old)
        self.assertEqual(self._everywhere(self.old), ["incubacloud", "root", "ubuntu"])
        # The new key once, then the old one after its line left the server.
        self.assertEqual(len(self.signed_in), 2)
        self.assertEqual(self.signed_in[-1], _body(self.old))
        host = self.host.sudo()
        events = self.env["cloud.security.events"]
        tested = host.security_previous_key_fingerprint
        self.assertNotEqual(tested, _fingerprint(self.old))
        before = host.security_key_changed_at - timedelta(seconds=5)
        self.assertTrue(events._security_previous_key(host, tested, _ns(before)))
        later = host.security_key_changed_at + timedelta(minutes=5)
        self.assertFalse(events._security_previous_key(host, tested, _ns(later)))

    def test_without_sudo_the_rotation_does_not_start(self):
        """Without root only the panel's own account could change, so
        nothing is installed."""
        self.sudo_bodies = set()
        caught = self._raises(KeyRotationFailed, self._attempt)
        self.assertEqual(caught.step, 2)
        self.assertIn("cannot run sudo", str(caught))
        self.assertEqual(self.script_calls, [])
        state = self._state()
        self.assertEqual(state["key"], self.old)
        self.assertFalse(state["pending"] or state["discarded"])

    def test_sudo_lost_after_an_earlier_attempt_installed_the_key(self):
        """Codex's round 4, M1: the pending key an earlier attempt installed
        is given up as one to remove, and stays so: without sudo only the
        panel's own account loses it, and the others may still list it."""
        first = HostKeyRotationExecutor(self.job, self.host)
        pending = first._store_pending(self.old)
        asyncio.run(first._install(self._transport(self.old), self.old, pending))
        self.assertEqual(self._everywhere(pending), ["incubacloud", "root", "ubuntu"])
        self.sudo_bodies = set()
        self.script_calls = []
        caught = self._raises(KeyRotationFailed, self._attempt)
        self.assertEqual(caught.step, 2)
        self.assertIn("an earlier attempt installed was given up", str(caught))
        self.assertIn("may still be in an authorized_keys", str(caught))
        self.assertEqual(self.script_calls, ["list", "drop"])
        self.assertEqual(self._everywhere(pending), ["root", "ubuntu"])
        state = self._state()
        self.assertEqual(state["key"], self.old)
        self.assertFalse(state["pending"])
        self.assertEqual(state["discarded"], first._public_line(pending))

    def test_sudo_lost_before_the_removal_keeps_the_rotation_half_done(self):
        """Fable's low: the account lost sudo between steps 2 and 5: nothing
        is removed, and the rotation stays half done for a later run to
        remove the old key, as the warning says."""
        first = HostKeyRotationExecutor(self.job, self.host)
        first._sudo = True
        pending = first._store_pending(self.old)
        self.sudo_bodies.add(_body(pending))
        transport = self._transport(self.old)
        asyncio.run(first._install(transport, self.old, pending))
        asyncio.run(first._test(transport, self.old, pending))
        first._switch(self.old, pending)
        first._date_the_switch(self.old, pending)
        self._age_the_change()
        self.sudo_bodies = set()
        executor = self._attempt()
        self.assertTrue(self._state()["previous"])
        self.assertNotIn("drop", self.script_calls)
        asyncio.run(executor.on_success({}))
        alert = self._alert(OLD_KEY_LEFT_ALERT)
        self.assertIn("cannot run sudo", alert.message)
        self.assertIn("counts as the panel's", alert.message)


class TestAWorkerThatDies(RotationCase):
    """Every attempt goes on from what the host holds."""

    def test_after_step_1_the_next_attempt_uses_the_stored_key(self):
        pending = HostKeyRotationExecutor(self.job, self.host)._store_pending(self.old)
        self._attempt()
        self.assertEqual(self._state()["key"], pending)
        self.assertEqual(self._everywhere(pending), ["incubacloud", "root", "ubuntu"])

    def test_after_step_2_the_key_is_not_added_twice(self):
        first = HostKeyRotationExecutor(self.job, self.host)
        pending = first._store_pending(self.old)
        asyncio.run(first._install(self._transport(self.old), self.old, pending))
        self._attempt()
        self.assertEqual(self.accounts["root"], [_body(pending)])
        self.assertEqual(self.script_calls, ["add", "add", "list", "drop"])

    def test_after_step_4_the_next_attempt_only_removes_the_old_key(self):
        """It waits as long as the old key may be in use, then removes it,
        without replacing the key again."""
        first = HostKeyRotationExecutor(self.job, self.host)
        pending = first._store_pending(self.old)
        transport = self._transport(self.old)
        asyncio.run(first._install(transport, self.old, pending))
        asyncio.run(first._test(transport, self.old, pending))
        first._switch(self.old, pending)
        first._date_the_switch(self.old, pending)
        self.assertEqual(self._state()["previous"], first._public_line(self.old))
        with self.assertRaises(RetryableJobError):
            HostKeyRotationExecutor(self.job, self.host).pre_run_checks()
        self._age_the_change()
        executor = self._attempt()
        state = self._state()
        self.assertEqual(state["key"], pending)
        self.assertFalse(state["previous"])
        self.assertEqual(self._everywhere(self.old), [])
        self.assertEqual(self.script_calls, ["add", "list", "drop"])
        # A later attempt still holds the old key, to prove it refused.
        self.assertEqual(executor._old_key_left, "")

    def test_two_runs_at_once_never_take_off_the_key_in_use(self):
        """A run that lost the race to step 4 finds the key switched: it
        writes nothing, and its undoing leaves the new key on the server."""
        first = HostKeyRotationExecutor(self.job, self.host)
        pending = first._store_pending(self.old)
        transport = self._transport(self.old)
        asyncio.run(first._install(transport, self.old, pending))
        second = HostKeyRotationExecutor(self.job, self.host)
        self.assertEqual(second._store_pending(self.old), pending)
        second._switch(self.old, pending)
        first._switch(self.old, pending)
        self.assertEqual(self._state()["key"], pending)
        asyncio.run(first._discard(transport, self.old, pending, signed_in=False))
        self.assertEqual(self._everywhere(pending), ["incubacloud", "root", "ubuntu"])
        self.assertEqual(self._state()["key"], pending)


class TestTheOldKeyWaits(RotationCase):
    """Step 5 waits for the jobs that read the old key."""

    def test_a_restore_of_another_server_running_holds_the_removal(self):
        """A job of another server that started before step 4 still runs:
        the attempt leaves the removal to a later one, which waits."""
        other = self.env["cloud.host"].create({
            "name": "other-host", "ip_address": "192.0.2.91", "user": "root",
            "wildcard_domain": "other.example.com",
        })
        running = self._started_job(
            fields.Datetime.now() - timedelta(minutes=10), host=other,
        )
        transport = self._transport(self.old)
        executor = HostKeyRotationExecutor(self.job, self.host)
        executor.pre_run_checks()
        self._raises(JobParked, lambda: asyncio.run(executor.before_execute(transport)))
        self.assertEqual(self.script_calls, ["add"])
        self.assertTrue(self._state()["previous"])
        self._age_the_change()
        with self.assertRaises(RetryableJobError):
            HostKeyRotationExecutor(self.job, self.host).pre_run_checks()
        running.queue_job_id.sudo().state = "done"
        running.sudo().state = "done"
        self.env.flush_all()
        self._attempt()
        self.assertFalse(self._state()["previous"])
        self.assertEqual(self._everywhere(self.old), [])

    def test_a_switch_made_after_the_wait_was_judged_is_waited_for(self):
        """Fable's 6: another job switched the key after this attempt's
        checks found nothing to wait for: the attempt goes back in the
        queue, off the retry budget, and the old key is not removed."""
        self.env.invalidate_all()
        executor = HostKeyRotationExecutor(self.job, self.host)
        executor.pre_run_checks()
        other = HostKeyRotationExecutor(self._new_job(), self.host)
        pending = other._store_pending(self.old)
        transport = self._transport(self.old)
        asyncio.run(other._install(transport, self.old, pending))
        asyncio.run(other._test(transport, self.old, pending))
        other._switch(self.old, pending)
        other._date_the_switch(self.old, pending)
        calls = list(self.script_calls)
        self.env.invalidate_all()
        caught = self._raises(RetryableJobError, lambda: asyncio.run(
            executor.before_execute(self._transport(self.old)),
        ))
        self.assertTrue(caught.ignore_retry)
        self.assertEqual(self.script_calls, calls)
        self.assertTrue(self._state()["previous"])
        self.assertEqual(self._everywhere(self.old), ["incubacloud", "root", "ubuntu"])

    def test_a_job_that_started_after_the_change_does_not_hold_it(self):
        """A job that started with the new key is no reason to wait."""
        first = HostKeyRotationExecutor(self.job, self.host)
        pending = first._store_pending(self.old)
        transport = self._transport(self.old)
        asyncio.run(first._install(transport, self.old, pending))
        asyncio.run(first._test(transport, self.old, pending))
        first._switch(self.old, pending)
        first._date_the_switch(self.old, pending)
        self._age_the_change()
        self._started_job(fields.Datetime.now())
        HostKeyRotationExecutor(self.job, self.host).pre_run_checks()

    def test_past_the_longest_wait_the_old_key_stays_and_the_alert_says_so(self):
        """A job still running hours after step 4: the old key is left, and
        a later rotation repeats step 5."""
        first = HostKeyRotationExecutor(self.job, self.host)
        pending = first._store_pending(self.old)
        transport = self._transport(self.old)
        asyncio.run(first._install(transport, self.old, pending))
        asyncio.run(first._test(transport, self.old, pending))
        first._switch(self.old, pending)
        first._date_the_switch(self.old, pending)
        long_ago = fields.Datetime.now() - OLD_KEY_WAIT_MAX - timedelta(minutes=1)
        self.env.invalidate_all()
        self.host.sudo().security_key_changed_at = long_ago
        running = self._started_job(long_ago - timedelta(minutes=1))
        executor = self._attempt()
        self.assertTrue(self._state()["previous"])
        self.assertEqual(self._everywhere(self.old), ["incubacloud", "root", "ubuntu"])
        asyncio.run(executor.on_success({}))
        alert = self._alert(OLD_KEY_LEFT_ALERT)
        self.assertIn(f"#{running.id}", alert.message)


class TestStepFive(RotationCase):
    """What the removal of the old key cannot do."""

    def test_a_new_key_that_fails_after_the_removal_puts_the_old_one_back(self):
        """Fable's round 5: the new key does not sign in once the old one is
        gone: the old key goes back beside it through the job's session,
        the one that removed it, and the job fails with the critical alert.
        Once a new connection proved the old key, the panel signs in with it
        again and gives the new one up, in one transaction; a later
        rotation removes the new key first and rotates again."""
        new = self._switched()
        self.break_on_drop = True
        self.script_calls, self.script_fresh = [], []
        self.env.invalidate_all()
        executor = HostKeyRotationExecutor(self.job, self.host)
        executor.pre_run_checks()
        session = self._transport(new)
        caught = self._raises(NewKeyLost, lambda: asyncio.run(
            executor.before_execute(session),
        ))
        self.assertEqual(self.script_calls, ["list", "drop", "put-back"])
        self.assertEqual(self.script_fresh, [False, False, False])
        scripts = [
            shlex.split(args[0])[2] for _name, args, _kwargs in session.mock_calls
            if args and "rotate_panel_key.sh" in args[0]
        ]
        self.assertEqual(scripts, ["list", "drop", "put-back"])
        command, data = session.run_with_stdin.call_args.args
        self.assertEqual(shlex.split(command)[3:], [self.USER, self.host.sudo().previous_key_public])
        self.assertEqual(len(data.decode().splitlines()), 3)
        self.assertEqual(self.signed_in[-1], _body(self.old))
        self.assertIn("the old key was put back as it was", str(caught))
        self.assertIn("a new connection signs in with it", str(caught))
        self.assertIn("back on its previous key", str(caught))
        self.assertIn("Run Rotate SSH Key again to retry", str(caught))
        self.assertNotIn("console", str(caught))
        self.assertNotIn("@line", self._logged(executor))
        state = self._state()
        self.assertEqual(state["key"], self.old)
        self.assertFalse(state["previous"])
        self.assertEqual(state["discarded"].split()[1], _body(new))
        self.assertFalse(self.host.sudo().key_file_previous)
        self.assertFalse(self.host.sudo().key_switch_undated)
        self.assertTrue(self.env["cloud.audit.log"].sudo().search([
            ("job_id", "=", self.job.id),
            ("action", "=", "Host SSH key rotation undone"),
            ("details", "=", f"{_fingerprint(new)} → {_fingerprint(self.old)}"),
        ]))
        self.assertEqual(self._everywhere(self.old), ["incubacloud", "root", "ubuntu"])
        self.assertEqual(self._everywhere(new), ["incubacloud", "root", "ubuntu"])
        asyncio.run(executor.on_abort(caught))
        alert = self._alert(ROTATION_FAILED_ALERT)
        self.assertEqual(alert.level, "critical")
        self.assertIn("at step 5", alert.message)
        self.assertIn("back on its previous key", alert.message)
        self.assertFalse(self._alert(OLD_KEY_LEFT_ALERT))
        # Rotate SSH Key again: the new key given up goes first, and a
        # rotation of its own replaces the old one.
        self.break_on_drop = False
        self.job = self._new_job()
        executor = self._attempt()
        state = self._state()
        self.assertFalse(state["previous"])
        self.assertFalse(state["discarded"])
        self.assertNotIn(state["key"], (self.old, new))
        self.assertEqual(self._everywhere(self.old), [])
        self.assertEqual(self._everywhere(new), [])
        self.assertEqual(self._everywhere(state["key"]), ["incubacloud", "root", "ubuntu"])
        asyncio.run(executor.on_success({}))
        self.assertFalse(self._alert(OLD_KEY_LEFT_ALERT))
        self.assertFalse(self._alert(ROTATION_FAILED_ALERT))

    def test_a_file_that_cannot_be_changed_ends_the_rotation_with_a_warning(self):
        """What a new run could not remove either is left to a person."""
        self._switched()
        self.stuck = {"ubuntu"}
        executor = self._attempt()
        self.assertFalse(self._state()["previous"])
        self.assertEqual(self._everywhere(self.old), ["ubuntu"])
        asyncio.run(executor.on_success({}))
        self.assertIn("must not change", self._alert(OLD_KEY_LEFT_ALERT).message)

    def test_the_change_is_dated_at_the_removal_for_the_security_events(self):
        """The old key's sign-ins until its removal are the panel's; after
        it, someone else's. The new key's are always the panel's."""
        new = self._switched()
        host = self.host.sudo()
        events = self.env["cloud.security.events"]
        old_fp = _fingerprint(self.old)
        later = fields.Datetime.now() + timedelta(hours=1)
        # While the old key waits to be removed, the panel's jobs use it.
        self.assertTrue(events._security_previous_key(host, old_fp, _ns(later)))
        self._attempt()
        self.env.invalidate_all()
        removed = host.security_key_changed_at
        self.assertTrue(events._security_previous_key(
            host, old_fp, _ns(removed - timedelta(seconds=30)),
        ))
        self.assertFalse(events._security_previous_key(
            host, old_fp, _ns(removed + timedelta(minutes=5)),
        ))
        self.assertEqual(host._panel_key_fingerprints(), [_fingerprint(new)])
        verdict = events._security_login_verdict(
            _Pass(host, None), host,
            {"fingerprint": old_fp, "ip": "198.51.100.7", "user": "root"},
            _ns(removed + timedelta(minutes=5)),
        )
        self.assertEqual(verdict[0], CODE_FOREIGN)


class TestWhereARotationIsOffered(RotationCase):
    """Which servers rotate, and what is refused while one is half done."""

    def test_a_key_server_with_a_trusted_host_key_offers_it(self):
        self.assertIn(
            "host_key_rotation", self.host._offered_actions().mapped("code"),
        )
        self.assertIsNone(self.host._key_rotation_refusal())

    def test_a_password_server_or_one_without_a_host_key_is_refused_when_queued(self):
        password = self.env["cloud.host"].create({
            "name": "password-host", "ip_address": "192.0.2.92", "user": "root",
            "wildcard_domain": "password.example.com", "login_type": "password",
            "password": "secret-password-1",
            "known_hosts_key": _known_hosts("192.0.2.92"),
        })
        untrusted = self.env["cloud.host"].create({
            "name": "untrusted-host", "ip_address": "192.0.2.93", "user": "root",
            "wildcard_domain": "untrusted.example.com", "key_file": _new_key_file(),
        })
        for host, words in ((password, "password"), (untrusted, "trust it first")):
            with self.subTest(host=host.name):
                self.assertNotIn(
                    "host_key_rotation", host._offered_actions().mapped("code"),
                )
                with self.assertRaisesRegex(UserError, words):
                    self.env["cloud.job"].enqueue(host.id, False, "host_key_rotation")
                job = self.env["cloud.job"].create({
                    "name": "Rotate SSH Key", "host_id": host.id,
                    "job_type_id": self.job.job_type_id.id,
                })
                with self.assertRaises(JobRefused):
                    HostKeyRotationExecutor(job, host).pre_run_checks()

    def test_a_second_rotation_waits_and_a_third_is_refused(self):
        """One running and one waiting at most (``queue_exclusive``)."""
        self.job.state = "started"
        second = self.env["cloud.job"].browse(
            self.env["cloud.job"].enqueue(self.host.id, False, "host_key_rotation"),
        )
        self.assertEqual(second.state, "queued")
        with self.assertRaisesRegex(UserError, "already queued"):
            self.env["cloud.job"].enqueue(self.host.id, False, "host_key_rotation")

    def test_the_login_cannot_change_while_the_rotation_s_job_runs(self):
        """Key (cleared too), login type, address and host key, from a
        person or with superuser rights, while the job has not ended; user
        and port while it runs. The same values pass, and the rotation's own
        step; a context sent with a call does not pass for it."""
        self.job.state = "pending"
        HostKeyRotationExecutor(self.job, self.host)._store_pending(self.old)
        self.env.invalidate_all()
        manager = new_test_user(
            self.env, login="rotation-manager",
            groups="base.group_user,incubacloud.group_cloud_manager",
        )
        refused = (
            {"key_file": _new_key_file()}, {"key_file": False},
            {"login_type": "password"}, {"ip_address": "192.0.2.99"},
            {"known_hosts_key": _known_hosts("192.0.2.90")},
        )
        for host in (
            self.host.with_user(manager), self.host.sudo(),
            self.host.sudo().with_context(**{KEY_ROTATION_STEP: True}),
        ):
            for vals in refused:
                with self.subTest(su=host.env.su, vals=vals), self.assertRaisesRegex(
                    UserError, "being rotated",
                ):
                    host.write(vals)
        self.host.with_user(manager).sudo().write(
            {"user": self.USER, "login_type": "ssh_key", "name": "renamed"},
        )
        self.assertEqual(self.host.name, "renamed")
        # The same host key filed under another port is the same machine.
        relabelled = self.host.known_hosts_key.replace("192.0.2.90", "[192.0.2.90]:2222")
        self.host.sudo().write({"known_hosts_key": relabelled})
        self.job.state = "started"
        for vals in ({"user": "ubuntu"}, {"port": 2222}):
            with self.subTest(vals=vals), self.assertRaisesRegex(UserError, "being rotated"):
                self.host.with_user(manager).sudo().write(vals)
        self.host._write_key_rotation_step({"user": "ubuntu"})
        self.assertEqual(self.host.user, "ubuntu")

    def test_the_panel_s_revocation_of_a_refused_host_key_keeps_the_rotation(self):
        """Fable's low: the server no longer presents its host key; the
        panel's own revocation passes a rotation half done, whose job stops
        on the changed server (``_on_target``), and does not give it up."""
        HostKeyRotationExecutor(self.job, self.host)._store_pending(self.old)
        trusted = self.host.known_hosts_key
        for state in ("started", "failed"):
            with self.subTest(state=state):
                self.job.state = state
                self.host._write_key_rotation_step({"known_hosts_key": trusted})
                self.env.flush_all()
                self.host._revoke_refused_host_key(trusted)
                self.env.invalidate_all()
                self.assertFalse(self.host.known_hosts_key)
                self.assertTrue(self._state()["pending"])
        self.assertFalse(self.env["cloud.audit.log"].sudo().search_count([
            ("host_id", "=", self.host.id),
            ("action", "=", "Host SSH key rotation given up"),
        ]))

    def test_hardening_ahead_of_a_queued_rotation_moves_its_account_and_port(self):
        """N1: a rotation queued behind hardening, half done: hardening's
        ``on_success`` writes the operator account and the new port as it
        does, and they pass while the rotation waits in the queue."""
        self.job.state = "queued"
        HostKeyRotationExecutor(self.job, self.host)._store_pending(self.old)
        self.env.invalidate_all()
        self.host.sudo().with_context(skip_endpoint_change_guard=True).write(
            {"user": "incubacloud", "port": 2222},
        )
        self.host._relabel_known_hosts_entry()
        self.env.invalidate_all()
        self.assertEqual((self.host.user, self.host.port), ("incubacloud", 2222))
        self.assertTrue(self._state()["pending"])

    def test_a_new_key_by_hand_with_no_job_running_gives_the_rotation_up(self):
        """M2: a rotation that cannot go on (its job ended) does not keep
        the server's key from being fixed by hand. Its keys leave the
        panel, the audit and a warning a key name the ones the panel no
        longer holds, the rotation's new key among them; a new user alone
        keeps the rotation."""
        self.job.state = "failed"
        new = self._switched()
        self.env.invalidate_all()
        manager = new_test_user(
            self.env, login="rotation-fixer",
            groups="base.group_user,incubacloud.group_cloud_manager",
        )
        self.host.with_user(manager).sudo().write({"user": "incubacloud"})
        self.assertTrue(self._state()["previous"])
        mine = _new_key_file()
        self.host.with_user(manager).sudo().write({"key_file": mine})
        state = self._state()
        self.assertEqual(state["key"], mine)
        self.assertFalse(state["previous"] or state["pending"] or state["discarded"])
        self.assertFalse(self.host.sudo().key_file_previous)
        audit = self.env["cloud.audit.log"].sudo().search([
            ("host_id", "=", self.host.id),
            ("action", "=", "Host SSH key rotation given up"),
        ])
        self.assertEqual(
            sorted(audit.details.split(", ")),
            sorted([_fingerprint(self.old), _fingerprint(new)]),
        )
        alerts = self._alert(OLD_KEY_LEFT_ALERT)
        self.assertEqual(
            sorted(alerts.mapped("dedup_key")),
            sorted([_fingerprint(self.old), _fingerprint(new)]),
        )
        self.assertEqual(set(alerts.mapped("level")), {"warning"})
        for message in alerts.mapped("message"):
            self.assertIn("by hand", message)
            self.assertNotIn("by itself", message)

    def test_the_old_key_put_back_by_hand_is_not_named_but_the_new_one_is(self):
        """Codex's 5: after step 4, the old key back by hand: the panel
        holds it again, so the warning names the rotation's new key, which
        it no longer holds, and not the old one."""
        self.job.state = "failed"
        new = self._switched()
        self.env.invalidate_all()
        self.host.sudo().write({"key_file": self.old})
        audit = self.env["cloud.audit.log"].sudo().search([
            ("host_id", "=", self.host.id),
            ("action", "=", "Host SSH key rotation given up"),
        ])
        self.assertEqual(audit.details, _fingerprint(new))
        self.assertEqual(
            self._alert(OLD_KEY_LEFT_ALERT).mapped("dedup_key"), [_fingerprint(new)],
        )

    def test_the_pending_key_counts_as_the_panel_s_and_leaves_with_the_server(self):
        """While a rotation tests a new key, its sign-ins are the panel's;
        deleting the server takes it off too; a copy forgets it."""
        executor = HostKeyRotationExecutor(self.job, self.host)
        pending = executor._store_pending(self.old)
        self.env.invalidate_all()
        self.assertEqual(
            self.host._panel_key_fingerprints(),
            [_fingerprint(self.old), _fingerprint(pending)],
        )
        delete = self.env["cloud.job"].create({
            "name": "Delete Host", "host_id": self.host.id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", "delete_host")], limit=1,
            ).id,
        })
        keys = DeleteHostExecutor(delete, self.host).get_extra_vars()["ic_panel_key"]
        self.assertEqual(
            keys.splitlines(),
            [executor._public_line(self.old), executor._public_line(pending)],
        )

    def test_deleting_the_server_forgets_the_replaced_key(self):
        """Fable's decision: the replaced key's private half leaves the
        panel with the server."""
        self._switched()
        self.assertTrue(self.host.sudo().key_file_previous)
        delete = self.env["cloud.job"].create({
            "name": "Delete Host", "host_id": self.host.id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", "delete_host")], limit=1,
            ).id,
        })
        asyncio.run(DeleteHostExecutor(delete, self.host).on_success({}))
        self.env.invalidate_all()
        host = self.host.sudo().with_context(active_test=False)
        self.assertFalse(host.active)
        self.assertFalse(host.key_file_previous or host.previous_key_public)

    def test_deleting_the_server_keeps_a_key_another_server_signs_in_with(self):
        """Codex's round 4, H4: another server of the panel signs in to the
        same machine with the old key this server's rotation has yet to
        remove: deleting this server leaves that key there, and says so;
        once that server is archived, the key goes."""
        new = self._switched()
        twin = self.env["cloud.host"].create({
            "name": "twin-host", "ip_address": "192.0.2.90", "user": "deploy",
            "wildcard_domain": "twin.example.com", "login_type": "ssh_key",
            "key_file": self.old,
        })
        delete = self.env["cloud.job"].create({
            "name": "Delete Host", "host_id": self.host.id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", "delete_host")], limit=1,
            ).id,
        })
        rotation = HostKeyRotationExecutor(self.job, self.host)
        executor = DeleteHostExecutor(delete, self.host)
        keys = executor.get_extra_vars()["ic_panel_key"]
        self.assertEqual(keys.splitlines(), [rotation._public_line(new)])
        logged = self._logged(executor)
        self.assertIn(_fingerprint(self.old), logged)
        self.assertIn("'twin-host' still signs in to the same machine", logged)
        twin.active = False
        keys = DeleteHostExecutor(delete, self.host).get_extra_vars()["ic_panel_key"]
        self.assertEqual(
            keys.splitlines(),
            [rotation._public_line(new), rotation._public_line(self.old)],
        )

    def test_a_failed_teardown_does_not_ask_to_remove_a_key_another_server_uses(self):
        """Codex's round 6, medium 8: the teardown of a server without a
        proxy failed, and another server of the panel signs in to the same
        machine with its key: the log says the key was kept for it, and does
        not ask to remove it."""
        self.env["cloud.host"].create({
            "name": "twin-host", "ip_address": "192.0.2.90", "user": "deploy",
            "wildcard_domain": "twin.example.com", "login_type": "ssh_key",
            "key_file": self.old,
        })
        delete = self.env["cloud.job"].create({
            "name": "Delete Host", "host_id": self.host.id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", "delete_host")], limit=1,
            ).id,
        })
        executor = DeleteHostExecutor(delete, self.host)
        asyncio.run(executor.on_failure({}, ["unreachable"]))
        logged = self._logged(executor)
        self.assertNotIn("remove the panel's key", logged)
        self.assertIn(f"The panel's key ({_fingerprint(self.old)}) was kept", logged)
        self.assertIn("'twin-host' still signs in to the same machine", logged)
        self.assertIn("/etc/sudoers.d/incubacloud-system", logged)

    def test_a_failed_teardown_names_the_rotation_s_keys_before_forgetting_them(self):
        """Codex's round 4, M3: a teardown that failed on a server without
        a proxy archives it all the same; its log names, by fingerprint,
        the key in use and the one the rotation had yet to remove, before
        the panel forgets them."""
        new = self._switched()
        delete = self.env["cloud.job"].create({
            "name": "Delete Host", "host_id": self.host.id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", "delete_host")], limit=1,
            ).id,
        })
        executor = DeleteHostExecutor(delete, self.host)
        asyncio.run(executor.on_failure({}, ["unreachable"]))
        logged = self._logged(executor)
        self.assertIn(_fingerprint(new), logged)
        self.assertIn(_fingerprint(self.old), logged)
        self.env.invalidate_all()
        host = self.host.sudo().with_context(active_test=False)
        self.assertFalse(host.active)
        self.assertFalse(host.previous_key_public or host.key_file_previous)

    def test_a_key_given_up_goes_with_a_login_changed_by_hand(self):
        """Codex's round 4, M2: only a key given up is left to remove; the
        address changed by hand would have the next run look for it on
        another machine. While the job runs the change is refused; once it
        ended, the change gives the rotation up and the warning names that
        key."""
        executor = HostKeyRotationExecutor(self.job, self.host)
        given_up = _new_key_file()
        self.host._write_key_rotation_step({
            "discarded_key_public": executor._public_line(given_up),
        })
        self.env.flush_all()
        self.job.state = "started"
        with self.assertRaisesRegex(UserError, "being rotated"):
            self.host.sudo().write({"ip_address": "192.0.2.99"})
        self.job.state = "failed"
        self.host.sudo().write({"ip_address": "192.0.2.99"})
        self.assertFalse(self._state()["discarded"])
        self.assertEqual(
            self._alert(OLD_KEY_LEFT_ALERT).mapped("dedup_key"), [_fingerprint(given_up)],
        )
        audit = self.env["cloud.audit.log"].sudo().search([
            ("host_id", "=", self.host.id),
            ("action", "=", "Host SSH key rotation given up"),
        ])
        self.assertEqual(audit.details, _fingerprint(given_up))

    def test_a_neutralized_copy_forgets_the_rotation(self):
        """``neutralize.sql`` clears the pending key, the one to remove and
        the one given up."""
        HostKeyRotationExecutor(self.job, self.host)._store_pending(self.old)
        self.host.sudo().write({
            "previous_key_public": "ssh-ed25519 AAAAPrevious incubacloud",
            "previous_key_records": _record("root", "AAAAPrevious"),
            "discarded_key_public": "ssh-ed25519 AAAADiscarded incubacloud",
            "key_file_previous": _new_key_file(),
            "key_switch_undated": True,
        })
        self.env.flush_all()
        with file_open("incubacloud/data/neutralize.sql") as sql:
            self.env.cr.execute(sql.read())
        state = self._state()
        self.assertFalse(state["pending"] or state["previous"] or state["discarded"])
        self.assertFalse(self.host.sudo().key_file_previous)
        self.assertFalse(self.host.sudo().key_switch_undated)
        self.assertFalse(self.host.sudo().previous_key_records)

    def test_the_same_key_on_the_same_machine_twice_is_refused(self):
        """Another server of the panel that signs in to this machine with
        this key would lose its way in: refused before anything is queued."""
        self.assertIsNone(self.host._key_rotation_refusal())
        twin = self.env["cloud.host"].create({
            "name": "twin-host", "ip_address": "192.0.2.90", "user": "deploy",
            "wildcard_domain": "twin.example.com", "login_type": "ssh_key",
            "key_file": self.old,
        })
        self.assertIn("'twin-host'", self.host._key_rotation_refusal())
        self.assertNotIn(
            "host_key_rotation", self.host._offered_actions().mapped("code"),
        )
        with self.assertRaisesRegex(UserError, "same SSH key"):
            self.env["cloud.job"].enqueue(self.host.id, False, "host_key_rotation")
        twin.write({"key_file": _new_key_file()})
        self.assertIsNone(self.host._key_rotation_refusal())

    def test_a_retry_is_refused_as_a_rotation_is_unless_half_done(self):
        """A retry asks what queueing asks: a server that signs in with a
        password now has no key to rotate, but what a rotation left half
        done on it is always the retry's to finish."""
        self.job.sudo().write({"state": "failed"})
        self.host.write({"login_type": "password", "password": "secret-password-1"})
        with self.assertRaisesRegex(UserError, "signs in with a password"):
            self.job.retry_job()
        self.assertFalse(self.env["cloud.job"].search([
            ("retry_of_id", "=", self.job.id),
        ]))
        self.host.sudo().write({
            "previous_key_public": "ssh-ed25519 AAAAPrevious incubacloud",
        })
        retry = self.env["cloud.job"].browse(self.job.retry_job())
        self.assertEqual(retry.retry_of_id, self.job)

    def test_a_server_given_the_old_key_since_the_switch_keeps_it(self):
        """Fable's 4: another server of the panel that signs in to this
        machine with the old key, given it after step 4: the old key is
        not removed, the rotation stays half done, and the warning names
        that server."""
        self._switched()
        self.env["cloud.host"].create({
            "name": "twin-host", "ip_address": "192.0.2.90", "user": "deploy",
            "wildcard_domain": "twin.example.com", "login_type": "ssh_key",
            "key_file": self.old,
        })
        self.env.flush_all()
        executor = self._attempt()
        self.assertNotIn("drop", self.script_calls)
        self.assertTrue(self._state()["previous"])
        self.assertEqual(self._everywhere(self.old), ["incubacloud", "root", "ubuntu"])
        asyncio.run(executor.on_success({}))
        self.assertIn("'twin-host'", self._alert(OLD_KEY_LEFT_ALERT).message)

    def test_a_user_without_the_manager_role_cannot_rotate_nor_read_the_keys(self):
        """A member of a project's team neither queues a rotation of a
        server nor reads the keys of one half done."""
        HostKeyRotationExecutor(self.job, self.host)._store_pending(self.old)
        self.env.invalidate_all()
        member = new_test_user(
            self.env, login="rotation-member", groups="base.group_user,incubacloud.group_cloud_user",
        )
        with self.assertRaises(Exception) as caught:
            self.env["cloud.job"].with_user(member).enqueue(
                self.host.id, False, "host_key_rotation",
            )
        self.assertIsInstance(caught.exception, (AccessError, UserError))
        manager = new_test_user(
            self.env, login="rotation-reader",
            groups="base.group_user,incubacloud.group_cloud_manager",
        )
        for user in (member, manager):
            for field in (
                "key_file_pending", "previous_key_public", "discarded_key_public",
                "key_file_previous",
            ):
                with self.subTest(user=user.login, field=field), self.assertRaises(AccessError):
                    self.host.with_user(user).read([field])


class TestTheRemovalIsProven(RotationCase):
    """Step 5 removes the old key only with a copy, and says what it proved."""

    def test_a_worker_lost_after_the_removal_leaves_the_new_key_in(self):
        """The worker dies after the drop, before the new key signed in:
        the new key stays beside where the old one was, and the next
        attempt signs in with it and ends the rotation."""
        self._switched()
        real = HostKeyRotationExecutor._try_key

        async def lost(*_args, **_kwargs):
            """The worker dies as it tries the new key."""
            raise _WorkerDied

        with patch.object(HostKeyRotationExecutor, "_try_key", autospec=True, side_effect=lost):
            self._raises(_WorkerDied, self._attempt)
        self.assertTrue(self._state()["previous"])
        self.assertEqual(self._everywhere(self.old), [])
        new = self._state()["key"]
        self.assertEqual(self._everywhere(new), ["incubacloud", "root", "ubuntu"])
        with patch.object(HostKeyRotationExecutor, "_try_key", autospec=True, side_effect=real):
            self._attempt()
        self.assertFalse(self._state()["previous"])
        self.assertEqual(self.script_calls, ["add", "list", "drop", "list", "drop"])

    def test_a_removal_that_stopped_keeps_the_rotation_for_a_new_run(self):
        """Fable's lows 3 and 4: only exits 0 and 4 end it; another says
        so, and claims no lines were put back."""
        self._switched()
        for status in (2, 3, 127):
            with self.subTest(status=status):
                self.drop_exit = status
                self.script_calls = []
                executor = self._attempt()
                self.assertEqual(self.script_calls, ["list", "drop"])
                self.assertTrue(self._state()["previous"])
                self.assertNotIn("put back", str(executor._old_key_left))
                if status == 3:
                    self.assertIn("not in the authorized_keys", str(executor._old_key_left))
                else:
                    self.assertIn(f"exit {status}", str(executor._old_key_left))

    def test_a_removal_that_took_the_new_key_too_puts_the_old_one_back(self):
        """Codex's high of round 6: a fault of the removal took the new key
        off too, with the session still open. The old key's lines go back
        as the removal recorded them, without the new key's line to stand
        beside, a new connection signs in with the old key, and the job
        fails with the critical alert."""
        new = self._switched()
        self.drop_takes_new = True
        executor = HostKeyRotationExecutor(self.job, self.host)
        caught = self._raises(NewKeyLost, lambda: self._attempt(executor))
        self.assertEqual(self.script_calls, ["add", "list", "drop", "put-back"])
        self.assertEqual(self._everywhere(self.old), ["incubacloud", "root", "ubuntu"])
        self.assertEqual(self._everywhere(new), [])
        self.assertEqual(self.signed_in[-1], _body(self.old))
        self.assertIn("the server refused it", str(caught))
        self.assertIn("a new connection signs in with it", str(caught))
        self.assertEqual(self._state()["key"], self.old)
        asyncio.run(executor.on_abort(caught))
        self.assertEqual(self._alert(ROTATION_FAILED_ALERT).level, "critical")
        self.assertFalse(self._alert(OLD_KEY_LEFT_ALERT))

    def test_an_old_key_put_back_that_does_not_sign_in_asks_for_the_console(self):
        """The old key goes back, and the server refuses it too: the
        critical alert says the provider's console is needed."""
        self._switched()
        self.break_on_drop = self.for_good = True
        executor = HostKeyRotationExecutor(self.job, self.host)
        caught = self._raises(NewKeyLost, lambda: self._attempt(executor))
        self.assertEqual(self.script_calls, ["add", "list", "drop", "put-back"])
        self.assertEqual(self._everywhere(self.old), ["incubacloud", "root", "ubuntu"])
        self.assertIn("could not sign in with it (the server refused it)", str(caught))
        self.assertIn("provider's console", str(caught))
        asyncio.run(executor.on_abort(caught))
        alert = self._alert(ROTATION_FAILED_ALERT)
        self.assertEqual(alert.level, "critical")
        self.assertIn("provider's console", alert.message)

    def test_an_old_key_not_proven_leaves_the_panel_on_the_new_key_and_names_both(self):
        """An old key put back that a new connection does not prove keeps
        the fields as they were: the panel signs in with the new key, the
        old one still to remove; the alert and the audit name both keys, so
        that a person knows which one the server may hold."""
        new = self._switched()
        previous = self._state()["previous"]
        self.break_on_drop = self.for_good = True
        executor = HostKeyRotationExecutor(self.job, self.host)
        caught = self._raises(NewKeyLost, lambda: self._attempt(executor))
        state = self._state()
        self.assertEqual(state["key"], new)
        self.assertEqual(state["previous"], previous)
        self.assertFalse(state["discarded"])
        self.assertEqual(self.host.sudo().key_file_previous, self.old)
        self.assertNotIn("back on its previous key", str(caught))
        asyncio.run(executor.on_abort(caught))
        alert = self._alert(ROTATION_FAILED_ALERT)
        audit = self.env["cloud.audit.log"].sudo().search([
            ("job_id", "=", self.job.id),
            ("action", "=", "Host SSH key rotation failed"),
        ])
        for text in (str(caught), alert.message, audit.details):
            self.assertIn(_fingerprint(new), text)
            self.assertIn(_fingerprint(self.old), text)
        self.assertFalse(self.env["cloud.audit.log"].sudo().search([
            ("job_id", "=", self.job.id),
            ("action", "=", "Host SSH key rotation undone"),
        ]))

    def test_a_removal_that_raised_puts_the_old_key_back_as_listed_before(self):
        """Codex's round 6, high 3: the removal timed out after it took the
        old key off, and printed no record; the session still runs a
        command and the new key is refused: the old key's lines go back as
        ``list`` recorded them before the removal, in every account and with
        their options, never as a line of its own; a new connection proves
        it, and the panel signs in with it again."""
        new = self._switched()
        self.break_on_drop = True
        self.drop_raises = TimeoutError()
        executor = HostKeyRotationExecutor(self.job, self.host)
        caught = self._raises(NewKeyLost, lambda: self._attempt(executor))
        self.assertEqual(self.script_calls, ["add", "list", "drop", "put-back"])
        self.assertEqual(self._everywhere(self.old), ["incubacloud", "root", "ubuntu"])
        self.assertEqual(self.signed_in[-1], _body(self.old))
        self.assertNotIn("without options", str(caught))
        self.assertIn("the old key was put back as it was", str(caught))
        self.assertIn("back on its previous key", str(caught))
        state = self._state()
        self.assertEqual(state["key"], self.old)
        self.assertFalse(state["previous"])
        self.assertEqual(state["discarded"].split()[1], _body(new))
        self.assertFalse(self.host.sudo().previous_key_records)

    def test_a_removal_that_raised_with_the_new_key_signing_in_is_left_to_a_new_run(self):
        """The removal raised and the new key signs in: nothing is put
        back, and the rotation waits for a new run, as before."""
        new = self._switched()
        self.drop_raises = TimeoutError()
        executor = self._attempt()
        self.assertEqual(self.script_calls, ["add", "list", "drop"])
        self.assertIn("its removal stopped (TimeoutError)", str(executor._old_key_left))
        state = self._state()
        self.assertEqual(state["key"], new)
        self.assertTrue(state["previous"])

    def test_a_session_lost_in_the_removal_with_both_keys_refused_is_critical(self):
        """Codex's round 6, high 7: the removal raised and the job's session
        runs nothing more; the new key and the old one are each tried on a
        connection of their own, and neither signs in: the panel may have
        lost its way in, the critical alert says so, naming both keys and
        the provider's console, not the warning of an old key to remove."""
        new = self._switched()
        self.break_on_drop = self.for_good = True
        self.drop_raises = TimeoutError()
        self.dead_after_drop = True
        executor = HostKeyRotationExecutor(self.job, self.host)
        caught = self._raises(NewKeyLost, lambda: self._attempt(executor))
        self.assertEqual(self.script_calls, ["add", "list", "drop"])
        self.assertIn("provider's console", str(caught))
        self.assertIn(_fingerprint(new), str(caught))
        self.assertIn(_fingerprint(self.old), str(caught))
        state = self._state()
        self.assertEqual(state["key"], new)
        self.assertTrue(state["previous"])
        asyncio.run(executor.on_abort(caught))
        alert = self._alert(ROTATION_FAILED_ALERT)
        self.assertEqual(alert.level, "critical")
        self.assertIn("provider's console", alert.message)
        self.assertFalse(self._alert(OLD_KEY_LEFT_ALERT))

    def test_a_session_lost_in_the_removal_with_the_old_key_signing_in_switches_back(self):
        """Codex's round 6, high 7: the session is gone after a removal that
        raised, the new key is refused and the old one still signs in on a
        connection of its own: the panel signs in with the old key again."""
        new = self._switched()
        self.break_on_drop = True
        self.drop_raises = TimeoutError()
        self.dead_after_drop = True
        self.elsewhere.add(_body(self.old))
        executor = HostKeyRotationExecutor(self.job, self.host)
        caught = self._raises(NewKeyLost, lambda: self._attempt(executor))
        self.assertEqual(self.script_calls, ["add", "list", "drop"])
        self.assertIn("back on its previous key", str(caught))
        state = self._state()
        self.assertEqual(state["key"], self.old)
        self.assertFalse(state["previous"])
        self.assertEqual(state["discarded"].split()[1], _body(new))

    def test_a_session_lost_in_the_removal_with_the_new_key_signing_in_is_left_to_a_new_run(self):
        """The session is gone after a removal that raised, and the new key
        signs in on a connection of its own: the rotation waits for a new
        run, as before."""
        new = self._switched()
        self.drop_raises = TimeoutError()
        self.dead_after_drop = True
        executor = self._attempt()
        self.assertIn("its removal stopped (TimeoutError)", str(executor._old_key_left))
        state = self._state()
        self.assertEqual(state["key"], new)
        self.assertTrue(state["previous"])

    def test_an_old_key_let_in_from_elsewhere_is_not_proven_gone(self):
        """C2: only a refusal at authentication proves it, and for the
        account tried."""
        self.elsewhere.add(_body(self.old))
        executor = self._attempt()
        self.assertFalse(self._state()["previous"])
        self.assertIn("still lets it in as root", str(executor._old_key_left))

    def test_an_old_key_let_in_without_a_command_is_not_proven_gone(self):
        """C2: a session that opened and refused ``true`` is a sign-in."""
        self.elsewhere.add(_body(self.old))
        self.no_commands.add(_body(self.old))
        executor = self._attempt()
        self.assertIn("still lets it in", str(executor._old_key_left))

    def test_a_later_attempt_still_checks_the_old_key_is_refused(self):
        """C2 and Fable's decision of 9-dec: the old key's private half is
        kept encrypted from step 4 (``key_file_previous``), so an attempt
        after a park proves it refused; one it signs in with is named, for
        the account it was tried as."""
        self._switched()
        self.assertTrue(self.host.sudo().key_file_previous)
        executor = self._attempt()
        self.assertFalse(self._state()["previous"])
        self.assertEqual(executor._old_key_left, "")
        self.assertFalse(self.host.sudo().key_file_previous)

    def test_a_warning_of_another_key_is_not_closed_by_a_rotation(self):
        """Codex's 8: warnings are a key's, by its fingerprint; the end of
        a rotation closes its own old key's only."""
        other = "SHA256:AnotherKeyStillAuthorized"
        self.env["cloud.alert"].sudo().raise_alert(
            OLD_KEY_LEFT_ALERT, "Another key may still sign in.",
            level="warning", host=self.host, key=other,
        )
        self._attempt()
        self.assertEqual(self._alert(OLD_KEY_LEFT_ALERT).mapped("dedup_key"), [other])

    def test_the_new_key_is_tried_alone(self):
        """C2: no agent, password, keyboard-interactive, GSS or host-based
        login when a key is tried."""
        executor = HostKeyRotationExecutor(self.job, self.host)

        async def sign_in():
            """Open and close a connection through the real method."""
            async with _CONNECT_WITH(executor, self.old):
                pass

        with patch.object(rotation.asyncssh, "connect", autospec=True) as connect:
            asyncio.run(sign_in())
        kwargs = connect.call_args.kwargs
        self.assertEqual(len(kwargs["client_keys"]), 1)
        self.assertNotIn("password", kwargs)
        self.assertIsNone(kwargs["agent_path"])
        for way in ("password_auth", "kbdint_auth", "gss_auth", "host_based_auth"):
            self.assertIs(kwargs[way], False, way)


class TestTheLinesPutBack(RotationCase):
    """The old key's lines, listed and kept before a removal, and put back."""

    def _given_up(self):
        """A key a rotation gave up, in every account and on the host's
        ``discarded_key_public``; return its public line."""
        given_up = _new_key_file()
        line = HostKeyRotationExecutor(self.job, self.host)._public_line(given_up)
        for keys in self.accounts.values():
            keys.append(_body(given_up))
        self.host._write_key_rotation_step({"discarded_key_public": line})
        self.env.flush_all()
        return line

    def test_the_lines_kept_before_a_removal_are_put_back_by_a_later_attempt(self):
        """Codex's round 6, high 4: the first attempt's removal took the old
        key off two accounts and stopped at the third (a file changed); the
        next one takes it off the third and the new key is refused: the
        lines of all three go back, from what the host kept before the
        first removal."""
        self._switched()
        self.drop_skips = {"ubuntu"}
        first = HostKeyRotationExecutor(self.job, self.host)
        self._raises(RetryableJobError, lambda: self._attempt(first))
        self.assertEqual(self.script_calls, ["add", "list", "drop"])
        self.assertEqual(self._everywhere(self.old), ["ubuntu"])
        self.env.invalidate_all()
        kept = self.host.sudo().previous_key_records.splitlines()
        self.assertEqual(
            sorted(kept), sorted(_record(home, _body(self.old)) for home in self.accounts),
        )
        self.assertNotIn("@line", self._logged(first))
        self.break_on_drop = True
        self.script_calls = []
        executor = HostKeyRotationExecutor(self.job, self.host)
        session = self._transport(self.host.sudo().key_file)
        self.env.invalidate_all()
        executor.pre_run_checks()
        caught = self._raises(NewKeyLost, lambda: asyncio.run(
            executor.before_execute(session),
        ))
        self.assertEqual(self.script_calls, ["list", "drop", "put-back"])
        _command, data = session.run_with_stdin.call_args.args
        self.assertEqual(len(data.decode().splitlines()), 3)
        self.assertEqual(self._everywhere(self.old), ["incubacloud", "root", "ubuntu"])
        self.assertIn("back on its previous key", str(caught))
        self.assertEqual(self._state()["key"], self.old)
        self.assertFalse(self.host.sudo().previous_key_records)

    def test_a_line_that_could_not_be_put_back_fails_the_job_with_nothing_removed(self):
        """Codex's round 6, high 2: a line of the old key with a tab, which
        put-back would refuse: nothing is removed, the job fails, and the
        warning names the file."""
        self._switched()
        self.unsafe = {"ubuntu"}
        executor = HostKeyRotationExecutor(self.job, self.host)
        caught = self._raises(KeyRotationFailed, lambda: self._attempt(executor))
        self.assertNotIsInstance(caught, NewKeyLost)
        self.assertEqual(caught.step, 5)
        self.assertEqual(self.script_calls, ["add", "list"])
        self.assertEqual(self._everywhere(self.old), ["incubacloud", "root", "ubuntu"])
        self.assertIn("/home/ubuntu/.ssh/authorized_keys", str(caught))
        self.assertIn("nothing was removed", str(caught))
        self.assertTrue(self._state()["previous"])
        self.assertFalse(self.host.sudo().previous_key_records)
        asyncio.run(executor.on_abort(caught))
        alert = self._alert(OLD_KEY_LEFT_ALERT)
        self.assertEqual(alert.level, "warning")
        self.assertIn("/home/ubuntu/.ssh/authorized_keys", alert.message)
        self.assertFalse(self._alert(ROTATION_FAILED_ALERT))

    def test_an_old_key_put_back_in_part_is_tried_and_switched_back_to(self):
        """Codex's round 6, high 1: put-back restored the panel's account
        and ended with 4 for another file: the old key is tried all the
        same, signs in, and the panel signs in with it again."""
        new = self._switched()
        self.break_on_drop = True
        self.put_back_exit = 4
        caught = self._raises(NewKeyLost, self._attempt)
        self.assertIn("put back in part", str(caught))
        self.assertIn("a new connection signs in with it", str(caught))
        self.assertIn("back on its previous key", str(caught))
        state = self._state()
        self.assertEqual(state["key"], self.old)
        self.assertEqual(state["discarded"].split()[1], _body(new))

    def test_an_old_key_put_back_whose_answer_was_lost_is_tried_and_switched_back_to(self):
        """Codex's round 6, high 1: put-back's answer was lost after it put
        the lines back: the old key is tried, signs in, and the panel signs
        in with it again."""
        self._switched()
        self.break_on_drop = True
        self.put_back_raises = TimeoutError()
        caught = self._raises(NewKeyLost, self._attempt)
        self.assertIn("its answer was lost", str(caught))
        self.assertIn("back on its previous key", str(caught))
        self.assertEqual(self._state()["key"], self.old)

    def test_a_rotation_another_run_moved_on_gets_nothing_put_back(self):
        """Codex's round 6, high 5: while this attempt tried the new key,
        another run of the job ended the rotation: the state it read under
        the host's lock is no longer step 5's, and nothing is put back."""
        new = self._switched()
        self.break_on_drop = True
        new_line = HostKeyRotationExecutor(self.job, self.host)._public_line(new)

        async def moved_on(_executor, _key_file, _sudo, attempts=4):
            """Another run gives the new key up while this one tries it."""
            self.host._write_key_rotation_step({
                "key_file": self.old, "previous_key_public": False,
                "key_file_previous": False, "discarded_key_public": new_line,
            })
            self.env.flush_all()
            return "denied"

        with patch.object(
            HostKeyRotationExecutor, "_try_key", autospec=True, side_effect=moved_on,
        ):
            caught = self._raises(NewKeyLost, self._attempt)
        self.assertEqual(self.script_calls, ["add", "list", "drop"])
        self.assertIn("another run of this job changed the rotation", str(caught))
        self.assertIn("did not put the old key back", str(caught))

    def test_a_key_given_up_whose_removal_took_the_key_in_use_puts_it_back(self):
        """Codex's round 6, high 6: the removal of a key given up took the
        key in use off too: a new connection does not sign in with it, its
        lines go back as listed before the removal, and it is proven."""
        self._given_up()
        self.drop_takes_new = True
        executor = HostKeyRotationExecutor(self.job, self.host)
        asyncio.run(executor._drop_discarded(self._transport(self.old)))
        self.assertEqual(self.script_calls, ["list", "drop", "put-back"])
        self.assertEqual(self._everywhere(self.old), ["incubacloud", "root", "ubuntu"])
        self.assertEqual(self.signed_in[-1], _body(self.old))
        self.assertFalse(self._state()["discarded"])
        self.assertIn("signs in again", self._logged(executor))

    def test_a_key_in_use_still_refused_after_its_put_back_is_critical(self):
        """Codex's round 6, high 6: put back, the key in use still does not
        sign in: the job fails with the critical alert, which asks for the
        provider's console."""
        self._given_up()
        self.drop_takes_new = True
        self.put_back_fails = True
        executor = HostKeyRotationExecutor(self.job, self.host)
        caught = self._raises(KeyRotationFailed, lambda: self._attempt(executor))
        self.assertEqual(self.script_calls, ["list", "drop", "put-back"])
        self.assertIn(_fingerprint(self.old), str(caught))
        self.assertIn("provider's console", str(caught))
        asyncio.run(executor.on_abort(caught))
        alert = self._alert(ROTATION_FAILED_ALERT)
        self.assertEqual(alert.level, "critical")
        self.assertIn("provider's console", alert.message)

    def test_a_key_given_up_is_not_removed_when_a_line_of_the_key_in_use_could_not_go_back(self):
        """Codex's round 6, high 6, with high 2: a line of the key in use
        that put-back would refuse keeps the key given up where it is."""
        line = self._given_up()
        self.unsafe = {"ubuntu"}
        executor = HostKeyRotationExecutor(self.job, self.host)
        left = asyncio.run(executor._drop_discarded(self._transport(self.old)))
        self.assertEqual(self.script_calls, ["list"])
        self.assertIn("/home/ubuntu/.ssh/authorized_keys", left)
        self.assertEqual(self._state()["discarded"], line)


class TestAWorkerThatDiesLate(RotationCase):
    """What a death after a step committed leaves the next run."""

    def test_a_key_given_up_and_not_yet_removed_is_removed_by_the_next_run(self):
        """C3: the pending key left the database, and the worker died
        before its line left the server: the next run removes it first."""
        executor = HostKeyRotationExecutor(self.job, self.host)
        pending = executor._store_pending(self.old)
        transport = self._transport(self.old)
        asyncio.run(executor._install(transport, self.old, pending))
        with patch.object(
            HostKeyRotationExecutor, "_drop_discarded", autospec=True,
            side_effect=RuntimeError("worker lost"),
        ):
            self._raises(RuntimeError, lambda: asyncio.run(
                executor._discard(transport, self.old, pending, signed_in=False),
            ))
        self.assertEqual(self._state()["discarded"], executor._public_line(pending))
        self.assertEqual(self._everywhere(pending), ["incubacloud", "root", "ubuntu"])
        self.assertEqual(
            self.host._key_rotation_public_lines(), [executor._public_line(pending)],
        )
        self._attempt(HostKeyRotationExecutor(self._new_job(), self.host))
        state = self._state()
        self.assertFalse(state["discarded"])
        self.assertEqual(self._everywhere(pending), [])
        self.assertEqual(self._everywhere(state["key"]), ["incubacloud", "root", "ubuntu"])

    def test_the_same_job_after_the_end_does_not_rotate_again(self):
        """C3: the rotation ended and its warning was raised with it; the
        worker died before ``on_success``: the job's next attempt does
        nothing, and the warning stays."""
        self.stuck = {"ubuntu"}
        self._attempt()
        key = self._state()["key"]
        self.assertTrue(self._alert(OLD_KEY_LEFT_ALERT))
        calls = list(self.script_calls)
        again = self._attempt()
        self.assertTrue(again._done_before)
        self.assertEqual(self._state()["key"], key)
        self.assertEqual(self.script_calls, calls)
        asyncio.run(again.on_success({}))
        self.assertTrue(self._alert(OLD_KEY_LEFT_ALERT))

    def test_a_job_that_ended_another_s_rotation_does_not_rotate_again(self):
        """Fable's 5: a second job removed the old key the first one left;
        its worker died before ``on_success``: its next attempt makes no
        new key."""
        self._switched()
        second = self._new_job()
        self._attempt(HostKeyRotationExecutor(second, self.host))
        state = self._state()
        self.assertFalse(state["previous"])
        calls = list(self.script_calls)
        again = self._attempt(HostKeyRotationExecutor(second, self.host))
        self.assertTrue(again._done_before)
        self.assertEqual(self._state(), state)
        self.assertEqual(self.script_calls, calls)

    def test_a_state_moved_during_the_grace_is_left_to_its_run(self):
        """C4: during the wait after step 4, another rotation switched the
        host again: this attempt removes nothing of it."""
        newer = _new_key_file()
        newer_line = HostKeyRotationExecutor(self.job, self.host)._public_line(newer)

        async def another_rotation(_seconds):
            """Play a second rotation's step 4, as the worker waits."""
            self.host._write_key_rotation_step({
                "key_file": newer, "previous_key_public": newer_line,
            })
            self.env.flush_all()

        self.sleep.side_effect = another_rotation
        executor = self._attempt()
        self.assertEqual(self.script_calls, ["add"])
        self.assertEqual(self._state()["previous"], newer_line)
        self.assertEqual(self._everywhere(self.old), ["incubacloud", "root", "ubuntu"])
        self.assertFalse(executor._finished)


class TestTheEndsOfAJob(RotationCase):
    """The alerts, the audit and the queue, as the job ends or waits."""

    def test_a_worker_lost_after_step_4_is_the_warning_not_the_critical_alert(self):
        """Fable's low 5."""
        self._switched()
        executor = HostKeyRotationExecutor(self.job, self.host)
        asyncio.run(executor.on_abort(JobWorkerLost("The job's worker was lost.")))
        alert = self._alert(OLD_KEY_LEFT_ALERT)
        self.assertEqual(alert.level, "warning")
        self.assertIn("counts as the panel's", alert.message)
        self.assertNotIn("by itself", alert.message)
        self.assertFalse(self._alert(ROTATION_FAILED_ALERT))

    def test_an_error_s_text_reaches_neither_the_alert_nor_the_audit(self):
        """Codex's medium: an error the panel did not word is told by its
        type and code."""
        executor = HostKeyRotationExecutor(self.job, self.host)
        executor._step = 2
        leak = OSError(errno.EACCES, "enc:c2VjcmV0 PRIVATE KEY")
        asyncio.run(executor.on_abort(leak))
        alert = self._alert(ROTATION_FAILED_ALERT)
        audit = self.env["cloud.audit.log"].sudo().search([
            ("host_id", "=", self.host.id),
            ("action", "=", "Host SSH key rotation failed"),
        ])
        for text in (alert.message, audit.details, self._logged(executor)):
            self.assertIn("PermissionError, EACCES", text)
            self.assertNotIn("enc:", text)
            self.assertNotIn("PRIVATE", text)

    def test_only_an_attempt_that_runs_now_holds_the_removal(self):
        """Fable's low 1: a job whose queue job is parked or waiting reads
        the key again when it starts again."""
        self._switched()
        self._started_job(
            fields.Datetime.now() - timedelta(hours=1), state="pending",
        )
        HostKeyRotationExecutor(self.job, self.host).pre_run_checks()

    def test_a_worker_lost_tells_no_text_of_its_own(self):
        """Codex's 11: a lost worker is told in the panel's words."""
        self._switched()
        executor = HostKeyRotationExecutor(self.job, self.host)
        asyncio.run(executor.on_abort(JobWorkerLost("enc:c2VjcmV0 PRIVATE KEY")))
        for text in (self._alert(OLD_KEY_LEFT_ALERT).message, self._logged(executor)):
            self.assertIn("the job's worker was lost", text)
            self.assertNotIn("enc:", text)

    def test_an_email_that_fails_is_told_by_its_type(self):
        """Codex's 11: the notice's error text stays out of the log."""
        executor = HostKeyRotationExecutor(self.job, self.host)
        with patch.object(
            type(self.env["cloud.session.notice"]), "_session_notify", autospec=True,
            side_effect=ValueError("enc:c2VjcmV0 PRIVATE KEY"),
        ), self.assertLogs(rotation._logger.name, "WARNING") as logs:
            executor._tell_rotation(self.env, self.host)
        self.assertIn("ValueError", logs.output[0])
        self.assertNotIn("enc:", "\n".join(logs.output))

    def test_two_administrators_are_both_told(self):
        """Fable's low 14: every Administrator gets the notice."""
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.session_guard.notices", "on",
        )
        for login in ("rotation-admin-1", "rotation-admin-2"):
            new_test_user(
                self.env, login=login, email=f"{login}@example.com",
                groups="base.group_user,incubacloud.group_cloud_manager",
            )
        self._attempt()
        mails = self.env["mail.mail"].sudo().search([
            ("subject", "=", "The panel's SSH key for rotate-host was rotated"),
        ])
        addresses = " ".join(
            mails.mapped("email_to") + mails.mapped("recipient_ids.email"),
        )
        self.assertIn("rotation-admin-1@example.com", addresses)
        self.assertIn("rotation-admin-2@example.com", addresses)

    def test_a_lock_another_attempt_holds_puts_the_job_back(self):
        """Codex's 7: a busy lock is not a state another run moved: the
        attempt goes back in the queue, and nothing is done."""
        executor = HostKeyRotationExecutor(self.job, self.host)

        @contextmanager
        def busy(_executor):
            """A durable environment whose advisory lock times out."""
            env = MagicMock(spec=api.Environment)
            env.cr = MagicMock(spec=Cursor)
            env.cr.execute.side_effect = LockNotAvailable("lock timeout")
            yield env

        with patch.object(
            HostKeyRotationExecutor, "_durable_env", autospec=True, side_effect=busy,
        ):
            self._raises(RetryableJobError, lambda: asyncio.run(executor._change_server(
                self._transport(self.old), lambda _state: True, "add", "root", "a", "b",
            )))
        self.assertEqual(self.script_calls, [])

    def test_a_server_moved_meanwhile_is_not_changed(self):
        """Codex's 4: the state read under the lock names another server
        than the one the attempt connected to: nothing runs."""
        executor = HostKeyRotationExecutor(self.job, self.host)
        executor._target = ("192.0.2.200", 22, "root", ())
        status = asyncio.run(executor._change_server(
            self._transport(self.old), lambda _state: True,
            "add", "root", executor._public_line(self.old), "ssh-ed25519 AAAA x",
        ))
        self.assertIsNone(status)
        self.assertEqual(self.script_calls, [])

    def _attempt_on_a_moved_server(self):
        """Run an attempt whose session signed in on port 22 while the
        database, by then, names port 2222.

        The job's transaction keeps the port it read to open the session;
        the database is changed under it, as another transaction would.
        The refusal is the check of the session against the database: its
        own message, the target it kept being the session's, port 22, and
        the database's then being port 2222.

        :return: what the attempt raised
        :rtype: JobRefused
        """
        self.env.invalidate_all()
        executor = HostKeyRotationExecutor(self.job, self.host)
        executor.pre_run_checks()
        session = executor._target_of(self.host.sudo())
        self.assertEqual(session[1], 22)
        self.env.cr.execute(
            "UPDATE cloud_host SET port = 2222 WHERE id = %s", (self.host.id,),
        )
        caught = self._raises(JobRefused, lambda: asyncio.run(
            executor.before_execute(self._transport(self.old)),
        ))
        self.assertIs(type(caught), JobRefused)
        self.assertIn(
            "The server's address, port, user or host key changed while "
            "this job started: nothing was done.", str(caught),
        )
        self.assertEqual(executor._target, session)
        self.assertEqual(executor._target_of(self.host.sudo()), session)
        self.assertEqual(
            executor._read_state()["target"], (session[0], 2222, *session[2:]),
        )
        return caught

    def test_a_server_moved_before_the_rotation_began_is_not_touched(self):
        """Fable's 3: the session signed in to another server than the
        database names: no key is made and the script never runs."""
        self._attempt_on_a_moved_server()
        self.assertEqual(self.script_calls, [])
        state = self._state()
        self.assertFalse(state["pending"])
        self.assertEqual(state["key"], self.old)

    def test_a_server_moved_with_an_old_key_to_remove_keeps_it(self):
        """Fable's 3: with the old key still to remove, nothing is removed
        and the rotation's state stays as it was."""
        self._switched()
        before = self._state()
        calls = list(self.script_calls)
        self._attempt_on_a_moved_server()
        self.assertEqual(self.script_calls, calls)
        self.assertEqual(self._state(), before)
        self.assertEqual(self._everywhere(self.old), ["incubacloud", "root", "ubuntu"])

    def test_a_switch_the_worker_did_not_date_is_dated_by_the_next_attempt(self):
        """Codex's 10: step 4 committed and the worker died before dating
        it: the next attempt dates it and waits from then."""
        first = HostKeyRotationExecutor(self.job, self.host)
        pending = first._store_pending(self.old)
        transport = self._transport(self.old)
        asyncio.run(first._install(transport, self.old, pending))
        asyncio.run(first._test(transport, self.old, pending))
        first._switch(self.old, pending)
        self.env.invalidate_all()
        self.assertTrue(self.host.sudo().key_switch_undated)
        self._age_the_change(seconds=3600)
        self._raises(
            RetryableJobError, HostKeyRotationExecutor(self.job, self.host).pre_run_checks,
        )
        self.env.invalidate_all()
        host = self.host.sudo()
        self.assertFalse(host.key_switch_undated)
        self.assertGreater(
            host.security_key_changed_at, fields.Datetime.now() - timedelta(minutes=1),
        )

    def test_a_switch_that_could_not_be_dated_parks_and_removes_nothing(self):
        """Fable's 7: dating step 4 after its commit failed: the attempt
        parks without removing the old key, and the next one dates it."""
        with patch.object(HostKeyRotationExecutor, "_date_the_switch", autospec=True):
            self._raises(JobParked, self._attempt)
        self.assertNotIn("drop", self.script_calls)
        self.assertTrue(self._state()["previous"])
        self.assertTrue(self.host.sudo().key_switch_undated)
        self._raises(
            RetryableJobError, HostKeyRotationExecutor(self.job, self.host).pre_run_checks,
        )
        self.env.invalidate_all()
        self.assertFalse(self.host.sudo().key_switch_undated)

    def test_a_key_given_up_and_not_removed_stops_the_next_rotation(self):
        """Fable's low: a key given up whose removal stopped is not
        replaced by the next one given up: the next rotation removes it
        first, and makes no new key while it cannot."""
        executor = HostKeyRotationExecutor(self.job, self.host)
        given_up = _new_key_file()
        line = executor._public_line(given_up)
        for keys in self.accounts.values():
            keys.append(_body(given_up))
        self.host._write_key_rotation_step({"discarded_key_public": line})
        self.drop_exit = 7
        caught = self._raises(KeyRotationFailed, self._attempt)
        self.assertEqual(caught.step, 1)
        self.assertEqual(self.script_calls, ["list", "drop"])
        state = self._state()
        self.assertEqual(state["discarded"], line)
        self.assertFalse(state["pending"])
        self.assertEqual(state["key"], self.old)

    def test_a_job_without_a_state_does_not_hold_the_login(self):
        """Fable's low: ``not in`` counted a job without a state as one
        that has not ended."""
        self.job.state = False
        HostKeyRotationExecutor(self.job, self.host)._store_pending(self.old)
        self.env.invalidate_all()
        self.assertFalse(self.host._key_rotation_job_running())

    def test_a_park_through_the_queue_keeps_the_rotation_s_job_not_ended(self):
        """Fable's low 14: the park stored as queue_job's runner stores it
        (``retry_postpone``) leaves a job that has not ended, which still
        guards the login."""
        job = self.env["cloud.job"].browse(
            self.env["cloud.job"].enqueue(self.host.id, False, "host_key_rotation"),
        )
        stored = QueueJob.load(self.env, job.queue_job_id.uuid)
        stored.set_started()
        stored.store()
        self.env.flush_all()
        self._started_job(fields.Datetime.now() - timedelta(minutes=10))
        executor = HostKeyRotationExecutor(job, self.host)
        executor.pre_run_checks()
        parked = self._raises(JobParked, lambda: asyncio.run(
            executor.before_execute(self._transport(self.old)),
        ))
        stored.postpone(result=str(parked), seconds=parked.seconds)
        stored.set_pending(reset_retry=False)
        stored.store()
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertEqual(job.queue_job_id.state, "pending")
        self.assertIn(job.state, self.env["cloud.job"]._running_states)
        self.assertTrue(self.host._key_rotation_job_running())
        with self.assertRaisesRegex(UserError, "being rotated"):
            self.host.sudo().write({"key_file": _new_key_file()})
