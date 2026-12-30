"""Tests for the connect-as hardening (Imprescindible #4).

Connect-as used to be a flat Stakeholder+ action: any cloud role could
impersonate any user of any instance, production and instance admins
included, with no throttle. The agreed shape gates it by environment:

                   | Staging      | Production
    normal         | Stakeholder+ | Developer+
    instance admin | Stakeholder+ | Manager

Both routes are additionally rate-limited per panel user and per
instance, and the token carries the panel login so the instance can log
who opened the session.

``run_async`` is patched throughout so no SSH connection is ever
attempted; the point of most assertions is precisely that the guard
short-circuits *before* reaching the remote host.
"""
import asyncio
import contextlib
import io
import json
import shlex
import tempfile
from contextlib import ExitStack, contextmanager
from unittest.mock import MagicMock, patch

import asyncssh
import psycopg2
import psycopg2.extensions

from odoo.exceptions import AccessError
from odoo.http import Request

from odoo.addons.incubacloud.controllers import _rate_limit as rate_limit_mod
from odoo.addons.incubacloud.controllers import connect as connect_ctl

from .test_cloud_security import CloudSecurityBase


class ConnectAsBase(CloudSecurityBase):
    """Shared fixtures: one project, one host, one instance per env."""

    def setUp(self):
        super().setUp()
        self.project = self._create_project(name='connect-proj')
        self.host = self.env['cloud.host'].create({
            'name': 'connect-host',
            'ip_address': '10.0.0.20',
            'port': 22,
            'user': 'root',
            'login_type': 'ssh_key',
            'wildcard_domain': 'connect.example.com',
        })

    def _request_for(self, user, **ctx):
        """Return a spec'd request mock bound to *user*'s environment."""
        req = MagicMock(spec=Request)
        req.env = self.env(user=user, context=self.env.context | ctx)
        return req

    @contextmanager
    def _as(self, user, **ctx):
        """Run the block with the controller's request bound to *user*.

        Both the module-level alias and ``odoo.http.request`` are
        patched: the endpoints read the alias, while ``_()`` and
        ``http.Controller.env`` resolve the global one.
        """
        req = self._request_for(user, **ctx)
        with ExitStack() as stack:
            stack.enter_context(patch.object(connect_ctl, 'request', req))
            # The shared rate-limit gate reads its own module alias.
            stack.enter_context(patch.object(rate_limit_mod, 'request', req))
            stack.enter_context(patch('odoo.http.request', req))
            yield req

    def _instance(self, environment):
        return self._create_instance(
            self.project, environment=environment,
            host_id=self.host.id,
            state='deployed',
            running=True,
            domain=f'{environment}.connect.example.com',
        )


# ── 1. The gate itself ──────────────────────────────────────────────────


class TestConnectAsGate(ConnectAsBase):
    """The matrix agreed in the decision log, checked on the mixin."""

    def setUp(self):
        super().setUp()
        self.staging = self._instance('staging')
        self.production = self._instance('production')

    def _check(self, user, instance, target_is_admin):
        """Run the gate as *user*; return True when it allows."""
        mixin = self.env['cloud.security.mixin'].with_user(user)
        try:
            mixin._check_can_connect_as_user(
                instance=instance, target_is_admin=target_is_admin,
            )
        except AccessError:
            return False
        return True

    def test_staging_allows_stakeholder_for_normal_user(self):
        user = self._create_user('ca_stake_a', 'group_cloud_user')
        self.assertTrue(self._check(user, self.staging, False))

    def test_staging_allows_stakeholder_for_instance_admin(self):
        # The owner's own use case: a client watching their staging.
        user = self._create_user('ca_stake_b', 'group_cloud_user')
        self.assertTrue(self._check(user, self.staging, True))

    def test_production_denies_stakeholder_for_normal_user(self):
        user = self._create_user('ca_stake_c', 'group_cloud_user')
        self.assertFalse(self._check(user, self.production, False))

    def test_production_denies_stakeholder_for_instance_admin(self):
        user = self._create_user('ca_stake_d', 'group_cloud_user')
        self.assertFalse(self._check(user, self.production, True))

    def test_production_allows_developer_for_normal_user(self):
        user = self._create_user('ca_dev_a', 'group_cloud_developer')
        self.assertTrue(self._check(user, self.production, False))

    def test_production_denies_developer_for_instance_admin(self):
        # The one combination that needs the top role.
        user = self._create_user('ca_dev_b', 'group_cloud_developer')
        self.assertFalse(self._check(user, self.production, True))

    def test_production_allows_manager_for_normal_user(self):
        user = self._create_user('ca_mgr_a', 'group_cloud_manager')
        self.assertTrue(self._check(user, self.production, False))

    def test_production_allows_manager_for_instance_admin(self):
        user = self._create_user('ca_mgr_b', 'group_cloud_manager')
        self.assertTrue(self._check(user, self.production, True))

    def test_no_instance_keeps_the_legacy_stakeholder_floor(self):
        """Callers that do not resolve an instance are unaffected."""
        user = self._create_user('ca_stake_e', 'group_cloud_user')
        mixin = self.env['cloud.security.mixin'].with_user(user)
        mixin._check_can_connect_as_user()  # must not raise

    def test_permissions_payload_exposes_the_three_flags(self):
        dev = self._create_user('ca_dev_c', 'group_cloud_developer')
        perms = self.env['cloud.security.mixin'].with_user(
            dev,
        )._get_user_permissions()
        self.assertTrue(perms['can_connect_as'])
        self.assertTrue(perms['can_connect_production'])
        self.assertFalse(perms['can_connect_production_admin'])


