"""What an instance stores: the reading, its retention, its job and its routes.

The hidden job ``measure_storage`` reads an instance's database and
filestore through ``scripts/measure_storage.sh`` and stores a row of
``cloud.instance.storage``. Here the script's output is taken from its
documented shape (the bats of the script run the script itself), the
server is never reached, and the routes are driven over HTTP: who can
read and who can measure is the question there.
"""
import asyncio
import json
from datetime import datetime, timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import BaseCase, HttpCase, TransactionCase

from odoo.addons.queue_job.exception import RetryableJobError

from ..models import cloud_instance_storage, cloud_job
from ..models.abstract_executor import JobRefused
from ..models.cloud_instance_storage import (
    DAILY_DAYS,
    MAX_MODULES,
    WEEKLY_DAYS,
    parse_storage_reading,
)
from ..models.measure_storage_executor import MeasureStorageExecutor
from .test_job_queue import _QueueCase

_LABEL = "Measure storage"


def _reading(**changes):
    """What ``measure_storage.sh`` prints, as a dict, with *changes*."""
    data = {
        "db_bytes": 3_000_000_000,
        "filestore_bytes": 5_000_000_000,
        "filestore_timed_out": False,
        "tables": [
            {"name": "mail_message", "bytes": 900, "index_bytes": 300, "rows": 12},
            {"name": "ir_attachment", "bytes": 500, "index_bytes": 100, "rows": None},
        ],
        "modules": [
            {"name": "base", "state": "installed", "auto_install": False,
             "origin": "odoo", "depends": []},
            {"name": "web_responsive", "state": "installed", "auto_install": False,
             "origin": "web", "depends": ["web"]},
            {"name": "sale_stock", "state": "to upgrade", "auto_install": True,
             "origin": "odoo", "depends": ["sale", "stock"]},
            {"name": "gone", "state": "installed", "auto_install": False,
             "origin": "missing", "depends": []},
        ],
    }
    data.update(changes)
    return data


def _stdout(**changes):
    """The script's standard output for ``_reading(**changes)``."""
    return "a warning of the image\n" + json.dumps(_reading(**changes)) + "\n"


