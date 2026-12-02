"""The recovery agent's keys come through the one method, and an archive adopts.

``pitr.env`` and the purge of an archive switched off read their keys from
``cloud.backup.backend._secrets_for_server``: what a module refuses in
``_check_secrets_recipient`` refuses both. ``_pitr_adopt_destination`` takes the destination an
instance resolves to now as its archive's, so the rebuild that follows says
nothing (``pitr_prefix_changed``), and starts the window from nothing.
"""
import asyncio
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError

from odoo.addons.incubacloud_pitr.models import pitr_executors as ex
from odoo.addons.incubacloud_pitr.models._constants import ALERT_PREFIX_CHANGED

from .test_pitr import _PitrCase

PREFIX = "s3://bucket/backups/pp/pitr-inst-pitr"
OTHER = "s3://own-bucket/backups/pp/pitr-inst-pitr"


class TestTheAgentAsksTheOneMethod(_PitrCase):

    def setUp(self):
        super().setUp()
        self.inst.write({
            "pitr_enabled": True, "pitr_state": "ok", "pitr_cluster_id": "7698",
        })

    def _refused(self):
        """Have the recipient hook refuse every instance, as a module would.

        :return: the patcher, used as a context manager
        """
        return patch.object(
            type(self.backend), "_check_secrets_recipient", autospec=True,
            side_effect=UserError("refused by the hook"),
        )

    def test_pitr_env_is_refused(self):
        self.assertIn("AWS_SECRET_ACCESS_KEY=SK\n", self.inst._pitr_env())
        with self._refused(), self.assertRaisesRegex(UserError, "refused by the hook"):
            self.inst._pitr_env()

    def test_the_purge_of_an_archive_switched_off_is_refused(self):
        now = fields.Datetime.now()
        self.inst.write({
            "pitr_enabled": False, "pitr_state": "off",
            "pitr_off_at": now - timedelta(days=20),
            "pitr_purge_at": now - timedelta(days=1),
        })
        executor = self._executor(
            ex.PitrPurgeExecutor, "pitr_purge",
            payload={"before": fields.Datetime.to_string(now - timedelta(days=20))},
        )
        with self._refused(), self.assertRaisesRegex(UserError, "refused by the hook"):
            executor._env_content()


