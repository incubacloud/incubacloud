"""A deployed instance keeps its name, its project and its folder.

Its directory on the server is ``~/<project folder>/<name>`` and nothing
moves it there. The form locks the name, but the route and the agents'
``update_instance`` took it: the panel then looked for the instance where
it was not, and its delete, finding nothing to stop, dropped the record
with the stack still running (review of 30-dec-2026).

Nor does its database change: Odoo's series, the major, the name, the user
and the password its data was made with. Another one saved in the panel changed
nothing on the server, and the next rebuild asked for a database that is
not there.
"""
from unittest.mock import MagicMock, patch

from odoo.exceptions import UserError
from odoo.http import Request
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.incubacloud.controllers import data_load
from odoo.addons.incubacloud.controllers._data_load import _routes_crud
from odoo.addons.incubacloud.models import encrypted_char

_REFUSED = "cannot change"


@tagged("post_install", "-at_install")
class TestADeployedInstanceKeepsItsDirectory(TransactionCase):

    def setUp(self):
        """A project with a deployed instance and a draft one, and another."""
        super().setUp()
        self.project = self.env["cloud.project"].create(
            {"name": "Kept Dir", "remote_folder": "keptdir"},
        )
        self.other = self.env["cloud.project"].create(
            {"name": "Other Dir", "remote_folder": "otherdir"},
        )
        self.host, self.second = self.env["cloud.host"].create([{
            "name": name, "ip_address": ip, "user": "root",
            "wildcard_domain": f"{name}.example.com",
        } for name, ip in (("kd-a", "10.0.15.1"), ("kd-b", "10.0.15.2"))])
        self.deployed = self._instance("kd-live", state="deployed")
        self.draft = self._instance("kd-draft")

    def _instance(self, name, **vals):
        """Create a staging instance of the project on the first server."""
        return self.env["cloud.instance"].create({
            "name": name, "project_id": self.project.id,
            "host_id": self.host.id, "environment": "staging",
        } | vals)

    def _save(self, instance, vals):
        """Save *vals* as the instance's form and the agents do."""
        request = MagicMock(spec=Request)
        request.env = self.env
        with (
            patch.object(data_load, "request", request),
            patch.object(_routes_crud, "request", request),
        ):
            return data_load.CloudDataLoadController().cloud_save_instance(
                instance.id, vals,
            )

    def test_the_route_refuses_another_name_and_writes_nothing(self):
        before = self.deployed.odoo_conf
        answer = self._save(
            self.deployed, {"name": "kd-renamed", "odoo_conf": "[options]"},
        )
        self.assertFalse(answer["ok"])
        self.assertIn(_REFUSED, answer["error"])
        self.assertEqual(self.deployed.name, "kd-live")
        self.assertEqual(self.deployed.odoo_conf, before)

    def test_a_save_that_sends_the_name_back_is_a_save(self):
        answer = self._save(
            self.deployed, {"name": "kd-live", "auto_rebuild": True},
        )
        self.assertTrue(answer["ok"], answer)
        self.assertTrue(self.deployed.auto_rebuild)

    def test_no_write_moves_it_whoever_writes(self):
        directory = self.deployed.get_remote_dir()
        for writer in (self.deployed, self.deployed.sudo()):
            for vals in (
                {"name": "kd-renamed"},
                {"project_id": self.other.id},
                {"project_id": False},
                {"custom_remote_dir": "~/elsewhere/kd-live"},
            ):
                with self.subTest(vals=vals, su=writer.env.su), \
                        self.assertRaisesRegex(UserError, _REFUSED):
                    writer.write(vals)
        self.assertEqual(self.deployed.get_remote_dir(), directory)

    def test_it_is_kept_from_the_deploy_to_the_end_of_the_delete(self):
        """From when the deploy writes the directory until it is gone."""
        self.draft._transition("deploying")
        with self.assertRaisesRegex(UserError, _REFUSED):
            self.draft.write({"name": "kd-renamed"})
        self.deployed._transition("deleting")
        with self.assertRaisesRegex(UserError, _REFUSED):
            self.deployed.write({"name": "kd-renamed"})
        self.deployed._transition("draft")
        self.deployed.write({"name": "kd-renamed"})

    def test_a_draft_is_renamed_and_moved_as_before(self):
        self.draft.write({"name": "kd-renamed", "project_id": self.other.id})
        self.assertEqual(self.draft.get_remote_dir(), "~/otherdir/kd-renamed")

    def test_a_move_to_another_server_is_not_a_rename(self):
        self.deployed.write({"host_id": self.second.id})
        self.assertEqual(self.deployed.host_id, self.second)

    def test_the_platform_hands_over_one_with_its_directory_pinned(self):
        """Built ahead in a project of its own, it goes to its owner's; a
        person's write does not, and its name stays."""
        pinned = self._instance(
            "kd-ahead", state="deployed", custom_remote_dir="~/ahead/kd-ahead",
        )
        manager = self.env["res.users"].create({
            "name": "KD", "login": "kd-manager", "email": "kd@example.com",
            "group_ids": [(4, self.env.ref("incubacloud.group_cloud_manager").id)],
        })
        with self.assertRaisesRegex(UserError, _REFUSED):
            pinned.with_user(manager).write({"project_id": self.other.id})
        pinned.sudo().write({"project_id": self.other.id})
        self.assertEqual(pinned.get_remote_dir(), "~/ahead/kd-ahead")
        with self.assertRaisesRegex(UserError, _REFUSED):
            pinned.sudo().write({"name": "kd-renamed"})

    def test_the_project_s_folder_is_kept_while_one_is_deployed(self):
        with self.assertRaisesRegex(UserError, "kd-live"):
            self.project.write({"remote_folder": "newdir"})
        with self.assertRaisesRegex(UserError, "kd-live"):
            self.project.sudo().write({"remote_folder": "newdir"})
        # Its name is only what is read: it changes, the folder does not.
        self.project.write({"name": "Kept Dir renamed", "remote_folder": "keptdir"})
        self.assertEqual(self.project.remote_folder, "keptdir")

    def test_the_folder_changes_with_nothing_deployed_in_it(self):
        self.deployed._transition("deleting")
        self.deployed._transition("draft")
        self._instance(
            "kd-pinned", state="deployed", custom_remote_dir="~/its/own",
        )
        self.project.write({"remote_folder": "newdir"})
        self.assertEqual(self.draft.get_remote_dir(), "~/newdir/kd-draft")

    def test_a_project_without_a_folder_does_not_take_one_by_its_rename(self):
        """Its instances are in the default folder: they would be lost."""
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE cloud_project SET remote_folder = NULL WHERE id = %s",
            (self.project.id,),
        )
        self.env.invalidate_all()
        self.assertEqual(self.deployed.get_remote_dir(), "~/instances/kd-live")
        with self.assertRaisesRegex(UserError, "kd-live"):
            self.project.write({"name": "Renamed"})


