"""
Delete Host Executor
--------------------
Stops the metrics agents and Traefik and removes their directories via
``ansible/playbooks/host_teardown.yml``, then takes the panel's access
off the server: its key, and the operator account and sudo grant that
hardening made for it. Then it archives the host record so it
disappears from the dashboard while preserving job history.

Queued for a host whose proxy was deployed, and for one the panel reached
without deploying it (``cloud.host._teardown_reaches_server``), which is
archived even when the teardown fails.

Prerequisites (enforced at the controller level):
  - Host must have zero active instances.
  - Host must not run the metrics central (also checked before the run,
    for a job queued before the central moved there).
"""

import asyncssh

from odoo.tools.translate import LazyTranslate

from .abstract_executor import CANCELLED_WHILE_RUNNING, JobRefused
from .ansible_executor import AnsibleExecutor
from .cloud_alert import alert_text
from .host_hardening_executor import DEFAULT_HARDENED_USER

_lt = LazyTranslate(__name__)

#: The alert on an archived host whose teardown may have left the panel's
#: key on the server: a line in the job's log alone went unseen.
PANEL_KEY_LEFT_ALERT = "host_panel_key_left"


class DeleteHostExecutor(AnsibleExecutor):
    _job_type = "delete_host"
    _playbook = "playbooks/host_teardown.yml"

    def _host(self):
        return self.job.host_id

    def get_extra_vars(self):
        """Hand the playbook what it needs to take the panel's access off.

        ``ic_panel_key`` is the public half of the key the panel logs in
        with (empty for a password login, or a key it cannot read), and of
        the keys a rotation left half way, one a line: the lines the
        playbook removes from every ``authorized_keys`` of the server. A
        key another active server of the panel still signs in to the same
        machine with (``cloud.host._key_rotation_twins``) is left out: its
        removal would take that server's access away.
        ``ic_operator_user`` is the account hardening creates when the
        panel connected as root, which the playbook removes only when the
        panel made it (``files/remove_panel_access.sh``).

        :return: the playbook's extra-vars
        :rtype: dict
        """
        return {
            "ic_panel_key": "\n".join(self._keys_to_remove()),
            "ic_operator_user": DEFAULT_HARDENED_USER,
        }

    def _keys_to_remove(self):
        """Return the panel's public lines the teardown takes off the server.

        The key the panel signs in with and the ones a rotation left half
        way (``cloud.host._key_rotation_public_lines``), each once, but for
        a key another active server of the panel signs in to the same
        machine with, which stays and is named in the job's log.

        :return: OpenSSH public lines
        :rtype: list[str]
        """
        host = self._host()
        if not host:
            return []
        keys, seen = [], set()
        for line in (host._ssh_public_key(), *host._key_rotation_public_lines()):
            body = (line or "").split()[1:2]
            if not body or body[0] in seen:
                continue
            seen.add(body[0])
            twins = host._key_rotation_twins(body[0])
            if twins:
                self._sys(
                    f"The key {self._fingerprint(line)} stays on the server: "
                    + ", ".join(f"'{twin.name}'" for twin in twins)
                    + " still signs in to the same machine with it."
                )
                continue
            keys.append(line)
        return keys

    @staticmethod
    def _fingerprint(line):
        """Return the SHA256 fingerprint of an OpenSSH public line, or ``?``.

        :param str line: ``<type> <base64> [comment]``
        :rtype: str
        """
        try:
            return asyncssh.import_public_key(line).get_fingerprint("sha256")
        except Exception:  # noqa: BLE001 — a line that cannot be read has none
            return "?"

    def _rotation_keys_note(self, host):
        """Return the sentence naming the rotation's keys left by a failed teardown.

        Read before the rotation's state is forgotten: the keys a rotation
        left half way, by their SHA256 fingerprints, which may still be on
        the server since the playbook failed. Unwritten, as the alert it
        ends.

        :param host: the ``cloud.host`` being archived
        :return: a sentence, or ``""``
        :rtype: str
        """
        prints = [self._fingerprint(line) for line in host._key_rotation_public_lines()]
        if not prints:
            return ""
        return _lt(
            "A rotation of its key was half done: the keys %(keys)s may "
            "still be there too.",
            keys=", ".join(prints),
        )

    def _alert_key_left(self, host, message):
        """Raise the alert that the panel's key may be left on *host*'s server.

        Raised once the host is archived: archiving closes the host's open
        alerts (``cloud.host._dismiss_alerts_on_retirement``), and this one
        is about what the archive leaves behind.

        :param host: the archived ``cloud.host``
        :param message: a lazy text: what may be left, and what to do
        """
        self.env["cloud.alert"].sudo().raise_alert(
            PANEL_KEY_LEFT_ALERT, message, level="warning", host=host, job=self.job,
        )

    def pre_run_checks(self):
        """Refuse to tear down the server the metrics central runs on.

        The route refuses before queuing; this covers a job queued before
        the central was deployed there, or retried. The teardown removes
        the server's proxy before archiving, so refusing only at the
        archive would leave the central unreachable.

        :raises JobRefused: naming the host and the ways out
        """
        super().pre_run_checks()
        host = self._host()
        central = self.env["cloud.settings"].sudo()._live_central_host()
        if host and host == central:
            problem = self.env["cloud.settings"]._central_host_refusal(host)
            self._write_system_direct(f"⚠ {problem}")
            raise JobRefused(problem)

    async def on_success(self, results):
        """Archive the host, warning first when the panel's key may be left.

        ``ic_panel_key_left`` is the playbook's word that the access step
        ended without seeing the key gone from every ``authorized_keys``:
        the script said which ones may still hold it, or the step failed.
        The deletion goes on all the same, and the archived host keeps an
        alert that says so, naming the accounts the script named
        (``ic_panel_key_left_accounts``).

        :param dict results: the playbook's result
        """
        host = self._host()
        name = host.name if host else "?"
        facts = self.playbook_facts()
        left = str(facts.get("ic_panel_key_left")).strip().lower() in ("true", "1", "yes")
        if left:
            self._sys(
                "⚠ The panel's key may still be on the server: the output "
                "above names the authorized_keys it may be in; remove it "
                "from them by hand."
            )
        self._sys(f"✓ Host '{name}' cleaned up. Archiving record.")
        if host:
            host._forget_key_rotation()
            host.sudo().write({'active': False})
            if left:
                self._alert_key_left(host, self._key_left_message(
                    name, facts.get("ic_panel_key_left_accounts"),
                ))

    def _key_left_message(self, name, accounts):
        """Return the alert's text for a deletion that may have left the key.

        For ``raise_alert`` to write: the operator reads it in the panel,
        not in the job's log.

        :param str name: the deleted host's name
        :param accounts: the accounts whose ``authorized_keys`` may still
            hold the key, as the access script named them (``ubuntu,
            deploy``); empty when it named none (the step failed, or the
            accounts could not be listed)
        :return: what may be left, where, and what to do
        :rtype: str
        """
        accounts = str(accounts or "").strip()
        if accounts:
            return _lt(
                "Host '%(host)s' was deleted, and the panel's key may still be "
                "in the authorized_keys of %(accounts)s on its server: it could "
                "not be seen gone from them. As root on that server, remove the "
                "panel's key from them; the log of its deletion says why each "
                "one was left.",
                host=name, accounts=accounts,
            )
        return _lt(
            "Host '%(host)s' was deleted, and the panel's key may still be on "
            "its server: the log of its deletion names the authorized_keys it "
            "may be in. As root on that server, remove the panel's key from "
            "them.",
            host=name,
        )

    def _no_proxy_message(self, host, key, twins):
        """Return the alert's text for a failed teardown of a host with no proxy.

        For ``raise_alert`` to write, and the job's log in its language.

        :param host: the ``cloud.host`` archived all the same
        :param key: the panel's public key line for *host*, or empty when
            it signs in with no key it can read
        :param twins: the other servers that sign in to the same machine
            with that key (``_keys_to_remove`` leaves the key on it)
        :return: what the panel may have left on the server, and what to do
        :rtype: str
        """
        if twins:
            return _lt(
                "Host '%(host)s' had no proxy deployed: its record is "
                "archived all the same. What the panel left on the server "
                "may still be there: as root on it, remove "
                "/etc/sudoers.d/incubacloud-system. The panel's key "
                "(%(fingerprint)s) was kept on purpose: %(twins)s still "
                "signs in to the same machine with it, so leave it.",
                host=host.name, fingerprint=self._fingerprint(key),
                twins=", ".join(f"'{twin.name}'" for twin in twins),
            )
        if key:
            return _lt(
                "Host '%(host)s' had no proxy deployed: its record is "
                "archived all the same. What the panel left on the server "
                "may still be there: as root on it, remove the panel's key "
                "(%(fingerprint)s) from the authorized_keys of root and of "
                "the user the panel connected as, and "
                "/etc/sudoers.d/incubacloud-system.",
                host=host.name, fingerprint=self._fingerprint(key),
            )
        return _lt(
            "Host '%(host)s' had no proxy deployed: its record is archived "
            "all the same. What the panel left on the server may still be "
            "there: as root on it, remove the panel's key from the "
            "authorized_keys of root and of the user the panel connected "
            "as, and /etc/sudoers.d/incubacloud-system.",
            host=host.name,
        )

    async def on_failure(self, results, errors):
        """Say what failed; archive a host that never had a proxy all the same.

        A host with its proxy deployed stays, so the teardown can run
        again. One without it reaches the teardown only because the panel
        had reached its server (``cloud.host._teardown_reaches_server``):
        before that it was archived with no teardown at all, and a server
        that is gone, or no longer lets the panel in, must not keep it from
        being deleted. Its record is archived, and the log and an alert on
        it say what may be left on the server.

        :param dict results: the playbook's result
        :param list errors: what failed
        """
        for err in errors:
            self._sys(f"✗ {err}")
        host = self._host()
        if host and not host.traefik_deployed:
            key = host._ssh_public_key()
            body = (key or "").split()[1:2]
            twins = host._key_rotation_twins(body[0]) if body else host.browse()
            message = self._no_proxy_message(host, key, twins)
            note = self._rotation_keys_note(host)
            if note:
                message = alert_text("%s %s", message, note)
            self._sys(f"⚠ {self.env._(message)}")
            host._forget_key_rotation()
            host.sudo().write({'active': False})
            self._alert_key_left(host, message)

    async def on_cancelled_running(self, results, exc):
        """A teardown a person stopped leaves the host as it is.

        ``on_failure`` would archive a host with no proxy deployed; a stop
        is not the deletion going ahead.

        :param results: what the steps answered, or None
        :param JobCancelled exc: the stop
        """
        self._sys(f"✗ {CANCELLED_WHILE_RUNNING} The host is kept.")
