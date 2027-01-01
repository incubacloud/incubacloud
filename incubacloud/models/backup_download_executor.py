from contextlib import suppress
from datetime import datetime

from ..restore_space import RESERVE_BYTES
from ._odoo_versions import script_env
from .abstract_executor import (
    STAGING_JOB_DIR_PREFIX,
    AbstractSSHExecutor,
    handoff_dir,
    dup_time_arg,
    handoff_sweep,
    validate_dup_time,
)
from .backup_delivery import BackupDeliveryMixin


def end_restore_command(archive_dir, *paths):
    """Return the command that ends a download's restore and removes it.

    In the instance's ``backup`` container, where a stop of the job ends
    the client and not duplicity. Removed from under one still running, its
    directories left it there for good, with the lock of the downloads held:
    every later one of the instance was refused until the container started
    again (1-jan-2027). So what runs with *archive_dir* is killed first,
    which the night's copy and a restore of the instance do not: they use the
    container's. An instance runs one job at a time, so a download found
    there is this job's or what a stopped one left. Nothing running, or
    nothing to remove, is not an error.

    :param str archive_dir: duplicity's archive directory of that download
    :param str paths: what to remove in the container
    :rtype: str
    """
    # ``[-]``: the pattern does not match the shell that runs this.
    return (
        "docker compose exec -T backup sh -c 'pkill -KILL -f"
        f' "[-]-archive-dir {archive_dir}"; rm -rf {" ".join(paths)}\''
    )


