"""The address of a user's webhook is saved encrypted.

As the token and the signing secret beside it; the update rewrites the ones
stored before that.
"""
import importlib.util
from unittest.mock import patch

from odoo.modules.module import get_module_path
from odoo.tests.common import TransactionCase, new_test_user, tagged

from odoo.addons.incubacloud.models import password_utils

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

    def _update(self):
        """Run the step of the update, as an upgrade from 1.0.269 does."""
        path = (
            f"{get_module_path('incubacloud')}/migrations/1.0.270/post-migrate.py"
        )
        spec = importlib.util.spec_from_file_location("ic_post_1_0_270", path)
        step = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(step)
        step.migrate(self.env.cr, "1.0.269")
        self.env.invalidate_all()

    def test_it_is_saved_encrypted(self):
        self.user.cloud_webhook_url = _URL
        stored = self._stored()
        self.assertTrue(stored.startswith("enc:"), "it is stored as it is")
        self.assertFalse(_URL in stored)
        self.env.invalidate_all()
        self.assertEqual(self.user._get_cloud_webhook_url(), _URL)

    def test_one_stored_before_still_reads_and_is_left_as_it_is(self):
        """Until it is saved again, or the update rewrites it."""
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

    def test_the_update_encrypts_the_ones_stored(self):
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE res_users SET cloud_webhook_url = %s WHERE id = %s",
            (_URL, self.user.id),
        )
        self.env.invalidate_all()
        self._update()
        stored = self._stored()
        self.assertTrue(stored.startswith("enc:"), "it is still stored as it was")
        self.assertEqual(self.user._get_cloud_webhook_url(), _URL)
        # Once more changes nothing.
        self._update()
        self.assertTrue(self._stored() == stored, "it was encrypted again")

    def test_the_update_leaves_who_has_none(self):
        self._update()
        self.assertFalse(self._stored())
        self.assertFalse(self.user._get_cloud_webhook_url())

    def test_the_update_goes_on_without_a_key(self):
        """It leaves the address as it was, which still reads."""
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE res_users SET cloud_webhook_url = %s WHERE id = %s",
            (_URL, self.user.id),
        )
        self.env.invalidate_all()
        with patch.object(
            password_utils, "_get_fernet", autospec=True, return_value=None,
        ), self.assertLogs(password_utils._logger, "ERROR") as logs:
            self._update()
        self.assertFalse(_URL in "".join(logs.output), "the log shows it")
        self.assertTrue(self._stored() == _URL)
        self.assertEqual(self.user._get_cloud_webhook_url(), _URL)
