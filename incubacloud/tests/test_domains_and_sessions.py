"""What a role's own session does with domains, consoles, entries and archives.

Over HTTP with the session of each role: in a ``TransactionCase`` the user
of the environment is the superuser, for whom Odoo skips part of what it
applies to a request.
"""
import subprocess
import uuid
from contextlib import suppress
from unittest.mock import patch

from odoo.tests import HttpCase, JsonRpcException, new_test_user, tagged

from odoo.addons.incubacloud.controllers import connect as connect_ctl

ROLES = {
    "user": "group_cloud_user",
    "consultant": "group_cloud_consultant",
    "developer": "group_cloud_developer",
    "manager": "group_cloud_manager",
}


class _RolesCase(HttpCase):
    """A server, a project with a staging and a production, and its members."""

    def setUp(self):
        """Create one member of the project per role and its two instances."""
        super().setUp()
        self.users = {
            role: new_test_user(
                self.env, login=f"das_{role}",
                groups=f"base.group_user,incubacloud.{group}",
            )
            for role, group in ROLES.items()
        }
        self.host = self.env["cloud.host"].create({
            "name": "das-host", "ip_address": "198.51.100.91", "user": "root",
            "wildcard_domain": "wild.das.example.com",
        })
        self.project = self.env["cloud.project"].create({
            "name": "das",
            "member_ids": [(6, 0, [user.id for user in self.users.values()])],
        })
        self.staging = self._instance(self.project, "das-staging", "staging")
        self.production = self._instance(
            self.project, "das-production", "production",
        )

    def _instance(self, project, name, environment):
        """Create a deployed and running instance of *project*."""
        return self.env["cloud.instance"].create({
            "name": name, "project_id": project.id, "environment": environment,
            "host_id": self.host.id, "state": "deployed", "running": True,
        })

    def _sign_in(self, role):
        """Open the session of the member with *role*."""
        self.authenticate(f"das_{role}", f"das_{role}")

    def _call(self, model, method, *args):
        """Call *method* of *model* as the panel's pages do."""
        return self.make_jsonrpc_request(
            f"/web/dataset/call_kw/{model}/{method}",
            {"model": model, "method": method, "args": args, "kwargs": {}},
        )


