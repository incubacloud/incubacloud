"""The backup sets' times are UTC, from the listing to the restore.

duplicity prints ``collection-status`` in the backup container's zone (the
destination's Timezone, ``backup_tz``) with summer time, and reads a
``--time`` without a zone with that zone's offset outside summer time
(3.0.5.1, ``dup_time.py``: ``time.localtime`` to print, ``gettzd(0)`` to
read). The panel kept the local time as UTC and sent it back without a
zone: on a zone with summer time, in summer, a restore took the first set
of the following hour, which can be the copy the restore itself takes
first (7-dec-2026). The listing now runs with ``TZ=UTC`` and the time
reaches duplicity with ``Z``.

The backup container is played here by :func:`_container_listing`, which
prints the sets in the zone the command gives it, and duplicity's reading
of ``--time`` by :func:`_duplicity_reads`; both reproduce what ci-1 showed
with the backup image on Europe/Madrid.
"""
import asyncio
import importlib.util
import shlex
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import boto3
import pytz
from botocore.client import BaseClient
from botocore.paginate import Paginator

from odoo import fields
from odoo.tests.common import BaseCase, TransactionCase
from odoo.tools.misc import file_path

from odoo.addons.incubacloud.models.abstract_executor import dup_time_arg
from odoo.addons.incubacloud.models.backup_download_executor import (
    BackupDownloadExecutor,
)
from odoo.addons.incubacloud.models.backup_download_neutralized_executor import (
    BackupDownloadNeutralizedExecutor,
)
from odoo.addons.incubacloud.models.backup_list_executor import (
    BACKUP_STALE_ALERT_CODE,
    BackupListExecutor,
    _parse_collection_status,
)
from odoo.addons.incubacloud.models.backup_restore_executor import (
    BackupRestoreExecutor,
)

#: 15-jul-2026 10:00:00 UTC, 12:00 in Madrid (CEST, UTC+2).
JULY = 1784109600
#: The four sets of the check on ci-1: a full, and incrementals a minute,
#: two minutes and 32 minutes later.
JULY_SETS = (JULY, JULY + 60, JULY + 120, JULY + 1920)

#: ``dup collection-status`` of those four sets, read on ci-1 with the
#: container on Europe/Madrid and the listing run with ``-e TZ=UTC``.
UTC_LISTING = """\
Last full backup date: Wed Jul 15 10:00:00 2026
Collection Status
-----------------
Connecting with backend: BackendWrapper
Archive dir: /root/.cache/duplicity/11fd131a63beeebb17b410b78af7063e

Found 0 secondary backup chain(s).

Found primary backup chain with matching signature chain:
-------------------------
Chain start time: Wed Jul 15 10:00:00 2026
Chain end time: Wed Jul 15 10:32:00 2026
Number of contained backup sets: 4
Total number of contained volumes: 4
 Type of backup set:                            Time:      Num volumes:
                Full         Wed Jul 15 10:00:00 2026                 1
         Incremental         Wed Jul 15 10:01:00 2026                 1
         Incremental         Wed Jul 15 10:02:00 2026                 1
         Incremental         Wed Jul 15 10:32:00 2026                 1
-------------------------
No orphaned or incomplete backup sets found.
Single-destination mode enabled
"""


def _command_tz(command, zone):
    """Return the zone a ``docker compose exec`` *command* runs ``dup`` in.

    :param str command: the listing's command
    :param str zone: the container's own zone (its ``TZ``)
    :return: the ``TZ`` the command sets with ``-e``, else *zone*
    :rtype: str
    """
    argv = shlex.split(command.split(" && ", 1)[-1])
    env = {}
    for flag, value in zip(argv, argv[1:]):
        if flag == "-e" and "=" in value:
            key, _sep, val = value.partition("=")
            env[key] = val
    return env.get("TZ", zone)


def _asctime(epoch, zone):
    """Return *epoch* as ``time.asctime(time.localtime())`` prints it in *zone*.

    :param int epoch: seconds since the epoch
    :param str zone: a zone name
    :rtype: str
    """
    local = datetime.fromtimestamp(epoch, pytz.timezone(zone))
    return local.strftime("%a %b ") + f"{local.day:2d}" + local.strftime(" %H:%M:%S %Y")


