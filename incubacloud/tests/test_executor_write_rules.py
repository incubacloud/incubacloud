"""Core's executors follow the write rule, and the checker can tell.

The rule and why it exists are in ``executor_write_rules``. The second
class matters as much as the first: a checker that never fires passes
every repository, so it is fed code that breaks the rule on purpose.
"""
import ast
import textwrap
from pathlib import Path

from odoo.tests.common import BaseCase

from .executor_write_rules import (
    check,
    check_sources,
    executors_in,
    model_files,
)

_ADDON = Path(__file__).resolve().parent.parent

#: What stages a file on the panel's disk, or sends one from there: none of
#: it may come back into the relay between two servers (8-dec-2026).
_PANEL_DISK = frozenset({
    "tempfile", "mkstemp", "NamedTemporaryFile", "TemporaryDirectory",
    "gettempdir", "download_file", "upload_file", "write_bytes",
})


def relay_disk_uses(source):
    """Return what the ``from_host`` relay of *source* stages on the panel.

    The branch of ``before_execute`` taken for ``mode == 'from_host'``,
    which measures the archive, and ``_run_in_panel``, the step that sends
    it (16-dec-2026); every method of the class they call on ``self``,
    followed through the methods those call: each name of ``_PANEL_DISK``
    met there, with the method it is in.

    :param str source: the code of ``restore_instance_executor.py``
    :return: ``["<method>: <name>"]``, empty when the relay keeps off the
        panel's disk
    :rtype: list
    :raise AssertionError: when the branch or ``_run_in_panel`` is not
        found, so the check cannot pass by missing them
    """
    tree = ast.parse(source)
    methods = {
        node.name: node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    branch = next((
        node for node in ast.walk(methods["before_execute"])
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare)
        and isinstance(node.test.left, ast.Name)
        and node.test.left.id == "mode"
        and any(
            isinstance(c, ast.Constant) and c.value == "from_host"
            for c in node.test.comparators
        )
    ), None)
    assert branch is not None, "no from_host branch in before_execute"
    assert "_run_in_panel" in methods, "no _run_in_panel: where is the relay?"
    found, seen = [], {"_run_in_panel"}
    todo = [
        ("before_execute[from_host]", branch.body),
        ("_run_in_panel", methods["_run_in_panel"].body),
    ]
    while todo:
        where, body = todo.pop()
        for node in (n for stmt in body for n in ast.walk(stmt)):
            name = (
                node.id if isinstance(node, ast.Name)
                else node.attr if isinstance(node, ast.Attribute) else None
            )
            if name in _PANEL_DISK:
                found.append(f"{where}: {name}")
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "self"
                and node.attr in methods
                and node.attr not in seen
            ):
                seen.add(node.attr)
                todo.append((node.attr, methods[node.attr].body))
    return found


class TestCoreExecutorsFollowTheWriteRule(BaseCase):

    def test_there_are_executors_to_check(self):
        """The check found core's executors, so its silence means something."""
        self.assertIn(
            "DeployInstanceExecutor", executors_in(model_files(_ADDON)),
        )

    def test_no_executor_writes_in_the_jobs_transaction(self):
        """No core executor breaks the rule."""
        violations = check(model_files(_ADDON))
        self.assertEqual(violations, [], "\n" + "\n".join(violations))


class TestTheCheckerCatchesWhatItMust(BaseCase):

    _BASE = "class AbstractExecutor:\n    pass\n"

    def _violations(self, body, base="AbstractExecutor", context=None):
        """Return the violations of one probe executor whose methods are *body*."""
        source = f"class Probe({base}):\n" + textwrap.indent(
            textwrap.dedent(body), "    ",
        )
        return check_sources(
            {"abstract_executor.py": self._BASE, "probe.py": source},
            context=context,
        )

    def test_a_write_from_the_jobs_transaction(self):
        """A plain write in a job phase is flagged."""
        found = self._violations("""
            def before_execute(self, transport):
                self.env['cloud.instance'].browse(1).write({'x': 1})
        """)
        self.assertEqual(len(found), 1)
        self.assertIn("Probe.before_execute", found[0])

    def test_a_write_inside_a_durable_environment(self):
        """The same write inside _durable_env() is not."""
        self.assertEqual(self._violations("""
            def before_execute(self, transport):
                with self._durable_env() as env:
                    env['cloud.instance'].browse(1).write({'x': 1})
        """), [])

    def test_a_write_from_a_hook(self):
        """Hooks write on a durable cursor already."""
        self.assertEqual(self._violations("""
            async def on_success(self, results):
                self.env['cloud.instance'].browse(1).write({'x': 1})
        """), [])

    def test_an_enqueue_from_the_jobs_transaction(self):
        """Measured: the queue link of the new job is lost at the end."""
        self.assertEqual(len(self._violations("""
            def get_commands(self):
                self.env['cloud.job'].enqueue(1, 2, 'x')
                return []
        """)), 1)

    def test_a_cursor_of_its_own(self):
        """Opening a cursor outside the primitives is flagged."""
        found = self._violations("""
            def before_execute(self, transport):
                with self.job.env.registry.cursor() as cr:
                    pass
        """)
        self.assertTrue(any("opens its own cursor" in v for v in found))

    def test_a_hook_helper_called_outside_a_hook(self):
        """An allowed hook helper called from a job phase is flagged."""
        found = self._violations("""
            def _stamp_core_commit(self):
                self.env['cloud.instance'].browse(1).write({'x': 1})

            def before_execute(self, transport):
                self._stamp_core_commit()
        """)
        self.assertEqual(len(found), 1)
        self.assertIn("calls _stamp_core_commit()", found[0])

    def test_a_hook_helper_called_from_its_hook(self):
        """The same helper called from its hook is not."""
        self.assertEqual(self._violations("""
            def _stamp_core_commit(self):
                self.env['cloud.instance'].browse(1).write({'x': 1})

            async def on_success(self, results):
                self._stamp_core_commit()
        """), [])

    def test_the_filesystem_is_not_the_orm(self):
        """Path(...).unlink() is not a database write."""
        self.assertEqual(self._violations("""
            def before_execute(self, transport):
                Path('/tmp/x').unlink()
        """), [])

    def test_a_subclass_of_an_executor_from_another_repository(self):
        """How a layer on top is checked: core's classes resolve its bases."""
        context = {
            "deploy.py": "class DeployInstanceExecutor(AbstractExecutor):\n"
                         "    pass\n",
        }
        self.assertEqual(len(self._violations("""
            def before_execute(self, transport):
                self._inst().write({'x': 1})
        """, base="DeployInstanceExecutor", context=context)), 1)

    def test_a_class_that_is_not_an_executor(self):
        """Models outside the executor hierarchy are not checked."""
        self.assertEqual(self._violations("""
            def action(self):
                self.write({'x': 1})
        """, base="models.Model"), [])


