"""Each instance encrypts its backups with a passphrase of its own.

The duplicity passphrase was the destination's: every instance that backed
up to one shared it (``planes-mejoras/plan-frase-copia-por-instancia.md``).
It is now ``cloud.instance.backup_passphrase``: born with the instance,
written by the platform alone, read by no page, route nor RPC, and given to
the instance's server by ``cloud.backup.backend._secrets_for_server``. The
1.0.243 update seeds each instance with its destination's, archived ones
included, so no chain breaks; an import takes its host's; a neutralized
copy gets new ones before its first job.
"""
import importlib.util

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, new_test_user, tagged
from odoo.tools import SQL
from odoo.tools.misc import file_path

from odoo.addons.incubacloud.controllers._data_load._helpers import _SECRET_FIELDS
from odoo.addons.incubacloud.controllers._data_load._routes_backends import (
    BackendsMixin,
)
from odoo.addons.incubacloud.models._backup_dst import compose_env_breaks
from odoo.addons.incubacloud.models.password_utils import decrypt_value

from . import test_backup_dst_shell as _shell
from .test_cloud_job import _ensure_job_type


def _raw(env, inst):
    """The stored ``backup_passphrase`` column of *inst*, as the database holds it.

    :rtype: str | None
    """
    env.flush_all()
    env.cr.execute(
        "SELECT backup_passphrase FROM cloud_instance WHERE id = %s", (inst.id,),
    )
    return env.cr.fetchone()[0]


def _clear(env, *instances):
    """Empty the instances' passphrases in SQL, as before 1.0.243 or a neutralization."""
    env.flush_all()
    env.cr.execute(SQL(
        "UPDATE cloud_instance SET backup_passphrase = NULL WHERE id IN %s",
        tuple(inst.id for inst in instances),
    ))
    env.invalidate_all()


class _PassphraseCase(TransactionCase):

    def setUp(self):
        super().setUp()
        self.ICP = self.env["ir.config_parameter"].sudo()
        self.ICP.set_param("incubacloud.backup_backend_id", "0")
        self.host = self.env["cloud.host"].create({
            "name": "pp-host", "ip_address": "192.0.2.143", "user": "ubuntu",
            "wildcard_domain": "pp143.example.com",
        })
        self.backend = self.env["cloud.backup.backend"].create({
            "name": "pp-s3", "backend_type": "s3", "s3_bucket": "pp-bucket",
            "s3_endpoint_url": "https://s3.example.net",
            "s3_access_key_id": "AKPP", "s3_secret_access_key": "sk-pp",
        })

    def _instance(self, name, backend=None, project_backend=None, **vals):
        """Create a production in a project of its own.

        :param str name: its name and its project's folder
        :param backend: its own ``cloud.backup.backend``
        :param project_backend: its project's
        :rtype: cloud.instance
        """
        project = self.env["cloud.project"].create({
            "name": f"PP {name}", "remote_folder": name,
            "backup_backend_id": project_backend.id if project_backend else False,
        })
        return self.env["cloud.instance"].create({
            "name": name, "project_id": project.id, "environment": "production",
            "host_id": self.host.id,
            "backup_backend_id": backend.id if backend else False,
            **vals,
        })