@tagged("post_install", "-at_install")
class TestDomainsAreKeptAsTheyAreServed(_RolesCase):
    """A domain is one name however it is typed: kept in lowercase, no spaces."""

    def setUp(self):
        """Give the production of another project a domain."""
        super().setUp()
        self.other = self._instance(
            self.env["cloud.project"].create({"name": "das-other"}),
            "das-other-production", "production",
        )
        self.taken = "shop.das.example.com"
        self._domain(self.other, self.taken)

    def _domain(self, instance, hostname):
        """Create a domain of *instance* as the platform."""
        return self.env["cloud.instance.domain"].create({
            "instance_id": instance.id, "hostname": hostname,
        })

    def _rows(self):
        """The instances that hold the taken name, whatever its spelling."""
        self.env.invalidate_all()
        return self.env["cloud.instance.domain"].search([
            ("hostname", "ilike", self.taken),
        ]).instance_id

    def test_a_new_domain_is_kept_normalised(self):
        self._sign_in("consultant")
        self._call("cloud.instance.domain", "create", [{
            "instance_id": self.staging.id,
            "hostname": "  New.DAS.example.com ",
            "redirect_to": " WWW.das.example.com",
        }])
        self.env.invalidate_all()
        row = self.staging.domain_ids[-1]
        self.assertEqual(row.hostname, "new.das.example.com")
        self.assertEqual(row.redirect_to, "www.das.example.com")

    def test_a_changed_domain_is_kept_normalised(self):
        row = self._domain(self.staging, "old.das.example.com")
        self._sign_in("consultant")
        self._call("cloud.instance.domain", "write", [row.id], {
            "hostname": "Changed.das.example.com ",
            "redirect_to": "WWW.das.example.com",
        })
        self.env.invalidate_all()
        self.assertEqual(row.hostname, "changed.das.example.com")
        self.assertEqual(row.redirect_to, "www.das.example.com")

    def test_the_form_keeps_it_normalised(self):
        self._sign_in("consultant")
        answer = self.make_jsonrpc_request("/cloud/save_instance", {
            "instance_id": self.staging.id,
            "vals": {"domains": [{"hostname": "Form.das.example.com"}]},
        })
        self.assertTrue(answer["ok"], answer)
        self.env.invalidate_all()
        self.assertEqual(self.staging.domain_ids.hostname, "form.das.example.com")

    def test_a_name_in_use_is_refused_in_any_spelling(self):
        row = self._domain(self.staging, "own.das.example.com")
        self._sign_in("consultant")
        for spelling in (self.taken, self.taken.title(), f" {self.taken.upper()} "):
            with self.subTest(spelling=spelling, by="create"), \
                    self.assertRaisesRegex(JsonRpcException, "ValidationError"):
                self._call("cloud.instance.domain", "create", [{
                    "instance_id": self.staging.id, "hostname": spelling,
                }])
            with self.subTest(spelling=spelling, by="write"), \
                    self.assertRaisesRegex(JsonRpcException, "ValidationError"):
                self._call(
                    "cloud.instance.domain", "write", [row.id],
                    {"hostname": spelling},
                )
            with self.subTest(spelling=spelling, by="form"), \
                    self.assertRaisesRegex(JsonRpcException, "ValidationError"):
                self.make_jsonrpc_request("/cloud/save_instance", {
                    "instance_id": self.staging.id,
                    "vals": {"domains": [{"hostname": spelling}]},
                })
        self.assertEqual(self._rows(), self.other)

    def test_a_default_of_the_context_is_held_to_the_same(self):
        """A default is no value sent: it is refused unless already as kept."""
        self._sign_in("consultant")
        with self.assertRaises(JsonRpcException):
            self.make_jsonrpc_request(
                "/web/dataset/call_kw/cloud.instance.domain/create",
                {
                    "model": "cloud.instance.domain", "method": "create",
                    "args": [[{"instance_id": self.staging.id}]],
                    "kwargs": {
                        "context": {"default_hostname": self.taken.title()},
                    },
                },
            )
        self.assertEqual(self._rows(), self.other)

    def test_an_archived_instance_comes_back_without_a_name_in_use(self):
        """Archived it holds no name: its domains are judged as it comes back."""
        self._sign_in("consultant")
        self._call(
            "cloud.instance", "write", [self.staging.id], {"active": False},
        )
        [row_id] = self._call("cloud.instance.domain", "create", [{
            "instance_id": self.staging.id, "hostname": self.taken,
        }])
        for method, args in (
            ("write", ({"active": True},)), ("action_unarchive", ()),
        ):
            with self.subTest(method=method):
                with self.assertRaisesRegex(
                    JsonRpcException, "ValidationError",
                ):
                    self._call(
                        "cloud.instance", method, [self.staging.id], *args,
                    )
                self.env.invalidate_all()
                self.assertFalse(self.staging.active)
        self._call(
            "cloud.instance.domain", "write", [row_id],
            {"hostname": "own.das.example.com"},
        )
        self._call("cloud.instance", "action_unarchive", [self.staging.id])
        self.env.invalidate_all()
        self.assertTrue(self.staging.active)

    def test_two_archived_with_one_name_do_not_come_back_together(self):
        second = self._instance(self.project, "das-staging-2", "staging")
        both = self.staging | second
        both.active = False
        for instance in both:
            self._domain(instance, "twice.das.example.com")
        self._sign_in("consultant")
        with self.assertRaisesRegex(JsonRpcException, "ValidationError"):
            self._call("cloud.instance", "action_unarchive", both.ids)
        self._call("cloud.instance", "action_unarchive", [second.id])
        self.env.invalidate_all()
        self.assertEqual(both.filtered("active"), second)

    def test_a_moved_domain_is_judged_where_it_lands(self):
        second = self._instance(self.project, "das-staging-2", "staging")
        second.active = False
        taken = self._domain(second, self.taken)
        free = self._domain(second, "free.das.example.com")
        self._sign_in("consultant")
        with self.assertRaisesRegex(JsonRpcException, "ValidationError"):
            self._call(
                "cloud.instance.domain", "write", [taken.id],
                {"instance_id": self.staging.id},
            )
        self._call(
            "cloud.instance.domain", "write", [free.id],
            {"instance_id": self.staging.id},
        )
        self.env.invalidate_all()
        self.assertEqual(taken.instance_id, second)
        self.assertEqual(free.instance_id, self.staging)

    def test_two_that_share_a_name_still_save_the_rest(self):
        """What an update left on two instances stops neither's other settings."""
        row = self._domain(self.staging, "own.das.example.com")
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE cloud_instance_domain SET hostname = %s WHERE id = %s",
            (self.taken, row.id),
        )
        self.env.invalidate_all()
        self._sign_in("manager")
        for shared in self.env["cloud.instance.domain"].search([
            ("hostname", "=", self.taken),
        ]):
            instance = shared.instance_id
            with self.subTest(instance=instance.name):
                self._call("cloud.instance", "write", [instance.id], {
                    "active": True, "pip_dependencies": "phonenumbers",
                })
                self._call("cloud.instance.domain", "write", [shared.id], {
                    "instance_id": instance.id, "hostname": self.taken,
                    "redirect_to": "www.das.example.com",
                })
                answer = self.make_jsonrpc_request("/cloud/save_instance", {
                    "instance_id": instance.id,
                    "vals": {
                        "apt_dependencies": "jq",
                        "domains": [
                            {"id": kept.id, "hostname": kept.hostname}
                            for kept in instance.domain_ids
                        ],
                    },
                })
                self.assertTrue(answer["ok"], answer)
                self.env.invalidate_all()
                self.assertEqual(instance.pip_dependencies, "phonenumbers")
                self.assertEqual(instance.apt_dependencies, "jq")
        self.assertEqual(self._rows(), self.staging | self.other)


