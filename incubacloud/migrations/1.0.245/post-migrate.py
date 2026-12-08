"""Post-migrate for 1.0.245 — the backup sets' times are kept in UTC.

Until 1.0.244 ``backup_list`` read ``duplicity collection-status`` in the
backup container's zone (the destination's Timezone, ``backup_tz``) and kept
that local time as if it were UTC. From this version the listing runs with
``TZ=UTC`` and a restore, a download or a neutralized download hands the time
to duplicity with ``Z``. The chain rows already stored are converted here
from the zone they were listed in to UTC, so a restore asked for before the
next listing names the set it shows.

The zone is the one the instance's backup container runs with: the
``backup_tz`` answer of the configuration last applied
(``applied_config_snapshot``), or, for an instance without one, its
destination's current Timezone. A row listed in UTC is left as it is. An
unknown zone leaves its rows as they are and is logged. The hour a summer
time ends repeats; a time in it is read as the first one, the earlier, so
a restore before the next listing never takes a later set.

Either way the next ``backup_list`` (daily, or on opening the backups) puts
the rows right: it keeps a row whose time it lists, deletes the others and
creates the sets it finds. Archive rows (``kind = 'archive'``) were written
with ``fields.Datetime.now()``, in UTC, and are not touched.
"""
import logging

import pytz

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def container_tz(instance):
    """Return the zone name *instance*'s backup container lists its sets in.

    :param instance: a ``cloud.instance``
    :return: the ``backup_tz`` of the configuration last applied, else the
        destination's, else ``UTC``
    :rtype: str
    """
    answers = (instance.applied_config_snapshot or {}).get("answers")
    applied = answers.get("backup_tz") if isinstance(answers, dict) else None
    return applied or instance.effective_backup_backend.backup_tz or "UTC"


def local_to_utc(value, zone):
    """Return the naive local *value* of *zone* as a naive UTC datetime.

    :param datetime.datetime value: a time as duplicity printed it in *zone*
    :param zone: a ``pytz`` zone
    :return: the same instant in UTC, without a zone
    :rtype: datetime.datetime
    """
    try:
        aware = zone.localize(value, is_dst=None)
    except pytz.AmbiguousTimeError:
        # The repeated hour: the first, summer one, is the earlier instant.
        aware = zone.localize(value, is_dst=True)
    except pytz.NonExistentTimeError:
        # duplicity never prints one; kept for a hand-edited row.
        aware = zone.localize(value, is_dst=False)
    return aware.astimezone(pytz.utc).replace(tzinfo=None)


def convert_chain_rows(env):
    """Convert every chain row listed in a zone other than UTC to UTC.

    :param env: an environment as the superuser
    :return: the number of rows converted
    :rtype: int
    """
    cr = env.cr
    cr.execute(
        """
        SELECT id, instance_id, backup_time, chain_start
          FROM cloud_instance_backup
         WHERE kind = 'chain'
        """
    )
    rows_by_instance = {}
    for row_id, instance_id, backup_time, chain_start in cr.fetchall():
        rows_by_instance.setdefault(instance_id, []).append(
            (row_id, backup_time, chain_start)
        )
    converted = 0
    for instance_id, rows in rows_by_instance.items():
        instance = env["cloud.instance"].browse(instance_id)
        name = container_tz(instance)
        if name in pytz.all_timezones_set:
            zone = pytz.timezone(name)
        else:
            _logger.warning(
                "1.0.245: instance %s lists its backups in an unknown zone %r;"
                " its %s row(s) wait for the next listing",
                instance_id, name, len(rows),
            )
            continue
        changed = 0
        for row_id, backup_time, chain_start in rows:
            new_time = local_to_utc(backup_time, zone)
            new_start = local_to_utc(chain_start, zone) if chain_start else None
            if (new_time, new_start) == (backup_time, chain_start):
                # Listed in UTC, or in a zone at UTC's offset then.
                continue
            cr.execute(
                """
                UPDATE cloud_instance_backup
                   SET backup_time = %s, chain_start = %s
                 WHERE id = %s
                """,
                (new_time, new_start, row_id),
            )
            changed += 1
        if changed:
            _logger.info(
                "1.0.245: instance %s: %s backup row(s) from %s to UTC",
                instance_id, changed, name,
            )
        converted += changed
    return converted


def migrate(cr, version):
    """Convert the stored backup sets' times from the container's zone to UTC.

    :param cr: database cursor
    :param str version: the version being updated from; empty on a fresh install
    """
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    converted = convert_chain_rows(env)
    _logger.info("1.0.245: %s backup row(s) converted to UTC", converted)