# post_install: it creates users, whose partners other modules extend with
# required columns.
@tagged("post_install", "-at_install")
class TestEachInstanceHasItsOwn(_PassphraseCase):

    def test_every_instance_is_born_with_one_compose_reads_as_written(self):
        """With a destination or without, production or staging."""
        for inst in (
            self._instance("ppa", backend=self.backend),
            self._instance("ppb"),
            self._instance("ppc", environment="staging"),
        ):
            with self.subTest(inst=inst.name):
                phrase = inst.sudo().backup_passphrase
                self.assertGreaterEqual(len(phrase), 20)
                self.assertFalse(compose_env_breaks(phrase))

    def test_two_instances_of_one_destination_encrypt_with_their_own(self):
        """Each server is given its instance's, in backup.env and the answers."""
        one = self._instance("ppone", backend=self.backend)
        two = self._instance("pptwo", backend=self.backend)
        self.assertNotEqual(one.sudo().backup_passphrase, two.sudo().backup_passphrase)
        for inst in (one, two):
            with self.subTest(inst=inst.name):
                phrase = inst.sudo().backup_passphrase
                self.assertEqual(
                    self.backend._secrets_for_server(inst).passphrase, phrase,
                )
                self.assertIn(f"PASSPHRASE={phrase}\n", inst._backup_env_content())
                self.assertEqual(
                    inst._render_copier_answers()["backup_passphrase"], phrase,
                )

    def test_an_instance_that_backs_up_without_one_is_not_written_an_empty_one(self):
        """backup.env refuses to name an empty PASSPHRASE; without copies it is None."""
        backed = self._instance("ppempty", backend=self.backend)
        _clear(self.env, backed)
        with self.assertRaises(UserError) as caught:
            backed._backup_env_content()
        self.assertIn("ppempty", str(caught.exception))
        # The same instance, given one, is written as before.
        backed.sudo().backup_passphrase = "a-passphrase-of-its-own-1"
        self.assertIn("PASSPHRASE=a-passphrase-of-its-own-1\n", backed._backup_env_content())
        # Without copies there is no file to write and nothing to refuse.
        plain = self._instance("ppnone")
        _clear(self.env, plain)
        self.assertIsNone(plain._backup_env_content())

    def test_a_copy_of_the_record_does_not_carry_it(self):
        """A clone, a staging made from production: a new record, a new one."""
        self.assertFalse(self.env["cloud.instance"]._fields["backup_passphrase"].copy)
        self.assertFalse(
            self.env["cloud.instance"]._fields["backup_prev_passphrase"].copy,
        )

    def test_nobody_writes_it_but_the_platform(self):
        """Not an administrator of the panel either: it is generated."""
        inst = self._instance("ppw", backend=self.backend)
        manager = new_test_user(
            self.env, login="pp-manager",
            groups="base.group_user,incubacloud.group_cloud_manager",
        )
        for field in ("backup_passphrase", "backup_prev_passphrase"):
            with self.subTest(field=field), self.assertRaises(AccessError):
                inst.with_user(manager).write({field: "chosen-by-hand-1234"})
        with self.assertRaises(AccessError):
            self.env["cloud.instance"].with_user(manager).create({
                "name": "ppnew", "project_id": inst.project_id.id,
                "environment": "staging", "backup_passphrase": "chosen-by-hand-1234",
            })

    def test_nobody_reads_it_through_rpc(self):
        """Not an administrator of the panel: only the platform reads it."""
        inst = self._instance("ppr", backend=self.backend)
        manager = new_test_user(
            self.env, login="pp-reader",
            groups="base.group_user,incubacloud.group_cloud_manager",
        )
        with self.assertRaises(AccessError):
            inst.with_user(manager).read(["backup_passphrase"])
        self.assertNotIn(
            "backup_passphrase",
            self.env["cloud.instance"].with_user(manager).fields_get(),
        )

    def test_the_destination_neither_generates_nor_takes_one(self):
        """No field on its page, its route nor the secret endpoint."""
        self.assertFalse(self.backend.sudo().passphrase)
        self.assertNotIn("passphrase", BackendsMixin._BACKUP_BACKEND_ALLOWED)
        self.assertNotIn("passphrase", _SECRET_FIELDS["cloud.backup.backend"])
        self.assertNotIn("backup_passphrase", _SECRET_FIELDS["cloud.instance"])
        self.assertEqual(self.backend._fields["passphrase"].groups, "base.group_system")

    def test_the_destination_s_old_passphrase_reaches_no_server(self):
        """Kept one version as the seeding's fallback, read by nothing."""
        self.env.cr.execute(
            "UPDATE cloud_backup_backend SET passphrase = %s WHERE id = %s",
            ("the-old-shared-one", self.backend.id),
        )
        self.env.invalidate_all()
        inst = self._instance("ppold", backend=self.backend)
        self.assertNotIn("the-old-shared-one", inst._backup_env_content())
        self.assertNotEqual(
            self.backend._secrets_for_server(inst).passphrase, "the-old-shared-one",
        )


