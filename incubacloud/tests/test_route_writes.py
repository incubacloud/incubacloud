"""What only a route writes: with superuser rights, once it checked the role.

Servers, backup destinations, Git providers, tags and the consoles' sessions
hang from no rule of a record, so no role of the panel may write them with a
direct call. Their pages save them through a route that checks the role, reads
the record as the user and then writes the fields it knows.

Called here over HTTP, as the pages do, by a user of each role who does not
administer Odoo.
"""
import ast
import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from odoo import fields
from odoo.exceptions import AccessError
from odoo.http import Request
from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tests.common import TransactionCase

from odoo.addons.incubacloud.controllers import (
    host_terminal,
    terminal,
    terminal_proxy_mixin,
)
from odoo.addons.incubacloud.controllers._data_load import _routes_ops
from odoo.addons.incubacloud.controllers._data_load._routes_backends import (
    BackendsMixin,
)
from odoo.addons.incubacloud.controllers._data_load._routes_crud import CrudMixin
from odoo.addons.incubacloud.models.cloud_host import CloudHost
from odoo.addons.incubacloud.models.delete_host_executor import DeleteHostExecutor
from odoo.addons.incubacloud.models.full_setup_executor import FullSetupExecutor
from odoo.addons.incubacloud.models.host_metrics_executor import HostMetricsExecutor
from odoo.addons.incubacloud.models.host_probe_executor import HostProbeExecutor
from odoo.addons.incubacloud.models.host_reboot_executor import (
    HostRebootCheckExecutor,
    HostRebootExecutor,
)
from odoo.addons.incubacloud.models.push_edge_guard_executor import (
    PushEdgeGuardExecutor,
)
from odoo.addons.incubacloud.models.push_trusted_proxies_executor import (
    PushTrustedProxiesExecutor,
)
from odoo.addons.incubacloud.models.sync_direct_path_executor import (
    SyncDirectPathExecutor,
)
from odoo.addons.incubacloud.models.transport import SSHTransport
from odoo.addons.incubacloud.tests._access import ROLE_GROUPS
from odoo.addons.incubacloud.tests._direct import make_host

_MANAGER = "incubacloud.group_cloud_manager"
_DEVELOPER = "incubacloud.group_cloud_developer"
_CONSULTANT = "incubacloud.group_cloud_consultant"
_ACCESS_ERROR = "odoo.exceptions.AccessError"

#: The models only a route writes. The executors' hooks write the first one
#: too, in the environment of whoever asked for the job.
ROUTE_WRITTEN = (
    "cloud.host", "cloud.host.whitelist", "cloud.host.session",
    "cloud.instance.session", "cloud.backup.backend", "cloud.git.provider",
    "cloud.git.credential", "cloud.tag", "cloud.host.tag", "cloud.instance.tag",
)


