"""A user's own e-mail address, set from the panel (GitHub issue #14).

A self-hosted panel's Administrator has no address, and the panel had no
place to give it one: the test mail of a mail relay was refused and the
alerts reached nobody. The address now goes with the notification
preferences (``/cloud/save_user_preferences``, ``email``), and the panel
reads it back from them and from ``/cloud/get_config``.
"""
import json

from odoo.tests import tagged
from odoo.tests.common import HttpCase


@tagged('-at_install', 'post_install')
class TestOwnEmail(HttpCase):
    """Driven over real HTTP: who may set which address is the question."""

    def setUp(self):
        """An internal user without an address, and a second user."""
        super().setUp()
        self.user = self._make_user(
            'issue14-user', ['base.group_user', 'incubacloud.group_cloud_user'],
        )
        self.other = self._make_user(
            'issue14-other@example.org',
            ['base.group_user', 'incubacloud.group_cloud_user'],
        )

    def _make_user(self, login, groups):
        """Create a user with a known password for ``authenticate``.

        :param str login: login and password (same string, test-only)
        :param list groups: xml ids of the groups to grant
        :returns: the created ``res.users`` record, with no address
        """
        return self.env['res.users'].create({
            'name': login,
            'login': login,
            'password': login,
            'email': False,
            'group_ids': [(6, 0, [self.env.ref(g).id for g in groups])],
        })

    def _call(self, route, **params):
        """POST a JSON-RPC call to *route* on the current session.

        :param str route: the controller path
        :param params: its JSON-RPC params
        :returns: the decoded ``result`` payload
        """
        payload = {
            'jsonrpc': '2.0', 'method': 'call', 'id': 1, 'params': params,
        }
        return self.url_open(
            route,
            data=json.dumps(payload),
            headers={'Content-Type': 'application/json'},
        ).json().get('result')

    def _save(self, **params):
        """Save the preferences with the fields the panel always sends.

        :param params: the other fields of the request
        :returns: the route's answer
        """
        return self._call(
            '/cloud/save_user_preferences',
            cloud_notification_level='all',
            cloud_notification_mode='immediate',
            **params,
        )

    def test_a_user_sets_their_address_and_reads_it_back(self):
        """Saved on the caller, and read by the preferences and the config."""
        self.authenticate('issue14-user', 'issue14-user')
        self.assertEqual(self._call('/cloud/get_config')['user']['email'], '')
        self.assertEqual(self._call('/cloud/get_user_preferences')['email'], '')
        self.assertEqual(self._save(email='  me@example.org '), {'ok': True})
        self.user.invalidate_recordset()
        self.assertEqual(self.user.email, 'me@example.org')
        self.assertEqual(
            self._call('/cloud/get_user_preferences')['email'], 'me@example.org',
        )
        self.assertEqual(
            self._call('/cloud/get_config')['user']['email'], 'me@example.org',
        )
        # Nobody else's address moved.
        self.assertFalse(self.other.email)

    def test_an_address_left_out_stays_and_an_empty_one_is_removed(self):
        """Omitted means unchanged; an empty field removes it."""
        self.user.email = 'me@example.org'
        self.authenticate('issue14-user', 'issue14-user')
        self.assertEqual(self._save(), {'ok': True})
        self.user.invalidate_recordset()
        self.assertEqual(self.user.email, 'me@example.org')
        self.assertEqual(self._save(email=''), {'ok': True})
        self.user.invalidate_recordset()
        self.assertFalse(self.user.email)

    def test_an_address_that_is_no_mailbox_is_refused_and_nothing_saved(self):
        """The refusal names the field, and the rest of the form waits too."""
        self.authenticate('issue14-user', 'issue14-user')
        for typed in ('admin', 'me@localhost', 'a b@example.org', 42):
            answer = self._save(email=typed)
            self.assertFalse(answer['ok'], typed)
            self.assertEqual(answer['field'], 'email', typed)
        self.user.invalidate_recordset()
        self.assertFalse(self.user.email)
        self.assertNotEqual(self.user.cloud_notification_level, 'all')

    def test_another_user_s_login_is_refused_whatever_its_case(self):
        """No member passes for someone found by login or address alike."""
        self.authenticate('issue14-user', 'issue14-user')
        answer = self._save(email='Issue14-Other@Example.org')
        self.assertFalse(answer['ok'])
        self.assertEqual(answer['field'], 'email')
        self.other.active = False
        answer = self._save(email='ISSUE14-OTHER@example.org')
        self.assertFalse(answer['ok'], 'an archived user can come back')
        self.user.invalidate_recordset()
        self.assertFalse(self.user.email)

    def test_a_user_may_keep_their_own_login_as_their_address(self):
        """Their own login is no one else's."""
        self.authenticate('issue14-other@example.org', 'issue14-other@example.org')
        self.assertEqual(
            self._save(email='issue14-other@example.org'), {'ok': True},
        )
        self.other.invalidate_recordset()
        self.assertEqual(self.other.email, 'issue14-other@example.org')

    def test_a_portal_user_cannot_set_an_address_through_the_panel(self):
        """The panel is internal-only: a share user is turned away."""
        portal = self._make_user('issue14-portal', ['base.group_portal'])
        self.authenticate('issue14-portal', 'issue14-portal')
        answer = self._save(email='portal@example.org')
        self.assertFalse(answer['ok'])
        portal.invalidate_recordset()
        self.assertFalse(portal.email)