@tagged("post_install", "-at_install")
class TestAConsoleIsClosedByWhoOpenedIt(_RolesCase):
    """Closing a console ends the caller's own, and the panel's expiry any."""

    def _console(self, session_model, route_model, target, opener):
        """Open a console of *opener*, with a process standing in for its own.

        :param str session_model: the model of the session's row
        :param str route_model: the model of its routing row
        :param dict target: the values that say what it is open on
        :param opener: the user who opened it
        :return: the session and its route
        """
        process = subprocess.Popen(
            ["sleep", "60"], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(self._end, process)
        sid = uuid.uuid4().hex
        session = self.env[session_model].sudo().create({
            "session_id": sid, "user_id": opener.id,
        } | target)
        route = self.env[route_model].sudo().create({
            "session_id": sid, "user_id": opener.id, "pid": process.pid,
            "port": 9, "auth_token": "synthetic",
        })
        return session, route

    @staticmethod
    def _end(process):
        """End the process standing in for a console's and reap it."""
        with suppress(OSError):
            process.kill()
        process.wait(timeout=5)

    def _consoles(self):
        """Yield each kind of console: its route, models, target, opener and other."""
        yield (
            "terminal", "cloud.instance.session", "cloud.terminal.route",
            {"instance_id": self.staging.id, "service": "odoo"},
            "developer", "user",
        )
        new_test_user(
            self.env, login="das_other_manager",
            groups="base.group_user,incubacloud.group_cloud_manager",
        )
        yield (
            "host_terminal", "cloud.host.session", "cloud.host.terminal.route",
            {"host_id": self.host.id}, "manager", "other_manager",
        )

    def test_only_its_opener_closes_it(self):
        for path, session_model, route_model, target, opener, other in (
            self._consoles()
        ):
            with self.subTest(console=path):
                session, route = self._console(
                    session_model, route_model, target, self.users[opener],
                )
                self._sign_in(other)
                answer = self.make_jsonrpc_request(
                    f"/cloud/{path}/{session.session_id}/close", {},
                )
                self.env.invalidate_all()
                self.assertFalse(answer["ok"])
                self.assertTrue(route.exists())
                self.assertEqual(session.state, "open")

                self._sign_in(opener)
                self.make_jsonrpc_request(
                    f"/cloud/{path}/{session.session_id}/close", {},
                )
                self.env.invalidate_all()
                self.assertFalse(route.exists())
                self.assertEqual(session.state, "closed")

    def test_the_panel_still_ends_an_expired_one(self):
        for path, session_model, route_model, target, opener, _other in (
            self._consoles()
        ):
            with self.subTest(console=path):
                session, route = self._console(
                    session_model, route_model, target, self.users[opener],
                )
                route.last_seen = "2020-01-01 00:00:00"
                session.opened_at = "2020-01-01 00:00:00"
                self.env[route_model].with_user(
                    self.env["res.users"]._get_cron_bot(),
                )._gc()
                self.assertFalse(route.exists())
                self.assertEqual(session.state, "closed")


@tagged("post_install", "-at_install")
class TestAnEntryIsLoggedByItsUser(_RolesCase):
    """The audit log keeps the user of the instance the entry was made as."""

    def _enter(self, answer, **params):
        """Enter the production as its user 7; return what the log keeps.

        :param dict answer: what the instance answers to the panel
        :param params: what else the request carries
        """
        def over_ssh(coroutine):
            """Stand in for the round trip to the instance."""
            coroutine.close()
            return answer

        self._sign_in("developer")
        with patch.object(
            connect_ctl, "run_async", autospec=True, side_effect=over_ssh,
        ):
            result = self.make_jsonrpc_request(
                "/cloud/prepare_instance_connect",
                {"instance_id": self.production.id, "user_id": 7} | params,
            )
        self.assertTrue(result["ok"], result)
        row = self.env["cloud.audit.log"].search([
            ("instance_id", "=", self.production.id),
            ("action", "=", "Connect as user"),
        ])
        self.assertEqual(row.user_id, self.users["developer"])
        return row.details

    def test_the_name_is_the_instances(self):
        self.assertEqual(
            self._enter(
                {
                    "ok": True, "token": "ab" * 16,
                    "name": "Real Name", "login": "real",
                },
                user_name="A label",
            ),
            "Real Name (real, id 7) [production]",
        )

    def test_without_a_name_it_is_the_id(self):
        self.assertEqual(
            self._enter({"ok": True, "token": "ab" * 16}, user_name="A label"),
            "id 7 [production]",
        )


@tagged("post_install", "-at_install")
class TestArchivingAsksWhatDeletingAsks(_RolesCase):
    """A production is archived by who may delete it."""

    def test_a_production_is_archived_by_an_administrator_alone(self):
        for role in ("consultant", "developer"):
            self._sign_in(role)
            for method, args in (
                ("write", ({"active": False},)), ("action_archive", ()),
            ):
                with self.subTest(role=role, method=method), \
                        self.assertRaisesRegex(
                            JsonRpcException, "AccessError",
                        ):
                    self._call(
                        "cloud.instance", method, [self.production.id], *args,
                    )
                self.env.invalidate_all()
                self.assertTrue(self.production.active)
        self._sign_in("manager")
        self._call("cloud.instance", "action_archive", [self.production.id])
        self.env.invalidate_all()
        self.assertFalse(self.production.active)

    def test_a_staging_is_archived_as_before(self):
        self._sign_in("consultant")
        self._call(
            "cloud.instance", "write", [self.staging.id], {"active": False},
        )
        self.env.invalidate_all()
        self.assertFalse(self.staging.active)

    def test_one_already_archived_is_saved_as_before(self):
        self.production.active = False
        self._sign_in("consultant")
        self._call(
            "cloud.instance", "write", [self.production.id], {"active": False},
        )

    def test_the_platforms_user_still_archives_a_production(self):
        bot = self.env["res.users"]._get_cron_bot()
        self.production.with_user(bot).write({"active": False})
        self.assertFalse(self.production.active)

    def test_a_consultants_delete_that_keeps_the_copy_still_archives(self):
        """The delete was held to its role when asked for: its end is the platform's."""
        self.production.with_user(
            self.users["consultant"],
        )._finalize_removal(True)
        self.assertFalse(self.production.active)
