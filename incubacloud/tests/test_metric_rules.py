"""Tests for the metric-rule cron and the shared alert API (Fase 4 / A6+A7).

The backend is always mocked: these assert the *judgement* — what the
panel does with a PromQL answer — not that VictoriaMetrics works.

The most important test here is the fail-safe: when the backend is
unreachable nothing may be resolved. Resolving on silence would turn an
outage of the metrics stack into an all-green panel.
"""
from datetime import timedelta
from unittest.mock import MagicMock, patch

import psycopg2
import requests

from odoo import fields
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import mute_logger

from odoo.addons.incubacloud.models.cloud_metric_rule import (
    _BUSY_PAUSE,
    BACKEND_UNREACHABLE_CODE,
    central_busy,
)

_MODULE = "odoo.addons.incubacloud.models.cloud_metric_rule"


def _promql(*samples):
    """Build a VictoriaMetrics /api/v1/query success payload."""
    return {
        "status": "success",
        "data": {
            "result": [
                {"metric": labels, "value": [0, str(value)]}
                for labels, value in samples
            ],
        },
    }


class MetricRuleCase(TransactionCase):

    def setUp(self):
        super().setUp()
        self.settings = self.env["cloud.settings"].sudo()._get_system()
        self.settings.write({
            "metrics_enabled": True,
            "metrics_central_url": "http://vm.test:8428",
        })
        self.host = self.env["cloud.host"].create({
            "name": "H1",
            "ip_address": "10.0.0.10",
            "user": "root",
            "wildcard_domain": "h1.example.com",
        })
        # Start from a clean slate: seeded rules would also fire, and a
        # database restored from a real panel may carry an open backend
        # alert or a half-counted suspicion.
        self.env["cloud.metric.rule"].sudo().search([]).write({"active": False})
        self.env["cloud.alert"].sudo().search([
            ("code", "=", BACKEND_UNREACHABLE_CODE), ("state", "=", "active"),
        ]).write({"state": "dismissed"})
        self.env["cloud.alert.suspicion"].sudo().search([]).unlink()
        self.rule = self.env["cloud.metric.rule"].sudo().create({
            "name": "Disk",
            "code": "test_disk",
            "expression": "disk_pct",
            "comparator": "gt",
            "threshold": 90,
            "level": "critical",
            "message": "Disk on %(host)s is %(value)s%% full.",
            # These tests assert the judgement on one answer; the
            # confirmation across cycles has tests of its own.
            "confirm_cycles": 1,
        })

    def _alerts(self, code, state="active"):
        return self.env["cloud.alert"].sudo().search([
            ("code", "=", code), ("state", "=", state),
        ])

    def _run_with(self, payload=None, exc=None):
        """Evaluate the cron against a mocked backend response."""
        resp = MagicMock(spec=requests.Response)
        resp.json.return_value = payload or _promql()
        resp.raise_for_status.return_value = None
        with patch(f"{_MODULE}.requests.get", side_effect=exc,
                   return_value=resp) as mocked:
            self.env["cloud.metric.rule"].sudo()._cron_evaluate()
        return mocked

    def _run_sequence(self, *answers):
        """Evaluate the cron against one backend answer per request.

        Each answer is a payload dict, an exception instance, or an
        HTTP status code (answered as ``raise_for_status`` raising).
        """
        responses = []
        for answer in answers:
            if isinstance(answer, BaseException):
                responses.append(answer)
                continue
            resp = MagicMock(spec=requests.Response)
            if isinstance(answer, int):
                resp.status_code = answer
                error = requests.HTTPError(f"{answer} error", response=resp)
                resp.raise_for_status.side_effect = error
            else:
                resp.json.return_value = answer
                resp.raise_for_status.return_value = None
            responses.append(resp)
        with patch(f"{_MODULE}.requests.get",
                   side_effect=responses) as mocked:
            self.env["cloud.metric.rule"].sudo()._cron_evaluate()
        return mocked


class TestDiskAlertSaysLogsStop(TransactionCase):
    """The disk alert of the metrics central's server says its logs stop.

    Loki stops writing above 90 % of the disk, so on that server a full
    disk also loses logs; on any other server the sentence would be false.
    """

    def setUp(self):
        super().setUp()
        self.rule = self.env.ref("incubacloud.metric_rule_disk_critical")
        self.central = self.env["cloud.host"].create({
            "name": "Central", "ip_address": "10.0.0.20", "user": "root",
            "wildcard_domain": "central.example.com",
        })
        self.other = self.env["cloud.host"].create({
            "name": "Other", "ip_address": "10.0.0.21", "user": "root",
            "wildcard_domain": "other.example.com",
        })
        self.env["cloud.settings"].sudo()._get_system().metrics_central_host_id = (
            self.central.id
        )

    def _text(self, host):
        """The alert text the rule renders for *host* at 95 %."""
        sources, _payload = self.rule._message_extra(host, {}, None, {})
        return self.rule._render_message(host.name, 95, sources)

    def test_central_host_alert_says_logs_stop(self):
        """On the central's server the alert adds the logs sentence."""
        self.assertIn("logs stop being saved", self._text(self.central))

    def test_other_host_alert_stays_as_it_was(self):
        """On a server without the central the alert says nothing of logs."""
        self.assertEqual(
            self._text(self.other), "Disk on Other is 95% full.",
        )