@tagged("post_install", "-at_install")
class TestTheRoutesWrite(HttpCase):

    def setUp(self):
        super().setUp()
        self.users = {
            group: new_test_user(
                self.env, login=f"rw_{group.rpartition('.')[2]}",
                groups=f"base.group_user,{group}",
            )
            for group in ROLE_GROUPS
        }
        self.manager = self.users[_MANAGER]
        self.host = make_host(self.env, "rw-host", "46.4.0.81")
        # Where a layer checks the provider's address, nothing is resolved.
        Provider = type(self.env["cloud.git.provider"])
        if hasattr(Provider, "_check_public_address"):
            self.startPatcher(
                patch.object(Provider, "_check_public_address", autospec=True),
            )

    def _sign_in(self, user):
        """Open the session of *user*."""
        self.authenticate(user.login, user.login)

    def _each_role(self):
        """Sign in as each role, one by one."""
        for group, user in self.users.items():
            self._sign_in(user)
            yield group, user

    def _post(self, route, **params):
        """Return the JSON-RPC answer of *route* to the signed-in user."""
        answer = self.url_open(
            route,
            data=json.dumps({
                "jsonrpc": "2.0", "method": "call", "id": 1, "params": params,
            }),
            headers={"Content-Type": "application/json"},
        ).json()
        self.env.invalidate_all()
        return answer

    def _call_kw(self, model, method, args):
        """Return the answer to a direct call of *method* of *model*."""
        return self._post(
            f"/web/dataset/call_kw/{model}/{method}",
            model=model, method=method, args=args, kwargs={},
        )

    def _error(self, answer):
        """Return the name of the exception of *answer*, or None."""
        return answer.get("error", {}).get("data", {}).get("name")

    def _records(self):
        """Return, by model, a record of each and the values of another one."""
        provider = self.env["cloud.git.provider"].create({
            "name": "RW Git", "base_url": "https://git.rw.example.test",
        })
        instance = self.env["cloud.instance"].create({
            "name": "rw", "host_id": self.host.id, "environment": "staging",
            "project_id": self.env["cloud.project"].create({"name": "RW"}).id,
        })
        values = {
            "cloud.host": {
                "name": "rw-other", "ip_address": "46.4.0.82", "user": "root",
                "wildcard_domain": "rw-other.example.com",
            },
            "cloud.host.whitelist": {
                "host_id": self.host.id, "hostname": "rw.example.test",
            },
            "cloud.host.session": {
                "host_id": self.host.id, "session_id": "rw-host",
                "user_id": self.manager.id,
            },
            "cloud.instance.session": {
                "instance_id": instance.id, "session_id": "rw-instance",
                "service": "odoo", "user_id": self.manager.id,
            },
            "cloud.backup.backend": {
                "name": "RW copies", "s3_bucket": "rw-bucket",
            },
            "cloud.git.provider": {
                "name": "RW Git 2", "base_url": "https://git2.rw.example.test",
            },
            "cloud.git.credential": {
                "provider_id": provider.id, "namespace": "rw", "kind": "deploy",
                "username": "rw", "token": "gldt-routewrites1",
            },
            "cloud.tag": {"name": "RW"},
            "cloud.host.tag": {"name": "RW"},
            "cloud.instance.tag": {"name": "RW"},
        }
        self.assertEqual(set(values), set(ROUTE_WRITTEN))
        return {
            model: (
                # Without an instance, which would keep it by itself.
                make_host(self.env, "rw-empty", "46.4.0.80")
                if model == "cloud.host" else self.env[model].create(vals),
                vals,
            )
            for model, vals in values.items()
        }

    def test_no_role_writes_them_with_a_direct_call(self):
        records = self._records()
        for _group, user in self._each_role():
            for model, (record, vals) in records.items():
                other = {
                    key: f"{value}-2" if key in (
                        "name", "session_id", "namespace", "hostname",
                    ) else value
                    for key, value in vals.items()
                }
                for method, args in (
                    ("create", [other]),
                    ("write", [[record.id], {"display_name": "changed"}]),
                    ("unlink", [[record.id]]),
                ):
                    with self.subTest(user=user.login, model=model, method=method):
                        before = self.env[model].search_count([])
                        answer = self._call_kw(model, method, args)
                        self.assertEqual(self._error(answer), _ACCESS_ERROR, answer)
                        self.assertEqual(self.env[model].search_count([]), before)

    def test_a_server_is_created_saved_and_deleted_by_who_manages_them(self):
        tag = self.env["cloud.host.tag"].create({"name": "rw servers"})
        for group, user in self._each_role():
            with self.subTest(user=user.login):
                name = f"rw-{group.rpartition('_')[2]}"
                vals = {
                    "name": name, "ip_address": "46.4.0.83", "port": "2222",
                    "user": "root", "login_type": "ssh_key",
                    "wildcard_domain": f"{name}.example.com",
                    "tag_ids": [tag.id],
                    # Not a field of the form: dropped, whoever sends it.
                    "status": "compatible", "hardened": True,
                }
                answer = self._post("/cloud/create_host", vals=vals)
                if group != _MANAGER:
                    self.assertEqual(self._error(answer), _ACCESS_ERROR, answer)
                    answer = self._post(
                        "/cloud/save_host", host_id=self.host.id,
                        vals={"name": "taken"},
                    )
                    self.assertEqual(self._error(answer), _ACCESS_ERROR, answer)
                    answer = self._post("/cloud/delete_host", host_id=self.host.id)
                    self.assertEqual(self._error(answer), _ACCESS_ERROR, answer)
                    self.assertEqual(self.host.name, "rw-host")
                    continue
                host = self.env["cloud.host"].browse(answer["result"]["id"])
                self.assertEqual(host.port, 2222)
                self.assertEqual(host.tag_ids, tag)
                self.assertEqual(host.create_uid, user)
                self.assertNotEqual(host.status, "compatible")
                self.assertFalse(host.hardened)
                self.assertTrue(host.whitelist_ids)
                self.assertEqual(host.whitelist_ids.create_uid, user)

                answer = self._post("/cloud/save_host", host_id=host.id, vals={
                    "name": "rw-saved", "tag_ids": [], "hardened": True,
                    "traefik_panel_password": "typed-by-hand",
                    "whitelist": ["pypi.org", " ", "github.com"],
                })
                self.assertEqual(answer.get("result"), {"ok": True}, answer)
                self.assertEqual(host.name, "rw-saved")
                self.assertFalse(host.tag_ids)
                self.assertFalse(host.hardened)
                self.assertEqual(host.traefik_panel_password, "typed-by-hand")
                self.assertEqual(
                    sorted(host.whitelist_ids.mapped("hostname")),
                    ["github.com", "pypi.org"],
                )
                self.assertEqual(host.write_uid, user)
                logs = self.env["cloud.audit.log"].search([
                    ("host_id", "=", host.id),
                ])
                self.assertIn("Host created", logs.mapped("action"))
                self.assertIn("Config changed", logs.mapped("action"))
                self.assertEqual(logs.user_id, user)

                answer = self._post("/cloud/delete_host", host_id=host.id)
                self.assertEqual(answer.get("result"), {"ok": True}, answer)
                self.assertFalse(host.exists())
                deleted = self.env["cloud.audit.log"].search([
                    ("action", "=", "Host deleted"), ("details", "=", "rw-saved"),
                ])
                self.assertEqual(deleted.user_id, user)

    def test_a_deleted_server_with_jobs_is_archived(self):
        self.env["cloud.job"].create({
            "name": "rw", "host_id": self.host.id, "state": "done",
            "job_type_id": self.env.ref("incubacloud.host_probe").id,
        })
        self._sign_in(self.manager)
        answer = self._post("/cloud/delete_host", host_id=self.host.id)
        self.assertEqual(answer.get("result"), {"ok": True}, answer)
        self.assertFalse(self.host.active)

    def test_an_unknown_tag_is_left_out(self):
        """Only the tags the user sees are put on the server."""
        tag = self.env["cloud.host.tag"].create({"name": "rw known"})
        gone = self.env["cloud.host.tag"].create({"name": "rw gone"})
        gone_id = gone.id
        gone.unlink()
        self._sign_in(self.manager)
        answer = self._post("/cloud/save_host", host_id=self.host.id, vals={
            "tag_ids": [tag.id, gone_id],
        })
        self.assertEqual(answer.get("result"), {"ok": True}, answer)
        self.assertEqual(self.host.tag_ids, tag)

    def test_the_asker_s_address_is_added_by_the_hardening(self):
        self._sign_in(self.manager)
        with patch.object(
            CloudHost, "_ssh_access_preview", autospec=True,
            return_value={"person": "offer", "person_ip": "46.4.0.99"},
        ), patch.object(
            type(self.env["cloud.job"]), "enqueue", autospec=True, return_value=7,
        ) as enqueue:
            answer = self._post(
                "/cloud/apply_host_hardening", host_id=self.host.id,
                allow_ip="46.4.0.99",
            )
        self.assertIs(answer.get("result", {}).get("ok"), True, answer)
        self.assertEqual(self.host.allowed_ssh_ips, "46.4.0.99")
        # Asked for by the user, with the user's rights.
        asked = enqueue.call_args.args[0].env
        self.assertEqual((asked.uid, asked.su), (self.manager.id, False))

    def test_a_backup_destination_is_written_by_an_administrator(self):
        backend = self.env["cloud.backup.backend"].create({
            "name": "RW kept", "s3_bucket": "rw-kept",
        })
        for group, user in self._each_role():
            with self.subTest(user=user.login):
                answer = self._post("/cloud/create_backup_backend", vals={
                    "name": "RW new", "backend_type": "s3", "s3_bucket": "rw-new",
                    "s3_secret_access_key": "typed",
                    # The platform's: dropped.
                    "managed_reservation_id": "7",
                })
                if group != _MANAGER:
                    self.assertEqual(self._error(answer), _ACCESS_ERROR, answer)
                    for route, params in (
                        ("save", {"vals": {"name": "taken"}}), ("delete", {}),
                    ):
                        answer = self._post(
                            f"/cloud/{route}_backup_backend",
                            backend_id=backend.id, **params,
                        )
                        self.assertEqual(self._error(answer), _ACCESS_ERROR, answer)
                    self.assertEqual(backend.name, "RW kept")
                    continue
                new = self.env["cloud.backup.backend"].browse(answer["result"]["id"])
                self.assertEqual(new.create_uid, user)
                self.assertFalse(new.managed_reservation_id)
                answer = self._post(
                    "/cloud/save_backup_backend", backend_id=new.id,
                    vals={"name": "RW saved", "retention_owner": "lifecycle"},
                )
                self.assertIs(answer.get("result", {}).get("ok"), True, answer)
                self.assertEqual(new.name, "RW saved")
                self.assertTrue(new.retention_owner_declared)
                answer = self._post(
                    "/cloud/get_secret", model="cloud.backup.backend",
                    record_id=new.id, field="s3_secret_access_key",
                )
                self.assertEqual(answer.get("result"), {"value": "typed"}, answer)
                answer = self._post("/cloud/delete_backup_backend", backend_id=new.id)
                self.assertEqual(answer.get("result"), {"ok": True}, answer)
                self.assertFalse(new.exists())

    def test_a_password_is_shown_to_who_manages_its_record(self):
        """Below, refused as before: whoever could not write it."""
        backend = self.env["cloud.backup.backend"].create({
            "name": "RW secret", "s3_bucket": "rw", "s3_secret_access_key": "s3",
        })
        self.host.sudo().password = "root-password"
        for group, user in self._each_role():
            for record, field, value in (
                (self.host, "password", "root-password"),
                (backend, "s3_secret_access_key", "s3"),
            ):
                with self.subTest(user=user.login, model=record._name):
                    answer = self._post(
                        "/cloud/get_secret", model=record._name,
                        record_id=record.id, field=field,
                    )
                    if group == _MANAGER:
                        self.assertEqual(
                            answer.get("result"), {"value": value}, answer,
                        )
                    else:
                        self.assertEqual(self._error(answer), _ACCESS_ERROR, answer)

    def test_a_git_provider_is_written_by_an_administrator(self):
        kept = self.env["cloud.git.provider"].create({
            "name": "RW kept", "base_url": "https://kept.rw.example.test",
        })
        vals = {
            "name": "RW", "base_url": "https://new.rw.example.test",
            "credentials": [{
                "namespace": "rw", "kind": "deploy", "username": "rw",
                "token": "gldt-routewrites1",
            }, {
                "namespace": "rw/two", "kind": "deploy", "username": "rw",
                "token": "gldt-routewrites2",
            }],
        }
        for group, user in self._each_role():
            with self.subTest(user=user.login):
                answer = self._post("/cloud/save_git_provider", vals=vals)
                if group != _MANAGER:
                    self.assertEqual(self._error(answer), _ACCESS_ERROR, answer)
                    answer = self._post(
                        "/cloud/delete_git_provider", provider_id=kept.id,
                    )
                    self.assertEqual(self._error(answer), _ACCESS_ERROR, answer)
                    self.assertTrue(kept.exists())
                    continue
                self.assertIs(answer.get("result", {}).get("ok"), True, answer)
                saved = answer["result"]["provider"]
                provider = self.env["cloud.git.provider"].browse(saved["id"])
                self.assertEqual(provider.create_uid, user)
                self.assertEqual(len(provider.credential_ids), 2)
                self.assertEqual(provider.credential_ids.create_uid, user)
                row = saved["credentials"][0]
                answer = self._post("/cloud/save_git_provider", vals={
                    "id": provider.id, "name": "RW saved",
                    "base_url": provider.base_url,
                    "credentials": [{
                        "id": row["id"], "namespace": "rw/other",
                        "kind": "deploy", "username": "rw", "token": "",
                    }],
                })
                self.assertIs(answer.get("result", {}).get("ok"), True, answer)
                self.assertEqual(provider.name, "RW saved")
                self.assertEqual(
                    provider.credential_ids.mapped("namespace"), ["rw/other"],
                )
                self.assertTrue(provider.credential_ids.sudo().token)
                answer = self._post(
                    "/cloud/delete_git_provider", provider_id=provider.id,
                )
                self.assertEqual(answer.get("result"), {"ok": True}, answer)
                self.assertFalse(provider.exists())

    def test_a_tag_is_created_from_consultant_up(self):
        for group, user in self._each_role():
            for scope, model in (
                ("project", "cloud.tag"), ("host", "cloud.host.tag"),
                ("instance", "cloud.instance.tag"),
            ):
                with self.subTest(user=user.login, scope=scope):
                    name = f"rw {scope} {user.login}"
                    answer = self._post("/cloud/create_tag", name=name, scope=scope)
                    tag = self.env[model].search([("name", "=", name)])
                    if group == ROLE_GROUPS[0]:
                        self.assertEqual(self._error(answer), _ACCESS_ERROR, answer)
                        self.assertFalse(tag)
                    else:
                        self.assertEqual(answer["result"]["id"], tag.id)
                        self.assertEqual(tag.create_uid, user)

    def _consoles(self):
        """Stub what a console needs of a server: SSH and its process."""
        self.startPatcher(patch.object(
            type(self.host), "ssh_connect_kwargs", autospec=True,
            side_effect=lambda host: {
                "host": "46.4.0.81", "port": 22, "username": "root",
                "known_hosts": None, "client_keys": None,
            },
        ))
        for module in (terminal, host_terminal):
            self.startPatcher(patch.object(
                module, "spawn_subprocess", autospec=True,
                return_value=(45678, 4242),
            ))
        self.startPatcher(patch.object(
            terminal_proxy_mixin.TerminalProxyMixin, "_proxy", autospec=True,
            return_value={"ok": True},
        ))

    def test_the_server_s_console_keeps_its_session(self):
        self._consoles()
        for group, user in self._each_role():
            with self.subTest(user=user.login):
                answer = self._post("/cloud/host_terminal/open", host_id=self.host.id)
                session = self.env["cloud.host.session"].search([
                    ("host_id", "=", self.host.id),
                ])
                if group != _MANAGER:
                    self.assertEqual(self._error(answer), _ACCESS_ERROR, answer)
                    self.assertFalse(session)
                    continue
                self.assertIs(answer.get("result", {}).get("ok"), True, answer)
                self.assertEqual(session.user_id, user)
                self.assertEqual(session.create_uid, user)
                self._post(f"/cloud/host_terminal/{session.session_id}/close")
                self.assertEqual(session.state, "closed")
                self.assertEqual(session.close_reason, "user")

    def test_an_instance_s_console_keeps_its_session(self):
        self._consoles()
        instance = self.env["cloud.instance"].create({
            "name": "rwshell", "host_id": self.host.id, "environment": "staging",
            "project_id": self.env["cloud.project"].create({"name": "RW shell"}).id,
        })
        instance._transition("deployed")
        instance.sudo().write({"running": True, "compose_services": "odoo,db"})
        self.env.flush_all()
        for group, user in self._each_role():
            with self.subTest(user=user.login):
                answer = self._post(
                    "/cloud/terminal/open", instance_id=instance.id, service="odoo",
                )
                session = self.env["cloud.instance.session"].search([
                    ("instance_id", "=", instance.id), ("user_id", "=", user.id),
                ])
                if group not in (_DEVELOPER, _MANAGER):
                    self.assertEqual(self._error(answer), _ACCESS_ERROR, answer)
                    self.assertFalse(session)
                    continue
                self.assertIs(answer.get("result", {}).get("ok"), True, answer)
                self.assertEqual(session.create_uid, user)
                self._post(f"/cloud/terminal/{session.session_id}/close")
                self.assertEqual(session.state, "closed")

    def test_a_console_of_another_user_is_not_closed(self):
        self._consoles()
        session = self.env["cloud.host.session"].create({
            "host_id": self.host.id, "session_id": "rw-theirs",
            "user_id": self.env.ref("base.user_admin").id,
        })
        self._sign_in(self.manager)
        self._post("/cloud/host_terminal/rw-theirs/close")
        self.assertEqual(session.state, "open")