# ── 2. The routes ───────────────────────────────────────────────────────


class TestConnectAsRoutes(ConnectAsBase):
    """The controller must apply the gate before touching the host."""

    def setUp(self):
        super().setUp()
        self.staging = self._instance('staging')
        self.production = self._instance('production')
        self.controller = connect_ctl.InstanceConnectController()

    def _member(self, login, group):
        """Create a user in *group* who can see the fixture project."""
        user = self._create_user(login, group)
        self.project.member_ids = [(4, user.id)]
        return user

    def test_get_users_denied_on_production_for_stakeholder(self):
        user = self._member('cr_stake_a', 'group_cloud_user')
        with self._as(user), \
             patch.object(connect_ctl, 'run_async', autospec=True) as run:
            with self.assertRaises(AccessError):
                self.controller.get_instance_users(self.production.id)
        run.assert_not_called()

    def test_get_users_allowed_on_staging_for_stakeholder(self):
        user = self._member('cr_stake_b', 'group_cloud_user')
        with self._as(user), \
             patch.object(
                 connect_ctl, 'run_async', autospec=True,
                 return_value={'ok': True, 'users': []},
             ) as run:
            result = self.controller.get_instance_users(self.staging.id)
        self.assertTrue(result['ok'])
        run.assert_called_once()

    def test_prepare_connect_denied_on_production_for_stakeholder(self):
        user = self._member('cr_stake_c', 'group_cloud_user')
        with self._as(user), \
             patch.object(connect_ctl, 'run_async', autospec=True) as run:
            with self.assertRaises(AccessError):
                self.controller.prepare_instance_connect(
                    self.production.id, 2,
                )
        run.assert_not_called()

    def test_prepare_connect_on_production_forbids_admin_via_script(self):
        """A Developer reaches the instance, but with allow_admin False.

        The refusal is decided inside the instance's database — the panel
        never trusts a client-supplied "this user is not an admin".
        """
        user = self._member('cr_dev_a', 'group_cloud_developer')
        script = MagicMock(spec=str)
        script.format.return_value = 'pass'
        with self._as(user), \
             patch.object(connect_ctl, '_INJECT_SESSION_SCRIPT', script), \
             patch.object(
                 connect_ctl, 'run_async', autospec=True,
                 return_value={'ok': False, 'is_admin': True,
                               'error': 'nope'},
             ):
            result = self.controller.prepare_instance_connect(
                self.production.id, 2,
            )
        self.assertFalse(result['ok'])
        self.assertFalse(script.format.call_args.kwargs['allow_admin'])

    def test_prepare_connect_on_production_allows_admin_for_manager(self):
        user = self._member('cr_mgr_b', 'group_cloud_manager')
        script = MagicMock(spec=str)
        script.format.return_value = 'pass'
        with self._as(user), \
             patch.object(connect_ctl, '_INJECT_SESSION_SCRIPT', script), \
             patch.object(
                 connect_ctl, 'run_async', autospec=True,
                 return_value={'ok': True, 'token': 'a' * 32},
             ):
            result = self.controller.prepare_instance_connect(
                self.production.id, 2, user_name='Mitchell',
            )
        self.assertTrue(result['ok'])
        kwargs = script.format.call_args.kwargs
        self.assertTrue(kwargs['allow_admin'])
        self.assertEqual(kwargs['by'], user.login)

    def test_prepare_connect_invalid_user_id_is_rejected(self):
        user = self._member('cr_mgr_a', 'group_cloud_manager')
        with self._as(user), \
             patch.object(connect_ctl, 'run_async', autospec=True) as run:
            result = self.controller.prepare_instance_connect(
                self.staging.id, 0,
            )
        self.assertFalse(result['ok'])
        run.assert_not_called()

    def test_connect_as_is_audited_with_the_environment(self):
        user = self._member('cr_mgr_c', 'group_cloud_manager')
        with self._as(user), \
             patch.object(
                 connect_ctl, 'run_async', autospec=True,
                 return_value={
                     'ok': True, 'token': 'b' * 32,
                     'name': 'Marc Demo', 'login': 'demo',
                 },
             ):
            self.controller.prepare_instance_connect(
                self.production.id, 5, user_name='Mitchell',
            )
        log = self.env['cloud.audit.log'].sudo().search([
            ('action', '=', 'Connect as user'),
            ('instance_id', '=', self.production.id),
        ], limit=1)
        self.assertTrue(log)
        self.assertEqual(log.details, 'Marc Demo (demo, id 5) [production]')