class TestSeededRules(TransactionCase):
    """Guards on the shipped rules — the watchdog got these wrong once."""

    def _rule(self, xmlid):
        return self.env.ref("incubacloud." + xmlid)

    def test_the_staleness_watchdog_can_attribute_its_alert(self):
        """The expression must carry ``host_id`` per host.

        The first version used ``absent(up{job="node"})``. Two faults:
        ``absent()`` returns a series with only its selector's equality
        matchers, so there is no ``host_id`` and ``_resolve_host`` drops
        the sample — the rule could never raise anything; and on a
        fleet-wide selector it only turns 1 when EVERY host is silent,
        which is not a per-host watchdog at all.
        """
        rule = self._rule("metric_rule_host_down")
        self.assertIn(
            "host_id", rule.expression,
            "the watchdog must group by host_id or its alerts cannot be "
            "attributed to a host, and are silently discarded",
        )
        self.assertNotRegex(
            rule.expression, r"^\s*absent\(",
            "absent() cannot carry host labels — see this test's docstring",
        )
        self.assertNotIn(
            "timestamp(last_over_time(", rule.expression,
            "the second attempt: VictoriaMetrics v1.102 returns an EMPTY "
            "result for timestamp() over last_over_time(), verified live, "
            "so this form never fires either. The working shape is the "
            "subquery last_over_time(timestamp(...)[1h:1m]).",
        )
        self.assertIn(
            "last_over_time(timestamp(", rule.expression,
            "the staleness age must survive the series going stale, which "
            "is exactly what the subquery form does and a plain "
            "timestamp(up) does not",
        )
        self.assertGreater(
            rule.threshold, 0,
            "an age-based watchdog needs a real staleness threshold",
        )

    def test_a_host_without_its_proxy_is_named(self):
        """2-nov-2026: a host ran nine hours with no proxy, unnoticed.

        The rule names a host that reports but whose proxy container does
        not: on the live backend the expression is empty with every proxy
        up, and names every host when asked for a container none runs.
        """
        rule = self._rule("metric_rule_proxy_down")
        self.assertEqual(rule.level, "critical")
        self.assertIn('container_last_seen{name="inverseproxy-proxy-1"}', rule.expression)
        self.assertIn("unless on (host_id)", rule.expression)
        self.assertEqual((rule.comparator, rule.threshold), ("gt", 0))
        self.assertGreaterEqual(rule.confirm_cycles, 2, "a recreated proxy is gone for seconds")

    def test_an_oom_kill_in_an_instance_is_critical(self):
        """5-Nov-2026: a panel's smtp counted 36 kills in a month, unseen.

        Counted over a window of its own, so one sample is the verdict,
        per instance and for the three containers that have a memory
        limit of the panel's.
        """
        rule = self._rule("metric_rule_instance_oom")
        self.assertEqual(rule.scope, "instance")
        self.assertEqual(rule.level, "critical")
        self.assertEqual(rule.confirm_cycles, 1)
        self.assertEqual((rule.comparator, rule.threshold), ("gt", 0))
        self.assertIn(
            "increase_prometheus(container_oom_events_total{", rule.expression,
        )
        self.assertNotIn(
            " (increase(", rule.expression,
            "VictoriaMetrics' increase() counts the value a series "
            "appears with as an increase: a series back after a gap with "
            "a counter of 2 read as two kills (checked on v1.102.0, "
            "5-Nov-2026)",
        )
        self.assertIn('instance_id!=""', rule.expression)
        self.assertIn(
            'container_label_com_docker_compose_service=~"odoo|db|smtp"',
            rule.expression,
        )
        self.assertIn("by (instance_id, instance)", rule.expression)

    def test_the_server_waits_read_the_kernel_s_pressure(self):
        """12-nov-2026: a disk or memory too busy for the instances.

        Both read PSI as a percentage, so the message's value reads as
        one; memory reads "full" (nothing ran), the disk "some".
        """
        io = self._rule("metric_rule_host_io_pressure")
        self.assertIn("node_pressure_io_waiting_seconds_total", io.expression)
        self.assertEqual((io.level, io.comparator, io.threshold), ("warning", "gt", 20))
        memory = self._rule("metric_rule_host_memory_pressure")
        self.assertIn("node_pressure_memory_stalled_seconds_total", memory.expression)
        self.assertEqual((memory.level, memory.comparator, memory.threshold), ("critical", "gt", 10))
        for rule in (io, memory):
            self.assertEqual(rule.scope, "host")
            self.assertTrue(rule.expression.startswith("round(100 * "))
            self.assertIn("%(value)s%%", rule.message)

    def test_the_cpu_quota_rule_leaves_one_off_runs_out(self):
        """The odoo container's own share, as the instance board reads it."""
        from ..models.cloud_instance_metrics import _ONE_OFF_NAMES

        rule = self._rule("metric_rule_instance_cpu_throttled")
        self.assertEqual(rule.scope, "instance")
        self.assertEqual((rule.level, rule.comparator, rule.threshold), ("warning", "gt", 25))
        self.assertEqual(rule.expression.count(f'name!~"{_ONE_OFF_NAMES}"'), 2)
        self.assertEqual(rule.expression.count(
            'container_label_com_docker_compose_service="odoo"'), 2)
        self.assertIn("Resources", rule.message)

    def test_the_database_rules_read_only_a_fresh_collector(self):
        """12-nov-2026: node_exporter serves the last file it found, so a
        collector that stopped would repeat its last reading for ever.

        A lock wait is one held over ten minutes (the fewest waiting in
        any minute of them), not two instants five minutes apart.
        """
        locks = self._rule("metric_rule_instance_db_lock_wait")
        self.assertIn("min_over_time(ic_pg_waiting_lock{", locks.expression)
        self.assertIn("[10m]", locks.expression)
        self.assertEqual((locks.comparator, locks.threshold, locks.confirm_cycles), ("gt", 0, 1))
        connections = self._rule("metric_rule_instance_db_connections")
        self.assertIn("ic_pg_connections{", connections.expression)
        self.assertIn("/ ic_pg_max_connections{", connections.expression)
        self.assertEqual((connections.comparator, connections.threshold), ("gt", 85))
        self.assertGreaterEqual(connections.confirm_cycles, 2)
        self.assertIn("%(value)s%%", connections.message)
        for rule in (locks, connections):
            self.assertEqual((rule.scope, rule.level), ("instance", "warning"))
            self.assertTrue(rule.expression.endswith(
                ' and on (host_id) (time() - node_textfile_mtime_seconds'
                '{file=~".*ic_pg.prom"} < 180)'
            ), rule.code)
            # The join needs host_id on the left.
            self.assertIn("by (instance_id, host_id)", rule.expression)

    def test_no_seeded_rule_aggregates_its_own_label_away(self):
        """A rule must not lose the label its alert is attributed by.

        Labels ride along on their own — vmagent stamps ``host``/``host_id``
        on every sample, and the relabelling adds ``instance_id`` — so a
        plain expression needs no mention of them. What *does* drop them
        is an aggregation: ``max by (x)`` keeps only ``x``. So the
        invariant is narrow and mechanical: any ``by (...)`` must include
        whichever label this rule's scope resolves through, or the
        resulting samples cannot be mapped back to anything and are
        silently discarded by the evaluator.

        Scope-aware since instance rules exist: an instance rule groups
        by ``instance_id`` and has no business carrying ``host_id``.
        """
        import re

        for rule in self.env["cloud.metric.rule"].search([]):
            if rule.scope == "instance":
                label = rule.instance_label or "instance_id"
            else:
                label = rule.host_label or "host_id"
            groups = re.findall(r"\bby\s*\(([^)]*)\)", rule.expression)
            for group in groups:
                self.assertIn(
                    label, group,
                    "rule %r (scope %s) aggregates with 'by (%s)', which "
                    "drops %r — its alerts would be unattributable and "
                    "dropped"
                    % (rule.code, rule.scope, group.strip(), label),
                )


