"""The methods only the panel's own code calls are marked as such."""

from odoo.tests import HttpCase, tagged

from odoo.addons.incubacloud.tests._access import AskedByEachRole


@tagged("post_install", "-at_install")
class TestInternalMethods(AskedByEachRole, HttpCase):
    """Asked through the web client's route, by a user of each kind."""
