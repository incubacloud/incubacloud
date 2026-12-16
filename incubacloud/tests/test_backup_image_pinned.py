"""The backup service runs the docker-duplicity release the panel pins.

``latest`` moved to 5.0.0 on 14-dec-2026, whose duplicity 3.2.2 refuses
to restore over a directory that is not empty: every restore of a copy
failed on an instance whose ``backup`` container was created after it.
A destination saved with ``latest``, as all were, or with nothing renders
the pinned tag; a tag of its own is kept.
"""
from .test_backup_secrets_for_server import _SecretsCase

#: Written out, not imported: moving the pin is a decision this test
#: makes visible.
_PINNED = "4.1.0"


class TestBackupImagePinned(_SecretsCase):

    def _rendered_tag(self):
        """Return the image tag the template would render for the instance.

        :rtype: str
        """
        self.instance.invalidate_recordset()
        return self.instance._render_copier_answers()["backup_image_version"]

    def test_a_new_destination_takes_the_pinned_release(self):
        self.assertEqual(self.backend.backup_image_version, _PINNED)
        self.assertEqual(self._rendered_tag(), _PINNED)

    def test_latest_renders_the_pinned_release(self):
        self.backend.backup_image_version = "latest"
        self.assertEqual(self._rendered_tag(), _PINNED)

    def test_no_version_renders_the_pinned_release(self):
        self.backend.backup_image_version = False
        self.assertEqual(self._rendered_tag(), _PINNED)

    def test_a_version_of_its_own_is_kept(self):
        self.backend.backup_image_version = "4.0.0"
        self.assertEqual(self._rendered_tag(), "4.0.0")
