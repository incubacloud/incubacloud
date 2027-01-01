"""A production whose module update stopped halfway says how it is, and the way out.

«Update changed modules» stores each module as it goes, so an update that
fails on the live database after the boot test passed leaves it partly
updated under the previous version. The job only said «'Update changed
modules' exited with status 1» (D-342, 1-jan-2027). It now says how the
instance is left and what to do, and offers to go back only to what the
instance has: a backup from before the update, here; any minute, with
continuous recovery (``incubacloud_pitr``'s tests).
"""
import asyncio
from unittest.mock import patch

from odoo.tests import tagged

from odoo.addons.incubacloud.models.abstract_executor import JobWorkerLost
from odoo.addons.incubacloud.models.rebuild_instance_executor import (
    RebuildInstanceExecutor,
)

from .test_alert_language import _PanelCase

_EXECUTOR = "odoo.addons.incubacloud.models.rebuild_instance_executor"
_UPDATE = "Update changed modules"
_RUNNING = f"Running: {_UPDATE}"
_BUSY = f"✗ '{_UPDATE}' failed (exit 75) — aborting remaining steps."
_FAILED = {_UPDATE: {"stdout": "", "exit_status": 1}}

_STATE = (
    "The module update stopped halfway: the database may be partly updated,"
    " and the instance keeps its previous version."
)
_SEE_LOG = "The job's log says what to do."
_AGAIN = "If a lock or an interruption stopped it, rebuild again."
_FIX = "If the code is at fault, push the fix and rebuild."
_BACK = (
    "To go back, revert the code, rebuild, and then restore the last backup"
    " from before %s UTC (convert it: the panel uses your local time): what"
    " was written after that backup is lost."
)
_CRONS = (
    "If the server went down during the update, the instance's scheduled"
    " actions stay paused until the next rebuild."
)


