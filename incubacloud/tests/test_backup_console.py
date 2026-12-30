"""The console of the ``backup`` service: its commands, or a shell.

An Administrator gets a shell, as in the other services. A Developer gets a
console with the service's own commands: the copies there are, and the files
of the last one.
"""
import os
import re
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

from odoo.http import Request
from odoo.tests.common import BaseCase, TransactionCase, new_test_user, tagged

from odoo.addons.incubacloud.controllers import _rate_limit, terminal
from odoo.addons.incubacloud.tests.test_terminal_session import core_session


class TestTheLimitedConsole(BaseCase):
    """The program itself, run by a real ``sh``."""

    VALUE = "made-up-value"

    def setUp(self):
        """A ``dup`` that says what it was asked for.

        The image's wrapper: ``duplicity`` with the options the copies are
        made with (``OPTIONS_EXTRA``). On S3 they put a prefix in the names
        of the files, and without them ``duplicity`` finds no copy.
        """
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tool = Path(tmp.name) / "dup"
        tool.write_text('#!/bin/sh\necho "ran: $*"\n')
        tool.chmod(0o755)
        self.dir = tmp.name

    def _type(self, *lines):
        """Type *lines* in the console and return what it writes."""
        done = subprocess.run(
            ["sh", "-c", core_session.LIMITED_CONSOLE, "sh", "only these"],
            input="".join(f"{line}\n" for line in lines), text=True,
            capture_output=True, timeout=20, cwd=self.dir,
            env={
                "PATH": f"{self.dir}:{os.environ['PATH']}",
                "DST": "file:///backups", "MADE_UP": self.VALUE,
            },
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout + done.stderr

    def test_it_lists_the_copies_and_their_files(self):
        self.assertIn(
            "ran: collection-status file:///backups", self._type("status"),
        )
        self.assertIn(
            "ran: list-current-files file:///backups", self._type("files"),
        )

    def test_it_runs_nothing_else(self):
        """Whatever is typed is compared, never run."""
        for line in (
            "env", "sh", "cat /proc/self/environ", "echo $MADE_UP",
            "status; env", "status\tenv", "$(env)", "`env`", "status && env",
            "files | env", "!env", "touch made", "*", "stat*", "\\",
        ):
            with self.subTest(line=line):
                said = self._type(line)
                self.assertIn("only these", said)
                self.assertFalse(self.VALUE in said, "the environment was shown")
                self.assertNotIn("ran:", said)
                self.assertEqual(os.listdir(self.dir), ["dup"])

    def test_it_ends_with_exit_and_with_the_input(self):
        self.assertNotIn("ran:", self._type("exit", "status"))
        self.assertNotIn("ran:", self._type())


@tagged("post_install", "-at_install")
class TestWhoGetsAShell(TransactionCase):
    """``/cloud/terminal/open`` says which console it opens."""

    def setUp(self):
        super().setUp()
        self.users = {
            role: new_test_user(
                self.env, login=f"backup_console_{role}",
                groups=f"base.group_user,incubacloud.group_cloud_{role}",
            )
            for role in ("developer", "manager")
        }
        project = self.env["cloud.project"].create({"name": "Backup console"})
        project.member_ids = [(4, user.id) for user in self.users.values()]
        host = self.env["cloud.host"].create({
            "name": "backup-console", "ip_address": "192.0.2.71", "user": "root",
            "wildcard_domain": "backup-console.example.com",
        })
        self.instance = self.env["cloud.instance"].create({
            "name": "bkconsole", "host_id": host.id, "environment": "staging",
            "project_id": project.id,
        })
        self.instance._transition("deployed")
        self.instance.sudo().write({
            "running": True, "compose_services": "odoo,db,backup",
        })
        self.startPatcher(patch.object(
            type(self.env["cloud.host"]), "ssh_connect_kwargs", autospec=True,
            return_value={"host": "192.0.2.71", "port": 22, "username": "root"},
        ))
        self.spawn = self.startPatcher(patch.object(
            terminal, "spawn_subprocess", autospec=True, return_value=(45678, 4242),
        ))

    @contextmanager
    def _as(self, user):
        """Bind ``request`` to *user* where the route reads it."""
        fake = MagicMock(spec=Request)
        fake.env = self.env(user=user)
        with patch.object(terminal, "request", fake), \
                patch.object(_rate_limit, "request", fake):
            yield

    def _open(self, role, service):
        """Open *service*'s console and return what its session is given.

        :return: the text of the limited console, and the banner's words
        :rtype: tuple
        """
        with self._as(self.users[role]):
            answer = terminal.TerminalController().terminal_open(
                self.instance.id, service=service,
            )
        self.assertTrue(answer["ok"], answer)
        config = self.spawn.call_args.kwargs["config"]
        banner = re.sub(r"\x1b\[[0-9;]*m", "", config["welcome_banner"])
        return config["limited_help"], banner

    def test_a_developer_s_backup_console_is_limited(self):
        limited, banner = self._open("developer", "backup")
        self.assertIn("status", limited)
        self.assertRegex(banner, r"\n +status\r")
        self.assertRegex(banner, r"\n +files\r")
        self.assertNotIn("dup", banner)

    def test_an_administrator_s_is_a_shell(self):
        limited, banner = self._open("manager", "backup")
        self.assertFalse(limited)
        self.assertRegex(banner, r'\n +dup collection-status "\$DST"\r')
        self.assertRegex(banner, r'\n +dup list-current-files "\$DST"\r')

    def test_the_other_services_are_shells(self):
        for service in ("odoo", "db"):
            with self.subTest(service=service):
                self.assertFalse(self._open("developer", service)[0])

    def test_the_banner_names_no_file_the_image_lacks(self):
        for role in self.users:
            with self.subTest(role=role):
                self.assertNotIn("/etc/backup.env", self._open(role, "backup")[1])
