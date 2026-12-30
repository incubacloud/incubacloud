"""Every alert is stored in the panel's language, whoever raises it (D-255).

A scheduled action and the platform's bot have no language, and a job runs
in its creator's: the alerts they raised were in English, or in the language
of whoever had started the job. ``cloud.alert.raise_alert`` writes the text
now, in the language of the first person who administers the panel. What
tells an alert from another, and what is read from a failure, does not
depend on that text.
"""
from unittest.mock import patch

from odoo import SUPERUSER_ID
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user

from ._alert_texts import alerts_written_on_the_spot, lazy_texts_without_spanish
from .test_job_queue import _QueueCase

#: A text of core's with a translation: what an unassigned managed backup
#: destination says, and how it begins in each language.
_UNUSED_EN = "Managed backup destination 'Ours' is not assigned"
_UNUSED_ES = "El destino de copias gestionado «Ours» no está asignado"
_PREFLIGHT = "Pre-flight: 2 pip dependency conflict(s)"


class _PanelCase(_QueueCase):
    """A panel of one person, its owner, who reads Spanish.

    Whoever administers the base the tests run on no longer does: a module
    that extends the panel may keep the built-in administrator for itself,
    and then it is nobody of the panel (``_panel_people``).
    """

    def setUp(self):
        super().setUp()
        self.env["res.lang"]._activate_lang("es_ES")
        self.Alert = self.env["cloud.alert"].sudo()
        self.bot = self.env["res.users"]._get_cron_bot()
        managers = self.env.ref("incubacloud.group_cloud_manager")
        self.env["res.users"].sudo().search([
            ("all_group_ids", "in", managers.ids),
            ("id", "not in", self.bot.ids),
        ]).write({"group_ids": [(3, managers.id)]})
        self.people = self._manager("panel-owner", "es_ES")

    def _manager(self, login, lang):
        """A new administrator of the panel who reads *lang*."""
        return new_test_user(
            self.env, login=login, lang=lang,
            groups="base.group_user,incubacloud.group_cloud_manager",
        )

    def _speak(self, lang):
        """Give *lang* to every person who administers the panel."""
        self.people.lang = lang

    def _as_cron(self):
        """The environment of a scheduled action: the bot, with no language."""
        return self.env(user=self.bot.id or SUPERUSER_ID, context={})

    def _active(self, code, **domain):
        """The active alerts of *code*, with *domain*'s values."""
        return self.Alert.search([
            ("code", "=", code), ("state", "=", "active"),
            *((field, "=", value) for field, value in domain.items()),
        ])


@tagged("post_install", "-at_install")
class TestAlertsInThePanelsLanguage(_PanelCase):
    """A Spanish panel reads its alerts in Spanish."""

    def _unused_destination(self):
        """A managed backup destination no instance uses."""
        return self.env["cloud.backup.backend"].create({
            "name": "Ours", "backend_type": "s3",
            "managed_reservation_id": "res-language",
        })

    def _check_unused(self):
        """Run the scheduled action that alerts of it, and return its alert."""
        self._as_cron()["cloud.backup.backend"]._cron_check_managed_unused()
        return self._active("managed_backend_unused")

    def test_an_alert_raised_by_a_scheduled_action(self):
        self._unused_destination()
        self.assertIn(_UNUSED_ES, self._check_unused().message)

    def test_an_alert_raised_by_a_job_of_the_bot(self):
        job = self._job("rebuild_instance", state="failed")
        self._as_cron()["cloud.job"]._create_job_failed_alert(
            job, exc_message="docker: no space left on device",
        )
        message = self._active("job_failed", job_id=job.id).message
        self.assertIn("Falló la tarea «", message)
        self.assertIn("» en queue-inst", message)

    def test_an_alert_raised_by_the_job_of_a_person_who_reads_english(self):
        """One text for the whole panel, whoever started the job."""
        english = new_test_user(
            self.env, login="reads-english", lang="en_US",
            groups="base.group_user,incubacloud.group_cloud_consultant",
        )
        self._unused_destination()
        self.env(
            user=english.id, context={"lang": "en_US"}, su=True,
        )["cloud.backup.backend"]._cron_check_managed_unused()
        self.assertIn(
            _UNUSED_ES, self._active("managed_backend_unused").message,
        )

    def test_technical_text_stays_as_it_is(self):
        """Ours is translated; what a tool or a server said is not."""
        job = self._job("rebuild_instance", state="failed")
        self.Job._create_job_failed_alert(
            job, exc_message="docker: no space left on device",
        )
        self.assertIn(
            "docker: no space left on device",
            self._active("job_failed", job_id=job.id).message,
        )

    def test_a_text_already_written_is_kept(self):
        """A metric rule's own message, or a relayed one."""
        self.Alert.raise_alert("said_by_hand", "100% de CPU: %(raro)s")
        self.assertEqual(
            self._active("said_by_hand").message, "100% de CPU: %(raro)s",
        )

    # ── the language changes ──────────────────────────────────────────

    def test_an_open_alert_is_not_raised_twice_when_the_language_changes(self):
        """The same row, whose text follows the panel's language."""
        self._speak("en_US")
        self._unused_destination()
        first = self._check_unused()
        self.assertIn(_UNUSED_EN, first.message)
        self._speak("es_ES")
        self.assertIn(
            _UNUSED_EN, first.message, "changing the language rewrites nothing",
        )
        again = self._check_unused()
        self.assertEqual(again, first)
        self.assertIn(_UNUSED_ES, again.message)

    def test_an_alert_raised_in_one_language_closes_in_another(self):
        self._speak("en_US")
        destination = self._unused_destination()
        alert = self._check_unused()
        self._speak("es_ES")
        self.inst.backup_backend_id = destination
        self.assertFalse(self._check_unused())
        self.assertEqual(alert.state, "dismissed")

    def test_a_failure_repeated_after_the_change_is_counted_on_its_row(self):
        self._speak("en_US")
        first = self._job("rebuild_instance", state="failed")
        self.Job._create_job_failed_alert(first, exc_message="boom")
        alert = self._active("job_failed", instance_id=self.inst.id)
        self._speak("es_ES")
        second = self._job("rebuild_instance", state="failed")
        self.Job._create_job_failed_alert(second, exc_message="boom")
        self.assertEqual(
            self._active("job_failed", instance_id=self.inst.id), alert,
        )
        self.assertEqual((alert.occurrences, alert.job_id), (2, second))
        self.assertIn("(×2 desde el ", alert.message)

    # ── the pip pre-flight ────────────────────────────────────────────

    def _failed_pre_flight(self, message=_PREFLIGHT):
        """A rebuild refused by its pip pre-flight, its conflict long gone."""
        job = self._job("rebuild_instance", state="failed")
        self._as_cron()["cloud.job"]._create_job_failed_alert(
            job, exc_message=message,
        )
        return self._active("job_failed", instance_id=self.inst.id)

    def test_a_pre_flights_refusal_is_told_in_the_panels_language(self):
        alert = self._failed_pre_flight()
        self.assertIn(
            "Comprobación previa: 2 conflicto(s) de dependencias de pip",
            alert.message,
        )

    def test_an_answered_pre_flight_stops_holding_the_queue_in_spanish(self):
        """What the alert says is not read: its payload tells what failed."""
        alert = self._failed_pre_flight()
        self.assertIn(alert, self.Job._stale_conflict_holds())
        for scope, _alerts in self.Job._stale_hold_scopes():
            self.Job._close_stale_conflict_holds_on(scope)
        self.assertEqual(alert.state, "dismissed")

    def test_a_later_failure_of_another_kind_holds_the_queue(self):
        """The row is the same one: what it says of the pre-flight goes."""
        alert = self._failed_pre_flight()
        self.assertEqual(self._failed_pre_flight("boom"), alert)
        self.assertNotIn(alert, self.Job._stale_conflict_holds())

    def test_a_pre_flight_raised_by_an_earlier_version_is_still_found(self):
        """In English, with nothing in its payload."""
        alert = self._failed_pre_flight()
        alert.write({
            "payload": False,
            "message": f"Rebuild on queue-inst failed: {_PREFLIGHT}",
        })
        self.assertIn(alert, self.Job._stale_conflict_holds())