class TestPrivilegedJobTypes(TransactionCase):
    """The observability jobs deploy containers: manager-only."""

    def test_observability_job_types_require_manager(self):
        """``enqueue`` is reachable over RPC, so the gate is the backstop.

        Both jobs deploy containers on a host — cAdvisor runs privileged
        with the root filesystem mounted. The panel endpoints check the
        manager role, but that check does not protect a direct
        ``cloud.job.enqueue`` call.
        """
        gated = self.env["cloud.job"]._get_job_type_min_group()
        self.assertEqual(
            gated.get("install_observability"), "group_cloud_manager",
        )
        self.assertEqual(
            gated.get("deploy_metrics_central"), "group_cloud_manager",
        )


class TestRuleEvaluation(MetricRuleCase):

    def test_breach_raises_an_alert(self):
        """A sample over the threshold raises an alert for its host."""
        self._run_with(_promql(({"host_id": str(self.host.id)}, 95.5)))
        alert = self._alerts("test_disk")
        self.assertEqual(len(alert), 1)
        self.assertEqual(alert.host_id, self.host)
        self.assertEqual(alert.level, "critical")
        self.assertIn("95.5", alert.message)
        self.assertIn("H1", alert.message)

    def test_recovery_resolves_the_alert(self):
        """Once back under the threshold the alert is dismissed."""
        self._run_with(_promql(({"host_id": str(self.host.id)}, 95.0)))
        self.assertTrue(self._alerts("test_disk"))
        self._run_with(_promql(({"host_id": str(self.host.id)}, 40.0)))
        self.assertFalse(self._alerts("test_disk"))

    def test_repeated_breach_does_not_duplicate(self):
        """Re-evaluating a standing breach refreshes, never piles up."""
        for value in (95.0, 96.0, 97.0):
            self._run_with(_promql(({"host_id": str(self.host.id)}, value)))
        alerts = self._alerts("test_disk")
        self.assertEqual(len(alerts), 1)
        self.assertIn("97", alerts.message)

    def test_lt_comparator(self):
        """'<' rules fire below the threshold."""
        self.rule.write({"comparator": "lt", "threshold": 10})
        self._run_with(_promql(({"host_id": str(self.host.id)}, 5.0)))
        self.assertTrue(self._alerts("test_disk"))

    def test_sample_without_a_known_host_is_skipped(self):
        """An unattributable sample must not raise a hostless alert."""
        self._run_with(_promql(({"host_id": "99999999"}, 99.0)))
        self.assertFalse(self._alerts("test_disk"))

    def test_disabled_master_switch_does_nothing(self):
        """With observability off the cron must not even query."""
        self.settings.metrics_enabled = False
        mocked = self._run_with(_promql(({"host_id": str(self.host.id)}, 99.0)))
        mocked.assert_not_called()
        self.assertFalse(self._alerts("test_disk"))


class TestRetiredHostsStopAlerting(MetricRuleCase):
    """A host taken out of the fleet must go quiet, and stay quiet.

    Decommissioning does not remove the host's series from the central,
    so it lingers for the whole retention window. ``metrics_host_absent``
    measures precisely that silence, and kept reporting a machine the
    operator had destroyed on purpose as if it had failed.
    """

    def test_an_archived_host_raises_nothing(self):
        self.host.write({"active": False})
        self._run_with(_promql(({"host_id": str(self.host.id)}, 99.0)))
        self.assertFalse(
            self._alerts("test_disk"),
            "a decommissioned host is not a fault: its readings, and its "
            "silence, are the expected outcome",
        )

    def test_archiving_closes_what_was_already_open(self):
        """Otherwise the last alert stays on screen forever.

        Skipping evaluation only stops new ones; whatever was active at
        the moment of retirement would never be resolved by anything.
        """
        self._run_with(_promql(({"host_id": str(self.host.id)}, 99.0)))
        self.assertTrue(self._alerts("test_disk"))
        self.host.write({"active": False})
        self.assertFalse(self._alerts("test_disk"))
        self.assertTrue(
            self._alerts("test_disk", state="dismissed"),
            "the alert must be resolved, so the external channels see "
            "the closure they were told to expect",
        )

    def test_archiving_closes_alerts_with_a_key_too(self):
        """A failed job's alert is keyed by its job type (8-dec-2026).

        Resolved by its code alone, it did not match and stayed open on
        the archived host, with every other keyed alert of it.
        """
        Alert = self.env["cloud.alert"].sudo()
        failed = Alert.raise_alert(
            "job_failed", "Deploy on H1 failed", host=self.host,
            key="job_type:deploy",
        )
        keyed = Alert.raise_alert(
            "test_keyed", "Backup to B failed", host=self.host, key="backend:7",
        )
        self.host.write({"active": False})
        self.assertEqual(failed.state, "dismissed")
        self.assertEqual(keyed.state, "dismissed")
        self.assertEqual(failed.resolution, "auto")

    def test_a_live_host_still_alerts(self):
        """The guard must not silence the fleet it is meant to watch."""
        self._run_with(_promql(({"host_id": str(self.host.id)}, 99.0)))
        self.assertTrue(self._alerts("test_disk"))


