"""The panel's roles write what a rule decides for them, and nothing else.

Every role is a user without Odoo's administration, as a panel's own users
are; most suites run as the superuser and would not notice a permission
that is missing. The routes save with ``sudo`` once they checked the role.

Run ``post_install``: an upgrade deletes the permissions a module no longer
gives once every module is loaded, after the ``at_install`` tests.
"""
import inspect
from datetime import timedelta
from unittest.mock import MagicMock, patch

from odoo import fields
from odoo.exceptions import AccessError
from odoo.http import Request
from odoo.service.model import call_kw
from odoo.tests import new_test_user, tagged
from odoo.tests.common import TransactionCase

from odoo.addons.incubacloud.controllers._data_load import (
    _routes_crud,
    _routes_github,
)
from odoo.addons.incubacloud.tests._access import (
    ROLE_GROUPS,
    DeclaredAccess,
    installed_grants,
)
from odoo.addons.incubacloud.tests._direct import (
    administers_its_monitoring,
    make_host,
)

#: What no route, page, scheduled action or tool of the MCP writes as the
#: user: the product writes them with superuser rights.
PLATFORM_ONLY = {
    **{model: ("write", "create", "unlink") for model in (
        "cloud.metric.rule", "cloud.alert.policy", "cloud.job.type",
        "cloud.job.log.chunk", "cloud.github.app",
        "cloud.github.event", "cloud.gitlab.event", "cloud.gitlab.hook",
        "cloud.host.terminal.route", "cloud.instance.backup",
    )},
    "cloud.settings": ("write", "create"),
    "cloud.audit.log": ("create",),
    "cloud.alert": ("create", "unlink"),
    "cloud.job": ("unlink",),
    # Written by a route, once it checked the role (test_route_writes).
    **{model: ("write", "create", "unlink") for model in (
        "cloud.host", "cloud.host.whitelist", "cloud.host.session",
        "cloud.instance.session", "cloud.backup.backend",
        "cloud.git.provider", "cloud.git.credential",
        "cloud.tag", "cloud.host.tag", "cloud.instance.tag",
    )},
}

#: What not even Odoo's administrator does: the audit of who opened a server's
#: console is deleted by the daily cleanup alone.
NOBODY = {("cloud.host.session", "unlink")}

#: The settings of ``/cloud/save_general_settings`` an Administrator saves in
#: every panel.
ADMINISTRATOR_SETTINGS = {
    "autoassign_enabled", "default_backup_backend_id",
    "audit_log_retention_days", "job_log_retention_days",
    "job_retention_days", "staging_autopurge_days",
    "host_session_retention_days", "move_frozen_source_hours",
    "move_cut_alert_seconds", "default_backup_alert_threshold_pct",
    "github_event_retention_days", "github_event_truncate_days",
    "container_log_max_size", "container_log_max_file",
    "odoo_log_archive_days", "log_download_max_mb", "log_search_max_files",
    "log_search_timeout_s", "trusted_proxy_ranges", "cron_heartbeat_url",
    "update_check_enabled", "backup_download_delivery",
}

#: Those of whoever administers the monitoring: refused in a panel whose
#: monitoring is managed for it. A value of each one's own type.
MONITORING_SETTINGS = {
    "metrics_enabled": True,
    "metrics_central_url": "https://elsewhere.example.test",
    "metrics_remote_write_url": "https://elsewhere.example.test/w",
    "metrics_remote_write_token": "elsewhere",
    "metrics_retention_days": 7,
    "metrics_collect_pg": True,
    "metrics_central_public_host": "elsewhere.example.test",
    "metrics_central_operator_sources": "198.51.100.0/24",
    "metrics_central_direct_host": "elsewhere.example.test",
    "metrics_central_single_path": True,
    "metrics_central_write_access": "anyone",
    "acme_dns_cloudflare_token": "elsewhere",
}


def is_managed(case):
    """Give *case* a panel whose monitoring another one administers."""
    capabilities = type(case.env["cloud.settings"])._observability_capabilities
    case.startPatcher(patch.object(
        type(case.env["cloud.settings"]), "_observability_capabilities",
        autospec=True,
        side_effect=lambda model: {**capabilities(model), "configure": False},
    ))


@tagged("post_install", "-at_install")
class TestDeclaredAccess(DeclaredAccess, TransactionCase):
    """Every module installed gives the write permissions it declares."""

    def test_two_lines_of_a_model_and_group_add_up(self):
        """As Odoo adds them: neither line hides what the other gives."""
        group = self.env.ref("incubacloud.group_cloud_user")
        model = self.env["ir.model"]._get("cloud.tag")
        for name, permission in (("a", "perm_unlink"), ("b", "perm_write")):
            line = self.env["ir.model.access"].create({
                "name": f"lp twice {name}", "model_id": model.id,
                "group_id": group.id, permission: True,
            })
            self.env["ir.model.data"].create({
                "module": "incubacloud", "name": f"lp_twice_{name}",
                "model": line._name, "res_id": line.id,
            })
        self.assertEqual(
            installed_grants(self.env)["incubacloud"][
                "cloud.tag", "incubacloud.group_cloud_user"
            ],
            "wu",
        )


