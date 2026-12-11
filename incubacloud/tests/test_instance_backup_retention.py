"""An instance may keep its backups for a period of its own.

Empty, its backup destination's applies, as before (dueño 10-dic-2026).
Its own counts only while the backup service (duplicity) deletes the old
copies: with the bucket's lifecycle rule or nobody deleting, the
destination decides. It reaches the container as the destination's does
(``JOB_800_WHAT`` in the override), so a change is pending until the next
rebuild, and only whoever chooses where backups are kept may change it.
"""
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from odoo.addons.incubacloud.models.deploy_instance_executor import (
    DeployInstanceExecutor,
)
from odoo.addons.incubacloud.models.rebuild_instance_executor import (
    RebuildInstanceExecutor,
)

from ._template import pin_template
from .test_cloud_security import CloudSecurityBase
from .test_deploy_override_backup_retention import _V10
from .test_deploy_override_logging import _OverrideCase


class TestInstanceOwnRetention(_OverrideCase):
    """The effective retention: the instance's own, else the destination's."""

    def setUp(self):
        super().setUp()
        # The template whose environment the override has to win over.
        pin_template(self.env, _V10)
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.backup_backend_id", "0",
        )
        self.backend = self.env["cloud.backup.backend"].create({
            "name": "own-ret", "backend_type": "s3", "s3_bucket": "own-ret",
            "backup_retention": "3M", "retention_owner": "cron",
        })
        self.instance.backup_backend_id = self.backend

    def _deletion(self, executor_cls=DeployInstanceExecutor, job_type="deploy_instance"):
        """The cleanup the backup container runs, as the override says it."""
        _raw, data = self._override(self._executor(executor_cls, job_type))
        return data["services"]["backup"]["environment"]["JOB_800_WHAT"]

    def test_empty_uses_the_destination_s(self):
        self.assertFalse(self.instance.backup_retention)
        self.assertEqual(self.instance._backup_retention(), "3M")
        self.assertEqual(self.instance._imposed_backup_retention(), "")

    def test_its_own_rides_the_override_of_a_deploy_and_a_rebuild(self):
        self.instance.backup_retention = "2W"
        self.assertEqual(self.instance._backup_retention(), "2W")
        self.assertEqual(
            self._deletion(), "dup --force remove-older-than 2W $$DST",
        )
        self.assertEqual(
            self._deletion(RebuildInstanceExecutor, "rebuild_instance"),
            "dup --force remove-older-than 2W $$DST",
        )

    def test_the_destination_decides_when_duplicity_does_not_delete(self):
        self.instance.backup_retention = "1Y"
        for owner in ("lifecycle", "none"):
            with self.subTest(owner=owner):
                self.backend.retention_owner = owner
                self.assertEqual(self.instance._backup_retention(), "3M")
                self.assertIsNone(self.instance._cron_backup_retention())

    def test_a_change_of_its_own_is_pending_until_the_next_rebuild(self):
        self.instance.write(self.instance._applied_config_vals())
        self.instance.backup_retention = "1Y"
        self.instance.invalidate_recordset()
        self.assertEqual(
            self.instance._render_config_snapshot()["backup_retention"], "1Y",
        )
        self.assertTrue(self.instance.config_dirty)
        self.assertEqual(self.instance._config_drift_diff(), ["backup_retention"])
        # Back to the destination's 3M: nothing is pending any more.
        self.instance.backup_retention = False
        self.instance.invalidate_recordset()
        self.assertFalse(self.instance.config_dirty)

    def test_it_refuses_what_the_container_must_not_run(self):
        for value in ("1m", "0D", "7D; x", "3 M", "M"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                with self.env.cr.savepoint():
                    self.instance.backup_retention = value
                    self.instance.flush_recordset()
        for value in ("14D", "2W", "1Y", False, ""):
            with self.subTest(value=value):
                self.instance.backup_retention = value
                self.instance.flush_recordset()

    def test_the_destination_without_one_of_its_own(self):
        """Its project's, else the panel's default: what «from the
        destination» falls back to when the form clears its own."""
        self.assertFalse(self.instance._inherited_backup_backend())
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.backup_backend_id", str(self.backend.id),
        )
        self.assertEqual(self.instance._inherited_backup_backend(), self.backend)
        other = self.env["cloud.backup.backend"].create({
            "name": "own-ret-project", "backend_type": "s3",
            "s3_bucket": "own-ret-project",
        })
        self.project.backup_backend_id = other
        self.assertEqual(self.instance._inherited_backup_backend(), other)


@tagged("-at_install", "post_install")
class TestInstanceOwnRetentionAccess(CloudSecurityBase):
    """Whoever chooses where backups are kept chooses how long."""

    def setUp(self):
        super().setUp()
        self.consultant = self._create_user("ret-consultant", "group_cloud_consultant")
        self.developer = self._create_user("ret-developer", "group_cloud_developer")
        self.project = self._create_project(
            "Retention", members=[self.consultant, self.developer],
        )
        self.inst = self._create_instance(self.project, environment="production")

    def test_a_consultant_is_told_why_not(self):
        with self.assertRaisesRegex(AccessError, "how long backups are kept"):
            self.inst.with_user(self.consultant).write({"backup_retention": "2W"})
        self.assertFalse(self.inst.backup_retention)

    def test_a_consultant_saves_the_form_as_it_is(self):
        """The form sends the value back unchanged: no refusal."""
        self.inst.backup_retention = "2W"
        self.inst.with_user(self.consultant).write(
            {"backup_retention": "2W", "name": "inst-renamed"},
        )
        self.assertEqual(self.inst.name, "inst-renamed")

    def test_a_developer_sets_and_clears_it(self):
        self.inst.with_user(self.developer).write({"backup_retention": "1Y"})
        self.assertEqual(self.inst.backup_retention, "1Y")
        self.inst.with_user(self.developer).write({"backup_retention": ""})
        self.assertFalse(self.inst.backup_retention)