@tagged("post_install", "-at_install")
class TestAProductionLeftHalfUpdated(_PanelCase):
    """What the job, its alert and its log say."""

    def setUp(self):
        """A production with a backup destination, and its rebuild running."""
        super().setUp()
        backend = self.env["cloud.backup.backend"].create({
            "name": "half-s3", "backend_type": "s3", "s3_bucket": "bucket",
        })
        self.prod = self._instance("half-prod", environment="production")
        self.prod.backup_backend_id = backend
        self.job = self._rebuild()

    def _rebuild(self, state="started", began=None, inst=None, lines=(_RUNNING,)):
        """A rebuild of the production, in *state*.

        :param str began: when it logged *lines*, past its point of no
            return; None for one that did not get that far
        """
        job = self._job("rebuild_instance", state=state, inst=inst or self.prod)
        if began:
            self._log(job, began, lines)
            if state != "done":
                self.env["cloud.job.no.return"].create({
                    "job_id": job.id, "step": _UPDATE,
                })
        return job

    def _log(self, job, when, lines):
        """Write *lines* in *job*'s log as the executor did at *when*."""
        chunks = self.env["cloud.job.log.chunk"].create([
            {"job_id": job.id, "source": "system", "content": line}
            for line in lines
        ])
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE cloud_job_log_chunk SET create_date = %s WHERE id = ANY(%s)",
            (when, chunks.ids),
        )
        chunks.invalidate_recordset(["create_date"])

    def _backup(self, when):
        """Record a backup of the production taken at *when*."""
        self.env["cloud.instance.backup"].create({
            "instance_id": self.prod.id, "backup_type": "Full",
            "backup_time": when,
        })

    def _fail(self, job=None, results=None):
        """End *job* as its run does when its steps answered *results*.

        :return: ``(errors, lines)``: the job's errors and the lines its
            failure left in the log
        """
        job = job or self.job
        results = results or _FAILED
        executor = RebuildInstanceExecutor(job, self.host)
        errors = executor._outcome_errors(results, ["Restart instance"])
        asyncio.run(executor.on_failure(results, errors))
        return errors, [line for line, _source in executor._log_buffer]

    def _abort(self, job):
        """Close *job* as the reconciliation does, its worker lost."""
        executor = RebuildInstanceExecutor(job, self.host)
        asyncio.run(executor.on_abort(JobWorkerLost("lost")))
        return [line for line, _source in executor._log_buffer]

    # ── the log ───────────────────────────────────────────────────────

    def test_it_says_how_the_instance_is_and_what_to_do(self):
        """One line, the log's last: the card shows it whole. Without a
        backup from before, going back is not offered."""
        _errors, lines = self._fail(self._rebuild(began="2027-01-01 10:42:37"))
        self.assertEqual(lines[-1], f"✗ {_STATE} {_AGAIN} {_FIX}")

    def test_with_a_backup_from_before_it_says_how_to_go_back(self):
        self._backup("2027-01-01 02:10:00")
        _errors, lines = self._fail(self._rebuild(began="2027-01-01 10:42:37"))
        self.assertEqual(
            lines[-1],
            f"✗ {_STATE} {_AGAIN} {_FIX} {_BACK % '2027-01-01 10:41'}",
        )

    def test_a_backup_from_after_the_update_began_is_no_way_back(self):
        self._backup("2027-01-01 10:43:00")
        _errors, lines = self._fail(self._rebuild(began="2027-01-01 10:42:37"))
        self.assertNotIn("To go back", lines[-1])

    def test_an_instance_without_backups_now_is_not_sent_to_one(self):
        """Its old copies are listed, but nothing there can restore them."""
        self._backup("2027-01-01 02:10:00")
        self.prod.backup_backend_id = False
        self.assertFalse(self.prod._renders_backup_service())
        _errors, lines = self._fail(self._rebuild(began="2027-01-01 10:42:37"))
        self.assertNotIn("To go back", lines[-1])

    def test_the_moment_is_from_before_the_first_update_left_unapplied(self):
        """Repeated, it fails again: a minute before the second attempt the
        database was already half updated."""
        self._backup("2027-01-01 02:10:00")
        self._rebuild(state="failed", began="2027-01-01 10:42:37")
        _errors, lines = self._fail(self._rebuild(began="2027-01-01 12:00:30"))
        self.assertIn(_BACK % "2027-01-01 10:41", lines[-1])

    def test_a_rebuild_that_passed_settles_the_failures_before_it(self):
        self._backup("2027-01-01 02:10:00")
        self._rebuild(state="failed", began="2027-01-01 10:42:37")
        self._rebuild(state="done", began="2027-01-01 11:00:00")
        _errors, lines = self._fail(self._rebuild(began="2027-01-01 12:00:30"))
        self.assertIn(_BACK % "2027-01-01 11:59", lines[-1])

    def test_a_rebuild_that_failed_after_its_restart_left_nothing_behind(self):
        """Its new version was in service, over the database it updated."""
        self._backup("2027-01-01 02:10:00")
        self._rebuild(
            state="failed", began="2027-01-01 10:42:37",
            lines=(_RUNNING, "Running: Restart instance"),
        )
        _errors, lines = self._fail(self._rebuild(began="2027-01-01 12:00:30"))
        self.assertIn(_BACK % "2027-01-01 11:59", lines[-1])

    def test_an_attempt_the_crons_held_back_updated_nothing(self):
        """Exit 75: the attempt after it is the one that began."""
        self._backup("2027-01-01 02:10:00")
        job = self._rebuild(
            began="2027-01-01 10:42:37", lines=(_RUNNING, _BUSY),
        )
        self._log(job, "2027-01-01 10:55:10", [_RUNNING])
        _errors, lines = self._fail(job)
        self.assertIn(_BACK % "2027-01-01 10:54", lines[-1])

    def test_it_is_said_in_the_language_of_who_asked_for_the_rebuild(self):
        self._backup("2027-01-01 02:10:00")
        job = self._rebuild(began="2027-01-01 10:42:37")
        _errors, lines = self._fail(job.with_context(lang="es_ES"))
        self.assertEqual(
            lines[-1],
            "✗ La actualización de los módulos se detuvo a mitad: la base de"
            " datos puede haber quedado a medio actualizar, y la instancia"
            " sigue con la versión anterior. Si la paró un bloqueo o una"
            " interrupción, reconstruya otra vez. Si el fallo es del código,"
            " suba el arreglo y reconstruya. Para volver atrás, revierta el"
            " código, reconstruya y después restaure la última copia anterior"
            " a 2027-01-01 10:41 UTC (conviértala: el panel usa su hora"
            " local): se pierde lo escrito después de esa copia.",
        )

    def _no_way_back(self):
        """The way back of any instance cannot be worked out: a database error."""
        def fail(instance, _moment):
            """Break the transaction, as a failed query does."""
            instance.env.cr.execute("SELECT no_such_column FROM cloud_instance")
        return patch.object(
            type(self.prod), "_way_back_before", autospec=True, side_effect=fail,
        )

    def test_a_way_back_that_cannot_be_worked_out_closes_the_job_all_the_same(self):
        """The rest of the text is said, and the instance ends in error."""
        job = self._rebuild(began="2027-01-01 10:42:37")
        with self._no_way_back(), self.assertLogs(_EXECUTOR, "WARNING"):
            _errors, lines = self._fail(job)
        self.assertEqual(lines[-1], f"✗ {_STATE} {_AGAIN} {_FIX}")
        self.assertEqual(self.prod.status, "error")

    def test_a_staging_says_what_it_said(self):
        """Nothing there goes back to a minute, and its copy has its own word."""
        job = self._rebuild(began="2027-01-01 10:42:37", inst=self.inst)
        errors, lines = self._fail(job)
        self.assertEqual(errors, [f"'{_UPDATE}' exited with status 1"])
        self.assertEqual(lines[-1], f"✗ '{_UPDATE}' exited with status 1")

    def test_a_failure_of_another_step_says_what_it_said(self):
        errors, _lines = self._fail(results={
            _UPDATE: {"stdout": "", "exit_status": 0},
            "Restart instance": {"stdout": "", "exit_status": 1},
        })
        self.assertEqual(errors, ["'Restart instance' exited with status 1"])

    # ── a run cut off ─────────────────────────────────────────────────

    def test_a_run_lost_in_its_update_says_the_ways_out_too(self):
        """And that the scheduled actions may be paused: ``cron_guard.sh``
        gives them back on its way out, which a server that went down
        never reached; the next rebuild's does it first."""
        self._backup("2027-01-01 02:10:00")
        lines = self._abort(self._rebuild(began="2027-01-01 10:42:37"))
        self.assertIn(
            f"⚠ {_CRONS} {_AGAIN} {_FIX} {_BACK % '2027-01-01 10:41'}", lines,
        )
        self.assertIn("updated the modules of the instance's database", lines[0])
        self.assertEqual(lines[-1], "✗ JobWorkerLost: lost")

    def test_a_lost_run_is_closed_without_the_way_back_too(self):
        job = self._rebuild(began="2027-01-01 10:42:37")
        with self._no_way_back(), self.assertLogs(_EXECUTOR, "WARNING"):
            lines = self._abort(job)
        self.assertIn(f"⚠ {_CRONS} {_AGAIN} {_FIX}", lines)
        self.assertEqual(lines[-1], "✗ JobWorkerLost: lost")

    def test_a_run_lost_before_its_update_says_neither(self):
        job = self._rebuild()
        self._log(job, "2027-01-01 10:40:00", ["Running: Update with copier"])
        self.assertNotIn("scheduled actions", "\n".join(self._abort(job)))

    def test_a_staging_lost_in_its_update_says_what_it_said(self):
        job = self._rebuild(began="2027-01-01 10:42:37", inst=self.inst)
        text = "\n".join(self._abort(job))
        self.assertIn("updated the modules of the instance's database", text)
        self.assertNotIn(_AGAIN, text)

    # ── the alert, the toast, the assistant ───────────────────────────

    def _alert(self, errors, job=None):
        """The text of the alert the failure of *job* raises."""
        job = job or self.job
        self.Job._create_job_failed_alert(job, exc_message="; ".join(errors))
        return self._active("job_failed", job_id=job.id).message

    def test_the_alert_of_a_run_lost_in_its_update_points_to_the_log(self):
        """Its log says the ways out (``on_abort``); the error says nothing."""
        self._speak("en_US")
        job = self._rebuild(began="2027-01-01 10:42:37")
        self.assertTrue(
            self._alert(["It died."], job).endswith(f": It died. {_SEE_LOG}"),
        )
        self.assertTrue(
            self._alert(["It died"], job).split(" (×")[0].endswith(
                f": It died. {_SEE_LOG}",
            ),
        )

    def test_the_alert_points_to_no_log_that_says_nothing(self):
        """An update that answered (crons busy to the end), one followed by
        the restart, one of a staging, and a run that never reached it."""
        self._speak("en_US")
        for job in (
            self._rebuild(began="2027-01-01 10:42:37", lines=(_RUNNING, _BUSY)),
            self._rebuild(
                began="2027-01-01 10:42:37",
                lines=(_RUNNING, "Running: Restart instance"),
            ),
            self._rebuild(began="2027-01-01 10:42:37", inst=self.inst),
            self._rebuild(
                began="2027-01-01 10:42:37", lines=("Running: Update with copier",),
            ),
        ):
            with self.subTest(job=job.id):
                self.assertNotIn(_SEE_LOG, self._alert(["It died."], job))

    def test_the_alert_says_it_whole_and_points_to_the_log(self):
        self._speak("en_US")
        errors, _lines = self._fail()
        self.assertTrue(self._alert(errors).endswith(f": {_STATE} {_SEE_LOG}"))

    def test_the_alert_says_it_in_the_panels_language(self):
        errors, _lines = self._fail()
        self.assertTrue(self._alert(errors).endswith(
            ": La actualización de los módulos se detuvo a mitad: la base de"
            " datos puede haber quedado a medio actualizar, y la instancia"
            " sigue con la versión anterior. El registro de la tarea dice qué"
            " hacer."
        ))

    def test_the_alert_keeps_the_cause_the_server_gave(self):
        """A full disk was named there before, and still is."""
        self._speak("en_US")
        executor = RebuildInstanceExecutor(self.job, self.host)
        executor._step_causes = {_UPDATE: "the server's disk is full"}
        errors = executor._outcome_errors(_FAILED, ["Restart instance"])
        self.assertTrue(self._alert(errors).endswith(
            f"{_SEE_LOG} '{_UPDATE}' failed because the server's disk is full."
        ))

    def test_the_toast_and_the_assistant_read_it_uncut(self):
        errors, _lines = self._fail()
        self.assertEqual(
            self.Job._failure_excerpt("; ".join(errors)), f"{_STATE} {_SEE_LOG}",
        )
