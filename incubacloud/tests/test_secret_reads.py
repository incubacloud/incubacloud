"""Who reads each password and token the panel keeps, asked over HTTP.

Nobody by a remote call to a model: the fields are Odoo's administrator's
alone. A Developer sees an instance's passwords, and a Manager the others
the panel shows, through ``/cloud/get_secret``, which checks the role and
the record. Every value here is made up.
"""
import json
import re
from unittest.mock import patch

import boto3
from botocore.client import BaseClient

from odoo.tests import HttpCase, new_test_user, tagged

from odoo.addons.incubacloud.tests._access import ROLE_GROUPS, SYSTEM

INSTANCE = {
    "odoo_admin_password": "synthetic-read-admin",
    "odoo_admin_user_password": "synthetic-read-user",
    "postgres_password": "synthetic-read-database",
    "secret_key": "synthetic-read-chain",
    "smtp_relay_password": "synthetic-read-relay",
}
SETTINGS = {
    "github_pat": "synthetic-read-pat",
    "acme_dns_cloudflare_token": "synthetic-read-dns",
}
USER = {"cloud_webhook_url": "https://hooks.example.com/synthetic-read-hook"}

#: Any of them in an answer.
VALUE = re.compile(r"synthetic-read-[a-z]+")

DEVELOPER, MANAGER = ROLE_GROUPS[3:]


