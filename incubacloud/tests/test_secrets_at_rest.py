"""The address of a user's webhook is saved encrypted.

As the token and the signing secret beside it.
"""
from odoo.tests.common import TransactionCase, new_test_user, tagged

_URL = "https://hooks.example.com/services/made-up-credential"


@tagged("post_install", "-at_install")
class TestTheWebhookAddressAtRest(TransactionCase):

    def setUp(self):
        super().setUp()
        self.user = new_test_user(
            self.env, login="at_rest_webhook", groups="base.group_user",
        )

    def _stored(self):
        """Return the column as it is, past the field."""
        self.env.flush_all()
        self.env.cr.execute(
            "SELECT cloud_webhook_url FROM res_users WHERE id = %s", (self.user.id,),
        )
        return self.env.cr.fetchone()[0]

    def test_it_is_saved_encrypted(self):
        self.user.cloud_webhook_url = _URL
        stored = self._stored()
        self.assertTrue(stored.startswith("enc:"), "it is stored as it is")
        self.assertFalse(_URL in stored)
        self.env.invalidate_all()
        self.assertEqual(self.user._get_cloud_webhook_url(), _URL)

    def test_one_stored_before_still_reads_and_is_left_as_it_is(self):
        """Until it is saved again: the previous version still reads it, so
        a release can be left without the database's copy."""
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE res_users SET cloud_webhook_url = %s WHERE id = %s",
            (_URL, self.user.id),
        )
        self.env.invalidate_all()
        self.assertEqual(self.user._get_cloud_webhook_url(), _URL)
        self.user.cloud_webhook_secret = "made-up-signing-secret"
        self.assertTrue(self._stored() == _URL)
        self.user.cloud_webhook_url = f"{_URL}-2"
        self.assertTrue(self._stored().startswith("enc:"))
