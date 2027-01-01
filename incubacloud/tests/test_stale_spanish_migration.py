"""Migration 1.0.259 of ``incubacloud``: the stale Spanish is read again.

The panel's backup destination, the host hardening, the Doodba template and
the project manager group: a database installed before keeps the Spanish a
record already holds, because an update loads ``i18n/es.po`` without
overwriting it. Each case below is a record whose Spanish is aged to the
wording an earlier release shipped; the migration reads it from ``es.po``.
"""
import importlib.util
import os

from psycopg2.extras import Json

from odoo.tests.common import TransactionCase, tagged

_MODULE = "incubacloud"
_VERSION = "1.0.259"
#: (model, field, xmlid name, the old Spanish, the current Spanish): when a
#: text is long, the part of it that changed.
CASES = (
    (
        "mail.template", "body_html",
        "mail_template_backup_usage_alert",
        "El backend de backup",
        "El destino de copias",
    ),
    (
        "mail.template", "subject",
        "mail_template_backup_usage_alert",
        (
            "Almacenamiento de backup al {{ ctx.get('backup_alert_pct_used') "
            "}}% — {{ object.name }}"
        ),
        (
            "Destino de copias al {{ ctx.get('backup_alert_pct_used') }}% — "
            "{{ object.name }}"
        ),
    ),
    (
        "ir.model.fields", "help",
        "field_cloud_instance__stack_template_ref",
        "plantilla doodba con",
        "plantilla Doodba con",
    ),
    (
        "ir.model.fields", "help",
        "field_cloud_instance__custom_backup_dst",
        (
            "Ruta de destino de backup personalizada. Cuando se establece, "
            "se usa en lugar de la ruta calculada. Se establece "
            "automáticamente al importar instancias existentes."
        ),
        (
            "Ruta personalizada dentro del destino de copias. Cuando se "
            "establece, se usa en lugar de la ruta calculada. Se establece "
            "automáticamente al importar instancias existentes."
        ),
    ),
    (
        "ir.model.fields", "help",
        "field_cloud_settings__copier_template_url",
        (
            "Origen de copier para las instancias nuevas. Cámbielo para "
            "desplegar desde un fork de la plantilla doodba."
        ),
        (
            "Origen de copier para las instancias nuevas. Cámbielo para "
            "desplegar desde un fork de la plantilla Doodba."
        ),
    ),
    (
        "ir.model.fields", "field_description",
        "field_cloud_project__backup_backend_id",
        "Destino de copia",
        "Destino de copias",
    ),
    (
        "ir.model.fields", "field_description",
        "field_cloud_instance__backup_backend_id",
        "Destino de copia",
        "Destino de copias",
    ),
    (
        "ir.model.fields", "field_description",
        "field_cloud_instance__effective_backup_backend",
        "Destino de copia efectivo",
        "Destino de copias efectivo",
    ),
    (
        "ir.model.fields", "field_description",
        "field_cloud_settings__copier_template_ref",
        "Versión de la plantilla doodba",
        "Versión de la plantilla Doodba",
    ),
    (
        "cloud.job.type", "name",
        "host_hardening",
        "Aplicar hardening al host",
        "Endurecer el host",
    ),
    (
        "ir.model.fields.selection", "name",
        "selection__cloud_host__type__self_hosted",
        "Auto-alojado",
        "Autoalojado",
    ),
    (
        "res.groups", "name",
        "group_cloud_project_manager",
        "Gerente de proyecto",
        "Jefe de proyecto",
    ),
)
#: A field the migration does not list, of a record it does list or not.
CONTROL = (
    "mail.template", "name",
    "mail_template_backup_usage_alert",
)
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
        f"{_MODULE}_migration_stale_spanish", path,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@tagged("post_install", "-at_install")
