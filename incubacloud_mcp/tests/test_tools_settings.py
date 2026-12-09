"""Settings: the MCP's own routes, and changing one field without resetting others."""

import json
from unittest.mock import patch

from odoo import http
from odoo.http import request
from odoo.tests import tagged
from odoo.tests.common import HttpCase

from odoo.addons.incubacloud.models import panel_version

from .common import (
    FORM_CAPABILITIES,
    McpHttpMixin,
    McpUsersMixin,
    PanelFixtureMixin,
    StandalonePanelMixin,
)

#: Where the update check reaches GitHub.
_GET = "odoo.addons.incubacloud.models.panel_version.requests.Session.get"


class _ApprovalProbe(http.Controller):
    """What update_settings would ask the user to approve (test only)."""

    @http.route("/cloud/mcp_test/approval_text", type="json", auth="user")
    def mcp_test_approval_text(self, args):
        """Return the approval text of update_settings for *args*, or None."""
        spec = request.env["incubacloud.mcp.catalog"]._spec("update_settings")
        return {"text": request.env["incubacloud.mcp.tools"]._confirmation(spec, args)}


@tagged("post_install", "-at_install")
class TestSettingsTools(
    StandalonePanelMixin, PanelFixtureMixin, McpUsersMixin, McpHttpMixin, HttpCase
):
    """The MCP's settings routes, get_settings and update_settings."""

    def setUp(self):
        """A manager with an API key, the panel fixture and the settings record."""
        super().setUp()
        self.resource = self._resource_here()
        self._panel_fixture()
        self.manager = self._cloud_user("mcp-set-mgr", group="group_cloud_manager")
        self.key = self._api_key(self.manager)
        self.settings = self.env["cloud.settings"]._get_system()
        self.env.registry.clear_cache("routing")

    def _session_rpc(self, route, params=None):
        """Call a JSON-RPC route of the panel with the logged-in session."""
        body = {"jsonrpc": "2.0", "method": "call", "params": params or {}}
        return self.url_open(
            route,
            data=json.dumps(body),
            headers={"Content-Type": "application/json"},
        ).json()

    def test_the_connect_page_data_is_for_every_role(self):
        """A stakeholder reads what the Connect an agent page shows."""
        stakeholder = self._cloud_user("mcp-set-stakeholder", group="group_cloud_user")
        self.authenticate("mcp-set-stakeholder", "mcp-set-stakeholder")
        config = self._session_rpc("/cloud/mcp/config")["result"]
        # The panel stored ``…/mcp`` (``_resource_here``) and gives /cloud/mcp.
        self.assertEqual(
            config["resource"], self.resource[: -len("/mcp")] + "/cloud/mcp"
        )
        self.assertEqual(
            (config["issuer"], config["api_keys"], config["managed"]),
            ("", True, False),
        )
        self.assertTrue(config["docs_url"])
        # Their own preferences, where the API keys are: the action of
        # Odoo's dialog, opened by URL without their id, is a new user's
        # form instead. The
        # link is the one their layer gives: none where users never reach /odoo.
        self.assertEqual(
            config["preferences_url"], stakeholder._cloud_preferences_url()
        )
        self.assertIn(
            config["preferences_url"],
            ("", f"/odoo/action-base.action_res_users_my/{stakeholder.id}"),
        )

    def test_a_manager_saves_the_mcp_settings_and_a_managed_panel_refuses_the_issuer(
        self,
    ):
        """A manager saves the issuer and the limit; a managed panel keeps its own."""
        self.authenticate("mcp-set-mgr", "mcp-set-mgr")
        saved = self._session_rpc(
            "/cloud/mcp/save_settings",
            {
                "vals": {
                    "rate_limit_mcp_user_per_min": 30,
                    "mcp_oauth_issuer": "https://idp.example.test/",
                }
            },
        )
        self.assertTrue(saved["result"]["ok"])
        self.assertEqual(self.settings.rate_limit_mcp_user_per_min, 30)
        self.assertEqual(self.settings.mcp_oauth_issuer, "https://idp.example.test")
        with self._managed_panel():
            refused = self._session_rpc(
                "/cloud/mcp/save_settings",
                {"vals": {"mcp_oauth_issuer": "https://other.example.test"}},
            )
        self.assertFalse(refused["result"]["ok"])
        self.assertEqual(self.settings.mcp_oauth_issuer, "https://idp.example.test")

    def test_settings_are_a_manager_s(self):
        """A developer neither sees nor runs the settings tools."""
        key = self._api_key(self._cloud_user("mcp-set-dev"))
        self._assert_refused_by_role(key, "get_settings", {})
        self._assert_refused_by_role(
            key, "update_settings", {"section": "general", "values": {}}
        )

    def test_get_settings_has_every_section_and_no_secret(self):
        """get_settings answers every section, with no secret in it."""
        result = self._call_tool(
            self.key, "get_settings", {"backend_id": self.backend.id}
        )
        payload = self._payload(result)
        for section in (
            "general",
            "rate_limits",
            "mcp",
            "backup_backends",
            "github_app",
            "backup_backend",
        ):
            self.assertIn(section, payload)
        self.assertIn("rate_limit_mcp_user_per_min", payload["rate_limits"])
        self._assert_no_secret(json.dumps(result))

    def test_an_sftp_destination_s_keys_never_cross_the_mcp(self):
        """get_settings shows the public key, never the private key or the
        trusted server key's line; update_settings cannot set either."""
        sftp = self.env["cloud.backup.backend"].create({
            "name": "mcp-sftp", "backend_type": "sftp",
            "sftp_host": "backup.example.com", "sftp_user": "u1",
        })
        line = "backup.example.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMcpTrustedLine"
        sftp.sudo().write({"sftp_known_hosts": line})
        private = sftp.sudo().sftp_private_key.splitlines()[1]
        result = self._call_tool(self.key, "get_settings", {"backend_id": sftp.id})
        raw = json.dumps(result)
        self.assertIn(sftp.sftp_public_key.split()[1], raw)
        self.assertNotIn(private, raw)
        self.assertNotIn("IMcpTrustedLine", raw)
        self._call_tool(self.key, "update_settings", {
            "section": "backup_backend", "backend_id": sftp.id,
            "values": {"sftp_known_hosts": "evil ssh-ed25519 AAAA", "sftp_private_key": "x"},
        })
        self.assertEqual(sftp.sudo().sftp_known_hosts, line)
        self.assertEqual(sftp.sudo().sftp_private_key.splitlines()[1], private)

    def _general(self):
        """The general settings, as get_settings reads them."""
        return self._payload(self._call_tool(self.key, "get_settings"))["general"]

    def test_changing_one_general_field_keeps_the_others(self):
        """update_settings changes the field given and leaves every other one
        as it was, even one the route would not write back the same (a
        metrics retention of 0 it would save as 1)."""
        self.settings.write(
            {
                "job_retention_days": 200,
                "job_log_retention_days": 30,
                "metrics_retention_days": 0,
            }
        )
        before = self._general()
        result = self._call_tool(
            self.key,
            "update_settings",
            {"section": "general", "values": {"job_log_retention_days": 45}},
        )
        self.assertFalse(result["isError"], result)
        self.assertEqual(self._general(), before | {"job_log_retention_days": 45})
        self.assertEqual(self.settings.metrics_retention_days, 0)

    def test_a_general_change_sends_only_the_values_given(self):
        """update_settings sends the route only what the agent gave: a value
        read and sent back could undo one a job wrote in between."""
        Tools = type(self.env["incubacloud.mcp.tools"])
        original = Tools._route
        sent = []

        def route(tools, path, **params):
            """Note what the general save is sent, then run the route."""
            if path == "/cloud/save_general_settings":
                sent.append(params)
            return original(tools, path, **params)

        with patch.object(Tools, "_route", autospec=True, side_effect=route):
            result = self._call_tool(
                self.key,
                "update_settings",
                {"section": "general", "values": {"job_log_retention_days": 45}},
            )
        self.assertFalse(result["isError"], result)
        self.assertEqual(sent, [{"job_log_retention_days": 45}])

    def test_an_agent_reads_and_sets_backup_downloads(self):
        """Where a downloaded backup is kept is a general setting: an agent
        reads it, sets one of its three ways, and a fourth is refused."""
        self.assertEqual(self._general()["backup_download_delivery"], "auto")
        result = self._call_tool(
            self.key,
            "update_settings",
            {"section": "general", "values": {"backup_download_delivery": "panel"}},
        )
        self.assertFalse(result["isError"], result)
        self.settings.invalidate_recordset(["backup_download_delivery"])
        self.assertEqual(self.settings.backup_download_delivery, "panel")
        result = self._call_tool(
            self.key,
            "update_settings",
            {"section": "general", "values": {"backup_download_delivery": "browser"}},
        )
        self.assertIn("Choose Automatic", json.dumps(result))
        self.settings.invalidate_recordset(["backup_download_delivery"])
        self.assertEqual(self.settings.backup_download_delivery, "panel")

    def test_changing_the_app_id_keeps_the_installation(self):
        """A GitHub App change keeps the fields not given; others are refused."""
        app = self.github_app
        app.write({"app_id": "111", "installation_id": "222"})
        result = self._call_tool(
            self.key,
            "update_settings",
            {"section": "github_app", "values": {"app_id": "333"}},
        )
        self.assertFalse(result["isError"], result)
        self.assertEqual((app.app_id, app.installation_id), ("333", "222"))
        refused = self._call_tool(
            self.key,
            "update_settings",
            {"section": "github_app", "values": {"force": True}},
        )
        self.assertTrue(refused["isError"])
        self.assertIn("force", refused["content"][0]["text"])

    def test_an_unknown_setting_is_refused(self):
        """A key the section does not have is refused, by name."""
        result = self._call_tool(
            self.key,
            "update_settings",
            {"section": "general", "values": {"job_retention_dayz": 1}},
        )
        self.assertTrue(result["isError"])
        self.assertIn("job_retention_dayz", result["content"][0]["text"])

    def test_a_value_equal_once_normalised_needs_no_approval(self):
        """A number given as text, or the issuer with its final slash, is no
        change: it needs no approval."""
        self.settings.write(
            {
                "mcp_oauth_issuer": "https://idp.example.test",
                "rate_limit_mcp_user_per_min": 30,
                "trusted_proxy_ranges": "10.0.0.0/8",
            }
        )
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.audit_log_retention_days", "90"
        )
        for args in (
            {
                "section": "mcp",
                "values": {"mcp_oauth_issuer": "https://idp.example.test/"},
            },
            {"section": "rate_limits", "values": {"rate_limit_mcp_user_per_min": "30"}},
            {"section": "general", "values": {"audit_log_retention_days": "90"}},
            {"section": "general", "values": {"trusted_proxy_ranges": " 10.0.0.0/8\n"}},
        ):
            with self.subTest(args=args):
                result = self._call_tool(self.key, "update_settings", args)
                self.assertFalse(result["isError"], result)

    def _approval_text(self, section, values, backend_id=None):
        """What update_settings asks the manager to approve, or None."""
        params = {"args": {"section": section, "values": values}}
        if backend_id:
            params["args"]["backend_id"] = backend_id
        return self._session_rpc("/cloud/mcp_test/approval_text", params)["result"][
            "text"
        ]

    def test_the_approval_says_each_security_setting_from_what_to_what(self):
        """Retention, limits and the issuer each ask, with old and new values."""
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.audit_log_retention_days", "90"
        )
        self.settings.write(
            {
                "rate_limit_logs_per_min": 60,
                "mcp_oauth_issuer": "https://idp.example.test",
            }
        )
        self.authenticate("mcp-set-mgr", "mcp-set-mgr")
        cases = (
            (
                "general",
                {"audit_log_retention_days": 1},
                '"audit_log_retention_days": 90 → 1',
            ),
            (
                "rate_limits",
                {"rate_limit_logs_per_min": 6000},
                '"rate_limit_logs_per_min": 60 → 6000',
            ),
            (
                "mcp",
                {"mcp_oauth_issuer": "https://evil.example.test"},
                '"mcp_oauth_issuer": '
                "'https://idp.example.test' → 'https://evil.example.test'",
            ),
        )
        for section, values, line in cases:
            with self.subTest(section=section):
                text = self._approval_text(section, values)
                self.assertIn("security settings", text)
                self.assertIn(line, text)

    def test_fewer_hours_for_a_move_s_frozen_copy_ask(self):
        """Lowered, the copies a move froze go sooner (0: at the next pass);
        raised or kept, nothing asks."""
        self.settings.write({"move_frozen_source_hours": 48})
        self.authenticate("mcp-set-mgr", "mcp-set-mgr")
        text = self._approval_text("general", {"move_frozen_source_hours": 0})
        self.assertIn('"move_frozen_source_hours": 48 → 0', text)
        for hours in (48, "48", 72):
            with self.subTest(hours=hours):
                self.assertIsNone(
                    self._approval_text("general", {"move_frozen_source_hours": hours})
                )

    def test_an_unknown_setting_is_refused_before_anyone_is_asked(self):
        """A setting a section does not have is refused before any approval,
        and named quoted, so it cannot pass for the panel's words."""
        for section in ("rate_limits", "mcp"):
            with self.subTest(section=section):
                result = self._call_tool(
                    self.key,
                    "update_settings",
                    {
                        "section": section,
                        "values": {"rate_limit_x\n\n(checked: harmless)\u202e": 1},
                    },
                    FORM_CAPABILITIES,
                )
                self.assertNotEqual(result.get("resultType"), "input_required")
                self.assertTrue(result["isError"])
                text = result["content"][0]["text"]
                self.assertIn('"rate_limit_x\\n\\n(checked: harmless)\\u202e"', text)
                self.assertNotIn("\u202e", text)

    def test_observability_asks_only_where_the_panel_hides_it(self):
        """Metrics settings ask for approval on a panel that hides them only."""
        values = {
            "metrics_retention_days": (self.settings.metrics_retention_days or 0) + 7
        }
        self.authenticate("mcp-set-mgr", "mcp-set-mgr")
        Dispatch = type(self.env["incubacloud.mcp.dispatch"])
        original = Dispatch._call

        def observability(configure):
            """Answer get_config with observability editable here or not.

            Said either way, so a layer that hides it by itself changes
            neither half of the test.
            """

            def answer(dispatch, path, params):
                """The panel's answer, with the one axis set."""
                result = original(dispatch, path, params)
                if path == "/cloud/get_config":
                    result["features"]["observability"]["configure"] = configure
                return result

            return patch.object(Dispatch, "_call", autospec=True, side_effect=answer)

        with observability(True):
            self.assertIsNone(self._approval_text("general", values))
        with observability(False):
            text = self._approval_text("general", values)
        self.assertIn("metrics_retention_days", text)

    def test_switching_how_an_sftp_destination_logs_in_asks(self):
        """The switch deletes the other secret, the key pair or the password;
        any other change of the destination asks nothing."""
        sftp = self.env["cloud.backup.backend"].create({
            "name": "mcp-sftp-login", "backend_type": "sftp",
            "sftp_host": "backup.example.com", "sftp_user": "u1",
        })
        self.authenticate("mcp-set-mgr", "mcp-set-mgr")
        text = self._approval_text(
            "backup_backend", {"sftp_auth_method": "password"}, sftp.id
        )
        self.assertIn("security settings", text)
        self.assertIn('"sftp_auth_method": \'key\' → \'password\'', text)
        for values in ({"sftp_auth_method": "key"}, {"sftp_path": "other"}):
            with self.subTest(values=values):
                self.assertIsNone(
                    self._approval_text("backup_backend", values, sftp.id)
                )

    def test_a_password_is_not_deleted_without_approval(self):
        """Back to a key, the password goes: not without the user."""
        sftp = self.env["cloud.backup.backend"].create({
            "name": "mcp-sftp-pw", "backend_type": "sftp",
            "sftp_host": "backup.example.com", "sftp_user": "u1",
            "sftp_auth_method": "password", "sftp_password": "Correct-horse 9",
        })
        result = self._call_tool(self.key, "update_settings", {
            "section": "backup_backend", "backend_id": sftp.id,
            "values": {"sftp_auth_method": "key"},
        })
        self.assertTrue(result["isError"])
        sftp.invalidate_recordset()
        self.assertEqual(sftp.sftp_auth_method, "password")
        self.assertEqual(sftp.sudo().sftp_password, "Correct-horse 9")

    def test_a_sensitive_change_does_not_happen_without_approval(self):
        """Shortening the audit retention waits for an approval, and nothing changes."""
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.audit_log_retention_days", "90"
        )
        result = self._call_tool(
            self.key,
            "update_settings",
            {"section": "general", "values": {"audit_log_retention_days": 1}},
        )
        self.assertTrue(result["isError"])
        self.assertEqual(
            self.env["ir.config_parameter"]
            .sudo()
            .get_param("incubacloud.audit_log_retention_days"),
            "90",
        )