@tagged("post_install", "-at_install")
class TestTheFieldsOfTheRoutes(TransactionCase):
    """What a route lets through is what its role could write itself."""

    def _allowed(self, mixin, name):
        """Return the fields every controller built on *mixin* lets through."""
        found, pending = set(getattr(mixin, name)), [mixin]
        while pending:
            for controller in pending.pop().__subclasses__():
                found |= set(getattr(controller, name))
                pending.append(controller)
        return found

    def test_no_field_of_a_higher_group_is_let_through(self):
        manager = new_test_user(
            self.env, login="rw_fields", groups=f"base.group_user,{_MANAGER}",
        )
        for mixin, name, model, elevated in (
            (CrudMixin, "_HOST_ALLOWED", "cloud.host",
             set(CloudHost._CREDENTIAL_FIELDS)),
            (BackendsMixin, "_BACKUP_BACKEND_ALLOWED", "cloud.backup.backend", set()),
        ):
            Model = self.env[model].with_user(manager)
            for field in sorted(self._allowed(mixin, name) - elevated):
                with self.subTest(model=model, field=field):
                    self.assertTrue(
                        Model._has_field_access(Model._fields[field], "write"),
                    )


@tagged("post_install", "-at_install")
class TestTheModelsOwnWrites(TransactionCase):
    """What a method writes for a role that may not write the model."""

    def setUp(self):
        super().setUp()
        self.manager = new_test_user(
            self.env, login="rw_methods", groups=f"base.group_user,{_MANAGER}",
        )
        self.host = make_host(
            self.env, "rw-methods", "46.4.0.84", login_type="ssh_key",
        )

    def test_a_missing_key_is_generated(self):
        public = self.host.with_user(self.manager)._generate_missing_ssh_key()
        self.assertTrue(public)
        self.assertTrue(self.host.sudo().key_file)
        self.assertEqual(self.host.write_uid, self.manager)

    def test_the_sessions_page_revokes_a_git_token(self):
        Provider = type(self.env["cloud.git.provider"])
        if hasattr(Provider, "_check_public_address"):
            self.startPatcher(
                patch.object(Provider, "_check_public_address", autospec=True),
            )
        provider = self.env["cloud.git.provider"].create({
            "name": "RW doors", "base_url": "https://doors.rw.example.test",
        })
        credential = self.env["cloud.git.credential"].create({
            "provider_id": provider.id, "namespace": "rw", "kind": "deploy",
            "username": "rw", "token": "gldt-routewrites1",
        })
        developer = new_test_user(
            self.env, login="rw_doors", groups=f"base.group_user,{_DEVELOPER}",
        )
        self.assertFalse(developer._ic_revoke_door("git_token", credential.id))
        self.assertTrue(credential.exists())
        self.assertTrue(self.manager._ic_revoke_door("git_token", credential.id))
        self.assertFalse(credential.exists())

    def test_the_known_keys_are_edited_by_who_manages_servers(self):
        with patch.object(
            type(self.host), "_security_logs_available", autospec=True,
            return_value=True,
        ):
            host = self.host.with_user(self.manager)
            self.assertIs(host._security_known_keys_answer(True)["can_edit"], True)
            host._security_known_keys_check()
            developer = new_test_user(
                self.env, login="rw_keys", groups=f"base.group_user,{_DEVELOPER}",
            )
            with self.assertRaises(AccessError):
                self.host.with_user(developer)._security_known_keys_check()

    def test_an_import_creates_the_destination_of_its_copies(self):
        """As the Administrator who imports, over the instance found."""
        instance = self.env["cloud.instance"].create({
            "name": "rwimport", "host_id": self.host.id, "environment": "staging",
            "project_id": self.env["cloud.project"].create({"name": "RW import"}).id,
        })
        env = self.env(user=self.manager)
        fake = MagicMock(spec=Request)
        fake.env = env
        with patch.object(_routes_ops, "request", fake):
            controller = _routes_ops.OpsMixin()
            controller._sec = lambda: env["cloud.security.mixin"]
            controller._import_backup_backend(
                instance.with_env(env),
                {"backup_dst": "boto3+s3://rw-bucket/path", "project_name": "rw-import"},
                {"AWS_ACCESS_KEY_ID": "id", "AWS_SECRET_ACCESS_KEY": "secret"},
            )
        backend = self.env["cloud.backup.backend"].search([
            ("name", "=", "S3 rw-import"),
        ])
        self.assertEqual(backend.create_uid, self.manager)
        self.assertEqual(backend.s3_bucket, "rw-bucket")
        self.assertEqual(instance.backup_backend_id, backend)


