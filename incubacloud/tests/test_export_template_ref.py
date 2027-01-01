"""The export test renders the template the panel deploys from.

``tests/shell/export_starts.bats`` renders the doodba template at the
version written in its fixture. When the panel's pin moves, that fixture
must move with it, or the test goes on proving a template no instance is
built from.
"""
import re

from odoo.addons.incubacloud.models._odoo_versions import VERSIONS
from odoo.tests.common import TransactionCase
from odoo.tools.misc import file_path


class TestExportTemplateRef(TransactionCase):

    def test_the_export_test_renders_the_pinned_template(self):
        with open(
            file_path("incubacloud/tests/shell/fixtures/doodba_template_ref"),
            encoding="utf-8",
        ) as fixture:
            rendered = fixture.read().strip()
        pinned = self.env["cloud.settings"].default_get(["copier_template_ref"])
        self.assertEqual(rendered, pinned["copier_template_ref"])

    def test_the_scripts_know_the_commit_of_the_pinned_template(self):
        """The default pin and every series' floor have their line.

        ``scripts/lib/template_pin.sh`` renders a release it lists from its
        commit; one it does not list, from wherever its tag points.
        """
        with open(
            file_path("incubacloud/scripts/lib/template_pin.sh"),
            encoding="utf-8",
        ) as library:
            known = dict(re.findall(
                r"^(v\d+(?:\.\d+)+) ([0-9a-f]{40})$", library.read(), re.MULTILINE,
            ))
        pinned = self.env["cloud.settings"].default_get(["copier_template_ref"])
        floors = {
            card["template_min"] for card in VERSIONS.values()
            if card["template_min"]
        }
        self.assertLessEqual({pinned["copier_template_ref"]} | floors, set(known))
