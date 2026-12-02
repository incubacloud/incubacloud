"""The names of an instance, a server and a project are one text (1.0.242).

They were translatable until 1.0.241: a rename written in Spanish changed
the Spanish name only, and a job that ran in English (the cron bot's, an
English user's) read the old one, so it built another remote directory and
another Docker project for the same instance. 1.0.242 stores them as plain
text. Its migration keeps the English one, the one the cron's jobs read;
a job a user started on an instance with no queue read the user's
language, so a row whose languages disagreed is logged with every value.
"""

import importlib.util
import json
from unittest.mock import patch

from odoo.modules.module import get_module_path
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import sql

_MIGRATION_LOGGER = "ic_migrate_1_0_242"
_MODELS = ("cloud.instance", "cloud.host", "cloud.project")
_TABLES = ("cloud_instance", "cloud_host", "cloud_project")


class _NamesCase(TransactionCase):

    def setUp(self):
        """A project, a server and a staging instance, with Spanish active."""
        super().setUp()
        self.env["res.lang"]._activate_lang("es_ES")
        self.project = self.env["cloud.project"].create({"name": "nm-proj"})
        self.host = self.env["cloud.host"].create({
            "name": "nm-host", "ip_address": "10.0.14.1", "port": 22,
            "user": "root", "login_type": "ssh_key",
            "wildcard_domain": "nm.example.com",
        })
        self.instance = self.env["cloud.instance"].create({
            "name": "nm-inst", "project_id": self.project.id,
            "environment": "staging",
        })

    def _read_in(self, record, lang):
        """Return *record* as a reader in *lang* finds it, nothing cached.

        :param record: the record to read
        :param str lang: the reader's language
        :return: the record in that language
        """
        self.env.flush_all()
        self.env.invalidate_all()
        return record.with_context(lang=lang)


@tagged("post_install", "-at_install")
class TestNamesAreOneText(_NamesCase):

    def test_an_instance_renamed_in_spanish_is_renamed_for_every_job(self):
        """The remote directory and the Docker project follow a rename in
        Spanish for a job that runs in English as for one in Spanish."""
        self.instance.with_context(lang="es_ES").write({"name": "nm-renamed"})
        folder = self.project.remote_folder
        for lang in ("en_US", "es_ES"):
            with self.subTest(lang=lang):
                inst = self._read_in(self.instance, lang)
                self.assertEqual(inst.name, "nm-renamed")
                self.assertEqual(inst.get_remote_dir(), f"~/{folder}/nm-renamed")
                self.assertEqual(inst.doodba_project_name, f"{folder}-nm-renamed")

    def test_a_server_renamed_in_spanish_is_renamed_in_english(self):
        """A server's name is the same for a reader in any language."""
        self.host.with_context(lang="es_ES").write({"name": "nm-host-2"})
        for lang in ("en_US", "es_ES"):
            with self.subTest(lang=lang):
                self.assertEqual(self._read_in(self.host, lang).name, "nm-host-2")

    def test_a_project_renamed_in_spanish_is_renamed_in_english(self):
        """A project's name, which labels its instances' metrics, too."""
        self.project.with_context(lang="es_ES").write({"name": "nm-proj-2"})
        for lang in ("en_US", "es_ES"):
            with self.subTest(lang=lang):
                self.assertEqual(self._read_in(self.project, lang).name, "nm-proj-2")

    def test_the_columns_are_text(self):
        """Not ``jsonb``: one value, not one per language."""
        self.env.cr.execute(
            """
            SELECT table_name, data_type FROM information_schema.columns
             WHERE table_name IN %s AND column_name = 'name'
            """,
            (_TABLES,),
        )
        self.assertEqual(
            dict(self.env.cr.fetchall()),
            dict.fromkeys(_TABLES, "character varying"),
        )