class _RolesCase(TransactionCase):
    """One user per role, none of them an administrator of Odoo."""

    def setUp(self):
        super().setUp()
        self.users = {
            group: new_test_user(
                self.env, login=f"lp_{group.rpartition('.')[2]}",
                groups=f"base.group_user,{group}",
            )
            for group in ROLE_GROUPS
        }
        self.manager = self.users["incubacloud.group_cloud_manager"]
        self.settings = self.env["cloud.settings"].sudo()._get_system()

    def _rpc(self, model, method, args, user=None):
        """Call *method* of *model* as a browser would, as the Administrator."""
        return call_kw(self.env(user=user or self.manager)[model], method, args, {})

    def _route(self, routes, mixin, method, user=None, **values):
        """Call the route handler *method* of *mixin* as the Administrator."""
        fake = MagicMock(spec=Request)
        fake.env = self.env(user=user or self.manager)
        controller = mixin()
        controller._sec = lambda: fake.env["cloud.security.mixin"]
        with patch.object(routes, "request", fake):
            return getattr(controller, method)(**values)


@tagged("post_install", "-at_install")
class TestWhatOnlyThePlatformWrites(_RolesCase):

    def test_no_role_writes_it(self):
        """Nor the user of the scheduled actions, who is an Administrator."""
        bot = self.env.ref("incubacloud.user_incubacloud_cron")
        for user in (*self.users.values(), bot):
            self.assertFalse(user._is_system())
            for model, operations in PLATFORM_ONLY.items():
                for operation in operations:
                    with self.subTest(user=user.login, model=model, operation=operation):
                        self.assertFalse(
                            self.env[model].with_user(user).has_access(operation),
                        )

    def test_the_administrator_of_odoo_keeps_it(self):
        """The first user of a panel of one's own, who had it by the role."""
        system = new_test_user(
            self.env, login="lp_system",
            groups="base.group_system,incubacloud.group_cloud_manager",
        )
        for model, operations in PLATFORM_ONLY.items():
            for operation in ("read", *operations):
                with self.subTest(model=model, operation=operation):
                    self.assertIs(
                        self.env[model].with_user(system).has_access(operation),
                        (model, operation) not in NOBODY,
                    )

    def test_a_rule_s_threshold_is_not_changed_by_a_direct_call(self):
        rule = self.env.ref("incubacloud.metric_rule_disk_critical")
        before = rule.threshold
        with self.assertRaises(AccessError):
            self._rpc("cloud.metric.rule", "write", [[rule.id], {"threshold": 1}])
        self.assertEqual(rule.threshold, before)

    def test_a_setting_is_not_changed_by_a_direct_call(self):
        with self.assertRaises(AccessError):
            self._rpc("cloud.settings", "write", [
                [self.settings.id], {"copier_template_url": "https://x.example.test"},
            ])

    def test_a_consultant_still_creates_a_tag(self):
        consultant = self.users["incubacloud.group_cloud_consultant"]
        for scope in ("project", "host", "instance"):
            with self.subTest(scope=scope):
                answer = self._route(
                    _routes_crud, _routes_crud.CrudMixin, "cloud_create_tag",
                    user=consultant, name=f"lp {scope}", scope=scope,
                )
                self.assertTrue(answer["id"])

    def test_a_host_is_saved_with_its_tags(self):
        """Linking a tag needs no permission on the tag."""
        host = make_host(self.env, "lp-tags", "46.4.0.93")
        tag = self.env["cloud.host.tag"].create({"name": "lp tag"})
        self._route(
            _routes_crud, _routes_crud.CrudMixin, "cloud_save_host",
            host_id=host.id, vals={"tag_ids": [tag.id], "whitelist": ["pypi.org"]},
        )
        self.assertEqual(host.tag_ids, tag)
        self.assertEqual(host.whitelist_ids.mapped("hostname"), ["pypi.org"])