class TestBackendFailSafe(MetricRuleCase):
    """The property that matters most: silence is not health.

    The backend alert itself needs two failed evaluations in a row: one
    slow answer through a CDN is not an outage (2026-10-13, a managed
    panel paged its customer over a single 10 s read timeout).
    """

    def test_unreachable_backend_raises_its_own_alert(self):
        self._run_with(exc=requests.ConnectionError("boom"))
        self._run_with(exc=requests.ConnectionError("boom"))
        self.assertTrue(self._alerts(BACKEND_UNREACHABLE_CODE))

    def test_a_central_someone_else_runs_is_the_providers_problem(self):
        """No central was ever deployed from this panel: it reads one it
        does not own, so the outage is for whoever runs it."""
        self.settings.metrics_central_host_id = False
        self._run_with(exc=requests.ConnectionError("boom"))
        self._run_with(exc=requests.ConnectionError("boom"))
        self.assertEqual(
            self._alerts(BACKEND_UNREACHABLE_CODE).audience, "provider",
        )

    def test_a_central_of_our_own_is_our_problem(self):
        self.settings.metrics_central_host_id = self.host
        self._run_with(exc=requests.ConnectionError("boom"))
        self._run_with(exc=requests.ConnectionError("boom"))
        self.assertEqual(
            self._alerts(BACKEND_UNREACHABLE_CODE).audience, "fleet",
        )

    def test_one_failed_evaluation_is_not_yet_an_alert(self):
        self._run_with(exc=requests.ConnectionError("boom"))
        self.assertFalse(self._alerts(BACKEND_UNREACHABLE_CODE))

    def test_a_success_between_failures_starts_the_count_over(self):
        self._run_with(exc=requests.ConnectionError("boom"))
        self._run_with(_promql())
        self._run_with(exc=requests.ConnectionError("boom"))
        self.assertFalse(self._alerts(BACKEND_UNREACHABLE_CODE))

    def test_unreachable_backend_does_not_resolve_existing_alerts(self):
        """A dead backend must never clear standing alerts."""
        self._run_with(_promql(({"host_id": str(self.host.id)}, 99.0)))
        self.assertTrue(self._alerts("test_disk"))
        self._run_with(exc=requests.ConnectionError("boom"))
        self.assertTrue(
            self._alerts("test_disk"),
            "an unreachable backend silently cleared a real alert",
        )

    def test_backend_recovery_clears_the_backend_alert(self):
        self._run_with(exc=requests.ConnectionError("boom"))
        self._run_with(exc=requests.ConnectionError("boom"))
        self.assertTrue(self._alerts(BACKEND_UNREACHABLE_CODE))
        self._run_with(_promql())
        self.assertFalse(self._alerts(BACKEND_UNREACHABLE_CODE))

    def test_promql_error_status_is_treated_as_unreachable(self):
        """A malformed query is a backend problem, not 'all clear'."""
        self._run_with({"status": "error", "error": "parse failure"})
        self._run_with({"status": "error", "error": "parse failure"})
        self.assertTrue(self._alerts(BACKEND_UNREACHABLE_CODE))


class TestQueryRetry(MetricRuleCase):
    """One transport hiccup is retried once; a refusal is not.

    A fresh connection lands on another CDN edge, which is exactly what
    cured the 2026-10-13 timeouts on the next cron tick.
    """

    def _breach(self):
        """A sample of this test's host over the threshold."""
        return _promql(({"host_id": str(self.host.id)}, 99.0))

    def test_a_timeout_absorbed_by_the_retry_counts_for_nothing(self):
        """The rules are evaluated as if the first attempt never happened."""
        mocked = self._run_sequence(requests.Timeout("slow"), self._breach())
        self.assertEqual(mocked.call_count, 2)
        self.assertTrue(self._alerts("test_disk"))
        self._run_sequence(requests.Timeout("slow"), self._breach())
        self.assertFalse(self._alerts(BACKEND_UNREACHABLE_CODE))

    def test_a_connection_error_is_retried(self):
        mocked = self._run_sequence(
            requests.ConnectionError("reset"), self._breach(),
        )
        self.assertEqual(mocked.call_count, 2)
        self.assertTrue(self._alerts("test_disk"))

    def test_a_server_error_is_retried(self):
        mocked = self._run_sequence(502, self._breach())
        self.assertEqual(mocked.call_count, 2)
        self.assertTrue(self._alerts("test_disk"))

    def test_a_client_error_is_not_retried(self):
        """401/404 will answer the same twice: retrying only hides it."""
        mocked = self._run_sequence(401, self._breach())
        self.assertEqual(mocked.call_count, 1)
        self.assertFalse(self._alerts("test_disk"))

    def test_a_promql_error_is_not_retried(self):
        mocked = self._run_sequence(
            {"status": "error", "error": "parse failure"}, self._breach(),
        )
        self.assertEqual(mocked.call_count, 1)

    def test_a_second_failure_in_a_row_is_reported(self):
        mocked = self._run_sequence(
            requests.Timeout("slow"), requests.Timeout("slow"),
        )
        self.assertEqual(mocked.call_count, 2)
        self.assertFalse(self._alerts("test_disk"))