@tagged("post_install", "-at_install")
class TestTheUpdateMakesTheNamesOneText(_NamesCase):

    def setUp(self):
        """The three columns as 1.0.241 left them: translations in jsonb,
        recorded as translated, with a second and a third instance of
        the project, created after the first in that order."""
        super().setUp()
        self.other, self.third = self.env["cloud.instance"].create([{
            "name": name, "project_id": self.project.id,
            "environment": "staging",
        } for name in ("nm-other", "nm-third")])
        self.env.flush_all()
        for table in _TABLES:
            self.env.cr.execute(
                f"ALTER TABLE {table} ALTER COLUMN name TYPE jsonb"  # noqa: S608
                " USING jsonb_build_object('en_US', name)"
            )
        self.env.cr.execute(
            "UPDATE ir_model_fields SET translate = 'standard'"
            " WHERE model IN %s AND name = 'name'",
            (_MODELS,),
        )
        self.env.invalidate_all()

    def _script(self):
        """Return 1.0.242's pre-migrate, loaded as a module.

        :return: the script's module
        """
        spec = importlib.util.spec_from_file_location(
            _MIGRATION_LOGGER,
            f"{get_module_path('incubacloud')}/migrations/1.0.242/pre-migrate.py",
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def _migrate(self):
        """Run 1.0.242's pre-migrate, from 1.0.241, the only script it has."""
        self._script().migrate(self.env.cr, "19.0.1.0.241")
        self.env.invalidate_all()

    def _store(self, record, translations):
        """Write *translations* as *record*'s stored name, past the ORM.

        :param record: an instance, a server or a project
        :param dict translations: ``{lang: name}``
        """
        self.env.cr.execute(
            f"UPDATE {record._table} SET name = %s::jsonb WHERE id = %s",  # noqa: S608
            (json.dumps(translations), record.id),
        )

    def _types(self):
        """Return ``{table: data_type}`` of the three ``name`` columns."""
        self.env.cr.execute(
            """
            SELECT table_name, data_type FROM information_schema.columns
             WHERE table_name IN %s AND column_name = 'name'
            """,
            (_TABLES,),
        )
        return dict(self.env.cr.fetchall())

    def test_the_english_name_is_kept_and_a_different_one_named(self):
        """What the jobs read in English stays; a Spanish rename is logged."""
        self._store(self.instance, {"en_US": "nm-inst", "es_ES": "nm-nuevo"})
        self._store(self.host, {"en_US": "nm-host", "es_ES": "nm-host"})
        self._store(self.project, {"es_ES": "nm-solo"})
        with self.assertLogs(_MIGRATION_LOGGER, "WARNING") as logs:
            self._migrate()
        self.assertEqual(self._types(), dict.fromkeys(_TABLES, "character varying"))
        self.env.cr.execute(
            "SELECT model, translate FROM ir_model_fields"
            " WHERE model IN %s AND name = 'name'",
            (_MODELS,),
        )
        self.assertEqual(dict(self.env.cr.fetchall()), dict.fromkeys(_MODELS))
        self.assertEqual(self.instance.name, "nm-inst")
        self.assertEqual(self.host.name, "nm-host")
        self.assertEqual(self.project.name, "nm-solo")
        output = "\n".join(logs.output)
        self.assertIn(f"cloud_instance {self.instance.id} ", output)
        self.assertIn("'nm-nuevo'", output)
        self.assertNotIn(f"cloud_host {self.host.id} ", output)

    def test_two_instances_one_english_name_keep_one_each(self):
        """The one never renamed keeps the English name; the other takes
        the name its Spanish readers saw, which the index needs free."""
        renamed = self.other
        self._store(renamed, {"en_US": "nm-inst", "es_ES": "nm-visto"})
        self._store(self.instance, {"en_US": "nm-inst", "es_ES": "nm-inst"})
        with self.assertLogs(_MIGRATION_LOGGER, "WARNING") as logs:
            self._migrate()
        self.assertEqual(self.instance.name, "nm-inst")
        self.assertEqual(renamed.name, "nm-visto")
        self.assertIn(f"cloud_instance {renamed.id} ", "\n".join(logs.output))

    def test_a_second_run_changes_nothing(self):
        """Idempotent: the columns already text, it does nothing."""
        self._migrate()
        with self.assertNoLogs(_MIGRATION_LOGGER, "WARNING"):
            self._migrate()
        self.assertEqual(self._types(), dict.fromkeys(_TABLES, "character varying"))
        self.assertEqual(self.instance.name, "nm-inst")

    def test_the_pre_migrate_leaves_text_and_no_translated_field(self):
        """The columns become text in the pre-migrate itself, with the
        update that records 1.0.242: a cut later on leaves no ``jsonb``.
        The fields leave the registry's list of fields translated in the
        database, which Odoo reads when it sets the models up after it."""
        translated = {
            **{f"{model}.name": "standard" for model in _MODELS},
            "res.partner.name": "standard",
        }
        with patch.dict(self.registry._database_translated_fields, translated):
            self._migrate()
            left = dict(self.registry._database_translated_fields)
        self.assertEqual(self._types(), dict.fromkeys(_TABLES, "character varying"))
        self.assertEqual(left, {"res.partner.name": "standard"})
        self.assertEqual(self.instance.name, "nm-inst")

    def test_a_disagreement_is_logged_with_both_values_to_check(self):
        """The English name is kept, but a job a user started in Spanish
        may have read the other: both are named, to check by hand which
        remote directory exists."""
        self._store(self.instance, {"en_US": "nm-inst", "es_ES": "nm-nuevo"})
        with self.assertLogs(_MIGRATION_LOGGER, "WARNING") as logs:
            self._migrate()
        line = next(
            out for out in logs.output if f"cloud_instance {self.instance.id} " in out
        )
        self.assertIn("en_US 'nm-inst'", line)
        self.assertIn("es_ES 'nm-nuevo'", line)
        self.assertIn("remote directory", line)

    def test_an_instance_without_english_gives_way_to_one_with_it(self):
        """Its first name taken by one whose English name is that, it takes
        the suffix, written last: the index never sees two equal names."""
        self._store(self.instance, {"es_ES": "nm-a"})
        self._store(self.other, {"en_US": "nm-a"})
        with self.assertLogs(_MIGRATION_LOGGER, "WARNING"):
            self._migrate()
        self.assertEqual(self.other.name, "nm-a")
        self.assertEqual(self.instance.name, f"nm-a-{self.instance.id}")

    def test_the_suffix_skips_a_name_an_instance_already_has(self):
        """``<name>-<id>`` held by a later instance of the project: that
        one keeps it, and the clash takes another."""
        self._store(self.instance, {"en_US": "nm-inst"})
        self._store(self.other, {"en_US": "nm-inst", "es_ES": "nm-inst"})
        holder = self.third
        self._store(holder, {"en_US": f"nm-inst-{self.other.id}"})
        with self.assertLogs(_MIGRATION_LOGGER, "WARNING"):
            self._migrate()
        self.assertEqual(self.instance.name, "nm-inst")
        self.assertEqual(holder.name, f"nm-inst-{self.other.id}")
        self.assertNotIn(
            self.other.name, ("nm-inst", f"nm-inst-{self.other.id}"),
        )
        self.assertTrue(self.other.name.startswith("nm-inst-"))

    def _english(self):
        """Return the stored English names of the first two instances.

        The column still ``jsonb`` and the field no longer translated, the
        ORM would read the whole value: read in SQL.

        :rtype: tuple
        """
        self.env.cr.execute(
            "SELECT name->>'en_US' FROM cloud_instance WHERE id IN %s ORDER BY id",
            ((self.instance.id, self.other.id),),
        )
        return tuple(name for (name,) in self.env.cr.fetchall())

    def test_a_jsonb_value_that_is_not_an_object_becomes_one(self):
        """A bare ``"x"`` written by SQL has no ``en_US`` key: it is
        rewritten as ``{"en_US": "x"}``, so the conversion to text does
        not read NULL into the ``NOT NULL`` column."""
        self._store(self.instance, "nm-inst")
        self._migrate()
        self.assertEqual(self._types(), dict.fromkeys(_TABLES, "character varying"))
        self.assertEqual(self.instance.name, "nm-inst")

    def test_reducing_twice_on_jsonb_gives_the_same_names(self):
        """Reducing twice on ``jsonb``: the second reduction renames
        nothing more and logs nothing."""
        script = self._script()
        self._store(self.instance, {"en_US": "nm-inst"})
        self._store(self.other, {"en_US": "nm-inst", "es_ES": "nm-inst"})
        script._reduce(self.env.cr, "cloud_instance")
        first = self._english()
        with self.assertNoLogs(_MIGRATION_LOGGER, "WARNING"):
            script._reduce(self.env.cr, "cloud_instance")
        self.assertEqual(self._english(), first)
        self.assertEqual(first, ("nm-inst", f"nm-inst-{self.other.id}"))

    def test_a_column_left_jsonb_becomes_text_on_the_next_update(self):
        """A column ``jsonb`` whose field is no longer translated
        (``translate = NULL`` here): ``-u incubacloud`` sets the models'
        tables up, and Odoo turns such a column into text, the English
        value kept. A column left with ``'standard'`` recorded goes
        through the un-translation step of ``odoo/modules/loading.py``,
        which uses the same conversion function; this test does not run
        that step. The name field's own step of ``_auto_init``: the whole
        of it wants the queue of an update, which a test has not."""
        self._store(self.instance, {"en_US": "nm-inst", "es_ES": "nm-otro"})
        self.env.cr.execute(
            "UPDATE ir_model_fields SET translate = NULL"
            " WHERE model IN %s AND name = 'name'",
            (_MODELS,),
        )
        for model in _MODELS:
            records = self.env[model]
            records._fields["name"].update_db(
                records, sql.table_columns(self.env.cr, records._table),
            )
        self.env.invalidate_all()
        self.assertEqual(self._types(), dict.fromkeys(_TABLES, "character varying"))
        self.assertEqual(self.instance.name, "nm-inst")
        self.assertEqual(self.project.name, "nm-proj")