# ── 3. Rate limiting ────────────────────────────────────────────────────


class TestConnectAsRateLimit(ConnectAsBase):
    """Both caps must short-circuit before any SSH work."""

    def setUp(self):
        super().setUp()
        self.staging = self._instance('staging')
        self.controller = connect_ctl.InstanceConnectController()
        self.user = self._create_user('cl_mgr_a', 'group_cloud_manager')
        self.project.member_ids = [(4, self.user.id)]
        settings = self.env['cloud.settings'].sudo()._get()
        settings.write({
            'rate_limit_connect_user_per_min': 2,
            'rate_limit_connect_per_min': 50,
        })

    def test_user_cap_blocks_the_call_over_the_window(self):
        with self._as(self.user, force_rate_limit=True), \
             patch.object(
                 connect_ctl, 'run_async', autospec=True,
                 return_value={'ok': True, 'users': []},
             ) as run:
            for _ in range(2):
                self.assertTrue(
                    self.controller.get_instance_users(self.staging.id)['ok'],
                )
            blocked = self.controller.get_instance_users(self.staging.id)
        self.assertFalse(blocked['ok'])
        self.assertIn('Too many', blocked['error'])
        # The throttled call never reached the host.
        self.assertEqual(run.call_count, 2)

    def test_instance_cap_blocks_across_users(self):
        other = self._create_user('cl_mgr_b', 'group_cloud_manager')
        self.project.member_ids = [(4, other.id)]
        settings = self.env['cloud.settings'].sudo()._get()
        settings.write({
            'rate_limit_connect_user_per_min': 50,
            'rate_limit_connect_per_min': 1,
        })
        with patch.object(
            connect_ctl, 'run_async', autospec=True,
            return_value={'ok': True, 'users': []},
        ):
            with self._as(self.user, force_rate_limit=True):
                self.assertTrue(
                    self.controller.get_instance_users(self.staging.id)['ok'],
                )
            with self._as(other, force_rate_limit=True):
                blocked = self.controller.get_instance_users(self.staging.id)
        self.assertFalse(blocked['ok'])
        self.assertIn('this instance', blocked['error'])


# ── 4. The scripts sent to the instance ─────────────────────────────────