@tagged("post_install", "-at_install")
class TestTheServersJobsRecordTheirResult(TransactionCase):
    """A job of a server runs as whoever asked for it, without more rights.

    The scheduled actions' user asks for most of them, an Administrator for
    the rest; neither writes a server.
    """

    def setUp(self):
        self.registry_enter_test_mode()
        super().setUp()
        self.askers = (
            new_test_user(
                self.env, login="rw_jobs", groups=f"base.group_user,{_MANAGER}",
            ),
            self.env.ref("incubacloud.user_incubacloud_cron"),
        )
        Host = type(self.env["cloud.host"])
        self.startPatcher(patch.object(
            Host, "_enqueue_observability", autospec=True, return_value=False,
        ))
        self.startPatcher(patch.object(
            Host, "_enqueue_direct_sync", autospec=True, return_value=False,
        ))

    def _each_asker(self, executor_class, code, **vals):
        """Yield a new server and the executor of its job, by each asker."""
        for number, user in enumerate(self.askers):
            host = make_host(
                self.env, f"rw-{code.replace('_', '-')}-{number}",
                f"46.4.0.{85 + number}", **vals,
            )
            job = self.env["cloud.job"].create({
                "name": code, "host_id": host.id,
                "job_type_id": self.env["cloud.job.type"].search(
                    [("code", "=", code)], limit=1,
                ).id,
            }).with_user(user)
            self.assertFalse(job.env.su)
            yield host, executor_class(job, host.with_user(user))

    def _run(self, hook):
        """Run the coroutine *hook* and read again what it wrote."""
        asyncio.run(hook)
        self.env.flush_all()
        self.env.invalidate_all()

    def test_the_metrics(self):
        for host, executor in self._each_asker(HostMetricsExecutor, "host_metrics"):
            executor._cpu_cores, executor._ram_total_gb = 4, 8.0
            executor._disk_usage, executor._disk_free_gb = 96.0, 2.0
            host.status = "compatible"
            self._run(executor.on_success({}))
            self.assertEqual(host.cpu_cores, 4)
            self.assertEqual(host.status, "degraded")
            executor._disk_usage, executor._disk_free_gb = 10.0, 90.0
            self._run(executor.on_success({}))
            self.assertEqual(host.status, "compatible")

    def test_the_check(self):
        for check in ("_check_edge_guard", "_check_shared_guard"):
            self.startPatcher(
                patch.object(HostProbeExecutor, check, autospec=True),
            )
        for host, executor in self._each_asker(HostProbeExecutor, "host_probe"):
            executor._missing_tools = []
            self._run(executor.on_success({}))
            self.assertEqual(host.status, "compatible")
            executor._missing_tools = ["git"]
            self._run(executor.on_success({}))
            self.assertEqual(host.status, "degraded")
            executor._unsupported_os = "Plan 9"
            self._run(executor.on_success({}))
            self.assertEqual(host.status, "unsupported")
            host.status = "compatible"
            self._run(executor.on_failure({}, ["no answer"]))
            self.assertEqual(host.status, "unsupported")

    def test_the_full_setup(self):
        for host, executor in self._each_asker(FullSetupExecutor, "full_setup"):
            executor._job_dir_created = True
            with patch.object(
                FullSetupExecutor, "_queue_first_measure", autospec=True,
            ), patch.object(FullSetupExecutor, "_upload_files", autospec=True):
                self._run(executor.before_execute(MagicMock(spec=SSHTransport)))
                self.assertEqual(host.status, "checking")
                self._run(executor.on_success({}))
            self.assertEqual(host.status, "compatible")
            self.assertTrue(host.traefik_deployed)
            executor._low_disk_gb = None
            self._run(executor.on_failure({}, ["boom"]))
            self.assertEqual(host.status, "unsupported")
            executor._low_disk_gb = 1.0
            self._run(executor.on_failure({}, ["boom"]))
            self.assertEqual(host.status, "degraded")

    def test_the_restart_s_check_and_the_restart(self):
        out = "IC_BOOT_ID=boot-1\nIC_REBOOT_REQUIRED=1\nIC_REBOOT_PKGS=linux\n"
        for host, executor in self._each_asker(
            HostRebootCheckExecutor, "host_reboot_check",
        ):
            self._run(executor.on_success({"Check": {"stdout": out}}))
            self.assertEqual(host.reboot_boot_id, "boot-1")
            self.assertTrue(host.reboot_required_since)
        for host, executor in self._each_asker(HostRebootExecutor, "host_reboot"):
            executor._verdict = ("done", "")
            self._run(executor.on_success({
                "Back": {"stdout": "boot-2"},
                "Verify": {"stdout": "IC_REBOOT_REQUIRED=0\n", "exit_status": 0},
            }))
            self.assertEqual(host.reboot_boot_id, "boot-2")

    def test_the_proxies_the_direct_list_and_the_edge_guard(self):
        for host, executor in self._each_asker(
            PushTrustedProxiesExecutor, "push_trusted_proxies",
            trusted_proxy_ranges="198.51.100.0/24",
        ):
            self._run(executor.on_success({}))
            self.assertIn("198.51.100.0/24", host.trusted_proxies_shipped)
        for host, executor in self._each_asker(
            SyncDirectPathExecutor, "sync_direct_path", direct_port_shipped=9443,
        ):
            executor._peers, executor._names = ["46.4.0.70/32"], []
            executor._left_out = []
            self._run(executor.on_success({}))
            self.assertEqual(host.direct_allowlist_shipped, "46.4.0.70/32")
        for host, executor in self._each_asker(
            PushEdgeGuardExecutor, "push_edge_guard", traefik_deployed=True,
        ):
            executor._document = "guard"
            self._run(executor.on_success({
                "Install the edge guard": {"stdout": "", "exit_status": 0},
            }))
            self.assertTrue(host.edge_guard_shipped_hash)

    def test_the_deletion(self):
        for hook, vals in (("on_success", {}), ("on_failure", {})):
            for host, executor in self._each_asker(
                DeleteHostExecutor, "delete_host", **vals,
            ):
                with patch.object(
                    DeleteHostExecutor, "playbook_facts", autospec=True,
                    return_value={},
                ):
                    args = ({},) if hook == "on_success" else ({}, ["gone"])
                    self._run(getattr(executor, hook)(*args))
                self.assertFalse(host.active)

    def test_the_restart_s_check_is_queued_once(self):
        """The mark that it was asked for is written, or every pass asks."""
        host = make_host(self.env, "rw-cron", "46.4.0.88")
        Host = type(self.env["cloud.host"])
        bot = self.env.ref("incubacloud.user_incubacloud_cron")
        with patch.object(
            Host, "_ssh_ready_hosts", autospec=True,
            return_value=host.with_user(bot),
        ), patch.object(
            Host, "_reboot_check_due", autospec=True,
            side_effect=lambda host, now: not host.reboot_checked_at,
        ):
            self.env["cloud.host"].with_user(bot).cron_host_reboot_check()
            self.env.invalidate_all()
            self.assertTrue(host.reboot_checked_at)
        self.assertEqual(self.env["cloud.job"].search_count([
            ("host_id", "=", host.id),
            ("job_type_id.code", "=", "host_reboot_check"),
        ]), 1)


class TestTheExecutorsElevateTheServer(TransactionCase):
    """No hook writes ``cloud.host`` in the environment of the job.

    Read in the source, as a new one would fail only in production, on the
    first job of a user who does not administer Odoo.
    """

    def test_every_write_of_the_job_s_server_is_elevated(self):
        found = []
        models = Path(__file__).parents[1] / "models"
        for path in sorted(models.glob("*_executor.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for function in ast.walk(tree):
                if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                own = {
                    ast.unparse(target)
                    for node in ast.walk(function) if isinstance(node, ast.Assign)
                    if ast.unparse(node.value) in ("self._host()", "self.job.host_id")
                    for target in node.targets
                } | {"self._host()", "self.job.host_id"}
                found += [
                    f"{path.name}:{node.lineno}" for node in ast.walk(function)
                    if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "write"
                    and ast.unparse(node.func.value) in own
                ]
        self.assertFalse(found, "write it with sudo(): the job's user may not")
