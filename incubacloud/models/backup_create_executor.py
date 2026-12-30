from datetime import datetime

from odoo import _, fields

from ._odoo_versions import script_env
from .abstract_executor import AbstractSSHExecutor
from .backup_delivery import BackupDeliveryMixin
from .backup_download_executor import RoomRefusalMixin


def failed_backup_note(job):
    """Return what a restore left behind by the backup taken before it says.

    A production's restore is chained after a ``backup_create``; when that
    failed, the restore never runs and ``on_never_run`` writes this line,
    so the restore's log tells why and that nothing changed rather than
    only that a step failed. The step's error is its queue job's, which
    the runner stores with the ``failed`` state that ends the chain.

    :param job: the ``cloud.job`` that will never run
    :return: the translated line, or ``""`` when no backup of its chain
        failed before it
    :rtype: str
    """
    job = job.sudo()
    if not job.queue_chain_key:
        return ""
    failed = job.env["cloud.job"].search([
        ("queue_chain_key", "=", job.queue_chain_key),
        ("id", "<", job.id),
        ("state", "=", "failed"),
        ("job_type_id.code", "=", "backup_create"),
    ], order="id desc", limit=1)
    if not failed:
        return ""
    error = (failed.queue_job_id.exc_message or "").strip().rstrip(".")
    return job.env._(
        "Nothing was restored: the backup taken first failed (job %(job)s):"
        " %(error)s. Your data is as it was.",
        job=failed.id,
        error=error or job.env._("no cause was recorded"),
    )


def backup_taken_first(job):
    """Return the backup the chain of a restore took before it, if any.

    :param job: the ``cloud.job`` of the restore
    :return: its chain's ``backup_create`` that ended well and copied
        something, or an empty recordset
    """
    job = job.sudo()
    if not job.queue_chain_key:
        return job.browse()
    backup = job.search([
        ("queue_chain_key", "=", job.queue_chain_key),
        ("id", "<", job.id),
        ("state", "=", "done"),
        ("job_type_id.code", "=", "backup_create"),
    ], order="id desc", limit=1)
    if (backup.result or {}).get("nothing_copied"):
        return job.browse()
    return backup