@tagged("post_install", "-at_install")
class TestSecretReads(HttpCase):
    """A portal user and each role of the panel, a member of the project."""

    def setUp(self):
        """Create one record of each kind, with a value in each secret."""
        super().setUp()
        env = self.env
        self.settings = env["cloud.settings"]._get_system()
        self.settings.write(SETTINGS)
        self.s3 = env["cloud.backup.backend"].create({
            "name": "Read S3", "backend_type": "s3", "s3_bucket": "secret-reads",
            "s3_endpoint_url": "https://s3.example.net",
            "s3_access_key_id": "READKEYID",
            "s3_secret_access_key": "synthetic-read-storage",
        })
        self.sftp = env["cloud.backup.backend"].create({
            "name": "Read SFTP", "backend_type": "sftp",
            "sftp_host": "sftp.example.net", "sftp_user": "copies",
            "sftp_auth_method": "password", "sftp_password": "synthetic-read-sftp",
        })
        # A layer on top may ask for a public address, which a test has not.
        self.patch(
            env.registry["cloud.git.provider"], "_network_policy", lambda _self: "any",
        )
        self.provider = env["cloud.git.provider"].create({
            "name": "Read GitLab", "base_url": "https://gitlab.reads.example.com",
        })
        self.credential = env["cloud.git.credential"].create({
            "provider_id": self.provider.id, "kind": "deploy",
            "username": "gitlab+deploy-token-1",
            "token": "synthetic-read-git",
        })
        self.hook = env["cloud.gitlab.hook"].create({
            "provider_id": self.provider.id, "path": "reads/addons",
            "secret": "synthetic-read-gitlab",
        })
        self.app = env["cloud.github.app"].search([], limit=1) or env[
            "cloud.github.app"
        ].create({"app_id": "424242", "private_key": "made-up"})
        self.app.webhook_secret = "synthetic-read-github"
        self.host = env["cloud.host"].create({
            "name": "secret-reads", "ip_address": "198.51.100.91",
            "user": "root", "wildcard_domain": "secret-reads.example.com",
        })
        self.project = env["cloud.project"].create({"name": "Secret reads"})
        self.instance = env["cloud.instance"].create({
            "name": "secretreads", "project_id": self.project.id,
            "environment": "staging", "host_id": self.host.id,
        } | INSTANCE)
        self.other = new_test_user(
            env, "reads_other", groups=f"base.group_user,{MANAGER}",
        )
        self.other.write(USER)
        self.secrets = [
            *((self.instance, field) for field in INSTANCE),
            *((self.settings, field) for field in SETTINGS),
            (self.s3, "s3_secret_access_key"),
            (self.sftp, "sftp_password"),
            (self.credential, "token"),
            (self.hook, "secret"),
            (self.app, "webhook_secret"),
            (self.other, "cloud_webhook_url"),
        ]

    def _sign_in(self, group):
        """Sign in as a new user of *group*, a member of the project.

        :param str group: the group's external id
        :return: the user
        """
        name = group.rpartition(".")[2]
        internal = "" if name == "group_portal" else (
            "base.group_user,base.group_allow_export,"
        )
        user = new_test_user(self.env, f"reads_{name}", groups=internal + group)
        if internal:
            self.project.member_ids = [(4, user.id)]
        self.authenticate(user.login, user.login)
        return user

    def _post(self, path, params):
        """Return the answer of a JSON-RPC call by the signed-in user."""
        return self.url_open(
            path,
            data=json.dumps({
                "jsonrpc": "2.0", "method": "call", "id": 1, "params": params,
            }),
            headers={"Content-Type": "application/json"},
        )

    def _ways(self, record, field):
        """Yield ``(method, args)`` of the ways to ask for *field* of *record*."""
        own = [("id", "=", record.id)]
        value = record.sudo()[field]
        yield "read", [record.ids, [field]]
        yield "web_read", [record.ids, {field: {}}]
        yield "search_read", [own, [field]]
        yield "export_data", [record.ids, [field]]
        yield "search_count", [[*own, (field, "=like", f"{value[:12]}%")]]
        yield "search_count", [[*own, (field, "!=", False)]]
        yield "search_read", [own, ["id"], 0, 1, field]
        yield "formatted_read_group", [own, [field], ["__count"]]

    def test_no_role_reads_one_by_a_remote_call(self):
        """Whatever the way and the role, the field is refused."""
        for group in ("base.group_portal", *ROLE_GROUPS):
            self._sign_in(group)
            for record, field in self.secrets:
                self.assertTrue(VALUE.search(record.sudo()[field]), field)
                for method, args in self._ways(record, field):
                    with self.subTest(
                        role=group, field=f"{record._name}.{field}", args=args,
                    ):
                        answer = self._post(
                            f"/web/dataset/call_kw/{record._name}/{method}",
                            {"model": record._name, "method": method,
                             "args": args, "kwargs": {}},
                        )
                        self.assertEqual(VALUE.findall(answer.text), [])
                        # An export without its permission is a UserError.
                        self.assertIn(
                            answer.json().get("error", {}).get("data", {}).get("name"),
                            ("odoo.exceptions.AccessError",
                             "odoo.exceptions.UserError"),
                        )

    def test_the_pages_say_it_is_set_and_no_value(self):
        """Each page tells a Manager that a secret is stored, not which."""
        manager = self._sign_in(MANAGER)
        manager.sudo().write(USER)
        for path, params, flags in (
            ("/cloud/get_instance", {"instance_id": self.instance.id}, (
                "has_odoo_admin_password", "has_postgres_password",
                "has_smtp_relay_password",
            )),
            ("/cloud/get_general_settings", {}, ("has_acme_dns_token",)),
            ("/cloud/get_backup_backends", {}, ()),
            ("/cloud/get_backup_backend", {"backend_id": self.s3.id}, (
                "has_s3_secret_access_key",
            )),
            ("/cloud/get_backup_backend", {"backend_id": self.sftp.id}, (
                "has_sftp_password",
            )),
            ("/cloud/get_git_providers", {}, ()),
        ):
            with self.subTest(path=path):
                answer = self._post(path, params)
                self.assertNotIn("error", answer.json())
                for flag in flags:
                    self.assertIs(answer.json()["result"][flag], True, flag)
                self.assertEqual(VALUE.findall(answer.text), [])
        # Without one, the page says so: an answer refused is not a yes.
        self.instance.write(dict.fromkeys(("smtp_relay_password",), False))
        self.settings.acme_dns_cloudflare_token = False
        answer = self._post(
            "/cloud/get_instance", {"instance_id": self.instance.id},
        ).json()["result"]
        self.assertIs(answer["has_smtp_relay_password"], False)
        answer = self._post("/cloud/get_general_settings", {}).json()["result"]
        self.assertIs(answer["has_acme_dns_token"], False)
        # Its owner alone sees the address of their webhook, to edit it.
        answer = self._post("/cloud/get_user_preferences", {}).json()["result"]
        self.assertEqual(answer["cloud_webhook_url"], USER["cloud_webhook_url"])

    def test_a_secret_is_shown_by_its_route_to_whom_it_was(self):
        """An instance's to a Developer, a destination's to a Manager."""
        for group in ("base.group_portal", *ROLE_GROUPS):
            user = self._sign_in(group)
            for record, field, least in (
                (self.instance, "odoo_admin_password", DEVELOPER),
                (self.instance, "postgres_password", DEVELOPER),
                (self.instance, "smtp_relay_password", DEVELOPER),
                (self.s3, "s3_secret_access_key", MANAGER),
            ):
                with self.subTest(role=group, field=field):
                    answer = self._post("/cloud/get_secret", {
                        "model": record._name, "record_id": record.id, "field": field,
                    })
                    self.assertEqual(
                        VALUE.findall(answer.text),
                        [record.sudo()[field]] if user.has_group(least) else [],
                    )
            for record, field in (
                (self.instance, "secret_key"),
                (self.instance, "odoo_admin_user_password"),
                (self.sftp, "sftp_password"),
                (self.other, "cloud_webhook_secret"),
            ):
                with self.subTest(role=group, field=field):
                    answer = self._post("/cloud/get_secret", {
                        "model": record._name, "record_id": record.id, "field": field,
                    })
                    self.assertEqual(VALUE.findall(answer.text), [])

    def test_a_developer_sees_none_of_an_instance_out_of_reach(self):
        """Reading with ``sudo`` does not skip the rule of the record."""
        self._sign_in(DEVELOPER)
        self.project.member_ids = [(5,)]
        answer = self._post("/cloud/get_secret", {
            "model": "cloud.instance", "record_id": self.instance.id,
            "field": "postgres_password",
        })
        self.assertEqual(VALUE.findall(answer.text), [])
        self.assertIn("error", answer.json())

    def test_who_may_change_one_still_does(self):
        """The forms save it, though whoever saves does not read it back."""
        self._sign_in(DEVELOPER)
        answer = self._post("/cloud/save_instance", {
            "instance_id": self.instance.id,
            "vals": {"postgres_password": "synthetic-read-changed"},
        })
        self.assertNotIn("error", answer.json(), answer.text)
        self.assertEqual(self.instance.postgres_password, "synthetic-read-changed")
        self._sign_in(MANAGER)
        for backend, field in (
            (self.s3, "s3_secret_access_key"), (self.sftp, "sftp_password"),
        ):
            with self.subTest(field=field):
                answer = self._post("/cloud/save_backup_backend", {
                    "backend_id": backend.id, "vals": {field: "synthetic-read-saved"},
                })
                self.assertTrue(answer.json().get("result", {}).get("ok"), answer.text)
                self.assertEqual(backend[field], "synthetic-read-saved")
        answer = self._post("/cloud/save_git_provider", {"vals": {
            "id": self.provider.id, "name": "Read GitLab",
            "base_url": self.provider.base_url,
            "credentials": [
                {"id": self.credential.id, "kind": "deploy", "namespace": "",
                 "username": "gitlab+deploy-token-1",
                 "token": "synthetic-read-token"},
                {"kind": "deploy", "namespace": "reads",
                 "username": "gitlab+deploy-token-2",
                 "token": "synthetic-read-second"},
            ],
        }})
        self.assertTrue(answer.json().get("result", {}).get("ok"), answer.text)
        self.assertEqual(
            self.provider.credential_ids.sorted("namespace").mapped("token"),
            ["synthetic-read-token", "synthetic-read-second"],
        )

    def test_a_consultant_still_changes_no_password(self):
        """Writing one asks for the role that reads it by its route."""
        self._sign_in(ROLE_GROUPS[1])
        answer = self._post("/web/dataset/call_kw/cloud.instance/write", {
            "model": "cloud.instance", "method": "write", "kwargs": {},
            "args": [self.instance.ids, {"postgres_password": "synthetic-read-no"}],
        })
        self.assertEqual(
            answer.json()["error"]["data"]["name"], "odoo.exceptions.AccessError",
        )
        self.assertEqual(
            self.instance.postgres_password, INSTANCE["postgres_password"],
        )

    def test_a_destination_is_tested_with_its_secret(self):
        """The Manager's test signs in with what the panel keeps."""
        self._sign_in(MANAGER)
        # Not ``patch.stopall``: it would stop Odoo's own test cursor too.
        client = self.enterContext(patch.object(boto3, "client", autospec=True))
        client.return_value.mock_add_spec(BaseClient)
        client.return_value.head_bucket = lambda **_kwargs: {}
        self._post("/cloud/test_backup_backend", {"backend_id": self.s3.id})
        self.assertEqual(
            client.call_args.kwargs["aws_secret_access_key"],
            "synthetic-read-storage",
        )

    def test_what_a_role_queues_reads_what_it_needs(self):
        """Code that runs as whoever queued it reads the secret elevated."""
        manager = self._sign_in(MANAGER)
        self.assertEqual(
            self.app.with_user(manager)._get_credentials().webhook_secret,
            "synthetic-read-github",
        )
        self.assertEqual(
            self.credential.with_user(manager)._git_pair()[1], "synthetic-read-git",
        )
        self.instance.write({"state": "deployed", "secret_key": False})
        Instance = self.env["cloud.instance"].with_user(manager)
        with patch.object(
            type(self.env["cloud.job"]), "enqueue", autospec=True, return_value=1,
        ) as enqueue:
            Instance.cron_capture_secret_keys()
        self.assertIn(
            self.instance.id, [call.args[2] for call in enqueue.call_args_list],
        )

    def test_the_fields_say_so(self):
        """The group is on the field, whatever asks for it."""
        for record, field in self.secrets:
            with self.subTest(field=f"{record._name}.{field}"):
                self.assertEqual(record._fields[field].groups, SYSTEM)
