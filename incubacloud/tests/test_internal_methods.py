"""The methods only the panel's own code calls are marked as such."""

from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged

from odoo.addons.incubacloud.tests._access import AskedByEachRole, declared_calls


@tagged("post_install", "-at_install")
class TestInternalMethods(AskedByEachRole, HttpCase):
    """Asked through the web client's route, by a user of each kind."""

    def _asked(self):
        """Core's own methods.

        Those of a module built on core need records only that module
        makes: its own class asks about them, with core's.
        """
        return declared_calls(self.env, ["incubacloud"])


@tagged("post_install", "-at_install")
class TestMailTemplateFromCode(TransactionCase):
    """The server's code sends a mail template as before."""

    def setUp(self):
        """Create a user of the least role and a template of its partner."""
        super().setUp()
        self.user = new_test_user(
            self.env, "mail_template_code", groups="base.group_user,incubacloud.group_cloud_user",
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
