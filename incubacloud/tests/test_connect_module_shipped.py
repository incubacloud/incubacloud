"""What a deploy ships of incubacloud_connect, for every series' image.

doodba compiles every addon of the image with the series' own Python:
2.7 on 7.0 to 10.0, 3.5 on 11.0 and 12.0. What reaches it from the panel
has to compile there, and the module's code has to import on the oldest
series it routes for (8.0, ``openerp``). The module's tests are the
panel's and stay behind (QA of the series, 7-nov-2026). CI compiles the
same copy with a real Python 2.7 and 3.5 (``connect-old-python``,
``tests/shell/compile_connect_module.py``); the checks here are what the
panel's own Python can tell.
"""
import ast
import asyncio
import os
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from odoo.tests.common import BaseCase

from odoo.addons.incubacloud.models import deploy_instance_executor as deploy
from odoo.addons.incubacloud.tests.test_executor_features import (
    _make_deploy_executor,
    _make_rebuild_executor,
)
from odoo.addons.incubacloud.tests.test_running_heads import _RunningCase

#: What Python 2.7 or 3.5 lack, as the module would import it.
_TOO_NEW_IMPORTS = {"pathlib", "secrets", "contextlib.suppress"}


def _python_files(root):
    """Every ``.py`` file under *root*, relative to it, sorted."""
    return sorted(
        os.path.relpath(os.path.join(folder, name), root)
        for folder, _dirs, files in os.walk(root)
        for name in files if name.endswith(".py")
    )


class TestTheConnectModuleTheInstancesGet(BaseCase):
    """The copy ``_ic_connect_for_instances`` hands the upload."""

    def test_it_is_the_module_without_its_tests_or_bytecode(self):
        with deploy._ic_connect_for_instances() as module:
            self.assertEqual(os.path.basename(module), "incubacloud_connect")
            files = _python_files(module)
            every = [
                os.path.relpath(os.path.join(folder, name), module)
                for folder, _dirs, names in os.walk(module) for name in names
            ]
        self.assertIn("controllers/connect.py", files)
        self.assertIn("__manifest__.py", files)
        self.assertIn("__openerp__.py", files)
        self.assertFalse([f for f in every if f.startswith("tests")], every)
        self.assertFalse([f for f in every if f.endswith(".pyc")], every)
        self.assertFalse(Path(module).exists(), "the copy goes with the block")

    def test_nothing_in_it_needs_a_python_newer_than_the_series(self):
        """No f-string (3.6) and no import Python 2.7 or 3.5 lacks."""
        with deploy._ic_connect_for_instances() as module:
            for rel in _python_files(module):
                source = Path(module, rel).read_text(encoding="utf-8")
                with self.subTest(file=rel):
                    nodes = list(ast.walk(ast.parse(source)))
                    self.assertFalse(
                        [n.lineno for n in nodes if isinstance(n, ast.JoinedStr)],
                    )
                    imported = set()
                    for node in nodes:
                        if isinstance(node, ast.Import):
                            imported |= {alias.name for alias in node.names}
                        elif isinstance(node, ast.ImportFrom) and node.module:
                            imported.add(node.module)
                            imported |= {
                                f"{node.module}.{alias.name}" for alias in node.names
                            }
                    self.assertFalse(imported & _TOO_NEW_IMPORTS, imported)

    def test_both_manifests_say_the_same(self):
        """8.0 and 9.0 read ``__openerp__.py`` alone; every later series the other."""
        def read(name):
            path = Path(deploy._IC_CONNECT_MODULE, name)
            return ast.literal_eval(path.read_text(encoding="utf-8"))

        self.assertEqual(read("__openerp__.py"), read("__manifest__.py"))


class TestAnInstanceGetsOnlyTheNewCopy(BaseCase):
    """A deploy or a rebuild replaces the module an instance already has.

    ``cp -r`` over the old copy would keep what the new one no longer
    ships: the ``tests/`` of an instance deployed before 7-nov-2026, and
    with it the f-strings Python 2.7 and 3.5 refuse to compile.
    """

    def test_the_old_copy_goes_before_the_new_one_lands(self):
        target = "~/projects/test-inst/odoo/custom/src/private/incubacloud_connect"
        for make in (_make_deploy_executor, _make_rebuild_executor):
            with self.subTest(executor=make.__name__):
                step = next(
                    c[1] for c in make().get_commands()
                    if c[0] == "Install incubacloud_connect"
                )
                self.assertIn(f"rm -rf {target} && cp -r ", step)