class TestConnectAsScripts(ConnectAsBase):
    """The remote scripts must carry the admin detection and the marker."""

    def test_get_users_script_selects_the_admin_flag(self):
        script = connect_ctl._GET_USERS_SCRIPT.format(
            db='prod', user='odoo', password='x',
            is_admin_sql=connect_ctl._IS_ADMIN_SQL,
            is_odoo_admin_sql=connect_ctl._IS_ODOO_ADMIN_SQL,
        )
        self.assertIn('res_groups_users_rel', script)
        self.assertIn('group_system', script)
        self.assertIn("'is_admin': bool(r[3])", script)
        # The SQL is interpolated inside a double-quoted literal: a
        # newline there would break the generated script.
        self.assertNotIn('\n', connect_ctl._IS_ADMIN_SQL)

    def _run_get_users(self, has_share_column):
        """Run the users script with psycopg2 faked; return the SQL it sent.

        :param has_share_column: whether information_schema reports
            ``res_users.share`` (9.0 on) or not (8.0).
        :return: list of the SQL strings executed, in order.
        """
        cur = MagicMock(spec=psycopg2.extensions.cursor)
        cur.fetchone.return_value = (1,) if has_share_column else None
        cur.fetchall.return_value = []
        conn = MagicMock(spec=psycopg2.extensions.connection)
        conn.cursor.return_value = cur
        script = connect_ctl._GET_USERS_SCRIPT.format(
            db='prod', user='odoo', password='x',
            is_admin_sql=connect_ctl._IS_ADMIN_SQL,
            is_odoo_admin_sql=connect_ctl._IS_ODOO_ADMIN_SQL,
        )
        out = io.StringIO()
        with patch.object(psycopg2, 'connect', return_value=conn), \
                contextlib.redirect_stdout(out):
            exec(compile(script, '<remote>', 'exec'), {})  # nosec B102 — the module's own remote script, against mocks
        self.assertTrue(json.loads(out.getvalue())['ok'], out.getvalue())
        return [c.args[0] for c in cur.execute.call_args_list]

    def test_get_users_script_filters_by_share_where_the_column_exists(self):
        sql = self._run_get_users(has_share_column=True)[-1]
        self.assertIn('u.share = false', sql)
        self.assertNotIn('group_user', sql)

    def test_get_users_script_uses_base_group_user_without_share_column(self):
        """8.0 has no res_users.share: internal users are base.group_user."""
        sql = self._run_get_users(has_share_column=False)[-1]
        self.assertNotIn('u.share', sql)
        self.assertIn("d.name = 'group_user'", sql)

    def test_inject_script_refuses_admin_when_not_allowed(self):
        script = connect_ctl._INJECT_SESSION_SCRIPT.format(
            db='prod', user='odoo', password='x', uid=7,
            is_admin_sql=connect_ctl._IS_ADMIN_SQL,
            allow_admin=False,
            by='operator@example.com',
        )
        self.assertIn('elif row[1] and not False:', script)
        self.assertIn('requires the Manager role', script)

    def test_inject_script_carries_the_panel_login_marker(self):
        script = connect_ctl._INJECT_SESSION_SCRIPT.format(
            db='prod', user='odoo', password='x', uid=7,
            is_admin_sql=connect_ctl._IS_ADMIN_SQL,
            allow_admin=True,
            by='operator@example.com',
        )
        self.assertIn("'by': 'operator@example.com'", script)

    def test_scripts_are_valid_python(self):
        """Formatting must not produce a syntactically broken script."""
        for script in (
            connect_ctl._GET_USERS_SCRIPT.format(
                db='prod', user='odoo', password='x',
                is_admin_sql=connect_ctl._IS_ADMIN_SQL,
                is_odoo_admin_sql=connect_ctl._IS_ODOO_ADMIN_SQL,
            ),
            connect_ctl._INJECT_SESSION_SCRIPT.format(
                db='prod', user='odoo', password='x', uid=7,
                is_admin_sql=connect_ctl._IS_ADMIN_SQL,
                allow_admin=True, by='op',
            ),
        ):
            compile(script, '<remote>', 'exec')

    def test_scripts_carry_nothing_python_2_lacks(self):
        """8.0 to 10.0 run them on Python 2.7: no ``secrets``, no
        ``exist_ok``, and a coding line for a login that is not ASCII."""
        for script in (
            connect_ctl._GET_USERS_SCRIPT, connect_ctl._INJECT_SESSION_SCRIPT,
        ):
            with self.subTest(script=script[:60]):
                self.assertTrue(script.startswith('# -*- coding: utf-8 -*-\n'))
                self.assertNotIn('secrets', script)
                self.assertNotIn('exist_ok', script)


