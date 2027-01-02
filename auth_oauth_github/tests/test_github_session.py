"""The session a sign-in with GitHub opens, and the credential it leaves.

Odoo keeps the credential of each OAuth sign-in on the user and checks the
session against it. Here it is a value of the session's own: GitHub's token
is only used to read the account. These tests go through the real routes;
only GitHub's answers are made up.
"""
import html
import json
import re
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import requests

from odoo.tests.common import HttpCase, new_test_user, tagged

_MODULE = 'odoo.addons.auth_oauth_github.controllers.main'


def _response(payload):
    """Return a mocked ``requests.Response`` decoding to *payload*."""
    resp = MagicMock(spec=requests.Response)
    resp.json.return_value = payload
    resp.raise_for_status.return_value = None
    return resp


@tagged('post_install', '-at_install')
class TestGitHubSession(HttpCase):

    def setUp(self):
        """A GitHub provider, a user linked to it, and GitHub's answers."""
        super().setUp()
        self.provider = self.env['auth.oauth.provider'].create({
            'name': 'GitHub session test',
            'github_flow': True,
            'enabled': True,
            'client_id': 'github-session-test',
            'client_secret': 'csecret',
            'auth_endpoint': 'https://github.com/login/oauth/authorize',
            'validation_endpoint': 'https://api.github.com/user',
            'scope': 'read:user user:email',
            'body': 'GitHub session test',
        })
        self.user = new_test_user(
            self.env, login='octo-session@example.test',
            groups='base.group_user',
        )
        self.user.write({
            'oauth_provider_id': self.provider.id, 'oauth_uid': '424242',
        })
        self.given = []
        self.startPatcher(patch(
            f'{_MODULE}.requests.post', autospec=True, side_effect=self._token,
        ))
        self.startPatcher(patch(
            f'{_MODULE}.requests.get', autospec=True, side_effect=self._account,
        ))
        self._new_browser()

    def _token(self, *_args, **_kwargs):
        """Answer the exchange with a token of its own each time."""
        self.given.append(f'gho_made_up_{len(self.given)}')
        return _response({'access_token': self.given[-1]})

    def _account(self, url, **_kwargs):
        """Answer the account, or its addresses."""
        if url.endswith('/emails'):
            return _response([{
                'email': self.user.login, 'primary': True, 'verified': True,
            }])
        return _response({'id': 424242, 'login': 'octo-session'})

    def _new_browser(self):
        """Start as an anonymous visitor without cookies."""
        self.opener.cookies.clear()
        self.authenticate(None, None)

    def _sign_in(self):
        """Press the login page's GitHub button and come back from GitHub.

        :return: where the callback sends the visitor
        :rtype: str
        """
        page = self.url_open('/web/login').text
        links = [
            html.unescape(link) for link in re.findall(
                r'href="(https://github\.com/login/oauth/authorize[^"]+)"', page,
            ) if 'github-session-test' in link
        ]
        self.assertEqual(len(links), 1, "the login page must offer the provider")
        state = parse_qs(urlsplit(links[0]).query)['state'][0]
        response = self.url_open(
            '/auth_oauth/github/callback',
            params={'code': 'a-code', 'state': state}, allow_redirects=False,
        )
        self.env.invalidate_all()
        return response.headers['Location']

    def _signed_in(self):
        """Return the id of the user whose session this browser holds.

        :return: the id, or None when the session is refused
        """
        answer = self.url_open(
            '/web/session/get_session_info',
            data=json.dumps({'jsonrpc': '2.0', 'method': 'call', 'params': {}}),
            headers={'Content-Type': 'application/json'},
        ).json()
        return answer.get('result', {}).get('uid')

    def _stored(self):
        """Return what the database keeps of the user's last sign-in."""
        self.env.flush_all()
        self.env.cr.execute(
            'SELECT oauth_access_token FROM res_users WHERE id = %s',
            (self.user.id,),
        )
        return self.env.cr.fetchone()[0]

    def test_github_s_token_is_not_stored(self):
        """The sign-in works and what it leaves is worth nothing at GitHub."""
        self.assertNotIn('oauth_error', self._sign_in())
        self.assertEqual(self._signed_in(), self.user.id)
        self.assertEqual(len(self.given), 1)
        stored = self._stored()
        self.assertTrue(stored)
        self.assertFalse(stored in self.given, "GitHub's token was stored")
        self.assertGreaterEqual(len(stored), 32)

    def test_signing_in_again_gives_another_credential(self):
        self._sign_in()
        first = self._stored()
        self._new_browser()
        self.assertIsNone(self._signed_in())
        self.assertNotIn('oauth_error', self._sign_in())
        self.assertEqual(self._signed_in(), self.user.id)
        self.assertFalse(self._stored() == first, "the credential was repeated")

    def test_signing_out_ends_the_session(self):
        self._sign_in()
        self.assertEqual(self._signed_in(), self.user.id)
        self.url_open('/web/session/logout')
        self.assertIsNone(self._signed_in())

    def test_a_session_open_before_the_update_goes_on(self):
        """Whoever signed in when the token was stored stays signed in, and
        their next sign-in with GitHub takes its place.

        Odoo's session token is computed from the stored credential, so
        emptying it would sign them out: the update leaves it."""
        self.user.sudo().oauth_access_token = 'gho_made_up_before'
        self.env.flush_all()
        self.authenticate(self.user.login, self.user.login)
        self.assertEqual(self._signed_in(), self.user.id)
        self.user.sudo().oauth_access_token = False
        self.env.flush_all()
        self.assertIsNone(self._signed_in(), "emptying it closes the session")
        self.user.sudo().oauth_access_token = 'gho_made_up_before'
        self.env.flush_all()
        self._new_browser()
        self._sign_in()
        self.assertEqual(self._signed_in(), self.user.id)
        self.assertFalse(
            self._stored().startswith('gho_'), "GitHub's token is still stored",
        )
