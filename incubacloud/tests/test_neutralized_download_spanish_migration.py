"""The 1.0.273 migration refreshes the Spanish of two records of the module.

The description of «Download Neutralized Backup» says whose credentials the
copy empties, the mail servers' and the payment providers'. The record is
data of the module, and the update keeps the Spanish it already holds, so a
database installed before kept «credenciales borradas».

The message of the disk alert ends in ``%(sources)s``, where the metrics
central's server says that logs stop being saved: the Spanish stored before
has no such marker, and the alert would leave the sentence out.
"""
import importlib.util
import os

from psycopg2.extras import Json

from odoo.tests.common import TransactionCase

_MODULE = "incubacloud"
_VERSION = "1.0.273"
_JOB_TYPE = f"{_MODULE}.backup_download_neutralized"
#: A job type the migration does not own.
_OTHER = f"{_MODULE}.backup_download"
_OLD = (
    "Descarga una copia neutralizada de un backup (crons desactivados, "
    "servidores de correo archivados, credenciales borradas, "
    "database.is_neutralized=true). Segura para pruebas y diagnóstico."
)
_RULE = f"{_MODULE}.metric_rule_disk_critical"
_RULE_OLD = "El disco de %(host)s está al %(value)s%% de su capacidad."
_MARK = "Texto editado a mano."


def _load_migration():
    """Load the script from its version-numbered directory.

    :return: the script as a module, with ``migrate``
    """
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.normpath(os.path.join(
        here, "..", "migrations", _VERSION, "post-stale-spanish.py",
    ))
    spec = importlib.util.spec_from_file_location(
        f"{_MODULE}_migration_stale_spanish_1_0_273", path,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SpanishMigrationCase(TransactionCase):
    """The script, and the stored translations of the records it reads again."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.migration = _load_migration()
        cls.env["res.lang"]._activate_lang("es_ES")

    def _stored(self, xmlid, field="description"):
        """The translations of a record's *field* as the database holds them.

        :param str xmlid: the record's external identifier
        :param str field: the translated column
        :return: the values by language
        :rtype: dict
        """
        self.env.flush_all()
        record = self.env.ref(xmlid)
        self.env.cr.execute(
            f"SELECT {field} FROM {record._table} WHERE id = %s",
            [record.id],
        )
        return self.env.cr.fetchone()[0]

    def _age(self, xmlid, spanish, field="description"):
        """Give the record's *field* the Spanish *spanish*, keeping its English.

        :param str xmlid: the record's external identifier
        :param str spanish: the old Spanish
        :param str field: the translated column
        """
        values = self._stored(xmlid, field)
        record = self.env.ref(xmlid)
        self.env.cr.execute(
            f"UPDATE {record._table} SET {field} = %s WHERE id = %s",
            [Json({**values, "es_ES": spanish}), record.id],
        )
        self.env.invalidate_all()


class TestNeutralizedDownloadSpanishMigration(SpanishMigrationCase):
    """The migration on a job type aged to its old Spanish."""

    def test_the_description_names_the_credentials_emptied(self):
        """The stored Spanish takes the current wording."""
        self._age(_JOB_TYPE, _OLD)
        self.migration.migrate(self.env.cr, "1.0.272")
        spanish = self._stored(_JOB_TYPE)["es_ES"]
        self.assertIn("proveedores de pago vaciadas", spanish)
        self.assertNotIn("credenciales borradas", spanish)

    def test_the_english_is_left_as_it_is(self):
        """Only the Spanish is read again."""
        english = self._stored(_JOB_TYPE)["en_US"]
        self._age(_JOB_TYPE, _OLD)
        self.migration.migrate(self.env.cr, "1.0.272")
        self.assertEqual(self._stored(_JOB_TYPE)["en_US"], english)

    def test_only_that_field_of_that_job_type_is_reloaded(self):
        """Another job type, and another field of this one, keep theirs."""
        self._age(_OTHER, _MARK)
        self._age(_JOB_TYPE, _MARK, "name")
        self.migration.migrate(self.env.cr, "1.0.272")
        self.assertEqual(self._stored(_OTHER)["es_ES"], _MARK)
        self.assertEqual(self._stored(_JOB_TYPE, "name")["es_ES"], _MARK)

    def test_a_second_run_changes_nothing(self):
        """The script can run twice."""
        self._age(_JOB_TYPE, _OLD)
        self.migration.migrate(self.env.cr, "1.0.272")
        once = self._stored(_JOB_TYPE)
        self.migration.migrate(self.env.cr, "1.0.272")
        self.assertEqual(self._stored(_JOB_TYPE), once)

    def test_a_missing_job_type_is_skipped(self):
        """A database without the job type raises nothing."""
        self.env.cr.execute(
            "DELETE FROM ir_model_data WHERE module = %s AND name = %s",
            [_MODULE, "backup_download_neutralized"],
        )
        self.migration.migrate(self.env.cr, "1.0.272")

    def test_a_first_install_is_left_alone(self):
        """With no installed version the script does nothing."""
        self._age(_JOB_TYPE, _OLD)
        self.migration.migrate(self.env.cr, None)
        self.assertEqual(self._stored(_JOB_TYPE)["es_ES"], _OLD)


class TestDiskAlertSpanishMigration(SpanishMigrationCase):
    """The migration on the disk alert aged to its old Spanish."""

    def test_the_message_takes_the_marker(self):
        """The Spanish an earlier release shipped takes the current one."""
        self._age(_RULE, _RULE_OLD, "message")
        self.migration.migrate(self.env.cr, "1.0.272")
        self.assertEqual(
            self._stored(_RULE, "message")["es_ES"], _RULE_OLD + "%(sources)s",
        )

    def test_the_english_and_the_name_are_left_as_they_are(self):
        """Only the Spanish of the message is read again."""
        english = self._stored(_RULE, "message")["en_US"]
        self._age(_RULE, _RULE_OLD, "message")
        self._age(_RULE, _MARK, "name")
        self.migration.migrate(self.env.cr, "1.0.272")
        self.assertEqual(self._stored(_RULE, "message")["en_US"], english)
        self.assertEqual(self._stored(_RULE, "name")["es_ES"], _MARK)

    def test_a_message_edited_by_hand_is_kept(self):
        """A Spanish no release shipped is somebody's own."""
        self._age(_RULE, _MARK, "message")
        self.migration.migrate(self.env.cr, "1.0.272")
        self.assertEqual(self._stored(_RULE, "message")["es_ES"], _MARK)

    def test_a_missing_rule_is_skipped(self):
        """Without the rule nothing is raised, and the job type is reloaded."""
        self._age(_JOB_TYPE, _OLD)
        self.env.ref(_RULE).unlink()
        self.migration.migrate(self.env.cr, "1.0.272")
        self.assertNotEqual(self._stored(_JOB_TYPE)["es_ES"], _OLD)