def _container_listing(command, zone, epochs):
    """Return what the backup container prints for the listing *command*.

    :param str command: the listing's command, as ``get_commands`` gives it
    :param str zone: the container's zone (the destination's Timezone)
    :param epochs: the sets' times, the first one the full
    :return: ``dup collection-status`` output
    :rtype: str
    """
    tz = _command_tz(command, zone)
    lines = [
        f"Last full backup date: {_asctime(epochs[0], tz)}",
        "Collection Status",
        "-----------------",
        "Found primary backup chain with matching signature chain:",
        "-------------------------",
        f"Chain start time: {_asctime(epochs[0], tz)}",
        f"Chain end time: {_asctime(epochs[-1], tz)}",
        f"Number of contained backup sets: {len(epochs)}",
        f"Total number of contained volumes: {len(epochs)}",
        " Type of backup set:                            Time:      Num volumes:",
    ]
    for index, epoch in enumerate(epochs):
        kind = "Full" if not index else "Incremental"
        lines.append(f"{kind:>20}         {_asctime(epoch, tz)}                 1")
    lines.append("-------------------------")
    return "\n".join(lines) + "\n"


def _duplicity_reads(value, zone):
    """Return the instant duplicity 3.0.5.1 takes a ``--time`` *value* for.

    With ``Z`` it is UTC. Without a zone it is read with the container's
    offset outside summer time (``gettzd(0)``), whatever the date.

    :param str value: the ``--time`` value
    :param str zone: the container's zone
    :return: seconds since the epoch
    :rtype: float
    """
    if value.endswith("Z"):
        naive = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
        return naive.replace(tzinfo=pytz.utc).timestamp()
    naive = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S")
    local = pytz.timezone(zone).localize(naive)
    standard = local.utcoffset() - local.dst()
    return (naive - standard).replace(tzinfo=pytz.utc).timestamp()


def _set_restored(value, zone, epochs):
    """Return the set ``dup restore --time value`` brings back.

    duplicity takes the newest set whose time is not after the one asked.

    :return: the set's epoch, or None when none is that old
    """
    asked = _duplicity_reads(value, zone)
    older = [epoch for epoch in epochs if epoch <= asked]
    return max(older) if older else None


def _stamp(epoch):
    """Return *epoch* as duplicity names its files: ``YYYYMMDDThhmmssZ``."""
    return datetime.fromtimestamp(epoch, pytz.utc).strftime("%Y%m%dT%H%M%SZ")


class TestDupTimeArg(BaseCase):
    """What duplicity's ``--time`` gets for each value the panel accepts."""

    def test_a_time_without_a_zone_is_utc(self):
        self.assertEqual(dup_time_arg("2026-07-15T10:02:00"), "2026-07-15T10:02:00Z")

    def test_the_other_values_are_kept(self):
        for value in (
            "now", "latest", "live", "12h_ago", "2026-07-15",
            "2026-07-15T10:02:00Z",
        ):
            with self.subTest(value=value):
                self.assertEqual(dup_time_arg(value), value)


class TestTheParserReadsAUtcListing(BaseCase):
    """The listing as the backup image prints it with ``TZ=UTC``."""

    def test_each_set_keeps_its_utc_time(self):
        chain, = _parse_collection_status(UTC_LISTING)["chains"]
        self.assertTrue(chain["is_primary"])
        self.assertEqual(chain["start"], "2026-07-15T10:00:00")
        self.assertEqual(chain["end"], "2026-07-15T10:32:00")
        self.assertEqual(
            [(b["type"], b["time"]) for b in chain["backups"]],
            [
                ("Full", "2026-07-15T10:00:00"),
                ("Incremental", "2026-07-15T10:01:00"),
                ("Incremental", "2026-07-15T10:02:00"),
                ("Incremental", "2026-07-15T10:32:00"),
            ],
        )

    def test_the_fake_container_prints_as_the_image(self):
        """The stand-in below prints these lines as ci-1 did."""
        printed = _container_listing("docker compose exec -T -e TZ=UTC backup dup"
                                     " collection-status x", "Europe/Madrid", JULY_SETS)
        self.assertEqual(
            _parse_collection_status(printed), _parse_collection_status(UTC_LISTING),
        )