class TestTheInstanceKeepsWhichModuleItRuns(_RunningCase):
    """The panel says what entering as the administrator does only of an
    instance whose module does it: an instance keeps the module of its last
    deploy or rebuild (D-291)."""

    LABEL = "Install incubacloud_connect"

    def _shipped(self, version="1.0.4"):
        """What the step answers once it copied that *version*."""
        return {self.LABEL: {
            "exit_status": 0, "stdout": f"    'version': '{version}',\n",
        }}

    def test_the_step_says_the_version_it_copied(self):
        """Run by a shell, on a home of its own."""
        manifest = Path(deploy._IC_CONNECT_MODULE, "__manifest__.py")
        version = ast.literal_eval(manifest.read_text(encoding="utf-8"))["version"]
        for make in (_make_deploy_executor, _make_rebuild_executor):
            with (
                self.subTest(executor=make.__name__),
                tempfile.TemporaryDirectory() as home,
                deploy._ic_connect_for_instances() as module,
            ):
                ex = make(move_origin_host_id=False)
                stage = Path(home, "stage")
                stage.mkdir()
                ex._modules_stage_dir = lambda stage=stage: str(stage)
                subprocess.run(["cp", "-r", module, stage], check=True)
                step = dict(c[:2] for c in ex.get_commands())[self.LABEL]
                done = subprocess.run(
                    ["bash", "-c", step], env={**os.environ, "HOME": home},
                    capture_output=True, text=True, check=True,
                )
                self.assertEqual(
                    ex._shipped_connect_vals({self.LABEL: {
                        "exit_status": 0, "stdout": done.stdout,
                    }}),
                    {"connect_version": version},
                )

    def test_a_deploy_and_a_rebuild_keep_it(self):
        self.assertFalse(self.inst.connect_version)
        asyncio.run(self._executor("rebuild_instance").on_success(self._shipped("1.0.3")))
        self.assertEqual(self.inst.connect_version, "1.0.3")
        # Deployed again from draft, as after a failed deploy.
        for state in ("deleting", "draft", "deploying"):
            self.inst._transition(state)
        ex = self._executor("deploy_instance")
        with patch.object(type(self.host), "refresh_observability_labels", autospec=True):
            asyncio.run(ex.on_success(self._shipped()))
        self.assertEqual(self.inst.connect_version, "1.0.4")

    def test_a_run_that_does_not_say_it_leaves_what_was_kept(self):
        self.inst.connect_version = "1.0.3"
        ex = self._executor("rebuild_instance")
        for results in ({}, {self.LABEL: {"exit_status": 1, "stdout": ""}}):
            self.assertEqual(ex._shipped_connect_vals(results), {})

    def test_the_destination_of_a_move_does_not_change_it(self):
        """The origin runs until the cutover, and again after a rollback."""
        ex = _make_deploy_executor(move_origin_host_id=True)
        self.assertEqual(ex._shipped_connect_vals(self._shipped()), {})

    def test_when_the_administrator_may_set_a_password_from_the_preferences(self):
        """The preferences ask through the identity check from 16.0 on, and
        the module passes it from 1.0.4 on."""
        for version, series, expected in (
            ("1.0.4", "16.0", True), ("1.0.4", "18.0", True),
            ("1.0.4", "19.0", True), ("1.0.10", "20.0", True),
            ("1.0.3", "19.0", False), (False, "20.0", False),
            ("1.0.4", "15.0", False), ("1.0.4", "8.0", False),
        ):
            with self.subTest(version=version, series=series):
                inst = self.env["cloud.instance"].new({
                    "connect_version": version, "odoo_version": series,
                })
                self.assertIs(inst._connect_sets_own_password(), expected)