class TestABusyCentral(MetricRuleCase):
    """A 429 is the central busy, not down (Fable A1, 12-nov-2026).

    vmauth answers it at once to a user over its cap on requests in
    flight. Counted as a failure, a busy central would raise
    ``metrics_backend_unreachable``.
    """

    def _breach(self):
        """A sample of this test's host over the threshold."""
        return _promql(({"host_id": str(self.host.id)}, 99.0))

    def _run_busy(self, *answers):
        """Evaluate with *answers*, the pause before a retry patched out."""
        with patch(f"{_MODULE}.time.sleep") as pause:
            mocked = self._run_sequence(*answers)
        return mocked, pause

    def test_a_429_is_asked_again_after_a_pause(self):
        mocked, pause = self._run_busy(429, self._breach())
        self.assertEqual(mocked.call_count, 2)
        pause.assert_called_once_with(_BUSY_PAUSE)
        self.assertTrue(self._alerts("test_disk"))

    @mute_logger(_MODULE)
    def test_a_central_busy_twice_is_not_an_outage(self):
        for _run in range(3):
            self._run_busy(429, 429)
        self.assertFalse(self._alerts(BACKEND_UNREACHABLE_CODE))

    @mute_logger(_MODULE)
    def test_a_busy_run_resolves_nothing(self):
        """Neither an outage nor an answer: what stood still stands."""
        self._run_with(_promql(({"host_id": str(self.host.id)}, 99.0)))
        self._run_with(exc=requests.ConnectionError("boom"))
        self._run_with(exc=requests.ConnectionError("boom"))
        self.assertTrue(self._alerts(BACKEND_UNREACHABLE_CODE))
        self._run_busy(429, 429)
        self.assertTrue(self._alerts("test_disk"))
        self.assertTrue(self._alerts(BACKEND_UNREACHABLE_CODE))

    def test_only_a_429_is_busy(self):
        def http_error(status):
            resp = MagicMock(spec=requests.Response)
            resp.status_code = status
            return requests.HTTPError(str(status), response=resp)

        self.assertTrue(central_busy(http_error(429)))
        for exc in (http_error(503), http_error(401),
                    requests.ConnectionError("reset"), ValueError("promql")):
            self.assertFalse(central_busy(exc), exc)


class TestRuleConfirmation(MetricRuleCase):
    """A rule confirms a breach across cycles before it alerts."""

    def setUp(self):
        super().setUp()
        self.rule.confirm_cycles = 2

    def _breach(self):
        """A sample of this test's host over the threshold."""
        return _promql(({"host_id": str(self.host.id)}, 99.0))

    def _clear(self):
        """A sample of this test's host under the threshold."""
        return _promql(({"host_id": str(self.host.id)}, 10.0))

    def test_the_default_is_two_cycles(self):
        rule = self.env["cloud.metric.rule"].sudo().create({
            "name": "D", "code": "test_default", "expression": "x",
            "comparator": "gt", "threshold": 1, "message": "%(host)s",
        })
        self.assertEqual(rule.confirm_cycles, 2)

    def test_one_breaching_sample_raises_nothing(self):
        self._run_with(self._breach())
        self.assertFalse(self._alerts("test_disk"))

    def test_two_breaching_cycles_raise(self):
        self._run_with(self._breach())
        self._run_with(self._breach())
        self.assertTrue(self._alerts("test_disk"))

    def test_a_clear_sample_in_between_starts_over(self):
        self._run_with(self._breach())
        self._run_with(self._clear())
        self._run_with(self._breach())
        self.assertFalse(self._alerts("test_disk"))

    def test_the_seeded_rules_declare_their_cycles(self):
        """Windowed expressions confirm on their own; instant ones do not."""
        ref = self.env.ref
        self.assertEqual(ref("incubacloud.metric_rule_host_down").confirm_cycles, 1)
        self.assertEqual(ref("incubacloud.metric_rule_disk_critical").confirm_cycles, 2)
        self.assertEqual(ref("incubacloud.metric_rule_memory_high").confirm_cycles, 2)
        self.assertEqual(ref("incubacloud.metric_rule_load_high").confirm_cycles, 2)
        self.assertEqual(ref("incubacloud.metric_rule_instance_down").confirm_cycles, 2)
        self.assertEqual(ref("incubacloud.metric_rule_instance_errors").confirm_cycles, 1)
        self.assertEqual(ref("incubacloud.metric_rule_instance_oom").confirm_cycles, 1)
        self.assertEqual(ref("incubacloud.metric_rule_instance_cpu_throttled").confirm_cycles, 3)
        self.assertEqual(ref("incubacloud.metric_rule_host_io_pressure").confirm_cycles, 3)
        self.assertEqual(ref("incubacloud.metric_rule_host_memory_pressure").confirm_cycles, 2)


class TestAlertApi(TransactionCase):
    """The shared dedup rule behind both producers (executors and cron)."""

    def setUp(self):
        super().setUp()
        self.Alert = self.env["cloud.alert"].sudo()
        self.host = self.env["cloud.host"].create({
            "name": "H", "ip_address": "10.0.0.2", "user": "root",
            "wildcard_domain": "h.example.com",
        })

    def test_raise_is_idempotent(self):
        first = self.Alert.raise_alert("c", "one", host=self.host)
        second = self.Alert.raise_alert("c", "two", host=self.host)
        self.assertEqual(first, second)
        self.assertEqual(first.message, "two")

    def test_resolve_is_idempotent(self):
        self.Alert.raise_alert("c", "m", host=self.host)
        self.Alert.resolve_alert("c", host=self.host)
        # Resolving again must not raise, and must stay resolved.
        self.Alert.resolve_alert("c", host=self.host)
        self.assertFalse(self.Alert.search([
            ("code", "=", "c"), ("state", "=", "active"),
        ]))

    def test_host_and_instance_alerts_are_distinct(self):
        """Same code, different target = different alert."""
        project = self.env["cloud.project"].create({"name": "P"})
        inst = self.env["cloud.instance"].create({
            "name": "i1", "project_id": project.id, "environment": "staging",
        })
        self.Alert.raise_alert("c", "host one", host=self.host)
        self.Alert.raise_alert("c", "instance one", instance=inst)
        self.assertEqual(len(self.Alert.search([
            ("code", "=", "c"), ("state", "=", "active"),
        ])), 2)

    def test_resolving_one_target_leaves_the_other(self):
        project = self.env["cloud.project"].create({"name": "P2"})
        inst = self.env["cloud.instance"].create({
            "name": "i2", "project_id": project.id, "environment": "staging",
        })
        self.Alert.raise_alert("c", "h", host=self.host)
        self.Alert.raise_alert("c", "i", instance=inst)
        self.Alert.resolve_alert("c", host=self.host)
        remaining = self.Alert.search([
            ("code", "=", "c"), ("state", "=", "active"),
        ])
        self.assertEqual(remaining.instance_id, inst)


