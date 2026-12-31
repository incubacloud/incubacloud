"""``/ic/login`` opens a session of its own, whatever the browser brings.

The link of "Connect as user" may be opened in a browser that is logged
in as someone else. Odoo caches ``_compute_session_token`` by session id
alone, so a login that kept the browser's sid stored the token the
worker had cached for the previous user: the other workers computed the
right one and logged the session out (``SessionExpiredException``), and
the browser chose the sid of the new session (session fixation).
Clearing the registry cache stands for "the next request reaches
another worker".
"""
import json
import os
import secrets
import time
from pathlib import Path
from unittest.mock import patch

from odoo import http
from odoo.service import security
from odoo.tests import get_db_name, new_test_user, tagged
from odoo.tests.common import HttpCase
from odoo.tests.test_cursor import TestCursor

from odoo.addons.incubacloud_connect.controllers import connect


class _IcLoginCase(HttpCase):
    """Two users and the one-time links the panel writes."""

    def setUp(self):
        super().setUp()
        self.user_a = new_test_user(
            self.env, login='ic_login_a', groups='base.group_user',
        )
        self.user_b = new_test_user(
            self.env, login='ic_login_b', groups='base.group_user',
        )
        # ``auth='none'`` routes get a read-only cursor, and the route
        # opens a cursor of its own on the link's database: a separate
        # connection on an instance, refused between test cursors only.
        readonly_check = patch.object(
            TestCursor, '_check_cursor_readonly', autospec=True,
        )
        readonly_check.start()
        self.addCleanup(readonly_check.stop)

    def _link(self, uid):
        """Write a one-time token for *uid*, as the panel does.

        :param int uid: the user the link logs in.
        :returns: the URL of the link.
        :rtype: str
        """
        token = secrets.token_hex(16)
        token_dir = Path(connect._TOKEN_DIR)
        token_dir.mkdir(mode=0o700, exist_ok=True)
        path = token_dir / token
        path.write_text(json.dumps({
            'ts': time.time(), 'uid': uid, 'db': get_db_name(), 'by': 'test',
        }))
        os.chmod(path, 0o600)
        self.addCleanup(path.unlink, missing_ok=True)
        return f'/ic/login?t={token}'


