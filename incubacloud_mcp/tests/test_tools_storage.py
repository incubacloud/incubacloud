"""The storage tools: an instance's readings, measuring it, and the guard on its lines.

``get_instance_storage`` answers the Storage card (and the fit proposal) of
an instance the user reads; ``measure_instance_storage`` queues a reading
from Consultant up; the repository lines an agent writes with
``update_instance`` pass the same check as the panel's, and its refusal
reaches the agent with the modules named and the ``coverage`` that explains
it. Nothing of the guard is switched off for an agent.
"""

from datetime import timedelta
from unittest.mock import MagicMock, patch

from odoo import fields
from odoo.exceptions import AccessError
from odoo.http import Request
from odoo.tests import tagged
from odoo.tests.common import HttpCase

from ..models import cloud_audit_log
from ..protocol.context import VIA_REQUEST_ATTR
from .common import McpHttpMixin, McpUsersMixin, PanelFixtureMixin

_WEB = "https://github.com/OCA/web"
_SALE = "https://github.com/OCA/sale-workflow"


def _mod(name, origin, depends=()):
    """Return a module of a reading, as ``measure_storage.sh`` prints it."""
    return {
        "name": name,
        "state": "installed",
        "auto_install": False,
        "origin": origin,
        "depends": list(depends),
    }