# post_install: creating res.users at_install trips over the
# autopost_bills not-null constraint account adds later.
@tagged("post_install", "-at_install")
class TestAlertConfirmation(TransactionCase):
    """``confirm_after``: a measurement is only an alert once it has been
    seen enough times in a row. The sightings before that are kept
    apart from the alerts, so nothing that lists, counts or notifies
    alerts ever sees a suspicion."""

    def setUp(self):
        super().setUp()
        self.Alert = self.env["cloud.alert"].sudo()
        self.Suspicion = self.env["cloud.alert.suspicion"].sudo()
        self.host = self.env["cloud.host"].create({
            "name": "HC", "ip_address": "10.0.0.3", "user": "root",
            "wildcard_domain": "hc.example.com",
        })

    def _active(self, code="c"):
        """Return the active alerts with *code*."""
        return self.Alert.search([
            ("code", "=", code), ("state", "=", "active"),
        ])

    def _suspicions(self, code="c"):
        """Return the suspicions with *code*."""
        return self.Suspicion.search([("code", "=", code)])

    def test_the_default_is_the_old_behaviour(self):
        self.Alert.raise_alert("c", "m", host=self.host)
        self.assertTrue(self._active())
        self.assertFalse(self._suspicions())

    def test_the_first_sighting_is_a_suspicion_not_an_alert(self):
        result = self.Alert.raise_alert(
            "c", "m", host=self.host, confirm_after=2,
        )
        self.assertFalse(result)
        self.assertFalse(self._active())
        suspicion = self._suspicions()
        self.assertEqual(len(suspicion), 1)
        self.assertEqual(suspicion.occurrences, 1)
        self.assertEqual(suspicion.host_id, self.host)

    def test_the_nth_sighting_raises_and_clears_the_suspicion(self):
        self.Alert.raise_alert("c", "m", host=self.host, confirm_after=3)
        self.Alert.raise_alert("c", "m", host=self.host, confirm_after=3)
        self.assertFalse(self._active())
        alert = self.Alert.raise_alert(
            "c", "now", host=self.host, confirm_after=3,
        )
        self.assertTrue(alert)
        self.assertEqual(alert.message, "now")
        self.assertFalse(self._suspicions())

    def test_a_suspicion_is_notified_only_once_confirmed(self):
        user = self.env["res.users"].create({
            "name": "pm", "login": "pm-confirm", "email": "pm@example.com",
            "group_ids": [
                (4, self.env.ref("base.group_user").id),
                (4, self.env.ref("incubacloud.group_cloud_project_manager").id),
            ],
            "cloud_notification_level": "all",
        })
        Mail = self.env["mail.mail"].sudo()
        self.Alert.raise_alert("c", "m", host=self.host, confirm_after=2)
        self.assertFalse(Mail.search([("email_to", "=", user.email)]))
        self.Alert.raise_alert("c", "m", host=self.host, confirm_after=2)
        self.assertTrue(Mail.search([("email_to", "=", user.email)]))

    def test_resolving_clears_a_pending_suspicion(self):
        self.Alert.raise_alert("c", "m", host=self.host, confirm_after=2)
        self.Alert.resolve_alert("c", host=self.host)
        self.assertFalse(self._suspicions())
        self.Alert.raise_alert("c", "m", host=self.host, confirm_after=2)
        self.assertFalse(self._active(), "the count did not start over")

    def test_an_old_suspicion_starts_over(self):
        self.Alert.raise_alert(
            "c", "m", host=self.host, confirm_after=2, confirm_window=600,
        )
        self._suspicions().write({
            "last_seen_at": fields.Datetime.now() - timedelta(seconds=601),
        })
        self.Alert.raise_alert(
            "c", "m", host=self.host, confirm_after=2, confirm_window=600,
        )
        self.assertFalse(self._active())
        self.assertEqual(self._suspicions().occurrences, 1)

    def test_a_recent_suspicion_counts(self):
        self.Alert.raise_alert(
            "c", "m", host=self.host, confirm_after=2, confirm_window=600,
        )
        self._suspicions().write({
            "last_seen_at": fields.Datetime.now() - timedelta(seconds=599),
        })
        self.Alert.raise_alert(
            "c", "m", host=self.host, confirm_after=2, confirm_window=600,
        )
        self.assertTrue(self._active())

    def test_a_standing_alert_is_refreshed_without_counting(self):
        self.Alert.raise_alert("c", "one", host=self.host)
        alert = self.Alert.raise_alert(
            "c", "two", host=self.host, confirm_after=2,
        )
        self.assertEqual(alert.message, "two")
        self.assertFalse(self._suspicions())

    def test_targets_are_counted_apart(self):
        project = self.env["cloud.project"].create({"name": "PC"})
        inst = self.env["cloud.instance"].create({
            "name": "ic", "project_id": project.id, "environment": "staging",
        })
        self.Alert.raise_alert("c", "h", host=self.host, confirm_after=2)
        self.Alert.raise_alert("c", "i", instance=inst, confirm_after=2)
        self.assertFalse(self._active())
        self.assertEqual(len(self._suspicions()), 2)
        self.Alert.raise_alert("c", "h", host=self.host, confirm_after=2)
        self.assertEqual(self._active().host_id, self.host)

    def test_a_global_suspicion_is_counted_too(self):
        self.Alert.raise_alert("g", "m", confirm_after=2)
        self.assertFalse(self._active("g"))
        self.Alert.raise_alert("g", "m", confirm_after=2)
        self.assertTrue(self._active("g"))

    def test_gc_drops_stale_suspicions(self):
        self.Alert.raise_alert("c", "m", host=self.host, confirm_after=2)
        self._suspicions().write({
            "last_seen_at": fields.Datetime.now() - timedelta(days=2),
        })
        self.Alert._gc()
        self.assertFalse(self._suspicions())

    def test_gc_keeps_fresh_suspicions(self):
        self.Alert.raise_alert("c", "m", host=self.host, confirm_after=2)
        self.Alert._gc()
        self.assertTrue(self._suspicions())


