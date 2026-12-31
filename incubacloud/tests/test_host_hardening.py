"""Tests for the repatriated host-hardening executor (paso 5).

Cover the wiring that moved to core: the port/user/allowlist resolution,
the extra-vars handed to the playbook, the fact-based ``parse_results``
gate that refuses to disable root unless the new SSH port came up, and
the registry replacement + layer-1/layer-2 split (core carries no edge
firewall; a layer's subclass overrides the hook).

SSH-dependent finalize (``_finalize_disable_root``) is proven live on a
real VPS, not here — it opens a real asyncssh connection.
"""
import asyncio
import contextlib
import importlib.util
import os
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import asyncssh
import yaml

from lxml import etree

from odoo.modules.module import get_module_path
from odoo.tests.common import BaseCase, TransactionCase

from odoo.addons.incubacloud.models.host_hardening_executor import (
    _SSHD_APPLY_COMMAND,
    DEFAULT_HARDENED_USER,
    HostHardeningExecutor,
    _FINALIZE_CONNECT_ATTEMPTS,
    _FINALIZE_CONNECT_DELAYS,
    _FINALIZE_CONNECT_TIMEOUT,
    _build_ssh_allowlist,
    _pick_new_ssh_port,
    _SSH_PORT_MAX,
    _SSH_PORT_MIN,
)
from odoo.addons.incubacloud.models import ansible_executor as ansible_executor_module
from odoo.addons.incubacloud.models.registry import executor_registry

from .test_executor_durable_writes import JobEndAssertions, make_probe_job


class TestHardeningHelpers(TransactionCase):
    """Pure port/allowlist helpers."""

    def test_pick_new_ssh_port_rotates_default(self):
        """Port 22 rotates into the private range."""
        for _ in range(20):
            port = _pick_new_ssh_port(22)
            self.assertTrue(_SSH_PORT_MIN <= port <= _SSH_PORT_MAX)

    def test_pick_new_ssh_port_keeps_non_default(self):
        """An already-rotated port is kept as-is."""
        self.assertEqual(_pick_new_ssh_port(22345), 22345)

    def test_pick_new_ssh_port_takes_the_one_a_run_was_moving_to(self):
        """From 22, the port an earlier run was moving sshd to is drawn again."""
        self.assertEqual(_pick_new_ssh_port(22, 23497), 23497)
        self.assertEqual(_pick_new_ssh_port(22345, 23497), 22345)
        port = _pick_new_ssh_port(22, 22)
        self.assertTrue(_SSH_PORT_MIN <= port <= _SSH_PORT_MAX)

    def test_build_allowlist_primary_plus_extras_dedup(self):
        """Primary IP + extras, de-duplicated, comma-joined."""
        out = _build_ssh_allowlist("1.2.3.4", "5.6.7.8, 1.2.3.4 , 9.9.9.9")
        self.assertEqual(out, "1.2.3.4, 5.6.7.8, 9.9.9.9")

    def test_build_allowlist_empty_is_permissive(self):
        """Nothing known degrades to 0.0.0.0/0 (never lock everyone out)."""
        self.assertEqual(_build_ssh_allowlist("", ""), "0.0.0.0/0")


