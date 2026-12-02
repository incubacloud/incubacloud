"""An instance's database host fits one DNS label.

The Doodba template names the database host after the compose project,
the series and the environment (macro ``key``, v10.0.8) and sets it as
``PGHOST`` of Odoo and the alias of the db service. A name longer than 63
characters never resolves: Doodba's wait for PostgreSQL loops and the
deploy hangs until its SSH timeout. The panel refuses such a name when
it is saved and fails a template job of a record saved before that at
once.
"""
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase


class TestDbHostLabel(TransactionCase):

    def setUp(self):
        super().setUp()
        self.project = self.env["cloud.project"].create({
            "name": "DB Host Proj", "remote_folder": "dbhost",
            "odoo_version": "19.0",
        })

    def _instance(self, name, environment="production", project=None, **vals):
        """Create an instance of *project* (the 19.0 one by default).

        :param str name: the instance's name
        :param str environment: ``production`` or ``staging``
        :param project: the ``cloud.project``; ``self.project`` when None
        :return: the ``cloud.instance``
        """
        return self.env["cloud.instance"].create({
            "name": name,
            "project_id": (project or self.project).id,
            "environment": environment,
            **vals,
        })

    @staticmethod
    def _macro(project_name, odoo_version, suffix):
        """Render the template's ``key`` macro plus ``-db``, as Jinja does.

        ``'%s-%.1f-%s'|format(...)|replace('.', '-')``
        """
        return (
            "%s-%.1f-%s" % (project_name, odoo_version, suffix)
        ).replace(".", "-") + "-db"

    def test_a_production_of_19_gets_the_prod_label(self):
        inst = self._instance("erp")
        self.assertEqual(inst._db_host_label(), "dbhost-erp-19-0-prod-db")
        self.assertEqual(
            inst._db_host_label(), self._macro("dbhost-erp", 19.0, "prod"),
        )

    def test_a_staging_of_19_gets_the_test_label(self):
        inst = self._instance("erp-stg", environment="staging")
        self.assertEqual(
            inst._db_host_label(), self._macro("dbhost-erp-stg", 19.0, "test"),
        )
        self.assertTrue(inst._db_host_label().endswith("-19-0-test-db"))

    def test_a_series_below_10_has_one_digit_less(self):
        project = self.env["cloud.project"].create({
            "name": "DB Host Old", "remote_folder": "dbhold",
            "odoo_version": "8.0",
        })
        inst = self._instance("old", project=project, odoo_version="8.0")
        self.assertEqual(inst._db_host_label(), "dbhold-old-8-0-prod-db")
        self.assertEqual(
            inst._db_host_label(), self._macro("dbhold-old", 8.0, "prod"),
        )

    def test_63_characters_are_accepted(self):
        # "dbhost-" + 43 + "-19-0-prod-db" = 63
        inst = self._instance("a" * 43)
        self.assertEqual(len(inst._db_host_label()), 63)

    def test_64_characters_are_refused(self):
        with self.assertRaisesRegex(ValidationError, "64 characters, 1 more than the 63"):
            self._instance("a" * 44)

    def test_a_rename_past_the_limit_is_refused(self):
        inst = self._instance("a" * 43)
        with self.assertRaises(ValidationError):
            inst.name = "a" * 45

    def test_lengthening_the_projects_folder_is_refused(self):
        self._instance("a" * 43)
        with self.assertRaisesRegex(ValidationError, "2 more than the 63"):
            self.project.remote_folder = "dbhostxx"

    def test_a_folder_that_still_fits_is_accepted(self):
        self._instance("a" * 40)
        self.project.remote_folder = "dbhostxyz"
        self.assertEqual(
            len(self.project.instance_ids._db_host_label()), 63,
        )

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
