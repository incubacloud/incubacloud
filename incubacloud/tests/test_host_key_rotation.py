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
import copy
import shlex
from contextlib import asynccontextmanager, contextmanager
from datetime import timedelta
from unittest.mock import MagicMock, patch

import asyncssh
from psycopg2 import OperationalError

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, new_test_user
from odoo.tools.misc import file_open

from odoo.addons.queue_job.exception import RetryableJobError

from ..models import host_key_rotation_executor as rotation
from ..models.abstract_executor import JobParked, JobRefused
from ..models.cloud_security_events import CODE_FOREIGN, _Pass
from ..models.delete_host_executor import DeleteHostExecutor
from ..models.host_key_rotation_executor import (
    OLD_KEY_GRACE_S,
    OLD_KEY_LEFT_ALERT,
    OLD_KEY_WAIT_MAX,
    ROTATION_FAILED_ALERT,
    HostKeyRotationExecutor,
    KeyRotationFailed,
    _import,
    _new_key_file,
)
from ..models.transport import CommandResult, SSHTransport

_OK = CommandResult(stdout="", exit_status=0)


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
        # the files are put back.
        self.break_on_drop = False
        self.broken = False
        self.saved = None
        self.signed_in = []
        self.script_calls = []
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

    def _transport(self, key_file):
        """The job's own connection, signed in with *key_file*.

        :rtype: SSHTransport
        """
        transport = MagicMock(spec=SSHTransport)
        body = _body(key_file)
        transport.run.side_effect = (
            lambda command, timeout=None: self._run(command, body)
        )
        return transport

    @asynccontextmanager
    async def _connect(self, _executor, key_file):
        """Stand in for ``_connect_with``: the server lets *key_file* in or not."""
        if self.cuts:
            raise self.cuts.pop(0)
        body = _body(key_file)
        if self.broken or body not in self.accounts[self.USER]:
            raise asyncssh.PermissionDenied("Permission denied")
        self.signed_in.append(body)
        yield self._transport(key_file)

    def _run(self, command, body):
        """Answer *command* run in a session signed in with the key *body*."""
        words = shlex.split(command)
        as_root = self.USER == "root"
        if words[:2] == ["sudo", "-n"]:
            if body not in self.sudo_bodies:
                return CommandResult(stdout="sudo: a password is required", exit_status=1)
            words, as_root = words[2:], True
        if words == ["true"] or words[0] in ("mkdir", "rm"):
            return _OK
        self.assertEqual(words[0], "bash", command)
        self.assertTrue(words[1].endswith("/rotate_panel_key.sh"), command)
        return self._script(words[2:], as_root)

    def _script(self, args, as_root):
        """Do what ``rotate_panel_key.sh`` *args* does to the accounts."""
        mode = args[0]
        self.script_calls.append(mode)
        if mode == "restore":
            self.accounts, self.broken = self.saved, False
            return CommandResult(stdout="Put the files back.", exit_status=0)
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
            return CommandResult(stdout="Added.", exit_status=0 if (
                other in self.accounts[account]
            ) else 4)
        self.assertEqual(mode, "drop")
        if len(args) > 4:
            self.saved = copy.deepcopy(self.accounts)
        for home in homes:
            if home not in self.stuck:
                self.accounts[home] = [k for k in self.accounts[home] if k != other]
        if self.break_on_drop:
            self.broken = True
        left = any(other in self.accounts[home] for home in homes)
        return CommandResult(stdout="Removed.", exit_status=4 if left else 0)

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

    def _started_job(self, started, host=None, code="restore_instance"):
        """A job of the panel running an attempt started at *started*."""
        host = host or self.host
        uuid = f"rotation-{code}-{host.id}-{started.timestamp()}"
        qjob = self.env["queue.job"].sudo().create({
            "uuid": uuid, "name": uuid, "state": "started",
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
        self.assertEqual(self.script_calls, ["add", "drop"])
        self.sleep.assert_any_await(OLD_KEY_GRACE_S)
        # The new key alone, before step 4 and after step 5; the old one
        # was refused at the end.
        self.assertEqual(self.signed_in, [_body(new), _body(new)])
        host = self.host.sudo()
        self.assertEqual(host.security_previous_key_fingerprint, _fingerprint(self.old))
        self.assertTrue(host.security_key_changed_at)
        audit = self.env["cloud.audit.log"].sudo().search([
            ("host_id", "=", self.host.id), ("action", "=", "Host SSH key rotated"),
        ])
        self.assertEqual(
            audit.details, f"{_fingerprint(self.old)} → {_fingerprint(new)}",
        )
        self.assertTrue(self.env["mail.mail"].sudo().search([
            ("subject", "=", "The panel's SSH key for rotate-host was rotated"),
        ]))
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
        self.assertEqual(self.script_calls, ["add", "drop"])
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
        caught = self._raises(KeyRotationFailed, lambda: self._attempt())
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
        caught = self._raises(KeyRotationFailed, lambda: self._attempt())
        self.assertEqual(caught.step, 2)
        self.assertEqual(self.script_calls, ["add"])
        self.assertEqual(self._state()["key"], self.old)
        self.assertFalse(self._state()["pending"])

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

        self.host.sudo().with_context(**{}).write({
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
        self.assertEqual(len(self.signed_in), 1)
        host = self.host.sudo()
        events = self.env["cloud.security.events"]
        tested = host.security_previous_key_fingerprint
        self.assertNotEqual(tested, _fingerprint(self.old))
        before = host.security_key_changed_at - timedelta(seconds=5)
        self.assertTrue(events._security_previous_key(host, tested, _ns(before)))
        later = host.security_key_changed_at + timedelta(minutes=5)
        self.assertFalse(events._security_previous_key(host, tested, _ns(later)))

    def test_without_sudo_only_its_own_keys_change_and_the_alert_says_so(self):
        """The other accounts keep the old key: the rotation ends with a
        warning naming what is left."""
        self.sudo_bodies = set()
        executor = self._attempt()
        new = self._state()["key"]
        self.assertEqual(self._everywhere(new), ["incubacloud"])
        self.assertEqual(self._everywhere(self.old), ["root", "ubuntu"])
        self.assertFalse(self._state()["previous"])
        asyncio.run(executor.on_success({}))
        alert = self._alert(OLD_KEY_LEFT_ALERT)
        self.assertEqual(alert.level, "warning")
        self.assertIn("cannot run sudo", alert.message)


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
        self.assertEqual(self.script_calls, ["add", "add", "drop"])

    def test_after_step_4_the_next_attempt_only_removes_the_old_key(self):
        """It waits as long as the old key may be in use, then removes it,
        without replacing the key again."""
        first = HostKeyRotationExecutor(self.job, self.host)
        pending = first._store_pending(self.old)
        transport = self._transport(self.old)
        asyncio.run(first._install(transport, self.old, pending))
        asyncio.run(first._test(transport, self.old, pending))
        first._switch(self.old, pending)
        self.assertEqual(self._state()["previous"], first._public_line(self.old))
        with self.assertRaises(RetryableJobError):
            HostKeyRotationExecutor(self.job, self.host).pre_run_checks()
        self._age_the_change()
        self._attempt()
        state = self._state()
        self.assertEqual(state["key"], pending)
        self.assertFalse(state["previous"])
        self.assertEqual(self._everywhere(self.old), [])
        self.assertEqual(self.script_calls, ["add", "drop"])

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
        running.sudo().state = "done"
        self.env.flush_all()
        self._attempt()
        self.assertFalse(self._state()["previous"])
        self.assertEqual(self._everywhere(self.old), [])

    def test_a_job_that_started_after_the_change_does_not_hold_it(self):
        """A job that started with the new key is no reason to wait."""
        first = HostKeyRotationExecutor(self.job, self.host)
        pending = first._store_pending(self.old)
        transport = self._transport(self.old)
        asyncio.run(first._install(transport, self.old, pending))
        asyncio.run(first._test(transport, self.old, pending))
        first._switch(self.old, pending)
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

    def _switched(self):
        """Steps 1 to 4 done, the change past its grace; return the new key."""
        first = HostKeyRotationExecutor(self.job, self.host)
        pending = first._store_pending(self.old)
        transport = self._transport(self.old)
        asyncio.run(first._install(transport, self.old, pending))
        asyncio.run(first._test(transport, self.old, pending))
        first._switch(self.old, pending)
        self._age_the_change()
        self.env.invalidate_all()
        return pending

    def test_a_new_key_that_fails_after_the_removal_gets_the_files_back(self):
        """The new key does not sign in once the old one is gone: the files
        are put back from the session that changed them, the panel keeps
        the new key, and a later rotation removes the old one again."""
        new = self._switched()
        self.break_on_drop = True
        executor = self._attempt()
        self.assertEqual(self.script_calls, ["add", "drop", "restore"])
        state = self._state()
        self.assertEqual(state["key"], new)
        self.assertTrue(state["previous"])
        self.assertEqual(self._everywhere(self.old), ["incubacloud", "root", "ubuntu"])
        asyncio.run(executor.on_success({}))
        self.assertIn("put back", self._alert(OLD_KEY_LEFT_ALERT).message)
        self.break_on_drop = False
        executor = self._attempt()
        self.assertFalse(self._state()["previous"])
        asyncio.run(executor.on_success({}))
        self.assertFalse(self._alert(OLD_KEY_LEFT_ALERT))

    def test_a_file_that_cannot_be_changed_ends_the_rotation_with_a_warning(self):
        """What a new run could not remove either is left to a person."""
        self._switched()
        self.stuck = {"ubuntu"}
        executor = self._attempt()
        self.assertFalse(self._state()["previous"])
        self.assertEqual(self._everywhere(self.old), ["ubuntu"])
        asyncio.run(executor.on_success({}))
        self.assertIn("could not change", self._alert(OLD_KEY_LEFT_ALERT).message)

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

    def test_the_login_cannot_change_by_hand_while_a_rotation_is_half_done(self):
        """Key, login type and user, from a person; the same values pass."""
        HostKeyRotationExecutor(self.job, self.host)._store_pending(self.old)
        self.env.invalidate_all()
        manager = new_test_user(
            self.env, login="rotation-manager",
            groups="base.group_user,incubacloud.group_cloud_manager",
        )
        host = self.host.with_user(manager)
        for vals in (
            {"key_file": _new_key_file()}, {"login_type": "password"},
            {"user": "ubuntu"},
        ):
            with self.subTest(vals=list(vals)), self.assertRaisesRegex(
                UserError, "being rotated",
            ):
                host.write(vals)
        host.write({"user": self.USER, "login_type": "ssh_key", "name": "renamed"})
        self.assertEqual(self.host.name, "renamed")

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

    def test_a_neutralized_copy_forgets_the_rotation(self):
        """``neutralize.sql`` clears the pending key and the one to remove."""
        HostKeyRotationExecutor(self.job, self.host)._store_pending(self.old)
        self.env.flush_all()
        with file_open("incubacloud/data/neutralize.sql") as sql:
            self.env.cr.execute(sql.read())
        self.env.invalidate_all()
        self.assertFalse(self.host.sudo().key_file_pending)
        self.assertFalse(self.host.sudo().previous_key_public)
