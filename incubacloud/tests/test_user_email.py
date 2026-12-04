"""The user's own e-mail address, as the panel reads it (GitHub issue #14).

A self-hosted panel's Administrator has no address: the test mail of a
mail relay was refused and the alerts reached nobody. The address is the
Odoo user's, set in Odoo's My Preferences; the panel does not edit it.
``/cloud/get_config`` serves it, with the link to those preferences, so
the header can warn when it is missing and say where to add it.
"""
import json

from odoo.tests import tagged
from odoo.tests.common import HttpCase

from odoo.addons.incubacloud.models.res_users_ext import ResUsers as CoreResUsers


@tagged('-at_install', 'post_install')
class TestOwnEmail(HttpCase):
    """Driven over real HTTP: the route the panel reads at start."""

    def setUp(self):
        """An internal panel user without an address."""
        super().setUp()
        self.user = self.env['res.users'].create({
            'name': 'issue14-user',
            'login': 'issue14-user',
            'password': 'issue14-user',
            'email': False,
            'groups_id': [(6, 0, [
                self.env.ref('base.group_user').id,
                self.env.ref('incubacloud.group_cloud_user').id,
            ])],
        })

    def _config(self):
        """Return ``/cloud/get_config``'s ``user`` part, as the test user.

        :returns: the decoded ``result['user']`` payload
        :rtype: dict
        """
        self.authenticate('issue14-user', 'issue14-user')
        payload = {'jsonrpc': '2.0', 'method': 'call', 'id': 1, 'params': {}}
        return self.url_open(
            '/cloud/get_config',
            data=json.dumps(payload),
            headers={'Content-Type': 'application/json'},
        ).json()['result']['user']

    def test_no_address_is_served_empty_with_the_preferences_link(self):
        """The route serves the link the user's layer gives, as it is.

        Core gives Odoo's My Preferences; a module above whose users never
        reach ``/odoo`` gives none, and then the route serves an empty
        ``preferences_url``.
        """
        user = self._config()
        self.assertEqual(user['email'], '')
        self.assertEqual(
            user['preferences_url'], self.user._cloud_preferences_url(),
        )
        self.assertIn(user['preferences_url'], (
            '', f'/odoo/action-base.action_res_users_my/{self.user.id}',
        ))

    def test_the_address_set_in_odoo_is_the_one_served(self):
        self.user.email = 'issue14@example.org'
        self.assertEqual(self._config()['email'], 'issue14@example.org')

    def test_the_link_opens_odoo_s_own_preferences_form(self):
        """The path is the one of the action Odoo's user menu opens."""
        action = self.env.ref('base.action_res_users_my')
        self.assertEqual(self.env['res.users'].action_get()['id'], action.id)
        # Core's own method, whatever layer overrides it where installed.
        self.assertEqual(
            CoreResUsers._cloud_preferences_url(self.user),
            f'/odoo/action-base.action_res_users_my/{self.user.id}',
        )
