"""The methods only the panel's own code calls are marked as such."""

import json

from odoo.tests import HttpCase, new_test_user, tagged

GROUPS = {
    "portal": "base.group_portal",
    "stakeholder": "base.group_user,incubacloud.group_cloud_user",
    "consultant": "base.group_user,incubacloud.group_cloud_consultant",
    "project_manager": "base.group_user,incubacloud.group_cloud_project_manager",
    "developer": "base.group_user,incubacloud.group_cloud_developer",
    "manager": "base.group_user,incubacloud.group_cloud_manager",
}

#: (model, method, arguments): each one is called by the server's code only.
INTERNAL = (
    ("cloud.rate.limit", "hit", ["internal", None, 1]),
    ("cloud.alert", "resolve_instance_alerts", [False]),
    ("cloud.host", "refresh_observability_labels", [[0]]),
    ("cloud.host", "get_transport", [[0]]),
    ("cloud.settings", "rotation_pending_count", [[]]),
)


@tagged("post_install", "-at_install")
class TestInternalMethods(HttpCase):
    """Asked through the web client's route, by a user of each kind."""

    def _answer(self, model, method, args):
        """Return the JSON-RPC answer of the signed-in user's call."""
        return self.url_open(
            f"/web/dataset/call_kw/{model}/{method}",
            data=json.dumps({
                "jsonrpc": "2.0", "method": "call", "id": 1,
                "params": {
                    "model": model, "method": method, "args": args, "kwargs": {},
                },
            }),
            headers={"Content-Type": "application/json"},
        ).json()

    def test_internal_methods_are_private(self):
        """Odoo answers that the method is private, whatever the role."""
        for role, groups in GROUPS.items():
            login = f"internal_{role}"
            new_test_user(self.env, login, groups=groups)
            self.authenticate(login, login)
            for model, method, args in INTERNAL:
                with self.subTest(role=role, method=f"{model}.{method}"):
                    error = self._answer(model, method, args).get("error", {})
                    self.assertIn(
                        f"Private methods (such as '{model}.{method}')",
                        error.get("data", {}).get("message", ""),
                    )
