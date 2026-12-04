"""The proxy's images in the compose file stored per host.

``init_traefik_templates`` only fills empty templates, so a new pin in
``data/traefik/inverseproxy.yaml`` reaches new hosts only. The stored
copies move through ``_TRAEFIK_IMAGE_MIGRATIONS``: an image line that
names exactly an old reference takes the new one, and the next Full
Setup ships it. Anything else on that line is the operator's choice.
"""
import re

from odoo.tests.common import TransactionCase

from ..models.cloud_host import _read_traefik_template

_IMAGE = re.compile(r"^\s*image:\s*[\"']?([^\s\"'#]+)", re.MULTILINE)


def _images(compose):
    """Return the image references of a compose file, in order.

    :param str compose: a compose document.
    :rtype: list
    """
    return _IMAGE.findall(compose or "")


def _proxy(traefik, socket):
    """Return a stored compose file naming the two images given.

    :param str traefik: the proxy's image line value.
    :param str socket: the socket proxy's image line value.
    :rtype: str
    """
    return (
        "services:\n"
        "  proxy:\n"
        f"    image: {traefik}\n"
        "    ports:\n"
        '      - "80:80"\n'
        '      - "443:443"\n'
        "  dockersocket:\n"
        f"    image: {socket}\n"
    )


class TestTraefikImageMigrations(TransactionCase):

    def setUp(self):
        super().setUp()
        self.Host = self.env["cloud.host"]
        self.shipped = _images(_read_traefik_template("inverseproxy.yaml"))
        self.host = self.Host.create({
            "name": "image-migration",
            "ip_address": "192.0.2.61",
            "user": "root",
            "wildcard_domain": "images.example.test",
        })

    def _upgrade(self, stored):
        """Store ``stored`` on the host, run the upgrade hook, return images.

        :param str stored: the compose file the host keeps.
        :rtype: list
        """
        self.host.traefik_inverseproxy_yaml = stored
        self.Host.init_traefik_templates()
        return _images(self.host.traefik_inverseproxy_yaml)

    def test_the_shipped_template_pins_both_images_by_digest(self):
        self.assertEqual(len(self.shipped), 2)
        for ref in self.shipped:
            self.assertRegex(ref, r":[^@/]+@sha256:[0-9a-f]{64}$")

    def test_every_chain_ends_on_the_shipped_images(self):
        """The last target of each image is what a new host gets."""
        targets = {new for _old, new in self.Host._TRAEFIK_IMAGE_MIGRATIONS}
        olds = {old for old, _new in self.Host._TRAEFIK_IMAGE_MIGRATIONS}
        self.assertEqual(targets - olds, set(self.shipped))

    def test_a_floating_tag_moves_to_the_pin(self):
        images = self._upgrade(
            _proxy("traefik:v2.11", "tecnativa/docker-socket-proxy"),
        )
        self.assertEqual(images, self.shipped)

    def test_the_oldest_template_walks_the_whole_chain(self):
        images = self._upgrade(
            _proxy("traefik:2.5", "tecnativa/docker-socket-proxy"),
        )
        self.assertEqual(images, self.shipped)

    def test_a_quoted_reference_keeps_its_quotes(self):
        self._upgrade(
            _proxy('"traefik:v2.11"', "'tecnativa/docker-socket-proxy'"),
        )
        stored = self.host.traefik_inverseproxy_yaml
        self.assertIn(f'image: "{self.shipped[0]}"\n', stored)
        self.assertIn(f"image: '{self.shipped[1]}'\n", stored)

    def test_a_second_upgrade_changes_nothing(self):
        """The new pin begins with the old tag: matched as text, every
        upgrade appended another copy of the version and digest."""
        self._upgrade(_proxy("traefik:v2.11", "tecnativa/docker-socket-proxy"))
        once = self.host.traefik_inverseproxy_yaml
        self.Host.init_traefik_templates()
        self.assertEqual(self.host.traefik_inverseproxy_yaml, once)
        self.assertEqual(_images(once), self.shipped)

    def test_an_image_pinned_by_hand_is_left_alone(self):
        pinned = [
            "traefik:v2.11.50",
            "tecnativa/docker-socket-proxy:latest",
        ]
        self.assertEqual(self._upgrade(_proxy(*pinned)), pinned)
        digest = "sha256:" + "a" * 64
        pinned = [
            f"traefik:v2.11@{digest}",
            f"tecnativa/docker-socket-proxy@{digest}",
        ]
        self.assertEqual(self._upgrade(_proxy(*pinned)), pinned)

    def test_a_reference_outside_an_image_line_is_left_alone(self):
        stored = _proxy("traefik:v2.11", "tecnativa/docker-socket-proxy") + (
            "    labels:\n"
            '      - "note=was traefik:v2.11"\n'
        )
        self.host.traefik_inverseproxy_yaml = stored
        self.Host.init_traefik_templates()
        self.assertIn(
            '- "note=was traefik:v2.11"\n', self.host.traefik_inverseproxy_yaml,
        )

    def test_a_comment_after_the_reference_is_kept(self):
        self._upgrade(
            _proxy("traefik:v2.11  # x", "tecnativa/docker-socket-proxy"),
        )
        self.assertIn(
            f"image: {self.shipped[0]}  # x\n",
            self.host.traefik_inverseproxy_yaml,
        )

    def test_a_file_with_windows_line_ends_moves_too(self):
        """A file saved with CRLF: ``$`` stops before the ``\\n``, so the
        ``\\r`` belongs to the line's tail and is kept."""
        stored = _proxy(
            "traefik:v2.11", "tecnativa/docker-socket-proxy",
        ).replace("\n", "\r\n")
        self.assertEqual(self._upgrade(stored), self.shipped)
        migrated = self.host.traefik_inverseproxy_yaml
        self.assertIn(f"image: {self.shipped[0]}\r\n", migrated)
        self.assertIn(f"image: {self.shipped[1]}\r\n", migrated)
