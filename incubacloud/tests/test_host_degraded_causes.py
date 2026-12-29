"""A degraded host says why, from its alerts (18-nov-2026).

The host page and the hosts' cards showed only "Degraded"; the reasons
were alerts seen in the notification bell alone. ``cloud.host.
_degraded_causes`` reads them for the page's band and the card's pill:
short of disk (the Check's low-disk alert, or the disk readings' usage
alerts) and short of tools (the Check's missing-tools alert, whose payload
names them). Nothing is stored: the causes go when the alerts do.
"""
from odoo.addons.incubacloud.models.host_probe_executor import (
    LOW_DISK_ALERT,
    MISSING_TOOLS_ALERT,
    MIN_DISK_GB,
    HostProbeExecutor,
)
from odoo.addons.incubacloud.tests.test_host_state_executors import (
    ALL_TOOLS_OK,
    HostStateCase,
    _probe_facts,
    _run,
)

from ._alert_texts import panel_speaks

_GIB = 1024 ** 3


class TestTheHostSaysWhyItIsDegraded(HostStateCase):

    def setUp(self):
        super().setUp()
        # The Check files its alerts on a durable cursor of its own,
        # which rides on this transaction in test mode.
        self.registry_enter_test_mode()
        self.host = self._host()

    def _check(self, **facts_kw):
        """Run the Check's verdict on ``self.host`` with these facts."""
        ex = self._executor(
            HostProbeExecutor, host=self.host, facts=_probe_facts(**facts_kw),
        )
        ex._missing_tools = []
        ex.job.env = self.env
        ex.job.id = False
        ex.parse_results({})
        _run(ex.on_success({}))
        self.env.invalidate_all()

    def _alert(self, code):
        """Return the newest alert *code* of ``self.host``."""
        return self.env["cloud.alert"].sudo().search([
            ("code", "=", code), ("host_id", "=", self.host.id),
        ], order="id desc", limit=1)

    def test_a_low_disk_says_the_free_and_needed_gb(self):
        self._check(disk=str(int(3.1 * _GIB)))
        self.host.write({"disk_free_gb": 3.1, "disk_usage": 96.0})
        self.assertEqual(self.host.status, "degraded")
        self.assertEqual(self.host._degraded_causes(), [{
            "cause": "low_disk",
            "free_gb": 3.1,
            "needed_gb": MIN_DISK_GB,
            "used_pct": 96,
            "by_usage": False,
        }])

    def test_missing_tools_are_named(self):
        self._check(tools=ALL_TOOLS_OK | {"docker": "MISSING", "copier": "MISSING"})
        self.assertEqual(self.host._degraded_causes(), [{
            "cause": "missing_tools", "tools": ["docker", "copier"],
        }])

    def test_the_tools_are_read_from_the_payload_not_the_text(self):
        """The message is translated: the causes do not parse it."""
        self._check(tools=ALL_TOOLS_OK | {"docker": "MISSING", "copier": "MISSING"})
        alert = self._alert(MISSING_TOOLS_ALERT)
        self.assertEqual(alert.payload, {"tools": ["docker", "copier"]})
        alert.message = "Faltan herramientas de despliegue: otras."
        self.assertEqual(self.host._degraded_causes(), [{
            "cause": "missing_tools", "tools": ["docker", "copier"],
        }])

    def test_an_alert_without_a_payload_names_no_tool(self):
        self.env["cloud.alert"].raise_alert(
            MISSING_TOOLS_ALERT, "Missing deployment tools: copier.",
            host=self.host,
        )
        self.host.write({"status": "degraded"})
        self.assertEqual(self.host._degraded_causes(), [{
            "cause": "missing_tools", "tools": [],
        }])

    def test_the_alerts_are_written_in_the_language_of_the_panel(self):
        """A Check files its alerts in Spanish on a Spanish panel, whoever ran it."""
        self.env["res.lang"]._activate_lang("es_ES")
        panel_speaks(self.env, "es_ES")
        ex = self._executor(
            HostProbeExecutor, host=self.host,
            facts=_probe_facts(
                os="Darwin", disk=str(int(3.1 * _GIB)),
                tools=ALL_TOOLS_OK | {"docker": "MISSING"},
            ),
        )
        ex._missing_tools = []
        ex.job.env = self.env
        ex.job.id = False
        ex.env = self.env(context=self.env.context | {"lang": "en_US"})
        ex.parse_results({})
        _run(ex.on_success({}))
        self.env.invalidate_all()
        self.assertIn("Faltan herramientas de despliegue: docker.",
                      self._alert(MISSING_TOOLS_ALERT).message)
        self.assertIn("3,1 GB libres", self._alert(LOW_DISK_ALERT).message)
        self.assertIn("Sistema operativo no compatible: «Darwin»",
                      self._alert("host_unsupported").message)

    def test_both_causes_disk_first(self):
        self._check(
            disk=str(int(3.1 * _GIB)),
            tools=ALL_TOOLS_OK | {"invoke": "MISSING"},
        )
        self.host.write({"disk_free_gb": 3.1})
        causes = self.host._degraded_causes()
        self.assertEqual([c["cause"] for c in causes], ["low_disk", "missing_tools"])
        self.assertEqual(causes[1]["tools"], ["invoke"])

    def test_the_causes_go_with_the_alerts(self):
        self._check(
            disk=str(int(3.1 * _GIB)),
            tools=ALL_TOOLS_OK | {"invoke": "MISSING"},
        )
        self.host.write({"disk_free_gb": 3.1})
        self.assertTrue(self.host._degraded_causes())
        self._check()
        self.host.write({"disk_free_gb": 40.0})
        self.assertEqual(self.host.status, "compatible")
        self.assertEqual(self.host._degraded_causes(), [])

    def test_a_disk_nearly_full_by_the_readings_says_its_usage(self):
        """The metric rule's alert, on a large disk with room in GB."""
        self.host.write({"disk_free_gb": 45.0, "disk_usage": 92.0})
        self.env["cloud.alert"].sudo().raise_alert(
            "metrics_disk_critical", "Disk on H is 92% full.",
            level="critical", host=self.host,
            confirm_after=1, confirm_window=600,
        )
        self.assertEqual(self.host._degraded_causes(), [{
            "cause": "low_disk",
            "free_gb": 45.0,
            "needed_gb": MIN_DISK_GB,
            "used_pct": 92,
            "by_usage": True,
        }])

    def test_tools_dismissed_by_hand_still_count(self):
        """Dismissing the alert installs nothing: the host stays degraded,
        and the page still says why."""
        self._check(tools=ALL_TOOLS_OK | {"copier": "MISSING"})
        self._alert(MISSING_TOOLS_ALERT).write(
            {"state": "dismissed", "resolution": "manual"},
        )
        self.assertTrue(self.host._check_keeps_degraded())
        self.assertEqual(self.host._degraded_causes(), [{
            "cause": "missing_tools", "tools": ["copier"],
        }])

    def test_a_low_disk_dismissed_by_hand_counts_while_the_disk_is_short(self):
        self._check(disk=str(int(3.1 * _GIB)))
        self._alert(LOW_DISK_ALERT).write(
            {"state": "dismissed", "resolution": "manual"},
        )
        self.host.write({"disk_free_gb": 3.1})
        self.assertEqual(
            [c["cause"] for c in self.host._degraded_causes()], ["low_disk"],
        )
        self.host.write({"disk_free_gb": 40.0})
        self.assertEqual(self.host._degraded_causes(), [])

    def test_a_message_that_lists_no_tools_gives_none(self):
        self.env["cloud.alert"].sudo().raise_alert(
            MISSING_TOOLS_ALERT, "Some tools are missing.", host=self.host,
        )
        self.assertEqual(self.host._degraded_causes(), [{
            "cause": "missing_tools", "tools": [],
        }])
