"""A public repository lists its branches and modules without credentials.

The import dialog asks ``/cloud/get_repo_branches`` for the branch list.
That route tried the GitHub App and the PAT only, so a panel with neither
(every new customer's) answered "No GitHub credentials configured ... to
access private repositories" for a public repository, while the import
itself reads public repositories anonymously (8-oct-2026). The modules of
the branch then chosen answered "GitHub App is not configured" until they
were read as the branches are (1-jan-2027).
"""
import json
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import HttpCase

from odoo.addons.incubacloud.github.client import (
    GitHubAnonymousClient,
    GitHubAPIError,
    GitHubAppClient,
    GitHubPATClient,
)
from odoo.addons.incubacloud.github.credentials import GitHubAppCredentials

_URL = "https://github.com/example/odoo-addons"
_TREE = {"tree": [
    {"path": "mod_a/__manifest__.py"}, {"path": "extra/mod_b/__manifest__.py"},
]}


@tagged("-at_install", "post_install")
class TestBranchesOfAPublicRepository(HttpCase):

    def setUp(self):
        super().setUp()
        # No credentials at all, as on a new customer's panel.
        self.env["cloud.github.app"].sudo().search([]).unlink()
        self.env["cloud.settings"].sudo()._get().github_pat = False
        # A Project Manager, who imports: below, a repository no line names
        # is read as a public one only (10-nov-2026).
        self.env["res.users"].create({
            "name": "branches-pm",
            "login": "branches-pm",
            "password": "branches-pm",
            "group_ids": [(6, 0, [
                self.env.ref("base.group_user").id,
                self.env.ref("incubacloud.group_cloud_project_manager").id,
            ])],
        })
        self.authenticate("branches-pm", "branches-pm")

    def _call(self, route, **params):
        """POST *route* for the test repository and return its result."""
        payload = {
            "jsonrpc": "2.0", "method": "call", "id": 1,
            "params": {"url": _URL} | params,
        }
        return self.url_open(
            route,
            data=json.dumps(payload),
            headers={"Content-Type": "application/json"},
        ).json()["result"]

    def _branches(self):
        """POST ``/cloud/get_repo_branches`` for the test repository."""
        return self._call("/cloud/get_repo_branches")

    def _modules(self):
        """POST ``/cloud/get_repo_modules`` for its branch 19.0."""
        return self._call("/cloud/get_repo_modules", branch="19.0")

    def test_a_public_repository_lists_its_branches_anonymously(self):
        with patch.object(
            GitHubAnonymousClient, "get",
            return_value=[{"name": "19.0"}, {"name": "feature-x"}],
        ) as get:
            answer = self._branches()
        self.assertEqual(answer, {"ok": True, "branches": ["19.0", "feature-x"]})
        self.assertIn("/repos/example/odoo-addons/branches", get.call_args.args[0])

    def test_a_private_repository_still_asks_for_credentials(self):
        with patch.object(
            GitHubAnonymousClient, "get",
            side_effect=GitHubAPIError(404, "Not Found"),
        ):
            answer = self._branches()
        self.assertFalse(answer["ok"])
        self.assertIn("No GitHub credentials configured", answer["error"])

    def test_a_public_repository_lists_its_modules_anonymously(self):
        with patch.object(
            GitHubAnonymousClient, "get", autospec=True, return_value=_TREE,
        ) as get:
            answer = self._modules()
        self.assertEqual(answer, {
            "ok": True, "modules": ["mod_a"], "subdirs": {"extra": ["mod_b"]},
        })
        get.assert_called_once()
        self.assertIn(
            "/repos/example/odoo-addons/git/trees/19.0", get.call_args.args[1],
        )

    def test_the_modules_of_a_private_repository_ask_for_credentials(self):
        """With the same words as its branches, and no module."""
        with patch.object(
            GitHubAnonymousClient, "get", autospec=True,
            side_effect=GitHubAPIError(404, "Not Found"),
        ):
            branches, modules = self._branches(), self._modules()
        self.assertFalse(modules["ok"])
        self.assertEqual(modules["modules"], [])
        self.assertEqual(modules["error"], branches["error"])

    def test_the_modules_are_read_with_the_credential_of_the_branches(self):
        """The App first, then the token; the first that reads it is the last."""
        Service = type(self.env["cloud.github.credential.service"])
        missing = GitHubAPIError(404, "Not Found")
        for app_answer, asked in ((_TREE, (1, 0, 0)), (missing, (1, 1, 0))):
            with self.subTest(asked=asked), patch.object(
                Service, "get_credentials", autospec=True,
                return_value=GitHubAppCredentials("1", "2", "key"),
            ), patch.object(
                Service, "get_pat", autospec=True, return_value="ghp_test",
            ), patch.object(
                GitHubAppClient, "get", autospec=True, side_effect=[app_answer],
            ) as app, patch.object(
                GitHubPATClient, "get", autospec=True, return_value=_TREE,
            ) as pat, patch.object(
                GitHubAnonymousClient, "get", autospec=True,
            ) as anonymous:
                answer = self._modules()
                self.assertEqual(answer["modules"], ["mod_a"])
                self.assertEqual(
                    (app.call_count, pat.call_count, anonymous.call_count),
                    asked,
                )