class RoomRefusalMixin:
    """What a job running ``backup_download.sh`` steps tells and reads of room.

    Every step that writes an archive is told the reserve to leave free
    (``_ROOM_ENV``); a step that refused for want of it fails with the
    line it wrote last, which says how much it needs and has, rather than
    its exit status (``_room_error``).
    """

    #: What every step that writes the archive is told to leave free
    #: (``backup_download.sh``, ``restore_space.RESERVE_BYTES``).
    _ROOM_ENV = {"IC_RESERVE_BYTES": RESERVE_BYTES}

    #: Percent of the largest size the panel read of an instance's database
    #: (and of its files) that a restore counts when the database is not on
    #: the server, or is the empty one a failed restore left, and there is
    #: nothing to measure (``backup_download.sh``,
    #: ``store_room``): the backup may have been taken when it was larger,
    #: or the instance may have grown since its last daily reading.
    _LAST_SIZE_MARGIN_PERCENT = 125

    #: The sizes ``_read_last_sizes`` found, read once before the steps are
    #: built (``before_execute``): ``(database, files)``, each None when no
    #: reading holds it. Nothing while it has not run.
    _last_sizes = (None, None)

    def _read_last_sizes(self):
        """Keep the sizes the panel last read of this instance, for ``_last_size_env``.

        For a restore from the store of an instance whose database may be
        gone: the script counts them only when the database is not on the
        server or is the empty one a failed restore left (it refuses
        connections), and refuses the restore when they are missing. The largest reading
        kept (``cloud.instance.storage``: every day of a quarter, a week at
        a time after that, two years) with a margin
        (``_LAST_SIZE_MARGIN_PERCENT``), not the latest, which may be of an
        instance already shrunk or emptied. A reading of no database size
        counts for nothing, and a filestore not measured (took too long,
        could not be read) is none: its ``0`` says nothing.
        """
        Storage = self.env["cloud.instance.storage"].sudo()
        domain = [("instance_id", "=", self.job.instance_id.id)]
        margin = self._LAST_SIZE_MARGIN_PERCENT
        db = Storage.search(
            domain + [("db_bytes", ">", 0)], order="db_bytes desc", limit=1,
        )
        files = Storage.search(
            domain + [("filestore_status", "=", "measured")],
            order="filestore_bytes desc", limit=1,
        )
        self._last_sizes = (
            int(db.db_bytes) * margin // 100 if db else None,
            int(files.filestore_bytes) * margin // 100 if files else None,
        )

    def _last_size_env(self, with_files):
        """Return the sizes ``_read_last_sizes`` kept, as script environment.

        :param bool with_files: whether the restore brings the files too
        :return: ``IC_LAST_DB_BYTES``, and ``IC_LAST_FILES_BYTES`` with
            *with_files*, each only when a reading held it
        :rtype: dict
        """
        db, files = self._last_sizes
        found = {}
        if db is not None:
            found["IC_LAST_DB_BYTES"] = db
        if with_files and files is not None:
            found["IC_LAST_FILES_BYTES"] = files
        return found

    #: The exit status of a step of ``backup_download.sh`` that refused for
    #: want of free disk (its ``EXIT_NO_ROOM``): the job's error is then the
    #: line the step wrote last, which says how much it needs and has.
    _EXIT_NO_ROOM = 26

    #: What the script writes before each error line (``lib/common.sh``).
    _ERROR_MARK = "[incubacloud] ERROR: "

    #: The last error line each step wrote, by label (``_keep_error``).
    _said_of = None

    #: What duplicity writes before the cause of the failure it stops on.
    _FATAL_MARK = "Fatal Error: "

    #: The cause in the last such line each step wrote, by label
    #: (``_keep_error``).
    _fatal_of = None

    #: Read by ``parse_results`` from lines a step apart wrote: an attempt
    #: that resumes the job reads its log from where the last one parked
    #: and would not see them again.
    _carried = ("_said_of", "_fatal_of")

    async def on_stdout(self, line):
        """Log *line*, and keep it if it is an error of the running step.

        :param str line: a line of the running step's output; a step apart
            hands its whole log over here, stderr included
        """
        await super().on_stdout(line)
        self._keep_error(line)

    async def on_stderr(self, line):
        """Log *line*, and keep it if it is an error of the running step.

        :param str line: a line the running step wrote on stderr
        """
        await super().on_stderr(line)
        self._keep_error(line)

    def _keep_error(self, line):
        """Keep *line* as the last error of the running step, if it is one.

        An error line of the scripts, and apart duplicity's ``Fatal Error:``
        line, whose cause the job's error then gives (``_room_error``).

        :param str line: a line the step wrote
        """
        text = (line or "").strip()
        step = getattr(self, "_running_step", None)
        if text.startswith(self._ERROR_MARK) and text[len(self._ERROR_MARK):]:
            if self._said_of is None:
                self._said_of = {}
            self._said_of[step] = text[len(self._ERROR_MARK):]
        elif text.startswith(self._FATAL_MARK) and text[len(self._FATAL_MARK):]:
            if self._fatal_of is None:
                self._fatal_of = {}
            self._fatal_of[step] = text[len(self._FATAL_MARK):].strip()

    def _room_error(self, label, status):
        """Return the error of step *label*, which exited with *status*.

        :param str label: the step's label
        :param int status: its exit status, not 0
        :rtype: str
        """
        said = (self._said_of or {}).get(label)
        if status == self._EXIT_NO_ROOM and said:
            return said
        # duplicity's own cause (``Backup source host has changed.``)
        # rather than the status of the job runner that ran it.
        fatal = (self._fatal_of or {}).get(label)
        if fatal:
            return f"'{label}' failed: {fatal}"
        return f"'{label}' exited with status {status}"


