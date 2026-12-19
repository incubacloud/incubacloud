"""The ``instance_error_logs`` payload must survive the container.

An alert whose payload holds only the ERROR headline is undiagnosable
once the instance has been rebuilt and its logs are gone — which is
exactly what happened on 2026-08-16, when three
``Exception during request handling`` groups were left without a stack
by the next rebuild. The probe now carries the traceback lines that
follow each header, bounded so a log stuck in a loop cannot inflate the
serialized payload.
"""
import asyncio
import pathlib
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests.common import BaseCase, TransactionCase

from odoo.addons.incubacloud.models import instance_health_executor
from odoo.addons.incubacloud.models.instance_health_executor import (
    _ERROR_CONTEXT_CHARS,
    _ERROR_CONTEXT_TAIL,
    _ERROR_GROUPS_MAX,
    InstanceHealthExecutor,
)

_HEADER = (
    "2026-08-16 17:50:03,123 7 ERROR prod odoo.http: "
    "Exception during request handling."
)
_SECOND_HEADER = (
    "2026-08-16 17:51:10,000 7 ERROR prod odoo.sql_db: "
    "bad query"
)
_TRACEBACK = [
    "Traceback (most recent call last):",
    '  File "/usr/lib/python3/dist-packages/odoo/http.py", line 1, in dispatch',
    "    return self._do_it()",
    "ValueError: boom",
]

#: A real Odoo cron traceback: ``ir_cron`` → ``ir_actions`` →
#: ``safe_eval`` → the addon → the ORM. Thirty-odd frames, and the one
#: line that says what broke is the last.
_LONG_TRACEBACK = [
    "Traceback (most recent call last):",
    *[
        f'  File "/opt/odoo/odoo/addons/base/models/frame{n}.py", '
        f'line {n}, in step{n}'
        for n in range(30)
    ],
    "    record._check_field_access(self, 'read')",
    "odoo.exceptions.AccessError: You do not have enough rights to "
    'access the field "remote_panel_url" on IncubaCloud Settings.',
]

