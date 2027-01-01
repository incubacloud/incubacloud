"""The purge of an archived instance's copies runs the pinned release.

Its image was ``docker-duplicity-postgres-s3:latest``, saved as the
setting's default on every panel: the day Tecnativa published a release
(5.0.0, 14-dec-2026), the next purge pulled it untried. The old default
and an empty value now run the release the backup service pins, by its
digest; an image of the operator's own is kept.
"""
from odoo.addons.incubacloud.models._backup_dst import BACKUP_IMAGE_VERSION
from odoo.addons.incubacloud.models.cloud_settings import (
    ARCHIVED_PURGE_IMAGE_DEFAULT,
)

from .test_purge_archived import _ArchivedPurgeBase

#: Written out, not imported: moving the pin is a decision this test
#: makes visible.
_PINNED = (
    "ghcr.io/tecnativa/docker-duplicity-postgres-s3:4.1.0"
    "@sha256:a05f956ea78d1aa4e4906d091dad48fccc7c875e0addeb3beca2258d3472c009"
)

#: What every settings record was saved with until the pin.
_LATEST = "ghcr.io/tecnativa/docker-duplicity-postgres-s3:latest"


class TestArchivedPurgeImagePinned(_ArchivedPurgeBase):

    def _command(self, image):
        """Return the purge step's command with the setting at *image*.

        :param image: the stored ``archived_purge_image``, or False
        :rtype: str
        """
        self.env["cloud.settings"]._get_system().archived_purge_image = image
        job = self.env["cloud.job"].browse(
            self._archive().delete_archived()[0],
        )
        return self._executor(job).get_commands()[0][1]

    def test_the_default_is_the_pinned_release(self):
        self.assertEqual(ARCHIVED_PURGE_IMAGE_DEFAULT, _PINNED)

    def test_the_pin_is_the_backup_service_s_release(self):
        """Both move together: the purge runs what the backups were taken
        with."""
        tag = _PINNED.split("@", 1)[0].rsplit(":", 1)[1]
        self.assertEqual(tag, BACKUP_IMAGE_VERSION)

    def test_latest_runs_the_pinned_release(self):
        command = self._command(_LATEST)
        self.assertIn(_PINNED, command)
        self.assertNotIn(":latest", command)

    def test_no_image_runs_the_pinned_release(self):
        """The field is required: an empty value only reaches the method
        on a record not saved yet."""
        settings = self.env["cloud.settings"].new({"archived_purge_image": False})
        self.assertEqual(settings._archived_purge_image(), _PINNED)

    def test_an_image_of_its_own_is_kept(self):
        own = "registry.example.net/duplicity:own"
        command = self._command(own)
        self.assertIn(own, command)
        self.assertNotIn(_PINNED, command)