class TestBackendCredential(MetricRuleCase):
    """The panel must present the credential the central enforces."""

    def test_the_query_authenticates_as_this_panel_account(self):
        """Without this the panel 401s against its own backend.

        The user half is not cosmetic: the central derives the label
        filter it forces on every query from whoever authenticated, so
        querying as the wrong user returns another account's series or
        none at all. A 401, from the cron's point of view, is
        indistinguishable from an outage — it raises the unreachable
        alert and stops resolving.
        """
        self.settings.metrics_account = "acct_deadbeef"
        self.settings.metrics_remote_write_token = "s3cr3t"
        mocked = self._run_with(_promql())
        self.assertEqual(
            mocked.call_args.kwargs.get("auth"), ("acct_deadbeef", "s3cr3t"),
        )

    def test_no_credential_is_sent_when_none_is_configured(self):
        """A central deployed without a token accepts anonymous reads."""
        self.settings.metrics_remote_write_token = ""
        mocked = self._run_with(_promql())
        self.assertIsNone(mocked.call_args.kwargs.get("auth"))

    def test_a_token_without_an_account_sends_nothing(self):
        """Half a credential must fail loudly, not guess a username.

        Guessing would resurrect the old fixed ``incubacloud`` user and
        authenticate as somebody else's account on a shared central —
        the exact confusion per-account credentials exist to remove.
        """
        self.settings.metrics_account = False
        self.settings.metrics_remote_write_token = "s3cr3t"
        mocked = self._run_with(_promql())
        self.assertIsNone(mocked.call_args.kwargs.get("auth"))


class TestInstanceScopedRules(MetricRuleCase):
    """Rules that describe an instance, not the host it happens to be on."""

    def setUp(self):
        super().setUp()
        self.host = self.env["cloud.host"].create({
            "name": "HInst", "ip_address": "10.0.0.70", "user": "root",
            "wildcard_domain": "hinst.example.com",
        })
        project = self.env["cloud.project"].create({"name": "PInst"})
        self.instance = self.env["cloud.instance"].create({
            "name": "prod", "project_id": project.id,
            "environment": "production", "host_id": self.host.id,
            "odoo_version": "19.0",
        })
        self.rule = self.env["cloud.metric.rule"].create({
            "name": "Instance down", "code": "test_instance_down",
            "scope": "instance",
            "expression": "irrelevant", "comparator": "gt",
            "threshold": 300.0, "level": "critical",
            "message": "Instance %(host)s is silent (%(value)s s).",
            # One answer, one judgement; confirmation has its own tests.
            "confirm_cycles": 1,
        })

    def _alerts(self):
        return self.env["cloud.alert"].sudo().search([
            ("code", "=", "test_instance_down"),
            ("state", "=", "active"),
        ])

    def _sample(self, age):
        return [({"instance_id": str(self.instance.id)}, age)]

    def test_a_breach_raises_against_the_instance(self):
        self.rule._sync_alerts(self._sample(600.0))
        alerts = self._alerts()
        self.assertTrue(alerts)
        self.assertEqual(alerts[0].instance_id, self.instance)

    def test_a_healthy_instance_resolves(self):
        self.rule._sync_alerts(self._sample(600.0))
        self.rule._sync_alerts(self._sample(10.0))
        self.assertFalse(self._alerts())

    def test_a_sample_for_an_unknown_instance_is_skipped(self):
        """An unattributable alert is worse than no alert."""
        self.rule._sync_alerts([({"instance_id": "999999999"}, 600.0)])
        self.assertFalse(self._alerts())

    def test_a_suppressed_instance_never_alerts(self):
        """The sleeping-instance trap.

        An instance a layer puts to sleep stops every container on
        purpose, so cAdvisor goes quiet and a naive rule concludes it is
        down. Every sleeping instance would then raise a critical alert
        nightly, and operators would learn to ignore the one that
        matters. Core asks the instance; a layer that puts instances to
        sleep is what knows about sleeping.
        """
        self.patch(
            type(self.instance), "_metric_alerts_suppressed",
            lambda inst: True,
        )
        self.rule._sync_alerts(self._sample(600.0))
        self.assertFalse(self._alerts())

    def test_suppression_also_clears_an_alert_already_raised(self):
        """Going to sleep must clear the alert, not freeze it on screen."""
        self.rule._sync_alerts(self._sample(600.0))
        self.assertTrue(self._alerts())
        self.patch(
            type(self.instance), "_metric_alerts_suppressed",
            lambda inst: True,
        )
        self.rule._sync_alerts(self._sample(600.0))
        self.assertFalse(self._alerts())


    def test_an_oom_kill_raises_against_the_instance(self):
        """The shipped OOM rule, judged on one answer: a kill alerts, none clears."""
        rule = self.env.ref("incubacloud.metric_rule_instance_oom")
        sample = {"instance_id": str(self.instance.id), "instance": "prod"}
        rule._sync_alerts([(sample, 2.0)])
        alert = self.env["cloud.alert"].sudo().search([
            ("code", "=", "metrics_instance_oom"), ("state", "=", "active"),
        ])
        self.assertEqual(alert.instance_id, self.instance)
        self.assertEqual(alert.level, "critical")
        self.assertIn("killed 2 process(es)", alert.message)
        rule._sync_alerts([(sample, 0.0)])
        self.assertFalse(self.env["cloud.alert"].sudo().search([
            ("code", "=", "metrics_instance_oom"), ("state", "=", "active"),
        ]))

    def test_a_held_back_instance_is_named_with_its_share(self):
        """The shipped CPU quota rule, judged on one answer."""
        rule = self.env.ref("incubacloud.metric_rule_instance_cpu_throttled")
        rule.confirm_cycles = 1
        sample = {"instance_id": str(self.instance.id), "instance": "prod"}
        rule._sync_alerts([(sample, 31.0)])
        alert = self.env["cloud.alert"].sudo().search([
            ("code", "=", "metrics_instance_cpu_throttled"), ("state", "=", "active"),
        ])
        self.assertEqual(alert.instance_id, self.instance)
        self.assertIn("(31% of the time)", alert.message)
        rule._sync_alerts([(sample, 5.0)])
        self.assertFalse(self.env["cloud.alert"].sudo().search([
            ("code", "=", "metrics_instance_cpu_throttled"), ("state", "=", "active"),
        ]))

    def test_a_lock_wait_and_a_full_database_are_named(self):
        """The shipped database rules, judged on one answer each."""
        sample = {"instance_id": str(self.instance.id), "host_id": "1"}
        locks = self.env.ref("incubacloud.metric_rule_instance_db_lock_wait")
        locks._sync_alerts([(sample, 2.0)])
        connections = self.env.ref("incubacloud.metric_rule_instance_db_connections")
        connections.confirm_cycles = 1
        connections._sync_alerts([(sample, 88.0)])
        alerts = self.env["cloud.alert"].sudo().search([
            ("code", "in", ("metrics_instance_db_lock_wait", "metrics_instance_db_connections")),
            ("state", "=", "active"),
        ])
        self.assertEqual(alerts.instance_id, self.instance)
        messages = " ".join(alerts.mapped("message"))
        self.assertIn("waiting for a lock for 10 minutes", messages)
        self.assertIn("uses 88% of its connections", messages)