@tagged('-at_install', 'post_install')
class TestIcLogin(_IcLoginCase):
    """The link logs its user in on a new sid, with a token for it."""

    def _open_link(self):
        """Open a link for B and return the sid the response hands out.

        :returns: the ``session_id`` cookie the response sets.
        :rtype: str
        """
        response = self.url_open(
            self._link(self.user_b.id), allow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)
        sid = response.cookies.get('session_id')
        self.assertTrue(sid, 'the login sets a session cookie')
        return sid

    def _assert_logged_in_as_b(self, sid):
        """Check that *sid* is B's session, valid on any worker.

        :param str sid: the session id the link handed out.
        """
        session = http.root.session_store.get(sid)
        self.assertEqual(session.uid, self.user_b.id)
        self.assertEqual(session.login, self.user_b.login)
        self.env.registry.clear_cache()
        self.assertTrue(
            security.check_session(session, self.env),
            'the session token is the one any worker computes for B',
        )
        # The next request, with the cookie the link set, is B's.
        self.env.registry.clear_cache()
        info = self.make_jsonrpc_request('/web/session/get_session_info')
        self.assertEqual(info['uid'], self.user_b.id)

    def test_a_session_of_another_user_is_not_reused(self):
        """Logged in as A, the link for B gives B a new sid.

        The session token of A's sid is in the registry cache, as on the
        worker that checked A's last request.
        """
        session_a = self.authenticate('ic_login_a', 'ic_login_a')
        old_sid = session_a.sid
        self.assertTrue(security.check_session(session_a, self.env))

        new_sid = self._open_link()

        self.assertNotEqual(new_sid, old_sid)
        old = http.root.session_store.get(old_sid)
        self.assertNotEqual(old.get('uid'), self.user_b.id)
        self.assertFalse(old.get('uid'), "A's session is gone, not B's")
        self._assert_logged_in_as_b(new_sid)

    def test_an_anonymous_session_is_not_reused(self):
        """A browser with a session nobody logged in gets a new sid."""
        anonymous = self.authenticate(None, None)

        new_sid = self._open_link()

        self.assertNotEqual(new_sid, anonymous.sid)
        self._assert_logged_in_as_b(new_sid)

    def test_a_browser_without_session(self):
        """A browser with no cookie at all is logged in as before.

        With no session cookie, Odoo picks the database only when there
        is a single one, as on an instance.
        """
        self.opener.cookies.clear()
        with patch.object(
            http, 'db_list', autospec=True, return_value=[get_db_name()],
        ):
            new_sid = self._open_link()
        self._assert_logged_in_as_b(new_sid)

    def test_the_session_takes_the_context_of_the_user_of_the_link(self):
        """Logged in as A in Spanish, the link for B gives B's own context.

        The session kept A's context (language, timezone, uid): B saw the
        panel in A's language and dates in A's timezone. It is now what
        Odoo's own login gives B: ``context_get`` as B.
        """
        self.env['res.lang']._activate_lang('es_ES')
        self.user_a.write({'lang': 'es_ES', 'tz': 'Europe/Madrid'})
        self.user_b.write({'lang': 'en_US', 'tz': 'America/New_York'})
        session_a = self.authenticate('ic_login_a', 'ic_login_a')
        self.assertEqual(session_a.context.get('lang'), 'es_ES')

        new_sid = self._open_link()

        session = http.root.session_store.get(new_sid)
        expected = dict(self.user_b.with_user(self.user_b).context_get())
        self.assertEqual(session.context, expected)
        self.assertEqual(session.context['lang'], 'en_US')
        self.assertEqual(session.context['tz'], 'America/New_York')
        self.assertEqual(session.context['uid'], self.user_b.id)
        self._assert_logged_in_as_b(new_sid)
        info = self.make_jsonrpc_request('/web/session/get_session_info')
        self.assertEqual(info['user_context']['lang'], 'en_US')
        self.assertEqual(info['user_context']['tz'], 'America/New_York')

    def test_the_context_is_the_one_odoo_s_login_gives(self):
        """The same as ``Session.finalize`` of this version stores."""
        self.user_b.write({'tz': 'Asia/Tokyo'})
        env_b = self.env(user=self.user_b)
        self.assertEqual(
            connect._user_context(env_b, self.user_b.id, None),
            dict(env_b['res.users'].context_get()),
        )

    def test_a_link_that_cannot_be_read_is_not_written_to_the_log(self):
        link = self._link(self.user_b.id)
        token = link.rpartition('=')[2]
        with patch.object(
            connect, '_take_token', autospec=True, side_effect=ValueError('cut'),
        ), self.assertLogs(connect._logger, 'WARNING') as logs:
            response = self.url_open(link, allow_redirects=False)
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(token, '\n'.join(logs.output))

    def test_the_link_still_works_once(self):
        """The fix keeps the token single-use."""
        self.authenticate(None, None)
        link = self._link(self.user_b.id)
        self.assertEqual(
            self.url_open(link, allow_redirects=False).status_code, 303,
        )
        self.assertEqual(
            self.url_open(link, allow_redirects=False).status_code, 400,
        )


