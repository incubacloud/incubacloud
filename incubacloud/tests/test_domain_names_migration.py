"""The update to 1.0.267 keeps the stored domains as they are served."""
import importlib.util
import os

from odoo.modules.module import get_module_path
from odoo.tests.common import TransactionCase

VERSION = "1.0.267"


def _load_migration():
    """Import the version's end-migrate script as a module."""
    path = os.path.join(
        get_module_path("incubacloud"), "migrations", VERSION,
        "end-domain-names.py",
    )
    spec = importlib.util.spec_from_file_location("ic_end_domain_names", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestTheUpdateNormalisesTheDomains(TransactionCase):

    def setUp(self):
        """Create three instances, each with one domain."""
        super().setUp()
        project = self.env["cloud.project"].create({"name": "dnm"})
        self.instances = self.env["cloud.instance"].create([
            {
                "name": name, "project_id": project.id, "environment": "staging",
                "domain_ids": [(0, 0, {"hostname": f"{name}.example.com"})],
            }
            for name in ("dnm-a", "dnm-b", "dnm-c")
        ])
        self.a, self.b, self.c = self.instances.domain_ids

    def _store(self, row, hostname, redirect_to=None):
        """Write a domain the way an earlier version kept it: as typed."""
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE cloud_instance_domain SET hostname = %s, redirect_to = %s"
            " WHERE id = %s", (hostname, redirect_to, row.id),
        )
        self.env.cr.execute(
            "UPDATE cloud_instance SET domain = %s WHERE id = %s",
            (hostname, row.instance_id.id),
        )
        self.env.invalidate_all()

    def _migrate(self, version="1.0.266"):
        """Run the migration and read everything again."""
        self.env.flush_all()
        _load_migration().migrate(self.env.cr, version)
        self.env.invalidate_all()

    def _alerts(self):
        """The open alerts about a domain several instances hold."""
        return self.env["cloud.alert"].search([
            ("code", "=", "domain_shared"), ("state", "=", "active"),
        ])

    def test_the_stored_names_are_normalised(self):
        self._store(self.a, " Shop.Example.com", "WWW.Example.com ")
        self._migrate()
        self.assertEqual(self.a.hostname, "shop.example.com")
        self.assertEqual(self.a.redirect_to, "www.example.com")
        self.assertEqual(self.a.instance_id.domain, "shop.example.com")
        self.assertEqual(self.b.hostname, "dnm-b.example.com")
        self.assertFalse(self._alerts())

    def test_two_that_end_alike_are_both_kept_and_told(self):
        self._store(self.a, "shop.example.com")
        self._store(self.b, "Shop.example.com")
        self._migrate()
        self.assertEqual(
            (self.a | self.b).mapped("hostname"), ["shop.example.com"] * 2,
        )
        alert = self._alerts()
        self.assertEqual(len(alert), 1)
        for text in ("shop.example.com", "dnm / dnm-a", "dnm / dnm-b"):
            self.assertIn(text, alert.message)
        self.assertNotIn("dnm-c", alert.message)
        # It names instances of several projects: for who sees them all.
        self.assertFalse(alert.instance_id | alert.project_id.instance_ids)
        self._migrate()
        self.assertEqual(self._alerts(), alert)

    def test_one_instance_with_a_name_twice_raises_no_alert(self):
        """Its requests reach it whichever of its rows serves them."""
        again = self.a.copy({"hostname": "again.example.com"})
        self._store(self.a, "shop.example.com")
        self._store(again, "Shop.example.com")
        self._migrate()
        self.assertEqual(
            (self.a | again).mapped("hostname"), ["shop.example.com"] * 2,
        )
        self.assertFalse(self._alerts())

    def test_an_archived_instance_holds_no_name(self):
        self._store(self.a, "shop.example.com")
        self._store(self.b, "Shop.example.com")
        self.b.instance_id.active = False
        self._migrate()
        self.assertEqual(self.b.hostname, "shop.example.com")
        self.assertFalse(self._alerts())

    def test_an_instance_with_a_shared_name_still_saves(self):
        """A form sends every domain back: an unchanged one is not judged."""
        self._store(self.a, "shop.example.com")
        self._store(self.b, "Shop.example.com")
        self._migrate()
        self.a.write({"hostname": "Shop.example.com", "redirect_to": False})
        self.assertEqual(self.a.hostname, "shop.example.com")

    def test_a_new_installation_changes_nothing(self):
        self._store(self.a, "Shop.example.com")
        self._migrate(version=None)
        self.assertEqual(self.a.hostname, "Shop.example.com")
