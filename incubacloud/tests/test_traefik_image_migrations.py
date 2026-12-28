"""The proxy's images in the compose file stored per host.

``init_traefik_templates`` only fills empty templates, so a new pin in
``data/traefik/inverseproxy.yaml`` reaches new hosts only. The stored
copies move through ``_TRAEFIK_IMAGE_MIGRATIONS``: an image line that
names exactly an old reference takes the new one, and the next Full
Setup ships it. Anything else on that line is the operator's choice.
"""
import re

import yaml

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


class TestTraefikThreeStaticConfig(TransactionCase):
    """What a setup ships in ``traefik.yml`` to a proxy on Traefik 3.

    Traefik 3 reads rules in a syntax in which the platform's and the
    doodba template's are refused or match nothing, and leaves out of the
    access log what its own services answer. A setup adds the two
    options that keep both as on Traefik 2, and only when the compose
    file it ships with them names Traefik 3: Traefik 2 does not start on
    a static key it does not know.
    """

    def setUp(self):
        super().setUp()
        self.Host = self.env["cloud.host"]
        self.host = self.Host.create({
            "name": "traefik-three",
            "ip_address": "192.0.2.62",
            "user": "root",
            "wildcard_domain": "three.example.test",
        })

    def _ship(self, image):
        """Return the ``traefik.yml`` a setup ships with the proxy on ``image``.

        :param str image: the proxy's image line value.
        :rtype: str
        """
        self.host.traefik_inverseproxy_yaml = _proxy(
            image, "tecnativa/docker-socket-proxy",
        )
        return self.host._shipped_traefik_yml()

    def test_the_shipped_template_still_runs_traefik_two(self):
        """Nothing changes for a server nobody touched."""
        self.assertEqual(self.host._proxy_traefik_major(), 2)
        self.assertEqual(
            self.host._shipped_traefik_yml(), self.host.traefik_yml,
        )

    def test_traefik_three_ships_both_options(self):
        for image in (
            "traefik:v3.8.3@sha256:" + "a" * 64,
            '"traefik:v3.8"',
            "traefik:3",
            "docker.io/library/traefik:v3.8.3-alpine",
            "registry.example.test:5000/traefik:v3.8.3  # ours",
        ):
            document = yaml.safe_load(self._ship(image))
            self.assertEqual(
                document["core"], {"defaultRuleSyntax": "v2"}, image,
            )
            log = document["accessLog"]
            self.assertIs(log.pop("addInternals"), True, image)
            # The rest is the stored copy's.
            stored = yaml.safe_load(self.host.traefik_yml)
            self.assertEqual(log, stored["accessLog"])
            document.pop("core")
            document.pop("accessLog")
            stored.pop("accessLog")
            self.assertEqual(document, stored)

    def test_the_stored_copy_is_not_rewritten(self):
        """So going back to Traefik 2 is changing the image alone."""
        stored = self.host.traefik_yml
        self._ship("traefik:v3.8.3")
        self.assertEqual(self.host.traefik_yml, stored)
        self.assertEqual(self._ship("traefik:v2.11.64"), stored)

    def test_any_other_image_ships_what_it_does_today(self):
        """No version that can be read: the files of today, never a key
        the proxy might refuse to start on. Nor on Traefik 4, which
        drops the syntax of Traefik 2."""
        for image in (
            "traefik:v2.11",
            "traefik:latest",
            "traefik:comte",
            "traefik",
            "traefik@sha256:" + "a" * 64,
            "traefik:v4.0.0",
            "registry.example.test/edge:3",
            "registry.example.test/my-traefik:3.1",
            "traefik:${TRAEFIK_VERSION}",
        ):
            self.assertEqual(self._ship(image), self.host.traefik_yml, image)

    def test_a_compose_file_that_does_not_parse_names_no_version(self):
        for compose in ("services: [unclosed\n", "just text", "", "services:\n"):
            self.host.traefik_inverseproxy_yaml = compose
            self.assertEqual(self.host._proxy_traefik_major(), 0, compose)

    def test_only_the_proxy_service_counts(self):
        self.host.traefik_inverseproxy_yaml = (
            _proxy("traefik:v2.11.64", "tecnativa/docker-socket-proxy")
            + "  other:\n    image: traefik:v3.8.3\n"
        )
        self.assertEqual(self.host._proxy_traefik_major(), 2)

    def test_the_patch_is_idempotent(self):
        once = self._ship("traefik:v3.8.3")
        self.assertEqual(self.Host._patch_traefik_yml_v3(once), once)

    def test_sections_already_there_get_their_key(self):
        """At their own indentation: a key on another one is a document
        the proxy cannot read."""
        text = self.Host._patch_traefik_yml_v3(
            "core:  # ours\n    strictTLSOptions: true\n\n"
            "accessLog:\n\n    # where\n    filePath: /x\n\n    format: json\n"
            "entryPoints: {}\n",
        )
        self.assertEqual(yaml.safe_load(text), {
            "core": {"defaultRuleSyntax": "v2", "strictTLSOptions": True},
            "accessLog": {
                "addInternals": True, "filePath": "/x", "format": "json",
            },
            "entryPoints": {},
        })
        self.assertEqual(self.Host._patch_traefik_yml_v3(text), text)

    def test_what_the_operator_wrote_is_kept(self):
        text = (
            "core:\n  defaultRuleSyntax: v3\n"
            "accessLog:\n  format: json\n\n  addInternals: false\n"
        )
        self.assertEqual(self.Host._patch_traefik_yml_v3(text), text)

    def test_a_section_written_on_one_line_is_left_alone(self):
        """A second ``core:`` would be a document the proxy refuses."""
        text = "core: {strictTLSOptions: true}\nentryPoints: {}\n"
        self.assertEqual(self.Host._patch_traefik_yml_v3(text), text)

    def test_a_document_marker_stays_first(self):
        text = self.Host._patch_traefik_yml_v3("---\n# ours\nentryPoints: {}\n")
        self.assertTrue(text.startswith("---\n"))
        self.assertEqual(yaml.safe_load(text), {
            "core": {"defaultRuleSyntax": "v2"}, "entryPoints": {},
        })

    def test_an_empty_document_stays_empty(self):
        self.assertEqual(self.Host._patch_traefik_yml_v3(""), "")
