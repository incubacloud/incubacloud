"""What an instance stores: its database, its largest tables, its modules.

One row per reading of the hidden job ``measure_storage``
(``measure_storage_executor``, ``scripts/measure_storage.sh``): the size
of the instance's database and of its filestore, its ten largest tables
and, on the latest row alone, the modules it has installed with the
repository each comes from. The Overview's Storage card draws them, and
the protection of the repository lines reads the modules.

Nothing is added to ``cloud.instance`` but when its modules were last
forgotten: the card reads the latest row, so a ``browse`` of an instance
never carries the list of its modules.

The names of tables and modules come from the customer's database, so
they are untrusted data: checked against a pattern before they are
stored (``parse_storage_reading``), escaped where they are shown. An
entry whose name is out of its pattern is left out, and counted in the
job's log; the rest of the reading is kept.
"""
import json
import logging
import re
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .cloud_job import QUEUE_PRIORITY_CONTEXT

_logger = logging.getLogger(__name__)

#: Days every reading is kept: the window of the Storage card's chart. A
#: quarter covers a whole accounting close, when a database jumps
#: (4-dec-2026).
DAILY_DAYS = 90
#: Days the first reading of each ISO week is kept after those: two years
#: compare a month with the same month of the year before. Older readings
#: are removed (4-dec-2026).
WEEKLY_DAYS = 730
#: Days back the card compares the latest reading with.
DELTA_DAYS = 30
#: Days without a reading of a running instance before the card says so:
#: three daily readings that failed (4-dec-2026).
STALE_DAYS = 3
#: Most modules a reading may list: an Odoo with every module of Odoo,
#: Enterprise and the OCA it uses installed stays well under it
#: (4-dec-2026).
MAX_MODULES = 5000
#: Most bytes the script's output may take: 5,000 modules with their
#: dependencies fit (4-dec-2026).
MAX_OUTPUT_BYTES = 512 * 1024
#: The largest tables a reading lists (``TABLES`` in the script).
MAX_TABLES = 10
#: The queue_job priority of the readings the daily cron queues: after the
#: probes of ``root.bg`` (``instance_health``, ``host_metrics``: 10, the
#: ``low`` tier's). The cron queues one for every instance at once, and a
#: probe that waited behind the whole batch would report an instance late.
#: Measure now and Fit to installed keep the type's priority: a person waits
#: for them (4-dec-2026).
CRON_QUEUE_PRIORITY = 20

#: The states of a module the reading lists: installed, or about to be.
MODULE_STATES = ("installed", "to upgrade", "to remove", "to install")
#: Origins that are no repository line: Odoo's own modules, Doodba's
#: private directory, modules only the database has, modules with no code.
SPECIAL_ORIGINS = ("odoo", "private", "imported", "missing")
#: A module's technical name: a Python package's.
_MODULE_RE = re.compile(r"^[A-Za-z0-9_]{1,128}$")
#: A table's name: what an Odoo model or a person in psql may make.
_TABLE_RE = re.compile(r"^[A-Za-z0-9_$][A-Za-z0-9_$ .-]{0,62}$")
#: A repository's alias: the directory of custom/src it is cloned into.
_ALIAS_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$")


def _size(value, what):
    """Return *value* as a size in bytes, or raise.

    :param value: what the reading holds
    :param str what: the key, for the message
    :rtype: int
    :raises ValueError: when it is not a whole number of bytes
    """
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{what} is not a size in bytes")
    return value


class _OddName(Exception):
    """An entry of a reading whose name is out of its pattern: left out."""


def _table(row):
    """Return one table of a reading, checked.

    :param row: what the reading holds for the table
    :rtype: dict
    :raises _OddName: when its name is no table name
    :raises ValueError: when another value is not as the script prints it
    """
    if not isinstance(row, dict):
        raise ValueError("a table is not an object")
    name = row.get("name")
    if not isinstance(name, str):
        raise ValueError("a table has no name")
    if not _TABLE_RE.match(name):
        raise _OddName
    rows = row.get("rows")
    return {
        "name": name,
        "bytes": _size(row.get("bytes"), "a table's bytes"),
        "index_bytes": _size(row.get("index_bytes"), "a table's index_bytes"),
        "rows": None if rows is None else _size(rows, "a table's rows"),
    }


