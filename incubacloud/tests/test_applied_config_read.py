"""The configuration a deploy keeps is read by Odoo's administrator alone.

``applied_config_snapshot`` keeps the answers of the last deploy, so that
the panel can tell which ones changed since, and a digest instead of each
secret. Only the panel's code uses it, elevated. Every value here is made up.
"""
import asyncio
import hashlib
import importlib.util
import json
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.modules.module import get_module_path
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged

from odoo.addons.incubacloud.models.cloud_job import CloudJob
from odoo.addons.incubacloud.models.deploy_instance_executor import (
    DeployInstanceExecutor,
)
from odoo.addons.incubacloud.models.encrypted_char import EncryptedFieldMixin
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

    def _anchor_as_before(self):
        """Record both as a deploy did until 1.0.278, with the values."""
        for record in (self.instance, self.host):
            snapshot = json.loads(json.dumps(
                record._render_config_snapshot(), sort_keys=True, default=str,
            ))
            record.sudo().write({
                "applied_config_snapshot": snapshot,
                "applied_config_hash": self._digest(snapshot),
            })
        kept = self._kept()
        for value in SECRETS:
            self.assertIn(value, kept, "the copy holds what the test looks for")

    @staticmethod
    def _digest(snapshot):
        """Return the hash a deploy records of *snapshot*."""
        raw = json.dumps(snapshot, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()

    def _kept(self):
        """Return what both records keep, as text."""
        return json.dumps([
            record.sudo().applied_config_snapshot
            for record in (self.instance, self.host)
        ])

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
        self._anchor_as_before()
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
        for method in ("read_group", "formatted_read_group"):
            yield method, model, method, [own, ["id:count"], [field]] if (
                method == "read_group"
            ) else [own, [field], ["__count"]], {}
        job = self.job.ids
        yield "export of a job", "cloud.job", "export_data", [
            job, [f"{link}/{field}"],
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

    def test_the_pages_say_what_is_pending_and_no_value(self):
        """The notice of changes not applied stays; its values never travel."""
        self._anchor()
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
        self.registry_enter_test_mode()
        super().setUp()
        self._make_records()
        self.users = {group: self._user(group) for group in ROLES}
        self.manager = self.users["group_cloud_manager"]

    def test_what_is_kept_holds_no_secret(self):
        """A digest instead of each one, of the record's own."""
        self._anchor()
        kept = self._kept()
        self.assertEqual([value for value in SECRETS if value in kept], [])
        answers = self.instance.applied_config_snapshot["answers"]
        for name in self.instance._SECRET_ANSWERS:
            with self.subTest(answer=name):
                self.assertTrue(answers[name].startswith("hmac:"))
        self.assertEqual(answers["backup_dst"], self.instance.instance_backup_dst)
        # The same password on another instance, or elsewhere in this one,
        # does not show as the same.
        twin = self.instance.copy({
            "name": "twin",
            "project_id": self.env["cloud.project"].create({"name": "Twin"}).id,
        })
        same = {"postgres_password": "x", "odoo_admin_password": "x"}
        digests = [
            *self.instance._conceal_answers(same).values(),
            *twin._conceal_answers(same).values(),
        ]
        self.assertEqual(len(set(digests)), 4)
        self.assertEqual(
            self.instance._conceal_answers({"smtp_relay_password": ""}),
            {"smtp_relay_password": ""},
        )

    def test_no_encrypted_field_reaches_it(self):
        """Nor would one added later to an answer or to a host's files."""
        for record in (
            self.instance, self.host, self.instance.backup_backend_id,
            self.env["cloud.settings"]._get_system(),
        ):
            values = {
                name: record[name] for name, field in record._fields.items()
                if isinstance(field, EncryptedFieldMixin) and field.store
                and isinstance(record[name], str) and record[name]
            }
            shown = json.dumps(
                [self.instance._config_snapshot(), self.host._config_snapshot()],
                default=str,
            )
            for name, value in values.items():
                with self.subTest(field=f"{record._name}.{name}"):
                    self.assertFalse(value in shown, "kept as it is")

    def _migrate(self):
        """Run the update's step that rewrites what was kept."""
        path = (
            f"{get_module_path('incubacloud')}/migrations/1.0.278/"
            "end-applied-config.py"
        )
        spec = importlib.util.spec_from_file_location("ic_end_1_0_278", path)
        step = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(step)
        self.env.flush_all()
        step.migrate(self.env.cr, "1.0.277")
        self.env.invalidate_all()

    def test_the_update_rewrites_what_was_kept(self):
        """No secret is left, and nobody gains or loses a pending change."""
        self._anchor_as_before()
        self._migrate()
        kept = self._kept()
        self.assertEqual([value for value in SECRETS if value in kept], [])
        for record in (self.instance, self.host):
            self.assertFalse(record.config_dirty)
        self.assertTrue(self.instance._backup_keys_applied())
        # With a change pending: the same one, by its name.
        self._anchor_as_before()
        self.instance.postgres_password = "synthetic-changed-8"
        self.host.traefik_panel_password = "synthetic-changed-9"
        self._migrate()
        self.assertEqual(
            self.instance._config_drift_diff(), ["answers.postgres_password"],
        )
        self.assertEqual(self.host._config_drift_diff(), ["traefik_panel_password"])
        for record in (self.instance, self.host):
            self.assertTrue(record.config_dirty)
        # A second run, as a renumbered update makes, leaves it as it is.
        before = self._kept()
        self._migrate()
        self.assertEqual(self._kept(), before)

    def test_a_deployed_password_goes_back_to_the_one_kept_as_a_digest(self):
        """Changed here before the rule, the deployed one is saved and no other.

        Whether a deploy of this version kept it or the update rewrote it.
        """
        deployed = INSTANCE_SECRETS["postgres_password"]
        self.instance._transition("deployed")
        for updated in (False, True):
            with self.subTest(rewritten_by_the_update=updated):
                if updated:
                    self._anchor_as_before()
                    self._migrate()
                else:
                    self._anchor()
                self.env.flush_all()
                with patch.object(
                    type(self.instance), "_deployed_change_refusal",
                    autospec=True, return_value=None,
                ):
                    self.instance.postgres_password = "synthetic-changed-8"
                kept = self.instance.applied_config_snapshot["answers"]
                for value in ("synthetic-other-9", kept["postgres_password"]):
                    with self.assertRaisesRegex(UserError, "cannot change once"):
                        self.instance.write({"postgres_password": value})
                self.instance.write({"postgres_password": deployed})
                self.assertEqual(self.instance.postgres_password, deployed)

    def test_the_update_rewrites_whatever_a_free_text_says(self):
        """A text with the digest's mark in it hides no secret."""
        self.instance.odoo_conf = "[options]\n; hmac: on"
        self.host.traefik_yml = f"{self.host.traefik_yml or ''}\n# hmac: on"
        self._anchor_as_before()
        self._migrate()
        kept = self._kept()
        self.assertEqual([value for value in SECRETS if value in kept], [])

    def test_the_update_rewrites_a_hash_without_its_snapshot(self):
        """Anchored before snapshots were kept: clean stays clean."""
        self._anchor_as_before()
        self.instance.applied_config_snapshot = False
        self.host.applied_config_snapshot = False
        self.host.wildcard_domain = "moved.example.com"
        self._migrate()
        self.assertFalse(self.instance.config_dirty)
        self.assertTrue(self.instance._backup_keys_applied())
        self.assertTrue(self.host.config_dirty)
        self.assertFalse(self.host.applied_config_snapshot)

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
        self.instance.smtp_relay_password = "synthetic-changed-8"
        self.host.traefik_panel_password = "synthetic-changed-9"
        for group, user in self.users.items():
            for record, key in (
                (self.instance, "answers.smtp_relay_password"),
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