class BackupCreateExecutor(
    BackupDeliveryMixin, RoomRefusalMixin, AbstractSSHExecutor,
):
    """Create a manual backup.

    Production instances: triggers the duplicity jobrunner inside the
    backup container (full backup to the instance's backup destination).

    Non-production instances: uses click-odoo-backupdb inside the odoo
    container to create a ZIP (DB + filestore), then delivers it as the
    setting Backup downloads says (``BackupDeliveryMixin``), with a
    2-hour TTL, in a ``cloud.instance.backup`` row of its own. The dump
    is told the reserve to leave free, as a download's, and refuses
    saying so when the server's disk cannot take it
    (``RoomRefusalMixin``).
    """

    _job_type = "backup_create"

    #: The exit of ``backup_create.sh`` when the destination holds copies
    #: of another source and the panel did not let it accept the change,
    #: or cannot attribute the previous name to this instance.
    _EXIT_FOREIGN_SOURCE = 27

    #: The exit of ``backup_create.sh`` when another copy runs in the
    #: backup container (its own nightly one): nothing was dumped.
    _EXIT_BUSY = 28

    #: The exit of ``backup_create.sh`` when the override's guard refused
    #: the copy (``cloud.instance._backup_copy_jobs``): the database could
    #: not be dumped in this run, and nothing was copied. 29 is kept for
    #: the backup key's renewal, which this executor will run too.
    _EXIT_NO_DUMP = 30

    #: What ``backup_create.sh`` writes before what it read of a changed
    #: source: ``REBIND <current> <previous>`` when it took the copy again
    #: accepting it, ``FOREIGN <previous>`` when it refused.
    _REBIND_MARK = "[incubacloud] REBIND "
    _FOREIGN_MARK = "[incubacloud] FOREIGN "

    #: What ``backup_create.sh`` writes, exiting 0, when the database is the
    #: empty one a failed restore leaves: nothing was copied.
    _NO_DATABASE_MARK = "[incubacloud] NO-DATABASE"

    #: Whether it wrote it.
    _no_database = False

    #: ``(current, previous)`` of a copy taken again (``REBIND``).
    _rebound = None

    #: The previous source of a copy refused (``FOREIGN``).
    _foreign_source = None

    #: Why the panel did not let the script take a chain over
    #: (``_rebind_args``): ``shared`` when another instance holds the
    #: path, ``unapplied`` when the server may copy to another path than
    #: the panel's; None when it let it.
    _rebind_refusal = None

    #: Set before the step or read from its lines, and read by
    #: ``parse_results`` and ``on_success``: the step runs apart, and an
    #: attempt that resumes the job neither builds its commands again nor
    #: reads the lines before the point it parked at.
    _carried = (
        "_rebound", "_foreign_source", "_rebind_refusal", "_no_database",
    )

    def _inst(self):
        return self.job.instance_id

    def _is_production(self):
        return self._inst().environment == 'production'

    @property
    def _outcome_needs_room(self):
        """Whether the closing hooks may fetch the archive through the panel.

        Only outside production: a production's copy goes to the backup
        store; and not when the setting Backup downloads keeps it off the
        panel (``_may_fetch_into_panel``). An attempt that ran long leaves
        that fetch to a fresh one (``OUTCOME_ROOM_FACTOR``).

        :rtype: bool
        """
        return not self._is_production() and self._may_fetch_into_panel()

    def _remote_tmp(self):
        """Return where the dump lands: the job's drop directory.

        :rtype: str
        """
        return f"{self._drop_dir()}/backup.zip"

    async def before_execute(self, transport):
        inst = self._inst()
        if not inst:
            raise ValueError("backup_create job has no instance_id")
        if not inst.deployed:
            raise ValueError("Instance is not deployed.")
        if not self._is_production():
            # The dump's container writes there.
            await self._ensure_drop_dir(transport)

    def get_commands(self):
        inst = self._inst()
        d = self._inst_dir(inst)

        # Apart on the server (12-nov-2026), in both forms: a large
        # database, with its filestore, takes longer than a request is
        # given. Stopped, it is the ``docker compose`` client that goes;
        # what runs in the container goes on, as attached.
        if self._is_production():
            # The container's job runner, taken once more accepting a
            # changed source name when the copies under the path can only
            # be this instance's (``backup_create.sh``).
            return [
                (
                    "Create backup",
                    self.run_script(
                        "backup_create.sh", ["run", d, *self._rebind_args()],
                    ),
                    {"detached": True},
                ),
            ]

        # Non-production: the series' dump tool in a transient ``run
        # --rm`` container with the job's drop directory bind-mounted, so
        # the ZIP lands directly on the host at ``remote_tmp`` and a
        # separate ``docker compose cp`` step is unnecessary. ``run --rm`` (as opposed to
        # ``exec``) also works when the odoo service is stopped — e.g.
        # after a failed restore left the instance in error state but the
        # operator still wants to grab a backup of the current DB before
        # iterating. ``with_filestore`` is forced through ``bool()``
        # because the value picks the dump's scope — never let an
        # arbitrary string flow into the invocation. The same script as
        # the download's live dump, so the two cannot drift.
        with_filestore = bool(
            (self.job.payload or {}).get('with_filestore', True)
        )
        dbname = inst.postgres_dbname or 'prod'
        return [
            (
                "Create backup",
                self.run_script(
                    "backup_download.sh",
                    [
                        "live-dump", d, dbname, self._remote_tmp(),
                        "all" if with_filestore else "db",
                    ],
                    env=script_env(inst.odoo_version) | self._ROOM_ENV,
                ),
                {"stop_on_failure": True, "detached": True},
            ),
        ]

    def _rebind_args(self):
        """Return what ``backup_create.sh run`` is told after the directory.

        ``1`` and the names the container may have had
        (``cloud.instance._possible_backup_hostnames``) when a copy refused
        for a changed source may be taken again: the instance alone holds
        its backup path (``_backup_source_is_own``) and its last build
        applied that path (``_backup_dst_applied``), so the copies there
        are its own; the script then takes the chain over only when its
        previous name is one of them. ``0`` otherwise, why kept in
        ``_rebind_refusal``.

        :rtype: list
        """
        inst = self._inst()
        if not inst._backup_source_is_own():
            self._rebind_refusal = "shared"
        elif not inst._backup_dst_applied():
            self._rebind_refusal = "unapplied"
        else:
            self._rebind_refusal = None
            return ["1", *inst._possible_backup_hostnames()]
        return ["0"]

    def _keep_error(self, line):
        """Keep the error lines of the step, and what it said of a changed source.

        :param str line: a line the step wrote
        """
        super()._keep_error(line)
        text = (line or "").strip()
        if text.startswith(self._REBIND_MARK):
            names = text[len(self._REBIND_MARK):].split()
            if len(names) == 2:
                self._rebound = tuple(names)
            # The first run's cause was the changed source, which the
            # second run accepts: a failure of that one is its own.
            if self._fatal_of:
                self._fatal_of.pop(getattr(self, "_running_step", None), None)
        elif text.startswith(self._FOREIGN_MARK):
            self._foreign_source = text[len(self._FOREIGN_MARK):].strip() or "?"
        elif text == self._NO_DATABASE_MARK:
            self._no_database = True

    def parse_results(self, results):
        """Return an error for each step that failed.

        A dump refused for want of free disk says, as the step wrote it,
        how much it needs and how much the server has. A copy refused for
        copies of another source under the path says so, and what to do;
        one refused because another copy was running says to try again
        when it ends; one refused because the database could not be dumped
        says nothing was copied; one that duplicity stopped gives
        duplicity's cause.

        :param dict results: the steps that ran, by label
        :rtype: list
        """
        errors = []
        for label, data in results.items():
            status = data.get('exit_status', 1)
            if status == 0:
                continue
            if status == self._EXIT_FOREIGN_SOURCE and self._foreign_source:
                errors.append(self._foreign_source_error())
                continue
            if status == self._EXIT_BUSY and self._is_production():
                errors.append(_(
                    "Another backup of this instance is running now. "
                    "Nothing was copied: try again when it ends."
                ))
                continue
            if status == self._EXIT_NO_DUMP and self._is_production():
                errors.append(_(
                    "The backup was not taken: the instance's database could "
                    "not be dumped. Nothing was copied and the earlier backups "
                    "are as they were. Check that the instance is running and "
                    "try again; if it happens again, contact support."
                ))
                continue
            errors.append(self._room_error(label, status))
        return errors

    def _foreign_source_error(self):
        """Return the error of a copy refused for copies of another source.

        Why the panel did not let it take the chain over
        (``_rebind_refusal``), or, when it did, that the panel cannot
        attribute the copies' name to this instance: none of the names
        it knows the container by (``_possible_backup_hostnames``). Not
        that the instance never had it: a domain replaced and removed
        before 1.0.249, and rebuilt since, named the container after a
        host the panel no longer keeps.

        :return: the translated error
        :rtype: str
        """
        previous = self._foreign_source
        if self._rebind_refusal == "shared":
            return _(
                "The backup was refused: the backup destination keeps "
                "copies made from another source (%(previous)s), and "
                "this instance does not have that path to itself. "
                "Nothing was written. Give the instance a backup path "
                "of its own or contact support.",
                previous=previous,
            )
        if self._rebind_refusal == "unapplied":
            return _(
                "The backup was refused: the backup destination keeps "
                "copies made from another source (%(previous)s), and the "
                "panel cannot confirm that the server copies to the "
                "instance's current backup path: it changed, or the "
                "instance was not rebuilt since. Nothing was written. "
                "Rebuild the instance and take the backup again, or "
                "contact support.",
                previous=previous,
            )
        return _(
            "The backup was refused: the backup destination keeps copies "
            "made from another source (%(previous)s), a name the panel "
            "cannot attribute to this instance. Nothing was written. "
            "Contact support.",
            previous=previous,
        )

    async def after_commands(self, transport, results):
        if not self._is_production():
            await self._download_backup(transport)

    async def on_success(self, results):
        """Say where a production's copy went, and that its chain was taken over.

        A copy ``backup_create.sh`` took again accepting the source's new
        name (``REBIND``) is said in the log and kept in the audit trail.
        A production without a database (``NO-DATABASE``) had nothing to
        copy: said too, and kept in the job's ``result``, so that nobody
        takes it for a copy (``backup_taken_first``). It is no failure: the
        restore that follows in its chain is what gives it one.

        :param dict results: the steps that ran, by label
        """
        if self._no_database:
            self._write_own_job({"result": {"nothing_copied": True}})
            self._sys(_(
                "No backup was taken: the instance has no database, because"
                " its last restore failed. The earlier backups are as they"
                " were."
            ))
            return
        if self._is_production():
            if self._rebound:
                current, previous = self._rebound
                inst = self._inst()
                self._sys(self._rebind_message(current, previous))
                self.env["cloud.audit.log"].sudo().create({
                    "action": "Backup chain taken over",
                    "instance_id": inst.id,
                    "host_id": inst.host_id.id or False,
                    "project_id": inst.project_id.id or False,
                    "job_id": self.job.id,
                    "details": (
                        f"Backup of {inst.name} taken again with"
                        f" --allow-source-mismatch: the copies under"
                        f" {inst.instance_backup_dst} were made as"
                        f" {previous}, the container is now {current}."
                    ),
                })
            self._sys(self._created_in_destination())

    def _rebind_message(self, current, previous):
        """Return the log line of a copy taken again accepting a changed source.

        duplicity refused the chain under the path because its copies were
        made under the container's previous name.

        :param str current: the container's name now
        :param str previous: the name the chain's copies were made under
        :return: the translated line
        :rtype: str
        """
        return _(
            "The backup destination kept copies made under another name of "
            "the backup container (%(previous)s; now %(current)s), because "
            "the instance changed domain. The backup was taken again once, "
            "accepting the change, and the chain goes on.",
            previous=previous, current=current,
        )

    def _created_in_destination(self):
        """Return the log line of a production's copy, naming where it went.

        The instance's backup destination by its name and its type as the
        destination form shows it (S3 compatible or SFTP), so the line is
        true for either.

        :return: the translated line
        :rtype: str
        """
        backend = self._inst().effective_backup_backend.sudo()
        if not backend:
            return _("✓ Backup created.")
        types = dict(
            backend._fields["backend_type"]._description_selection(backend.env)
        )
        return _(
            "✓ Backup created in the backup destination '%(name)s' (%(type)s).",
            name=backend.name,
            type=types.get(backend.backend_type, backend.backend_type),
        )

    async def _download_backup(self, transport):
        """Deliver the non-production copy, recorded as a backup row.

        The row is written with the attachment (:meth:`_delivery_rows`).
        """
        inst = self._inst()
        ts = datetime.now().strftime('%Y%m%dT%H%M%S')
        filename = f"{inst.name}-backup-{ts}.zip"
        await self._deliver(transport, self._remote_tmp(), filename)
        self._sys(self._ready_line())

    def _delivery_rows(self, attachment_id, size):
        """Return the backup row of the copy, written with its attachment.

        With the archive's size as the server measured it. Committed
        together with the attachment, before the archive leaves the
        server: a row that fails leaves neither, and the archive where it
        was (``BackupDeliveryMixin._store_in_panel``).

        :param int attachment_id: the attachment
        :param int size: the archive's size
        :return: the ``cloud.instance.backup`` row's values
        :rtype: list
        """
        return [('cloud.instance.backup', {
            'instance_id': self._inst().id,
            'kind': 'archive',
            'backup_type': 'Full',
            'backup_time': fields.Datetime.now(),
            'attachment_id': attachment_id,
            'with_filestore': bool(
                (self.job.payload or {}).get('with_filestore', True)
            ),
            'size': size,
        })]

    async def on_failure(self, results, errors):
        for err in errors:
            self._sys(f"✗ {err}")