class TestTheSeedingOf1243(_PassphraseCase):
    """Each instance gets its destination's: no chain breaks, nothing to rebuild."""

    def setUp(self):
        super().setUp()
        spec = importlib.util.spec_from_file_location(
            "post_migrate_1_0_243",
            file_path("incubacloud/migrations/1.0.243/post-migrate.py"),
        )
        self.migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.migration)
        self.other = self.env["cloud.backup.backend"].create({
            "name": "pp-other", "backend_type": "s3", "s3_bucket": "pp-other",
        })
        self.global_backend = self.env["cloud.backup.backend"].create({
            "name": "pp-global", "backend_type": "s3", "s3_bucket": "pp-global",
        })
        self.bare = self.env["cloud.backup.backend"].create({
            "name": "pp-bare", "backend_type": "s3", "s3_bucket": "pp-bare",
        })
        # As before 1.0.243: the destinations hold the passphrases, written
        # encrypted as the ORM did.
        for backend, phrase in (
            (self.backend, "pp-own-destination"),
            (self.other, "pp-project-destination"),
            (self.global_backend, "pp-global-destination"),
        ):
            backend.sudo().write({"passphrase": phrase})
        self.ICP.set_param("incubacloud.backup_backend_id", str(self.global_backend.id))

    def _raw_backend(self, backend):
        self.env.flush_all()
        self.env.cr.execute(
            "SELECT passphrase FROM cloud_backup_backend WHERE id = %s", (backend.id,),
        )
        return self.env.cr.fetchone()[0]

    def test_each_gets_the_one_of_the_destination_it_resolves_to(self):
        own = self._instance("ppown", backend=self.backend)
        by_project = self._instance("ppproj", project_backend=self.other)
        by_global = self._instance("ppglob")
        archived = self._instance("pparch", backend=self.backend)
        archived.sudo().active = False
        _clear(self.env, own, by_project, by_global, archived)
        copied, generated = self.migration.seed_backup_passphrases(self.env.cr)
        self.env.invalidate_all()
        self.assertGreaterEqual(copied, 4)
        for inst, backend in (
            (own, self.backend), (by_project, self.other),
            (by_global, self.global_backend), (archived, self.backend),
        ):
            with self.subTest(inst=inst.name):
                # The value as stored: the same ciphertext, the same key.
                self.assertEqual(_raw(self.env, inst), self._raw_backend(backend))
                self.assertEqual(
                    inst.sudo().backup_passphrase, backend.sudo().passphrase,
                )

    def test_one_without_a_destination_s_passphrase_gets_a_new_one(self):
        """No destination, or one without a passphrase (a neutralized copy's)."""
        self.ICP.set_param("incubacloud.backup_backend_id", "0")
        lone = self._instance("pplone")
        bare = self._instance("ppbare", backend=self.bare)
        _clear(self.env, lone, bare)
        self.migration.seed_backup_passphrases(self.env.cr)
        self.env.invalidate_all()
        for inst in (lone, bare):
            with self.subTest(inst=inst.name):
                phrase = inst.sudo().backup_passphrase
                self.assertGreaterEqual(len(phrase), 20)
                self.assertTrue(_raw(self.env, inst).startswith("enc:"))
                self.assertEqual(decrypt_value(_raw(self.env, inst), self.env), phrase)
        self.assertNotEqual(
            lone.sudo().backup_passphrase, bare.sudo().backup_passphrase,
        )

    def test_the_last_build_s_keys_still_read_as_applied(self):
        """No «undeployed changes», no rebuild: backup.env does not change."""
        inst = self._instance("ppsnap", backend=self.backend)
        # Its last build wrote the destination's passphrase.
        inst.sudo().backup_passphrase = "pp-own-destination"
        inst.sudo().applied_config_snapshot = {
            "answers": inst._render_copier_answers(),
        }
        content = inst._backup_env_content()
        _clear(self.env, inst)
        self.migration.seed_backup_passphrases(self.env.cr)
        self.env.invalidate_all()
        self.assertTrue(inst._backup_keys_applied())
        self.assertEqual(inst._backup_env_content(), content)

    def test_one_that_has_one_keeps_it_and_a_second_run_changes_nothing(self):
        inst = self._instance("ppkeep", backend=self.backend)
        cleared = self._instance("ppagain", backend=self.backend)
        kept = _raw(self.env, inst)
        _clear(self.env, cleared)
        self.migration.migrate(self.env.cr, "19.0.1.0.242")
        seeded = _raw(self.env, cleared)
        self.migration.migrate(self.env.cr, "19.0.1.0.242")
        self.assertEqual(_raw(self.env, inst), kept)
        self.assertEqual(_raw(self.env, cleared), seeded)
        self.assertEqual(seeded, self._raw_backend(self.backend))

    def test_a_new_install_seeds_nothing(self):
        inst = self._instance("ppfresh", backend=self.backend)
        _clear(self.env, inst)
        self.migration.migrate(self.env.cr, None)
        self.assertIsNone(_raw(self.env, inst))


