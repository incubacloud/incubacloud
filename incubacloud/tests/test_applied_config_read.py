"""The configuration a deploy keeps is read by Odoo's administrator alone.

``applied_config_snapshot`` keeps the answers of the last deploy, so that
the panel can tell which ones changed since. Only the panel's code uses it,
elevated. Every value here is made up.
"""
import asyncio
import json
from unittest.mock import patch

from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged

from odoo.addons.incubacloud.models.cloud_job import CloudJob
from odoo.addons.incubacloud.models.deploy_instance_executor import (
    DeployInstanceExecutor,
)
from odoo.addons.incubacloud.models.full_setup_executor import FullSetupExecutor
from odoo.addons.incubacloud.models.push_trusted_proxies_executor import (
    PushTrustedProxiesExecutor,
)
from odoo.addons.incubacloud.models.rebuild_instance_executor import (
    RebuildInstanceExecutor,
)

FIELDS = ("applied_config_snapshot", "applied_config_hash")

ROLES = (
    "group_cloud_user",
    "group_cloud_consultant",
    "group_cloud_project_manager",
    "group_cloud_developer",
    "group_cloud_manager",
)

INSTANCE_SECRETS = {
    "odoo_admin_password": "synthetic-admin-1",
    "postgres_password": "synthetic-database-2",
    "smtp_relay_password": "synthetic-relay-3",
    "backup_passphrase": "synthetic-passphrase-4",
}
KEY_ID = "SYNTHETICKEYID5"
SECRET_KEY = "synthetic-storage-6"
PANEL_PASSWORD = "synthetic-dashboard-7"
SECRETS = (*INSTANCE_SECRETS.values(), KEY_ID, SECRET_KEY, PANEL_PASSWORD)


class _Deployed:
    """A server and an instance with secrets, and a user of each kind."""

    def _make_records(self):
        """Create the server and a production that backs up and relays mail."""
        self.host = self.env["cloud.host"].create({
            "name": "applied-config", "ip_address": "198.51.100.88",
            "user": "root", "wildcard_domain": "applied-config.example.com",
            "traefik_panel_password": PANEL_PASSWORD,
        })
        backend = self.env["cloud.backup.backend"].create({
            "name": "applied-config", "backend_type": "s3",
            "s3_bucket": "applied-config",
            "s3_endpoint_url": "https://s3.example.net",
            "s3_access_key_id": KEY_ID, "s3_secret_access_key": SECRET_KEY,
        })
        self.project = self.env["cloud.project"].create({"name": "Applied config"})
        self.instance = self.env["cloud.instance"].create({
            "name": "appliedconfig", "project_id": self.project.id,
            "environment": "production", "host_id": self.host.id,
            "backup_backend_id": backend.id,
            "smtp_relay_host": "smtp.example.com",
        } | INSTANCE_SECRETS)

    def _anchor(self):
        """Record both configurations as applied, as a deploy does."""
        for record in (self.instance, self.host):
            record.sudo().write(record._applied_config_vals())
        kept = json.dumps([
            self.instance.sudo().applied_config_snapshot,
            self.host.sudo().applied_config_snapshot,
        ])
        for value in SECRETS:
            self.assertIn(value, kept, "the copy holds what the test looks for")

    def _user(self, group):
        """Return a user of *group*, a member of the project.

        :param str group: the name of a role of the panel
        """
        user = new_test_user(
            self.env, f"applied_{group}",
            groups=f"base.group_user,base.group_allow_export,incubacloud.{group}",
        )
        self.project.member_ids = [(4, user.id)]
        return user