class BackupDownloadExecutor(
    BackupDeliveryMixin, RoomRefusalMixin, AbstractSSHExecutor,
):
    """Download an exact-state backup as a ZIP file.

    Production: restore the requested timestamp from duplicity/S3 in
    the ``backup`` container, then ``cp`` it out and zip it. Asking for
    ``time='live'`` instead takes an on-demand dump of the current DB —
    the "data as of this second" option, at the cost of a pg_dump on a
    running production, and the only path available when the instance
    has no backup backend configured.

    Non-production: there is no historical snapshot store, so the only
    supported times are ``'latest'`` and ``'live'`` (synonyms there) and
    the executor takes a live dump of the current DB via
    ``click-odoo-backupdb`` running in the ``odoo`` container (with the
    job's drop directory bind-mounted so the ZIP lands directly on the
    host — same pattern as ``BackupCreateExecutor``).

    Payload:
        time: duplicity timestamp, 'latest', or 'live' (on-demand dump)
        download_type: 'dump' (SQL only) or 'all' (DB + filestore)
        handoff: 'host' to leave the ZIP on the host for the next job
            in the chain (``restore_instance`` mode ``from_host``)
            instead of downloading it into an ``ir.attachment``. The
            attachment relay round-trips the whole archive through the
            core's RAM (base64) and database; the handoff never moves
            it at all. Absent = the attachment behaviour, which remains
            the right one when a *person* is the consumer (the job's
            download button in the SPA), delivered as the setting Backup
            downloads says (``BackupDeliveryMixin``).
    """

    _job_type = "backup_download"

    #: The dump, what the backup store gives back and the archive made of
    #: them, the size of the database and its files: on the disk of
    #: ``restore_space.STAGING_ROOT``, not in a ``/tmp`` that may be a
    #: small tmpfs (18-nov-2026), as the handoff it becomes
    #: (``HANDOFF_PREFIX``).
    _job_dir_prefix = STAGING_JOB_DIR_PREFIX

    def _inst(self):
        return self.job.instance_id

    def _handoff(self):
        """Whether this job stages the ZIP on the host for a chained
        restore instead of attaching it (payload ``handoff='host'``)."""
        return (self.job.payload or {}).get('handoff') == 'host'

    @property
    def _outcome_needs_room(self):
        """Whether the closing hooks may fetch the archive through the panel.

        Not for a handoff, which leaves it on its server, nor when the
        setting Backup downloads keeps it off the panel
        (``_may_fetch_into_panel``). An attempt that ran long leaves that
        fetch to a fresh one (``OUTCOME_ROOM_FACTOR``).

        :rtype: bool
        """
        return not self._handoff() and self._may_fetch_into_panel()

    def _live(self):
        """Whether this download is a dump of the database as it runs.

        :rtype: bool
        """
        return (
            self._inst().environment != 'production'
            or (self.job.payload or {}).get('time') == 'live'
        )

    def _tmp_dir(self):
        """Return where a restored backup is packaged: the job's directory.

        :rtype: str
        """
        return self._job_path("bkdl")

    def _tmp_archive(self):
        """Return where the archive is built: in the job's own directory.

        Its drop directory when a container writes it. A handoff's too:
        only at the end is it handed over (``_handover_step``).

        :rtype: str
        """
        if self._live():
            return f"{self._drop_dir()}/backup.zip"
        return self._job_path("backup.zip")

    def _handover_step(self):
        """Return the step that hands a handoff's archive over, or ().

        Into :func:`handoff_dir`, which the restore recomputes from this
        job's id and which outlives this job's own directory. Last, and
        stopping the run when it fails: a restore must never find an
        archive that was not handed over whole.

        :rtype: tuple
        """
        if not self._handoff():
            return ()
        return ((
            "Hand the archive over",
            self.run_script(
                "backup_download.sh",
                [
                    "handover", self._inst_dir(self._inst()),
                    self._tmp_archive(), handoff_dir(self.env, self.job.id),
                ],
            ),
            {"stop_on_failure": True},
        ),)

    async def before_execute(self, transport):
        inst = self._inst()
        if not inst:
            raise ValueError("backup_download job has no instance_id")
        payload = self.job.payload or {}
        if payload.get('handoff') not in (None, 'host'):
            raise ValueError(
                f"Invalid 'handoff' value: {payload['handoff']!r}."
                " Expected 'host' or absent."
            )
        if not payload.get('time'):
            raise ValueError("Missing 'time' in job payload.")
        # 'latest' means no --time flag → duplicity uses the most recent.
        # Validate the format up-front: the value flows verbatim into a
        # shell command (``--time "<value>"``) so it must be free of
        # quotes, whitespace and shell metacharacters.
        validate_dup_time(payload['time'])
        # Non-prod has no historical snapshots — only ``latest`` and its
        # explicit synonym ``live`` (= a fresh dump on demand) are
        # meaningful there.  Reject early so the SPA can surface a clear
        # error instead of bombing on SSH with "service backup is not
        # running".
        if (
            inst.environment != 'production'
            and payload['time'] not in ('latest', 'live')
        ):
            raise ValueError(
                "Non-production instances do not retain historical"
                " backups; only time='latest' or time='live' (a dump of"
                " the current state) is supported."
            )
        if self._handoff():
            # What chains that never reached their restore left: a day
            # old, this account's, best effort.
            with suppress(Exception):
                await transport.run(handoff_sweep(self.env, self.job.host_id))
        if self._live():
            # The dump's container writes there.
            await self._ensure_drop_dir(transport)
        else:
            # Restored and packaged in the job's directory.
            await self._ensure_job_dir(transport)
            self._read_last_sizes()

    def get_commands(self):
        inst = self._inst()
        d = self._inst_dir(inst)
        payload = self.job.payload or {}
        raw_time = payload['time']
        mode = payload.get('download_type', 'dump')
        dbname = inst.postgres_dbname or 'prod'
        archive = self._tmp_archive()

        # Live dump via click-odoo-backupdb directly into the job's drop
        # directory (one step, no separate ``cp`` needed).  Same binary
        # handles both filestore modes via --filestore / --no-filestore
        # so we keep a single codepath.  The binary writes a ZIP that
        # already matches the layout expected by ``_download_zip``.
        #
        # Taken for every non-prod instance (no snapshot store exists)
        # and for production when the caller explicitly asks for
        # ``time='live'`` — the duplicity path below is untouched.
        #
        # The dump, the restore from the store and the packaging run apart
        # on the server (12-nov-2026): with a large database each takes
        # longer than a request is given. The handover is a ``mv``.
        if inst.environment != 'production' or raw_time == 'live':
            return [
                (
                    "Create live backup",
                    self.run_script(
                        "backup_download.sh",
                        [
                            "live-dump", d, dbname, archive,
                            "all" if mode == 'all' else "db",
                        ],
                        env=script_env(inst.odoo_version) | self._ROOM_ENV,
                    ),
                    {"stop_on_failure": True, "detached": True},
                ),
                *self._handover_step(),
            ]

        tmp_dir = self._tmp_dir()

        # Production: restore inside the backup container, then copy out.
        # The restore is told the reserve too: it writes the backup on
        # Docker's disk, and refuses, writing nothing, when that and its
        # packaging would not leave it free. Nothing is packaged after a
        # restore that failed: what the container holds then is not the
        # backup asked for.
        if mode == 'dump':
            return [
                (
                    "Restore SQL from backup",
                    self.run_script(
                        "backup_download.sh",
                        ["restore-sql", d, dbname, dup_time_arg(raw_time), archive],
                        env=self._ROOM_ENV | self._last_size_env(False),
                    ),
                    {"stop_on_failure": True, "detached": True},
                ),
                (
                    "Extract and package",
                    self.run_script(
                        "backup_download.sh",
                        ["package-sql", d, dbname, tmp_dir, archive],
                        env=self._ROOM_ENV,
                    ),
                    {"detached": True},
                ),
                *self._handover_step(),
            ]

        # mode == 'all': full restore (DB + filestore)
        return [
            (
                "Restore full from backup",
                self.run_script(
                    "backup_download.sh",
                    ["restore-full", d, dbname, dup_time_arg(raw_time), archive],
                    env=self._ROOM_ENV | self._last_size_env(True),
                ),
                {"stop_on_failure": True, "detached": True},
            ),
            (
                "Extract and package",
                self.run_script(
                    "backup_download.sh",
                    ["package-full", d, dbname, tmp_dir, archive],
                    env=self._ROOM_ENV,
                ),
                {"detached": True},
            ),
            *self._handover_step(),
        ]

    def parse_results(self, results):
        """Return an error for each step that failed.

        A step refused for want of free disk says, as the step wrote it,
        how much it needs and how much the server has, rather than its
        exit status: the dialogs of a download, a clone, a refresh and a
        move, and the agents, show this (the review of 18-nov-2026, L1).

        :param dict results: the steps that ran, by label
        :rtype: list
        """
        return [
            self._room_error(label, data.get('exit_status', 1))
            for label, data in results.items()
            if data.get('exit_status', 1) != 0
        ]

    async def after_commands(self, transport, results):
        if self._handoff():
            if not self._handoff_awaited():
                # Its restore was cancelled while this ran: the removal
                # that cancellation queued found nothing to remove yet.
                # Best effort, like the sweep: the archive is already
                # on the host, and a connection lost right here must not
                # fail a job that did its work; the day's sweep takes it.
                removed = False
                with suppress(Exception):
                    await transport.run(
                        f"rm -rf {handoff_dir(self.env, self.job.id)}"
                    )
                    removed = True
                self._sys(
                    "The restore this backup was for will not run: the "
                    "backup was removed from the host."
                    if removed else
                    "The restore this backup was for will not run: the "
                    "backup could not be removed from the host now; the "
                    "day's sweep takes it."
                )
                return
            # The chained restore consumes (and removes) the archive
            # where it lies; nothing crosses the wire here. Its path is
            # not written to the log: no other account should learn it.
            self._sys("✓ Backup handed over on the host for the next job.")
            return
        await self._download_zip(transport)

    def _handoff_awaited(self):
        """Whether a restore may still come for this job's handoff.

        Read on a cursor of its own: the restore is cancelled in another
        transaction, after this job's started. Only the restores of this
        job's chain that name it count; when there are none — a handoff
        asked for outside a chain — there is no telling, and the
        day-old sweep decides.

        :rtype: bool
        """
        with self._durable_env() as env:
            job = env["cloud.job"].sudo().browse(self.job.id).exists()
            if not job.queue_chain_key:
                return True
            restores = job.search([
                ("queue_chain_key", "=", job.queue_chain_key),
                ("job_type_id.code", "=", "restore_instance"),
            ]).filtered(lambda r: str(
                (r.payload or {}).get("source_job_id")
            ) == str(job.id))
            if not restores:
                return True
            return any(
                r.state in job._active_states for r in restores
            )

    async def _download_zip(self, transport):
        """Deliver the packaged ZIP as the setting Backup downloads says."""
        inst = self._inst()
        payload = self.job.payload or {}
        raw = payload.get('time', 'unknown')
        # 'latest' and 'live' name a moment rather than a timestamp, so
        # the filename gets the wall clock instead of the literal word.
        time_label = (
            datetime.now().strftime('%Y%m%dT%H%M%S')
            if raw in ('latest', 'live') else raw
        )
        mode = payload.get('download_type', 'dump')
        suffix = 'full' if mode == 'all' else 'dump'
        filename = f"{inst.name}-backup-{time_label}-{suffix}.zip"
        await self._deliver(transport, self._tmp_archive(), filename)

    async def on_success(self, results):
        if self._handoff():
            self._sys("✓ Backup ready for the chained restore.")
            return
        self._sys(self._ready_line())

    #: The steps whose script empties and fills the backup container's
    #: ``/tmp/bkdl`` (``backup_download.sh``, ``CTR_TMP``), with duplicity's
    #: archive directory beside it (``CTR_ARCHIVE``).
    _RESTORE_LABELS = ("Restore SQL from backup", "Restore full from backup")

    def _restored_in_backup(self, results):
        """Whether a step of this run may have left a backup in the container.

        A production download restores in the ``backup`` container, where
        the package step removes it. A restore that failed leaves what it
        got back there, and so does a package step that never ran. Not a
        live dump, which has no such container, nor a restore refused for
        want of room (exit status ``_EXIT_NO_ROOM``), which wrote and
        emptied nothing: whatever is there then is another job's.

        :param dict results: what the steps answered, by label
        :rtype: bool
        """
        if self._live():
            return False
        # A stop does not count the step it found running among the results.
        ran = {self._running_step: {}} | (results or {})
        return any(
            label in self._RESTORE_LABELS
            and data.get('exit_status') != self._EXIT_NO_ROOM
            for label, data in ran.items()
        )

    async def on_abort(self, exc):
        """A download cut off halfway is closed as one whose step failed.

        A step out of its time, or a worker that died, ends the run with
        no outcome, and duplicity goes on in the container: once a step
        ran, ``on_failure`` removes what its restore left in the ``backup``
        container. Before its steps nothing is touched. A run that parks
        for a later attempt never gets here.

        :param Exception exc: what stopped the run
        """
        await self._fail_cut_off_run(exc)

    async def on_failure(self, results, errors):
        """Say what failed, and remove what the restore left in the container.

        Best effort: a cleanup that fails never hides the failure.

        :param dict results: what the steps answered, by label
        :param list errors: what failed
        """
        if self._restored_in_backup(results):
            with suppress(Exception):
                async with self._host_record.get_transport() as transport:
                    await transport.run(
                        f"cd {self._inst_dir(self._inst())} && "
                        + end_restore_command(
                            "/tmp/bkdl-archive", "/tmp/bkdl", "/tmp/bkdl-archive",
                        )
                    )
        for err in errors:
            self._sys(f"✗ {err}")