class TestAdoptingADestination(_PitrCase):

    def setUp(self):
        super().setUp()
        self.inst.write({
            "pitr_enabled": True, "pitr_state": "ok", "pitr_cluster_id": "7698",
            "pitr_oldest_base_at": fields.Datetime.now() - timedelta(days=10),
            "pitr_last_base_at": fields.Datetime.now() - timedelta(hours=3),
            "pitr_previous_clusters": [{"id": "7001", "until": "2026-10-01 00:00:00"}],
            "pitr_timelines": [{"job": 1, "cluster": "7698", "timeline": 2}],
        })
        self.own = self.env["cloud.backup.backend"].create({
            "name": "pitr-own", "backend_type": "s3", "s3_bucket": "own-bucket",
            "s3_path": "backups", "s3_endpoint_url": "https://r2.example.com",
            "s3_access_key_id": "AK3", "s3_secret_access_key": "SK3",
        })

    def _rebuilt(self):
        with patch.object(self.Job, "enqueue_chain", autospec=True, return_value=[1, 2]), \
                patch.object(self.Job, "enqueue", autospec=True, return_value=3):
            self.inst._after_stack_rendered()

    def _move_to(self, backend):
        self.inst.backup_backend_id = backend
        self.inst.invalidate_recordset()

    def test_the_rebuild_after_an_adoption_says_nothing(self):
        self._rebuilt()
        self._move_to(self.own)
        old_prefix, old_backend = self.inst._pitr_adopt_destination()
        self.assertEqual((old_prefix, old_backend), (PREFIX, self.backend))
        self._rebuilt()
        self.assertFalse(self._alerts(ALERT_PREFIX_CHANGED))
        self.assertEqual(self.inst.pitr_rendered_prefix, OTHER)
        self.assertEqual(self.inst.pitr_rendered_backend_id, self.own)

    def test_the_window_starts_from_nothing(self):
        self._rebuilt()
        self._move_to(self.own)
        self.inst._pitr_adopt_destination()
        self.assertFalse(self.inst.pitr_oldest_base_at)
        self.assertFalse(self.inst.pitr_last_base_at)
        self.assertFalse(self.inst.pitr_previous_clusters)
        self.assertFalse(self.inst.pitr_timelines)
        self.assertEqual(self.inst.pitr_cluster_id, "7698")
        self.assertTrue(self.inst._pitr_base_due())

    def test_going_back_adopts_the_old_one_the_same_way(self):
        self._rebuilt()
        self._move_to(self.own)
        self.inst._pitr_adopt_destination()
        self._move_to(self.backend)
        self.assertEqual(
            self.inst._pitr_adopt_destination(), (OTHER, self.own),
        )
        self._rebuilt()
        self.assertFalse(self._alerts(ALERT_PREFIX_CHANGED))
        self.assertEqual(self.inst.pitr_rendered_backend_id, self.backend)

    def test_going_back_lists_only_the_base_copies_after_the_return(self):
        """Copies finished before the return end where the instance left it."""
        self._rebuilt()
        self._move_to(self.own)
        self.inst._pitr_adopt_destination()
        self._move_to(self.backend)
        self.inst._pitr_adopt_destination()
        resumed = self.inst.pitr_resumed_at
        self.assertTrue(resumed)
        executor = self._executor(ex.PitrBaseBackupExecutor, "pitr_base_backup")

        def listing(*finished):
            rows = ",".join(
                f'{{"backup_name":"base_00000001000000000000000{n}",'
                f'"finish_time":"{at:%Y-%m-%dT%H:%M:%S}Z"}}'
                for n, at in enumerate(finished, 1)
            )
            return {"Base copy": {"stdout": f"IC_PITR_BASES 7698 [{rows}]", "exit_status": 0}}

        before = resumed - timedelta(days=4)
        asyncio.run(executor.on_success(listing(before, before + timedelta(days=1))))
        self.assertFalse(self.inst.pitr_oldest_base_at)
        self.assertFalse(self.inst.pitr_last_base_at)
        first = resumed + timedelta(minutes=3)
        later = first + timedelta(days=1)
        asyncio.run(executor.on_success(listing(before, first, later)))
        self.assertEqual(self.inst.pitr_oldest_base_at, first)
        self.assertEqual(self.inst.pitr_last_base_at, later)

    def test_forgetting_the_archive_clears_the_resume_mark(self):
        self._rebuilt()
        self._move_to(self.own)
        self.inst._pitr_adopt_destination()
        self.assertTrue(self.inst.pitr_resumed_at)
        self.inst._pitr_forget_archive()
        self.assertFalse(self.inst.pitr_resumed_at)

    def test_nothing_to_adopt_on_the_same_destination(self):
        self._rebuilt()
        old_prefix, old_backend = self.inst._pitr_adopt_destination()
        self.assertEqual(old_prefix, "")
        self.assertFalse(old_backend)
        self.assertTrue(self.inst.pitr_last_base_at)

    def test_nothing_to_adopt_without_recovery(self):
        self.inst.write({
            "pitr_enabled": False, "pitr_state": "off", "pitr_cluster_id": False,
        })
        self._move_to(self.own)
        self.assertEqual(self.inst._pitr_adopt_destination()[0], "")
        self.assertFalse(self.inst.pitr_rendered_prefix)

    def test_without_adoption_the_rebuild_still_alerts(self):
        self._rebuilt()
        self._move_to(self.own)
        self._rebuilt()
        self.assertEqual(len(self._alerts(ALERT_PREFIX_CHANGED)), 1)
