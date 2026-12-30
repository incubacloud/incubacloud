"""The methods only the panel's own code calls are marked as such."""

import json
import xmlrpc.client  # nosec B411
from unittest.mock import patch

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
    ("cloud.rate.limit", "hit", ["internal", False, 1]),
    ("cloud.alert", "resolve_instance_alerts", [False]),
    ("cloud.host", "refresh_observability_labels", [[0]]),
    ("cloud.host", "get_transport", [[0]]),
    ("cloud.settings", "rotation_pending_count", [[]]),
    ("mail.template", "send_mail", [[0], 0]),
    ("mail.template", "send_mail_batch", [[0], [0]]),
)


@tagged("post_install", "-at_install")
class TestInternalMethods(HttpCase):
    """Asked by a user of each kind, through every route Odoo answers on."""

    def _json(self, path, params):
        """Return the error message of a JSON-RPC call, empty without one."""
        return self.url_open(
            path,
            data=json.dumps({
                "jsonrpc": "2.0", "method": "call", "id": 1, "params": params,
            }),
            headers={"Content-Type": "application/json"},
        ).json().get("error", {}).get("data", {}).get("message", "")

    def _answers(self, user, model, method, args):
        """Yield each route's name and what it says of the call.

        :param user: who asks, signed in already; the password is the login
        """
        yield "call_kw", self._json(f"/web/dataset/call_kw/{model}/{method}", {
            "model": model, "method": method, "args": args, "kwargs": {},
        })
        call = [self.env.cr.dbname, user.id, user.login, model, method, args]
        yield "jsonrpc", self._json("/jsonrpc", {
            "service": "object", "method": "execute_kw", "args": call,
        })
        try:
            self.xmlrpc_object.execute_kw(*call)
        except xmlrpc.client.Fault as fault:
            yield "xmlrpc", fault.faultString
        else:
            yield "xmlrpc", ""

    def _assert_private(self):
        """Check that every route answers that each method is private."""
        for role, groups in GROUPS.items():
            login = f"internal_{role}"
            user = self.env["res.users"].search([("login", "=", login)])
            user = user or new_test_user(self.env, login, groups=groups)
            self.authenticate(login, login)
            for model, method, args in INTERNAL:
                for route, said in self._answers(user, model, method, args):
                    with self.subTest(
                        role=role, method=f"{model}.{method}", route=route,
                    ):
                        self.assertIn(
                            f"Private methods (such as '{model}.{method}')", said,
                        )

    def test_internal_methods_are_private(self):
        """Odoo answers that the method is private, whatever the role."""
        self._assert_private()

    def test_an_override_without_the_mark_stays_private(self):
        """A layer that redefines them without the decorator opens nothing."""

        def overridden(_self, *_args, **_kwargs):
            """Stand for the redefinition of another module."""
            return True

        for model, method, _args in INTERNAL:
            # The registry's class is the last to define a method, as the
            # class of a module loaded later is.
            override = patch.object(type(self.env[model]), method, overridden)
            override.start()
            self.addCleanup(override.stop)
        self._assert_private()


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
