"""An instance's database host fits one DNS label.

The Doodba template names the database host after the compose project,
the series and the environment (macro ``key``, v10.0.8) and sets it as
``PGHOST`` of Odoo and the alias of the db service. A name longer than 63
characters never resolves: Doodba's wait for PostgreSQL loops and the
deploy hangs until its SSH timeout. The panel refuses such a name when
it is saved and fails a template job of a record saved before that at
once.
"""

import asyncio
from unittest.mock import patch

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase

from ..models.cloud_host import CloudHost
from ..models.deploy_instance_executor import DeployInstanceExecutor
from .test_blocked_and_aborted_jobs import _DeployJobCase


class TestDbHostLabel(TransactionCase):
    def setUp(self):
        """A 19.0 project whose remote folder is ``dbhost``."""
        super().setUp()
        self.project = self.env["cloud.project"].create(
            {
                "name": "DB Host Proj",
                "remote_folder": "dbhost",
                "odoo_version": "19.0",
            }
        )

    def _instance(self, name, environment="production", project=None, **vals):
        """Create an instance of *project* (the 19.0 one by default).

        :param str name: the instance's name
        :param str environment: ``production`` or ``staging``
        :param project: the ``cloud.project``; ``self.project`` when None
        :return: the ``cloud.instance``
        """
        return self.env["cloud.instance"].create(
            {
                "name": name,
                "project_id": (project or self.project).id,
                "environment": environment,
            }
            | vals
        )

    def test_a_production_of_19_gets_the_prod_label(self):
        """``<folder>-<name>-19-0-prod-db``, as prod.yaml renders it."""
        inst = self._instance("erp")
        self.assertEqual(inst._db_host_label(), "dbhost-erp-19-0-prod-db")

    def test_a_staging_of_19_gets_the_test_label(self):
        """A staging is rendered from test.yaml, whose suffix is ``test``."""
        inst = self._instance("erp-stg", environment="staging")
        self.assertEqual(inst._db_host_label(), "dbhost-erp-stg-19-0-test-db")

    def test_a_series_below_10_has_one_digit_less(self):
        """``%.1f`` of 8.0 is ``8.0``: one character shorter than 19.0's."""
        project = self.env["cloud.project"].create(
            {
                "name": "DB Host Old",
                "remote_folder": "dbhold",
                "odoo_version": "8.0",
            }
        )
        inst = self._instance("old", project=project, odoo_version="8.0")
        self.assertEqual(inst._db_host_label(), "dbhold-old-8-0-prod-db")

    def test_63_characters_are_accepted(self):
        """The longest label a DNS name holds is saved."""
        # "dbhost-" + 43 + "-19-0-prod-db" = 63
        inst = self._instance("a" * 43)
        self.assertEqual(len(inst._db_host_label()), 63)

    def test_64_characters_are_refused(self):
        """One more is refused, saying by how much and what to shorten."""
        with self.assertRaisesRegex(
            ValidationError,
            "64 characters, 1 more than the 63 a DNS label holds. Shorten "
            "the instance name or the remote folder of its project.",
        ):
            self._instance("a" * 44)

    def test_a_rename_past_the_limit_is_refused(self):
        """The name is checked when it changes, not only at creation."""
        inst = self._instance("a" * 43)
        with self.assertRaises(ValidationError):
            inst.name = "a" * 45

    def test_lengthening_the_projects_folder_is_refused(self):
        """The folder is part of every instance's host: checked from it."""
        self._instance("a" * 43)
        with self.assertRaisesRegex(ValidationError, "2 more than the 63"):
            self.project.remote_folder = "dbhostxx"

    def test_a_folder_that_still_fits_is_accepted(self):
        """A longer folder that keeps every host within 63 is saved."""
        self._instance("a" * 40)
        self.project.remote_folder = "dbhostxyz"
        self.assertEqual(
            len(self.project.instance_ids._db_host_label()),
            63,
        )

    def test_an_imported_instance_is_not_told_to_rename(self):
        """An imported instance runs under a Docker project of its name:
        a new one would leave its volumes behind, so the refusal does
        not advise one."""
        inst = self._instance("legacy", custom_remote_dir="/srv/legacy")
        self.env.cr.execute(
            "UPDATE cloud_project SET remote_folder = %s WHERE id = %s",
            ["b" * 50, self.project.id],
        )
        self.env.invalidate_all()
        with self.assertRaises(ValidationError) as caught:
            inst._check_db_host_label()
        message = str(caught.exception)
        self.assertIn("It was imported", message)
        self.assertNotIn("Shorten", message)

    def _over_the_limit(self, **vals):
        """Create an instance, then lengthen its project's folder by SQL.

        :return: the instance, whose label is now 70 characters
        """
        inst = self._instance("legacy", **vals)
        self.env.cr.execute(
            "UPDATE cloud_project SET remote_folder = %s WHERE id = %s",
            ["b" * 50, self.project.id],
        )
        self.env.invalidate_all()
        self.assertEqual(len(inst._db_host_label()), 70)
        return inst

    def test_an_instance_already_over_the_limit_saves_other_fields(self):
        """A tag-like, memory or destination change is not a change of the
        database host: it saves, whatever the host's length."""
        inst = self._over_the_limit(custom_remote_dir="/srv/legacy")
        inst.write({"odoo_memory_limit": "4g"})
        self.assertEqual(inst.odoo_memory_limit, "4g")

    def test_a_form_sending_the_same_name_and_series_saves(self):
        """The instance form sends name and series on every save."""
        inst = self._over_the_limit(custom_remote_dir="/srv/legacy")
        inst.write(
            {
                "name": inst.name,
                "odoo_version": inst.odoo_version,
                "project_id": inst.project_id.id,
                "environment": inst.environment,
                "odoo_memory_limit": "3g",
            }
        )
        self.assertEqual(inst.odoo_memory_limit, "3g")

    def test_an_instance_over_the_limit_still_refuses_a_rename(self):
        """Changing what the label is made of is checked again."""
        inst = self._over_the_limit()
        with self.assertRaises(ValidationError):
            inst.write({"name": "legacy2"})

    def test_a_record_saved_before_the_check_fails_its_answers(self):
        """A template job of such a record fails at once, naming the
        cause, instead of waiting an hour for its database."""
        inst = self._instance("legacy")
        self.env.cr.execute(
            "UPDATE cloud_project SET remote_folder = %s WHERE id = %s",
            ["b" * 50, self.project.id],
        )
        self.env.invalidate_all()
        self.assertEqual(len(inst._db_host_label()), 70)
        with self.assertRaisesRegex(UserError, "DNS label"):
            inst._render_copier_answers()


