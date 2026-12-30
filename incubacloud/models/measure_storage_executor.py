"""Measure what an instance stores: database, tables, modules, filestore.

A hidden job (``cloud.job._hidden_job_types``) the daily cron, the
Storage card's "Measure now" and a replaced database queue
(``cloud_instance_storage``). It reads the instance's own database through
its odoo container (``scripts/measure_storage.sh``) and stores one row of
``cloud.instance.storage``.

A failed reading is quiet, as ``read_last_login``'s: a stopped container
or a server having a bad minute is no incident, nothing is stored, and
the next day's reading tries again. The card says when the last reading
is too old.

The log keeps the verdict alone, as ``instance_health``'s: the script's
output carries the list of modules, up to 512 KB, and one job a day per
instance kept for the history's 180 days would make the job log the
heaviest thing of the panel.
"""
import asyncio

from odoo import fields

from ._repo_requirements import _repo_alias, fetch_repo_addon_dirs
from .abstract_executor import AbstractSSHExecutor
from .cloud_instance_storage import parse_storage_reading

_LABEL = "Measure storage"


class MeasureStorageExecutor(AbstractSSHExecutor):
    """Read an instance's sizes, largest tables and installed modules."""

    _job_type = "measure_storage"
    # It reads the database through the stack: not while a deploy, a
    # rebuild, a restore or a delete rewrites or removes it.
    _waits_for_instance_jobs = True

    # While the reading runs (``run``) its log is held in memory, until it
    # ends (``_log_settled``). A reading stored (``_verdict``) keeps only
    # its verdict; any other keeps its whole log.
    _log_settled = True
    _verdict = None
    # When the reading began to read the database (``run``): one that began
    # before its modules were last forgotten read the database a restore
    # has since replaced (``on_success``).
    _read_since = None

    def _inst(self):
        """Return the instance this job measures."""
        return self.job.instance_id

    def _instance_still_fits(self):
        """Whether the instance is still deployed, once it is idle.

        Not whether it runs: after a restore the panel learns that a
        little later than the restore ends, and the reading itself says
        when the container is down.

        :rtype: bool
        """
        return bool(self._inst().deployed)

    def run(self):
        """Run the reading holding its log until it ends (``_async_entry``).

        Notes when it began (``_read_since``), on the panel's clock as
        ``storage_forgotten_at`` is.

        :returns: what ``AbstractExecutor.run`` returns
        """
        self._log_settled = False
        self._read_since = fields.Datetime.now()
        return super().run()

    async def _async_entry(self):
        """Run the reading, then let its held log through.

        :raises Exception: whatever the reading raised; a reading that
            raised has no verdict, so its log is kept whole
        """
        try:
            await super()._async_entry()
        except BaseException:
            self._verdict = None
            raise
        finally:
            self._log_settled = True

    def _flush_logs(self):
        """Write the log once the reading has ended, whole unless it was stored.

        :returns: number of ``cloud.job.log.chunk`` rows created
        """
        if not self._log_settled:
            return 0
        if self._verdict:
            self._log_buffer[:] = [(self._verdict, "system")]
        return super()._flush_logs()

    def get_commands(self):
        """Return the single reading command.

        The values go through as script arguments, and the database
        password in a file of the job's directory
        (``_queue_private_file``): an argument is in the host's process
        list and in whatever logs the SSH session.
        """
        inst = self._inst()
        password_file = self._queue_private_file(
            "db_password", inst.sudo().postgres_password or "",
        )
        return [
            (
                _LABEL,
                self.run_script("measure_storage.sh", [
                    self._inst_dir(inst),
                    inst.doodba_project_name or inst.name,
                    inst.postgres_dbname or "prod",
                    inst.postgres_username or "odoo",
                    password_file,
                ]),
            ),
        ]

    async def on_success(self, results):
        """Store the reading, or say why it was refused or dropped.

        A refused reading stores nothing and keeps the whole log: the
        names in it come from the customer's database, and one that does
        not match its pattern is not shown anywhere; an entry left out for
        its name is counted in the verdict, never named. A reading that
        began before the instance's modules were last forgotten read the
        database a restore has replaced since: it is dropped, so that the
        protection of the repository lines does not decide with it.
        """
        stdout = results.get(_LABEL, {}).get("stdout", "")
        try:
            reading = parse_storage_reading(stdout)
        except ValueError as exc:
            self._sys(f"✗ The reading was refused: {exc}. Nothing was stored.")
            return
        forgotten = self._inst().storage_forgotten_at
        if self._read_since and forgotten and self._read_since < forgotten:
            self._sys(
                "The instance's database was replaced while it was read: "
                "nothing was stored."
            )
            self._requeue_after_drop()
            return
        self.env["cloud.instance.storage"].sudo()._record_reading(
            self._inst(), reading,
            missing_hints=await self._missing_hints(reading["modules"]),
        )
        filestore = (
            f"{reading['filestore_bytes']} bytes"
            if reading["filestore_status"] == "measured"
            else "not measured" if reading["filestore_status"] == "unread"
            else "not measured in time"
        )
        self._verdict = (
            f"Measured: database {reading['db_bytes']} bytes, filestore "
            f"{filestore}, {len(reading['modules'])} modules."
        )
        dropped = reading["dropped"]
        if dropped == 1:
            self._verdict += (
                " 1 entry left out: its name is not a table or module name."
            )
        elif dropped:
            self._verdict += (
                f" {dropped} entries left out: their name is not a table or "
                "module name."
            )
        self._sys(self._verdict)

    async def _missing_hints(self, modules):
        """Return the modules with no code that a subfolder no line declares holds.

        Only when the reading has modules with no code: each repository of
        the instance is read once, by folder (``fetch_repo_addon_dirs``),
        and a module of one of them found in a subfolder outside the root
        and the line's ``addons_paths`` is named with where it is. A
        repository that cannot be read gives no hint.

        :param list modules: the modules of the reading
        :return: ``[{name, alias, path}]``, by name
        :rtype: list
        """
        missing = {m["name"] for m in modules if m["origin"] == "missing"}
        if not missing:
            return []
        hints = {}
        for repo in self._inst().repo_ids:
            dirs = await asyncio.to_thread(
                fetch_repo_addon_dirs, self.env, repo.url, repo.branch or "main",
            )
            declared = {entry["path"] for entry in repo.addons_paths or ()}
            for folder, names in (dirs or {}).items():
                if not folder or folder in declared:
                    continue
                for name in missing.intersection(names):
                    hints.setdefault(name, {
                        "name": name, "alias": _repo_alias(repo.url),
                        "path": folder,
                    })
        return [hints[name] for name in sorted(hints)]

    def _requeue_after_drop(self):
        """Queue another reading in place of the one just dropped.

        Without it the instance would have no list of modules until the
        next day's cron. It goes through ``cloud.job.enqueue`` directly
        (the type is hidden, so it has no admission), only while the
        instance is still deployed and running. It cannot chain without
        end: the new reading begins after the modules were forgotten, so
        it is dropped only if another restore forgets them again. Called
        from ``on_success`` alone, so it queues on the hook's durable
        cursor (a hook helper of the executors' write rule), and as part
        of the reading still running (``bypass_running_check``), as every
        job chained from a callback is.

        Effects: queues a ``measure_storage`` job; a failure to queue is
        logged in the job's log and swallowed.
        """
        inst = self._inst()
        if not (inst.deployed and inst.running and inst.host_id):
            return
        try:
            self.env["cloud.job"].sudo().enqueue(
                inst.host_id.id, inst.id, "measure_storage",
                bypass_running_check=True,
            )
        except Exception as exc:  # noqa: BLE001 — the cron still reads it tomorrow
            self._sys(f"Could not queue another reading: {exc}")

    async def on_failure(self, results, errors):
        """Store nothing and say why.

        Deliberately quiet: a stopped instance, or a server having a bad
        minute, is the normal case rather than an incident, and hidden
        jobs raise no alert. The last reading stays as it was.
        """
        for err in errors:
            self._sys(f"✗ {err}")
        self._sys("No reading taken. The last one stays as it was.")
