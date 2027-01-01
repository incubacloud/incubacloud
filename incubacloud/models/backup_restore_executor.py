import logging

from odoo import _

from ._admin_password import LABEL_ADMIN_PASSWORD, AdminPasswordMixin
from ._concurrency import is_concurrency_error
from ._restore_left import (
    DATABASE_LOAD_CAP_S,
    LABEL_LET_COPY_RUN,
    RestoreLeftMixin,
)
from .backup_create_executor import failed_backup_note
from .abstract_executor import (
    COMPOSE_OP_EXIT_UNCHECKED,
    AbstractSSHExecutor,
    JobRefused,
    UnappliedRebuild,
    dup_time_arg,
    sql_escape_literal,
    validate_dup_time,
)

_logger = logging.getLogger(__name__)


class BackupRestoreExecutor(
    AdminPasswordMixin, RestoreLeftMixin, AbstractSSHExecutor,
):
    """Restore a production instance from a duplicity backup.

    Follows the documented doodba restore flow:
    1. Stop Odoo
    2. duplicity restore --time TIME --force
    3. dropdb
    4. createdb
    5. psql -f of the backup's dump, set apart in 2 from the file the
       container's own daily copy writes
    6. The instance's own address as ``web.base.url``, if asked
    7. click-odoo-update, unless the instance's ``auto_update`` is off
    8. Odoo's default admin password, if the backup still has it,
       replaced with a random one (``_admin_password``)
    9. docker compose up -d
    10. The container's daily copy, held since 2, may run

    Payload:
        time: duplicity timestamp (e.g. '2026-03-19T02:00:00')
        reset_base_url: write the instance's address over the copy's, for
            an archived instance that comes back
            (``cloud.instance.revive``). Skipped when it has no domain.
    """

    _job_type = "backup_restore"

    #: From the drop of the database on a stop is refused: stopped there
    #: the database is left missing, half loaded or half updated, and the
    #: stop kills the ``docker compose exec`` client while ``psql`` goes on
    #: in the container (``cloud.job._no_return_refusal``).
    _no_return_from = "Drop database"

    #: ``backup_restore.sh``'s exit while a copy of the instance runs.
    _EXIT_BUSY = 28

    #: Its exit on a backup without a complete dump of the database, before
    #: the drop.
    _EXIT_NO_DUMP = 30

    def _inst(self):
        return self.job.instance_id

    def _backup_running_text(self):
        """Return the text of a restore refused for a copy that runs.

        :rtype: str
        """
        return _(
            "A backup of this instance is running on its server."
            " Nothing was restored: wait until it ends."
        )

    async def _refuse_running_backup(self, transport, d):
        """Refuse the restore while a copy runs in the backup container.

        Its own cron's, above all: it dumps the database into the file the
        restore is about to load (``backup_restore.sh``). Asked before
        Odoo stops; the restore's step asks again.

        :param transport: the open transport
        :param str d: the instance's directory on the server
        :raises JobRefused: while one runs
        """
        command = self.run_script("backup_restore.sh", ["refuse-busy", d])
        await self._upload_scripts(transport)
        result = await transport.run(command, timeout=120)
        if result.exit_status == self._EXIT_BUSY:
            raise JobRefused(self._backup_running_text())

    async def before_execute(self, transport):
        inst = self._inst()
        if not inst:
            raise ValueError(
                "backup_restore job has no instance_id"
            )
        if inst.environment != 'production':
            raise ValueError(
                "Backup restore is only supported for production"
                " instances. Use Restore Database for non-production."
            )
        payload = self.job.payload or {}
        if not payload.get('time'):
            raise ValueError("Missing 'time' in job payload.")
        # The value flows into
        # ``sh -c 'dup restore --time "<value>" --force ...'``;
        # validating the format up-front is the only defense against
        # shell injection through this field.
        validate_dup_time(payload['time'])
        # Before anything stops: the update and the start below would use
        # what a rebuild left unapplied on the server (#96).
        await self._refuse_unapplied_rebuild(
            transport, self._inst_dir(inst), "restoring it",
        )
        await self._refuse_running_backup(transport, self._inst_dir(inst))
        if inst.auto_update:
            self._say_update_target(inst)

    def get_commands(self):
        inst = self._inst()
        d = self._inst_dir(inst)
        payload = self.job.payload or {}
        time = payload['time']
        # ``validate_dup_time`` admits 'latest' for the download jobs,
        # which leave the flag out for it. ``dup restore --time`` takes
        # the value as it comes and only knows 'now': the revive of an
        # archived copy asks for 'latest' and failed here on every try.
        if time == 'latest':
            time = 'now'
        # The panel's times are UTC: duplicity gets them with ``Z``.
        time = dup_time_arg(time)
        dbname = inst.postgres_dbname or 'prod'

        cmds = [
            (
                "Stop Odoo",
                self.run_script("compose_op.sh", [d, "stop", "odoo"]),
            ),
            (
                "Restore from backup",
                self.run_script("backup_restore.sh", ["restore", d, dbname, time]),
                # Abort before dropdb/createdb: a failed restore must never
                # fall through to destroying the production database and
                # then importing a stale/absent SQL dump. Apart on the
                # server (12-nov-2026): duplicity fetches the whole backup
                # from the store, which takes longer than an hour for a
                # large one (31-dec-2026). Before the drop: a stop is
                # still accepted.
                {
                    "stop_on_failure": True, "detached": True,
                    "timeout": DATABASE_LOAD_CAP_S,
                },
            ),
            (
                "Drop database",
                self.run_script("backup_restore.sh", ["dropdb", d, dbname]),
                {"stop_on_failure": True},
            ),
            (
                "Create database",
                self.run_script("backup_restore.sh", ["createdb", d, dbname]),
                {"stop_on_failure": True},
            ),
            (
                "Import SQL",
                self.run_script("backup_restore.sh", ["import-sql", d, dbname]),
                # Apart on the server, past the point of no return: a large
                # database loads for longer than a request is given.
                {
                    "stop_on_failure": True, "detached": True,
                    "timeout": DATABASE_LOAD_CAP_S,
                },
            ),
        ]
        # Before anything boots an Odoo on the database.
        base_url = self._base_url() if payload.get('reset_base_url') else ""
        if base_url:
            cmds.append((
                "Reset base URL",
                self.run_script("restore.sh", [
                    "set-base-url", d, inst.postgres_username or "odoo",
                    dbname, sql_escape_literal(base_url),
                    "http://localhost:8069",
                ]),
            ))
        # The backup was taken under the code of its day; the instance
        # runs today's, and a revive rebuilds it from its branch. Its
        # modules are brought up to that code before Odoo serves it, as
        # a rebuild would — unless this instance's rebuilds leave them
        # alone (``auto_update`` off).
        if inst.auto_update:
            cmds.append(self._update_restored_modules_step(d, inst))
        # Not fatal: the stack starts on the restored database all the
        # same, and the instance is checked again once it runs.
        cmds.append(self._admin_password_step(d, inst, "stopped", loads=True))
        cmds.append((
            "Start instance",
            self.run_script("compose_op.sh", [d, "up"]),
            {"continue_on": (COMPOSE_OP_EXIT_UNCHECKED,)},
        ))
        # The load left the daily copy waiting, so that its dump does not
        # meet the update. Not fatal: the wait ends by itself. An update
        # that failed stops the job before this, and leaves it to that.
        cmds.append((
            LABEL_LET_COPY_RUN,
            self.run_script("backup_restore.sh", ["discard-dump", d, dbname]),
        ))
        return cmds

    def parse_results(self, results):
        # The database is restored and the stack up when only the check
        # after ``up`` failed: a warning, not a failed restore.
        results = self._accept_unchecked_compose_op(results, "Start instance")
        return [
            _(
                "The backup of that date holds no complete dump of the"
                " database. Nothing was restored: the instance keeps the"
                " database it had. Odoo was left stopped: start the instance,"
                " and restore the backup of another date."
            ) if self._had_no_dump(label, data)
            else self._backup_running_text() if self._ran_with_a_backup(label, data)
            else f"'{label}' exited with status {data.get('exit_status')}"
            for label, data in results.items()
            if data.get('exit_status', 1) != 0
            and label not in (LABEL_ADMIN_PASSWORD, LABEL_LET_COPY_RUN)
        ]

    def _ran_with_a_backup(self, label, step):
        """Whether a step is the one that found a copy running meanwhile.

        :param str label: the step's label
        :param dict step: what it answered
        :rtype: bool
        """
        return label == "Restore from backup" \
            and step.get('exit_status') == self._EXIT_BUSY

    def _had_no_dump(self, label, step):
        """Whether a step is the one that refused a backup without its dump.

        :param str label: the step's label
        :param dict step: what it answered
        :rtype: bool
        """
        return label == "Restore from backup" \
            and step.get('exit_status') == self._EXIT_NO_DUMP

    async def on_success(self, results):
        self._sys(
            "✓ Database restored successfully from backup."
        )
        self._inst().write({
            'status': 'ok', **self._inst()._running_confirmed_vals(),
        })
        self._record_admin_password(results, loaded=True)
        self._call_addon_hook(
            self._inst(), '_after_restore_hook', 'backup_restore',
        )

    async def on_abort(self, exc):
        """A restore cut off halfway fails as one whose step failed.

        A connection to the host that dropped, or a step out of its time
        (its cap), ends the run with no outcome:
        Odoo stayed stopped, the database as the cut left it, and the
        instance said nothing of it. Once a step ran the restore closes
        as ``on_failure`` closes it, the step that never answered counted
        as failed. Before its steps nothing changed on the host and the
        instance keeps its status. A restore refused for a rebuild left
        unapplied is not one to try again as it is: its refusal says what
        to do instead.

        :param Exception exc: what stopped the run
        """
        await self._fail_cut_off_run(exc)
        if self._step_results is None and not isinstance(exc, UnappliedRebuild):
            self._say_restore_not_started()

    def on_never_run(self):
        """Say, when the backup taken first failed, why nothing was restored.

        The chain's ``backup_create`` failed (a changed source, a full
        destination): the line names it, gives its error and says the
        data is as it was (``failed_backup_note``).
        """
        note = failed_backup_note(self.job)
        if note:
            self.env["cloud.job.log.chunk"].sudo().create({
                "job_id": self.job.id, "content": note, "source": "system",
            })

    def _say_restore_not_started(self):
        """Say in the job log that the restore never began.

        For a run that ended before its first step (a host that would not
        connect, a refused check): the exception alone, as the log shows it,
        does not say that Odoo was not stopped and the database was not
        touched, nor what to do next. Writes one line; changes nothing else.
        """
        self._sys(_(
            "The restore did not start: no step ran on the server, so the"
            " instance stays as it was. Try the restore again; if it fails"
            " again, contact support with this job's log."
        ))

    async def on_failure(self, results, errors):
        for err in errors:
            self._sys(f"✗ {err}")
        await self._discard_dump_set_apart(results)
        self._record_admin_password(
            results, loaded="Drop database" in (results or {}),
        )
        if self._report_failed_module_update(results):
            self._inst().write({'status': 'error'})
            return
        left = self._left_after(results or {})
        if left:
            self._sys(f"⚠ {self._left_text(left)}")
        if left in ("none", "unknown"):
            self._say_backup_taken_first()
        self._inst().write({'status': 'error'})

    async def _discard_dump_set_apart(self, results):
        """Remove the backup's dump the restore set apart, if nothing will load it.

        ``Restore from backup`` leaves it in the backup container's source
        directory as ``<database>.sql.restored``, for ``Import SQL`` to load
        and remove. A restore that ends before that step (the drop or the
        creation fails, a person stops it, the connection is lost) leaves it
        there, and the container's next copies carry it. Stopped or cut
        during ``Restore from backup`` itself, duplicity goes on in the
        container: the discard is asked then too, and what still runs there
        sets nothing apart (``backup_restore.sh``). An import that
        started removes it itself, whichever way it ends, so none is asked
        once ``Import SQL`` is among the steps. A run that parks for a later
        attempt never gets here: the attempt that goes on needs the dump.

        After a stop or a cut the run's directory, its scripts in it, is
        gone; after a step that failed it is still there, and the run removes
        it once this hook returns. Either way a directory of its own for this
        command, its scripts uploaded again, removed after, and the run's
        known again. Best effort: a server that cannot be reached says so in
        the log, and the next restore of the instance removes the dump first.

        :param dict results: what the steps answered
            (``{label: {'stdout': str, 'exit_status': int}}``)
        :raise Exception: only a serialisation failure of the transaction,
            for the job to be run again
        """
        results = results or {}
        label = "Restore from backup"
        # A stop does not count the step it found running among the results.
        if label not in results and self._running_step != label:
            return
        if results.get(label, {}).get("exit_status") not in (0, None) \
                or "Import SQL" in results:
            return
        inst = self._inst()
        run_dir = (
            self._job_dir_path, self._job_dir_created, self._scripts_uploaded,
        )
        self._job_dir_path = None
        self._job_dir_created = False
        self._scripts_uploaded = False
        removed = False
        try:
            command = self.run_script("backup_restore.sh", [
                "discard-dump", self._inst_dir(inst),
                inst.postgres_dbname or "prod",
            ])
            async with self._host_record.get_transport() as transport:
                try:
                    await self._upload_scripts(transport)
                    answer = await transport.run(command, timeout=120)
                finally:
                    await self._discard_staging(transport)
            removed = answer.exit_status == 0
        except Exception as exc:
            if is_concurrency_error(exc):
                raise
            _logger.warning(
                "Restore of %s: the dump set apart was not removed: %s",
                inst.name, exc,
            )
        finally:
            (
                self._job_dir_path, self._job_dir_created,
                self._scripts_uploaded,
            ) = run_dir
        if not removed:
            self._sys(
                "⚠ The backup's dump set apart in the backup container could"
                " not be removed: the next restore of this instance removes it."
            )

    def _left_after(self, results):
        """Return what the steps left in the database's place.

        The script says it when the creation or the import fails; a step
        that never ended, or was cut, said nothing, and the import may go on
        in its container: not known.

        :param dict results: what the steps answered, by label
        :return: a state of ``_left_text``, or None when there is nothing to
            add: the database was loaded and a later step failed, or the
            error says it already (``_had_no_dump``)
        :rtype: str | None
        """
        for label, step in results.items():
            if self._had_no_dump(label, step):
                return None
        if "Drop database" not in results:
            return "intact"
        for label in ("Import SQL", "Create database"):
            step = results.get(label)
            if step is None:
                continue
            if label == "Import SQL" and step.get("exit_status") == 0:
                return None
            return self._left_by(step) or "unknown"
        # Dropped, or cut as it was; a drop that failed dropped nothing.
        if results["Drop database"].get("exit_status") in (0, None):
            return "unknown"
        return "intact"