@tagged("post_install", "-at_install")
class TestAppliedConfigIsNotRead(_Deployed, HttpCase):
    """Asked over HTTP, as a script with the user's session would."""

    def setUp(self):
        """Leave both records as a deploy and a setup leave them."""
        super().setUp()
        self._make_records()
        self._anchor()
        self.job = self.env["cloud.job"].sudo().create({
            "host_id": self.host.id, "instance_id": self.instance.id,
            "job_type_id": self.env.ref("incubacloud.restart_instance").id,
            "name": "Restart", "state": "done",
        })

    def _post(self, path, params):
        """Return the answer of a JSON-RPC call by the signed-in user."""
        return self.url_open(
            path,
            data=json.dumps({
                "jsonrpc": "2.0", "method": "call", "id": 1, "params": params,
            }),
            headers={"Content-Type": "application/json"},
        )

    def _ways(self, record, field, guess):
        """Yield the ways a client may ask for *field* of *record*.

        :param str guess: a value to look for by a filter
        :return: ``(name, model, method, args, kwargs)`` of each
        """
        model, ids, own = record._name, record.ids, [("id", "=", record.id)]
        link = "instance_id" if model == "cloud.instance" else "host_id"
        looks = (field, "ilike", guess)
        yield "read", model, "read", [ids, [field]], {}
        yield "search_read", model, "search_read", [own, [field]], {}
        yield "web_read", model, "web_read", [ids, {field: {}}], {}
        yield "export_data", model, "export_data", [ids, [field]], {}
        yield "filter", model, "search_count", [[*own, looks]], {}
        yield "order", model, "search_read", [own, ["id"]], {"order": field}
        for method in ("read_group", "web_read_group"):
            yield method, model, method, [own, ["id:count"], [field]], {}
        # Beside ``config_dirty``, whose computation reads both elevated.
        both = {"config_dirty": {}, field: {}}
        yield "read after the notice", model, "read", [ids, list(both)], {}
        yield "web_read after the notice", model, "web_read", [ids, both], {}
        yield "export after the notice", model, "export_data", [ids, list(both)], {}
        yield "onchange", model, "onchange", [ids, {}, [], both], {}
        yield "onchange of a value", model, "onchange", [
            ids, {"name": "other"}, ["name"], both,
        ], {}
        job = self.job.ids
        yield "export of a job", "cloud.job", "export_data", [
            job, [f"{link}/config_dirty", f"{link}/{field}"],
        ], {}
        yield "web_read of a job", "cloud.job", "web_read", [
            job, {link: {"fields": both}},
        ], {}
        yield "filter of the jobs", "cloud.job", "search_count", [
            [("id", "in", job), (f"{link}.{field}", "ilike", guess)],
        ], {}

    def test_no_role_reads_it_by_any_way(self):
        """Neither a member of the project nor who sees every project."""
        for group in ("group_portal", *ROLES):
            user = (
                new_test_user(self.env, "applied_portal", groups="base.group_portal")
                if group == "group_portal" else self._user(group)
            )
            self.authenticate(user.login, user.login)
            for record, guess in (
                (self.instance, INSTANCE_SECRETS["postgres_password"]),
                (self.host, PANEL_PASSWORD),
            ):
                for field in FIELDS:
                    for name, model, method, args, kwargs in self._ways(
                        record, field, guess,
                    ):
                        with self.subTest(
                            role=group, model=record._name, field=field, way=name,
                        ):
                            answer = self._post(
                                f"/web/dataset/call_kw/{model}/{method}",
                                {"model": model, "method": method,
                                 "args": args, "kwargs": kwargs},
                            )
                            self.assertEqual(
                                [value for value in SECRETS if value in answer.text], [],
                            )
                            # An export without its permission is a UserError.
                            self.assertIn(
                                answer.json().get("error", {}).get("data", {}).get("name"),
                                ("odoo.exceptions.AccessError",
                                 "odoo.exceptions.UserError"),
                            )

    def test_no_onchange_of_what_holds_it_hands_it_over(self):
        """Nor does a form that shows its instances or its server."""
        kept = [self.instance.applied_config_hash, self.host.applied_config_hash]
        self.assertTrue(all(kept))
        self.host.incoming_instance_ids = [(4, self.instance.id)]
        self.env.flush_all()
        spec = {"fields": dict.fromkeys(("config_dirty", *FIELDS), {})}
        lines = [[4, self.instance.id, 0]]
        update = [[1, self.instance.id, {"name": "other"}]]
        forms = (
            (self.project, "instance_ids", lines),
            (self.project, "instance_ids", update),
            (self.host, "instance_ids", lines),
            (self.host, "incoming_instance_ids", lines),
            (self.job, "instance_id", self.instance.id),
            (self.job, "host_id", self.host.id),
        )
        for group in ROLES:
            user = self._user(group)
            self.authenticate(user.login, user.login)
            for record, name, value in forms:
                for ids in (record.ids, []):
                    for changed in ([], [name]):
                        with self.subTest(
                            role=group, form=record._name, field=name,
                            value=value, new=not ids, changed=changed,
                        ):
                            answer = self._post(
                                f"/web/dataset/call_kw/{record._name}/onchange",
                                {"model": record._name, "method": "onchange",
                                 "args": [ids, {name: value}, changed, {name: spec}],
                                 "kwargs": {}},
                            )
                            self.assertEqual(
                                [v for v in (*SECRETS, *kept) if v in answer.text], [],
                            )

    def test_the_pages_say_what_is_pending_and_no_value(self):
        """The notice of changes not applied stays; its values never travel."""
        manager = self._user("group_cloud_manager")
        self.authenticate(manager.login, manager.login)
        pages = (
            ("/cloud/get_instance", {"instance_id": self.instance.id}),
            ("/cloud/get_host", {"host_id": self.host.id}),
        )
        for changed in (False, True):
            if changed:
                self.instance.smtp_relay_host = "other.example.com"
                self.host.traefik_yml += "\n# edited"
                self.env.flush_all()
            for path, params in pages:
                with self.subTest(path=path, changed=changed):
                    answer = self._post(path, params)
                    self.assertIs(answer.json()["result"]["config_dirty"], changed)
                    self.assertEqual(
                        [value for value in SECRETS if value in answer.text], [],
                    )