@tagged("post_install", "-at_install")
class TestThePanelsLanguage(_PanelCase):
    """Which language a panel's alerts are written in, with nobody in front."""

    def _keep(self, *users):
        """Make *users* the only people who administer the panel."""
        patcher = patch.object(
            type(self.env["cloud.alert"]), "_panel_people", autospec=True,
            return_value=self.env["res.users"].concat(*users),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_it_is_the_first_administrators(self):
        self.assertEqual(self.Alert._panel_people(), self.people)
        self._speak("en_US")
        later = self._manager("later-spanish", "es_ES")
        self.assertEqual(self.Alert._panel_people().ids, (self.people + later).ids)
        self.assertEqual(self.Alert._panel_lang(), "en_US")

    def test_the_bot_is_nobody(self):
        """It administers the panel, and has no language of its own."""
        self.assertNotIn(self.bot, self.Alert._panel_people())

    def test_who_does_not_administer_the_panel_does_not_count(self):
        consultant = self._consultant("spanish-consultant")
        self.assertNotIn(consultant, self.Alert._panel_people())

    def test_a_language_no_longer_active_is_skipped(self):
        """Odoo refuses it: the next person's is taken."""
        gone = self._manager("language-gone", "en_US")
        self.env.cr.execute(
            "UPDATE res_partner SET lang = 'fr_FR' WHERE id = %s",
            (gone.partner_id.id,),
        )
        gone.invalidate_recordset(["lang"])
        self._keep(gone, self._manager("language-kept", "es_ES"))
        self.assertEqual(self.Alert._panel_lang(), "es_ES")

    def test_an_archived_administrator_never_counts(self):
        """Whatever the context of whoever raises the alert.

        The platform's root user is archived and in the Administrator
        group, with the lowest id: a caller that looks at archived records
        too (a daily sweep) must still get the language of the first
        active administrator.
        """
        root = self.env.ref("base.user_root").sudo()
        self.env.ref("incubacloud.group_cloud_manager").sudo().write(
            {"user_ids": [(4, root.id)]},
        )
        root.with_context(active_test=False).lang = "en_US"
        self.assertFalse(root.active)
        self.assertLess(root.id, self.people.id)
        Alert = self.Alert.with_context(active_test=False)
        self.assertNotIn(root, Alert._panel_people())
        self.assertEqual(Alert._panel_lang(), "es_ES")

    def test_without_anybody_it_is_english(self):
        self._keep()
        self.assertEqual(self.Alert._panel_lang(), "en_US")


@tagged("post_install", "-at_install")
class TestAlertTexts(TransactionCase):
    """The texts themselves, read from the sources."""

    #: Installed with core or not, each of the addons of this repository
    #: that alerts.
    MODULES = ("incubacloud", "incubacloud_pitr")

    def test_no_alert_is_written_before_it_is_raised(self):
        for module in self.MODULES:
            with self.subTest(module=module):
                self.assertEqual(alerts_written_on_the_spot(module), [])

    def test_every_text_has_its_spanish(self):
        for module in self.MODULES:
            with self.subTest(module=module):
                self.assertEqual(lazy_texts_without_spanish(module), [])
