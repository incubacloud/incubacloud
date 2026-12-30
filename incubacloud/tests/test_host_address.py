"""A host's address is one SSH could reach: an IP address or a host name.

The panel took any text, and a customer registered a server at
``232.123.321.22``, which reads as an IPv4 address and is not one: its
setup then failed asking to trust an SSH key no such host could have
(2026-10-09).
"""
from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase

from odoo.addons.incubacloud.net.hostname import is_host_address

#: The address of a host stored before the zone of an address was refused.
OLD_ADDRESS = "fe80::1%eth0"


class TestHostAddress(TransactionCase):

    def _host(self, address):
        """Create a host at *address*."""
        return self.env["cloud.host"].create({
            "name": f"addr-{address}",
            "ip_address": address,
            "user": "root",
            "wildcard_domain": "addr.example.com",
        })

    def test_ip_addresses_and_host_names_are_accepted(self):
        for address in (
            "192.0.2.10", "0.0.0.0", "2001:db8::1", "server.example.com",
            "Server-1.Example.COM", "localhost",
        ):
            self.assertTrue(is_host_address(address), address)

    def test_what_no_connection_could_reach_is_refused(self):
        for address in (
            "232.123.321.22", "1.2.3", "", "  ", "bad_name.example.com",
            "-lead.example.com", "a" * 64 + ".example.com",
            "fe80::1%eth0", "fe80::1%", "2001:db8::1%a b", "server%eth0",
        ):
            self.assertFalse(is_host_address(address), address)

    def test_the_panel_refuses_a_host_at_an_impossible_address(self):
        for address in ("232.123.321.22", "fe80::1%eth0"):
            with self.subTest(address=address), \
                    self.assertRaises(ValidationError):
                self._host(address)

    def test_a_host_bought_on_demand_starts_at_the_placeholder(self):
        self.assertEqual(self._host("0.0.0.0").ip_address, "0.0.0.0")

    def test_a_host_stored_with_another_address_is_still_saved(self):
        """Its other fields change, its address sent back unchanged included."""
        host = self._host("192.0.2.64")
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE cloud_host SET ip_address = %s WHERE id = %s",
            [OLD_ADDRESS, host.id],
        )
        host.invalidate_recordset()
        host.write({"description": "kept", "port": 2222})
        host.write({"ip_address": OLD_ADDRESS, "port": 2223})
        self.assertEqual((host.ip_address, host.port), (OLD_ADDRESS, 2223))
        for address in ("fe80::2%eth0", "", False):
            with self.subTest(address=address), \
                    self.assertRaises(ValidationError):
                host.write({"ip_address": address})
        host.write({"ip_address": "192.0.2.65"})
        self.assertEqual(host.ip_address, "192.0.2.65")

    def test_an_address_kept_by_one_host_is_not_given_to_another(self):
        """A write on several hosts is refused unless all of them have it."""
        kept, other = self._host("192.0.2.64"), self._host("192.0.2.65")
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE cloud_host SET ip_address = %s WHERE id = %s",
            [OLD_ADDRESS, kept.id],
        )
        kept.invalidate_recordset()
        with self.assertRaises(ValidationError):
            (kept | other).write({"ip_address": OLD_ADDRESS})