class TestParseTheReading(BaseCase):
    """What the script printed, checked before anything is stored."""

    def test_a_reading_is_read(self):
        reading = parse_storage_reading(_stdout())
        self.assertEqual(reading["db_bytes"], 3_000_000_000)
        self.assertEqual(
            (reading["filestore_bytes"], reading["filestore_status"]),
            (5_000_000_000, "measured"),
        )
        self.assertEqual(reading["tables"][1]["rows"], None)
        self.assertEqual(
            [m["origin"] for m in reading["modules"]],
            ["odoo", "web", "odoo", "missing"],
        )

    def test_a_filestore_out_of_time_is_said_so(self):
        reading = parse_storage_reading(
            _stdout(filestore_bytes=None, filestore_timed_out=True),
        )
        self.assertEqual(
            (reading["filestore_bytes"], reading["filestore_status"]),
            (0, "timed_out"),
        )
        reading = parse_storage_reading(_stdout(filestore_bytes=None))
        self.assertEqual(reading["filestore_status"], "unread")

    def test_no_reading_is_refused(self):
        for stdout in ("", "Error response from daemon", "{not json"):
            with self.subTest(stdout=stdout), self.assertRaises(ValueError):
                parse_storage_reading(stdout)

    def test_a_size_that_is_no_whole_number_of_bytes_is_refused(self):
        for value in (-1, 1.5, "12", True, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_storage_reading(_stdout(db_bytes=value))
        table = {"name": "t", "bytes": 1, "index_bytes": "1", "rows": 0}
        with self.assertRaises(ValueError):
            parse_storage_reading(_stdout(tables=[table]))

    def test_an_entry_whose_name_is_out_of_its_pattern_is_left_out(self):
        """They come from the customer's database: one odd name drops its
        own entry, counted, and the rest of the reading is kept."""
        bad_table = {"name": "<img src=x>", "bytes": 1, "index_bytes": 1, "rows": 0}
        tables = [_reading()["tables"][0], bad_table]
        reading = parse_storage_reading(_stdout(tables=tables))
        self.assertEqual([t["name"] for t in reading["tables"]], ["mail_message"])
        self.assertEqual(reading["dropped"], 1)
        module = _reading()["modules"][1]
        for change in ({"name": "web;rm"}, {"origin": "../etc"}):
            with self.subTest(change=change):
                reading = parse_storage_reading(
                    _stdout(modules=[module, {**module, **change}]),
                )
                self.assertEqual(reading["modules"], [module])
                self.assertEqual(reading["dropped"], 1)
        reading = parse_storage_reading(
            _stdout(modules=[{**module, "depends": ["web", "no way"]}]),
        )
        self.assertEqual(reading["modules"][0]["depends"], ["web"])
        self.assertEqual(reading["dropped"], 1)
        self.assertEqual(parse_storage_reading(_stdout())["dropped"], 0)

    def test_values_out_of_their_shape_are_refused(self):
        module = _reading()["modules"][0]
        for change in ({"state": "uninstalled"}, {"auto_install": "yes"}, {"depends": "web"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                parse_storage_reading(_stdout(modules=[{**module, **change}]))
        with self.assertRaises(ValueError):
            parse_storage_reading(_stdout(tables=["mail_message"]))

    def test_the_caps_hold(self):
        module = _reading()["modules"][0]
        with self.assertRaises(ValueError):
            parse_storage_reading(_stdout(modules=[module] * (MAX_MODULES + 1)))
        table = _reading()["tables"][0]
        with self.assertRaises(ValueError):
            parse_storage_reading(_stdout(tables=[table] * 11))
        with self.assertRaises(ValueError):
            parse_storage_reading("x" * (512 * 1024) + "\n" + json.dumps(_reading()))


class _StorageCase(TransactionCase):
    """A deployed, running instance and a way to store readings of it."""

    def setUp(self):
        super().setUp()
        self.host = self.env["cloud.host"].create({
            "name": "st-host", "ip_address": "10.0.14.1", "user": "root",
            "wildcard_domain": "st.example.com",
        })
        self.project = self.env["cloud.project"].create({"name": "st-proj"})
        self.inst = self.env["cloud.instance"].create({
            "name": "st-inst", "project_id": self.project.id,
            "environment": "production", "host_id": self.host.id,
            "state": "deployed", "running": True,
        })
        self.Storage = self.env["cloud.instance.storage"]
        self.now = fields.Datetime.now().replace(microsecond=0)

    def _store(self, days_ago, **changes):
        """Store a reading taken *days_ago* days before now."""
        return self.Storage._record_reading(
            self.inst,
            parse_storage_reading(_stdout(**changes)),
            measured_at=self.now - timedelta(days=days_ago),
        )

    def _rows(self):
        """The instance's readings, oldest first."""
        return self.Storage.search(
            [("instance_id", "=", self.inst.id)], order="measured_at asc",
        )


class TestRetention(_StorageCase):
    """Daily for 90 days, weekly to 730, the modules on the latest alone."""

    def test_the_modules_stay_on_the_latest_reading_alone(self):
        first = self._store(2)
        second = self._store(1)
        first.invalidate_recordset(["modules"])
        self.assertFalse(first.modules)
        self.assertEqual(len(second.modules), 4)
        self.assertEqual(len(first.tables), 2)

    def test_daily_readings_stay_for_90_days(self):
        for day in range(DAILY_DAYS, -1, -1):
            self._store(day)
        self.assertEqual(len(self._rows()), DAILY_DAYS + 1)

    def test_older_ones_keep_the_first_of_each_iso_week(self):
        # A Monday more than 90 days back, then every day of its week.
        monday = (self.now - timedelta(days=DAILY_DAYS + 30)).date()
        monday -= timedelta(days=monday.weekday())
        for offset in range(7):
            moment = datetime.combine(monday + timedelta(days=offset), datetime.min.time())
            self.Storage._record_reading(
                self.inst, parse_storage_reading(_stdout()), measured_at=moment,
            )
        self._store(0)
        kept = self._rows()
        self.assertEqual(len(kept), 2)
        self.assertEqual(kept[0].measured_at.date(), monday)

    def test_nothing_older_than_730_days_stays(self):
        self._store(WEEKLY_DAYS + 7)
        self._store(WEEKLY_DAYS - 7)
        self._store(0)
        self.assertEqual(len(self._rows()), 2)

    def test_the_trim_touches_its_own_instance_alone(self):
        other = self.env["cloud.instance"].create({
            "name": "st-other", "project_id": self.project.id,
            "environment": "staging", "host_id": self.host.id,
        })
        self.Storage._record_reading(
            other, parse_storage_reading(_stdout()),
            measured_at=self.now - timedelta(days=WEEKLY_DAYS + 1),
        )
        self._store(0)
        self.assertEqual(
            self.Storage.search_count([("instance_id", "=", other.id)]), 1,
        )

    def test_a_deleted_instance_takes_its_readings(self):
        self.assertEqual(self.Storage._fields["instance_id"].ondelete, "cascade")


class TestTheStorageAnswer(_StorageCase):
    """What ``/cloud/get_instance_storage`` answers, from the model."""

    def test_no_reading_yet(self):
        answer = self.inst._storage_answer()
        self.assertEqual(answer["latest"], None)
        self.assertEqual(answer["series"], [])
        self.assertEqual((answer["stale"], answer["measuring"]), (False, None))
        self.assertIsNone(answer["measure_blocked"])

    def test_the_latest_with_its_change_in_30_days(self):
        self._store(40, db_bytes=1000, filestore_bytes=10)
        self._store(31, db_bytes=2000, filestore_bytes=20, tables=[
            {"name": "mail_message", "bytes": 600, "index_bytes": 1, "rows": 1},
        ])
        self._store(0, db_bytes=2500, filestore_bytes=None, filestore_timed_out=True)
        latest = self.inst._storage_answer()["latest"]
        self.assertEqual(latest["db_bytes"], 2500)
        self.assertEqual(latest["db_delta_30d"], 500)
        self.assertEqual(latest["filestore_bytes"], None)
        self.assertTrue(latest["filestore_timed_out"])
        self.assertEqual(latest["filestore_delta_30d"], None)
        self.assertEqual(latest["missing_modules"], ["gone"])
        self.assertNotIn("tables", latest)
        self.assertNotIn("modules", latest)
        details = self.inst._storage_answer(details=True)["latest"]
        self.assertEqual(
            [(t["name"], t["delta_30d"]) for t in details["tables"]],
            [("mail_message", 300), ("ir_attachment", None)],
        )
        self.assertEqual(details["modules"][1]["origin"], "web")

    def test_a_reading_younger_than_30_days_has_no_change(self):
        self._store(10)
        self._store(0)
        latest = self.inst._storage_answer()["latest"]
        self.assertEqual((latest["db_delta_30d"], latest["filestore_delta_30d"]), (None, None))

    def test_the_series_of_its_window(self):
        self._store(200, db_bytes=1)
        self._store(50, db_bytes=2, filestore_bytes=None)
        self._store(0, db_bytes=3)
        answer = self.inst._storage_answer()
        self.assertEqual([p["db_bytes"] for p in answer["series"]], [2, 3])
        self.assertEqual(answer["series"][0]["filestore_bytes"], None)
        self.assertEqual(answer["window"], "90d")
        answer = self.inst._storage_answer("2y")
        self.assertEqual([p["db_bytes"] for p in answer["series"]], [1, 2, 3])

    def test_another_window_is_refused(self):
        with self.assertRaises(UserError):
            self.inst._storage_answer("10y")

    def test_modules_forgotten_after_a_restore_are_no_list(self):
        self._store(0)
        self.Storage._forget_modules(self.inst)
        answer = self.inst._storage_answer(details=True)["latest"]
        self.assertEqual((answer["modules"], answer["missing_modules"]), (None, None))

    def test_a_running_instance_without_a_reading_for_3_days_is_stale(self):
        self._store(4)
        self.assertTrue(self.inst._storage_answer()["stale"])
        self.inst.running = False
        answer = self.inst._storage_answer()
        self.assertFalse(answer["stale"])
        self.assertEqual(answer["measure_blocked"], "stopped")

    def test_an_instance_not_deployed_cannot_be_measured(self):
        self.inst._transition("deleting")
        self.inst._transition("draft")
        self.assertEqual(self.inst._storage_answer()["measure_blocked"], "not_deployed")


@tagged("post_install", "-at_install")
class TestTheReadingsAreQueued(_QueueCase):
    """The cron, Measure now and a replaced database queue one reading."""

    def setUp(self):
        super().setUp()
        self.inst.running = True

    def _readings(self, inst=None):
        """The instance's measure_storage jobs."""
        return self.Job.search([
            ("instance_id", "=", (inst or self.inst).id),
            ("job_type_id.code", "=", "measure_storage"),
        ])

    def test_the_type_is_hidden_and_low(self):
        self.assertIn("measure_storage", self.Job._get_hidden_job_types())
        self.assertEqual(self._type("measure_storage").priority_tier, "low")
        self.assertEqual(self._type("measure_storage").apply_to, "instance")
        self.assertEqual(
            self.Job._get_job_type_min_group()["measure_storage"],
            "group_cloud_consultant",
        )

    def test_the_cron_queues_deployed_running_instances(self):
        stopped = self._instance("queue-stopped")
        draft = self._instance("queue-draft", state="draft")
        draft.running = True
        self.env["cloud.instance"].cron_measure_storage()
        self.assertEqual(len(self._readings()), 1)
        self.assertFalse(self._readings(stopped))
        self.assertFalse(self._readings(draft))

    def test_the_cron_s_readings_come_after_the_probes_of_their_channel(self):
        """The cron queues one for every instance at once: they go to the
        back of ``root.bg``, behind ``instance_health`` and ``host_metrics``.
        Measure now keeps the type's own place."""
        self.env["cloud.instance"].cron_measure_storage()
        cron_priority = cloud_instance_storage.CRON_QUEUE_PRIORITY
        queued = self._readings().queue_job_id
        self.assertEqual(
            (queued.channel, queued.priority), ("root.bg", cron_priority),
        )
        probe = self._enqueue("instance_health").queue_job_id
        self.assertEqual(probe.channel, "root.bg")
        self.assertGreater(cron_priority, probe.priority)
        self._readings().state = "done"
        now = self.Job.browse(self.inst._measure_storage_now()).queue_job_id
        self.assertEqual((now.channel, now.priority), ("root.bg", probe.priority))

    def test_a_priority_asked_in_the_context_can_only_lower_a_job(self):
        Job = self.Job.with_context(**{cloud_job.QUEUE_PRIORITY_CONTEXT: 1})
        job = Job.browse(Job.enqueue(self.host.id, self.inst.id, "measure_storage"))
        self.assertEqual(job.queue_job_id.priority, 10)

    def test_the_cron_respects_the_periodic_maintenance_domain(self):
        Instance = type(self.env["cloud.instance"])
        with patch.object(
            Instance, "_periodic_maintenance_domain", autospec=True,
            return_value=[("id", "!=", self.inst.id)],
        ):
            self.env["cloud.instance"].cron_measure_storage()
        self.assertFalse(self._readings())

    def test_a_reading_still_waiting_keeps_the_cron_from_queuing_another(self):
        self._job("measure_storage", state="pending")
        self.env["cloud.instance"].cron_measure_storage()
        self.assertEqual(len(self._readings()), 1)
        self._readings().state = "done"
        self.env["cloud.instance"].cron_measure_storage()
        self.assertEqual(len(self._readings()), 2)

    def test_measure_now_answers_the_reading_not_ended(self):
        first = self.inst._measure_storage_now()
        self.assertEqual(self.inst._measure_storage_now(), first)
        self.assertEqual(len(self._readings()), 1)

    def test_measure_now_refuses_a_stopped_instance(self):
        self.inst.running = False
        with self.assertRaisesRegex(UserError, "Start the instance to measure it"):
            self.inst._measure_storage_now()
        self.assertFalse(self._readings())

    def test_the_answer_says_a_reading_waits_for_the_instance(self):
        job = self.inst._measure_storage_now()
        self.assertEqual(
            self.inst._storage_answer()["measuring"], {"job_id": job, "waiting": False},
        )
        self._job("rebuild_instance")
        self.assertTrue(self.inst._storage_answer()["measuring"]["waiting"])

    def test_a_replaced_database_forgets_its_modules_and_is_measured(self):
        Storage = self.env["cloud.instance.storage"]
        for kind in ("restore", "backup_restore", "move", "pitr"):
            with self.subTest(kind=kind):
                row = Storage._record_reading(self.inst, parse_storage_reading(_stdout()))
                self._readings().state = "done"
                self.inst._after_restore_hook(kind)
                row.invalidate_recordset(["modules"])
                self.assertFalse(row.modules)
                waiting = self._readings().filtered(
                    lambda j: j.state in self.Job._active_states,
                )
                self.assertEqual(len(waiting), 1)

    def test_a_stopped_instance_is_not_woken_after_a_restore(self):
        self.inst.running = False
        self.inst._after_restore_hook("backup_restore")
        self.assertFalse(self._readings())

    def test_a_restore_in_the_middle_of_a_move_waits_for_its_cutover(self):
        self.inst.move_origin_host_id = self.host
        self.inst._after_restore_hook("restore")
        self.assertFalse(self._readings())

    def test_a_restore_with_a_reading_waiting_queues_no_second(self):
        self._job("measure_storage", state="pending")
        self.inst._after_restore_hook("restore")
        self.assertEqual(len(self._readings()), 1)

    def test_a_restore_notes_when_it_forgot_the_modules(self):
        before = fields.Datetime.now()
        self.inst._after_restore_hook("restore")
        self.assertGreaterEqual(self.inst.storage_forgotten_at, before.replace(microsecond=0))


@tagged("post_install", "-at_install")
class TestTheMeasureStorageExecutor(_QueueCase):
    """The job: hidden, waits for the instance, quiet when it fails."""

    def setUp(self):
        super().setUp()
        self.inst.write({
            "running": True, "postgres_dbname": "prod", "postgres_username": "odoo",
        })

    def _executor(self, job=None):
        """The executor of a reading of the instance."""
        job = job or self._enqueue("measure_storage")
        return MeasureStorageExecutor(job_record=job, host_record=job.host_id)

    def _finish(self, executor, stdout=None, errors=None):
        """Run the outcome hook over *stdout*, or the failure over *errors*."""
        results = {_LABEL: {"stdout": stdout or "", "exit_status": 0 if errors is None else 1}}
        if errors is None:
            asyncio.run(executor.on_success(results))
        else:
            asyncio.run(executor.on_failure(results, errors))

    def _log(self, job):
        """The lines the job's log holds."""
        self.env.flush_all()
        return self.env["cloud.job.log.chunk"].search(
            [("job_id", "=", job.id)], order="id",
        ).mapped("content")

    def test_it_waits_while_a_visible_job_runs(self):
        self._job("rebuild_instance")
        with self.assertRaises(RetryableJobError):
            self._executor().pre_run_checks()

    def test_a_stopped_instance_is_still_read_and_one_not_deployed_is_refused(self):
        executor = self._executor()
        self.inst.running = False
        executor.pre_run_checks()
        self.inst._transition("deleting")
        self.inst._transition("draft")
        with self.assertRaises(JobRefused):
            executor.pre_run_checks()

    def test_the_password_goes_in_a_file(self):
        executor = self._executor()
        with patch.object(
            MeasureStorageExecutor, "_queue_private_file", autospec=True,
            return_value="/tmp/job/db_password",
        ) as private, patch.object(
            MeasureStorageExecutor, "run_script", autospec=True,
            return_value="bash measure_storage.sh",
        ) as script:
            commands = executor.get_commands()
        self.assertEqual(commands, [(_LABEL, "bash measure_storage.sh")])
        self.assertEqual(private.call_args.args[1], "db_password")
        _self, name, args = script.call_args.args
        self.assertEqual(name, "measure_storage.sh")
        self.assertEqual(args[1:], [
            self.inst.doodba_project_name, "prod", "odoo", "/tmp/job/db_password",
        ])

    def test_a_reading_is_stored_and_its_log_keeps_the_verdict(self):
        job = self._enqueue("measure_storage")
        executor = self._executor(job)
        stdout = _stdout()
        executor._log_settled = False
        for line in stdout.splitlines():
            asyncio.run(executor.on_stdout(line))
        self._finish(executor, stdout)
        self.assertEqual(executor._flush_logs(), 0)
        executor._log_settled = True
        executor._flush_logs()
        row = self.env["cloud.instance.storage"].search([("instance_id", "=", self.inst.id)])
        self.assertEqual(row.db_bytes, 3_000_000_000)
        log = self._log(job)
        self.assertEqual(len(log), 1)
        self.assertIn("Measured: database 3000000000 bytes", log[0])
        self.assertNotIn("web_responsive", "".join(log))

    def test_an_entry_left_out_is_said_in_the_verdict(self):
        job = self._enqueue("measure_storage")
        executor = self._executor(job)
        bad = {"name": "<img src=x>", "bytes": 1, "index_bytes": 1, "rows": 0}
        self._finish(executor, _stdout(tables=[bad]))
        executor._flush_logs()
        self.assertTrue(self.env["cloud.instance.storage"].search([("instance_id", "=", self.inst.id)]))
        log = "".join(self._log(job))
        self.assertIn("1 entry left out: its name is not a table or module name.", log)
        self.assertNotIn("<img", log)

    def test_a_reading_begun_before_the_database_was_replaced_is_dropped(self):
        """A restore ended while it read: what it read is the old
        database's, and the restore has just forgotten its modules."""
        job = self._enqueue("measure_storage")
        executor = self._executor(job)
        executor._read_since = fields.Datetime.now() - timedelta(minutes=2)
        self.inst.storage_forgotten_at = fields.Datetime.now() - timedelta(minutes=1)
        self._finish(executor, _stdout())
        executor._flush_logs()
        Storage = self.env["cloud.instance.storage"]
        self.assertFalse(Storage.search([("instance_id", "=", self.inst.id)]))
        self.assertIn("database was replaced while it was read", "".join(self._log(job)))
        later = self._executor()
        later._read_since = fields.Datetime.now()
        self._finish(later, _stdout())
        self.assertTrue(Storage.search([("instance_id", "=", self.inst.id)]))

    def _readings_queued(self):
        """The readings of the instance that have not ended."""
        return self.env["cloud.job"].sudo().search([
            ("instance_id", "=", self.inst.id),
            ("job_type_id.code", "=", "measure_storage"),
            ("state", "in", self.env["cloud.job"]._active_states),
        ])

    def test_a_dropped_reading_queues_another(self):
        """Without it the modules would stay unlisted until the next cron."""
        job = self._enqueue("measure_storage")
        executor = self._executor(job)
        executor._read_since = fields.Datetime.now() - timedelta(minutes=2)
        self.inst.storage_forgotten_at = fields.Datetime.now() - timedelta(minutes=1)
        before = self._readings_queued() - job
        self._finish(executor, _stdout())
        self.assertEqual(len(self._readings_queued() - job - before), 1)

    def test_a_dropped_reading_of_a_stopped_instance_queues_none(self):
        self.inst.write({"running": False})
        job = self._enqueue("measure_storage")
        executor = self._executor(job)
        executor._read_since = fields.Datetime.now() - timedelta(minutes=2)
        self.inst.storage_forgotten_at = fields.Datetime.now() - timedelta(minutes=1)
        before = self._readings_queued() - job
        self._finish(executor, _stdout())
        self.assertEqual(self._readings_queued() - job, before)

    def test_a_reading_stored_queues_no_other(self):
        job = self._enqueue("measure_storage")
        executor = self._executor(job)
        executor._read_since = fields.Datetime.now()
        before = self._readings_queued() - job
        self._finish(executor, _stdout())
        self.assertEqual(self._readings_queued() - job, before)

    def test_a_refused_reading_stores_nothing_and_keeps_the_log(self):
        job = self._enqueue("measure_storage")
        executor = self._executor(job)
        self._finish(executor, _stdout(db_bytes=-5))
        executor._flush_logs()
        self.assertFalse(self.env["cloud.instance.storage"].search([("instance_id", "=", self.inst.id)]))
        self.assertIn("The reading was refused", "".join(self._log(job)))

    def test_a_failed_reading_stores_nothing_and_raises_no_alert(self):
        job = self._enqueue("measure_storage")
        executor = self._executor(job)
        self._finish(executor, errors=["the odoo container of x is not running"])
        executor._flush_logs()
        self.assertFalse(self.env["cloud.instance.storage"].search([("instance_id", "=", self.inst.id)]))
        self.assertIn("No reading taken", "".join(self._log(job)))
        self.assertIsNone(self.Job._create_job_failed_alert(job, "down"))


@tagged("post_install", "-at_install")
class TestStorageRoutes(HttpCase):
    """Who reads the Storage card and who measures, over HTTP."""

    def setUp(self):
        super().setUp()
        self.host = self.env["cloud.host"].create({
            "name": "st-route-host", "ip_address": "203.0.113.71", "user": "root",
            "wildcard_domain": "st-route.example.com",
        })
        self.project = self.env["cloud.project"].create({"name": "st-route"})
        self.inst = self.env["cloud.instance"].create({
            "name": "st-route-inst", "project_id": self.project.id,
            "environment": "staging", "host_id": self.host.id,
            "state": "deployed", "running": True,
        })
        self.users = {}
        for login, group in (
            ("st-user", "incubacloud.group_cloud_user"),
            ("st-consultant", "incubacloud.group_cloud_consultant"),
            ("st-outsider", "incubacloud.group_cloud_consultant"),
        ):
            self.users[login] = self.env["res.users"].create({
                "name": login, "login": login, "password": login,
                "group_ids": [(6, 0, [
                    self.env.ref("base.group_user").id, self.env.ref(group).id,
                ])],
            })
        self.project.member_ids = [
            (4, self.users["st-user"].id), (4, self.users["st-consultant"].id),
        ]
        self.env["cloud.instance.storage"]._record_reading(
            self.inst, parse_storage_reading(_stdout()),
        )

    def _call(self, route, **params):
        """POST *route* on the current session and return the JSON body."""
        payload = {"jsonrpc": "2.0", "method": "call", "id": 1, "params": params}
        return self.url_open(
            route, data=json.dumps(payload),
            headers={"Content-Type": "application/json"},
        ).json()

    def test_a_member_reads_the_card(self):
        self.authenticate("st-user", "st-user")
        res = self._call("/cloud/get_instance_storage", instance_id=self.inst.id)["result"]
        self.assertTrue(res["ok"], res)
        self.assertFalse(res["can_measure"])
        self.assertEqual(res["latest"]["db_bytes"], 3_000_000_000)
        self.assertEqual(len(res["series"]), 1)
        self.assertIn("read_at", res)
        res = self._call(
            "/cloud/get_instance_storage", instance_id=self.inst.id,
            window="2y", details=True,
        )["result"]
        self.assertEqual(res["window"], "2y")
        self.assertEqual(len(res["latest"]["modules"]), 4)

    def test_an_unknown_window_is_an_error(self):
        self.authenticate("st-user", "st-user")
        res = self._call(
            "/cloud/get_instance_storage", instance_id=self.inst.id, window="5y",
        )["result"]
        self.assertFalse(res["ok"])

    def test_who_cannot_see_the_instance_reads_nothing(self):
        self.authenticate("st-outsider", "st-outsider")
        for route in ("/cloud/get_instance_storage", "/cloud/measure_instance_storage"):
            res = self._call(route, instance_id=self.inst.id)["result"]
            self.assertEqual(res, {"ok": False, "error": "Instance not found"}, route)
        self.assertFalse(self.env["cloud.job"].search([("instance_id", "=", self.inst.id)]))

    def test_below_consultant_nobody_measures(self):
        self.authenticate("st-user", "st-user")
        answer = self._call("/cloud/measure_instance_storage", instance_id=self.inst.id)
        self.assertEqual(answer["error"]["data"]["name"], "odoo.exceptions.AccessError")

    def test_a_consultant_measures_once_at_a_time(self):
        self.authenticate("st-consultant", "st-consultant")
        res = self._call("/cloud/get_instance_storage", instance_id=self.inst.id)["result"]
        self.assertTrue(res["can_measure"])
        first = self._call("/cloud/measure_instance_storage", instance_id=self.inst.id)["result"]
        self.assertTrue(first["ok"], first)
        again = self._call("/cloud/measure_instance_storage", instance_id=self.inst.id)["result"]
        self.assertEqual(again["job_id"], first["job_id"])
        res = self._call("/cloud/get_instance_storage", instance_id=self.inst.id)["result"]
        self.assertEqual(res["measuring"]["job_id"], first["job_id"])

    def test_a_stopped_instance_is_not_measured(self):
        self.inst.running = False
        self.authenticate("st-consultant", "st-consultant")
        res = self._call("/cloud/measure_instance_storage", instance_id=self.inst.id)["result"]
        self.assertEqual(res, {"ok": False, "error": "Start the instance to measure it."})
