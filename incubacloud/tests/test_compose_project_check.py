"""A deploy and a rebuild first refuse another directory's compose project.

Two directories under one compose project name share its containers and
volumes: an ``up`` from the second adopts the first's database volume,
and a ``down --volumes`` from it removes it. The first step of both jobs,
``deploy.sh check-project``, stops them when the project already has
containers of another directory; its behaviour is covered by
``tests/shell/deploy.bats`` and ``tests/shell/common.bats``, its wiring
here.
"""
import shlex

from odoo.tests.common import BaseCase

from ..models.deploy_instance_executor import LABEL_CHECK_COMPOSE_PROJECT
from .test_executor_features import (
    _make_deploy_executor,
    _make_rebuild_executor,
)


class TestComposeProjectCheckStep(BaseCase):
    """The check is the first step of a deploy and of a rebuild."""

    def _assert_first_step_checks(self, cmds):
        """The plan's first step runs the check on the instance's own
        directory and project, and stops the run when it fails.

        :param list cmds: what ``get_commands`` returned
        """
        label, command, opts = cmds[0]
        self.assertEqual(label, LABEL_CHECK_COMPOSE_PROJECT)
        argv = shlex.split(command)
        self.assertTrue(argv[1].endswith("/deploy.sh"), argv[1])
        self.assertEqual(
            argv[2:], ["check-project", "~/projects/test-inst", "test_proj"],
        )
        self.assertTrue(opts["stop_on_failure"])

    def test_a_deploy_checks_before_its_teardown(self):
        """Before «Remove previous deploy if present», which runs ``down
        --volumes`` on whatever the project holds."""
        cmds = _make_deploy_executor().get_commands()
        self._assert_first_step_checks(cmds)
        self.assertEqual(cmds[1][0], "Remove previous deploy if present")

    def test_a_rebuild_checks_before_anything(self):
        """Its restart brings the project up with ``--remove-orphans``."""
        self._assert_first_step_checks(_make_rebuild_executor().get_commands())