@tagged("post_install", "-at_install")
class TestTheSettingsAreSavedByTheirRoutes(_RolesCase):

    def test_the_first_reader_finds_the_settings_created(self):
        """The one record is the product's to create, not the reader's."""
        self.settings.unlink()
        settings = self.env(user=self.manager)["cloud.settings"]._get()
        self.assertTrue(settings.exists())
        self.assertEqual(settings.env.uid, self.manager.id)
        self.assertFalse(settings.env.su)

    def test_the_settings_are_still_an_administrator_s_to_read(self):
        developer = self.users["incubacloud.group_cloud_developer"]
        with self.assertRaises(AccessError):
            self.env(user=developer)["cloud.settings"]._get()

    def test_the_github_token(self):
        answer = self._route(
            _routes_github, _routes_github.GitHubMixin, "cloud_save_github_pat",
            pat="ghp_least_privilege_1",
        )
        self.assertEqual(answer, {"ok": True})
        self.assertEqual(self.settings.github_pat, "ghp_least_privilege_1")

    def test_the_github_token_with_the_app(self):
        self.env["cloud.github.app"].sudo().search([]).unlink()
        answer = self._route(
            _routes_github, _routes_github.GitHubMixin, "cloud_save_github_app",
            vals={
                "app_id": "12345", "installation_id": "67890",
                "private_key": "test-key", "github_pat": "ghp_least_privilege_2",
            },
        )
        self.assertEqual(answer, {"ok": True})
        self.assertEqual(self.settings.github_pat, "ghp_least_privilege_2")

    def test_a_developer_saves_no_token(self):
        developer = self.users["incubacloud.group_cloud_developer"]
        with self.assertRaises(AccessError):
            self._route(
                _routes_github, _routes_github.GitHubMixin, "cloud_save_github_pat",
                user=developer, pat="ghp_least_privilege_3",
            )

    def test_the_general_settings(self):
        administers_its_monitoring(self)
        answer = self._route(
            _routes_crud, _routes_crud.CrudMixin, "cloud_save_general_settings",
            job_retention_days=91, metrics_retention_days=47,
        )
        self.assertEqual(answer, {"ok": True})
        self.assertEqual(self.settings.job_retention_days, 91)
        self.assertEqual(self.settings.metrics_retention_days, 47)

    def test_every_setting_of_the_route_says_whose_it_is(self):
        """A new one is declared here as an Administrator's or as monitoring's."""
        names = set(inspect.signature(
            _routes_crud.CrudMixin.cloud_save_general_settings,
        ).parameters) - {"self"}
        self.assertFalse(ADMINISTRATOR_SETTINGS & set(MONITORING_SETTINGS))
        self.assertEqual(names, ADMINISTRATOR_SETTINGS | set(MONITORING_SETTINGS))

    def test_a_managed_panel_refuses_every_monitoring_setting(self):
        is_managed(self)
        for name, value in MONITORING_SETTINGS.items():
            with self.subTest(name=name):
                answer = self._route(
                    _routes_crud, _routes_crud.CrudMixin,
                    "cloud_save_general_settings", **{name: value},
                )
                self.assertIs(answer["ok"], False)
                self.assertEqual(answer["field"], name)


@tagged("post_install", "-at_install")
class TestTheInternalTrafficOfAHost(_RolesCase):
    """The direct port and the public path, which a managed panel hides."""

    def setUp(self):
        super().setUp()
        self.host = make_host(self.env, "lp-direct", "46.4.0.94", direct_port=9443)

    def _save(self, **vals):
        """Save *vals* on the host page, as the Administrator."""
        return self._route(
            _routes_crud, _routes_crud.CrudMixin, "cloud_save_host",
            host_id=self.host.id, vals=vals,
        )

    def test_a_panel_that_administers_itself_changes_it(self):
        administers_its_monitoring(self)
        self._save(direct_port=9444, direct_path_opt_out=True)
        self.assertEqual(self.host.direct_port, 9444)
        self.assertTrue(self.host.direct_path_opt_out)

    def test_a_managed_panel_does_not(self):
        """Neither by the page's route nor by a direct call."""
        is_managed(self)
        for vals in ({"direct_port": 9444}, {"direct_path_opt_out": True}):
            with self.subTest(vals=vals):
                with self.assertRaises(AccessError):
                    self._save(**vals)
                with self.assertRaises(AccessError):
                    self._rpc("cloud.host", "write", [[self.host.id], vals])
        self.assertEqual(self.host.direct_port, 9443)
        self.assertFalse(self.host.direct_path_opt_out)

    def test_the_page_of_a_managed_panel_still_saves_the_host(self):
        """It sends back the values the host has."""
        is_managed(self)
        self._save(name="lp-renamed", direct_port=9443, direct_path_opt_out=False)
        self.assertEqual(self.host.name, "lp-renamed")

    def test_a_managed_panel_creates_a_host_without_it(self):
        is_managed(self)
        vals = {
            "name": "lp-new", "ip_address": "46.4.0.95", "user": "root",
            "wildcard_domain": "lp-new.example.test",
            "direct_port": 0, "direct_path_opt_out": False,
        }
        with self.assertRaises(AccessError):
            self._route(
                _routes_crud, _routes_crud.CrudMixin, "cloud_create_host",
                vals={**vals, "direct_port": 9443},
            )
        with self.assertRaises(AccessError):
            call_kw(self.env(user=self.manager)["cloud.host"], "create", [
                {name: vals[name] for name in ("name", "ip_address", "user")},
            ], {"context": {"default_direct_port": 9443}})
        answer = self._route(
            _routes_crud, _routes_crud.CrudMixin, "cloud_create_host", vals=vals,
        )
        self.assertTrue(self.env["cloud.host"].browse(answer["id"]).exists())

    def test_the_platform_changes_it_in_a_managed_panel(self):
        is_managed(self)
        self.host.sudo().write({"direct_port": 9444})
        self.assertEqual(self.host.direct_port, 9444)