#: What ``grep -A`` prints once the traceback is over: the next log
#: records, at whatever level. Alert 3115 (7-sep-2026) kept thirteen of
#: these under its ERROR and the exception as line 1 of a 14-line tail.
_AFTERMATH = [
    f"2026-09-07 08:34:{n:02d},000 7 INFO prod werkzeug: "
    f'192.0.2.{n} - - [07/Sep/2026 08:34:{n:02d}] '
    '"POST /websocket HTTP/1.1" 200 -'
    for n in range(13)
]
_WARNING_LINE = (
    "2026-08-16 17:50:04,000 7 WARNING prod odoo.addons.base: "
    "something unrelated"
)
#: Odoo's website visitor insert losing its race, as alert 3195 kept it
#: (22-oct-2026): the query on the header line, as a bytes repr whose
#: newlines are escaped, and the failure on the line under it.
_VISITOR_RACE_HEADER = (
    "2026-10-22 04:16:22,948 37 ERROR prod odoo.sql_db: bad query: "
    'b"\\n                WITH visitor AS (\\n                    \\n'
    "            INSERT INTO website_visitor (\\n                partner_id, "
    "access_token, last_connection_datetime, visit_count, lang_id, "
    "website_id, timezone, write_uid, create_uid, write_date, create_date, "
    "country_id)\\n            VALUES (NULL, 'c48d4582e93cfd6e00d10ce7b8053885')\""
)
_SERIALIZATION_FAILURE = (
    "ERROR: could not serialize access due to concurrent update"
)
#: The same failure on a table of the instance's own.
_ORDER_RACE_HEADER = (
    "2026-10-22 04:17:00,000 37 ERROR prod odoo.sql_db: bad query: "
    'b"UPDATE sale_order SET state = \'sale\' WHERE id IN (7)"'
)
#: An upsert of the panel's first steps losing the same race (19-dec-2026).
_FIRST_STEP_RACE_HEADER = (
    "2026-12-19 09:41:07,311 29 ERROR prod odoo.sql_db: bad query: "
    "b'INSERT INTO \"cloud_first_step\" (\"code\", \"state\") VALUES "
    "(\\'deploy\\', \\'done\\') ON CONFLICT (\"code\") DO UPDATE SET "
    "\"state\" = EXCLUDED.\"state\"'"
)
#: PostgreSQL's deadlock, as ``sql_db`` logs it: the message, then the
#: detail, hint and context lines it carries.
_DEADLOCK_HEADER = (
    "2026-12-19 09:42:00,100 29 ERROR prod odoo.sql_db: bad query: "
    "b'UPDATE \"stock_quant\" SET \"quantity\" = 3 WHERE id IN (12)'"
)
_DEADLOCK = [
    "ERROR: deadlock detected",
    "DETAIL:  Process 81 waits for ShareLock on transaction 900; "
    "blocked by process 82.",
    "Process 82 waits for ShareLock on transaction 901; blocked by process 81.",
    "HINT:  See server log for query details.",
    'CONTEXT:  while updating tuple (0,7) in relation "stock_quant"',
]
#: The registry's lock, waited for while modules install (19-dec-2026).
_LOCK_TIMEOUT_HEADER = (
    "2026-12-19 09:43:00,200 29 ERROR prod odoo.sql_db: bad query: "
    "b\"SELECT pg_advisory_lock_shared(hashtext('registry_loading'))\""
)
_LOCK_TIMEOUT = "ERROR: canceling statement due to lock timeout"
#: A transaction a failure left aborted, going on as if nothing happened.
_ABORTED_TRANSACTION = (
    "ERROR: current transaction is aborted, commands ignored until end of "
    "transaction block"
)
#: The bus's worker failing to fetch notifications, then trying again.
_BUS_HEADER = (
    "2026-12-19 09:44:00,300 29 ERROR ? odoo.addons.bus.bus_dispatcher: "
    "Bus._worker_loop: failed to fetch notifications for db prod."
)
_BUS_FRAMES = [
    "Traceback (most recent call last):",
    '  File "/opt/odoo/addons/bus/bus_dispatcher.py", line 370, in _worker_loop',
    "    with acquire_cursor(dbname) as cr:",
    '  File "/opt/odoo/odoo/sql_db.py", line 354, in execute',
    "    res = self._obj.execute(query, params)",
]
_BUS_LOCK_TIMEOUT = [
    *_BUS_FRAMES,
    "psycopg2.errors.LockNotAvailable: canceling statement due to lock timeout",
]
_BUS_REFUSED = [
    *_BUS_FRAMES,
    'psycopg2.OperationalError: connection to server at "db" (172.18.0.3), '
    "port 5432 failed: Connection refused",
    "\tIs the server running on that host and accepting TCP/IP connections?",
]
#: A request whose conflict Odoo could not get past in five tries.
_REQUEST_SERIALIZATION = [
    "Traceback (most recent call last):",
    '  File "/opt/odoo/odoo/service/model.py", line 180, in retrying',
    "    result = func()",
    "psycopg2.errors.SerializationFailure: could not serialize access due "
    "to concurrent update",
]

#: A browser with developer tools open asking for a sourcemap Odoo never
#: generated, as it was logged in production (9-nov-2026).
_SOURCEMAP_HEADER = (
    "2026-11-09 06:12:41,120 37 ERROR prod "
    "odoo.addons.web.controllers.binary: .map should have been generated "
    "through debug assets, (version 22e58d5 most likely outdated)"
)
_BINARY_OTHER_HEADER = (
    "2026-11-09 06:13:00,000 37 ERROR prod "
    "odoo.addons.web.controllers.binary: Cannot read attachment 42"
)

_TEMPLATE = (
    pathlib.Path(__file__).resolve().parent.parent
    / "static" / "src" / "components" / "alert_history" / "alert_history.xml"
)