class _ZoneCase(TransactionCase):
    """A production instance whose backup container runs on :attr:`zone`."""

    zone = "Europe/Madrid"

    def setUp(self):
        super().setUp()
        self.host = self.env["cloud.host"].create({
            "name": "utc-host", "ip_address": "192.0.2.97", "user": "root",
            "wildcard_domain": "utc.example.com",
        })
        backend = self.env["cloud.backup.backend"].create({
            "name": "utc-s3", "backend_type": "s3", "s3_bucket": "bucket",
            "s3_access_key_id": "AKIAEXAMPLE", "s3_secret_access_key": "secret",
            "backup_tz": self.zone,
        })
        project = self.env["cloud.project"].create({"name": "UtcProj"})
        self.inst = self.env["cloud.instance"].create({
            "name": "utcinst", "project_id": project.id,
            "environment": "production", "host_id": self.host.id,
            "backup_backend_id": backend.id, "state": "deployed", "status": "ok",
        })

    def _executor(self, cls, code, payload=None):
        """The *cls* executor of a new *code* job of the instance."""
        job = self.env["cloud.job"].create({
            "name": code, "host_id": self.host.id, "instance_id": self.inst.id,
            "job_type_id": self.env.ref(f"incubacloud.{code}").id,
            "payload": payload or False,
        })
        return cls(job, self.host)

    def _s3(self, epochs, size=1000):
        """A stand-in S3 client listing one file of *size* bytes per set."""
        prefix = "backups/utcinst"
        objects = [{
            "Key": f"{prefix}/archive-backup.utc.example-duplicity-full."
                   f"{_stamp(epochs[0])}.vol1.difftar.gpg",
            "Size": size,
        }] + [{
            "Key": f"{prefix}/archive-backup.utc.example-duplicity-inc."
                   f"{_stamp(before)}.to.{_stamp(epoch)}.vol1.difftar.gpg",
            "Size": size + index,
        } for index, (before, epoch) in enumerate(zip(epochs, epochs[1:]), 1)]
        paginator = MagicMock(spec=Paginator)
        paginator.paginate.return_value = [{"Contents": objects}]
        client = MagicMock(spec=BaseClient)
        client.get_paginator.return_value = paginator
        return client

    def _list(self, epochs):
        """Run a ``backup_list`` of the instance whose container holds *epochs*."""
        executor = self._executor(BackupListExecutor, "backup_list")
        (_label, command), = executor.get_commands()
        stdout = _container_listing(command, self.zone, epochs)
        with patch.object(boto3, "client", return_value=self._s3(epochs)):
            asyncio.run(executor.on_success(
                {"List backups": {"stdout": stdout, "exit_status": 0}},
            ))
        self.env.flush_all()
        self.env.invalidate_all()

    def _rows(self):
        """The instance's chain rows, oldest first."""
        return self.env["cloud.instance.backup"].search(
            [("instance_id", "=", self.inst.id), ("kind", "=", "chain")],
            order="backup_time asc",
        )

    @staticmethod
    def _time_sent(row):
        """The time the backups tab and the assistant send for *row*."""
        # As ``_serialize_backups`` gives it (``_routes_ops``).
        return row.backup_time.isoformat()


