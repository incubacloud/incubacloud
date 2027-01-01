from contextlib import suppress
from datetime import datetime

from ._odoo_versions import script_env
from .abstract_executor import (
    STAGING_JOB_DIR_PREFIX,
    AbstractSSHExecutor,
    dup_time_arg,
    validate_dup_time,
)
from .backup_delivery import BackupDeliveryMixin
from .backup_download_executor import RoomRefusalMixin, end_restore_command


class BackupDownloadNeutralizedExecutor(
    BackupDeliveryMixin, RoomRefusalMixin, AbstractSSHExecutor,
):
    """Download a neutralized copy of a backup.

    A neutralized dump is safe for testing / troubleshooting: crons are
    disabled, mail servers archived, payment / OAuth / IAP credentials
    scrubbed, webhooks invalidated and the DB shows the red "Database
    neutralized for testing" banner. The process uses ``odoo neutralize``
    via ``click-odoo-restoredb --neutralize`` on a throwaway DB so the
    source instance is never modified.

    Works for both production (source: duplicity S3 backup at ``time``)
    and non-production (source: live DB dumped on demand when
    ``time='live'``).

    Payload:
        time: duplicity timestamp (e.g. '2026-03-19T02:00:00'),
              'latest' for the most recent S3 backup, or
              'live' to dump the current non-prod DB on the fly
        with_filestore: include filestore/ in the final ZIP (bool); in
            production, the files of the backup asked for

    The ZIP is delivered as the setting Backup downloads says
    (``BackupDeliveryMixin``).
    """

    _job_type = "backup_download_neutralized"

    #: The source dump and the neutralized archive, the size of the
    #: database and its files: on the disk of
    #: ``restore_space.STAGING_ROOT``, not in a ``/tmp`` that may be a
    #: small tmpfs (18-nov-2026).
    _job_dir_prefix = STAGING_JOB_DIR_PREFIX

    #: What the log says before the archive is fetched into the panel.
    _fetch_line = "Downloading neutralized backup to Odoo server…"

    @property
    def _outcome_needs_room(self):
        """Whether the closing hooks may fetch the archive through the panel.

        Unless the setting Backup downloads keeps it off the panel
        (``_may_fetch_into_panel``). An attempt that ran long leaves that
        fetch to a fresh one (``OUTCOME_ROOM_FACTOR``).

        :rtype: bool
        """
        return self._may_fetch_into_panel()

    def _inst(self):
        return self.job.instance_id

    def _tmp_neutral_db(self):
        return f"__ic_neutral_{self.job.id}"

    def _host_tmp_dir(self):
        """Return where the source dump is staged: the job's directory.

        It is production's, before neutralizing.

        :rtype: str
        """
        return self._job_path("bkneu")

    #: The copies of the database and its files a neutralized copy of
    #: production with them takes at once on Docker's disk: the source ZIP,
    #: the throwaway database with its files, what Odoo's dump gathers and
    #: the ZIP it makes. Refused before the store sends anything when they
    #: do not fit (``backup_download.sh``).
    _DOCKER_COPIES = 4

    #: The same without the files: the source ZIP, the dump unpacked from it
    #: (later the one made of the copy) and the throwaway database.
    _DOCKER_COPIES_DUMP = 3

    def _host_src_archive(self):
        """Return where a production backup with its files is packaged.

        :rtype: str
        """
        return self._job_path("bkneu-src.zip")

    def _prepare_full_src_steps(self, d, dbname, when):
        """Return the steps that load a whole production backup to neutralize.

        The dump and the files as an exact download packages them
        (``backup_download.sh``), then into the odoo container, where
        ``restore-neutralize`` takes them.

        :param str d: the instance's directory on the server
        :param str dbname: the production database
        :param str when: the backup's time, from ``dup_time_arg``
        :rtype: list
        """
        src = self._host_src_archive()
        opts = {"stop_on_failure": True, "detached": True}
        return [
            (
                "Restore source backup from the backup destination",
                self.run_script(
                    "backup_download.sh",
                    ["restore-full", d, dbname, when, src],
                    env=(
                        self._ROOM_ENV
                        | {"IC_DOCKER_COPIES": self._DOCKER_COPIES}
                        | self._last_size_env(True)
                    ),
                ),
                opts,
            ),
            (
                "Package source backup",
                self.run_script(
                    "backup_download.sh",
                    ["package-full", d, dbname, self._host_tmp_dir(), src],
                    env=self._ROOM_ENV,
                ),
                opts,
            ),
            (
                "Load source backup",
                self.run_script(
                    "backup_neutralized.sh", ["load-src", d, self.job.id, src],
                ),
                opts,
            ),
        ]

    def _host_tmp_archive(self):
        """Return where the neutralized archive is built.

        :rtype: str
        """
        return self._job_path("neutralized.zip")

    # ── hooks ────────────────────────────────────────────────────────────

    async def before_execute(self, transport):
        inst = self._inst()
        if not inst:
            raise ValueError(
                "backup_download_neutralized job has no instance_id"
            )
        if not inst.deployed:
            raise ValueError("Instance is not deployed.")
        payload = self.job.payload or {}
        if not payload.get('time'):
            raise ValueError("Missing 'time' in job payload.")
        # The value flows into ``--time "<value>"`` and into
        # ``sh -c 'dup restore --time "<value>" ...'``. The regex
        # below rejects whitespace, quotes, dollars, backticks and
        # semicolons — the only things that could break either shell.
        validate_dup_time(payload['time'])
        await self._ensure_job_dir(transport)
        self._read_last_sizes()

    def get_commands(self):
        inst = self._inst()
        d = self._inst_dir(inst)
        payload = self.job.payload or {}
        raw_time = payload['time']
        with_filestore = bool(payload.get('with_filestore'))
        source_dbname = inst.postgres_dbname or 'prod'
        neutral_db = self._tmp_neutral_db()
        host_tmp = self._host_tmp_dir()
        archive = self._host_tmp_archive()
        is_prod = inst.environment == 'production'

        # Steps 1 to 3 run apart on the server (12-nov-2026): with a large
        # database each takes longer than a request is given. A stop
        # sends TERM to the ``docker compose`` client; ``on_failure`` then
        # drops the throwaway database and removes the job's files.
        #
        # Step 0, production only: refuse while Odoo is stopped, as a
        # failed restore leaves it, before the store sends anything. A
        # staging's dump asks its odoo container first as it is.
        #
        # Step 1: produce a source dump on the host, landing at
        # {host_tmp}/src.zip (non-prod live, or prod packaged from the
        # backup destination). The filestore of production's backup comes
        # with it only when asked for: the whole backup is then restored.
        if is_prod and with_filestore:
            steps_prepare_src = self._prepare_full_src_steps(
                d, source_dbname, dup_time_arg(raw_time),
            )
        elif is_prod:
            steps_prepare_src = [(
                "Restore source dump from the backup destination",
                self.run_script(
                    "backup_neutralized.sh",
                    [
                        "prepare-src-prod", d, self.job.id,
                        source_dbname, dup_time_arg(raw_time), host_tmp,
                    ],
                    env=(
                        self._ROOM_ENV
                        | {"IC_DOCKER_COPIES": self._DOCKER_COPIES_DUMP}
                        | self._last_size_env(False)
                    ),
                ),
                {"stop_on_failure": True, "detached": True},
            )]
        else:
            # Non-prod: dump the live DB inside the odoo container.
            steps_prepare_src = [(
                "Dump live database",
                self.run_script(
                    "backup_neutralized.sh",
                    ["prepare-src-live", d, self.job.id,
                     source_dbname, host_tmp],
                    env=script_env(inst.odoo_version),
                ),
                {"stop_on_failure": True, "detached": True},
            )]

        # Step 2: restore into a throwaway DB with --neutralize.
        # click-odoo-restoredb runs `odoo neutralize` which executes every
        # installed module's data/neutralize.sql (crons off, mail servers
        # archived, payment/OAuth/IAP credentials scrubbed, webhooks
        # invalidated, database.is_neutralized=true → red banner).
        step_restore_neutralize = (
            "Restore and neutralize in temp DB",
            self.run_script(
                "backup_neutralized.sh",
                ["restore-neutralize", d, self.job.id, neutral_db],
                env=script_env(inst.odoo_version),
            ),
            {"stop_on_failure": True, "detached": True},
        )

        # Step 3: re-dump the neutralized DB.
        if with_filestore:
            step_redump = (
                "Create neutralized backup (DB + filestore)",
                self.run_script(
                    "backup_neutralized.sh",
                    ["redump-full", d, self.job.id, neutral_db, archive],
                    env=script_env(inst.odoo_version),
                ),
                {"stop_on_failure": True, "detached": True},
            )
        else:
            step_redump = (
                "Create neutralized backup (SQL only)",
                self.run_script(
                    "backup_neutralized.sh",
                    ["redump-sql", d, self.job.id, neutral_db,
                     host_tmp, archive],
                ),
                {"stop_on_failure": True, "detached": True},
            )

        # Step 4: drop the throwaway DB + cleanup source files.
        # Runs unconditionally via parse_results (non-stop_on_failure)
        # so cleanup still happens on the happy path.
        step_cleanup = (
            "Drop temp DB and cleanup",
            self.run_script(
                "backup_neutralized.sh",
                ["cleanup", d, self.job.id, neutral_db, host_tmp],
            ),
        )

        if is_prod:
            steps_prepare_src.insert(0, (
                "Check that Odoo is running",
                self.run_script(
                    "backup_neutralized.sh", ["check-odoo", d, self.job.id],
                ),
                {"stop_on_failure": True},
            ))

        return [
            *steps_prepare_src,
            step_restore_neutralize,
            step_redump,
            step_cleanup,
        ]

    def parse_results(self, results):
        # Cleanup step is best-effort — do not fail the job if it errors.
        return [
            self._room_error(label, data.get('exit_status'))
            for label, data in results.items()
            if label != "Drop temp DB and cleanup"
            and data.get('exit_status', 1) != 0
        ]

    async def after_commands(self, transport, results):
        await self._download_zip(transport)

    async def _download_zip(self, transport):
        """Deliver the neutralized ZIP as the setting Backup downloads says.

        ``docker compose cp`` copies a link as a link, and the neutralizing
        Odoo runs the instance's own modules: only a regular file is
        delivered (``_measure_archive``).
        """
        inst = self._inst()
        payload = self.job.payload or {}
        raw = payload.get('time', 'live')
        time_label = (
            datetime.now().strftime('%Y%m%dT%H%M%S')
            if raw in ('latest', 'live') else raw
        )
        suffix = 'full' if payload.get('with_filestore') else 'dump'
        filename = f"{inst.name}-neutralized-{time_label}-{suffix}.zip"
        await self._deliver(transport, self._host_tmp_archive(), filename)

    async def on_success(self, results):
        self._sys(self._ready_line(neutralized=True))

    async def on_abort(self, exc):
        """A download cut off halfway is closed as one whose step failed.

        A step out of its time, or a worker that died, ends the run with
        no outcome, and duplicity goes on in the container: once a step
        ran, ``on_failure`` removes the throwaway database and what its
        source left in the containers. Before its steps nothing is touched. A
        run that parks for a later attempt never gets here.

        :param Exception exc: what stopped the run
        """
        await self._fail_cut_off_run(exc)

    async def on_failure(self, results, errors):
        # Best-effort cleanup so a failed run does not leave an orphan
        # __ic_neutral_<job_id> DB or stale temp files on the host.
        inst = self._inst()
        d = self._inst_dir(inst)
        neutral_db = self._tmp_neutral_db()
        host_tmp = self._host_tmp_dir()
        archive = f"{self._host_src_archive()} {self._host_tmp_archive()}"
        # What was restored in the backup container, which only production
        # has: the dump alone, or the whole backup (``backup_download.sh``).
        in_backup = ""
        if inst.environment == 'production':
            restored = [f"/tmp/bkneu-{self.job.id}"]
            archive_dir = f"{restored[0]}/archive"
            if (self.job.payload or {}).get('with_filestore'):
                archive_dir = "/tmp/bkdl-archive"
                restored += ["/tmp/bkdl", archive_dir]
            in_backup = f" ; {end_restore_command(archive_dir, *restored)}"
        # Don't mask the original failure with a cleanup error.
        with suppress(Exception):
            async with self._host_record.get_transport() as transport:
                await transport.run(
                    f"cd {d} && docker compose exec --user root -T odoo"
                    f" sh -c 'dropdb --if-exists {neutral_db}"
                    f" && rm -rf /var/lib/odoo/filestore/{neutral_db}"
                    f" && rm -f /tmp/bkneu-src-{self.job.id}.*"
                    f" /tmp/bkneu-out-{self.job.id}.*'"
                    f"{in_backup} ; rm -rf {host_tmp} {archive}"
                )
        for err in errors:
            self._sys(f"✗ {err}")