@tagged("post_install", "-at_install")
class TestAppliedConfigIsStillUsed(_Deployed, TransactionCase):
    """What the panel does with it works for who is not Odoo's administrator."""

    def setUp(self):
        """Create the records and one user of each role.

        The jobs open cursors of their own: they share the test's.
        """
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        super().setUp()
        self._make_records()
        self.users = {group: self._user(group) for group in ROLES}
        self.manager = self.users["group_cloud_manager"]

    def test_every_role_still_sees_that_changes_are_pending(self):
        """``config_dirty`` and the names of what changed, without values."""
        self._anchor()
        for group, user in self.users.items():
            for record in (self.instance, self.host):
                with self.subTest(role=group, model=record._name):
                    record.invalidate_recordset()
                    seen = record.with_user(user)
                    self.assertFalse(seen.read(["config_dirty"])[0]["config_dirty"])
                    self.assertEqual(seen._config_drift_diff(), [])
        self.instance.postgres_password = "synthetic-changed-8"
        self.host.traefik_panel_password = "synthetic-changed-9"
        for group, user in self.users.items():
            for record, key in (
                (self.instance, "answers.postgres_password"),
                (self.host, "traefik_panel_password"),
            ):
                with self.subTest(role=group, model=record._name, changed=True):
                    self.env.flush_all()
                    record.invalidate_recordset()
                    seen = record.with_user(user)
                    self.assertTrue(seen.read(["config_dirty"])[0]["config_dirty"])
                    self.assertEqual(seen._config_drift_diff(), [key])

    def test_what_reads_it_for_a_job_works_for_who_queued_it(self):
        """The backup's names, destination and keys of the last deploy."""
        self._anchor()
        self.instance.invalidate_recordset()
        seen = self.instance.with_user(self.users["group_cloud_developer"])
        self.assertTrue(seen._backup_dst_applied())
        self.assertTrue(seen._backup_keys_applied())
        self.assertTrue(seen._possible_backup_hostnames())
        self.assertTrue(seen._stamp_applied_backup_secrets())

    def _finish(self, executor_cls, code):
        """End well a job of *code* that the panel's Administrator queued.

        :param executor_cls: the executor whose ``on_success`` runs
        :param str code: the job type
        """
        job = self.env["cloud.job"].sudo().create({
            "host_id": self.host.id, "name": code,
            "instance_id": self.instance.id if "instance" in code else False,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", code)], limit=1,
            ).id,
        })
        self.env.flush_all()
        self.env.invalidate_all()
        executor = executor_cls(
            job.with_user(self.manager), self.host.with_user(self.manager),
        )
        with patch.object(CloudJob, "enqueue", autospec=True, return_value=1):
            asyncio.run(executor.on_success({}))
        self.env.flush_all()
        self.env.invalidate_all()

    def test_a_deploy_a_rebuild_and_a_setup_still_keep_it(self):
        """Each one records what it shipped, whoever queued it."""
        for executor_cls, code, record in (
            (DeployInstanceExecutor, "deploy_instance", self.instance),
            (RebuildInstanceExecutor, "rebuild_instance", self.instance),
            (FullSetupExecutor, "full_setup", self.host),
        ):
            with self.subTest(job=code):
                record.sudo().write({
                    "applied_config_hash": False, "applied_config_snapshot": False,
                })
                self._finish(executor_cls, code)
                self.assertTrue(record.applied_config_hash)
                self.assertTrue(record.applied_config_snapshot)
                self.assertFalse(record.with_user(self.manager).config_dirty)
        logged = "\n".join(
            str(row) for row in (
                *self.env["cloud.audit.log"].sudo().search([]).mapped("details"),
                *self.env["cloud.job.log.chunk"].sudo().search([
                    ("job_id.host_id", "=", self.host.id),
                ]).mapped("content"),
                *self.env["cloud.job"].sudo().search([
                    ("host_id", "=", self.host.id),
                ]).mapped(lambda job: [job.payload, job.result]),
            )
        )
        self.assertEqual([value for value in SECRETS if value in logged], [])

    def test_the_proxies_job_still_moves_the_mark(self):
        """With only the proxies' settings changed, their job applies them."""
        self._anchor()
        self.host.trusted_proxy_ranges = "198.51.100.0/24"
        self.host.invalidate_recordset()
        self.assertTrue(self.host.config_dirty)
        self._finish(PushTrustedProxiesExecutor, "push_trusted_proxies")
        self.assertFalse(self.host.with_user(self.manager).config_dirty)