class TestASummerRestoreOnAZoneWithSummerTime(_ZoneCase):
    """Europe/Madrid in July: each set restores itself, not the next hour's."""

    def setUp(self):
        super().setUp()
        self._list(JULY_SETS)

    def test_the_rows_keep_utc(self):
        self.assertEqual(
            [r.backup_time for r in self._rows()],
            [datetime.fromtimestamp(e, pytz.utc).replace(tzinfo=None) for e in JULY_SETS],
        )

    def test_a_restore_brings_back_the_set_asked_for(self):
        for row, epoch in zip(self._rows(), JULY_SETS, strict=True):
            with self.subTest(set=self._time_sent(row)):
                executor = self._executor(
                    BackupRestoreExecutor, "backup_restore",
                    {"time": self._time_sent(row)},
                )
                step = dict(c[:2] for c in executor.get_commands())["Restore from backup"]
                argv = shlex.split(step)
                self.assertEqual(argv[2], "restore")
                self.assertEqual(_set_restored(argv[-1], self.zone, JULY_SETS), epoch)

    def test_a_download_brings_back_the_set_asked_for(self):
        for row, epoch in zip(self._rows(), JULY_SETS, strict=True):
            for mode, label in (
                ("dump", "Restore SQL from backup"),
                ("all", "Restore full from backup"),
            ):
                with self.subTest(set=self._time_sent(row), mode=mode):
                    executor = self._executor(
                        BackupDownloadExecutor, "backup_download",
                        {"time": self._time_sent(row), "download_type": mode},
                    )
                    argv = shlex.split(dict(c[:2] for c in executor.get_commands())[label])
                    when = argv[argv.index(f"restore-{'sql' if mode == 'dump' else 'full'}") + 3]
                    self.assertEqual(_set_restored(when, self.zone, JULY_SETS), epoch)

    def test_a_neutralized_download_brings_back_the_set_asked_for(self):
        for row, epoch in zip(self._rows(), JULY_SETS, strict=True):
            with self.subTest(set=self._time_sent(row)):
                executor = self._executor(
                    BackupDownloadNeutralizedExecutor, "backup_download_neutralized",
                    {"time": self._time_sent(row), "with_filestore": False},
                )
                step = next(
                    c[1] for c in executor.get_commands() if "prepare-src-prod" in c[1]
                )
                argv = shlex.split(step)
                when = argv[argv.index("prepare-src-prod") + 4]
                self.assertEqual(_set_restored(when, self.zone, JULY_SETS), epoch)

    def test_each_set_gets_its_size(self):
        self.assertEqual(self._rows().mapped("size"), [1000, 1001, 1002, 1003])

    def test_a_second_listing_keeps_the_rows(self):
        before = self._rows()
        self._list(JULY_SETS)
        self.assertEqual(self._rows(), before)


class TestTheFreshnessOnAZoneBehindUtc(_ZoneCase):
    """The newest set's age is measured in UTC, whatever the container's zone."""

    zone = "America/New_York"

    def _epoch_hours_ago(self, hours):
        """The epoch of *hours* before now."""
        now = fields.Datetime.now().replace(tzinfo=pytz.utc)
        return int((now - timedelta(hours=hours)).timestamp())

    def _alert(self):
        """The instance's active ``backup_stale`` alert."""
        return self.env["cloud.alert"].search([
            ("code", "=", BACKUP_STALE_ALERT_CODE),
            ("instance_id", "=", self.inst.id),
            ("state", "=", "active"),
        ])

    def test_a_set_of_46_hours_is_fresh(self):
        epochs = (self._epoch_hours_ago(46),)
        for _listing in range(2):
            self._list(epochs)
        self.assertFalse(self._alert())

    def test_a_set_of_50_hours_is_stale(self):
        epochs = (self._epoch_hours_ago(50),)
        for _listing in range(2):
            self._list(epochs)
        self.assertTrue(self._alert())


class TestTheFreshnessOnAZoneAheadOfUtc(TestTheFreshnessOnAZoneBehindUtc):
    """Europe/Madrid: a set past 48 hours is stale, not up to 2 hours later."""

    zone = "Europe/Madrid"

    def test_a_set_of_49_hours_is_stale(self):
        epochs = (self._epoch_hours_ago(49),)
        for _listing in range(2):
            self._list(epochs)
        self.assertTrue(self._alert())