class TestTheSeedingOnThisDatabasesInstances(TransactionCase):
    """1.0.243's seeding over every instance the database holds.

    On the suites' copy of production's panel, its real instances: archived
    ones, ones on their project's or the global destination, ones without.
    Each destination is given a passphrase of its own first, as before the
    update (the copy's are cleared by its neutralization).
    """

    def test_each_instance_gets_its_destination_s_or_a_new_one(self):
        spec = importlib.util.spec_from_file_location(
            "post_migrate_1_0_243_db",
            file_path("incubacloud/migrations/1.0.243/post-migrate.py"),
        )
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        cr = self.env.cr
        self.env.flush_all()
        cr.execute("UPDATE cloud_backup_backend SET passphrase = 'pp-mark-' || id")
        cr.execute("UPDATE cloud_instance SET backup_passphrase = NULL")
        self.env.invalidate_all()
        migration.seed_backup_passphrases(cr)
        cr.execute("SELECT value FROM ir_config_parameter WHERE key = %s",
                   ("incubacloud.backup_backend_id",))
        row = cr.fetchone()
        global_id = int(row[0]) if row and (row[0] or "").isdigit() else 0
        cr.execute("SELECT id FROM cloud_backup_backend")
        backends = {backend_id for (backend_id,) in cr.fetchall()}
        cr.execute(
            "SELECT i.id, i.backup_backend_id, p.backup_backend_id,"
            " i.backup_passphrase FROM cloud_instance i"
            " LEFT JOIN cloud_project p ON p.id = i.project_id"
        )
        rows = cr.fetchall()
        wrong = []
        for inst_id, own, by_project, stored in rows:
            resolved = own or by_project or (global_id if global_id in backends else None)
            expected = f"pp-mark-{resolved}" if resolved else None
            if not stored or (expected and stored != expected) or (
                not expected and stored.startswith("pp-mark-")
            ):
                wrong.append(inst_id)
        self.assertEqual(wrong, [], f"of {len(rows)} instances")

class TestANeutralizedCopyGetsOneBeforeItsFirstJob(_PassphraseCase):
    """Cleared by the neutralization; never generated by an executor."""

    def test_an_instance_without_one_gets_one_and_one_with_one_keeps_it(self):
        empty = self._instance("ppempty", backend=self.backend)
        full = self._instance("ppfull", backend=self.backend)
        kept = full.sudo().backup_passphrase
        _clear(self.env, empty)
        (empty | full)._backup_ensure_passphrase()
        self.assertGreaterEqual(len(empty.sudo().backup_passphrase), 20)
        self.assertEqual(full.sudo().backup_passphrase, kept)

    def test_one_the_key_cannot_open_is_not_replaced(self):
        """The build that reads it reports it; another would break its chain."""
        inst = self._instance("ppgarbage", backend=self.backend)
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE cloud_instance SET backup_passphrase = 'enc:garbage' WHERE id = %s",
            (inst.id,),
        )
        self.env.invalidate_all()
        inst._backup_ensure_passphrase()
        self.assertEqual(_raw(self.env, inst), "enc:garbage")

    def test_queuing_a_job_gives_it_one(self):
        """``enqueue`` and ``enqueue_chain``, before the job exists."""
        self.registry_enter_test_mode()
        _ensure_job_type(self.env, "test_pp_jt")
        one = self._instance("ppjob", backend=self.backend)
        two = self._instance("ppchain", backend=self.backend)
        # A job runs on each: what is queued waits behind it.
        running = self.env["cloud.job.type"].search([("code", "=", "test_pp_jt")])
        for inst in (one, two):
            self.env["cloud.job"].create({
                "host_id": self.host.id, "job_type_id": running.id,
                "instance_id": inst.id, "name": "Running", "state": "started",
            })
        _clear(self.env, one, two)
        self.env["cloud.job"].enqueue(self.host.id, one.id, "test_pp_jt")
        self.env["cloud.job"].enqueue_chain([{
            "host_id": self.host.id, "instance_id": two.id,
            "job_type_code": "test_pp_jt", "payload": {},
        }])
        for inst in (one, two):
            with self.subTest(inst=inst.name):
                self.assertTrue(_raw(self.env, inst))


