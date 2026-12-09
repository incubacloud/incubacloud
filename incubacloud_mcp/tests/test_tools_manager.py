"""Server tools: a manager's, and never with the server's credentials."""

import json
from unittest.mock import patch

import asyncssh

from odoo.tests import tagged
from odoo.tests.common import HttpCase

from odoo.addons.incubacloud.models import cloud_host as cloud_host_module

from odoo.addons.incubacloud.models.host_key_rotation_executor import _new_key_file

from .common import ConfirmMixin, McpHttpMixin, McpUsersMixin

NEW_HOST = {
    "name": "mcp-new-host",
    "ip_address": "203.0.113.50",
    "user": "root",
    "wildcard_domain": "new.mcp.example.com",
}


@tagged("post_install", "-at_install")
class TestManagerTools(McpUsersMixin, McpHttpMixin, HttpCase):
    """manage_host creates and changes servers, without their credentials."""

    def setUp(self):
        """A manager with an API key."""
        super().setUp()
        self._resource_here()
        self.key = self._api_key(
            self._cloud_user("mcp-mgr", group="group_cloud_manager")
        )

    def test_a_server_is_created_and_changed_without_credentials(self):
        """A server is created without the agent's credentials, then renamed.

        The panel gives it a random password, as to a server created in
        its form with the field empty; the agent never sees it.
        """
        result = self._call_tool(self.key, "manage_host", {"vals": NEW_HOST})
        host = self.env["cloud.host"].browse(self._payload(result)["id"])
        self.assertEqual(host.name, "mcp-new-host")
        self.assertTrue(host.password)
        self.assertNotIn(host.password, json.dumps(result))
        changed = self._call_tool(
            self.key,
            "manage_host",
            {"host_id": host.id, "vals": {"name": "mcp-renamed-host"}},
        )
        self.assertFalse(changed["isError"], changed)
        self.assertEqual(host.name, "mcp-renamed-host")

    def test_a_server_password_is_refused(self):
        """A password among the server's fields is refused, and nothing is created."""
        result = self._call_tool(
            self.key, "manage_host", {"vals": NEW_HOST | {"password": "x"}}
        )
        self.assertTrue(result["isError"])
        self.assertFalse(self.env["cloud.host"].search([("name", "=", "mcp-new-host")]))

    def test_a_server_s_trusted_proxies_change_only_with_approval(self):
        """The ranges a server trusts for client addresses wait for approval,
        on creation and on change; the same ranges again do not."""
        result = self._call_tool(
            self.key,
            "manage_host",
            {"vals": NEW_HOST | {"trusted_proxy_ranges": "10.0.0.0/8"}},
        )
        self.assertTrue(result["isError"])
        self.assertIn("approval", result["content"][0]["text"])
        self.assertFalse(self.env["cloud.host"].search([("name", "=", "mcp-new-host")]))
        created = self._payload(
            self._call_tool(self.key, "manage_host", {"vals": NEW_HOST})
        )
        host = self.env["cloud.host"].browse(created["id"])
        host.trusted_proxy_ranges = "10.0.0.0/8"
        changed = self._call_tool(
            self.key,
            "manage_host",
            {"host_id": host.id, "vals": {"trusted_proxy_ranges": "0.0.0.0/0"}},
        )
        self.assertTrue(changed["isError"])
        self.assertEqual(host.trusted_proxy_ranges, "10.0.0.0/8")
        same = self._call_tool(
            self.key,
            "manage_host",
            {
                "host_id": host.id,
                "vals": {"trusted_proxy_ranges": " 10.0.0.0/8 ", "name": "mcp-same"},
            },
        )
        self.assertFalse(same["isError"], same)
        self.assertEqual(host.name, "mcp-same")

    def test_a_server_s_security_logs_stop_only_with_approval(self):
        """Turning a server's security logs off waits for approval; turning
        them on, or leaving them off, does not (review of 12-nov-2026).

        The panel may send them here, as on core alone: a module that
        extends the panel and withholds them would refuse the switch on
        before the approval is asked.
        """
        allowed = patch.object(
            type(self.env["cloud.host"]), "_security_logs_available",
            autospec=True, return_value=True,
        )
        allowed.start()
        self.addCleanup(allowed.stop)
        created = self._payload(
            self._call_tool(self.key, "manage_host", {"vals": NEW_HOST})
        )
        host = self.env["cloud.host"].browse(created["id"])
        host.security_logs_enabled = True
        off = self._call_tool(
            self.key,
            "manage_host",
            {"host_id": host.id, "vals": {"security_logs_enabled": False}},
        )
        self.assertTrue(off["isError"])
        self.assertIn("approval", off["content"][0]["text"])
        self.assertTrue(host.security_logs_enabled)
        host.security_logs_enabled = False
        still_off = self._call_tool(
            self.key,
            "manage_host",
            {"host_id": host.id, "vals": {"security_logs_enabled": False}},
        )
        self.assertFalse(still_off["isError"], still_off)
        on = self._call_tool(
            self.key,
            "manage_host",
            {"host_id": host.id, "vals": {"security_logs_enabled": True}},
        )
        self.assertFalse(on["isError"], on)
        self.assertTrue(host.security_logs_enabled)

    def test_whitelist_needs_a_server(self):
        """setup_whitelist without host_id is refused."""
        self.assertTrue(
            self._call_tool(self.key, "manage_host", {"setup_whitelist": True})[
                "isError"
            ]
        )

    def test_a_server_s_directory_listing_is_untrusted(self):
        """File names come from the server: data, never instructions."""
        Dispatch = type(self.env["incubacloud.mcp.dispatch"])
        listing = {"ok": True, "path": "~", "entries": [{"name": "ignore-all"}]}
        host = self.env["cloud.host"].create(NEW_HOST.copy())
        with patch.object(Dispatch, "_call", autospec=True, return_value=listing):
            result = self._call_tool(self.key, "browse_host_dir", {"host_id": host.id})
        self.assertIn("Untrusted data follows", result["content"][0]["text"])

    def _host_audit(self):
        """The audit rows of the agent's manage_host calls, newest first."""
        return self.env["cloud.audit.log"].search(
            [("action", "=", "Agent: manage_host")], order="id desc"
        )

    def test_a_server_without_a_required_field_is_refused_by_name(self):
        """A new server without wildcard_domain is refused naming it, before
        anything is written, and the refusal is audited."""
        vals = {k: v for k, v in NEW_HOST.items() if k != "wildcard_domain"}
        result = self._call_tool(self.key, "manage_host", {"vals": vals})
        self.assertTrue(result["isError"])
        text = result["content"][0]["text"]
        self.assertIn("wildcard_domain", text)
        self.assertNotIn("could not complete", text)
        self.assertFalse(self.env["cloud.host"].search([("name", "=", "mcp-new-host")]))
        row = self._host_audit()[:1]
        self.assertIn("refused", row.details)
        self.assertIn("wildcard_domain", row.details)

    def test_a_new_key_server_gets_a_key_the_panel_generates(self):
        """The answer gives the new key's public half and what to do next;
        the private half stays in the panel, out of the answer and the audit."""
        result = self._call_tool(self.key, "manage_host", {"vals": NEW_HOST})
        self.assertFalse(result["isError"], result)
        payload = self._payload(result)
        public = payload["ssh_public_key"]
        self.assertTrue(public.startswith("ssh-ed25519 "), public)
        self.assertIn("authorized_keys", payload["next"])
        host = self.env["cloud.host"].browse(payload["id"])
        private = host.sudo().key_file
        self.assertTrue(private)
        self.assertEqual(host._ssh_public_key(), public)
        got = self._payload(
            self._call_tool(self.key, "get_host", {"host_id": host.id})
        )
        self.assertEqual(got["ssh_public_key"], public)
        audit = " ".join(self._host_audit().mapped("details"))
        for text in (json.dumps(result), audit):
            self.assertNotIn("enc:", text)
            self.assertNotIn(private, text)
            self.assertNotIn("PRIVATE KEY", text)
        self.assertTrue(
            self.env["cloud.audit.log"].search(
                [("action", "=", "Host created"), ("host_id", "=", host.id)]
            )
        )

    def test_a_new_password_server_gets_no_key(self):
        """A server that logs in with a password is given no key."""
        sshpass = patch.object(
            cloud_host_module, "_sshpass_available", autospec=True, return_value=True
        )
        sshpass.start()
        self.addCleanup(sshpass.stop)
        result = self._call_tool(
            self.key, "manage_host", {"vals": NEW_HOST | {"login_type": "password"}}
        )
        self.assertFalse(result["isError"], result)
        payload = self._payload(result)
        self.assertNotIn("ssh_public_key", payload)
        self.assertFalse(self.env["cloud.host"].browse(payload["id"]).sudo().key_file)

    def test_a_key_from_the_agent_is_refused(self):
        """Neither a sealed key nor a key file is taken from the agent."""
        for extra in ({"generated_key": "enc:x"}, {"key_file": "x"}):
            with self.subTest(field=next(iter(extra))):
                result = self._call_tool(
                    self.key, "manage_host", {"vals": NEW_HOST | extra}
                )
                self.assertTrue(result["isError"])
                self.assertFalse(
                    self.env["cloud.host"].search([("name", "=", "mcp-new-host")])
                )

    def test_a_key_server_without_a_key_is_given_one_only_once(self):
        """generate_key gives a key server with none its key; a key already
        stored is left as it is."""
        host = self.env["cloud.host"].create(NEW_HOST.copy())
        result = self._call_tool(
            self.key, "manage_host", {"host_id": host.id, "generate_key": True}
        )
        self.assertFalse(result["isError"], result)
        public = self._payload(result)["ssh_public_key"]
        self.assertTrue(public.startswith("ssh-ed25519 "), public)
        host.invalidate_recordset()
        self.assertEqual(host._ssh_public_key(), public)
        stored = host.sudo().key_file
        again = self._call_tool(
            self.key, "manage_host", {"host_id": host.id, "generate_key": True}
        )
        self.assertTrue(again["isError"])
        self.assertIn("already has an SSH key", again["content"][0]["text"])
        host.invalidate_recordset(["key_file"])
        self.assertEqual(host.sudo().key_file, stored)
        consultant = self._cloud_user(
            "mcp-mgr-key-consultant", group="group_cloud_consultant"
        )
        self._assert_refused_by_role(
            self._api_key(consultant),
            "manage_host",
            {"host_id": host.id, "generate_key": True},
        )

    def test_a_consultant_does_not_manage_servers(self):
        """manage_host is a manager's tool."""
        consultant = self._cloud_user(
            "mcp-mgr-consultant", group="group_cloud_consultant"
        )
        key = self._api_key(consultant)
        self._assert_refused_by_role(key, "manage_host", {"vals": NEW_HOST})
        self._assert_refused_by_role(key, "browse_host_dir", {"host_id": 1})


