"""The 1.0.262 migration refreshes the Spanish of a job type's confirmation.

The confirmation of the proxy's restart says the panel and its instances are
«usually unavailable for a few seconds». The record is data of the module,
and the update keeps the Spanish it already holds, so a database installed
before kept «no estarán accesibles durante unos segundos».
"""
import importlib.util
import os

from psycopg2.extras import Json

from odoo.tests.common import TransactionCase

_MODULE = "incubacloud"
_VERSION = "1.0.262"
_JOB_TYPE = f"{_MODULE}.push_trusted_proxies"
#: A job type the migration does not own.
_OTHER = f"{_MODULE}.host_key_rotation"
_OLD = (
    "Traefik se reiniciará en este host. El panel y todas las instancias "
    "que sirve no estarán accesibles durante unos segundos."
)
_MARK = "Texto editado a mano."


def _load_migration():
    """Load the script from its version-numbered directory.

    :return: the script as a module, with ``migrate``
    """
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.normpath(os.path.join(
        here, "..", "migrations", _VERSION, "post-times-spanish.py",
    ))
    spec = importlib.util.spec_from_file_location(
        f"{_MODULE}_migration_times_spanish", path,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestTimesSpanishMigration(TransactionCase):
    """The migration on a job type aged to its old Spanish."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.migration = _load_migration()
        cls.env["res.lang"]._activate_lang("es_ES")

    def _stored(self, xmlid, field="action_confirm"):
        """The translations of a job type's *field* as the database holds
        them.

        :param str xmlid: the job type's external identifier
        :param str field: the translated column
        :return: the values by language
        :rtype: dict
        """
        self.env.flush_all()
        self.env.cr.execute(
            f"SELECT {field} FROM cloud_job_type WHERE id = %s",
            [self.env.ref(xmlid).id],
        )
        return self.env.cr.fetchone()[0]

    def _age(self, xmlid, spanish, field="action_confirm"):
        """Give the job type's *field* the Spanish *spanish*, keeping the
        English it has, as an old database holds it.

        :param str xmlid: the job type's external identifier
        :param str spanish: the old Spanish
        :param str field: the translated column
        """
        values = self._stored(xmlid, field)
        self.env.cr.execute(
            f"UPDATE cloud_job_type SET {field} = %s WHERE id = %s",
            [Json({**values, "es_ES": spanish}), self.env.ref(xmlid).id],
        )
        self.env.invalidate_all()

    def test_the_confirmation_says_usually_unavailable(self):
        """The stored Spanish takes the current wording."""
        self._age(_JOB_TYPE, _OLD)
        self.migration.migrate(self.env.cr, "1.0.261")
        spanish = self._stored(_JOB_TYPE)["es_ES"]
        self.assertIn("suelen estar fuera de servicio unos segundos", spanish)
        self.assertNotIn("no estarán accesibles", spanish)

    def test_the_english_is_left_as_it_is(self):
        """Only the Spanish is read again."""
        english = self._stored(_JOB_TYPE)["en_US"]
        self._age(_JOB_TYPE, _OLD)
        self.migration.migrate(self.env.cr, "1.0.261")
        self.assertEqual(self._stored(_JOB_TYPE)["en_US"], english)

    def test_only_that_field_of_that_job_type_is_reloaded(self):
        """Another job type, and another field of this one, keep theirs."""
        self._age(_OTHER, _MARK, "action_confirm")
        self._age(_JOB_TYPE, _MARK, "description")
        self.migration.migrate(self.env.cr, "1.0.261")
        self.assertEqual(self._stored(_OTHER)["es_ES"], _MARK)
        self.assertEqual(self._stored(_JOB_TYPE, "description")["es_ES"], _MARK)

    def test_a_second_run_changes_nothing(self):
        """The script can run twice."""
        self._age(_JOB_TYPE, _OLD)
        self.migration.migrate(self.env.cr, "1.0.261")
        once = self._stored(_JOB_TYPE)
        self.migration.migrate(self.env.cr, "1.0.261")
        self.assertEqual(self._stored(_JOB_TYPE), once)

    def test_a_missing_job_type_is_skipped(self):
        """A database without the job type raises nothing."""
        self.env.cr.execute(
            "DELETE FROM ir_model_data WHERE module = %s AND name = %s",
            [_MODULE, "push_trusted_proxies"],
        )
        self.migration.migrate(self.env.cr, "1.0.261")

    def test_a_first_install_is_left_alone(self):
        """With no installed version the script does nothing."""
        self._age(_JOB_TYPE, _OLD)
        self.migration.migrate(self.env.cr, None)
        self.assertEqual(self._stored(_JOB_TYPE)["es_ES"], _OLD)