class TestTheTimesOf1245(TransactionCase):
    """The chain rows listed in a local zone are converted to UTC."""

    def setUp(self):
        super().setUp()
        spec = importlib.util.spec_from_file_location(
            "post_migrate_1_0_245",
            file_path("incubacloud/migrations/1.0.245/post-migrate.py"),
        )
        self.migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.migration)
        self.Backup = self.env["cloud.instance.backup"]

    def _instance(self, name, backend_tz="UTC", applied_tz=None):
        """A production instance on a destination of *backend_tz*.

        :param str applied_tz: the ``backup_tz`` of its last applied
            configuration, or None for an instance without a snapshot
        """
        backend = self.env["cloud.backup.backend"].create({
            "name": f"mig-{name}", "backend_type": "s3", "s3_bucket": f"mig-{name}",
            "backup_tz": backend_tz,
        })
        # One production instance per project.
        project = self.env["cloud.project"].create({"name": f"Mig1245 {name}"})
        inst = self.env["cloud.instance"].create({
            "name": name, "project_id": project.id,
            "environment": "production", "backup_backend_id": backend.id,
        })
        if applied_tz is not None:
            self.env.flush_all()
            self.env.cr.execute(
                "UPDATE cloud_instance SET applied_config_snapshot = %s::jsonb"
                " WHERE id = %s",
                (f'{{"answers": {{"backup_tz": "{applied_tz}"}}}}', inst.id),
            )
        return inst

    def _row(self, inst, when, kind="chain", chain_start=None):
        """A backup row of *inst* at *when* (``YYYY-MM-DD HH:MM:SS``)."""
        return self.Backup.create({
            "instance_id": inst.id, "backup_type": "Full", "kind": kind,
            "backup_time": when, "chain_start": chain_start,
        })

    def _migrate(self):
        """Run the migration as an update from 1.0.244 does."""
        self.env.flush_all()
        # The snapshots were written in SQL: read from the database, as an update does.
        self.env.invalidate_all()
        self.migration.migrate(self.env.cr, "1.0.244")
        self.env.invalidate_all()

    def test_a_summer_and_a_winter_time_of_madrid(self):
        inst = self._instance("mig-madrid", backend_tz="Europe/Madrid")
        summer = self._row(inst, "2026-07-15 12:02:00", chain_start="2026-07-15 12:00:00")
        winter = self._row(inst, "2026-01-15 03:00:00")
        self._migrate()
        self.assertEqual(summer.backup_time, datetime(2026, 7, 15, 10, 2))
        self.assertEqual(summer.chain_start, datetime(2026, 7, 15, 10, 0))
        self.assertEqual(winter.backup_time, datetime(2026, 1, 15, 2, 0))

    def test_the_applied_zone_wins_over_the_destinations(self):
        """The container runs with the configuration last applied."""
        inst = self._instance(
            "mig-applied", backend_tz="UTC", applied_tz="America/New_York",
        )
        row = self._row(inst, "2026-07-15 06:02:00")
        self._migrate()
        self.assertEqual(row.backup_time, datetime(2026, 7, 15, 10, 2))

    def test_utc_rows_and_archives_are_left(self):
        utc = self._instance("mig-utc")
        utc_row = self._row(utc, "2026-07-15 10:02:00")
        madrid = self._instance("mig-archive", backend_tz="Europe/Madrid")
        archive = self._row(madrid, "2026-07-15 10:05:00", kind="archive")
        self._migrate()
        self.assertEqual(utc_row.backup_time, datetime(2026, 7, 15, 10, 2))
        self.assertEqual(archive.backup_time, datetime(2026, 7, 15, 10, 5))

    def test_an_unknown_zone_waits_for_the_listing(self):
        inst = self._instance("mig-unknown", applied_tz="Mars/Olympus")
        row = self._row(inst, "2026-07-15 12:02:00")
        with self.assertLogs(self.migration.__name__, "WARNING"):
            self._migrate()
        self.assertEqual(row.backup_time, datetime(2026, 7, 15, 12, 2))

    def test_the_repeated_hour_is_read_as_the_earlier(self):
        """25-oct-2026 02:30 in Madrid is 00:30 or 01:30 UTC: the earlier."""
        inst = self._instance("mig-fold", backend_tz="Europe/Madrid")
        row = self._row(inst, "2026-10-25 02:30:00")
        self._migrate()
        self.assertEqual(row.backup_time, datetime(2026, 10, 25, 0, 30))

    def test_a_fresh_install_converts_nothing(self):
        inst = self._instance("mig-fresh", backend_tz="Europe/Madrid")
        row = self._row(inst, "2026-07-15 12:02:00")
        self.env.flush_all()
        self.env.invalidate_all()
        self.migration.migrate(self.env.cr, "")
        self.env.invalidate_all()
        self.assertEqual(row.backup_time, datetime(2026, 7, 15, 12, 2))