class TestOdoosAdministratorIsToldByName(ConnectAsBase):
    """A database migrated from 11.0 or before may have an employee as user 2.

    Its administrator is the user its database names, ``base.user_admin``
    or else ``base.user_root``, as ``admin_password.sh`` and
    ``incubacloud_connect`` tell it (decision D-291). The scripts run here
    on the test's own database, made to look like that one.
    """

    def setUp(self):
        """User 2 without administration rights, and somebody else named."""
        super().setUp()
        users = self.env['res.users'].with_context(no_reset_password=True)
        self.named, self.manager, self.employee = users.create([{
            'name': name, 'login': f'{name}@connect.example.com',
            'group_ids': [(6, 0, [self.env.ref('base.group_user').id])],
        } for name in ('named', 'manager', 'employee')])
        self.manager.group_ids += self.env.ref('base.group_system')
        self.env.flush_all()
        self.env.cr.execute(
            "DELETE FROM res_groups_users_rel r USING ir_model_data d "
            "WHERE r.uid = 2 AND d.model = 'res.groups' AND d.res_id = r.gid "
            "AND d.module = 'base' "
            "AND d.name IN ('group_system', 'group_erp_manager')",
        )
        self._name('user_admin', self.named)

    def _name(self, name, user):
        """Make ``base.<name>`` be *user*, or nobody when it is None."""
        self.env.cr.execute(
            "DELETE FROM ir_model_data WHERE module = 'base' AND name = %s "
            "AND model = 'res.users'", (name,),
        )
        if user:
            self.env.cr.execute(
                "INSERT INTO ir_model_data (module, name, model, res_id) "
                "VALUES ('base', %s, 'res.users', %s)", (name, user.id),
            )

    def _run(self, script):
        """Run a remote *script* on the test's database; return its answer."""
        conn = MagicMock(spec=psycopg2.extensions.connection)
        conn.cursor.return_value = self.env.cr
        out = io.StringIO()
        with patch.object(psycopg2, 'connect', return_value=conn), \
                contextlib.redirect_stdout(out):
            exec(compile(script, '<remote>', 'exec'), {})  # nosec B102 — the module's own remote script, on the test's database
        return json.loads(out.getvalue())

    def _listed(self):
        """What the panel lists of the instance's users, by id."""
        answer = self._run(connect_ctl._GET_USERS_SCRIPT.format(
            db='prod', user='odoo', password='x',
            is_admin_sql=connect_ctl._IS_ADMIN_SQL,
            is_odoo_admin_sql=connect_ctl._IS_ODOO_ADMIN_SQL,
        ))
        self.assertTrue(answer['ok'], answer)
        return {user['id']: user for user in answer['users']}

    def _own(self):
        """The ids listed as Odoo's own administrator."""
        return [
            uid for uid, user in self._listed().items()
            if user.get('is_odoo_admin')
        ]

    def test_user_2_an_employee_is_not_odoos_administrator(self):
        self.assertIn(2, self._listed())
        self.assertEqual(self._own(), [self.named.id])

    def test_up_to_11_it_is_the_one_user_root_names(self):
        self._name('user_admin', None)
        self._name('user_root', self.named)
        self.assertEqual(self._own(), [self.named.id])

    def test_user_admin_goes_before_user_root(self):
        self._name('user_root', self.manager)
        self.assertEqual(self._own(), [self.named.id])

    def test_an_archived_or_unnamed_administrator_is_nobody(self):
        self.named.active = False
        self.env.flush_all()
        self.assertEqual(self._own(), [])
        self._name('user_admin', None)
        self._name('user_root', None)
        self.assertEqual(self._own(), [])

    def test_production_asks_the_manager_role_for_all_of_them(self):
        """User 2 and any administrator as before, and the named one too."""
        listed = self._listed()
        for uid in (2, self.manager.id, self.named.id):
            with self.subTest(uid=uid):
                self.assertTrue(listed[uid]['is_admin'])
                answer = self._run(connect_ctl._INJECT_SESSION_SCRIPT.format(
                    db='prod', user='odoo', password='x', uid=uid,
                    is_admin_sql=connect_ctl._IS_ADMIN_SQL,
                    allow_admin=False, by='op',
                ))
                self.assertFalse(answer['ok'])
                self.assertTrue(answer.get('is_admin'), answer)
        self.assertFalse(listed[self.employee.id]['is_admin'])

    def test_the_answer_names_the_user_entered_as(self):
        """The panel's audit log keeps this name, not the request's."""
        # The script leaves its token in a file: written in a folder of the
        # test's own.
        with tempfile.TemporaryDirectory() as folder:
            answer = self._run(connect_ctl._INJECT_SESSION_SCRIPT.format(
                db='prod', user='odoo', password='x', uid=self.employee.id,
                is_admin_sql=connect_ctl._IS_ADMIN_SQL,
                allow_admin=False, by='op',
            ).replace('/tmp/ic_tokens', f'{folder}/tokens'))
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(answer['name'], 'employee')
        self.assertEqual(answer['login'], 'employee@connect.example.com')


class TestTheScriptsFindThePythonOfTheImage(ConnectAsBase):
    """python3 where it has psycopg2 (11.0 on), Python 2 before."""

    def test_the_container_runs_the_python_that_has_psycopg2(self):
        conn = MagicMock(spec=asyncssh.SSHClientConnection)
        conn.run.return_value = MagicMock(
            spec=asyncssh.SSHCompletedProcess, stdout='{"ok": true}\n',
        )
        out = asyncio.run(connect_ctl._run_in_container(conn, 'a' * 12, 'pass'))
        self.assertEqual(out, '{"ok": true}')
        command = conn.run.await_args.args[0]
        argv = shlex.split(command)
        self.assertEqual(argv[:4], ['docker', 'exec', '-i', 'a' * 12])
        self.assertEqual(argv[4:6], ['sh', '-c'])
        self.assertIn('python3 -c "import psycopg2"', argv[6])
        self.assertIn('exec python3 -', argv[6])
        self.assertIn('else exec python -', argv[6])
        self.assertEqual(conn.run.await_args.kwargs['input'], 'pass')