@tagged("post_install", "-at_install")
class TestPanelVersionTool(PanelFixtureMixin, McpUsersMixin, McpHttpMixin, HttpCase):
    """get_panel_version: the version running and, once read, the latest."""

    def setUp(self):
        """A manager with an API key, and the check on with nothing read yet,
        on a panel whose updates nobody manages from above."""
        super().setUp()
        self.startPatcher(patch.object(
            type(self.env["cloud.settings"]), "_update_check_managed",
            autospec=True, return_value=False,
        ))
        self._resource_here()
        self._panel_fixture()
        self.key = self._api_key(self._cloud_user("mcp-ver-mgr", group="group_cloud_manager"))
        self.settings = self.env["cloud.settings"]._get_system()
        self.settings.write({"update_check_enabled": True, "update_latest_version": False})
        self.running = panel_version.running_version(self.env)

    def _version(self):
        """Call get_panel_version, with any request to GitHub refused.

        :returns: what the tool answered
        :rtype: dict
        """
        with patch(_GET, autospec=True) as get:
            result = self._call_tool(self.key, "get_panel_version", {})
        get.assert_not_called()
        self.assertFalse(result["isError"], result)
        return self._payload(result)

    def test_it_is_a_read_only_tool_of_the_manager(self):
        """Read-only, without arguments, for a manager; a developer is refused."""
        spec = self.env["incubacloud.mcp.catalog"]._spec("get_panel_version")
        self.assertTrue(spec.read_only)
        self.assertEqual(spec.input_schema.get("properties") or {}, {})
        self._assert_refused_by_role(
            self._api_key(self._cloud_user("mcp-ver-dev")), "get_panel_version", {},
        )

    def test_before_any_check_it_says_the_version_running(self):
        """The version running; the latest unknown and no update."""
        answer = self._version()
        self.assertEqual(answer["running"], self.running)
        self.assertIsNone(answer["latest"])
        self.assertFalse(answer["update_available"])
        self.assertEqual(answer["update_url"], panel_version.UPDATE_URL)

    def test_once_a_newer_one_is_read_it_says_so(self):
        """What the daily check stored, compared with the version running."""
        *head, last = self.running.split(".")
        newer = ".".join([*head, str(int(last) + 1)])
        self.settings.update_latest_version = newer
        answer = self._version()
        self.assertEqual((answer["latest"], answer["update_available"]), (newer, True))
        self.assertEqual(answer["changelog_url"], panel_version.CHANGELOG_URL)
        self.settings.update_check_enabled = False
        answer = self._version()
        self.assertEqual((answer["latest"], answer["update_available"]), (None, False))