def _module(row):
    """Return one module of a reading, checked, and how many names it dropped.

    A dependency whose name is no module name is dropped from its list.

    :param row: what the reading holds for the module
    :return: ``(module, dropped)``
    :rtype: tuple
    :raises _OddName: when its name is no module name, or its origin no
        repository's alias
    :raises ValueError: when another value is not as the script prints it
    """
    if not isinstance(row, dict):
        raise ValueError("a module is not an object")
    name = row.get("name")
    origin = row.get("origin")
    if not isinstance(name, str) or not isinstance(origin, str):
        raise ValueError("a module has no name or no origin")
    if not _MODULE_RE.match(name) or not (
        origin in SPECIAL_ORIGINS or _ALIAS_RE.match(origin)
    ):
        raise _OddName
    if row.get("state") not in MODULE_STATES:
        raise ValueError(f"module {name} has an unknown state")
    if not isinstance(row.get("auto_install"), bool):
        raise ValueError(f"module {name} has no auto_install")
    depends = row.get("depends")
    if not isinstance(depends, list) or not all(isinstance(dep, str) for dep in depends):
        raise ValueError(f"module {name} has no list of dependencies")
    kept = [dep for dep in depends if _MODULE_RE.match(dep)]
    return {
        "name": name,
        "state": row["state"],
        "auto_install": row["auto_install"],
        "origin": origin,
        "depends": kept,
    }, len(depends) - len(kept)


