"""The module subfolders of a repository line through the MCP (1.0.248).

``create_instance``, ``update_instance`` and ``get_instance`` take and give
``addons_paths`` on each repository; the line's check refuses a path Doodba
could not read.
"""
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import HttpCase

from odoo.addons.incubacloud.models.cloud_instance import CloudInstance

from .common import McpHttpMixin, McpUsersMixin, PanelFixtureMixin

_URL = "https://github.com/acme/filalagulla"
_EXT = {"path": "addons_external", "addons": "", "excludes": ""}


@tagged("post_install", "-at_install")
class TestToolsAddonsPaths(PanelFixtureMixin, McpUsersMixin, McpHttpMixin, HttpCase):
    """A developer of the project sets and reads a line's subfolders."""

    def setUp(self):
        """A developer of the project, and the repository on its lines."""
        super().setUp()
        self._resource_here()
        self._panel_fixture()
        developer = self._cloud_user("mcp-subfolders-dev", group="group_cloud_developer")
        self.project.member_ids = [(4, developer.id)]
        self.key = self._api_key(developer)
        self.env["cloud.project.repo"].with_context(
            skip_apply_requirements=True,
        ).create({"project_id": self.project.id, "url": _URL, "branch": "16.0"})
        self.line = self.env["cloud.instance.repo"].with_context(
            skip_apply_requirements=True,
        ).create({"instance_id": self.staging.id, "url": _URL, "branch": "16.0"})
        # The check of conflicts reads GitHub; its own tests cover it.
        patcher = patch.object(
            CloudInstance, "_check_addon_conflicts", autospec=True, return_value=[],
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _ok(self, name, args):
        """Call *name*; check it went through; return its answer."""
        result = self._call_tool(self.key, name, args)
        self.assertFalse(result["isError"], result["content"][-1]["text"][:500])
        return self._payload(result)

    def _repos(self, paths):
        """The staging's repositories, its line with *paths*."""
        return [{
            "id": self.line.id, "url": _URL, "branch": "16.0", "addons_paths": paths,
        }]

    def test_update_instance_writes_them_and_get_instance_reads_them(self):
        answer = self._ok("update_instance", {
            "instance_id": self.staging.id, "vals": {"repos": self._repos([_EXT])},
        })
        self.assertIn("repos", answer["changed"])
        self.assertEqual(self.line.addons_paths, [_EXT])
        read = self._ok("get_instance", {"instance_id": self.staging.id})
        self.assertEqual(read["repos"][0]["addons_paths"], [_EXT])

    def test_a_path_out_of_the_repository_is_refused(self):
        result = self._call_tool(self.key, "update_instance", {
            "instance_id": self.staging.id,
            "vals": {"repos": self._repos([{"path": "../etc"}])},
        })
        self.assertTrue(result["isError"])
        self.assertIn("is not valid", result["content"][-1]["text"])
        self.assertFalse(self.line.addons_paths)

    def test_create_instance_takes_them(self):
        self._ok("create_instance", {"vals": {
            "name": "mcp-subfolders",
            "project_id": self.project.id,
            "host_id": self.host.id,
            "environment": "staging",
            "repos": [{"url": _URL, "branch": "16.0", "addons_paths": [_EXT]}],
        }})
        created = self.env["cloud.instance"].search([("name", "=", "mcp-subfolders")])
        self.assertEqual(created.repo_ids.addons_paths, [_EXT])