#: Another value for the series and for each setting of the database.
_OTHER_DATABASE = {
    "odoo_version": "18.0",
    "postgres_version": "16",
    "postgres_dbname": "other",
    "postgres_username": "other",
    "postgres_password": "synthetic-other",
}


@tagged("post_install", "-at_install")
class TestADeployedInstanceKeepsItsDatabase(TransactionCase):

    def setUp(self):
        """A deployed instance with a known database, and a draft one."""
        super().setUp()
        project = self.env["cloud.project"].create(
            {"name": "Kept Db", "remote_folder": "keptdb"},
        )
        host = self.env["cloud.host"].create({
            "name": "kdb", "ip_address": "10.0.15.3", "user": "root",
            "wildcard_domain": "kdb.example.com",
        })
        common = {
            "project_id": project.id, "host_id": host.id,
            "environment": "staging", "odoo_version": "19.0",
            "postgres_version": "17", "postgres_password": "synthetic-first",
        }
        self.deployed = self.env["cloud.instance"].create(
            {"name": "kdb-live", "state": "deployed", **common},
        )
        self.draft = self.env["cloud.instance"].create(
            {"name": "kdb-draft", **common},
        )

    _save = TestADeployedInstanceKeepsItsDirectory._save

    def _database(self, instance):
        """Return the instance's series and database settings, by name."""
        return {name: instance[name] for name in _OTHER_DATABASE}

    def _saved_before(self, **values):
        """Save *values* past the rule, as a version before it let anyone."""
        self.env.flush_all()
        with patch.object(
            type(self.deployed), "_deployed_change_refusal",
            autospec=True, return_value=None,
        ):
            self.deployed.write(values)

    def test_no_write_changes_it_whoever_writes(self):
        before = self._database(self.deployed)
        for writer in (self.deployed, self.deployed.sudo()):
            for name, value in _OTHER_DATABASE.items():
                with self.subTest(field=name, su=writer.env.su), \
                        self.assertRaisesRegex(UserError, _REFUSED):
                    writer.write({name: value})
        self.assertEqual(self._database(self.deployed), before)

    def test_the_route_refuses_it_and_writes_nothing(self):
        before = self._database(self.deployed)
        conf = self.deployed.odoo_conf
        for name, value in _OTHER_DATABASE.items():
            with self.subTest(field=name):
                answer = self._save(
                    self.deployed, {name: value, "odoo_conf": "[options]"},
                )
                self.assertFalse(answer["ok"])
                self.assertIn(_REFUSED, answer["error"])
        self.assertEqual(self._database(self.deployed), before)
        self.assertEqual(self.deployed.odoo_conf, conf)

    def test_a_form_that_sends_it_back_is_saved(self):
        """The password travels empty, which keeps the stored one, and the
        series may come as a number."""
        before = self._database(self.deployed)
        answer = self._save(self.deployed, before | {
            "odoo_version": 19, "postgres_password": "", "auto_rebuild": True,
        })
        self.assertTrue(answer["ok"], answer)
        self.assertTrue(self.deployed.auto_rebuild)
        self.assertEqual(self._database(self.deployed), before)

    def test_what_a_setting_left_empty_stands_for_is_no_change(self):
        """The form shows 17 for a major never stored, and sends it back."""
        self._saved_before(
            postgres_version=False, postgres_dbname=False, postgres_username=False,
        )
        self.deployed.write({
            "postgres_version": "17", "postgres_dbname": "",
            "postgres_username": "odoo",
        })
        with self.assertRaisesRegex(UserError, _REFUSED):
            self.deployed.write({"postgres_version": "16"})

    def test_a_draft_chooses_it(self):
        self.draft.write(_OTHER_DATABASE.copy())
        self.assertEqual(self._database(self.draft), _OTHER_DATABASE)

    def test_one_changed_before_the_rule_goes_back_to_what_is_deployed(self):
        """And to nothing else: what the server has is the last deploy's."""
        self.deployed.sudo().write(self.deployed._applied_config_vals())
        deployed = self._database(self.deployed)
        self._saved_before(**_OTHER_DATABASE)
        for name in deployed:
            with self.subTest(field=name):
                with self.assertRaisesRegex(UserError, _REFUSED):
                    self.deployed.write({name: "15"})
                self.deployed.write({name: deployed[name]})
        self.assertEqual(self._database(self.deployed), deployed)

    def test_a_password_that_cannot_be_read_is_set_again(self):
        """Its key is lost: the panel's alert asks for the value anew."""
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE cloud_instance SET postgres_password = %s WHERE id = %s",
            ("enc:not-readable", self.deployed.id),
        )
        self.env.invalidate_all()
        with patch.object(encrypted_char, "_alert_unreadable", autospec=True):
            self.deployed.write({"postgres_password": "synthetic-first"})
        self.assertEqual(self.deployed.postgres_password, "synthetic-first")