class TestStaleSpanishMigration(TransactionCase):
    """The migration on records aged to their old Spanish.

    ``post_install``: 18.0 loads the Spanish of installed modules only, and a
    module under test is not one until its own tests end."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.migration = _load_migration()
        cls.env["res.lang"]._activate_and_install_lang("es_ES")

    def _stored(self, model, field, name):
        """The translations of a field as the database holds them.

        :param str model: the model name
        :param str field: the translated column
        :param str name: the record's external identifier, without module
        :return: the values by language
        :rtype: dict
        """
        self.env.flush_all()
        self.env.cr.execute(
            'SELECT "{}" FROM "{}" WHERE id = %s'.format(
                field, self.env[model]._table,
            ),
            [self.env.ref(f"{_MODULE}.{name}").id],
        )
        return self.env.cr.fetchone()[0]

    def _write(self, model, field, name, values):
        """Replace the translations a field holds.

        :param str model: the model name
        :param str field: the translated column
        :param str name: the record's external identifier, without module
        :param dict values: the values by language
        """
        self.env.cr.execute(
            'UPDATE "{}" SET "{}" = %s WHERE id = %s'.format(
                self.env[model]._table, field,
            ),
            [Json(values), self.env.ref(f"{_MODULE}.{name}").id],
        )
        self.env.invalidate_all()

    def _age(self):
        """Give each case's field the old Spanish, keeping the English.

        :return: the Spanish of each case before and after it was aged,
            by (model, field, name)
        :rtype: tuple(dict, dict)
        """
        fresh, aged = {}, {}
        for model, field, name, old, new in CASES:
            key = (model, field, name)
            values = self._stored(*key)
            fresh[key] = values["es_ES"]
            self.assertIn(new, fresh[key], key)
            aged[key] = fresh[key].replace(new, old)
            self.assertNotEqual(aged[key], fresh[key], key)
            self._write(*key, {**values, "es_ES": aged[key]})
        return fresh, aged

    def test_every_listed_field_takes_the_current_spanish(self):
        """The Spanish of each field is the one of ``es.po`` again."""
        fresh, aged = self._age()
        for key, spanish in aged.items():
            self.assertEqual(self._stored(*key)["es_ES"], spanish, key)
        self.migration.migrate(self.env.cr, "1.0.258")
        for key, spanish in fresh.items():
            self.assertEqual(self._stored(*key)["es_ES"], spanish, key)

    def test_the_english_is_left_as_it_is(self):
        """Only the Spanish is read again."""
        english = {
            case[:3]: self._stored(*case[:3])["en_US"] for case in CASES
        }
        self._age()
        self.migration.migrate(self.env.cr, "1.0.258")
        for model, field, name, _old, _new in CASES:
            self.assertEqual(
                self._stored(model, field, name)["en_US"],
                english[(model, field, name)],
            )

    def test_a_field_that_is_not_listed_keeps_its_spanish(self):
        """What the owner may have edited, or nobody sees, is left alone."""
        values = self._stored(*CONTROL)
        self._write(*CONTROL, {**values, "es_ES": _MARK})
        self.migration.migrate(self.env.cr, "1.0.258")
        self.assertEqual(self._stored(*CONTROL)["es_ES"], _MARK)

    def test_a_second_run_changes_nothing(self):
        """The script can run twice."""
        self._age()
        self.migration.migrate(self.env.cr, "1.0.258")
        once = [self._stored(*case[:3]) for case in CASES]
        self.migration.migrate(self.env.cr, "1.0.258")
        self.assertEqual([self._stored(*case[:3]) for case in CASES], once)

    def test_a_missing_record_is_skipped(self):
        """A database without one of the records raises nothing."""
        self.env.cr.execute(
            "DELETE FROM ir_model_data WHERE module = %s AND name = %s",
            [_MODULE, CASES[0][2]],
        )
        self.migration.migrate(self.env.cr, "1.0.258")

    def test_a_first_install_is_left_alone(self):
        """With no installed version the script does nothing."""
        _fresh, aged = self._age()
        self.migration.migrate(self.env.cr, None)
        for key, spanish in aged.items():
            self.assertEqual(self._stored(*key)["es_ES"], spanish, key)