@tagged("post_install", "-at_install")
class TestStorageTools(PanelFixtureMixin, McpUsersMixin, McpHttpMixin, HttpCase):
    """What an agent reads of an instance's storage, and what it may ask."""

    def setUp(self):
        """A stakeholder, a consultant and a developer on a project with a reading."""
        super().setUp()
        # The protection of the installed modules, off by default while
        # the readings build up (the owner's decision of 5-dec-2026).
        self.env["cloud.settings"]._get_system().protect_installed_modules = True
        self._resource_here()
        self._panel_fixture()
        self.stakeholder = self._cloud_user(
            "mcp-st-stakeholder", group="group_cloud_user"
        )
        self.consultant = self._cloud_user(
            "mcp-st-consultant", group="group_cloud_consultant"
        )
        self.developer = self._cloud_user("mcp-st-developer")
        self.project.member_ids = [
            (4, self.stakeholder.id),
            (4, self.consultant.id),
            (4, self.developer.id),
        ]
        self.stakeholder_key = self._api_key(self.stakeholder)
        self.consultant_key = self._api_key(self.consultant)
        self.developer_key = self._api_key(self.developer)
        Repo = self.env["cloud.instance.repo"].with_context(
            skip_apply_requirements=True
        )
        self.web = Repo.create(
            {"instance_id": self.staging.id, "url": _WEB, "branch": "19.0"}
        )
        self.sale = Repo.create(
            {"instance_id": self.staging.id, "url": _SALE, "branch": "19.0"}
        )
        self.staging._transition("deployed")
        self.staging.running = True
        self.env["cloud.instance.storage"]._record_reading(
            self.staging,
            {
                "db_bytes": 5_000,
                "filestore_bytes": 7_000,
                "filestore_status": "measured",
                "tables": [{"name": "ir_attachment", "bytes": 4_000, "rows": 12}],
                "modules": [
                    _mod("base", "odoo"),
                    _mod("web_responsive", "web", depends=["web"]),
                    _mod("sale_order_type", "sale-workflow"),
                ],
            },
            measured_at=fields.Datetime.now() - timedelta(hours=2),
        )

    def _storage(self, key, **args):
        """Call get_instance_storage on the staging; return the call's result."""
        return self._call_tool(
            key, "get_instance_storage", {"instance_id": self.staging.id} | args
        )

    def test_the_reading_comes_as_the_card_shows_it(self):
        """The latest reading and its series, without tables or modules, as untrusted data."""
        result = self._storage(self.stakeholder_key)
        self.assertFalse(result["isError"], result["content"][-1]["text"][:500])
        self.assertTrue(result["content"][0]["text"].startswith("Untrusted data"))
        payload = self._payload(result)
        self.assertEqual(payload["latest"]["db_bytes"], 5_000)
        self.assertEqual(payload["latest"]["filestore_bytes"], 7_000)
        self.assertEqual(len(payload["series"]), 1)
        self.assertNotIn("tables", payload["latest"])
        self.assertNotIn("modules", payload)
        self.assertNotIn("fit", payload)

    def test_details_add_the_tables_and_the_modules_in_pages(self):
        """Modules come at the top, in pages that continue where the last ended."""
        payload = self._payload(
            self._storage(self.stakeholder_key, details=True, limit=2)
        )
        self.assertEqual(payload["latest"]["tables"][0]["name"], "ir_attachment")
        self.assertNotIn("modules", payload["latest"])
        self.assertEqual(len(payload["modules"]), 2)
        self.assertTrue(payload["truncated"])
        rest = self._payload(
            self._storage(
                self.stakeholder_key,
                details=True,
                limit=2,
                offset=payload["next_offset"],
            )
        )
        names = [m["name"] for m in payload["modules"] + rest["modules"]]
        self.assertEqual(names, ["base", "web_responsive", "sale_order_type"])
        self.assertIsNone(rest["next_offset"])

    def test_the_window_and_a_wrong_one(self):
        """2y asks the weekly series; another window is the route's refusal."""
        self.assertEqual(
            self._payload(self._storage(self.stakeholder_key, window="2y"))["window"],
            "2y",
        )
        refused = self._storage(self.stakeholder_key, window="1w")
        self.assertTrue(refused["isError"])
        self.assertIn("Unknown window", refused["content"][0]["text"])

    def test_the_fit_proposal_is_for_a_consultant_up(self):
        """fit=true gives the proposal; a stakeholder is told it is not theirs."""
        payload = self._payload(self._storage(self.consultant_key, fit=True))
        self.assertIs(payload["fit"]["fresh"], False)
        kept = {line["alias"]: line for line in payload["fit"]["lines"]}
        self.assertIn("web", kept)
        self.assertEqual(kept["web"]["modules"], ["web_responsive"])
        low = self._storage(self.stakeholder_key, fit=True)
        self.assertFalse(low["isError"])
        refused = self._payload(low)
        self.assertNotIn("fit", refused)
        self.assertTrue(refused["fit_error"])
        self.assertEqual(refused["latest"]["db_bytes"], 5_000)

    def test_an_instance_out_of_reach_is_not_found(self):
        """An instance the user cannot read answers as one that does not exist."""
        outsider = self._cloud_user("mcp-st-outsider", group="group_cloud_user")
        result = self._call_tool(
            self._api_key(outsider),
            "get_instance_storage",
            {"instance_id": self.staging.id},
        )
        self.assertTrue(result["isError"])

    def test_measuring_queues_the_reading_from_a_consultant_up(self):
        """A consultant's agent queues the job and gets its id and state."""
        job_type = self.env["cloud.job.type"].create(
            {"name": "MCP measure", "code": "mcp_measure_probe", "apply_to": "instance"}
        )
        job = self.env["cloud.job"].sudo().create(
            {
                "name": "measure",
                "instance_id": self.staging.id,
                "host_id": self.host.id,
                "job_type_id": job_type.id,
            }
        )
        with patch.object(
            type(self.env["cloud.instance"]),
            "_measure_storage_now",
            autospec=True,
            return_value=job.id,
        ) as queue:
            payload = self._payload(
                self._call_tool(
                    self.consultant_key,
                    "measure_instance_storage",
                    {"instance_id": self.staging.id},
                )
            )
        queue.assert_called_once()
        self.assertEqual(payload["job_id"], job.id)
        self.assertIn("state", payload)
        row = self.env["cloud.audit.log"].search(
            [("action", "=", "Agent: measure_instance_storage")], limit=1
        )
        self.assertEqual(row.instance_id, self.staging)

    def test_measuring_is_not_a_stakeholder_s(self):
        """The tool is not listed below Consultant and its call is refused."""
        self._assert_refused_by_role(
            self.stakeholder_key,
            "measure_instance_storage",
            {"instance_id": self.staging.id},
        )
        self.assertIn("measure_instance_storage", self._tool_names(self.consultant_key))
        self.assertIn("get_instance_storage", self._tool_names(self.stakeholder_key))

    def test_removing_a_line_that_serves_an_installed_module_is_refused_legibly(self):
        """update_instance answers the refusal with the modules and the coverage."""
        before = self.staging.repo_ids.mapped("url")
        with patch.object(
            type(self.env["cloud.instance"]), "_check_addon_conflicts", autospec=True
        ):
            result = self._call_tool(
                self.developer_key,
                "update_instance",
                {
                    "instance_id": self.staging.id,
                    "vals": {"repos": [{"url": _SALE, "branch": "19.0"}]},
                },
            )
        self.assertTrue(result["isError"], result)
        text = result["content"][0]["text"]
        self.assertIn("web_responsive (web)", text)
        self.assertIn('"coverage"', text)
        self.assertIn('"left_out"', text)
        self.env.invalidate_all()
        self.assertCountEqual(self.staging.repo_ids.mapped("url"), before)

    def test_with_the_protection_off_nothing_is_fitted_or_refused(self):
        """Off, as a panel can set it: the reading is there, fit=true answers why it
        is not offered, and update_instance saves what leaves a module out."""
        self.env["cloud.settings"]._get_system().protect_installed_modules = False
        payload = self._payload(self._storage(self.consultant_key, fit=True))
        self.assertNotIn("fit", payload)
        self.assertIn("off in this panel", payload["fit_error"])
        self.assertEqual(payload["latest"]["db_bytes"], 5_000)
        with patch.object(
            type(self.env["cloud.instance"]), "_check_addon_conflicts", autospec=True
        ):
            result = self._call_tool(
                self.developer_key,
                "update_instance",
                {
                    "instance_id": self.staging.id,
                    "vals": {"repos": [{"id": self.sale.id, "url": _SALE, "branch": "19.0"}]},
                },
            )
        self.assertFalse(result["isError"], result["content"][-1]["text"][:500])
        self.env.invalidate_all()
        self.assertEqual(self.staging.repo_ids.mapped("url"), [_SALE])

    def test_a_line_sent_twice_is_refused_by_update_instance(self):
        """Two lines with one id would be written as the last, though the
        check read both: the save is refused and writes nothing."""
        before = self.staging.repo_ids.mapped("excludes")
        with patch.object(
            type(self.env["cloud.instance"]), "_check_addon_conflicts", autospec=True
        ):
            result = self._call_tool(
                self.developer_key,
                "update_instance",
                {
                    "instance_id": self.staging.id,
                    "vals": {
                        "repos": [
                            {"id": self.web.id, "url": _WEB, "branch": "19.0"},
                            {
                                "id": self.web.id, "url": _WEB, "branch": "19.0",
                                "excludes": "web_responsive",
                            },
                            {"id": self.sale.id, "url": _SALE, "branch": "19.0"},
                        ]
                    },
                },
            )
        self.assertTrue(result["isError"], result)
        self.assertIn("more than once", result["content"][0]["text"])
        self.env.invalidate_all()
        self.assertEqual(self.staging.repo_ids.mapped("excludes"), before)

    def _conflict(self):
        """Raise the conflict of web_responsive between two repositories."""
        return self.staging._raise_addon_conflict_alert(
            [{"addon": "web_responsive", "repos": ["sale-workflow", "web"]}]
        )

    def test_resolve_conflict_refuses_a_winner_the_conflict_did_not_find(self):
        """The tool leaves no installed module out by naming a winner that
        holds none: the answer says which repositories to pick from."""
        alert = self._conflict()
        result = self._call_tool(
            self.consultant_key,
            "resolve_conflict",
            {
                "alert_id": alert.id,
                "kind": "addon",
                "resolutions": {"web_responsive": "nowhere"},
            },
        )
        self.assertTrue(result["isError"], result)
        self.assertIn("sale-workflow, web", result["content"][0]["text"])
        self.env.invalidate_all()
        self.assertEqual(alert.state, "active")
        self.assertFalse(self.web.excludes or self.sale.excludes)

    def test_resolve_conflict_with_a_winner_that_holds_it_goes(self):
        alert = self._conflict()
        result = self._call_tool(
            self.consultant_key,
            "resolve_conflict",
            {
                "alert_id": alert.id,
                "kind": "addon",
                "resolutions": {"web_responsive": "web"},
            },
        )
        self.assertFalse(result["isError"], result["content"][-1]["text"][:500])
        self.env.invalidate_all()
        self.assertEqual(self.sale.excludes, "web_responsive")
        self.assertEqual(alert.state, "dismissed")

    def test_an_agent_is_not_offered_save_anyway(self):
        """A developer's agent gets the refusal without the panel's way past it.

        Save anyway is the panel's alone, from Project Manager up (decision
        of 5-dec-2026): the refusal an agent reads does not offer it, though
        the same developer is offered it in the panel.
        """
        with patch.object(
            type(self.env["cloud.instance"]), "_check_addon_conflicts", autospec=True
        ):
            result = self._call_tool(
                self.developer_key,
                "update_instance",
                {
                    "instance_id": self.staging.id,
                    "vals": {"repos": [{"url": _SALE, "branch": "19.0"}]},
                },
            )
        self.assertTrue(result["isError"], result)
        text = result["content"][0]["text"]
        self.assertIn('"left_out"', text)
        self.assertNotIn("can_save_anyway", text)

    def test_no_tool_takes_save_anyway(self):
        """Neither update_instance nor apply_config accepts it: their schemas refuse it."""
        before = self.staging.repo_ids.mapped("url")
        Dispatch = type(self.env["incubacloud.mcp.dispatch"])
        with patch.object(Dispatch, "_call", autospec=True, return_value={}) as call:
            for name, arguments in (
                ("update_instance", {"vals": {"repos": [{"url": _SALE}]}}),
                ("apply_config", {"actions": {"repos": {"pull": []}}}),
            ):
                result = self._call_tool(
                    self.developer_key,
                    name,
                    {"instance_id": self.staging.id, "save_anyway": True} | arguments,
                )
                self.assertTrue(result["isError"], result)
                self.assertIn(
                    "unknown argument(s): save_anyway", result["content"][0]["text"]
                )
        call.assert_not_called()
        self.env.invalidate_all()
        self.assertCountEqual(self.staging.repo_ids.mapped("url"), before)
        self.assertFalse(
            self.env["cloud.audit.log"].search([("action", "=", "Save anyway")])
        )

    def test_a_request_marked_as_an_agent_may_not_save_anyway(self):
        """The mark the endpoint leaves on the request, as ``agent_mark`` reads
        it, takes Save anyway from a user who has the role for it."""
        manager = self._cloud_user(
            "mcp-st-manager", group="group_cloud_project_manager"
        )
        security = self.env["cloud.security.mixin"].with_user(manager)
        security._check_can_save_anyway()
        self.assertTrue(security._can_save_anyway())
        marked = MagicMock(spec=Request)
        setattr(marked, VIA_REQUEST_ATTR, "API key ci (test-agent)")
        with patch.object(cloud_audit_log, "request", marked):
            self.assertTrue(security._acting_through_agent())
            self.assertFalse(security._can_save_anyway())
            with self.assertRaises(AccessError):
                security._check_can_save_anyway()