class TestHardeningPreflight(TransactionCase):
    """The playbook must refuse an unsupported host before touching it.

    The pre-Ansible executor ran this gate as its first command with
    ``stop_on_failure``; it was lost once and must not be lost again, so
    these assertions pin the shape of the preflight rather than its prose.
    """

    def _playbook(self):
        """Return the parsed hardening playbook (single play)."""
        import os

        import yaml

        from odoo.modules.module import get_module_path

        path = os.path.join(
            get_module_path("incubacloud"),
            "ansible", "playbooks", "host_hardening.yml",
        )
        with open(path, encoding="utf-8") as fh:
            play = yaml.safe_load(fh)[0]
        # The tasks of a block and of its rescue, in place of the block,
        # so a task is found by its name wherever it sits; the block
        # itself is kept in ``_blocks``.
        play["_blocks"] = [t for t in play.get("tasks") or [] if "block" in t]
        play["tasks"] = [
            inner
            for task in play.get("tasks") or []
            for inner in (
                task["block"] + (task.get("rescue") or [])
                if "block" in task else [task]
            )
        ]
        return play

    def test_preflight_runs_before_any_privileged_task(self):
        """Facts are gathered unprivileged and the gate lives in pre_tasks."""
        play = self._playbook()
        self.assertIs(play.get("gather_facts"), False)
        pre = play.get("pre_tasks") or []
        self.assertTrue(pre, "the playbook must keep a preflight block")
        # Everything in the gate runs unprivileged, so a missing NOPASSWD
        # sudo surfaces as our message and not an escalation error.
        for task in pre:
            self.assertIs(
                task.get("become"), False,
                "preflight task %r must run with become: false"
                % task.get("name"),
            )

    def test_preflight_gates_the_os(self):
        """An OS assert names both supported families."""
        play = self._playbook()
        asserts = [
            t for t in (play.get("pre_tasks") or [])
            if "ansible.builtin.assert" in t
        ]
        blob = str(asserts)
        self.assertIn("ansible_facts['distribution']", blob)
        self.assertIn("Ubuntu", blob)
        self.assertIn("Debian", blob)
        self.assertEqual(
            play["vars"]["supported_ubuntu"], ["22.04", "24.04", "26.04"],
        )
        self.assertEqual(play["vars"]["debian_min_major"], 12)

    def test_root_s_keys_are_added_to_the_operator_s_never_copied_over(self):
        """A reused user (an image's ``admin``) kept its own line for the
        panel's key: a plain copy of root's file put root's line for the
        same key over it, whose forced command only says to log in as that
        user, and the panel could log in neither as it nor as root
        (16-nov-2026). The script, tested in copy_root_keys.bats, adds what
        is missing and leaves those lines out."""
        tasks = self._playbook()["tasks"]
        names = [task.get("name") for task in tasks]
        for task in tasks:
            copy = task.get("ansible.builtin.copy") or {}
            self.assertNotEqual(
                copy.get("dest"), "/home/{{ hardened_user }}/.ssh/authorized_keys",
            )
        add = tasks[names.index("Add root's keys to the operator user")]
        shell = add["ansible.builtin.shell"]
        self.assertIn("copy_root_keys.sh", shell["cmd"])
        self.assertEqual(shell["executable"], "/bin/bash")
        self.assertEqual(add["environment"], {
            "IC_OPERATOR_USER": "{{ hardened_user }}",
            "IC_OPERATOR_KEYS": "/home/{{ hardened_user }}/.ssh/authorized_keys",
        })
        self.assertIn("Added", add["changed_when"])
        said = tasks[names.index("Say what was done with root's keys")]
        self.assertIn("ic_operator_keys.stdout_lines", said["ansible.builtin.debug"]["msg"])
        # After the user and its ~/.ssh, before its sudo grant, and before
        # anything moves sshd.
        self.assertLess(
            names.index("Ensure the operator user's ~/.ssh exists"),
            names.index(add["name"]),
        )
        self.assertLess(
            names.index(add["name"]),
            names.index("Grant passwordless sudo to the operator user"),
        )
        script = Path(
            get_module_path("incubacloud"),
            "ansible/playbooks/files/copy_root_keys.sh",
        ).read_text(encoding="utf-8")
        self.assertIn("IC_ROOT_KEYS:-/root/.ssh/authorized_keys", script)

    def test_apt_is_bounded_in_time_and_retried(self):
        """A stalled download times out and is retried, rather than waited
        on: a new host's cache update hung 17 minutes on a connection the
        mirror had closed (2026-10-09)."""
        tasks = self._playbook()["tasks"]
        names = [task.get("name") for task in tasks]
        config = tasks[names.index("Bound apt's downloads in time, and retry them")]
        update = tasks[names.index("Update the apt cache")]
        self.assertLess(names.index(config["name"]), names.index(update["name"]))
        content = config["ansible.builtin.copy"]["content"]
        self.assertIn('Acquire::Retries "3";', content)
        self.assertIn('Acquire::https::Timeout "30";', content)
        # Each attempt has its own limit, under the task's.
        self.assertTrue(
            update["ansible.builtin.command"].startswith("timeout 180 apt-get"),
        )
        self.assertEqual(update["retries"], 3)
        self.assertEqual(update["until"], "ic_apt_cache is succeeded")
        self.assertGreater(update["timeout"], 4 * (180 + update["delay"]))
        # Nothing may come before the first of them but a check that
        # changes nothing.
        before = tasks[:names.index(config["name"])]
        self.assertEqual(
            [task["name"] for task in before
             if not task["name"].startswith("Preflight:")], [],
        )

    def test_apt_waits_for_the_first_boot(self):
        """cloud-init holds apt's lock on a server just bought: the update
        waited on it until it ran out of time (QA, 2026-10-20)."""
        tasks = self._playbook()["tasks"]
        names = [task.get("name") for task in tasks]
        wait = names.index("Wait for the server's first boot (cloud-init) to finish")
        self.assertLess(wait, names.index("Update the apt cache"))
        script = tasks[wait]["ansible.builtin.shell"]
        # Nothing to wait for without cloud-init; its own errors are its own.
        self.assertIn("command -v cloud-init >/dev/null || exit 0", script)
        self.assertIn("cloud-init status --wait", script)
        self.assertIn("|| true", script)

    def test_the_packages_wait_for_an_unattended_upgrade(self):
        """unattended-upgrades holds dpkg's lock for minutes while it
        installs the day's patches, past apt's 60 s (QA, 28-nov-2026)."""
        tasks = self._playbook()["tasks"]
        install = next(
            task for task in tasks
            if task.get("name") == "Install the hardening packages"
        )
        self.assertEqual(install["ansible.builtin.apt"]["lock_timeout"], 600)

    def test_the_rotated_port_survives_a_reboot(self):
        """The socket's listen port must be pinned by our own drop-in.

        Ubuntu 22.10+ runs sshd socket-activated: systemd owns the port and
        sshd_config's ``Port`` is ignored. Merely disabling ssh.socket is
        not durable — an openssh upgrade or ``systemctl preset`` re-enables
        it and the next reboot returns sshd to 22, which the nftables
        allowlist drops (reproduced live). Pinning ListenStream in a
        drop-in we own is what makes the rotated port survive, so this
        pins the mechanism, not the wording.
        """
        play = self._playbook()
        tasks = play.get("tasks") or []
        overrides = [
            t for t in tasks
            if "ssh.socket.d" in str(t.get("ansible.builtin.copy", {}).get("dest", ""))
        ]
        self.assertEqual(
            len(overrides), 1,
            "hardening must ship exactly one ssh.socket port drop-in",
        )
        content = overrides[0]["ansible.builtin.copy"]["content"]
        # The empty assignment must come first: without it systemd ADDS our
        # port and keeps listening on 22 as well.
        self.assertIn("ListenStream=\n", content)
        self.assertIn("ListenStream={{ ssh_port }}", content)
        self.assertLess(
            content.index("ListenStream=\n"),
            content.index("ListenStream={{ ssh_port }}"),
            "the reset must precede the port or 22 stays open",
        )
        # One socket for both families: Ubuntu 24.04's unit says
        # ``BindIPv6Only=ipv6-only``, under which a bare port is IPv6 alone.
        self.assertIn("BindIPv6Only=both", content)
        # Read after the file 24.04's sshd-socket-generator writes, whose
        # two sockets would otherwise take the same port as ours.
        dest = overrides[0]["ansible.builtin.copy"]["dest"]
        self.assertGreater(dest.rsplit("/", 1)[1], "addresses.conf")
        removed = [
            t["ansible.builtin.file"] for t in tasks
            if t.get("ansible.builtin.file", {}).get("path")
            == "/etc/systemd/system/ssh.socket.d/10-incubacloud-port.conf"
        ]
        self.assertEqual(removed, [{
            "path": "/etc/systemd/system/ssh.socket.d/10-incubacloud-port.conf",
            "state": "absent",
        }])
        # And the socket stays enabled — disabling it is the fragile path.
        sockets = [
            t for t in tasks
            if t.get("ansible.builtin.systemd_service", {}).get("name")
            == "ssh.socket"
        ]
        self.assertTrue(sockets)
        for task in sockets:
            self.assertIsNot(
                task["ansible.builtin.systemd_service"].get("enabled"), False,
                "ssh.socket must not be disabled: that is the path that "
                "silently reverts to port 22 on the next reboot",
            )

    def test_sshd_moves_inside_a_block_that_puts_it_back(self):
        """A run that stops while moving sshd must not leave a host no one
        can reach (12-nov-2026: an Ubuntu 24.04 server came up with sshd on
        IPv6 only and had to be rebuilt). Everything from keeping the
        current files to proving the new port sits in one block; its rescue
        restores, waits for the port sshd had, says so to the panel, and
        fails the play."""
        play = self._playbook()
        blocks = [
            b for b in play["_blocks"]
            if any(t.get("name") == "Wait for sshd to listen on the new port"
                   for t in b["block"])
        ]
        self.assertEqual(len(blocks), 1)
        block = [t["name"] for t in blocks[0]["block"]]
        self.assertEqual(block[0], "Keep the SSH configuration as it is")
        for name in (
            "Write the sshd hardening drop-in",
            "Pin the ssh socket to the rotated port",
            "Enable and (re)start the ssh socket on the rotated port",
            "Enable and (re)start ssh.service when sshd is not socket-activated",
        ):
            self.assertIn(name, block)
        self.assertEqual(block[-1], "Drop the kept copy of the SSH configuration")
        self.assertLess(
            block.index("Wait for sshd to listen on the new port"), len(block) - 1,
        )
        keep = blocks[0]["block"][0]["ansible.builtin.shell"]
        for kept in (
            "00-incubacloud-hardening.conf", "99-incubacloud-hardening.conf",
            "/etc/systemd/system/ssh.socket.d", "is-enabled", "is-active",
        ):
            self.assertIn(kept, keep)

        rescue = blocks[0]["rescue"]
        names = [t["name"] for t in rescue]
        restore = rescue[names.index("Put the SSH configuration back as it was")]
        # The same script the timer runs, tested in ssh_put_back.bats.
        self.assertEqual(
            restore["ansible.builtin.command"]["argv"],
            ["/bin/sh", "{{ ssh_keep_dir }}/ssh_put_back.sh", "{{ ssh_keep_dir }}"],
        )
        # The restore's own failure must not skip the wait and the message.
        self.assertIs(restore["failed_when"], False)
        wait = rescue[names.index("Wait for sshd on the port it had before")]
        self.assertEqual(
            wait["ansible.builtin.wait_for"]["port"], "{{ ic_ssh_port_before }}",
        )
        self.assertEqual(wait["ansible.builtin.wait_for"]["search_regex"], "SSH-2.0-")
        stats = next(t for t in rescue if "ansible.builtin.set_stats" in t)
        self.assertIs(stats["ansible.builtin.set_stats"]["data"]["ic_ssh_rolled_back"], True)
        self.assertIn("ansible.builtin.fail", rescue[-1])
        self.assertIn("ansible_failed_task.name", rescue[-1]["ansible.builtin.fail"]["msg"])

    def _ssh_block(self):
        """Return the block that moves sshd, with its rescue."""
        return next(
            b for b in self._playbook()["_blocks"]
            if any(t.get("name") == "Wait for sshd to listen on the new port"
                   for t in b["block"])
        )

    def test_no_login_starts_sshd_before_the_socket_restarts(self):
        """On a host already on its socket, a login the socket takes
        starts ssh.service, and systemd then refuses to start the socket:
        a re-run of the hardening of a Debian 13 server failed so (QA of
        30-nov-2026). The socket stops first, then the service, and only
        then does the socket start on the rotated port."""
        block = self._ssh_block()["block"]
        names = [t["name"] for t in block]
        socket_stop = block[names.index(
            "Stop the ssh socket so that no login starts sshd meanwhile")]
        service_stop = block[names.index(
            "Stop the standalone sshd before the socket takes the port")]
        restart = block[names.index(
            "Enable and (re)start the ssh socket on the rotated port")]
        self.assertEqual(
            socket_stop["ansible.builtin.systemd_service"],
            {"name": "ssh.socket", "state": "stopped"},
        )
        self.assertEqual(
            service_stop["ansible.builtin.systemd_service"],
            {"name": "ssh.service", "state": "stopped"},
        )
        self.assertEqual(restart["ansible.builtin.systemd_service"]["name"], "ssh.socket")
        self.assertLess(names.index(socket_stop["name"]), names.index(service_stop["name"]))
        self.assertLess(names.index(service_stop["name"]), names.index(restart["name"]))
        # Only where the distro ships the socket, as the restart.
        self.assertEqual(socket_stop["when"], restart["when"])

    def test_the_rescue_waits_on_the_port_sshd_had(self):
        """A host of the customer's may be reached through a port forward:
        the rescue waits on the port ``sshd -T`` gave when the
        configuration was kept, and on the play's own only without it."""
        block = self._ssh_block()
        keep = block["block"][0]
        self.assertIn("sshd -T", keep["ansible.builtin.shell"])
        self.assertEqual(keep["register"], "ic_ssh_kept")
        before = next(
            t for t in block["rescue"]
            if t["name"] == "Take the port sshd had before"
        )["ansible.builtin.set_fact"]["ic_ssh_port_before"]
        self.assertIn("ic_ssh_kept.stdout", before)
        self.assertIn("ansible_port | default(22)", before)

    def test_a_timer_puts_ssh_back_if_the_play_is_cut_off(self):
        """Ansible runs no rescue for a host it no longer reaches. Once the
        configuration is kept, a timer on the host runs the rescue's script
        three minutes later; the play stops it once sshd answers on the new
        port, and goes no further if it already ran."""
        block = self._ssh_block()
        names = [t["name"] for t in block["block"]]
        self.assertEqual(names[1], "Copy the script that puts SSH back")
        self.assertEqual(block["block"][1]["ansible.builtin.copy"]["src"], "ssh_put_back.sh")
        arm = block["block"][2]
        self.assertEqual(
            arm["name"], "Arm the timer that puts SSH back if the play is cut off",
        )
        for needle in (
            "systemd-run", "--on-active=180", "--collect",
            "{{ ssh_keep_dir }}/ssh_put_back.sh {{ ssh_keep_dir }}",
        ):
            self.assertIn(needle, arm["ansible.builtin.shell"])
        disarm = "Disarm the timer once sshd answers on the new port"
        self.assertEqual(
            names.index(disarm),
            names.index("Wait for sshd to listen on the new port") + 1,
        )
        self.assertEqual(names[-1], "Drop the kept copy of the SSH configuration")
        check = block["block"][names.index(disarm)]["ansible.builtin.shell"]
        self.assertIn("put-back-ran", check)
        self.assertIn("exit 1", check)
        self.assertEqual(
            block["rescue"][0]["name"], "Disarm the timer before putting SSH back",
        )
        script = os.path.join(
            get_module_path("incubacloud"),
            "ansible", "playbooks", "files", "ssh_put_back.sh",
        )
        with open(script, encoding="utf-8") as fh:
            self.assertIn('"$keep/put-back-ran"', fh.read())

    def test_the_panel_learns_where_sshd_moved(self):
        """Right after the block, before the firewall: a later step that
        fails leaves sshd on the new port alone, and the panel must know."""
        import yaml

        path = os.path.join(
            get_module_path("incubacloud"),
            "ansible", "playbooks", "host_hardening.yml",
        )
        with open(path, encoding="utf-8") as fh:
            tasks = yaml.safe_load(fh)[0]["tasks"]
        at = next(i for i, t in enumerate(tasks) if "block" in t and any(
            b.get("name") == "Wait for sshd to listen on the new port"
            for b in t["block"]
        ))
        stats = tasks[at + 1]["ansible.builtin.set_stats"]
        self.assertEqual(stats["data"], {"ic_ssh_moved_port": "{{ ssh_port }}"})
        self.assertIs(stats["aggregate"], False)

    def test_no_connection_is_tried_again_on_the_port_sshd_left(self):
        """The inventory's connection attempts (QA, 4-dec-2026) cover the
        preflight's first connection. Once sshd moved, a new one would go
        to the old port, which no longer answers: it fails at once, as
        before, instead of retrying there."""
        import yaml

        path = os.path.join(
            get_module_path("incubacloud"),
            "ansible", "playbooks", "host_hardening.yml",
        )
        with open(path, encoding="utf-8") as fh:
            tasks = yaml.safe_load(fh)[0]["tasks"]
        at = next(i for i, t in enumerate(tasks) if "block" in t and any(
            b.get("name") == "Wait for sshd to listen on the new port"
            for b in t["block"]
        ))
        self.assertEqual(
            tasks[at + 2]["ansible.builtin.set_fact"],
            {"ansible_ssh_extra_args": ""},
        )
        for task in tasks[:at] + (self._playbook().get("pre_tasks") or []):
            self.assertNotIn(
                "ansible_ssh_extra_args", str(task),
                "the retries must stay on until sshd moves: %r"
                % task.get("name"),
            )

    def test_the_new_port_must_answer_as_sshd(self):
        """An open port is not enough: under socket activation systemd
        accepts the connection whether or not sshd starts. The wait reads
        sshd's greeting, on IPv4, where the panel comes from."""
        tasks = self._playbook()["tasks"]
        wait = next(
            t for t in tasks
            if t.get("name") == "Wait for sshd to listen on the new port"
        )["ansible.builtin.wait_for"]
        self.assertEqual(wait["host"], "127.0.0.1")
        self.assertEqual(wait["port"], "{{ ssh_port }}")
        self.assertEqual(wait["search_regex"], "SSH-2.0-")

    def test_fail2ban_never_bans_the_panel(self):
        """The sshd jail must exempt the addresses the firewall allows.

        Without ``ignoreip``, three failed authentications from the panel
        — one agent offering too many keys reaches that on its own — ban
        it for the full ``bantime``. The panel is the only thing that
        manages the host, so every job against it fails until the ban
        lapses; a production host was unmanageable for exactly one hour on
        2026-08-13 this way. Exempting them costs nothing: they are
        already the only addresses nftables lets near the port.
        """
        play = self._playbook()
        jails = {
            str(t["ansible.builtin.copy"]["dest"]): t["ansible.builtin.copy"]["content"]
            for t in (play.get("tasks") or [])
            if "fail2ban/jail.d" in str(
                t.get("ansible.builtin.copy", {}).get("dest", "")
            )
        }
        # The sshd jail, and since 1.0.183 the web-login one: a ban on
        # 80/443 of the panel's address would cut its health checks and
        # every instance it serves from there.
        self.assertEqual(set(jails), {
            "/etc/fail2ban/jail.d/sshd-incubacloud.local",
            "/etc/fail2ban/jail.d/incubacloud-weblogin.local",
        })
        for dest, content in jails.items():
            self.assertIn("ignoreip", content, dest)
            self.assertIn(
                "ic_fail2ban_ignoreip", content,
                "every jail must exempt the operators the firewall trusts — "
                "including the control IP the play itself came from",
            )

    def test_fail2ban_never_exempts_the_whole_internet(self):
        """The exemption list must not inherit the firewall's catch-all.

        ``_build_ssh_allowlist`` degrades to ``0.0.0.0/0`` when no
        operator IP is known — deliberately, since locking every operator
        out is worse than a reachable port. Both production hosts sit in
        exactly that state. Copying it into ``ignoreip`` would exempt
        every source on the internet and disable the jail, and the file
        would still read like a hardened config: the failure is
        completely invisible. The list is therefore built separately,
        dropping catch-alls and keeping named addresses.
        """
        play = self._playbook()
        facts = [
            t for t in (play.get("tasks") or [])
            if "ic_fail2ban_ignoreip" in str(
                t.get("ansible.builtin.set_fact", {})
            )
        ]
        self.assertEqual(
            len(facts), 1,
            "the exemption list must be built once, in its own fact",
        )
        expr = facts[0]["ansible.builtin.set_fact"]["ic_fail2ban_ignoreip"]
        for catch_all in ("0.0.0.0/0", "::/0"):
            self.assertIn(
                f"reject('equalto', '{catch_all}')", expr,
                f"{catch_all} must be filtered out of ignoreip, or "
                f"fail2ban silently stops banning anyone",
            )
        # Whitespace-separated: fail2ban does not split ignoreip on
        # commas, and the allowlist arrives comma-joined for nftables.
        self.assertIn("join(' ')", expr)

    def _copy_content(self, dest):
        """Return the ``copy`` content the playbook writes to *dest*.

        :param str dest: the file's path on the host
        :return: the content, unrendered
        :rtype: str
        """
        for task in self._playbook().get("tasks") or []:
            copy = task.get("ansible.builtin.copy") or {}
            if copy.get("dest") == dest:
                return copy["content"]
        raise AssertionError(f"no task writes {dest}")

    def test_sshd_jail_counts_failures_against_real_accounts(self):
        """The sshd jail is aggressive and reads OpenSSH 10's process.

        In Debian's ``normal`` mode a failed key login to root logs only
        ``Connection closed by authenticating user root ... [preauth]``,
        which counts for nothing: on Debian 13 three such attempts gave no
        ``Found``, so only made-up user names were banned. OpenSSH 10
        logs authentication as ``sshd-session``, which Debian 13's default
        ``journalmatch`` (``_COMM=sshd``) does not name.
        """
        jail = self._copy_content("/etc/fail2ban/jail.d/sshd-incubacloud.local")
        self.assertRegex(jail, r"(?m)^mode\s*=\s*aggressive\s*$")
        self.assertRegex(
            jail,
            r"(?m)^journalmatch\s*=\s*_SYSTEMD_UNIT=ssh\.service \+ "
            r"_COMM=sshd \+ _COMM=sshd-session\s*$",
        )
        # In the jail, a failregex replaces the filter's whole list and
        # the jail would count only what it names.
        self.assertNotRegex(jail, r"(?m)^\s*(failregex|ignoreregex)\s*=")

    def test_sshd_filter_counts_one_per_attempt(self):
        """The filter additions count each attempt once, on real lines.

        Lines as OpenSSH 10.0 writes them on Debian 13. A made-up user, or
        one AllowUsers leaves out, logs an opening line and then the
        ``[preauth]`` close that aggressive mode counts: the opening line
        is ignored so the attempt counts once. The listener's login-grace
        timeout has a form the stock filter cannot read.
        """
        content = self._copy_content("/etc/fail2ban/filter.d/sshd.local")
        failregex = re.search(
            r"(?ms)^failregex = (.*?)^ignoreregex = ", content,
        )[1].split("\n")
        failregex = [line.strip() for line in failregex if line.strip()]
        # Ours first (the first rule that matches is the one used), then
        # every stock rule.
        self.assertEqual(len(failregex), 2)
        self.assertEqual(failregex[1], "%(known/failregex)s")
        match = re.search(
            failregex[0].replace("<HOST>", r"(?P<host>[0-9A-Fa-f.:]+)"),
            "Timeout before authentication for connection from 192.0.2.14 "
            "to 192.0.2.2, pid = 279",
        )
        self.assertEqual(match["host"], "192.0.2.14")

        ignore = re.search(r"(?ms)^ignoreregex = (.*)", content)[1]
        ignore = [
            re.compile(line.strip()) for line in ignore.split("\n")
            if line.strip()
        ]
        ignored = [
            "Invalid user invitado from 198.51.100.7 port 53002",
            "User probador from 192.0.2.14 not allowed because not "
            "listed in AllowUsers",
        ]
        counted = [
            "Connection closed by invalid user invitado 198.51.100.7 port "
            "53002 [preauth]",
            "Connection closed by authenticating user root 198.51.100.7 port "
            "53008 [preauth]",
            "Failed password for invalid user invitado from 192.0.2.14 "
            "port 32834 ssh2",
            "maximum authentication attempts exceeded for root from "
            "192.0.2.14 port 53364 ssh2 [preauth]",
        ]
        for line in ignored:
            self.assertTrue(any(r.search(line) for r in ignore), line)
        for line in counted:
            self.assertFalse(any(r.search(line) for r in ignore), line)

    def test_the_ruleset_replaces_only_our_own_table(self):
        """``flush ruleset`` would take Docker's packet rules with it.

        Docker programs its filter/nat chains through iptables-nft, so a
        host-wide flush deletes them. The daemon never notices and never
        re-adds them: every published port loses its DNAT, containers
        keep answering on localhost, and the outside world gets nothing.
        That is how re-running hardening on a live host took the whole
        fleet down on 2026-08-14 — it had only ever run before Docker
        existed, so the flush had never had anything to destroy.
        """
        content = self._ruleset_task()["ansible.builtin.copy"]["content"]
        # Directives only: the comment above the ruleset names the thing
        # it is warning against, and prose must not fail the assertion.
        directives = [
            line.strip() for line in content.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertNotIn(
            "flush ruleset", directives,
            "a host-wide flush deletes Docker's chains along with ours",
        )
        # Declare-then-delete: the bare declaration creates the table when
        # it is missing, so the delete cannot fail on a first run.
        self.assertIn("table inet filter\ndelete table inet filter", content)

    def test_the_operator_cannot_fence_themselves_off(self):
        """The firewall rule must allow the address the play came from.

        nftables is applied BEFORE the new-port login is proven, so a
        stale ``allowed_ssh_ips`` (a rotated residential IP, a changed NAT
        egress) locks everyone out even though sshd still permits root —
        "root preserved" is worthless when the packet is dropped.
        Reproduced live. The rule therefore keys on the effective
        allowlist, which folds in ``SSH_CONNECTION``'s client address.
        """
        tasks = self._playbook().get("tasks") or []
        blob = str(tasks)
        self.assertIn("SSH_CONNECTION", blob)
        # The nftables rule must use the effective list, never the raw
        # configured one.
        content = self._ruleset_task()["ansible.builtin.copy"]["content"]
        self.assertIn("ic_effective_allowlist", content)
        self.assertNotIn("{{ ssh_allowlist }}", content)

    # ── the sshd drop-in has to win, and the play has to prove it ──────
    _SSHD_LEGACY = "/etc/ssh/sshd_config.d/99-incubacloud-hardening.conf"

    def _sshd_dropin_task(self):
        """Return the task that writes the sshd hardening drop-in."""
        tasks = self._playbook().get("tasks") or []
        return tasks[self._task_index(tasks, "Write the sshd hardening drop-in")]

    def test_the_sshd_dropin_is_read_before_cloud_init(self):
        """sshd keeps the FIRST value per keyword and reads drop-ins in
        name order; Hetzner's ``50-cloud-init.conf`` says
        ``PasswordAuthentication yes``. Under the old ``99-`` name the
        host kept taking passwords (measured on 2026-09-30)."""
        dest = self._sshd_dropin_task()["ansible.builtin.copy"]["dest"]
        self.assertTrue(dest.startswith("/etc/ssh/sshd_config.d/"), dest)
        self.assertLess(dest.rsplit("/", 1)[1], "50-cloud-init.conf")

    def test_the_executor_edits_the_file_the_playbook_writes(self):
        """The final root-disable step seds the drop-in by path; a rename
        on one side only would make it edit a file that does not exist."""
        from odoo.addons.incubacloud.models import host_hardening_executor
        self.assertEqual(
            host_hardening_executor._SSHD_DROPIN,
            self._sshd_dropin_task()["ansible.builtin.copy"]["dest"],
        )

    def test_the_old_dropin_is_removed(self):
        """A host hardened under the old name keeps no second copy."""
        tasks = self._playbook().get("tasks") or []
        removals = [
            t for t in tasks
            if t.get("ansible.builtin.file", {}).get("path")
            == self._SSHD_LEGACY
        ]
        self.assertEqual(len(removals), 1)
        self.assertEqual(removals[0]["ansible.builtin.file"]["state"], "absent")

    def test_the_effective_sshd_settings_are_checked_before_restart(self):
        """``sshd -t`` proves the files parse, not that ours win. The play
        reads ``sshd -T`` and asserts the three values that matter before
        sshd is moved to the new port, so a host where another file
        outranks ours keeps its current sshd."""
        tasks = self._playbook().get("tasks") or []
        read = tasks[self._task_index(
            tasks, "Read the settings sshd will actually use",
        )]
        self.assertEqual(read["ansible.builtin.command"], "sshd -T")
        self.assertIs(read.get("changed_when"), False)
        check = tasks[self._task_index(
            tasks, "Refuse to go on if another sshd file outranks ours",
        )]
        that = " ".join(check["ansible.builtin.assert"]["that"])
        for needle in (
            "'passwordauthentication no'",
            # OpenSSH up to 10.0 prints it so, 10.2 (Ubuntu 26.04) as written.
            "'permitrootlogin without-password'",
            "'permitrootlogin prohibit-password'",
            "'port ' ~ ssh_port",
        ):
            self.assertIn(needle, that)
        order = [
            self._task_index(tasks, name) for name in (
                "Write the sshd hardening drop-in",
                "Validate the sshd configuration",
                "Read the settings sshd will actually use",
                "Refuse to go on if another sshd file outranks ours",
                "Wait for sshd to listen on the new port",
            )
        ]
        self.assertEqual(order, sorted(order))

    def test_preflight_gates_sudo(self):
        """A non-root connection is probed for passwordless sudo."""
        pre = self._playbook().get("pre_tasks") or []
        probes = [
            t for t in pre
            if t.get("ansible.builtin.command") == "sudo -n true"
        ]
        self.assertEqual(len(probes), 1, "expected exactly one sudo probe")
        self.assertIn("ansible_user", str(probes[0].get("when")))
        gates = [
            t for t in pre
            if "ic_sudo_probe" in str(t.get("ansible.builtin.assert", ""))
        ]
        self.assertTrue(gates, "the sudo probe result must be asserted on")

    # ── Phase 4b: the per-source connection-rate cap (P2, SEC-008) ──────
    _RULESET_LIVE = "/etc/nftables.conf"
    _RULESET_STAGING = "/etc/nftables.conf.new"

    def _ruleset_task(self):
        """Return the one task that renders the ruleset, to its staging file."""
        rules = [
            t for t in (self._playbook().get("tasks") or [])
            if "content" in t.get("ansible.builtin.copy", {})
            and str(t["ansible.builtin.copy"].get("dest", "")).startswith(
                self._RULESET_LIVE,
            )
        ]
        self.assertEqual(len(rules), 1)
        return rules[0]

    def _ruleset_content(self):
        """Return the raw ruleset template the playbook writes."""
        return self._ruleset_task()["ansible.builtin.copy"]["content"]

    def _task_index(self, tasks, name):
        """Return the position of the task called *name*, which must exist."""
        names = [t.get("name") for t in tasks]
        self.assertIn(name, names)
        return names.index(name)

    def test_the_ruleset_is_parsed_on_the_host_before_it_goes_live(self):
        """Render to a staging file, ``nft -c`` it there, then install.

        The kernel loads a ruleset atomically, so a bad one never half
        applies -- but the file it was read from is what the nftables
        service loads at boot, and a bad file left there is a host that
        comes back with no firewall. 2026-09-29: a rule the fleet's nft
        could not type overwrote the live file and failed.
        """
        tasks = self._playbook().get("tasks") or []
        write = self._ruleset_task()
        self.assertEqual(
            write["ansible.builtin.copy"]["dest"], self._RULESET_STAGING,
        )
        check = tasks[self._task_index(
            tasks, "Check the ruleset loads on this host's nftables",
        )]
        self.assertEqual(
            check["ansible.builtin.command"],
            f"nft -c -f {self._RULESET_STAGING}",
        )
        self.assertIs(check.get("changed_when"), False)
        install = tasks[self._task_index(tasks, "Install the checked ruleset")]
        self.assertEqual(
            install["ansible.builtin.copy"]["src"], self._RULESET_STAGING,
        )
        self.assertEqual(
            install["ansible.builtin.copy"]["dest"], self._RULESET_LIVE,
        )
        self.assertIs(install["ansible.builtin.copy"]["remote_src"], True)
        apply = tasks[self._task_index(tasks, "Apply the nftables ruleset")]
        self.assertEqual(
            apply["ansible.builtin.command"], f"nft -f {self._RULESET_LIVE}",
        )
        order = [tasks.index(t) for t in (write, check, install, apply)]
        self.assertEqual(order, sorted(order))

    def test_nothing_else_writes_the_live_ruleset(self):
        """Only the copy of the checked staging file may land there."""
        tasks = self._playbook().get("tasks") or []
        writers = [
            t["name"] for t in tasks
            if self._RULESET_LIVE in (
                str(t.get("ansible.builtin.copy", {}).get("dest", "")),
                str(t.get("ansible.builtin.template", {}).get("dest", "")),
            )
        ]
        self.assertEqual(writers, ["Install the checked ruleset"])

    def _render_ruleset(self, **extra):
        """Render the ruleset template as Ansible would, with *extra* vars.

        Through the renderer CI parses the ruleset with
        (``tests/shell/render_firewall_ruleset.py``): Ansible templates the
        ``copy`` content with ``trim_blocks`` on, so the gate around the
        conn-rate meter is exercised exactly as it runs on a host, and the
        SSH lists are the facts the play's allowlist task makes of
        ``ssh_allowlist``.
        """
        base = {"ssh_port": 22222, "ssh_allowlist": "1.2.3.4"}
        base.update(extra)
        return _firewall_renderer().render(base)

    @staticmethod
    def _active_lines(rendered):
        """Rendered lines that are directives, not comments or blanks."""
        return [
            line for line in rendered.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]

    _CDN = {
        "ic_http_allowed_ranges": "203.0.113.0/24, 2001:db8::/32",
        "ic_http_allowed_ranges_v4": "203.0.113.0/24",
        "ic_http_allowed_ranges_v6": "2001:db8::/32",
    }

    def test_a_host_reached_directly_declares_no_set(self):
        """The pre-existing shape: 80/443 open, nothing named."""
        active = "\n".join(self._active_lines(self._render_ruleset()))
        self.assertNotIn("ic_cdn_v4", active)
        self.assertIn("tcp dport { 80, 443 } accept", active)

    def test_a_filtered_host_declares_a_set_per_family(self):
        active = "\n".join(
            self._active_lines(self._render_ruleset(**self._CDN)),
        )
        self.assertIn("set ic_cdn_v4 {", active)
        self.assertIn("type ipv4_addr", active)
        self.assertIn("set ic_cdn_v6 {", active)
        self.assertIn("type ipv6_addr", active)

    def test_the_ranges_are_intervals_not_addresses(self):
        """Without the flag nftables refuses a CIDR in the set."""
        active = "\n".join(
            self._active_lines(self._render_ruleset(**self._CDN)),
        )
        cdn_sets = active.split("set ic_cdn_v4 {", 1)[1]
        self.assertEqual(cdn_sets.count("flags interval"), 2)

    def test_the_rule_names_the_set_rather_than_the_ranges(self):
        """The whole point: a named set can be refreshed later without
        rewriting the ruleset, so the daily job that notices the CDN
        published new ranges has something it can update. Inlined
        ranges left the firewall on whatever list the host was handed
        the day it was hardened."""
        active = "\n".join(
            self._active_lines(self._render_ruleset(**self._CDN)),
        )
        self.assertIn("tcp dport { 80, 443 } ip saddr @ic_cdn_v4", active)
        self.assertIn("tcp dport { 80, 443 } ip6 saddr @ic_cdn_v6", active)
        rule = [l for l in active.splitlines() if "@ic_cdn_v4" in l][0]
        self.assertNotIn("203.0.113.0/24", rule)

    def test_a_host_with_no_ipv6_range_declares_no_ipv6_set(self):
        """A rule naming a set that does not exist refuses to load, and
        an empty one would match nobody."""
        active = "\n".join(self._active_lines(self._render_ruleset(
            ic_http_allowed_ranges="203.0.113.0/24",
            ic_http_allowed_ranges_v4="203.0.113.0/24",
            ic_http_allowed_ranges_v6="",
        )))
        self.assertIn("set ic_cdn_v4 {", active)
        self.assertNotIn("ic_cdn_v6", active)

    def test_the_set_is_declared_before_the_chain_that_uses_it(self):
        rendered = self._render_ruleset(**self._CDN)
        self.assertLess(
            rendered.index("set ic_cdn_v4 {"),
            rendered.index("chain input {"),
        )

    # ── the SSH allowlist, one set per address family ──────────────────
    # A set holds one type of address and nft refuses any other: the
    # IPv6 address an operator's browser seeded a production host's list
    # with stopped its hardening at ``nft -c`` (27-oct-2026).
    _SSH_MIXED = "203.0.113.7, 2001:db8::7, 198.51.100.0/24, 2001:db8:1::/48"

    @staticmethod
    def _set_block(rendered, name):
        """Return the directives of the set *name*, up to its closing brace.

        :param str rendered: a rendered ruleset
        :param str name: the set's name
        :return: the set's lines, stripped, comments left out
        :rtype: list
        """
        lines = rendered.split(f"set {name} {{", 1)[1].splitlines()
        body = []
        for line in lines[1:]:
            if line.strip() == "}":
                return body
            if line.strip() and not line.strip().startswith("#"):
                body.append(line.strip())
        raise AssertionError(f"set {name} is never closed")

    def test_each_family_of_the_ssh_allowlist_has_its_own_set(self):
        """IPv4 entries in ``ic_ssh_allow``, IPv6 in ``ic_ssh_allow6``,
        addresses and networks alike, each set taking intervals and
        overlapping entries."""
        rendered = self._render_ruleset(ssh_allowlist=self._SSH_MIXED)
        v4 = self._set_block(rendered, "ic_ssh_allow")
        v6 = self._set_block(rendered, "ic_ssh_allow6")
        self.assertIn("type ipv4_addr", v4)
        self.assertIn("elements = { 203.0.113.7, 198.51.100.0/24 }", v4)
        self.assertIn("type ipv6_addr", v6)
        self.assertIn("elements = { 2001:db8::7, 2001:db8:1::/48 }", v6)
        # Networks in both, and overlapping entries (a catch-all beside an
        # address) in both.
        for block in (v4, v6):
            self.assertIn("flags interval", block)
            self.assertIn("auto-merge", block)

    def test_ssh_is_accepted_from_either_set(self):
        """One rule per family, ``ip`` and ``ip6 saddr``, after the sets
        they name."""
        rendered = self._render_ruleset(ssh_allowlist=self._SSH_MIXED)
        active = [l.strip() for l in self._active_lines(rendered)]
        self.assertIn("tcp dport 22222 ip saddr @ic_ssh_allow accept", active)
        self.assertIn("tcp dport 22222 ip6 saddr @ic_ssh_allow6 accept", active)
        self.assertLess(
            rendered.index("set ic_ssh_allow6 {"),
            rendered.index("chain input {"),
        )

    def test_a_family_with_no_address_has_an_empty_set(self):
        """Declared all the same, so the rule naming it loads and the
        panel can fill it later (``ssh_allowlist.sh``); without an
        ``elements`` line, which nft refuses empty."""
        for allowlist, empty, full in (
            ("203.0.113.7", "ic_ssh_allow6", "ic_ssh_allow"),
            ("2001:db8::7", "ic_ssh_allow", "ic_ssh_allow6"),
        ):
            with self.subTest(allowlist=allowlist):
                rendered = self._render_ruleset(ssh_allowlist=allowlist)
                self.assertFalse(
                    [l for l in self._set_block(rendered, empty)
                     if l.startswith("elements")],
                )
                self.assertIn(
                    f"elements = {{ {allowlist} }}",
                    self._set_block(rendered, full),
                )

    def test_the_catch_all_opens_ssh_in_both_families(self):
        """With no operator address known the panel sends ``0.0.0.0/0``:
        reachable rather than everyone locked out, IPv6 included."""
        rendered = self._render_ruleset(
            ssh_allowlist="0.0.0.0/0, 203.0.113.7, 2001:db8::7",
        )
        self.assertIn(
            "elements = { 0.0.0.0/0, 203.0.113.7 }",
            self._set_block(rendered, "ic_ssh_allow"),
        )
        self.assertIn(
            "elements = { ::/0, 2001:db8::7 }",
            self._set_block(rendered, "ic_ssh_allow6"),
        )
        # A list with addresses only opens nothing more.
        rendered = self._render_ruleset(ssh_allowlist="203.0.113.7")
        self.assertNotIn("::/0", rendered)

    def _allowlist_facts(self, ssh_allowlist, connection=""):
        """Return the facts the play's allowlist task sets.

        :param str ssh_allowlist: the configured list
        :param str connection: the address the play connects from
        :rtype: dict
        """
        renderer = _firewall_renderer()
        variables = {"ssh_allowlist": ssh_allowlist}
        if connection:
            variables["ic_ssh_connection"] = renderer._connection(connection)
        return renderer.allowlist_facts(variables)

    def _task_template(self, name, path, **facts):
        """Render the template at *path* of the task called *name*.

        :param str name: the task's name
        :param tuple path: the keys leading to the template in the task
        :rtype: str
        """
        from jinja2 import Environment

        tasks = self._playbook().get("tasks") or []
        value = tasks[self._task_index(tasks, name)]
        for key in path:
            value = value[key]
        return Environment(autoescape=False).from_string(value).render(  # nosec B701
            ssh_port=22222, **facts,
        )

    def test_the_address_the_play_comes_from_joins_its_family(self):
        """Connecting over IPv6, the play lets itself in through the IPv6
        set."""
        facts = self._allowlist_facts("203.0.113.7", connection="2001:db8::99")
        self.assertEqual(facts["ic_effective_allowlist_v4"], "203.0.113.7")
        self.assertEqual(facts["ic_effective_allowlist_v6"], "2001:db8::99")

    def test_the_run_reports_what_each_family_allows(self):
        """With no operator address the log says IPv6 is open to anyone
        too, rather than leave ``::/0`` to the ruleset alone."""
        facts = self._allowlist_facts("0.0.0.0/0", connection="198.51.100.126")
        message = self._task_template(
            "Report the effective allowlist", ("ansible.builtin.debug", "msg"),
            ssh_allowlist="0.0.0.0/0", **facts,
        )
        self.assertIn("IPv4 0.0.0.0/0, 198.51.100.126", message)
        self.assertIn("IPv6 ::/0", message)
        facts = self._allowlist_facts("203.0.113.7")
        message = self._task_template(
            "Report the effective allowlist", ("ansible.builtin.debug", "msg"),
            ssh_allowlist="203.0.113.7", **facts,
        )
        self.assertIn("IPv6 none", message)

    def test_the_panel_is_handed_what_the_firewall_allows(self):
        """``set_stats`` exports both families, the IPv6 catch-all
        included."""
        facts = self._allowlist_facts("0.0.0.0/0", connection="198.51.100.126")
        exported = self._task_template(
            "Export the hardening facts",
            ("ansible.builtin.set_stats", "data", "ic_effective_allowlist"),
            **facts,
        )
        self.assertEqual(exported, "0.0.0.0/0, 198.51.100.126, ::/0")
        # A family with no address adds nothing, not "None".
        exported = self._task_template(
            "Export the hardening facts",
            ("ansible.builtin.set_stats", "data", "ic_effective_allowlist"),
            **self._allowlist_facts("203.0.113.7, 198.51.100.4"),
        )
        self.assertEqual(exported, "203.0.113.7, 198.51.100.4")

    # ── the allowlist judges the forward hook ─────────────────────────
    _FWD_ACCEPT4 = (
        "meta l4proto tcp ct state new ct status dnat"
        " ct original proto-dst { 80, 443 } ip saddr @ic_cdn_v4 counter accept"
    )
    _FWD_ACCEPT6 = (
        "meta l4proto tcp ct state new ct status dnat"
        " ct original proto-dst { 80, 443 } ip6 saddr @ic_cdn_v6 counter accept"
    )
    _FWD_DROP = (
        "meta l4proto tcp ct state new ct status dnat"
        " ct original proto-dst { 80, 443 } counter drop"
    )

    def _forward_chain(self, rendered):
        """Return the forward chain's directives, stripped, in order."""
        fwd = rendered.index("chain forward {")
        out = rendered.index("chain output {")
        return [l.strip() for l in self._active_lines(rendered[fwd:out])]

    def test_the_allowlist_is_enforced_in_the_forward_chain(self):
        """Instance traffic is DNAT'd to the Traefik container and crosses
        the forward hook, never input. Measured in a lab on the fleet's
        iptables-nft backend: the list in the input chain alone let a
        source outside it straight through (200); the same list in
        forward dropped it."""
        forward = self._forward_chain(self._render_ruleset(**self._CDN))
        self.assertIn(self._FWD_ACCEPT4, forward)
        self.assertIn(self._FWD_ACCEPT6, forward)
        self.assertIn(self._FWD_DROP, forward)

    def test_every_verdict_on_a_new_web_connection_is_counted(self):
        """A panel that waits on new connections (QA run of 21-oct-2026)
        is told apart by the counters ``nft list ruleset`` shows: the CDN
        accepted or not, something dropped or not. QA keeps that listing
        when a walk fails. The input chain counts what reaches its drop
        policy, with no verdict of its own."""
        for extra in (self._CDN, {"ic_http_conn_rate": 50}):
            forward = self._forward_chain(self._render_ruleset(**extra))
            verdicts = [l for l in forward if "ct status dnat" in l]
            self.assertTrue(verdicts, extra)
            for line in verdicts:
                self.assertRegex(line, r" counter (accept|drop)$", line)
        rendered = self._render_ruleset()
        inp = rendered.index("chain input {")
        fwd = rendered.index("chain forward {")
        last = [l.strip() for l in self._active_lines(rendered[inp:fwd])][-2]
        self.assertEqual(last, 'counter comment "input policy drop"')

    def test_the_drop_comes_after_both_accepts(self):
        """A chain is read top to bottom; a drop above an accept would
        refuse the CDN as well."""
        forward = self._forward_chain(self._render_ruleset(**self._CDN))
        drop = forward.index(self._FWD_DROP)
        self.assertLess(forward.index(self._FWD_ACCEPT4), drop)
        self.assertLess(forward.index(self._FWD_ACCEPT6), drop)

    # ── the direct port ────────────────────────────────────────────────
    _DIRECT = {
        "ic_direct_port": 9443,
        "ic_direct_allowlist": "10.0.0.0/8, 46.4.0.20/32, 127.0.0.0/8",
    }

    def test_a_host_without_a_direct_port_names_nothing_of_it(self):
        for extra in ({}, self._CDN):
            with self.subTest(cdn=bool(extra)):
                self.assertNotIn("ic_direct", self._render_ruleset(**extra))

    def test_the_direct_set_carries_the_list_in_force(self):
        active = "\n".join(
            self._active_lines(self._render_ruleset(**self._DIRECT)),
        )
        self.assertIn("set ic_direct_v4 {", active)
        self.assertIn("auto-merge", active)
        self.assertIn(
            "elements = { 10.0.0.0/8, 46.4.0.20/32, 127.0.0.0/8 }", active,
        )

    def test_three_rules_judge_the_direct_port_in_forward(self):
        forward = self._forward_chain(
            self._render_ruleset(**(self._CDN | self._DIRECT)),
        )
        direct = [l for l in forward if 'comment "ic-direct"' in l]
        self.assertEqual(len(direct), 3)
        self.assertIn(
            "proto-dst 9443 ip saddr != @ic_direct_v4 counter drop", direct[0],
        )
        self.assertIn(
            "meter ic_direct_conn4 { ip saddr limit rate over 20/second"
            " burst 50 packets }",
            direct[1],
        )
        self.assertTrue(direct[2].startswith("meta nfproto ipv6 meta l4proto tcp"))
        # After the CDN's own verdicts, which they do not touch.
        self.assertLess(forward.index(self._FWD_DROP), forward.index(direct[0]))

    def test_only_the_first_packet_of_a_redirected_connection_is_judged(self):
        """Every allowlist rule in forward carries all four guards.

        Without ``ct state new`` the replies are judged too -- their
        source is the container and the connection still carries the
        dnat status -- and every response dies. Without ``ct status
        dnat`` the containers' own outbound 80/443 (backups, packages,
        webhooks) is weighed against the CDN's ranges. ``ct original
        proto-dst`` names the port the visitor dialled, not whatever
        the container listens on -- and nftables 1.0.2, the fleet's,
        can only type it once ``meta l4proto tcp`` has been stated
        before it: without that the whole ruleset is refused and the
        hardening run fails.
        """
        forward = self._forward_chain(self._render_ruleset(**self._CDN))
        rules = [
            l for l in forward
            if l.endswith(" accept") or l.endswith(" drop")
        ]
        self.assertEqual(len(rules), 3)
        for line in rules:
            self.assertTrue(line.startswith("meta l4proto tcp ct "), line)
            for guard in (
                "ct state new", "ct status dnat",
                "ct original proto-dst { 80, 443 }",
            ):
                self.assertIn(guard, line)

    def test_the_allowlist_replaces_the_cap_rather_than_stacking(self):
        """Behind a CDN every visitor arrives from a handful of edge
        addresses, so a per-source cap counts edges, not visitors: a
        rate left on the host is not rendered once the ranges are."""
        rendered = self._render_ruleset(**self._CDN, ic_http_conn_rate=50)
        forward = self._forward_chain(rendered)
        self.assertFalse([l for l in forward if "meter ic_http_conn" in l])
        self.assertIn(self._FWD_DROP, forward)

    def test_a_host_reached_directly_judges_nothing_in_forward(self):
        """Without ranges the forward chain allowlists nobody: the plain
        policy, plus the cap when a rate is set -- whose meters are the
        only rules there."""
        forward = self._forward_chain(self._render_ruleset())
        self.assertFalse([l for l in forward if "ct status dnat" in l])
        forward = self._forward_chain(self._render_ruleset(ic_http_conn_rate=50))
        judged = [l for l in forward if "ct status dnat" in l]
        self.assertEqual(len(judged), 2)
        self.assertTrue(all("meter ic_http_conn" in l for l in judged))
        self.assertFalse([l for l in forward if "@ic_cdn_v" in l])

    def test_a_host_with_no_ipv6_range_judges_no_ipv6_in_forward(self):
        forward = self._forward_chain(self._render_ruleset(
            ic_http_allowed_ranges="203.0.113.0/24",
            ic_http_allowed_ranges_v4="203.0.113.0/24",
            ic_http_allowed_ranges_v6="",
        ))
        self.assertIn(self._FWD_ACCEPT4, forward)
        self.assertNotIn(self._FWD_ACCEPT6, forward)
        self.assertIn(self._FWD_DROP, forward)

    def test_conn_rate_meter_is_absent_without_a_rate(self):
        """A run that passes no rate renders no cap.

        The executor always passes the host's rate; a playbook run by
        hand without one, or a host set to 0, keeps the plain accept path.
        """
        active = self._active_lines(self._render_ruleset())
        self.assertFalse(
            [l for l in active if "meter ic_http_conn" in l],
            "the conn-rate meter must be gated off when ic_http_conn_rate "
            "is unset",
        )

    def test_conn_rate_meter_targets_the_forward_hook_when_enabled(self):
        """Set a rate and both families gain a per-source cap on 80/443.

        Instance traffic is DNAT'd to the Traefik container, so it crosses
        the forward hook, not input — the meter has to live in the forward
        chain or it never sees an instance request.
        """
        rendered = self._render_ruleset(ic_http_conn_rate=50)
        active = "\n".join(self._active_lines(rendered))
        # Both families, keyed on the real source address.
        self.assertIn("meter ic_http_conn4", active)
        self.assertIn("ip saddr limit rate over 50/second", active)
        self.assertIn("meter ic_http_conn6", active)
        self.assertIn("ip6 saddr limit rate over 50/second", active)
        # Only NEW connections are metered, and the excess is dropped.
        self.assertIn("ct state new", active)
        self.assertIn("drop", active)
        # …inside the forward chain, never input.
        fwd = rendered.index("chain forward {")
        out = rendered.index("chain output {")
        meter = rendered.index("meter ic_http_conn4")
        self.assertTrue(
            fwd < meter < out,
            "the meter must sit in the forward chain, between forward and "
            "output",
        )

    def test_the_cap_weighs_only_connections_redirected_to_the_proxy(self):
        """The cap carries the same four guards as the CDN allowlist.

        Matched on ``tcp dport`` alone it also counted the containers'
        own outbound 80/443, so an Odoo calling an API in a burst was
        throttled like a visitor. ``ct status dnat`` keeps that traffic
        out, ``ct original proto-dst`` names the port the visitor
        dialled, and ``meta l4proto tcp`` comes first because nftables
        1.0.2 cannot type the original port without it.
        """
        forward = self._forward_chain(self._render_ruleset(ic_http_conn_rate=50))
        meters = [l for l in forward if "meter ic_http_conn" in l]
        self.assertEqual(len(meters), 2)
        for line in meters:
            self.assertTrue(line.startswith("meta l4proto tcp ct "), line)
            for guard in (
                "ct state new", "ct status dnat",
                "ct original proto-dst { 80, 443 }",
            ):
                self.assertIn(guard, line)
            self.assertNotIn("tcp dport", line)

    def test_conn_rate_never_breaks_the_ruleset(self):
        """On or off, the ruleset stays valid and Docker-safe.

        Balanced braces (a swallowed brace is how a templating slip takes
        the firewall down), never a host-wide ``flush``, and the
        declare-then-delete idiom kept intact.
        """
        for extra in (
            {}, {"ic_http_conn_rate": 50},
            self._CDN, self._CDN | {"ic_http_conn_rate": 50},
        ):
            rendered = self._render_ruleset(**extra)
            self.assertEqual(
                rendered.count("{"), rendered.count("}"),
                f"unbalanced braces with extra={extra}",
            )
            self.assertNotIn(
                "flush ruleset", self._active_lines(rendered),
                "a host-wide flush deletes Docker's chains along with ours",
            )
            self.assertIn(
                "table inet filter\ndelete table inet filter", rendered,
            )



class TestHardeningExecutorWiring(TransactionCase):
    """Extra-vars, parse_results and the layer split."""

    def _make(self, **host_attrs):
        """Build a core executor without ``__init__`` (no SSH/job record)."""
        host = MagicMock(spec=type(self.env["cloud.host"]))
        host.id = 7
        host.name = "host-x"
        host.ip_address = "10.0.0.5"
        host.port = host_attrs.get("port", 22)
        host.ssh_port_moving_to = host_attrs.get("ssh_port_moving_to", 0)
        host.user = host_attrs.get("user", "root")
        host.hardened = host_attrs.get("hardened", False)
        host.allowed_ssh_ips = host_attrs.get("allowed_ssh_ips", "203.0.113.7")
        host.auto_security_updates = host_attrs.get("auto_security_updates", True)
        host.http_conn_rate = host_attrs.get("http_conn_rate", 0)
        host.behind_cdn = host_attrs.get("behind_cdn", False)
        host.block_direct_access = host_attrs.get("block_direct_access", False)
        host.direct_port_shipped = host_attrs.get("direct_port_shipped", 0)
        host.direct_allowlist_shipped = host_attrs.get(
            "direct_allowlist_shipped", "",
        )
        host._effective_trusted_proxy_ranges.return_value = host_attrs.get(
            "trusted_proxy_ranges", [],
        )
        # Set, not left to the mock: an unset method answers a truthy
        # MagicMock, and every host would get the CDN allowlist.
        host._hardening_admits_only_proxies.return_value = host_attrs.get(
            "admits_only_proxies", False,
        )
        # The panel's own address, as the host says it: none, as in core,
        # unless a case gives one.
        host._hardening_panel_ip.return_value = host_attrs.get("panel_ip", "")

        ex = object.__new__(HostHardeningExecutor)
        ex.env = self.env
        ex.job = MagicMock(spec=type(self.env["cloud.job"]))
        ex.job.host_id = host
        ex._log_buffer = []
        ex._sys = lambda *a, **k: None
        ex._facts = {}
        return ex

    def test_extra_vars_root_start_creates_operator(self):
        """From root: operator user = default, port rotated, allowlist set."""
        ex = self._make(user="root", port=22, allowed_ssh_ips="203.0.113.7")
        ev = ex.get_extra_vars()
        self.assertEqual(ev["ic_hardened_user"], DEFAULT_HARDENED_USER)
        self.assertTrue(_SSH_PORT_MIN <= ev["ic_ssh_port"] <= _SSH_PORT_MAX)
        self.assertEqual(ev["ic_ssh_allowlist"], "203.0.113.7")
        # The server never restarts by itself: the panel does
        # (``cloud.host.reboot``), with Auto Security Updates on or off.
        self.assertIs(ev["ic_auto_reboot"], False)
        self.assertTrue(ex._needs_user_creation)

    def test_the_server_never_restarts_by_itself(self):
        """``ic_auto_reboot`` is False whatever the host says, through the
        playbook's line as it was: the recipe's fingerprint does not move,
        so no hardened host reads as outdated for it."""
        for auto in (True, False):
            ev = self._make(auto_security_updates=auto).get_extra_vars()
            self.assertIs(ev["ic_auto_reboot"], False)
        text = Path(
            get_module_path("incubacloud"), "ansible/playbooks/host_hardening.yml",
        ).read_text(encoding="utf-8")
        self.assertIn(
            "Automatic-Reboot \"{{ 'true' if auto_reboot else 'false' }}\"", text,
        )

    def test_extra_vars_byoh_keeps_existing_user_and_port(self):
        """Non-root BYOH: keep the connecting user and the existing port."""
        ex = self._make(user="ubuntu", port=2222)
        ev = ex.get_extra_vars()
        self.assertEqual(ev["ic_hardened_user"], "ubuntu")
        self.assertEqual(ev["ic_ssh_port"], 2222)
        self.assertFalse(ex._needs_user_creation)

    def test_a_host_without_a_direct_port_gets_no_direct_vars(self):
        ev = self._make().get_extra_vars()
        self.assertNotIn("ic_direct_port", ev)

    def test_the_direct_port_and_its_list_reach_the_playbook(self):
        ev = self._make(
            direct_port_shipped=9443,
            direct_allowlist_shipped="10.0.0.0/8\n46.4.0.20/32",
        ).get_extra_vars()
        self.assertEqual(ev["ic_direct_port"], 9443)
        self.assertEqual(ev["ic_direct_allowlist"], "10.0.0.0/8, 46.4.0.20/32")

    def test_extra_vars_carries_the_http_conn_rate(self):
        """The per-host conn-rate cap reaches the playbook as set, 0 included."""
        off = self._make(user="root", port=22).get_extra_vars()
        self.assertEqual(off["ic_http_conn_rate"], 0)
        on = self._make(
            user="root", port=22, http_conn_rate=50,
        ).get_extra_vars()
        self.assertEqual(on["ic_http_conn_rate"], 50)

    def test_behind_a_cdn_the_cap_is_left_out_whatever_the_host_says(self):
        """Every visitor arrives from the same handful of edge addresses
        there, so a per-source cap would throttle the CDN itself. Open or
        closed at the origin alike: open is the state a pool host is in
        between moving its names and closing its firewall."""
        open_ = self._make(
            user="root", port=22, http_conn_rate=50, behind_cdn=True,
        ).get_extra_vars()
        self.assertEqual(open_["ic_http_conn_rate"], 0)
        closed = self._make(
            user="root", port=22, http_conn_rate=50, behind_cdn=True,
            block_direct_access=True, trusted_proxy_ranges=["198.51.100.0/24"],
            admits_only_proxies=True,
        ).get_extra_vars()
        self.assertEqual(closed["ic_http_conn_rate"], 0)

    def test_extra_vars_name_the_proxies_the_jail_must_not_ban(self):
        ex = self._make(
            user="root", port=22,
            trusted_proxy_ranges=["198.51.100.0/24", "2001:db8::/32"],
        )
        self.assertEqual(
            ex.get_extra_vars()["ic_trusted_proxy_ranges"],
            "198.51.100.0/24 2001:db8::/32",
        )
        self.assertEqual(
            self._make(user="root", port=22).get_extra_vars()["ic_trusted_proxy_ranges"],
            "",
        )

    def test_extra_vars_tell_the_playbook_whether_a_cdn_fronts_the_host(self):
        """The web-login jail bans by connecting address, which is the
        CDN's on a host behind one: the playbook needs to know."""
        direct = self._make(user="root", port=22).get_extra_vars()
        self.assertIs(direct["ic_behind_cdn"], False)
        fronted = self._make(user="root", port=22, behind_cdn=True).get_extra_vars()
        self.assertIs(fronted["ic_behind_cdn"], True)

    _CDN_KEYS = (
        "ic_http_allowed_ranges",
        "ic_http_allowed_ranges_v4",
        "ic_http_allowed_ranges_v6",
    )

    def test_the_cdn_allowlist_goes_only_to_a_host_closed_to_others(self):
        """``cloud.host._hardening_admits_only_proxies`` decides: a host
        that answers anybody gets no allowlist, whatever ranges it
        knows, and one closed to all but its proxies gets them by
        family."""
        ranges = ["198.51.100.0/24", "2001:db8::/32"]
        open_ = self._make(
            user="root", port=22, behind_cdn=True, trusted_proxy_ranges=ranges,
        ).get_extra_vars()
        for key in self._CDN_KEYS:
            self.assertNotIn(key, open_)
        closed = self._make(
            user="root", port=22, behind_cdn=True, block_direct_access=True,
            trusted_proxy_ranges=ranges, admits_only_proxies=True,
        ).get_extra_vars()
        self.assertEqual(
            [closed[key] for key in self._CDN_KEYS],
            ["198.51.100.0/24, 2001:db8::/32", "198.51.100.0/24", "2001:db8::/32"],
        )

    def test_parse_results_gates_on_port_listening(self):
        """parse_results refuses to proceed unless the new port came up."""
        ex = self._make()
        ex._new_port = 22345
        playbook = ex._playbook

        ex._facts = {"ic_port_listening": "True"}
        self.assertEqual(ex.parse_results({playbook: {"exit_status": 0}}), [])

        ex._facts = {"ic_port_listening": "False"}
        self.assertTrue(ex.parse_results({playbook: {"exit_status": 0}}))

        ex._facts = {"ic_port_listening": "True"}
        self.assertTrue(ex.parse_results({playbook: {"exit_status": 1}}))

    def test_parse_results_says_the_ssh_setup_was_put_back(self):
        """When the playbook's rescue restored sshd, the job's error says
        so, and whether sshd answers again, instead of a bare rc."""
        ex = self._make()
        ex._new_port = 22345
        failed = {ex._playbook: {"exit_status": 2}}

        ex._facts = {
            "ic_ssh_rolled_back": True,
            "ic_ssh_restored_port": 22,
            "ic_ssh_restored_answers": True,
        }
        [error] = ex.parse_results(failed)
        self.assertIn("moving sshd to its new port", error)
        self.assertIn("put back", error)
        self.assertIn("sshd answers on port 22 again", error)

        ex._facts["ic_ssh_restored_answers"] = False
        [error] = ex.parse_results(failed)
        self.assertIn("does not answer on port 22", error)
        self.assertIn("console", error)

        ex._facts = {}
        [error] = ex.parse_results(failed)
        self.assertIn("rc=2", error)

    def test_a_failure_after_moving_sshd_names_the_new_port(self):
        """12-nov-2026 review: a run that fails after sshd moved (the
        firewall's check failed so on 29-sep and 27-oct) left sshd on the
        new port alone and the panel on 22, with a bare rc as its error."""
        ex = self._make(port=22)
        ex._new_port = 22345
        failed = {ex._playbook: {"exit_status": 2}}
        ex._facts = {"ic_ssh_moved_port": "22345"}
        [error] = ex.parse_results(failed)
        self.assertIn("listens on port 22345, no longer on 22", error)
        self.assertIn("console", error)

        # Hardened again on the port it had: nothing moved.
        ex = self._make(port=22345)
        ex._new_port = 22345
        ex._facts = {"ic_ssh_moved_port": 22345}
        [error] = ex.parse_results(failed)
        self.assertIn("rc=2", error)

    def test_the_panel_takes_the_port_sshd_was_moved_to(self):
        """So a retry reaches the host, and keeps that port instead of
        drawing another: the edge firewall opens it, the host takes it and
        the trusted key is filed under it."""
        ex = self._make(port=22)
        ex._alert = MagicMock(spec=ex._alert)
        ex._open_edge_firewall_port = AsyncMock(
            spec=ex._open_edge_firewall_port,
        )
        ex._facts = {"ic_ssh_moved_port": "22345"}
        host = ex.job.host_id
        asyncio.run(ex.on_failure({}, ["failed"]))
        ex._open_edge_firewall_port.assert_awaited_once_with(22345)
        host.sudo.return_value.with_context.assert_called_once_with(
            skip_endpoint_change_guard=True,
        )
        host.sudo.return_value.with_context.return_value.write.assert_called_once_with(
            {"port": 22345},
        )
        host._relabel_known_hosts_entry.assert_called_once_with()

        # A failure before sshd moved touches neither.
        ex = self._make(port=22)
        ex._alert = MagicMock(spec=ex._alert)
        ex._open_edge_firewall_port = AsyncMock(
            spec=ex._open_edge_firewall_port,
        )
        asyncio.run(ex.on_failure({}, ["failed"]))
        ex._open_edge_firewall_port.assert_not_awaited()
        ex.job.host_id.sudo.assert_not_called()

    def test_core_edge_firewall_hook_is_noop(self):
        """Core carries no edge firewall — the hook is a no-op."""
        ex = self._make()
        self.assertIsNone(asyncio.run(ex._open_edge_firewall_port(22345)))

    def test_core_operator_ip_is_empty(self):
        """A host that knows no panel address: the allowlist is field-driven.

        The address is the host's to say (``_hardening_panel_ip``, which
        the hardening dialog reads too), so this holds whichever layers
        are installed beside core.
        """
        ex = self._make(allowed_ssh_ips="")
        self.assertEqual(ex._operator_ip(), "")
        self.assertEqual(ex.get_extra_vars()["ic_ssh_allowlist"], "0.0.0.0/0")

    def test_the_operator_ip_is_the_host_s_panel_address(self):
        """One source for the panel's address: the executor asks the host."""
        ex = self._make(panel_ip="198.51.100.9", allowed_ssh_ips="203.0.113.7")
        self.assertEqual(ex._operator_ip(), "198.51.100.9")
        self.assertEqual(
            ex.get_extra_vars()["ic_ssh_allowlist"], "198.51.100.9, 203.0.113.7",
        )

    def test_registry_binding_is_hardening_executor(self):
        """'host_hardening' resolves to the core executor or a subclass.

        With a layer installed, its subclass wins and overrides the
        edge-firewall hook; either way it IS-A core executor.
        """
        bound = executor_registry.get("host_hardening")
        self.assertIsNotNone(bound)
        self.assertTrue(issubclass(bound, HostHardeningExecutor))

    def test_overriding_an_override_is_reported(self):
        """Two peer modules claiming one job type must not do so quietly.

        Two layered modules each shipped a ``host_hardening`` variant
        for their own deployment, and both
        used to write straight into the registry's private dict: the
        second import silently won, with load order decided by the
        dependency graph. They are meant for different databases, but
        CI installs every module of the repo into one — so the ambiguity
        is real and must be visible.
        """
        code = "test_override_reporting"
        first, second = type("A", (), {}), type("B", (), {})
        try:
            with self.assertLogs(
                "odoo.addons.incubacloud.models.registry", "WARNING",
            ) as logs:
                executor_registry.override(code, first)
                executor_registry.override(code, second)
            self.assertTrue(
                any("overridden again" in line for line in logs.output),
                "a second override was accepted without a word",
            )
            self.assertIs(executor_registry.get(code), second)
        finally:
            executor_registry._executors.pop(code, None)
            executor_registry._overridden.discard(code)

    def test_a_first_override_is_silent(self):
        """Replacing core's own binding is the supported, normal case."""
        code = "test_override_first"
        replacement = type("C", (), {})
        try:
            executor_registry.override(code, replacement)
            self.assertIs(executor_registry.get(code), replacement)
        finally:
            executor_registry._executors.pop(code, None)
            executor_registry._overridden.discard(code)


def _firewall_renderer():
    """Import ``tests/shell/render_firewall_ruleset.py``, CI's renderer."""
    path = os.path.join(
        get_module_path("incubacloud"), "tests", "shell",
        "render_firewall_ruleset.py",
    )
    spec = importlib.util.spec_from_file_location(
        "ic_render_firewall_ruleset", path,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_conn_rate_migration():
    """Import the 1.0.183 post-migrate script as a module."""
    path = os.path.join(
        get_module_path("incubacloud"), "migrations", "1.0.183",
        "post-migrate.py",
    )
    spec = importlib.util.spec_from_file_location(
        "ic_post_migrate_1_0_179", path,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestConnRateDefault(TransactionCase):
    """The cap is on by default, for new hosts and for those left at 0."""

    def _host(self, name, **vals):
        """Create a host with the minimum fields, plus *vals*."""
        return self.env["cloud.host"].create({
            "name": name,
            "ip_address": "192.0.2.40",
            "user": "root",
            "wildcard_domain": f"{name}.example.com",
        } | vals)

    def test_a_new_host_gets_the_cap(self):
        """50 new connections per second per source, not 0."""
        self.assertEqual(self._host("rate-new").http_conn_rate, 50)

    def test_the_migration_raises_only_hosts_left_at_zero(self):
        """A host at 0 takes the default; one tuned by hand keeps its rate."""
        off = self._host("rate-off", http_conn_rate=0)
        tuned = self._host("rate-tuned", http_conn_rate=120)
        _load_conn_rate_migration().migrate(self.env.cr, "1.0.181")
        (off | tuned).invalidate_recordset(["http_conn_rate"])
        self.assertEqual(off.http_conn_rate, 50)
        self.assertEqual(tuned.http_conn_rate, 120)



class TestAuditRetention(TransactionCase):
    """auditd keeps weeks, not days (13-oct-2026: a production host held 2-3 days)."""

    def _tasks(self):
        """Return the hardening playbook's tasks."""
        import yaml

        path = os.path.join(
            get_module_path("incubacloud"), "ansible", "playbooks",
            "host_hardening.yml",
        )
        with open(path, encoding="utf-8") as fh:
            return yaml.safe_load(fh)[0]["tasks"]

    def test_container_bpf_noise_is_excluded_before_the_real_rules(self):
        """Three quarters of the log was systemd's BPF loads for container
        starts and stops; "never" rules only spare what follows them."""
        rules = next(
            t for t in self._tasks() if t.get("name") == "Write the auditd rules"
        )["ansible.builtin.copy"]["content"]
        lines = [
            l for l in rules.splitlines() if l.strip() and not l.startswith("#")
        ]
        self.assertEqual(lines[0], "-a never,exclude -F msgtype=BPF")
        self.assertEqual(lines[1], "-a never,exit -F arch=b64 -S bpf")
        self.assertTrue(all(l.startswith("-w ") or "always" in l for l in lines[2:]))

    def test_the_log_is_capped_and_kept_long(self):
        """Rotation is by size: 12 files of 25 MB, 300 MB at most."""
        task = next(
            t for t in self._tasks()
            if t.get("name") == "Set how much the audit log keeps"
        )
        values = {i["key"]: i["value"] for i in task["loop"]}
        self.assertEqual(values["max_log_file"], "25")
        self.assertEqual(values["num_logs"], "12")
        self.assertEqual(values["max_log_file_action"], "ROTATE")

    def test_restarting_journald_leaves_auditing_on(self):
        """On Ubuntu 22.04 the journald restart of this very playbook
        switched the kernel's auditing off until the next reboot."""
        content = next(
            t for t in self._tasks()
            if t.get("name") == "Write the journald limits"
        )["ansible.builtin.copy"]["content"]
        self.assertIn("\nAudit=yes\n", content)


class TestDockersOwnConfigurationIsKept(TransactionCase):
    """The hardening wrote its own ``daemon.json`` over the server's: the
    data directory, the registry mirrors and whatever else its owner had
    set went with it. The script that adds the panel's settings to it is
    tested in docker_daemon_json.bats."""

    _script = "docker_daemon_json.py"

    def _tasks(self):
        """Return the hardening playbook's tasks, in order."""
        import yaml

        path = os.path.join(
            get_module_path("incubacloud"), "ansible", "playbooks",
            "host_hardening.yml",
        )
        with open(path, encoding="utf-8") as fh:
            return yaml.safe_load(fh)[0]["tasks"]

    def _runs(self, operation):
        """Return the positions of the tasks that run the script so.

        :param str operation: ``check`` or ``apply``
        :rtype: list
        """
        return [
            index for index, task in enumerate(self._tasks())
            if self._script in str(task.get("ansible.builtin.command", ""))
            and task["ansible.builtin.command"]["argv"][-1] == operation
        ]

    def test_a_file_it_cannot_read_stops_it_before_anything_changes(self):
        """The first task of the play asks, and the second refuses."""
        self.assertEqual(self._runs("check"), [0])
        asked, refused = self._tasks()[:2]
        self.assertIs(asked["changed_when"], False)
        self.assertIn(asked["register"], str(refused["ansible.builtin.assert"]))

    def test_the_settings_are_the_recipe_s(self):
        """In the playbook, whose text tells which recipe a host has."""
        import yaml

        path = os.path.join(
            get_module_path("incubacloud"), "ansible", "playbooks",
            "host_hardening.yml",
        )
        with open(path, encoding="utf-8") as fh:
            settings = yaml.safe_load(fh)[0]["vars"]["docker_settings"]
        self.assertEqual(settings, {
            "bip": "172.17.0.1/16",
            "default-address-pools": [{"base": "10.200.0.0/14", "size": 24}],
            "live-restore": True,
            "userland-proxy": False,
            "log-driver": "json-file",
            "log-opts": {"max-size": "10m", "max-file": "3"},
            "no-new-privileges": True,
        })
        for operation in ("check", "apply"):
            (index,) = self._runs(operation)
            self.assertEqual(
                self._tasks()[index]["environment"],
                {"IC_DOCKER_SETTINGS": "{{ docker_settings | to_json }}"},
            )

    def test_the_file_is_written_by_the_script_alone(self):
        tasks = self._tasks()
        (written,) = self._runs("apply")
        self.assertEqual(tasks[written]["notify"], "Restart Docker")
        self.assertIn("changed", tasks[written]["changed_when"])
        for task in tasks:
            for module in ("copy", "template", "lineinfile", "blockinfile"):
                self.assertNotEqual(
                    (task.get(f"ansible.builtin.{module}") or {}).get("dest"),
                    "/etc/docker/daemon.json", task.get("name"),
                )


class TestDockerStartRestartsTheSocketProxies(TransactionCase):
    """With live-restore, a stop of Docker and its socket left Traefik's
    and Sablier's socket proxies on the old socket file: Traefik dropped
    every route of the host and saw no new instance (QA, 16-dec-2026)."""

    def _play(self):
        """Return the hardening playbook's play."""
        import yaml

        path = os.path.join(
            get_module_path("incubacloud"), "ansible", "playbooks",
            "host_hardening.yml",
        )
        with open(path, encoding="utf-8") as fh:
            return yaml.safe_load(fh)[0]

    def _drop_in(self):
        """Return the task that writes Docker's drop-in."""
        return next(
            t for t in self._play()["tasks"]
            if t.get("name")
            == "Restart the Docker socket proxies whenever Docker starts"
        )

    def test_docker_restarts_both_proxies_once_it_is_up(self):
        """The two proxies, by the names their compose files give them,
        and a failure never fails Docker's start."""
        task = self._drop_in()
        copy = task["ansible.builtin.copy"]
        self.assertEqual(
            copy["dest"],
            "/etc/systemd/system/docker.service.d/incubacloud-socket-proxies.conf",
        )
        lines = [
            l for l in copy["content"].splitlines()
            if l.strip() and not l.startswith("#")
        ]
        self.assertEqual(lines[0], "[Service]")
        self.assertEqual(len(lines), 2)
        # No redirection: a proxy that fails to restart leaves its error in
        # the journal of docker.service.
        self.assertEqual(
            lines[1],
            "ExecStartPost=-/bin/sh -c "
            "'docker restart inverseproxy-dockersocket-1 sablierdocker "
            "|| true'",
        )
        self.assertEqual(task["notify"], "Reload systemd")

    def test_traefiks_proxy_is_the_one_named(self):
        """``inverseproxy-dockersocket-1`` is Compose's name for the
        ``dockersocket`` service of the ``inverseproxy`` project, which
        mounts the socket file."""
        import yaml

        path = os.path.join(
            get_module_path("incubacloud"), "data", "traefik",
            "inverseproxy.yaml",
        )
        with open(path, encoding="utf-8") as fh:
            service = yaml.safe_load(fh)["services"]["dockersocket"]
        self.assertNotIn("container_name", service)
        self.assertIn("/var/run/docker.sock:/var/run/docker.sock:ro",
                      service["volumes"])

    def test_the_proxy_starts_in_the_project_the_name_comes_from(self):
        """The drop-in names ``inverseproxy-dockersocket-1``: Compose's
        ``<project>-<service>-1``. The project is the ``-p`` of the script
        that starts the proxy, so a start under another project would make
        the drop-in restart a container that does not exist, and leave
        Traefik's proxy on the old socket file."""
        scripts = os.path.join(get_module_path("incubacloud"), "scripts")
        with open(os.path.join(scripts, "proxy_start.sh"),
                  encoding="utf-8") as fh:
            projects = set(re.findall(
                r"docker compose -p (\S+) -f inverseproxy\.yaml", fh.read(),
            ))
        self.assertEqual(projects, {"inverseproxy"})
        content = self._drop_in()["ansible.builtin.copy"]["content"]
        self.assertIn(f"docker restart {projects.pop()}-dockersocket-1 ", content)

    def test_systemd_reads_the_drop_in_before_docker_restarts(self):
        """Handlers run in the order they are listed, not notified."""
        names = [h["name"] for h in self._play()["handlers"]]
        self.assertLess(
            names.index("Reload systemd"), names.index("Restart Docker"),
        )


class TestHardeningScreensSpacing(BaseCase):
    """A value and the words a branch adds after it read as one sentence.

    OWL drops a text node that is only whitespace with a line break in
    it. A count in ``<strong>`` on one line and ``<t t-if="...">running
    instances.</t>`` on the next drew "interrupt 2running instances" in
    the hardening dialog (27-oct-2026). A ``<t>`` draws no box, so no
    style can put the space back: it has to be in the template.
    """

    _TEMPLATES = ("host_hardening_modal", "host_detail")
    _INLINE = {"t", "strong", "b", "em", "i", "span", "code", "a", "small"}

    @classmethod
    def _ends_in_a_word(cls, node):
        """Whether *node* draws a value, a word or punctuation last.

        :param node: an element of the template
        :return: ``False`` when it ends in a space, an icon or a block,
            or draws nothing
        :rtype: bool
        """
        if node.tag not in cls._INLINE:
            return False
        value = node.get("t-esc") or node.get("t-out")
        if value:
            return "env.icon" not in value
        children = [c for c in node if isinstance(c.tag, str)]
        last_text = (children[-1].tail if children else node.text) or ""
        if last_text.strip():
            return not last_text[-1].isspace()
        if children and ("\n" in last_text or not last_text):
            return cls._ends_in_a_word(children[-1])
        return False

    def test_no_value_runs_into_the_words_after_it(self):
        """Every pair of siblings parted by a dropped line break, where a
        value ends and a ``<t>`` opens with a word, is reported."""
        for name in self._TEMPLATES:
            path = os.path.join(
                get_module_path("incubacloud"),
                "static", "src", "components", name, f"{name}.xml",
            )
            glued = []
            for parent in etree.parse(path).iter():
                kids = [k for k in parent if isinstance(k.tag, str)]
                for before, branch in zip(kids, kids[1:]):
                    gap = before.tail or ""
                    # A gap with something in it, or a space alone on
                    # the line, is kept.
                    if gap.strip() or "\n" not in gap:
                        continue
                    if branch.tag != "t" or any(
                        branch.get(a) is not None for a in
                        ("t-esc", "t-out", "t-call", "t-elif", "t-else")
                    ):
                        continue
                    if (branch.text or "")[:1].isalnum() and self._ends_in_a_word(before):
                        glued.append(branch.sourceline)
            with self.subTest(template=name):
                self.assertFalse(
                    glued,
                    f"{name}.xml, lines {glued}: the text opens with no "
                    f"space after a value, and draws glued to it",
                )

    def test_the_production_gate_asks_in_one_sentence(self):
        """"Type <name> to confirm:" was two terms around the name, and
        the first one, "Type", is also the noun of every type column:
        Spanish read "Tipo <name> para confirmar:". One term with the name
        as a placeholder lets the sentence be translated as a whole."""
        root = get_module_path("incubacloud")
        component = os.path.join(
            root, "static", "src", "components", "host_hardening_modal",
            "host_hardening_modal",
        )
        texts = [
            (t or "").strip() for el in etree.parse(f"{component}.xml").iter()
            for t in (el.text, el.tail)
        ]
        self.assertNotIn("Type", texts)
        self.assertNotIn("to confirm:", texts)
        with open(f"{component}.js", encoding="utf-8") as fh:
            self.assertIn('_t("Type %(host)s to confirm:"', fh.read())
        with open(os.path.join(root, "i18n", "es.po"), encoding="utf-8") as fh:
            self.assertIn(
                'msgid "Type %(host)s to confirm:"\n'
                'msgstr "Escriba %(host)s para confirmar:"',
                fh.read(),
            )


class TestRootIsDisabledUnderSocketActivation(TransactionCase):
    """2-nov-2026: on Debian 13 the reload killed sshd and the hardening of
    a host was reported failed, «root SSH preserved», with root off."""

    def test_the_socket_gets_a_restart_and_a_plain_daemon_a_reload(self):
        self.assertIn(
            "if systemctl is-active --quiet ssh.socket; then "
            "sudo systemctl restart ssh.service;", _SSHD_APPLY_COMMAND,
        )
        self.assertIn(
            "elif systemctl is-active --quiet ssh.service; then "
            "sudo systemctl reload ssh.service; fi", _SSHD_APPLY_COMMAND,
        )

    def _finalize(self, apply_status, failures=(), identity="uid=1000(incubacloud)"):
        """Run the last step against a connection whose daemon restart
        exits with *apply_status*; return its verdict and what it logged.

        *failures* are raised by the first calls to ``asyncssh.connect``,
        one each, before the connection opens; *identity* is what ``id``
        prints. The patched ``asyncssh.connect`` and ``asyncio.sleep``
        are left on ``self.connect`` and ``self.sleep``.
        """
        host = MagicMock(spec=type(self.env["cloud.host"]))
        host.name = "host-x"
        host.sudo.return_value.ssh_connect_kwargs.return_value = {"host": "10.0.0.5"}
        ex = object.__new__(HostHardeningExecutor)
        ex.env = self.env
        ex._hardened_user = "incubacloud"
        ex._new_port = 29336
        ex._host = lambda: host
        logged = []
        ex._sys = logged.append
        conn = MagicMock(spec=asyncssh.SSHClientConnection)
        answers = {
            "id": MagicMock(stdout=identity, exit_status=0, stderr=""),
            _SSHD_APPLY_COMMAND: MagicMock(stdout="", exit_status=apply_status,
                                           stderr="Cannot bind any address"),
        }
        conn.run = AsyncMock(side_effect=lambda cmd, check=False: answers.get(
            cmd, MagicMock(stdout="", exit_status=0, stderr="")))
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        with patch.object(
            asyncssh, "connect", side_effect=[*failures, cm],
        ) as self.connect, patch.object(
            asyncio, "sleep", new_callable=AsyncMock,
        ) as self.sleep:
            verdict = asyncio.run(ex._finalize_disable_root())
        return verdict, logged, conn

    def test_root_off_with_the_daemon_restarted_is_a_success(self):
        verdict, logged, conn = self._finalize(apply_status=0)
        self.assertTrue(verdict)
        self.assertFalse(logged)
        commands = [c.args[0] for c in conn.run.call_args_list]
        self.assertIn("PermitRootLogin no", commands[1])
        self.assertEqual(commands[2], _SSHD_APPLY_COMMAND)

    def test_a_daemon_that_does_not_restart_does_not_undo_the_hardening(self):
        verdict, logged, _conn = self._finalize(apply_status=1)
        self.assertTrue(verdict, "root is off in the file: never report it kept")
        self.assertTrue(any("Root login is disabled" in line for line in logged))


class TestTheNewPortGetsAFreshConnection(TransactionCase):
    """QA 3-nov-2026: the panel tried the new port once, 30 ms after core
    asked Hetzner to open it, and the hardening failed on a timeout."""

    _finalize = TestRootIsDisabledUnderSocketActivation._finalize

    def test_a_timeout_is_tried_again_on_a_new_connection(self):
        verdict, logged, _conn = self._finalize(0, failures=[TimeoutError()])
        self.assertTrue(verdict)
        self.assertEqual(self.connect.call_count, 2)
        self.sleep.assert_awaited_once_with(_FINALIZE_CONNECT_DELAYS[0])
        self.assertTrue(any("not reachable yet" in line for line in logged))

    def test_a_port_that_never_answers_fails_after_every_attempt(self):
        verdict, _logged, conn = self._finalize(0, failures=[
            TimeoutError(), ConnectionRefusedError(), OSError("unreachable"),
            TimeoutError(), TimeoutError(), TimeoutError(),
        ])
        self.assertFalse(verdict)
        self.assertEqual(self.connect.call_count, _FINALIZE_CONNECT_ATTEMPTS)
        self.assertEqual(
            [c.args[0] for c in self.sleep.await_args_list],
            list(_FINALIZE_CONNECT_DELAYS),
        )
        conn.run.assert_not_called()

    def test_the_attempts_cover_some_three_minutes(self):
        """QA 3-nov-2026: Hetzner still dropped the port two minutes after
        it was asked to open it; the waits grow, and each attempt gives up
        on the port sooner than the 30 s of a host's other connections."""
        self.assertEqual(_FINALIZE_CONNECT_DELAYS, (5, 10, 15, 20, 30))
        self.assertEqual(_FINALIZE_CONNECT_ATTEMPTS, 6)
        self.assertEqual(_FINALIZE_CONNECT_TIMEOUT, 20)
        span = (
            sum(_FINALIZE_CONNECT_DELAYS)
            + _FINALIZE_CONNECT_ATTEMPTS * _FINALIZE_CONNECT_TIMEOUT
        )
        self.assertGreaterEqual(span, 180)
        self.assertLessEqual(span, 240)
        self._finalize(0)
        kwargs = self.connect.call_args.kwargs
        self.assertEqual(kwargs["connect_timeout"], _FINALIZE_CONNECT_TIMEOUT)
        self.assertEqual(kwargs["port"], 29336)

    def test_a_refused_login_is_final_at_once(self):
        verdict, _logged, _conn = self._finalize(0, failures=[
            asyncssh.PermissionDenied("denied"),
        ])
        self.assertFalse(verdict)
        self.assertEqual(self.connect.call_count, 1)
        self.sleep.assert_not_awaited()

    def test_another_identity_is_final_and_leaves_root_alone(self):
        verdict, _logged, conn = self._finalize(0, identity="uid=0(root)")
        self.assertFalse(verdict)
        self.assertEqual(self.connect.call_count, 1)
        self.assertEqual([c.args[0] for c in conn.run.call_args_list], ["id"])
        self.sleep.assert_not_awaited()


class TestTheMovedPortOutlivesTheFailedJob(JobEndAssertions, TransactionCase):
    """A hardening that fails after moving sshd leaves the panel on the new port.

    The failed job's transaction is rolled back; what ``on_failure`` adopts
    (``_adopt_moved_ssh_port``) is written on its durable cursor, so it is
    still in the database once the runner ends the job, and a retry
    reaches the host where sshd listens. Read by SQL after the runner's
    ``env.clear()``, as ``test_executor_durable_writes`` explains.
    """

    def setUp(self):
        """A real host on port 22 with a trusted key, and its job."""
        super().setUp()
        self.registry_enter_test_mode()
        self.host, self.job = make_probe_job(self.env, name="moved")
        self.host.sudo().known_hosts_key = (
            "192.0.2.77 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMovedPortKey"
        )
        # The durable cursor reads the database, not this env's cache.
        self.env.flush_all()

    def test_the_new_port_is_in_the_database_after_the_failed_job(self):
        """The job fails after sshd moved; the port and the key's label stay."""
        ex = HostHardeningExecutor(self.job, self.host)
        ex._sys = lambda *a, **k: None
        ex._facts = {"ic_ssh_moved_port": "22345"}
        # Not Odoo's assertRaises: it rolls back a savepoint around its
        # block, and in test mode the hook's cursor rides on this test's
        # transaction, so that rollback would undo what the hook wrote.
        try:
            asyncio.run(ex._dispatch_outcome({ex._playbook: {"exit_status": 2}}))
        except RuntimeError as exc:
            error = str(exc)
        else:
            self.fail("the failed run did not fail the job")
        self.assertIn("listens on port 22345", error)
        self.end_job()
        self.assertEqual(self.stored(self.host, "port"), 22345)
        self.assertEqual(
            self.stored(self.host, "known_hosts_key"),
            "[192.0.2.77]:22345 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMovedPortKey",
        )


class _WorkerKilled(BaseException):
    """The panel's worker dying in the middle of a run (a restart)."""


class TestTheNextRunFindsWhereSshdMoved(JobEndAssertions, TransactionCase):
    """QA 17-dec-2026: a run cut off after moving sshd left the panel on 22.

    A Free panel that entered the trial took Starter while its free server
    was being hardened, and the plan's restart killed the run after sshd
    had moved (14:58), and on another day after the edge firewall had moved
    with it (17:24). Nothing of the move was recorded: queue_job ran the
    job again, which knocked on port 22 where nothing answered any more
    (rc=4), and every job of the server timed out on 22.
    """

    def setUp(self):
        """A real host on port 22 with a trusted key, its job, and sshd on 22."""
        super().setUp()
        self.registry_enter_test_mode()
        self.host, self.job = make_probe_job(self.env, name="cutoff")
        self.host.sudo().known_hosts_key = (
            "192.0.2.77 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAICutOffRunKey"
        )
        self.env.flush_all()
        #: The ports sshd greets on now.
        self.listening = {22}
        #: Per attempt: the port the playbook connects to and the one it
        #: is asked to move sshd to.
        self.attempts = []

    async def _open_connection(self, host, port, *args, **kwargs):
        """``asyncio.open_connection`` to the server: sshd greets where it listens."""
        if port not in self.listening:
            raise ConnectionRefusedError(f"nothing on {host}:{port}")
        reader = MagicMock(spec=asyncio.StreamReader)
        reader.readexactly.return_value = b"SSH-"
        return reader, MagicMock(spec=asyncio.StreamWriter)

    def _attempt(self, moves_sshd=True, listening=None):
        """Run one attempt of the job; the worker dies in its playbook.

        :param bool moves_sshd: whether sshd has moved by the time it dies
        :param set listening: the ports sshd greets on as the attempt
            starts; as left by the attempt before when None
        :return: the attempt's executor
        """
        if listening is not None:
            self.listening = listening
        ex = HostHardeningExecutor(self.job, self.host)
        ex._sys = lambda *a, **k: None
        ex._open_edge_firewall_port = AsyncMock(spec=ex._open_edge_firewall_port)

        def playbook(root, _semaphore_error):
            """Read what the playbook would be handed, move sshd, die."""
            inventory = yaml.safe_load(
                Path(root, "inventory", "hosts.yml").read_text(),
            )
            [hostvars] = inventory["all"]["hosts"].values()
            new_port = ex.get_extra_vars()["ic_ssh_port"]
            self.attempts.append((hostvars["ansible_port"], new_port))
            if moves_sshd:
                self.listening = {new_port}
            raise _WorkerKilled

        with patch.object(ansible_executor_module, "ansible_runner", object()), \
                patch.object(ex, "_run_playbook", side_effect=playbook), \
                patch("asyncio.open_connection", new=self._open_connection), \
                patch.object(asyncio, "sleep", new_callable=AsyncMock) as self.sleep, \
                contextlib.suppress(_WorkerKilled):
            asyncio.run(ex._async_entry())
        self.end_job()
        return ex

    def test_the_next_run_knocks_where_the_cut_off_run_moved_sshd(self):
        """The retry finds sshd on the moved port and takes it, edge first."""
        self._attempt()
        [(first_port, moved_to)] = self.attempts
        self.assertEqual(first_port, 22)
        self.assertNotEqual(moved_to, 22)

        retry = self._attempt()
        second_port, second_target = self.attempts[1]
        self.assertEqual(second_port, moved_to)
        self.assertEqual(second_target, moved_to)
        retry._open_edge_firewall_port.assert_awaited_once_with(moved_to)
        self.assertEqual(self.stored(self.host, "port"), moved_to)
        self.assertEqual(
            self.stored(self.host, "known_hosts_key"),
            f"[192.0.2.77]:{moved_to} ssh-ed25519 "
            "AAAAC3NzaC1lZDI1NTE5AAAAICutOffRunKey",
        )

    def test_sshd_still_on_its_port_keeps_the_panel_there(self):
        """Cut off before sshd moved: the retry stays on 22 and aims at the same port."""
        self._attempt(moves_sshd=False)
        retry = self._attempt(moves_sshd=False)
        [(first_port, moved_to), (second_port, second_target)] = self.attempts
        self.assertEqual((first_port, second_port), (22, 22))
        self.assertEqual(second_target, moved_to)
        retry._open_edge_firewall_port.assert_not_awaited()
        self.assertEqual(self.stored(self.host, "port"), 22)

    def test_sshd_on_neither_port_puts_the_edge_back(self):
        """Nothing greets on the noted port either: asked again after each
        wait of the edge, then the edge goes back to 22 and the panel stays
        there, with the note kept for the next run."""
        self._attempt()
        [(_port, moved_to)] = self.attempts
        retry = self._attempt(listening=set())
        self.assertEqual(self.attempts[1], (22, moved_to))
        self.assertEqual(
            [c.args[0] for c in retry._open_edge_firewall_port.await_args_list],
            [moved_to, 22],
        )
        self.assertEqual(
            [c.args[0] for c in self.sleep.await_args_list],
            list(_FINALIZE_CONNECT_DELAYS),
        )
        self.assertEqual(self.stored(self.host, "port"), 22)
        self.assertEqual(self.stored(self.host, "ssh_port_moving_to"), moved_to)

    def test_a_run_that_ends_well_forgets_the_other_port(self):
        """``on_success`` records the moved port and empties the note."""
        self._attempt()
        [(_port, moved_to)] = self.attempts
        ex = HostHardeningExecutor(self.job, self.host)
        ex._sys = lambda *a, **k: None
        ex._facts = {}
        with patch.object(HostHardeningExecutor, "_resolve_alert", autospec=True), \
                patch.object(
                    HostHardeningExecutor, "_open_edge_firewall_port",
                    autospec=True, return_value=None,
                ), \
                patch.object(
                    HostHardeningExecutor, "_finalize_disable_root",
                    autospec=True, return_value=True,
                ):
            asyncio.run(ex.on_success({}))
        self.assertEqual(self.host.port, moved_to)
        self.assertFalse(self.host.ssh_port_moving_to)


class TestAptLeavesTheServicesAlone(TransactionCase):
    """Every apt task of the agents' install has needrestart only list.

    Restarted by hand, cloud-init's hotplug hook (a oneshot unit fed by a
    FIFO) waits on the FIFO for good, and the apt run that restarted it
    waits with it: a Full Setup on Ubuntu 24.04 hung there until its
    3600 s (QA, 15-nov-2026). See ``scripts/full_setup_install.sh``.

    The hardening's apt task is left as it was: any line of its own would
    change the recipe's fingerprint and read every hardened server as
    behind, for a task that installs nothing there. The needrestart
    drop-in (``ic_needrestart_keep_hotplug``) covers it.
    """

    def _apt_tasks(self, playbook):
        """Return the ``ansible.builtin.apt`` tasks of *playbook*, blocks included.

        :param str playbook: the file name under ``ansible/playbooks``
        :rtype: list
        """
        import yaml

        path = os.path.join(
            get_module_path("incubacloud"), "ansible", "playbooks", playbook,
        )
        with open(path, encoding="utf-8") as fh:
            plays = yaml.safe_load(fh)
        found = []

        def walk(tasks):
            for task in tasks or []:
                if "ansible.builtin.apt" in task:
                    found.append(task)
                for key in ("block", "rescue", "always"):
                    walk(task.get(key))

        for play in plays:
            for key in ("pre_tasks", "tasks", "post_tasks", "handlers"):
                walk(play.get(key))
        return found

    def test_every_apt_task_has_needrestart_only_list(self):
        """The agents' install, both its apt tasks."""
        tasks = self._apt_tasks("host_observability.yml")
        self.assertEqual(len(tasks), 2)
        for task in tasks:
            with self.subTest(task=task.get("name")):
                self.assertEqual(
                    (task.get("environment") or {}).get("NEEDRESTART_MODE"), "l",
                )
