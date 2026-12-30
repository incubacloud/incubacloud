"""The values of «Set system parameters» travel in a file, not in the command.

A command's text is in the host's process list while it runs and in
whatever logs the SSH session. ``tests/shell/deploy.bats`` covers the
script's side: what the file holds reaches psql's standard input.
"""
from odoo.tests.common import BaseCase

from ..models.deploy_instance_executor import DeployInstanceExecutor
from .test_admin_password import _FlowCase
from .test_executor_features import _make_rebuild_executor

LABEL = "Set system parameters"


def _step(executor):
    """The step's command and the files the executor queued for the host."""
    executor._private_queue = None
    commands = {command[0]: command[1] for command in executor.get_commands()}
    return commands[LABEL], executor._private_queue or {}


class _SystemParamsChecks:
    """What the step of a deploy and of a rebuild have in common."""

    def _check(self, executor, base_url):
        """The command names one queued file, which holds both values."""
        command, files = _step(executor)
        self.assertTrue(base_url.startswith("https://"), base_url)
        self.assertNotIn(base_url, command)
        self.assertNotIn("http://localhost:8069", command)
        named = [path for path in files if path in command]
        self.assertEqual(len(named), 1, command)
        sql = files[named[0]]
        self.assertIn(f"('web.base.url','{base_url}')", sql)
        self.assertIn("('report.url','http://localhost:8069')", sql)
        self.assertIn("ON CONFLICT (key) DO UPDATE", sql)


class TestDeploySystemParams(_SystemParamsChecks, _FlowCase):

    def test_the_command_names_a_file(self):
        executor = self._executor(DeployInstanceExecutor, "deploy_instance")
        self._check(executor, executor._base_url())

    def test_the_file_writes_both_parameters(self):
        """The SQL, run on this database, leaves the values as they are."""
        executor = self._executor(DeployInstanceExecutor, "deploy_instance")
        _command, files = _step(executor)
        (sql,) = [text for text in files.values() if "web.base.url" in text]
        self.env.flush_all()
        self.env.cr.execute(sql)
        self.env.cr.execute(
            "SELECT key, value FROM ir_config_parameter"
            " WHERE key IN ('web.base.url', 'report.url')",
        )
        self.assertEqual(dict(self.env.cr.fetchall()), {
            "web.base.url": executor._base_url(),
            "report.url": "http://localhost:8069",
        })


class TestRebuildSystemParams(_SystemParamsChecks, BaseCase):

    def test_the_command_names_a_file(self):
        executor = _make_rebuild_executor()
        self._check(executor, executor._base_url())