def parse_storage_reading(stdout):
    """Return the reading ``measure_storage.sh`` printed, checked.

    Its last line that opens a JSON object; whatever came before it (a
    warning of the image's Python) is skipped. Every size must be a whole
    number of bytes, or the whole reading is refused. The names come from
    the customer's database: a table, a module or a dependency whose name
    is out of its pattern is left out, and counted in ``dropped``, so that
    one odd name does not cost the instance its reading (4-dec-2026).

    :param str stdout: the script's standard output
    :return: ``db_bytes``, ``filestore_bytes`` (0 unless measured),
        ``filestore_status`` (``measured``, ``timed_out`` or ``unread``),
        ``tables``, ``modules`` and ``dropped``, how many entries were
        left out
    :rtype: dict
    :raises ValueError: when there is no reading, or one not as the
        script prints it, saying what is wrong
    """
    stdout = stdout or ""
    if len(stdout.encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise ValueError("the output is larger than 512 KB")
    line = next(
        (
            text.strip() for text in reversed(stdout.splitlines())
            if text.strip().startswith("{")
        ),
        None,
    )
    if line is None:
        raise ValueError("the output holds no reading")
    try:
        data = json.loads(line)
    except ValueError as exc:
        raise ValueError("the reading is not JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("the reading is not an object")
    tables = data.get("tables")
    if not isinstance(tables, list) or len(tables) > MAX_TABLES:
        raise ValueError(f"the reading holds no list of at most {MAX_TABLES} tables")
    modules = data.get("modules")
    if not isinstance(modules, list) or len(modules) > MAX_MODULES:
        raise ValueError(
            f"the reading holds no list of at most {MAX_MODULES} modules",
        )
    if data.get("filestore_timed_out") is True:
        filestore_bytes, status = 0, "timed_out"
    elif data.get("filestore_bytes") is None:
        filestore_bytes, status = 0, "unread"
    else:
        filestore_bytes = _size(data["filestore_bytes"], "filestore_bytes")
        status = "measured"
    dropped = 0
    kept_tables = []
    for row in tables:
        try:
            kept_tables.append(_table(row))
        except _OddName:
            dropped += 1
    kept_modules = []
    for row in modules:
        try:
            module, odd_depends = _module(row)
        except _OddName:
            dropped += 1
            continue
        kept_modules.append(module)
        dropped += odd_depends
    return {
        "db_bytes": _size(data.get("db_bytes"), "db_bytes"),
        "filestore_bytes": filestore_bytes,
        "filestore_status": status,
        "tables": kept_tables,
        "modules": kept_modules,
        "dropped": dropped,
    }


def _iso(moment):
    """Return a naive UTC datetime as ISO 8601 UTC, as the panel's other readings.

    :param datetime moment: a stored datetime
    :rtype: str
    """
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class CloudInstanceStorage(models.Model):
    """One reading of what an instance stores."""

    _name = "cloud.instance.storage"
    _description = "Instance Storage Reading"
    _order = "measured_at desc, id desc"

    def init(self):
        """Create the index on (instance_id, measured_at).

        Odoo 19 declares it with ``models.Index``; Odoo 18 has no such
        declaration, so the index is created here, under the name Odoo 19
        gives it.
        """
        super().init()
        self.env.cr.execute(
            "CREATE INDEX IF NOT EXISTS cloud_instance_storage_instance_measured_at_idx "
            "ON cloud_instance_storage (instance_id, measured_at)"
        )

    instance_id = fields.Many2one(
        "cloud.instance",
        required=True,
        ondelete="cascade",
        readonly=True,
    )
    measured_at = fields.Datetime(
        required=True,
        default=fields.Datetime.now,
        readonly=True,
    )
    db_bytes = fields.Float(
        string="Database Bytes",
        readonly=True,
        help="pg_database_size of the instance's database.",
    )
    filestore_bytes = fields.Float(
        readonly=True,
        help="Size of the instance's filestore; 0 unless it was measured "
             "(Filestore Status).",
    )
    filestore_status = fields.Selection(
        [
            ("measured", "Measured"),
            ("timed_out", "Took too long"),
            ("unread", "Could not be read"),
        ],
        required=True,
        default="measured",
        readonly=True,
        help="Whether the filestore's size was read. A float field reads "
             "an empty value as 0, so the status says what 0 means.",
    )
    # Not prefetched: the chart reads the sizes of up to 180 rows and
    # none of these.
    tables = fields.Json(
        readonly=True,
        prefetch=False,
        help="The largest tables: name, bytes, index_bytes, rows.",
    )
    modules = fields.Json(
        readonly=True,
        prefetch=False,
        help="The modules installed or about to be, with the repository "
             "each comes from. Kept on the latest reading of the instance "
             "alone, and emptied when its database is replaced.",
    )
    missing_hints = fields.Json(
        readonly=True,
        prefetch=False,
        help="Of the modules with no code, those a subfolder of one of the "
             "instance's repositories holds and its line does not declare: "
             "name, alias, path.",
    )

    @api.model
    def _record_reading(
        self, instance, reading, measured_at=None, missing_hints=None,
    ):
        """Store a reading of *instance* and trim what the retention drops.

        The reading before it gives up its modules: only the latest is
        kept (``modules``).

        :param instance: the ``cloud.instance`` measured
        :param dict reading: what ``parse_storage_reading`` returned
        :param datetime measured_at: when it was taken; now by default
        :param list missing_hints: of its modules with no code, those in
            a subfolder no line declares (``missing_hints``)
        :return: the new row
        """
        measured_at = measured_at or fields.Datetime.now()
        Storage = self.sudo()
        row = Storage.create({
            "instance_id": instance.id,
            "measured_at": measured_at,
            "db_bytes": reading["db_bytes"],
            "filestore_bytes": reading["filestore_bytes"],
            "filestore_status": reading["filestore_status"],
            "tables": reading["tables"],
            "modules": reading["modules"],
            "missing_hints": missing_hints or False,
        })
        Storage._forget_modules(instance, keep=row)
        Storage._trim(instance, measured_at)
        return row

    @api.model
    def _forget_modules(self, instance, keep=None):
        """Empty the modules of every reading of *instance* but *keep*.

        In SQL: a Json field cannot be searched, and writing every row of
        the instance each day would read all their lists first.

        :param instance: a ``cloud.instance``
        :param keep: the row whose list stays, or None for none
        """
        self.flush_model(["modules", "instance_id"])
        self.env.cr.execute(
            "UPDATE cloud_instance_storage SET modules = NULL"
            " WHERE instance_id = %s AND id != %s AND modules IS NOT NULL",
            (instance.id, keep.id if keep else 0),
        )
        self.invalidate_model(["modules"])

    @api.model
    def _trim(self, instance, now):
        """Remove the readings of *instance* the retention no longer keeps.

        Every reading of the last ``DAILY_DAYS`` days; before that, up to
        ``WEEKLY_DAYS`` days back, the first reading of each ISO week;
        nothing older. Run by the job that stores a reading, on the rows
        of its instance alone: there is no purge cron.

        :param instance: a ``cloud.instance``
        :param datetime now: the moment the windows are counted from
        """
        daily_from = now - timedelta(days=DAILY_DAYS)
        weekly_from = now - timedelta(days=WEEKLY_DAYS)
        rows = self.sudo().search(
            [("instance_id", "=", instance.id), ("measured_at", "<", daily_from)],
            order="measured_at asc, id asc",
        )
        weeks = set()
        dropped = self.sudo().browse()
        for row in rows:
            week = row.measured_at.isocalendar()[:2]
            if row.measured_at < weekly_from or week in weeks:
                dropped |= row
            else:
                weeks.add(week)
        dropped.unlink()

    def _storage_filestore(self):
        """Return the filestore's size, or None when it was not measured.

        :rtype: int | None
        """
        self.ensure_one()
        if self.filestore_status != "measured":
            return None
        return int(self.filestore_bytes)

    def _storage_latest(self, details):
        """Return this reading as the card shows it, with its changes in 30 days.

        The change is against the newest reading at least ``DELTA_DAYS``
        older; None when there is none yet, or a size is missing on
        either side.

        :param bool details: whether to add the tables, each with its
            change, and the modules
        :rtype: dict
        """
        self.ensure_one()
        before = self.search([
            ("instance_id", "=", self.instance_id.id),
            ("measured_at", "<=", self.measured_at - timedelta(days=DELTA_DAYS)),
        ], limit=1)
        filestore = self._storage_filestore()
        filestore_before = before._storage_filestore() if before else None
        modules = self.modules or None
        answer = {
            "measured_at": _iso(self.measured_at),
            "db_bytes": int(self.db_bytes),
            "db_delta_30d": (
                int(self.db_bytes - before.db_bytes) if before else None
            ),
            "filestore_bytes": filestore,
            "filestore_timed_out": self.filestore_status == "timed_out",
            "filestore_delta_30d": (
                filestore - filestore_before
                if filestore is not None and filestore_before is not None
                else None
            ),
            "missing_modules": (
                [m["name"] for m in modules if m["origin"] == "missing"]
                if modules is not None else None
            ),
            # Of those, the ones a subfolder of a repository holds that its
            # line does not declare: ``{name, alias, path}``.
            "missing_hints": (
                (self.missing_hints or []) if modules is not None else None
            ),
            # Installed modules the lines as they are do not serve, from
            # this reading, reading nothing remote (R-DBSIZE capa 2,
            # ``cloud_instance_coverage``).
            "uncovered_modules": (
                self.instance_id._uncovered_installed_names(modules)
                if modules is not None else None
            ),
        }
        if details:
            sizes = {t["name"]: t["bytes"] for t in (before.tables or [])} if before else {}
            answer["tables"] = [
                {
                    **table,
                    "delta_30d": (
                        table["bytes"] - sizes[table["name"]]
                        if table["name"] in sizes else None
                    ),
                }
                for table in self.tables or []
            ]
            answer["modules"] = modules
        return answer


class CloudInstance(models.Model):
    _inherit = "cloud.instance"

    storage_forgotten_at = fields.Datetime(
        readonly=True,
        copy=False,
        help="When the modules read from this instance were last forgotten "
             "because its database was replaced. A reading that began "
             "before it read the old database, and is not stored.",
    )

    # Private: ``ir.cron`` runs it as the platform; nothing calls it
    # through ``call_kw``.
    @api.private
    @api.model
    def cron_measure_storage(self):
        """Queue a storage reading for every deployed instance that runs.

        Daily: the card draws one point a day. A stopped instance is not
        woken to be measured; its last reading stays, with its date. Nor is
        one whose last reading has not ended: it may wait for the
        instance's jobs, and a second one would run after it
        (``_with_job_in_flight``). The cron only queues: each reading is a
        hidden job of the ``low`` channel, which bounds how many run at
        once, behind that channel's probes (:data:`CRON_QUEUE_PRIORITY`).

        :return: how many readings were queued
        :rtype: int
        """
        instances = self.search(
            [
                ("deployed", "=", True),
                ("running", "=", True),
                ("host_id", "!=", False),
            ]
            + self._periodic_maintenance_domain()
        )
        queued = 0
        waiting = instances._with_job_in_flight("measure_storage")
        Job = self.env["cloud.job"].with_context(
            **{QUEUE_PRIORITY_CONTEXT: CRON_QUEUE_PRIORITY},
        )
        for inst in instances - waiting:
            try:
                Job.enqueue(
                    inst.host_id.id, inst.id, "measure_storage",
                )
                queued += 1
            except Exception as exc:  # noqa: BLE001 — the others still get theirs
                _logger.warning(
                    "Could not enqueue measure_storage for %s: %s",
                    inst.name, exc,
                )
        return queued

    def _after_restore_hook(self, kind):
        """A replaced database is measured again, and its old modules forgotten.

        The list of modules read before no longer describes the instance,
        and the protection of its repository lines must not decide with
        it: it is emptied at once, and the moment noted
        (``storage_forgotten_at``): a reading that began before it read
        the old database and is not stored. A reading is queued, which waits for
        the instance's jobs to end, when the instance runs: a stopped one
        is not woken to be measured. Not in the middle of a move: its
        cutover calls this again, on the new server.

        :param str kind: as for core's hook
        """
        super()._after_restore_hook(kind)
        self.env["cloud.instance.storage"]._forget_modules(self)
        self.sudo().storage_forgotten_at = fields.Datetime.now()
        self._queue_storage_after_restore()

    def _queue_storage_after_restore(self):
        """Queue a reading of this instance whose database was just replaced.

        Not while a move is in flight, on an instance that does not run, or
        when a reading has not ended yet: that one reads the new database,
        unless it began before the database was replaced; then it is not
        stored (``storage_forgotten_at``) and the next reading lists the
        modules.

        :return: the ``cloud.job`` id, or None when none was queued
        """
        self.ensure_one()
        if self.move_origin_host_id or not self.host_id or not self.running:
            return None
        if self._with_job_in_flight("measure_storage"):
            return None
        return self.env["cloud.job"].sudo().enqueue(
            self.host_id.id, self.id, "measure_storage",
        )

    def _storage_measuring(self):
        """Return this instance's reading that has not ended, or an empty recordset.

        :return: a ``cloud.job``
        """
        self.ensure_one()
        Job = self.env["cloud.job"].sudo()
        return Job.search([
            ("instance_id", "=", self.id),
            ("job_type_id.code", "=", "measure_storage"),
            ("state", "in", Job._active_states),
        ], order="id desc", limit=1)

    def _storage_measure_blocked(self):
        """Return why this instance cannot be measured now, or None.

        :return: ``not_deployed``, ``stopped`` or None
        """
        self.ensure_one()
        if not (self.deployed and self.host_id):
            return "not_deployed"
        if not self.running:
            return "stopped"
        return None

    def _measure_storage_now(self):
        """Queue a reading of this instance for the person who asks.

        One that has not ended is answered instead of a second one. Queued
        with the caller's rights: ``cloud.job.enqueue`` holds the role the
        type asks for (``_job_type_min_group``).

        :return: the ``cloud.job`` id
        :rtype: int
        :raises UserError: when the instance is not deployed or not running
        """
        self.ensure_one()
        blocked = self._storage_measure_blocked()
        if blocked == "not_deployed":
            raise UserError(_(
                "This instance is not deployed, so there is nothing to "
                "measure yet."
            ))
        if blocked == "stopped":
            raise UserError(_("Start the instance to measure it."))
        running = self._storage_measuring()
        if running:
            return running.id
        return self.env["cloud.job"].enqueue(
            self.host_id.id, self.id, "measure_storage",
        )

    def _storage_answer(self, window="90d", details=False):
        """Return what the Storage card and its details show of this instance.

        :param str window: ``90d`` or ``2y``, the window of ``series``
        :param bool details: whether ``latest`` carries the tables and the
            modules
        :return: see ``/cloud/get_instance_storage``
        :rtype: dict
        :raises UserError: for another window
        """
        self.ensure_one()
        windows = {"90d": DAILY_DAYS, "2y": WEEKLY_DAYS}
        if window not in windows:
            raise UserError(_("Unknown window: choose 90 days or 2 years."))
        Storage = self.env["cloud.instance.storage"].sudo()
        now = fields.Datetime.now()
        rows = Storage.search(
            [
                ("instance_id", "=", self.id),
                ("measured_at", ">=", now - timedelta(days=windows[window])),
            ],
            order="measured_at asc, id asc",
        )
        latest = Storage.search([("instance_id", "=", self.id)], limit=1)
        measuring = self._storage_measuring()
        blocked = self._storage_measure_blocked()
        return {
            "window": window,
            "can_measure": self.env["cloud.security.mixin"]._has_cloud_group(
                "group_cloud_consultant",
            ),
            "measure_blocked": blocked,
            "measuring": {
                "job_id": measuring.id,
                "waiting": self.env["cloud.job"]._scope_busy(self.id, None),
            } if measuring else None,
            "stale": bool(
                latest and not blocked
                and latest.measured_at < now - timedelta(days=STALE_DAYS)
            ),
            "latest": latest._storage_latest(details) if latest else None,
            "series": [
                {
                    "measured_at": _iso(row.measured_at),
                    "db_bytes": int(row.db_bytes),
                    "filestore_bytes": row._storage_filestore(),
                }
                for row in rows
            ],
        }