class TestTheRelayKeepsOffThePanelsDisk(BaseCase):
    """An archive handed over on another server reaches this one through
    the panel's memory: through its disk, a few GB filled Odoo.sh's
    (8-dec-2026, ``[Errno 28]``)."""

    def test_the_from_host_relay_stages_nothing_on_the_panel(self):
        source = (_ADDON / "models" / "restore_instance_executor.py").read_text()
        found = relay_disk_uses(source)
        self.assertEqual(found, [], "\n" + "\n".join(found))

    def test_the_check_sees_a_temporary_file_one_call_away(self):
        """Fed the relay as it was, through a helper, the check fires."""
        found = relay_disk_uses(textwrap.dedent("""
            class RestoreInstanceExecutor:
                async def before_execute(self, transport):
                    mode = 'from_host'
                    if mode == 'from_job':
                        tempfile.mkstemp()
                    elif mode == 'from_host':
                        await self._fetch(transport)

                async def _fetch(self, transport):
                    fd, local = tempfile.mkstemp()
                    await transport.upload_file(local, '/x')

                async def _run_in_panel(self, transport, index, label, opts):
                    return None
        """))
        self.assertEqual(sorted(found), [
            "_fetch: mkstemp", "_fetch: tempfile", "_fetch: upload_file",
        ])

    def test_the_check_sees_a_temporary_file_in_the_relay_step(self):
        """The relay as a step of the plan (``_run_in_panel``), fed a
        temporary file two calls away: the check fires there too."""
        found = relay_disk_uses(textwrap.dedent("""
            class RestoreInstanceExecutor:
                async def before_execute(self, transport):
                    mode = 'from_host'
                    if mode == 'from_host':
                        await self._measure(transport)

                async def _measure(self, transport):
                    return None

                async def _run_in_panel(self, transport, index, label, opts):
                    return await self._relay_step(transport, index)

                async def _relay_step(self, transport, index):
                    return self._stage()

                def _stage(self):
                    return tempfile.NamedTemporaryFile()
        """))
        self.assertEqual(sorted(found), [
            "_stage: NamedTemporaryFile", "_stage: tempfile",
        ])


#: What staged a fetched backup on the panel's disk and read it whole into
#: memory (``tempfile``, ``mkstemp``, ``download_file``, ``read_bytes``),
#: or held a second, base64 copy of it (``b64encode``) (9-dec-2026).
_WHOLE_FETCH = frozenset({
    "tempfile", "mkstemp", "download_file", "read_bytes", "b64encode",
})

#: The code that fetches a backup or an export into the panel.
_FETCHES = (
    "backup_download_executor.py",
    "backup_download_neutralized_executor.py",
    "backup_create_executor.py",
    "export_instance_executor.py",
    "backup_delivery.py",
)


def whole_fetch_uses(source):
    """Return each name of ``_WHOLE_FETCH`` *source* uses, with its line.

    :param str source: Python code
    :return: ``["<line>: <name>"]``, empty when it uses none
    :rtype: list
    """
    found = []
    for node in ast.walk(ast.parse(source)):
        name = (
            node.id if isinstance(node, ast.Name)
            else node.attr if isinstance(node, ast.Attribute)
            else node.name if isinstance(node, ast.alias)
            else None
        )
        if name in _WHOLE_FETCH:
            found.append(f"{getattr(node, 'lineno', '?')}: {name}")
    return found


class TestTheBackupFetchesKeepOffThePanelsDisk(BaseCase):
    """A backup or an export fetched into the panel goes in pieces into the
    filestore (``BackupDeliveryMixin``): through a temporary file and
    memory it took three times its size, and Odoo.sh's disk ran out
    (``[Errno 28]``, 9-dec-2026)."""

    def test_the_fetches_stage_nothing_on_the_panel(self):
        for name in _FETCHES:
            with self.subTest(file=name):
                found = whole_fetch_uses((_ADDON / "models" / name).read_text())
                self.assertEqual(found, [], "\n" + "\n".join(found))

    def test_the_check_sees_the_old_fetch(self):
        """Fed the fetch as it was, the check fires."""
        found = whole_fetch_uses(textwrap.dedent("""
            import base64
            import tempfile

            async def fetch(transport, archive):
                fd, local = tempfile.mkstemp()
                await transport.download_file(archive, local)
                data = Path(local).read_bytes()
                return base64.b64encode(data)
        """))
        self.assertEqual(sorted(n.split(": ")[1] for n in found), [
            "b64encode", "download_file", "mkstemp", "read_bytes", "tempfile",
            "tempfile",
        ])
