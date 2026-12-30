"""The methods only the panel's own code calls are marked as such."""

import json

from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged

GROUPS = {
    "portal": "base.group_portal",
    "no_role": "base.group_user",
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
    ("mail.template", "send_mail", [[0], 0]),
    ("mail.template", "send_mail_batch", [[0], [0]]),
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


@tagged("post_install", "-at_install")
class TestMailTemplateFromCode(TransactionCase):
    """The server's code sends a mail template as before."""

    def setUp(self):
        """Create a user of the least role and a template of its partner."""
        super().setUp()
        self.user = new_test_user(
            self.env, "mail_template_code", groups=GROUPS["stakeholder"],
        )
        self.template = self.env["mail.template"].create({
            "name": "From code",
            "model_id": self.env["ir.model"]._get_id("res.partner"),
            "subject": "Subject",
            "body_html": "<p>Body</p>",
            "email_to": "someone@example.com",
            "use_default_to": False,
        }).with_user(self.user)

    def test_send_mail(self):
        """One record, with values of the caller's on top of the template's."""
        mail_id = self.template.send_mail(
            self.user.partner_id.id, email_values={"subject": "Other"},
        )
        mail = self.env["mail.mail"].sudo().browse(mail_id)
        self.assertEqual(mail.subject, "Other")
        self.assertEqual(mail.email_to, "someone@example.com")
        self.assertEqual(mail.state, "outgoing")

    def test_send_mail_batch(self):
        """Several records, one mail each."""
        partners = self.user.partner_id | self.env.user.partner_id
        mails = self.template.sudo().send_mail_batch(partners.ids)
        self.assertEqual(len(mails), 2)
        self.assertEqual(set(mails.mapped("subject")), {"Subject"})