class TestAnImportTakesItsHostsPassphrase(_shell._BackupDstCase):
    """The one way a passphrase the panel did not generate reaches an instance."""

    _import = _shell.TestAnImportWithABackupValueRefused._import

    def test_it_is_the_instance_s_with_a_new_destination(self):
        answer = self._import(
            {"backup_dst": "boto3+s3://bd-import/backups/bd-proj/bd-imported"},
            "AWS_ACCESS_KEY_ID=AKIAIMPORT\nAWS_SECRET_ACCESS_KEY=bd\n"
            "PASSPHRASE=the-host-s-phrase\n",
        )
        self.assertTrue(answer["ok"], answer)
        instance = self.env["cloud.instance"].browse(answer["instance_id"])
        self.assertEqual(instance.sudo().backup_passphrase, "the-host-s-phrase")
        self.assertFalse(instance.backup_backend_id.sudo().passphrase)

    def test_it_is_the_instance_s_with_a_destination_of_that_name_already(self):
        """It was dropped then, and the next rebuild wrote another one."""
        existing = self.env["cloud.backup.backend"].create({
            "name": "S3 bd-imp", "backend_type": "s3", "s3_bucket": "bd-import",
        })
        answer = self._import(
            {"backup_dst": "boto3+s3://bd-import/backups/bd-proj/bd-imported"},
            "AWS_ACCESS_KEY_ID=AKIAIMPORT\nAWS_SECRET_ACCESS_KEY=bd\n"
            "PASSPHRASE=the-host-s-phrase\n",
        )
        self.assertTrue(answer["ok"], answer)
        self.assertFalse([w for w in answer["warnings"] if "passphrase" in w])
        instance = self.env["cloud.instance"].browse(answer["instance_id"])
        self.assertEqual(instance.backup_backend_id, existing)
        self.assertEqual(instance.sudo().backup_passphrase, "the-host-s-phrase")
        self.assertIn("PASSPHRASE=the-host-s-phrase\n", instance._backup_env_content())

    def test_one_compose_would_read_otherwise_is_left_out_and_told(self):
        answer = self._import(
            {"backup_dst": "boto3+s3://bd-import/backups/bd-proj/bd-imported"},
            "AWS_ACCESS_KEY_ID=AKIAIMPORT\nAWS_SECRET_ACCESS_KEY=bd\n"
            "PASSPHRASE=pass$word\n",
        )
        self.assertTrue(answer["ok"], answer)
        instance = self.env["cloud.instance"].browse(answer["instance_id"])
        phrase = instance.sudo().backup_passphrase
        self.assertNotEqual(phrase, "pass$word")
        self.assertFalse(compose_env_breaks(phrase))
        self.assertEqual(len(answer["warnings"]), 1)
        self.assertIn("passphrase of backup.env was not imported", answer["warnings"][0])
        self.assertNotIn("pass$word", answer["warnings"][0])

    def test_without_one_the_instance_keeps_the_one_it_was_born_with(self):
        answer = self._import(
            {"backup_dst": "boto3+s3://bd-import/backups/bd-proj/bd-imported"},
            "AWS_ACCESS_KEY_ID=AKIAIMPORT\nAWS_SECRET_ACCESS_KEY=bd\n",
        )
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["warnings"], [])
        instance = self.env["cloud.instance"].browse(answer["instance_id"])
        self.assertGreaterEqual(len(instance.sudo().backup_passphrase), 20)