class TestErrorLogContext(TransactionCase):

    def setUp(self):
        super().setUp()
        # The probe writes alerts on a cursor of its own; test mode is
        # what lets that cursor see the records created here.
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        self.project = self.env["cloud.project"].create({"name": "Ctx Proj"})
        self.host = self.env["cloud.host"].create({
            "name": "ctx-host",
            "ip_address": "192.0.2.64",
            "user": "ubuntu",
            "wildcard_domain": "ctx.example.com",
        })
        self.instance = self.env["cloud.instance"].create({
            "name": "ctxinst",
            "project_id": self.project.id,
            "environment": "production",
            "host_id": self.host.id,
        })
        self.job_type = self.env["cloud.job.type"].search(
            [("code", "=", "instance_health")], limit=1,
        )

    def _executor(self):
        job = self.env["cloud.job"].create({
            "name": "Health",
            "host_id": self.host.id,
            "instance_id": self.instance.id,
            "job_type_id": self.job_type.id,
        })
        executor = InstanceHealthExecutor(job, self.host)
        executor._skipped = False
        return executor

    def _groups(self, raw):
        return self._executor()._dedupe_error_lines(raw)

    def test_traceback_is_filed_under_its_header(self):
        groups = self._groups("\n".join([_HEADER, *_TRACEBACK]))
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["count"], 1, "context is not an ERROR line")
        self.assertIn("ValueError: boom", "\n".join(groups[0]["context"]))

    def test_grep_separator_closes_the_block(self):
        """A ``--`` between blocks must not leak context across groups."""
        groups = self._groups("\n".join([
            _HEADER, *_TRACEBACK, "--", _SECOND_HEADER,
        ]))
        by_fp = {g["fingerprint"]: g for g in groups}
        self.assertEqual(len(by_fp), 2)
        empty = [g for g in groups if not g["context"]]
        self.assertEqual(len(empty), 1, "second group must start clean")

    def test_only_the_first_occurrence_carries_context(self):
        """Repeats share the stack — storing it again is dead weight."""
        groups = self._groups("\n".join([
            _HEADER, *_TRACEBACK, "--", _HEADER, *_TRACEBACK,
        ]))
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["count"], 2)
        self.assertEqual(groups[0]["context"].count("ValueError: boom"), 1)

    def test_the_exception_outlives_the_frames_above_it(self):
        """Trimming a long traceback must eat the middle, not the end.

        The alert that hid BUG-008 for a week stored twenty-five lines
        and stopped one frame short of ``AccessError: … remote_panel_url``.
        Everything it did keep — ``ir_cron``, ``ir_actions``,
        ``safe_eval`` — is identical in every cron failure there is.
        """
        groups = self._groups("\n".join([_HEADER, *_LONG_TRACEBACK]))
        context = groups[0]["context"]
        self.assertIn("AccessError", context[-1])
        self.assertIn("Traceback (most recent call last):", context[0])
        self.assertTrue(
            any("skipped" in line for line in context),
            "a trimmed traceback must say how many lines it dropped",
        )
        self.assertLessEqual(
            len(context), _ERROR_CONTEXT_TAIL + 10,
            "the compacted form must stay small enough to read",
        )

    def test_the_next_log_record_ends_the_traceback(self):
        """``grep -A`` counts lines, not frames.

        What follows a traceback is the next log record, and filing it
        under the ERROR spends the tail budget on werkzeug requests:
        alert 3115 kept the exception as line 1 of 14, one request away
        from losing it — the defect this module exists to prevent, back
        by another door.
        """
        groups = self._groups("\n".join([
            _HEADER, *_LONG_TRACEBACK, *_AFTERMATH,
        ]))
        self.assertEqual(len(groups), 1)
        context = groups[0]["context"]
        self.assertIn("AccessError", context[-1])
        self.assertFalse(
            [line for line in context if "werkzeug" in line],
            "log records after the traceback are not its context",
        )

    def test_a_record_at_any_level_closes_the_group(self):
        """A WARNING closes the group like ``--`` does, whatever comes
        after it belongs to that record, and a later ERROR still opens
        a group of its own with a clean context."""
        groups = self._groups("\n".join([
            _HEADER, *_TRACEBACK,
            _WARNING_LINE,
            "  continuation of the warning, no level field",
            _SECOND_HEADER,
            "Traceback (most recent call last):",
            "KeyError: 'x'",
        ]))
        self.assertEqual(len(groups), 2)
        first = next(
            g for g in groups if "ValueError: boom" in "\n".join(g["context"])
        )
        self.assertNotIn("continuation", "\n".join(first["context"]))
        second = next(
            g for g in groups if "KeyError" in "\n".join(g["context"])
        )
        self.assertEqual(second["count"], 1)
        self.assertEqual(second["context"][-1], "KeyError: 'x'")

    def test_runaway_context_is_capped(self):
        """A log loop must not inflate the serialized payload."""
        noise = ["x" * 500] * 40
        groups = self._groups("\n".join([_HEADER, *noise]))
        stored = sum(len(line) for line in groups[0]["context"])
        self.assertLessEqual(stored, _ERROR_CONTEXT_CHARS)

    def test_a_record_known_not_to_be_an_incident_frees_its_place(self):
        """A layer above leaves a record out before records are grouped,
        ranked and capped: the record does not count, and an incident
        further down the ranking takes the place it would have held."""
        expected = (
            "2026-08-16 17:52:00,000 7 ERROR prod expected.logger: known"
        )
        raw = "\n".join(
            [expected] * 50
            + [
                f"2026-08-16 17:53:{i:02d},000 7 ERROR prod logger{97 + i:c}: "
                f"incident {97 + i:c}"
                for i in range(_ERROR_GROUPS_MAX)
            ]
        )
        executor = self._executor()
        with patch.object(
            InstanceHealthExecutor, "_error_block_is_expected", autospec=True,
            side_effect=lambda _self, header, context: "expected.logger" in header,
        ):
            groups = executor._dedupe_error_lines(raw)
        fingerprints = [g["fingerprint"] for g in groups]
        self.assertEqual(len(groups), _ERROR_GROUPS_MAX)
        self.assertFalse([f for f in fingerprints if "expected.logger" in f])

    def test_core_expects_every_record(self):
        """An ordinary record is an incident: core knows only of Odoo's
        own races."""
        self.assertFalse(
            self._executor()._error_block_is_expected(_HEADER, _TRACEBACK),
        )

    def test_the_website_visitor_race_is_not_an_incident(self):
        """Two requests of one new visitor at once (bots, mostly) race on
        its ``website_visitor`` row (alert 3195, four nights in thirty).
        It has no rule of its own any more: it is a conflict Odoo retries,
        like any other."""
        alert = self._alert_after_cycle(
            "\n".join([_VISITOR_RACE_HEADER, _SERIALIZATION_FAILURE]),
        )
        self.assertFalse(alert)

    def test_a_query_odoo_retries_is_not_an_incident_on_any_table(self):
        """``sql_db`` logs the query that lost a conflict before Odoo
        runs the request again, and the next try usually goes through
        (19-dec-2026: the first steps of a panel, the registry's lock
        while modules install). Each of PostgreSQL's three conflicts,
        on whichever table, is left out."""
        for raw in (
            [_ORDER_RACE_HEADER, _SERIALIZATION_FAILURE],
            [_FIRST_STEP_RACE_HEADER, _SERIALIZATION_FAILURE],
            [_DEADLOCK_HEADER, *_DEADLOCK],
            [_LOCK_TIMEOUT_HEADER, _LOCK_TIMEOUT],
        ):
            with self.subTest(header=raw[0]):
                self.assertEqual(self._groups("\n".join(raw)), [])

    def test_the_visitor_insert_failing_otherwise_is_kept(self):
        """The header alone is not enough: the visitor's insert failing
        for another reason is no known race."""
        groups = self._groups("\n".join([
            _VISITOR_RACE_HEADER,
            "ERROR: value too long for type character varying(32)",
        ]))
        self.assertEqual(len(groups), 1)

    def test_a_transaction_left_aborted_still_alerts(self):
        """Code that swallowed a conflict and carried on fails on its next
        query: that is a defect, not a conflict Odoo retries."""
        alert = self._alert_after_cycle(
            "\n".join([_ORDER_RACE_HEADER, _ABORTED_TRANSACTION]),
        )
        self.assertEqual(len(alert), 1)

    def test_the_bus_waiting_for_a_lock_is_not_an_incident(self):
        """The bus catches the database's error and fetches again."""
        self.assertFalse(
            self._alert_after_cycle("\n".join([_BUS_HEADER, *_BUS_LOCK_TIMEOUT])),
        )

    def test_the_bus_failing_for_another_reason_still_alerts(self):
        """Only a conflict is passed over: a database the bus cannot reach
        is an incident."""
        alert = self._alert_after_cycle(
            "\n".join([_BUS_HEADER, *_BUS_REFUSED]),
        )
        self.assertEqual(len(alert), 1)
        self.assertIn("Connection refused", "\n".join(alert.payload[0]["context"]))

    def test_a_request_out_of_tries_still_alerts(self):
        """When Odoo runs out of tries the request fails under a header of
        its own, which stays an incident even though its traceback ends on
        the conflict."""
        alert = self._alert_after_cycle(
            "\n".join([_HEADER, *_REQUEST_SERIALIZATION]),
        )
        self.assertEqual(len(alert), 1)

    def _conflicts(self, count, start=0):
        """*count* conflicts Odoo retried, logged in the last minutes.

        :param int count: how many records
        :param int start: seconds before now of the first one, so two
            calls can log different records
        :return: the raw log the probe would read
        :rtype: str
        """
        now = fields.Datetime.now()
        lines = []
        for n in range(count):
            stamp = (now - timedelta(seconds=start + n + 1)).strftime(
                "%Y-%m-%d %H:%M:%S",
            )
            header = _FIRST_STEP_RACE_HEADER.replace(
                "2026-12-19 09:41:07", stamp,
            )
            lines += [header, _SERIALIZATION_FAILURE]
        return "\n".join(lines)

    def _conflicts_alert(self):
        """The instance's active ``instance_concurrency_conflicts`` alert."""
        return self.env["cloud.alert"].search([
            ("instance_id", "=", self.instance.id),
            ("code", "=", "instance_concurrency_conflicts"),
            ("state", "=", "active"),
        ])

    def test_too_many_conflicts_in_a_day_raise_a_warning(self):
        """A conflict now and then is Odoo doing its job; more than the
        threshold in a day says two writers keep meeting, and which."""
        threshold = instance_health_executor._CONCURRENCY_WARN_PER_DAY
        self._alert_after_cycle(self._conflicts(threshold + 1))
        alert = self._conflicts_alert()
        self.assertEqual(len(alert), 1)
        self.assertEqual(alert.level, "warning")
        self.assertIn(str(threshold + 1), alert.message)
        self.assertIn("cloud_first_step", alert.message)

    def test_conflicts_up_to_the_threshold_raise_nothing(self):
        threshold = instance_health_executor._CONCURRENCY_WARN_PER_DAY
        self._alert_after_cycle(self._conflicts(threshold))
        self.assertFalse(self._conflicts_alert())

    def test_the_day_adds_up_across_cycles(self):
        threshold = instance_health_executor._CONCURRENCY_WARN_PER_DAY
        self._alert_after_cycle(self._conflicts(threshold, start=threshold + 10))
        self.assertFalse(self._conflicts_alert())
        self._alert_after_cycle(self._conflicts(1))
        self.assertEqual(len(self._conflicts_alert()), 1)

    def test_a_record_read_by_two_windows_counts_once(self):
        """Each window reaches a few minutes back into the one before."""
        threshold = instance_health_executor._CONCURRENCY_WARN_PER_DAY
        raw = self._conflicts(threshold)
        self._alert_after_cycle(raw)
        self._alert_after_cycle(raw)
        self.assertFalse(self._conflicts_alert())

    def test_the_warning_closes_after_a_quiet_day(self):
        """As the error alert does: a day without raising it again."""
        alert = self.env["cloud.alert"].raise_alert(
            "instance_concurrency_conflicts", "21 conflicts",
            instance=self.instance,
        )
        alert.write({
            "last_raised_at": fields.Datetime.now() - timedelta(
                hours=instance_health_executor._ERROR_QUIET_HOURS + 1,
            ),
        })
        self.env.flush_all()
        self._alert_after_cycle("")
        alert.invalidate_recordset()
        self.assertEqual(alert.state, "dismissed")

    def test_a_sourcemap_request_is_not_an_incident(self):
        """A browser with developer tools open (or a crawler) asks for the
        ``.map`` of an asset Odoo only generates in debug mode: logged as
        ERROR, but nothing the instance or its owner did wrong."""
        self.assertFalse(self._alert_after_cycle(_SOURCEMAP_HEADER))

    def test_another_error_of_the_binary_controller_still_alerts(self):
        """Only the sourcemap message is known noise, not its logger."""
        alert = self._alert_after_cycle(
            "\n".join([_SOURCEMAP_HEADER, _BINARY_OTHER_HEADER]),
        )
        self.assertEqual(len(alert), 1)
        self.assertIn("Cannot read attachment", alert.payload[0]["samples"][0])

    def _alert_after_cycle(self, raw):
        """Run one health cycle whose log grep returns *raw*.

        :param str raw: the ERROR records and the lines under them
        :return: the instance's active ``instance_error_logs`` alert,
            empty when the cycle raised none
        :rtype: ``cloud.alert`` recordset
        """
        executor = self._executor()
        results = {
            "container_state": {"stdout": "\n".join(
                f"{svc}\trunning" for svc in self.instance.expected_services()
            )},
            "cpu_mem_snapshot": {"stdout": "0.0\t0.0"},
            "http_health": {"stdout": "exit:0"},
            "error_lines": {"stdout": raw},
        }
        executor.parse_results(results)
        asyncio.run(executor.on_success(results))
        return self.env["cloud.alert"].search([
            ("instance_id", "=", self.instance.id),
            ("code", "=", "instance_error_logs"),
            ("state", "=", "active"),
        ])

    def test_alert_payload_ships_the_context(self):
        executor = self._executor()
        results = {
            "container_state": {"stdout": "\n".join(
                f"{svc}\trunning" for svc in self.instance.expected_services()
            )},
            "cpu_mem_snapshot": {"stdout": "0.0\t0.0"},
            "http_health": {"stdout": "exit:0"},
            "error_lines": {"stdout": "\n".join([_HEADER, *_TRACEBACK])},
        }
        executor.parse_results(results)
        asyncio.run(executor.on_success(results))
        alert = self.env["cloud.alert"].search([
            ("instance_id", "=", self.instance.id),
            ("code", "=", "instance_error_logs"),
            ("state", "=", "active"),
        ])
        self.assertEqual(len(alert), 1)
        self.assertIn(
            "ValueError: boom", "\n".join(alert.payload[0]["context"]),
        )


class TestErrorContextIsVisible(BaseCase):
    """A traceback nobody can see is a traceback nobody reads."""

    def test_the_panel_renders_the_stored_context(self):
        """The alert card must show ``context``, not only ``samples``.

        The probe has shipped the traceback in the payload since core
        1.0.75, and the panel has never rendered it: the only way to
        read one was a psql query against production.
        """
        markup = _TEMPLATE.read_text()
        self.assertIn(
            "grp.context", markup,
            "the alert history template ignores the stored traceback",
        )

