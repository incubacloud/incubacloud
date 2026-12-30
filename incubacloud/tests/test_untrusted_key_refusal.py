"""What ``cloud.host._untrusted_key_refusal`` says of a server's SSH key.

The agents' and the assistant's tools read it before they ask for approval
and before they queue a job that connects to the server. Nothing is
trusted by it: the key is accepted only by Trust SSH Key, which shows the
fingerprint.
"""
from odoo.tests.common import TransactionCase


class TestUntrustedKeyRefusal(TransactionCase):
    """A server with no trusted SSH key is refused, one with it is not."""

    def setUp(self):
        """A server that signs in with a password and has no trusted key."""
        super().setUp()
        self.host = self.env["cloud.host"].create(
            {
                "name": "untrusted-host",
                "ip_address": "192.0.2.77",
                "user": "root",
                "wildcard_domain": "untrusted.example.com",
                "login_type": "password",
                "password": "secret-password-1",
            }
        )

    def test_a_server_with_no_trusted_key_is_refused_by_name(self):
        """The text names the server and the button that trusts the key."""
        refusal = self.host._untrusted_key_refusal()
        self.assertIn("'untrusted-host'", refusal)
        self.assertIn("Trust SSH Key", refusal)
        self.assertIn("no job was queued", refusal)

    def test_a_server_with_a_trusted_key_is_not_refused(self):
        """Nothing is said once the key is trusted."""
        self.host.known_hosts_key = "192.0.2.77 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5"
        self.assertIsNone(self.host._untrusted_key_refusal())
