"""What a download of a backup counts when the instance's database is gone.

``backup_download.sh`` measures the database it restores a backup of
before the store sends anything, so that a backup the disk cannot take is
refused instead of filling it. A database that is not on the server, or is
the empty one a failed restore left, has no size to measure: the executors give the script the sizes the panel read
of the instance while it had one (``cloud.instance.storage``), the
largest kept and with a margin. The script's side is in
``tests/shell/backup_download.bats``.
"""
import shlex
from datetime import timedelta
from types import SimpleNamespace

from odoo.addons.incubacloud.models.backup_download_executor import (
    BackupDownloadExecutor,
)
from odoo.addons.incubacloud.models.backup_download_neutralized_executor import (  # noqa: E501
    BackupDownloadNeutralizedExecutor,
)
from odoo.addons.incubacloud.models.cloud_instance_storage import (
    parse_storage_reading,
)

from .test_measure_storage import _StorageCase, _stdout

#: Percent of the largest reading the script is told to count.
MARGIN = 125


def _env_of(step):
    """Return the environment ``run_script`` put before ``bash`` in *step*."""
    env = {}
    for word in shlex.split(step[1]):
        name, _eq, value = word.partition("=")
        if not _eq or not name.isidentifier():
            break
        env[name] = value
    return env


class _DownloadCase(_StorageCase):
    """A production instance with readings, and executors for its downloads."""

    def _executor(self, cls, payload):
        """Return a *cls* executor of the instance's job, scripts stubbed."""
        ex = object.__new__(cls)
        ex.job = SimpleNamespace(
            id=5, instance_id=self.inst, payload=payload,
        )
        ex.env = self.env
        ex._job_dir_path = "/tmp/.incubacloud-job-0123456789abcdef"
        ex._inst_dir = lambda inst: "~/projects/inst"
        ex._scripts_requested = False
        ex._script_overlay_cache = None
        return ex

    def _restore_env(self, ex, label):
        """Return the environment of the step *label* of *ex*."""
        ex._read_last_sizes()
        step = next(c for c in ex.get_commands() if c[0] == label)
        return _env_of(step)


class TestTheLastSizesGoToTheRestore(_DownloadCase):

    def test_the_largest_readings_count_with_a_margin(self):
        self._store(40, db_bytes=8_000_000_000, filestore_bytes=9_000_000_000)
        self._store(2, db_bytes=3_000_000_000, filestore_bytes=5_000_000_000)
        ex = self._executor(
            BackupDownloadExecutor, {"time": "latest", "download_type": "all"},
        )
        env = self._restore_env(ex, "Restore full from backup")
        self.assertEqual(env["IC_LAST_DB_BYTES"], str(8_000_000_000 * MARGIN // 100))
        self.assertEqual(
            env["IC_LAST_FILES_BYTES"], str(9_000_000_000 * MARGIN // 100),
        )

    def test_a_dump_is_not_told_the_files(self):
        self._store(1)
        ex = self._executor(
            BackupDownloadExecutor, {"time": "latest", "download_type": "dump"},
        )
        env = self._restore_env(ex, "Restore SQL from backup")
        self.assertIn("IC_LAST_DB_BYTES", env)
        self.assertNotIn("IC_LAST_FILES_BYTES", env)

    def test_no_reading_tells_nothing(self):
        """The script then refuses a restore of a database that is gone."""
        ex = self._executor(
            BackupDownloadExecutor, {"time": "latest", "download_type": "all"},
        )
        env = self._restore_env(ex, "Restore full from backup")
        self.assertNotIn("IC_LAST_DB_BYTES", env)
        self.assertNotIn("IC_LAST_FILES_BYTES", env)
        self.assertIn("IC_RESERVE_BYTES", env)

    def test_a_reading_of_no_size_counts_for_nothing(self):
        self._store(1, db_bytes=0, filestore_bytes=0)
        ex = self._executor(
            BackupDownloadExecutor, {"time": "latest", "download_type": "all"},
        )
        env = self._restore_env(ex, "Restore full from backup")
        self.assertNotIn("IC_LAST_DB_BYTES", env)
        # A filestore measured at 0 is an instance without files.
        self.assertEqual(env["IC_LAST_FILES_BYTES"], "0")

    def test_files_not_measured_are_not_zero(self):
        self._store(
            1, filestore_bytes=None, filestore_timed_out=True,
        )
        ex = self._executor(
            BackupDownloadExecutor, {"time": "latest", "download_type": "all"},
        )
        env = self._restore_env(ex, "Restore full from backup")
        self.assertIn("IC_LAST_DB_BYTES", env)
        self.assertNotIn("IC_LAST_FILES_BYTES", env)

    def test_readings_older_than_the_daily_window_still_count(self):
        self.Storage._record_reading(
            self.inst, parse_storage_reading(_stdout(db_bytes=7_000_000_000)),
            measured_at=self.now - timedelta(days=300),
        )
        self.Storage._record_reading(
            self.inst, parse_storage_reading(_stdout(db_bytes=1_000_000_000)),
            measured_at=self.now,
        )
        ex = self._executor(
            BackupDownloadExecutor, {"time": "latest", "download_type": "dump"},
        )
        env = self._restore_env(ex, "Restore SQL from backup")
        self.assertEqual(env["IC_LAST_DB_BYTES"], str(7_000_000_000 * MARGIN // 100))

    def test_another_instances_readings_are_not_this_ones(self):
        other = self.env["cloud.instance"].create({
            "name": "st-other",
            "project_id": self.env["cloud.project"].create({"name": "st-p2"}).id,
            "environment": "production", "host_id": self.host.id,
            "state": "deployed", "running": True,
        })
        self.Storage._record_reading(
            other, parse_storage_reading(_stdout(db_bytes=9_000_000_000)),
        )
        ex = self._executor(
            BackupDownloadExecutor, {"time": "latest", "download_type": "dump"},
        )
        env = self._restore_env(ex, "Restore SQL from backup")
        self.assertNotIn("IC_LAST_DB_BYTES", env)

    def test_a_neutralized_dump_is_told_the_database_alone(self):
        self._store(1)
        ex = self._executor(
            BackupDownloadNeutralizedExecutor,
            {"time": "latest", "with_filestore": False},
        )
        env = self._restore_env(
            ex, "Restore source dump from the backup destination",
        )
        self.assertEqual(env["IC_LAST_DB_BYTES"], str(3_000_000_000 * MARGIN // 100))
        self.assertNotIn("IC_LAST_FILES_BYTES", env)

    def test_a_neutralized_copy_with_files_is_told_both(self):
        self._store(1)
        ex = self._executor(
            BackupDownloadNeutralizedExecutor,
            {"time": "latest", "with_filestore": True},
        )
        env = self._restore_env(
            ex, "Restore source backup from the backup destination",
        )
        self.assertEqual(env["IC_LAST_DB_BYTES"], str(3_000_000_000 * MARGIN // 100))
        self.assertEqual(
            env["IC_LAST_FILES_BYTES"], str(5_000_000_000 * MARGIN // 100),
        )
        self.assertEqual(env["IC_DOCKER_COPIES"], "4")