@tagged('-at_install', 'post_install')
class TestTheAdministratorIsNotAskedAgain(_IcLoginCase):
    """Entering as Odoo's administrator counts as its identity just checked.

    Odoo asks for the current password before it changes one, unless it
    checked it in the last ten minutes (``check_identity``), and nobody
    knows the administrator's: the platform replaced it with a random one.
    The mark is the administrator's alone: with it, whoever enters as an
    employee could take that account over (decision D-291).
    """

    def setUp(self):
        super().setUp()
        self.administrator = self.env.ref('base.user_admin')

    def _enter(self, user):
        """Open a link for *user* in the same browser.

        :param user: the ``res.users`` the link logs in.
        :returns: the session the link leaves.
        """
        response = self.url_open(self._link(user.id), allow_redirects=False)
        self.assertEqual(response.status_code, 303)
        session = http.root.session_store.get(response.cookies['session_id'])
        self.assertEqual(session.uid, user.id)
        return session

    def _change_password_opens(self, user):
        """What «Change password» of *user*'s preferences opens.

        :param user: the ``res.users`` the browser's session is of.
        :returns: the model of the dialog: Odoo's identity check, or the
            new password's own.
        :rtype: str
        """
        return self.make_jsonrpc_request(
            '/web/dataset/call_button/res.users/preference_change_password',
            {'model': 'res.users', 'method': 'preference_change_password',
             'args': [[user.id]], 'kwargs': {}},
        )['res_model']

    def test_the_administrator_sets_a_password_without_the_current_one(self):
        before = time.time()
        session = self._enter(self.administrator)
        self.assertGreaterEqual(session['identity-check-last'], before)
        self.assertLessEqual(session['identity-check-last'], time.time())
        self.assertEqual(
            self._change_password_opens(self.administrator), 'change.password.own',
        )

    def test_each_entry_starts_the_ten_minutes_again(self):
        """Whatever the password is by then: there is nothing to check it with."""
        first = self._enter(self.administrator)['identity-check-last']
        self.administrator.password = 'one-of-its-own-2026'
        self.assertGreater(
            self._enter(self.administrator)['identity-check-last'], first,
        )

    def test_another_user_is_asked_as_ever(self):
        self.assertNotIn('identity-check-last', self._enter(self.user_b))
        self.assertEqual(
            self._change_password_opens(self.user_b), 'res.users.identitycheck',
        )

    def test_another_user_with_the_administrator_s_rights_is_asked_too(self):
        manager = new_test_user(
            self.env, login='ic_login_system',
            groups='base.group_user,base.group_system',
        )
        self.assertNotIn('identity-check-last', self._enter(manager))
        self.assertEqual(
            self._change_password_opens(manager), 'res.users.identitycheck',
        )

    def test_who_enters_next_in_that_browser_does_not_inherit_it(self):
        """The administrator first, then an employee, in the same session."""
        self.assertIn('identity-check-last', self._enter(self.administrator))
        session = self._enter(self.user_b)
        self.assertFalse([key for key in session if key.startswith('identity-check-')])
        self.assertEqual(
            self._change_password_opens(self.user_b), 'res.users.identitycheck',
        )

    def test_a_check_someone_else_passed_is_not_inherited(self):
        """A confirmed their own password by hand: it says nothing of B."""
        session = self.authenticate('ic_login_a', 'ic_login_a')
        session['identity-check-last'] = time.time()
        http.root.session_store.save(session)
        self.assertNotIn('identity-check-last', self._enter(self.user_b))

    def test_the_administrator_is_the_one_the_database_names(self):
        """By ``base.user_admin``, not by its id: a migrated database may
        have an employee as user 2."""
        cr = self.env.cr
        self.assertTrue(connect._is_odoo_administrator(cr, self.administrator.id))
        self.env['ir.model.data'].search([
            ('module', '=', 'base'), ('name', '=', 'user_admin'),
        ]).res_id = self.user_a.id
        self.env.flush_all()
        self.assertTrue(connect._is_odoo_administrator(cr, self.user_a.id))
        self.assertFalse(connect._is_odoo_administrator(cr, self.administrator.id))

    def test_up_to_11_the_administrator_is_the_root_user(self):
        """No ``base.user_admin`` there: ``base.user_root`` is a person's."""
        self.env['ir.model.data'].search([
            ('module', '=', 'base'), ('name', '=', 'user_admin'),
        ]).unlink()
        self.env.flush_all()
        cr, root = self.env.cr, self.env.ref('base.user_root')
        self.assertTrue(connect._is_odoo_administrator(cr, root.id))
        self.assertFalse(connect._is_odoo_administrator(cr, self.administrator.id))