class TestDerivedRemoteFolder(TransactionCase):
    """A folder derived from a long name leaves room for an instance's.

    The folder starts every instance's database host,
    ``<folder>-<instance>-19-0-prod-db``; derived from a name of 63, it
    left no room for any instance name. Derived folders take 30 at most
    (2-dec-2026); a folder chosen by hand keeps its 63.
    """

    def test_a_long_name_derives_a_folder_of_30(self):
        """Cut at 30, and not ending in the hyphen the cut left there."""
        project = self.env["cloud.project"].create(
            {
                "name": "The Very Long Name Of A Company Whose Projects Go On",
            }
        )
        self.assertEqual(project.remote_folder, "the-very-long-name-of-a-compan")
        project = self.env["cloud.project"].create(
            {
                "name": "Twenty-nine characters long a-b",
            }
        )
        self.assertEqual(project.remote_folder, "twenty-nine-characters-long-a")

    def test_its_numbered_folders_fit_the_30_too(self):
        """The number is part of the 30: the name is cut shorter for it."""
        name = "Another Very Long Name For A Project Of Its Own"
        first = self.env["cloud.project"].create({"name": name})
        second = self.env["cloud.project"].create({"name": name})
        self.assertEqual(first.remote_folder, "another-very-long-name-for-a-p")
        self.assertEqual(second.remote_folder, "another-very-long-name-for-a-2")
        self.assertLessEqual(len(second.remote_folder), 30)

    def test_a_chosen_folder_keeps_its_63(self):
        """Only the derived folder is capped."""
        project = self.env["cloud.project"].create(
            {
                "name": "Chosen",
                "remote_folder": "c" * 63,
            }
        )
        self.assertEqual(project.remote_folder, "c" * 63)

    def test_an_instance_of_19_characters_fits_under_any_derived_folder(self):
        """30 + ``-`` + 19 + ``-19-0-prod-db`` is the 63 of a DNS label."""
        project = self.env["cloud.project"].create(
            {
                "name": "The Very Long Name Of A Company Too",
                "odoo_version": "19.0",
            }
        )
        self.assertEqual(len(project.remote_folder), 30)
        inst = self.env["cloud.instance"].create(
            {
                "name": "i" * 19,
                "project_id": project.id,
                "environment": "production",
            }
        )
        self.assertEqual(len(inst._db_host_label()), 63)


class TestDbHostLabelEndsTheDeployJob(_DeployJobCase):
    """The deploy of a record saved before the check fails, not waits."""

    def setUp(self):
        """The job's instance, its project's folder lengthened past the
        check (as a record saved before it was)."""
        super().setUp()
        self.env.cr.execute(
            "UPDATE cloud_project SET remote_folder = %s WHERE id = %s",
            ["b" * 60, self.inst.project_id.id],
        )
        self.env.invalidate_all()

    def test_its_preparation_ends_the_job_through_on_abort(self):
        """``before_execute`` raises the refusal before anything reaches
        the host, and the run ends through ``on_abort``: no step runs."""
        executor = DeployInstanceExecutor(self.job, self.host)
        with (
            patch.object(CloudHost, "get_transport", autospec=True),
            patch.object(
                DeployInstanceExecutor,
                "_preflight_tls_check",
                autospec=True,
            ),
            patch.object(
                DeployInstanceExecutor,
                "_check_build_room",
                autospec=True,
            ),
            patch.object(
                DeployInstanceExecutor,
                "_read_host_cpus",
                autospec=True,
            ),
            patch.object(
                DeployInstanceExecutor,
                "_resync_repo_requirements",
                autospec=True,
            ),
            patch.object(
                DeployInstanceExecutor,
                "_run_steps",
                autospec=True,
            ) as steps,
            patch.object(
                DeployInstanceExecutor,
                "on_abort",
                autospec=True,
            ) as aborted,
            self.assertRaisesRegex(ValidationError, "DNS label"),
        ):
            asyncio.run(executor._async_entry())
        steps.assert_not_called()
        aborted.assert_called_once()
        self.assertIn("DNS label", str(aborted.call_args.args[1]))

    def test_the_abort_leaves_the_instance_failed_not_deploying(self):
        """What ``on_abort`` does with that refusal: the instance goes
        back to draft with an error, deployable once it is shortened."""
        executor = DeployInstanceExecutor(self.job, self.host)
        try:
            self.inst._check_db_host_label()
        except ValidationError as exc:
            refusal = exc
        else:
            self.fail("the lengthened folder was not refused")
        asyncio.run(executor.on_abort(refusal))
        self.assertEqual(self.inst.state, "draft")
        self.assertEqual(self.inst.status, "error")