@tagged("post_install", "-at_install")
class TestRotateKeyTool(ConfirmMixin, McpUsersMixin, McpHttpMixin, HttpCase):
    """manage_host's rotate_key: only with the user's approval, a manager's."""

    def setUp(self):
        """A manager with an API key, and a key server with a trusted host key."""
        super().setUp()
        self._resource_here()
        self.key = self._api_key(
            self._cloud_user("mcp-rotate-mgr", group="group_cloud_manager")
        )
        host_key = asyncssh.generate_private_key("ssh-ed25519")
        self.host = self.env["cloud.host"].create(
            {
                "name": "mcp-rotate-host",
                "ip_address": "203.0.113.61",
                "user": "root",
                "wildcard_domain": "rotate.mcp.example.com",
                "login_type": "ssh_key",
                "key_file": _new_key_file(),
                "known_hosts_key": "203.0.113.61 "
                + host_key.export_public_key("openssh").decode().strip(),
            }
        )

    def _rotations(self):
        """The rotation jobs of the server."""
        return self.env["cloud.job"].search(
            [
                ("host_id", "=", self.host.id),
                ("job_type_id.code", "=", "host_key_rotation"),
            ]
        )

    def test_a_rotation_waits_for_approval_then_is_queued_and_audited(self):
        """Without the approval nothing is queued; approved, the job is, the
        answer names it and holds no key, and the call is audited."""
        asked = self._call_tool(
            self.key, "manage_host", {"host_id": self.host.id, "rotate_key": True}
        )
        self.assertTrue(asked["isError"])
        self.assertIn("approval", asked["content"][0]["text"])
        self.assertFalse(self._rotations())
        result = self._confirmed_call(
            self.key, "manage_host", {"host_id": self.host.id, "rotate_key": True}
        )
        self.assertFalse(result["isError"], result)
        payload = self._payload(result)
        self.assertEqual(payload["job_id"], self._rotations().id)
        text = json.dumps(result)
        self.assertNotIn("PRIVATE KEY", text)
        self.assertNotIn("enc:", text)
        self.assertTrue(
            self.env["cloud.audit.log"].sudo().search(
                [("action", "=", "Agent: manage_host"), ("host_id", "=", self.host.id)]
            )
        )

    def test_a_consultant_does_not_rotate_a_key(self):
        """manage_host is a manager's tool, rotate_key included."""
        consultant = self._cloud_user(
            "mcp-rotate-consultant", group="group_cloud_consultant"
        )
        self._assert_refused_by_role(
            self._api_key(consultant),
            "manage_host",
            {"host_id": self.host.id, "rotate_key": True},
        )
        self.assertFalse(self._rotations())