@tagged("post_install", "-at_install")
class TestTheScheduledActions(_RolesCase):
    """They run as an Administrator who does not administer Odoo."""

    def setUp(self):
        super().setUp()
        self.old = fields.Datetime.now() - timedelta(days=900)
        self.host = make_host(self.env, "lp-crons", "46.4.0.96")
        # Only what the test ages is older: on a copy of a real panel, its own
        # history would fill the batches of a run.
        self.settings.write({
            "job_retention_days": 800, "job_log_retention_days": 800,
            "github_event_retention_days": 800, "gitlab_event_retention_days": 800,
        })

    def _aged(self, record, column="create_date"):
        """Return *record* as old as the retentions delete."""
        self.env.flush_all()
        self.env.cr.execute(
            f'UPDATE "{record._table}" SET {column} = %s WHERE id = %s',
            [self.old, record.id],
        )
        self.env.invalidate_all()
        return record

    def _run(self, xmlid):
        """Run the scheduled action *xmlid* as its own user."""
        cron = self.env.ref(xmlid)
        self.assertEqual(cron.user_id.login, "__incubacloud_cron__")
        cron.ir_actions_server_id.with_user(cron.user_id).with_context(
            lang=None,
        ).run()

    def _crons(self, model):
        """Return the xmlids of core's scheduled actions on *model*."""
        found = self.env["ir.cron"].sudo().with_context(active_test=False).search([
            ("model_id.model", "=", model),
        ])
        names = found.get_external_id()
        return [names[c.id] for c in found if names[c.id].startswith("incubacloud.")]

    def test_the_retentions_delete_what_is_old(self):
        job = self._aged(self.env["cloud.job"].create({
            "name": "lp old", "host_id": self.host.id, "state": "done",
            "job_type_id": self.env.ref("incubacloud.host_probe").id,
        }))
        recent = self.env["cloud.job"].create({
            "name": "lp recent", "host_id": self.host.id, "state": "done",
            "job_type_id": self.env.ref("incubacloud.host_probe").id,
        })
        chunk = self._aged(self.env["cloud.job.log.chunk"].create({
            "job_id": recent.id, "source": "system", "content": "old line",
        }))
        event = self._aged(self.env["cloud.github.event"].create({
            "event_type": "push", "delivery_id": "lp-old", "payload": "{}",
            "processed": True,
        }))
        log = self.env["cloud.audit.log"].sudo().create({"action": "lp old"})
        self._aged(log)
        alert = self._aged(self.env["cloud.alert"].create({
            "code": "lp_old", "message": "old", "state": "dismissed",
        }), "write_date")
        route = self.env["cloud.host.terminal.route"].create({
            "session_id": "lp-old", "pid": 1, "port": 1, "auth_token": "t",
            "user_id": self.manager.id, "last_seen": self.old,
        })
        for model in (
            "cloud.job.log.chunk", "cloud.github.event", "cloud.gitlab.event",
            "cloud.audit.log", "cloud.alert", "cloud.host.terminal.route",
        ):
            for xmlid in self._crons(model):
                if "silence" not in xmlid:
                    self._run(xmlid)
        self.env["cloud.job"].with_user(
            self.env.ref("incubacloud.user_incubacloud_cron"),
        )._cron_purge_old()
        for record in (job, chunk, event, log, alert, route):
            with self.subTest(model=record._name):
                self.assertFalse(record.exists())
        self.assertTrue(recent.exists())

    def test_the_settings_own(self):
        """The secrets' rotation and the check of the readable ones."""
        bot = self.env.ref("incubacloud.user_incubacloud_cron")
        Settings = self.env(user=bot)["cloud.settings"]
        Settings._cron_resolve_readable_secrets()
        Settings._ensure_metrics_credential()
        self.assertTrue(self.settings.metrics_account)
        self.env(user=bot)["cloud.metric.rule"]._cron_evaluate()