class TestRuleCodeUniqueness(TransactionCase):
    """BUG-002 — ``code`` is the alert's identity, so it has to be unique.

    The model declared ``_sql_constraints = [("code_uniq", ...)]``, an
    attribute Odoo 19 never reads: ``_add_sql_constraints`` applies
    ``_table_objects``, which only ``models.Constraint``/``Index``
    descriptors populate. Nothing failed and nothing warned at runtime —
    the uniqueness simply was not there, in any database.

    That is not cosmetic. ``_cron_evaluate`` calls
    ``raise_alert(self.code, ...)`` and ``resolve_alert(self.code, ...)``,
    and ``cloud.alert`` dedups on ``(code, host, instance)``. Two active
    rules on one code share a single alert row: each cron pass, the rule
    that is not breaching resolves the alert the breaching one just
    raised. A real alert that switches itself off, in an alerting system.
    """

    def _make(self, code, **kw):
        """Create an active rule with sane defaults; ``kw`` overrides any."""
        vals = {
            "name": kw.pop("name", f"Rule {code}"),
            "code": code,
            "expression": "some_metric",
            "comparator": "gt",
            "threshold": 1,
            "level": "warning",
            "message": "breached",
        }
        vals.update(kw)
        return self.env["cloud.metric.rule"].sudo().create(vals)

    def test_two_active_rules_cannot_share_a_code(self):
        """The core case: the second active rule on a code is refused."""
        self._make("bug002_dup")
        with self.assertRaises(psycopg2.IntegrityError), \
                mute_logger("odoo.sql_db"), self.env.cr.savepoint():
            self._make("bug002_dup", name="Impostor")
            self.env.flush_all()

    def test_renaming_onto_a_taken_code_is_refused(self):
        """The write path has to be covered too, not just create.

        A quota that only holds while nobody edits an existing row is not
        a quota — an index covers both by construction, which is half the
        reason to push this down to the database.
        """
        self._make("bug002_taken")
        other = self._make("bug002_free")
        with self.assertRaises(psycopg2.IntegrityError), \
                mute_logger("odoo.sql_db"), self.env.cr.savepoint():
            other.code = "bug002_taken"
            self.env.flush_all()

    def test_an_archived_rule_does_not_reserve_its_code(self):
        """Why the index is partial rather than a plain UNIQUE (code).

        Only active rules are evaluated, so only they can fight over an
        alert. Letting an archived rule hold its code hostage forever
        would be a new restriction nobody asked for.
        """
        old = self._make("bug002_recycled")
        old.active = False
        # Flush the archive before inserting the replacement: inside one
        # transaction the INSERT can reach the database ahead of the
        # pending UPDATE and collide with the row it is replacing. In the
        # panel these are two separate requests, so this only bites code
        # that archives and re-creates without a flush in between.
        self.env.flush_all()
        fresh = self._make("bug002_recycled", name="Replacement")
        self.env.flush_all()
        self.assertTrue(fresh.exists())
        self.assertNotEqual(fresh.id, old.id)

    def test_reviving_an_archived_duplicate_is_refused(self):
        """The exit the pre-migration leaves behind must stay closed.

        1.0.98 archives duplicates instead of deleting them, so the
        operator keeps the row. Re-enabling it without fixing the code
        has to fail — otherwise the migration just defers the collision.
        """
        self._make("bug002_revive")
        archived = self._make("bug002_revive_tmp")
        archived.write({"active": False, "code": "bug002_revive"})
        self.env.flush_all()
        with self.assertRaises(psycopg2.IntegrityError), \
                mute_logger("odoo.sql_db"), self.env.cr.savepoint():
            archived.active = True
            self.env.flush_all()

    def test_the_seeded_rules_have_distinct_codes(self):
        """The shipped data must satisfy the constraint it now lives under."""
        codes = self.env["cloud.metric.rule"].sudo().search([]).mapped("code")
        self.assertEqual(
            len(codes), len(set(codes)),
            "two shipped rules share an alert code; they would resolve "
            "each other's alerts",
        )
