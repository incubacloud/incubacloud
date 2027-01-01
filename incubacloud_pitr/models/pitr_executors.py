"""The jobs of continuous recovery, each a few ``pitr.sh`` steps.

``pitr_enable``     settle, install wal-g, archiving on, first base copy
``pitr_disable``    archiving off, the agent removed
``pitr_base_backup`` daily: a base copy, then whatever left the window
``pitr_purge``      once its date came, the archive of an instance switched off
``pitr_status``     every ten minutes: what the archiver and the agent say
``pitr_restore``    the database to a moment, the filestore with it

The scripts run in the instance's directory; their output is parsed from
one marker line each (``IC_PITR_*``), never from free text. A job whose
steps did part of their work records that part too: a base copy taken
before a housekeeping step failed is a base copy.
"""
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from operator import itemgetter

import psycopg2

from odoo import fields
from odoo.tools.translate import LazyTranslate

from odoo.addons.incubacloud.models._admin_password import (
    record_admin_password_answer,
)

#: What ``admin=`` of a restore's result may say that is an answer of
#: ``admin_password.sh``; ``failed`` and ``unchecked`` are none.
_ADMIN_ANSWERS = ("changed", "own", "absent")


def keep_admin_password_answer(inst, result, job):
    """Keep on *inst* what a restore's check of its admin password found.

    Whatever the restore's end: the answer of ``admin=`` when there is
    one, else the instance stays to be checked once it runs. The restore
    emptied the state when it started (``PitrRestoreExecutor``), so this
    only fills it.

    :param inst: the ``cloud.instance`` restored
    :param dict result: the restore's ``IC_PITR_RESTORE`` fields, or its
        ``restore_`` fields of a status reading
    :param job: the ``cloud.job`` that closes the restore
    """
    admin = result.get("admin")
    record_admin_password_answer(
        inst, admin if admin in _ADMIN_ANSWERS else None, job=job,
    )
from odoo.addons.incubacloud.models._backup_dst import (
    backup_key_wait_steps,
    env_line,
)
from odoo.addons.incubacloud.models._job_server_limits import (
    attached_step_limit_seconds,
)
from odoo.addons.incubacloud.models.abstract_executor import (
    CANCELLED_WHILE_RUNNING,
    AbstractSSHExecutor,
    JobRefused,
)
from odoo.addons.incubacloud.models.backup_create_executor import (
    failed_backup_note,
)
from odoo.addons.incubacloud.models.purge_archived_executor import (
    PURGE_ARCHIVED_EXIT_ALREADY_EMPTY as PURGE_EMPTY_EXIT,
)
from odoo.addons.incubacloud.models.purge_archived_executor import (
    sftp_purge_files,
)

from ._constants import (
    ALERT_MODULES,
    ALERT_PURGE_FAILED,
    ENV_FILE,
    WALG_SHA256,
    WALG_VERSION,
)

_logger = logging.getLogger(__name__)
_lt = LazyTranslate(__name__)

ALERT_FAILING = "pitr_failing"
ALERT_LAGGING = "pitr_archive_lagging"
ALERT_BASE_MISSING = "pitr_base_missing"

#: How long one job follows a restore before handing it to the next one:
#: under the hour a job may run.
RESTORE_WAIT_S = 3000
#: Jobs that follow a restore whose process still runs, before the alert
#: says it is taking long (they go on following it).
RESTORE_FOLLOW_MAX = 8
#: Jobs that follow a restore without reaching the host, before giving up.
RESTORE_UNREACHABLE_MAX = 8
#: How long a cancel waits on the host for the restore to stop and put
#: back what it changed, in the job's own run (a worker of the job runner):
#: a phase stops in seconds and a rollback only renames, so most cancels
#: end within it; one that does not is followed by the next job. With the
#: connection's margin, within what a step in the request may last
#: (``_cancel_wait_in_run``): 0.4 of ``limit_time_real``.
CANCEL_WAIT_S = 300
#: The same wait outside the job's run: the reconciliation of lost jobs
#: (``cloud.job._cron_reconcile_lost_jobs``) runs it in the cron thread
#: the other crons wait for, and stops starting clean-ups once a pass
#: took 60 s (``_RECONCILE_HOOK_BUDGET_S``). Within that budget, with the
#: connection and the upload; a longer undo is followed by the next job.
CANCEL_WAIT_OUTSIDE_RUN_S = 30
#: What the connection, the upload and the host's first wait for the
#: process (up to 10 s) add to a cancel's wait.
CANCEL_SSH_MARGIN_S = 120
#: How long a switch on that failed or was stopped gives the host to
#: settle archiving (``pitr.sh settle``: a read and a reload, a stopped
#: database started and stopped again), on a connection of its own.
SETTLE_TIMEOUT_S = 60 + CANCEL_SSH_MARGIN_S

_CLUSTER_RE = re.compile(r"^IC_PITR_CLUSTER (\d+)", re.MULTILINE)
_BASES_RE = re.compile(r"^IC_PITR_BASES (\d+) (\[.*\])\s*$", re.MULTILINE)
_STATUS_RE = re.compile(r"^IC_PITR_STATUS (.+)$", re.MULTILINE)
_RESTORE_RE = re.compile(r"^IC_PITR_RESTORE (.+)$", re.MULTILINE)
_PURGED_RE = re.compile(r"^IC_PITR_PURGED (\d+)$", re.MULTILINE)
_SETTLED_RE = re.compile(r"^IC_PITR_SETTLED (\w+)$", re.MULTILINE)
#: The steps of ``pitr_purge``: the deletion, then the host's credentials;
#: the one step of a purge that no longer applies.
PURGE_STEP_LABEL = "Empty the switched-off archive"
PURGE_FORGET_LABEL = "Remove the recovery credentials"
PURGE_IDLE_LABEL = "Nothing to empty"
#: ``backup_purge_archived.sh``'s exit codes ``pitr_purge`` explains.
PURGE_FAILURES = {
    20: _lt("its environment never reached the server"),
    21: _lt("the storage rejected the destination's credentials"),
}
#: The steps of ``pitr_base_backup``, in the order they run.
HOUSEKEEP_LABEL = "Drop what left the window"
BASE_COPY_LABEL = "Base copy"
#: The line ``restart_db`` prints once it started odoo again.
_ODOO_RESTARTED = "IC_PITR_ODOO_RESTARTED"


def _stdout(results):
    """All the steps' output, in order."""
    return "\n".join((data.get("stdout") or "") for data in results.values())


def _ran(results, label):
    """Whether step *label* ran and exited 0."""
    return (results.get(label) or {}).get("exit_status") == 0


def _utc(raw):
    """A wal-g timestamp (``2026-10-18T22:10:27.072124Z``) as naive UTC."""
    return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(
        timezone.utc,
    ).replace(tzinfo=None, microsecond=0)


def _pairs(text):
    """``key=value`` words as a dict; other words are ignored."""
    return dict(word.split("=", 1) for word in (text or "").split() if "=" in word)


def parse_bases(stdout):
    """Return ``(cluster, bases)`` from the last ``IC_PITR_BASES`` line.

    :return: the cluster id and its base copies, oldest first, each a
        dict with at least ``backup_name`` and ``finish_time`` (naive
        UTC); ``(None, [])`` without the line
    """
    match = None
    for match in _BASES_RE.finditer(stdout or ""):
        pass
    if not match:
        return None, []
    try:
        raw = json.loads(match.group(2))
    except ValueError:
        return match.group(1), []
    bases = [
        {**b, "finish_time": _utc(b["finish_time"])}
        for b in raw if b.get("backup_name") and b.get("finish_time")
    ]
    bases.sort(key=itemgetter("finish_time"))
    return match.group(1), bases


def parse_status(stdout):
    """Return the ``IC_PITR_STATUS`` fields as a dict, or ``{}``."""
    match = _STATUS_RE.search(stdout or "")
    return _pairs(match.group(1)) if match else {}


def parse_restore(stdout):
    """Return the last ``IC_PITR_RESTORE`` line's fields, or ``{}``."""
    match = None
    for match in _RESTORE_RE.finditer(stdout or ""):
        pass
    return _pairs(match.group(1)) if match else {}


def base_timeline(base):
    """The timeline a base copy was taken on, from its name, as an int."""
    return int(base["backup_name"][5:13], 16)


def choose_base(bases, target, switches):
    """Pick the base copy and the timeline to restore *target* from.

    Each restore to a moment starts a new timeline at its promotion
    (``since``), branching off the moment it went back to (``target``).
    The history live at *target* is the timeline of the last such switch
    before it; a base copy serves if it was taken on that timeline before
    *target*, or serves the moment that timeline branched off (a copy of
    an older timeline taken after the branch holds a history that was
    abandoned). Before any switch, the timelines older than the first one.

    :param list bases: the cluster's base copies (``parse_bases``)
    :param datetime target: the moment, naive UTC
    :param list switches: the cluster's ``pitr_timelines`` entries
    :return: ``(base, timeline)``, or ``(None, None)`` when none serves
    """
    parsed = sorted(
        (
            {
                "since": fields.Datetime.to_datetime(s["since"]),
                "target": fields.Datetime.to_datetime(s["target"]),
                "timeline": int(s["timeline"], 16),
            }
            for s in switches or ()
            if s.get("since") and s.get("target") and s.get("timeline")
        ),
        key=itemgetter("since"),
    )

    def serving(at, known):
        """Bases that serve *at* given the first *known* switches, and its timeline."""
        live = None
        for index, switch in enumerate(parsed[:known]):
            if switch["since"] <= at:
                live = index
        if live is None:
            first = parsed[0]["timeline"] if parsed else None
            found = [
                b for b in bases
                if b["finish_time"] <= at
                and (first is None or base_timeline(b) < first)
            ]
            return found, None
        switch = parsed[live]
        own = [
            b for b in bases
            if b["finish_time"] <= at and base_timeline(b) == switch["timeline"]
        ]
        older, _timeline = serving(switch["target"], live)
        return own + older, switch["timeline"]

    found, timeline = serving(target, len(parsed))
    if not found:
        return None, None
    chosen = max(found, key=itemgetter("finish_time"))
    return chosen, timeline or base_timeline(chosen)


class _PitrExecutor(AbstractSSHExecutor):
    """What every continuous recovery job shares."""

    _job_type = None

    def _inst(self):
        """The instance the job is about."""
        return self.job.instance_id

    def _instance_still_fits(self):
        """The instance still running, deployed, with archiving on.

        What the watch queues its reading and its copy for
        (``cloud.instance._pitr_candidates``): read again once the
        instance's jobs have ended, since a rebuild or a restore stops it
        for a while (the metrics cron lowers ``running`` after 180 s) and
        the job waits behind it. Only the types that wait
        (``_waits_for_instance_jobs``) are asked.

        :rtype: bool
        """
        inst = self._inst()
        return bool(
            super()._instance_still_fits()
            and inst.running and inst.deployed
            and (inst.pitr_state or "off") != "off"
        )

    def _common(self):
        """``(dir, pg_user)`` for ``pitr.sh``."""
        inst = self._inst()
        return self._inst_dir(inst), inst.postgres_username or "odoo"

    def _record_pitr_bases(self, stdout):
        """Keep the window the base copies of the current cluster span.

        A listing with no copy left (a purge took them all) empties it:
        the panel offers no moment to restore to, and the next copy is
        due at once (``_pitr_base_due``). Without the line (a listing
        that failed) it is left as it was.

        Copies finished before the archive last began again after a gap
        (``pitr_resumed_at``: switched on again, back at a prefix it
        archived to before) are left out: their log ends at the gap, so
        none of them can reach a moment after it.

        :param str stdout: output holding an ``IC_PITR_BASES`` line
        :return: the cluster id read, or None
        """
        cluster, bases = parse_bases(stdout)
        if not cluster:
            return None
        resumed = self._inst().pitr_resumed_at
        if resumed:
            bases = [b for b in bases if b["finish_time"] >= resumed]
        self._inst().sudo().write({
            "pitr_cluster_id": cluster,
            "pitr_oldest_base_at": bases[0]["finish_time"] if bases else False,
            "pitr_last_base_at": bases[-1]["finish_time"] if bases else False,
        })
        return cluster

    def _record_cluster(self, cluster):
        """Archiving goes to *cluster* now; an older one is kept as history.

        A new cluster (a move, a new deploy) leaves the old one's archive
        in the bucket until it is out of the window.

        :param str cluster: the system identifier archiving now
        """
        inst = self._inst()
        previous = inst.pitr_cluster_id
        vals = {"pitr_cluster_id": cluster}
        if previous and previous != cluster:
            history = list(inst.pitr_previous_clusters or [])
            history.append({
                "id": previous,
                "until": fields.Datetime.to_string(fields.Datetime.now()),
            })
            vals |= {
                "pitr_previous_clusters": history,
                "pitr_oldest_base_at": False,
                "pitr_last_base_at": False,
            }
        inst.sudo().write(vals)

    def _pitr_alert(self, code, message, level="warning", even_if_cancelled=False,
                    audience="fleet"):
        """Raise *code* on the instance, from an outcome hook (durable).

        Not core's ``_alert``, which is about the job's host and opens a
        cursor of its own.

        :param bool even_if_cancelled: raise it from the hook closing a
            job a person cancelled too (``ic_job_cancelled``): for what
            the stop left, not for the failure the person stopped
        :param str audience: who sees it (``cloud.alert.raise_alert``)
        """
        alerts = self.env["cloud.alert"]
        if even_if_cancelled:
            alerts = alerts.with_context(ic_job_cancelled=False)
        alerts.raise_alert(
            code, message, level=level, instance=self._inst(), audience=audience,
        )

    def _pitr_resolve(self, *codes):
        """Close *codes* on the instance, from an outcome hook (durable)."""
        for code in codes:
            self.env["cloud.alert"].resolve_alert(code, instance=self._inst())

    def _follow_up_restore(self, inst):
        """Copy a restored database at once and tell the addons (``pitr``).

        Once per restore to a moment, by whichever records it first
        (``cloud.instance._pitr_record_restore``): the job that followed
        it, or the watch when it outlived its jobs. One that cannot be
        recorded, by its job alone.

        :param inst: the restored ``cloud.instance``
        """
        try:
            with inst.env.cr.savepoint():
                inst._pitr_cancel_waiting_base_copy()
        except Exception:  # noqa: BLE001 — never undo the restore's outcome
            _logger.warning(
                "Job %s: cancelling the waiting base copy of instance %s"
                " raised.", self.job.id, inst.id, exc_info=True,
            )
        # With ``sudo``, as every head of a queue is: a restore asked for
        # without superuser rights runs without them.
        self.env["cloud.job"].sudo().enqueue(
            inst.host_id.id, inst.id, "pitr_base_backup",
            payload={"full": True}, bypass_running_check=True,
        )
        self._call_addon_hook(inst, "_after_restore_hook", "pitr")

    def _judge_modules(self, result):
        """Say whether a restored database was updated to the instance's code.

        ``pitr.sh`` updates it once its files are back when the job asked
        for it (``auto_update``), and starts the instance however that
        ended: one that failed, or was cut by its time limit, runs on the
        database partly updated (the modules updated before the failure
        stay so), under code that may expect a schema it does not have. A warning says so
        and what to do; a restore that updated its database settles it.
        Nothing for a restore that did not update (``skipped``) or a
        result of a script that never did (no ``modules``).

        :param dict result: the restore's ``IC_PITR_RESTORE`` fields
        """
        modules = result.get("modules")
        inst = self._inst()
        if modules == "updated":
            self._pitr_resolve(ALERT_MODULES)
        elif modules == "failed":
            self._sys(
                f"✗ The restored database of '{inst.name}' could not be "
                f"updated to the code the instance runs: the restore's log "
                f"above names the module, or says the update ran out of "
                f"time. Odoo runs on it partly updated."
            )
            self._pitr_alert(
                ALERT_MODULES,
                _lt(
                    "'%(name)s' was restored, but its modules could not be updated "
                    "to the code it runs: Odoo serves that code over the database "
                    "partly updated, and screens that read what the code changed "
                    "may fail. The restore job's log names the module. Fix it, then"
                    " rebuild the instance with 'Auto-update modules on rebuild' "
                    "on.",
                    name=inst.name,
                ),
            )

    def _log_errors(self, errors):
        """Put a failure's errors in the job's log."""
        for err in errors:
            self._sys(f"✗ {err}")

    async def _live_line(self, line):
        """Log a line of the host's answer and write it to the job log now.

        A terminal hook runs outside ``run``'s ticks, which write the log
        while the steps run: the person who cancelled sees the host undo
        what the job did as it does.

        :param str line: a line of the command's output, stripped
        """
        await self.on_stdout(line)
        if self._flush_logs():
            self._publish_bus()

    async def _ask_host(self, args, timeout):
        """Run ``pitr.sh <args>`` on the job's host, on a connection of its own.

        A terminal hook after a stop finds the run's connection closed and
        its directory removed, or there never was one (an executor built
        anew); one after a failure runs before the run removes its
        directory. Either way a new directory, the scripts uploaded to
        it, and everything removed once the host answered; the run's own
        directory is known again afterwards, for the run to remove.

        :param list args: the arguments of ``pitr.sh``
        :param int timeout: seconds the command may take
        :return: the command's ``CommandResult``
        :raise Exception: whatever the connection or the command raised
        """
        run_staging = (
            self._job_dir_path, self._job_dir_created,
            self._scripts_uploaded, self._private_uploads,
        )
        self._job_dir_path = None
        self._job_dir_created = False
        self._scripts_uploaded = False
        self._private_uploads = ()
        try:
            command = self.run_script("pitr.sh", args)
            async with self._host_record.get_transport() as transport:
                try:
                    await self._upload_scripts(transport)
                    return await transport.execute(
                        command, self._live_line, self._live_line, timeout=timeout,
                    )
                finally:
                    await self._discard_staging(transport)
        finally:
            (
                self._job_dir_path, self._job_dir_created,
                self._scripts_uploaded, self._private_uploads,
            ) = run_staging

    async def on_stdout(self, line):
        """Log *line*; on odoo's restart, confirm the instance running.

        A restart of the database stops odoo around it (``restart_db``)
        and says so once it started it again, whatever the step does
        next. Odoo's series is then gone for about a minute, which the
        metrics cron would read as a stop: the instance is confirmed
        running there and then, durably (``_persist``), and not when the
        job ends — the first base copy that follows a switch takes
        minutes, longer than the grace the confirmation opens.

        A row busy past the durable lock timeout leaves it unconfirmed,
        and the step goes on: the switch matters more than the badge.

        :param str line: a line of a step's output, stripped
        """
        await super().on_stdout(line)
        if line != _ODOO_RESTARTED:
            return
        inst = self._inst()
        try:
            self._persist(inst.sudo(), inst._running_confirmed_vals())
        except psycopg2.errors.LockNotAvailable:
            self._sys(
                f"⚠ Odoo of '{inst.name}' runs again, but the instance could "
                f"not be confirmed running: the panel may show it stopped "
                f"for up to two minutes."
            )


class PitrEnableExecutor(_PitrExecutor):
    """Install wal-g, switch archiving on and take the first base copy.

    The rebuild before it starts the database with archiving on and no
    command, which keeps every segment until a command works. The job
    settles that first (``pitr.sh settle``), and again on the host when
    it fails or is stopped before archiving works: no database is left
    keeping its log for nothing, and a failure holds no queue.
    """

    _job_type = "pitr_enable"

    def _settle_args(self):
        """``pitr.sh settle`` arguments, read from the instance now.

        The cluster whose archive is kept, when it archives with its own
        command: the one the panel has base copies of. ``-`` without a
        copy: its log restores nothing without a base before it, and is
        let go. A new cluster recorded by the switch (``_record_cluster``)
        has none.
        """
        inst = self._inst()
        d, user = self._common()
        known = inst.pitr_cluster_id if inst.pitr_last_base_at else None
        return ["settle", d, user, known or "-"]

    def get_commands(self):
        """Settle, install, enable (which starts the agent), first base copy.

        The base copy is a full one only when the cluster has none on its
        timeline: a changed objective does not upload the database again.

        The switch is the first step to use the destination's key: its
        upload test gives a segment 90 s to reach the archive, and a key
        the provider still refuses would fail it for a day. A key just
        issued is waited for right before it, for what is left when the
        step runs (``cloud.instance._backup_key_wait_seconds``); none in
        core.
        """
        inst = self._inst()
        d, user = self._common()
        return [
            (
                "Settle archiving",
                self.run_script("pitr.sh", self._settle_args()),
                {"stop_on_failure": True},
            ),
            (
                "Install wal-g",
                self.run_script("pitr.sh", [
                    "install", d, WALG_VERSION,
                    WALG_SHA256["amd64"], WALG_SHA256["aarch64"],
                ]),
                {"stop_on_failure": True},
            ),
            *backup_key_wait_steps(inst._backup_key_wait_seconds()),
            (
                "Switch archiving on",
                self.run_script("pitr.sh", [
                    "enable", d, user, inst._pitr_objective_minutes() * 60,
                ]),
                {"stop_on_failure": True},
            ),
            (
                # The daily copy's ``base-backup``, a full one here: minutes
                # or hours with a large database, apart on the server, in
                # the daily copy's scope (``_detached_scope``) (phase 3,
                # 12-nov-2026). ``IC_PITR_BASES`` comes last, in the tail
                # of its stdout the step keeps.
                "First base copy",
                self.run_script("pitr.sh", ["base-backup", d, user]),
                {"detached": True},
            ),
        ]

    def _detached_scope(self):
        """Return the daily base copy's scope: the step is the same copy.

        ``pitr.sh base-backup`` takes no lock of its own: holding the
        scope of ``pitr_base_backup`` keeps a daily copy of the instance
        and this one from running at once on its server, and lets the
        copy run beside a visible job's step of the instance, as the daily
        one does.

        :rtype: str
        """
        return f"{super()._detached_scope()}:{PitrBaseBackupExecutor._job_type}"

    async def on_success(self, results):
        """Archiving: record the cluster, the window, and say so."""
        self._record_archiving(results)
        self._pitr_resolve(ALERT_FAILING, ALERT_BASE_MISSING)
        self._sys("✓ Continuous recovery is on.")

    def _record_seen(self, results):
        """Record the cluster the switch read and the base copies listed."""
        out = _stdout(results)
        match = _CLUSTER_RE.search(out)
        if match:
            self._record_cluster(match.group(1))
        self._record_pitr_bases(out)

    def _record_archiving(self, results):
        """Record the cluster archiving now, its base copies, and 'ok'."""
        self._record_seen(results)
        self._inst().sudo().write({
            "pitr_state": "ok", "pitr_checked_at": fields.Datetime.now(),
        })

    async def on_failure(self, results, errors):
        """Archiving works with no base copy yet, or is settled on the host.

        Past «Switch archiving on», archiving works and only the first
        copy is missing. Before it, or when it failed, the host is asked
        to settle archiving again, after whatever the failed or stopped
        step left (a stop waited for its trap, ``transport.py``); the
        state and the alert follow its answer (``_judge_settled``). Also
        the path of a cancel (core's ``on_cancelled_running``) and of a
        run that never reached its steps (``on_abort``).

        :param dict results: what the steps answered, ``{}`` for none
        :param list errors: why it failed
        """
        self._log_errors(errors)
        inst = self._inst()
        if _ran(results, "Switch archiving on"):
            self._record_archiving(results)
            self._pitr_alert(
                ALERT_BASE_MISSING,
                _lt(
                    "Continuous recovery is on for '%(name)s', but its first base "
                    "copy failed: nothing can be restored until one is taken "
                    "(retried within the hour). See the job's log.",
                    name=inst.name,
                ),
            )
            return
        self._record_seen(results)
        answer, why = await self._settle()
        self._judge_settled(answer, why, "Switch archiving on" in results)

    async def _settle(self):
        """Ask the host to settle archiving, on a connection of its own.

        :return: ``(answer, why)``: ``parked``, ``kept`` or ``restoring``
            and ``""``, or None and what went wrong
        """
        self._sys(
            f"Asking the host to settle the archiving of "
            f"'{self._inst().name}'; waiting up to {SETTLE_TIMEOUT_S} s."
        )
        self._flush_logs()
        try:
            result = await self._ask_host(
                self._settle_args(), timeout=SETTLE_TIMEOUT_S,
            )
        except Exception as err:  # noqa: BLE001 — said, and alerted
            return None, f"{type(err).__name__}: {err}"
        answers = _SETTLED_RE.findall(result.stdout or "")
        if not answers:
            return None, f"exit {result.exit_status}, no answer"
        return answers[-1], ""

    def _judge_settled(self, answer, why, switched):
        """Set the state and raise the alert a settled switch on leaves.

        ``parked``: off, the database keeps no log, and the watch tries
        again in a day. ``kept``: the archive of the cluster the panel has
        copies of goes on; failing if this switch rewrote its command and
        the upload test failed, else as it was (``failed`` for a first
        switch, so the watch reads it), with a new objective not applied:
        the watch switches on and off only, so the alert says to retry. Anything else: the database may be
        keeping its log, critical even for a cancelled job; off if it was
        being switched on, else as it was.

        :param str answer: ``pitr.sh settle``'s answer, or None
        :param str why: what went wrong when there is no answer
        :param bool switched: whether «Switch archiving on» ran
        """
        inst = self._inst()
        state = inst.pitr_state or "off"
        if answer == "parked":
            inst.sudo().pitr_state = "off"
            self._sys("✓ The database keeps no log meanwhile.")
            self._pitr_alert(
                ALERT_FAILING,
                _lt(
                    "Continuous recovery could not be switched on for '%(name)s'; "
                    "the database keeps no log meanwhile, and it is retried in a "
                    "day. See the job's log.",
                    name=inst.name,
                ),
            )
        elif answer == "kept" and switched:
            inst.sudo().pitr_state = "failed"
            self._pitr_alert(
                ALERT_FAILING,
                _lt(
                    "Continuous recovery could not be switched on for '%(name)s': "
                    "its archiving is set but uploads nothing, and the database "
                    "keeps its log until it does; the watch keeps reading it. See "
                    "the job's log.",
                    name=inst.name,
                ),
                level="critical",
            )
        elif answer == "kept":
            if state == "enabling":
                inst.sudo().pitr_state = "failed"
            self._sys("The archiving the instance had goes on.")
            self._pitr_alert(
                ALERT_FAILING,
                _lt(
                    "Continuous recovery could not be switched on again for "
                    "'%(name)s': the archiving it had goes on as it was, and a new "
                    "objective was not applied: retry this job to apply it. See the"
                    " job's log.",
                    name=inst.name,
                ),
            )
        else:
            if state == "enabling":
                inst.sudo().pitr_state = "off"
            if answer == "restoring":
                why = _lt("a restore holds the instance")
            self._sys(f"✗ The host could not settle archiving: {self.env._(why)}.")
            self._pitr_alert(
                ALERT_FAILING,
                _lt(
                    "Continuous recovery could not be switched on for '%(name)s', "
                    "and the database may be keeping its log: check the host's disk"
                    " (%(why)s). See the job's log.",
                    name=inst.name, why=why,
                ),
                level="critical", even_if_cancelled=True,
            )

    async def on_abort(self, exc):
        """A run that never reached its steps failed like one that did."""
        await self.on_failure({}, [f"{type(exc).__name__}: {exc}"])


class PitrDisableExecutor(_PitrExecutor):
    """Switch archiving off and remove what continuous recovery added."""

    _job_type = "pitr_disable"

    def get_commands(self):
        """One step: ``pitr.sh disable``."""
        d, user = self._common()
        return [(
            "Switch archiving off",
            self.run_script("pitr.sh", ["disable", d, user]),
        )]

    async def on_success(self, results):
        """Off; the archive stays for the window, then ``pitr_purge`` goes.

        The purge date is fixed here, when archiving stopped
        (``cloud.instance._pitr_schedule_purge``), anew: a date left by a
        switch on that did not clear it would hold an old cutoff, and what
        was archived since would never go. Not when it was already off: a
        run on an instance waiting for its purge keeps the dates it has.
        The agent's changed server key goes too: nothing reaches the server
        any more to say it changed back (``pitr.sh disable`` drops its mark).
        """
        inst = self._inst()
        was_on = (inst.pitr_state or "off") != "off"
        inst.sudo().write({"pitr_state": "off"})
        self._pitr_resolve(
            ALERT_FAILING, ALERT_LAGGING, ALERT_BASE_MISSING,
            self.env["cloud.backup.backend"]._SFTP_HOST_KEY_ALERT_CODE,
        )
        inst._pitr_schedule_purge(again=was_on)
        if inst.pitr_purge_at:
            self._sys(
                "✓ Continuous recovery is off. The archive stays in the "
                "bucket until "
                f"{fields.Datetime.to_string(inst.pitr_purge_at)} UTC, then "
                "it is emptied; switched on again before then, it is kept."
            )
        else:
            self._sys("✓ Continuous recovery is off. Nothing was archived.")

    async def on_failure(self, results, errors):
        """Still on; tried again in a day (``_pitr_reconcile``)."""
        self._log_errors(errors)


class PitrPurgeExecutor(_PitrExecutor):
    """Empty the archive of an instance switched off once its date came.

    Not with the host's ``pitr.env``, which may be gone or hold another
    destination: the job uploads an environment of its own, 0600 in its
    directory (``_upload_private_files``), with the destination's
    credentials, the prefix last rendered (``_pitr_purge_target``) and
    the moment archiving stopped as ``PURGE_BEFORE``, and runs core's
    ``backup_purge_archived.sh``, the deletion every purge shares. A
    switch on that crossed it loses only what predates the switch off.
    Then the host's ``pitr.env`` goes, and the record forgets the archive
    (``_pitr_forget_archive``). Not the ``pitr.env`` of an instance wanted
    on again meanwhile, whose stack names it: the rebuild that switches it
    on from nothing writes it anew.

    Idempotent: a run again finds nothing before the cutoff (10, which
    goes on to the next step and is taken as done) and goes on to what is
    left. A job whose cutoff is no longer the instance's when it starts
    (switched on again, or off again since), one queued before the date,
    and one queued on a server the instance left since, touch nothing.
    """

    _job_type = "pitr_purge"
    #: Set once per run by ``_will_purge``: before_execute and
    #: get_commands decide alike.
    _purging = None

    def _before(self):
        """The cutoff the job was queued with (``pitr_off_at``), a string."""
        return (self.job.payload or {}).get("before") or ""

    def _will_purge(self):
        """Whether this run empties anything (``_pitr_purge_pending``).

        Not from a server the instance left (a move since it was queued):
        the ``pitr.env`` to remove is on the new one, and the watch queues
        the purge there.
        """
        if self._purging is None:
            before = self._before()
            inst = self._inst()
            self._purging = (
                bool(before) and self.job.host_id == inst.host_id
                and inst._pitr_purge_pending(before)
            )
        return self._purging

    def _env_path(self):
        """Remote path of the purge's environment, in the job's directory."""
        return self._job_path("pitr-purge.env")

    def _env_content(self):
        """The environment of the deletion program (``lib/purge_prefix.sh``).

        The variables core's archived purge gives it: ``DST``, the cutoff
        and the destination's credentials. The cutoff is the switch off,
        or the creation of an instance of the same name that took this
        one's prefix since, when earlier
        (``cloud.instance._backup_purge_before``): what that one archived
        there stays. When this one took the name of an archived instance
        that keeps its archive in the same prefix, the purge starts at
        this one's creation (``PURGE_SINCE``,
        ``cloud.instance._backup_purge_since``): what that one archived
        before stays for its own purge.

        On an SFTP destination (``DST=sftp://…``) no S3 keys: the program
        logs in with the key and trusted server key uploaded beside this
        file (``_sftp_files``), or with ``BACKEND_PASSWORD`` for a
        destination that logs in with a password, as the purge of an
        archived copy does.

        :rtype: str
        :raises ValueError: when a value would not stay on its line
            (``env_line``)
        :raises JobRefused: when the prefix would reach more than this
            instance's archive (``cloud.instance._backup_prefix_refusal``)
        """
        inst = self._inst()
        backend, prefix = inst._pitr_purge_target()
        refusal = inst._backup_prefix_refusal(prefix)
        if refusal:
            raise JobRefused(refusal)
        backend = backend.sudo()
        cutoff = inst._backup_purge_before(
            prefix, fields.Datetime.to_datetime(self._before()),
        )
        lines = [env_line("DST", prefix), env_line("PURGE_BEFORE", cutoff.isoformat())]
        since = inst._backup_purge_since(prefix)
        if since:
            lines.append(env_line("PURGE_SINCE", since))
        keys = backend._secrets_for_server(inst)
        if backend.backend_type == "sftp":
            if backend.sftp_auth_method == "password":
                lines.append(env_line("BACKEND_PASSWORD", keys.sftp_password))
            return "\n".join(lines) + "\n"
        if keys.access_key_id:
            lines.append(env_line("AWS_ACCESS_KEY_ID", keys.access_key_id))
        if keys.secret_access_key:
            lines.append(env_line("AWS_SECRET_ACCESS_KEY", keys.secret_access_key))
        if keys.endpoint_url:
            lines.append(env_line("AWS_ENDPOINT_URL", keys.endpoint_url))
        if backend.s3_region:
            lines.append(env_line("AWS_DEFAULT_REGION", backend.s3_region))
        return "\n".join(lines) + "\n"

    def _sftp_files(self):
        """The SFTP key and trusted server key the deletion logs in with.

        Core's, as for the purge of an archived copy
        (``purge_archived_executor.sftp_purge_files``): beside the
        environment, under the names ``backup_purge_archived.sh`` mounts,
        after the prefix is checked to be one instance's folder on the
        destination's server. Nothing on an S3 destination.

        :return: ``{remote path: content}``
        :rtype: dict
        :raise UserError: when the prefix is not on the destination's
            server, its key was never trusted, or the key or password
            cannot be read
        """
        inst = self._inst()
        backend, prefix = inst._pitr_purge_target()
        return sftp_purge_files(
            backend.sudo(), inst, [prefix], self._job_path,
        )

    async def before_execute(self, transport):
        """Put the environment on the host, owner-only; never in an argument.

        With the SFTP key files beside it on an SFTP destination.
        """
        if self._will_purge():
            await self._upload_private_files(
                transport,
                {self._env_path(): self._env_content(), **self._sftp_files()},
            )

    def get_commands(self):
        """The deletion, then the host's recovery credentials."""
        if not self._will_purge():
            return [(PURGE_IDLE_LABEL, "true")]
        image = (
            self.env["cloud.settings"].sudo()._get_system()
            ._archived_purge_image()
        )
        # 10, nothing left before the cutoff, is a run again: the
        # credentials' removal still runs (``_outcome_errors`` fails a run
        # that skipped a step).
        steps = [(
            PURGE_STEP_LABEL,
            self.run_script("backup_purge_archived.sh", [self._env_path(), image]),
            {"stop_on_failure": True, "continue_on": (PURGE_EMPTY_EXIT,)},
        )]
        if self._inst()._pitr_renders():
            return steps
        # The directory as every step names it (``~`` left to the shell);
        # one already gone has no credentials left to remove.
        forget = (
            f"if cd {self._inst_dir(self._inst())} 2>/dev/null; then"
            f" rm -f {ENV_FILE}; fi"
        )
        return [*steps, (PURGE_FORGET_LABEL, forget)]

    def parse_results(self, results):
        """An archive already empty before the cutoff (10) is done."""
        step = results.get(PURGE_STEP_LABEL) or {}
        if step.get("exit_status") == PURGE_EMPTY_EXIT:
            results = {**results, PURGE_STEP_LABEL: {**step, "exit_status": 0}}
        return super().parse_results(results)

    async def on_success(self, results):
        """Forget the archive; one wanted on again starts from nothing.

        Nothing switches it on while its purge runs (``_pitr_cancel_purge``
        leaves an archive past its date alone); the watch's next pass does
        it then (``_pitr_reconcile``).
        """
        inst = self._inst()
        if PURGE_IDLE_LABEL in results:
            self._sys(
                "Nothing emptied: continuous recovery was switched on again, "
                "or off again, since this purge was queued, its date has not "
                "come, or the instance moved to another server."
            )
            return
        self._pitr_resolve(ALERT_PURGE_FAILED)
        if inst._pitr_purge_pending(self._before()):
            inst._pitr_forget_archive()
        self._sys(
            f"✓ The continuous recovery archive of '{inst.name}', "
            f"switched off on {self._before()} UTC, is emptied."
        )

    async def on_failure(self, results, errors):
        """Say why; the watch tries again in a day.

        To the service provider when the destination is managed: only
        whoever runs that bucket can fix it.
        """
        self._log_errors(errors)
        inst = self._inst()
        backend, prefix = inst._pitr_purge_target()
        step = results.get(PURGE_STEP_LABEL) or {}
        status = step.get("exit_status")
        lang = self.env["cloud.alert"]._panel_lang()
        refusal = (
            inst.with_context(lang=lang)._backup_prefix_refusal(prefix)
            if prefix else ""
        )
        if not prefix:
            why = _lt("the instance has no backup destination to empty it from")
        elif refusal:
            why = refusal
        elif status in PURGE_FAILURES:
            why = PURGE_FAILURES[status]
        elif step and status in (0, PURGE_EMPTY_EXIT):
            why = _lt(
                "the archive was emptied, but %(file)s could not be removed "
                "from its server", file=ENV_FILE,
            )
        else:
            why = _lt("the job's log says why")
        managed = bool(backend and backend.sudo().managed_reservation_id)
        self._pitr_alert(
            ALERT_PURGE_FAILED,
            _lt(
                "The continuous recovery archive of '%(name)s', switched off on"
                " %(before)s UTC, could not be emptied at %(prefix)s: %(why)s. "
                "The panel tries again in a day (RB-23 §6).",
                name=inst.name, before=self._before(), prefix=prefix or '?', why=why,
            ),
            audience="provider" if managed else "fleet",
        )


    async def on_abort(self, exc):
        """A purge stopped before its step fails as one that ran did.

        A prefix refused (``_env_content``) or a value that would break
        its line: said in the job's log, with the alert.

        :param Exception exc: what stopped the run
        """
        await self.on_failure({}, [f"{type(exc).__name__}: {exc}"])


class PitrBaseBackupExecutor(_PitrExecutor):
    """The daily base copy, and what has left the window since."""

    _job_type = "pitr_base_backup"
    # Both steps read the stack's compose, which a deploy or a rebuild
    # rewrites in several steps, and the copy reads the database a restore
    # replaces: not while a visible job runs on the instance, the rest of
    # the chain that restored it included (3-dec-2026).
    _waits_for_instance_jobs = True

    def _cutoff(self):
        """The oldest moment the window still covers, as naive UTC."""
        return fields.Datetime.now() - timedelta(days=self._inst()._pitr_window_days())

    def get_commands(self):
        """Retention, old deletions and old clusters; then the base copy.

        The housekeeping first, attached: both steps read the compose
        seconds after the job found no visible job on the instance
        (``_waits_for_instance_jobs``), not after a copy of hours. Neither
        stops the other: a housekeeping that failed leaves the copy to run,
        and a copy that fails no longer keeps the housekeeping from running
        (3-dec-2026; it used to come after the copy, which stopped the job
        when it failed).
        """
        d, user = self._common()
        cutoff = self._cutoff()
        # Full after a restore (payload): the newest copy is ahead of the
        # restored database, and a delta cannot build on it.
        kind = "full" if (self.job.payload or {}).get("full") else "delta"
        return [
            (
                HOUSEKEEP_LABEL,
                self.run_script("pitr.sh", [
                    "housekeep", d, user,
                    cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    cutoff.strftime("%Y-%m-%d"),
                    *self._expired_clusters(cutoff),
                ]),
            ),
            (
                # Minutes or hours with a large database: apart on the
                # server, in a scope of its own (a hidden job), so a
                # rebuild of the instance never waits for it (phase 3,
                # 12-nov-2026). The copy waits, before it starts, for a
                # visible job running on the instance
                # (``_waits_for_instance_jobs``, 3-dec-2026); one that
                # starts after it runs beside it. ``IC_PITR_BASES`` comes
                # last, in the tail of its stdout the step keeps.
                BASE_COPY_LABEL,
                self.run_script("pitr.sh", ["base-backup", d, user, kind]),
                {"stop_on_failure": True, "detached": True},
            ),
        ]

    def _expired_clusters(self, cutoff):
        """Previous clusters whose last moment is out of the window.

        Never the one archiving now, whatever the history says.
        """
        inst = self._inst()
        expired = []
        for entry in inst.pitr_previous_clusters or []:
            cluster = str(entry.get("id", ""))
            until = fields.Datetime.to_datetime(entry.get("until"))
            if (
                until and until < cutoff and cluster.isdigit()
                and cluster != inst.pitr_cluster_id
            ):
                expired.append(cluster)
        return expired

    def _record(self, results):
        """Record the window and forget the clusters that were purged.

        Both steps list the cluster's base copies as they end; the copy's
        listing, taken after the housekeeping and the new copy, is the
        window, and the housekeeping's stands when the copy printed none.
        Read in that order whatever order *results* holds them in.
        """
        inst = self._inst()
        out = _stdout(results)
        self._record_pitr_bases("\n".join(
            (results.get(label) or {}).get("stdout") or ""
            for label in (HOUSEKEEP_LABEL, BASE_COPY_LABEL)
        ))
        purged = set(_PURGED_RE.findall(out))
        if purged:
            inst.sudo().pitr_previous_clusters = [
                e for e in (inst.pitr_previous_clusters or [])
                if str(e.get("id")) not in purged
            ]
        if _ran(results, BASE_COPY_LABEL):
            self._pitr_resolve(ALERT_BASE_MISSING)

    async def on_success(self, results):
        """Record what the copy and the housekeeping did."""
        self._record(results)

    async def on_failure(self, results, errors):
        """Record what did happen; the watch says so if copies stop."""
        self._log_errors(errors)
        self._record(results)


class PitrStatusExecutor(_PitrExecutor):
    """Read the archiver and the agent; tell the panel how far behind.

    On an SFTP destination the agent also marks when rclone found the
    server presenting another key than the trusted one (``hostkey=bad``):
    the instance is failing, and core's alert of a changed server key
    (``backup_sftp_host_key_changed``) is raised on it, until a reading
    finds the agent reaching the server again (``hostkey=ok``). wal-g only
    sees the gateway's ``NoSuchBucket`` then; the mark is what says why.
    """

    _job_type = "pitr_status"
    # It reads the archiver through the stack's compose, which a deploy or
    # a rebuild rewrites, and a restore stops: a reading then judges a
    # stack half way through and writes what it saw.
    _waits_for_instance_jobs = True

    def get_commands(self):
        """One reading."""
        d, user = self._common()
        return [(
            "Read the archiver",
            self.run_script("pitr.sh", ["status", d, user]),
        )]

    async def on_success(self, results):
        """Judge the reading: off, failing, behind, or fine."""
        inst = self._inst()
        status = parse_status(_stdout(results))
        if not status:
            return
        restore = {
            k.removeprefix("restore_"): v for k, v in status.items()
            if k.startswith("restore_")
        }
        if restore.get("state") in ("done", "db-only") and (
            # A restore that outlived the jobs that followed it.
            inst._pitr_record_restore(restore)
        ):
            self._follow_up_restore(inst)
            self._judge_modules(restore)
            keep_admin_password_answer(inst, restore, self.job)
        if status.get("restoring") == "lost":
            self._pitr_alert(
                ALERT_FAILING,
                _lt(
                    "A restore of '%(name)s' (job %(job)s) stopped without "
                    "finishing: its process is gone and its lock is left. The "
                    "instance may be stopped. Check .walg/restore/log on its host, "
                    "then remove .walg/restore/lock there.",
                    name=inst.name, job=status.get('job'),
                ),
                level="critical",
            )
            return
        if status.get("restoring") == "1":
            return
        now = fields.Datetime.now()
        minutes = inst._pitr_objective_minutes()
        vals = {"pitr_checked_at": now}
        last = int(status.get("last_archived") or 0)
        if last:
            vals["pitr_last_archived_at"] = datetime.fromtimestamp(
                last, tz=timezone.utc,
            ).replace(tzinfo=None)
        failed = int(status.get("failed") or 0)
        vals["pitr_failed_count"] = failed
        pending = int(status.get("pending") or 0)
        oldest = int(status.get("oldest_pending") or 0)
        last_failed = int(status.get("last_failed") or 0)
        cluster = status.get("cluster")
        host_now = int(status.get("now") or 0)
        fs_ok = int(status.get("fs_ok") or 0)
        fs_behind = host_now - fs_ok if host_now and fs_ok else 0
        # Archiving for a day and not one filestore copy done yet.
        fs_never = not fs_ok and bool(
            inst.pitr_oldest_base_at
            and inst.pitr_oldest_base_at < now - timedelta(days=1)
        )

        hostkey = status.get("hostkey")
        if hostkey == "ok":
            self._resolve_host_key_changed()
        if status.get("mode") != "on" or (
            inst.pitr_cluster_id and cluster and cluster != inst.pitr_cluster_id
        ):
            # A new cluster, or one whose settings were lost: switched
            # on again by the watch (once a day at most), or by hand on
            # a stack the panel does not render.
            vals["pitr_state"] = "failed" if inst.pitr_stack_external else "off"
            self._pitr_alert(
                ALERT_FAILING,
                _lt(
                    "'%(name)s' is not archiving its database: continuous recovery "
                    "has nothing new since %(since)s.",
                    name=inst.name,
                    since=inst.pitr_last_archived_at or _lt("it was switched on"),
                ),
                level="critical",
            )
        elif hostkey == "bad":
            vals["pitr_state"] = "failed"
            self._raise_host_key_changed()
        elif status.get("agent") == "0":
            vals["pitr_state"] = "failed"
            self._pitr_alert(
                ALERT_FAILING,
                _lt(
                    "The continuous recovery agent of '%(name)s' is not running: "
                    "neither its database's log nor its new files reach the "
                    "archive.",
                    name=inst.name,
                ),
                level="critical",
            )
        elif pending and last_failed > last:
            vals["pitr_state"] = "failed"
            self._pitr_alert(
                ALERT_FAILING,
                _lt(
                    "'%(name)s' cannot upload its database log (%(failed)s "
                    "failures, %(pending)s segment(s) waiting). See the pitr "
                    "container's log.",
                    name=inst.name, failed=failed, pending=pending,
                ),
                level="critical",
            )
        elif (
            oldest > 3 * minutes * 60 or fs_behind > 3 * minutes * 60 + 600
            or fs_never
        ):
            vals["pitr_state"] = "lagging"
            if oldest > 3 * minutes * 60:
                what = _lt("its database log by %s min", oldest // 60)
            elif fs_never:
                what = _lt("its files, none of which was copied yet")
            else:
                what = _lt("its new files by %s min", fs_behind // 60)
            self._pitr_alert(
                ALERT_LAGGING,
                _lt(
                    "'%(name)s' is behind archiving %(what)s (objective: "
                    "%(minutes)s min).",
                    name=inst.name, what=what, minutes=minutes,
                ),
            )
            self._pitr_resolve(ALERT_FAILING)
        else:
            vals["pitr_state"] = "ok"
            self._pitr_resolve(ALERT_FAILING, ALERT_LAGGING)
        base = inst.pitr_last_base_at
        if not base:
            self._pitr_alert(
                ALERT_BASE_MISSING,
                _lt(
                    "'%(name)s' archives its log but has no base copy yet: nothing "
                    "can be restored until one is taken.",
                    name=inst.name,
                ),
            )
        elif base < now - timedelta(hours=36):
            self._pitr_alert(
                ALERT_BASE_MISSING,
                _lt(
                    "The last base copy of '%(name)s' is from %(base)s UTC: a "
                    "restore replays more log every day it is missing.",
                    name=inst.name, base=base,
                ),
            )
        inst.sudo().write(vals)


    def _host_key_alert_code(self):
        """Core's alert code of an SFTP server presenting another key."""
        return self.env["cloud.backup.backend"]._SFTP_HOST_KEY_ALERT_CODE

    def _raise_host_key_changed(self):
        """Raise the changed server key on the instance, from the agent's mark.

        On the instance, apart from the destination's own alert (core's,
        raised when the panel reads another key): this one goes when this
        instance's agent reaches the server again, which needs its rebuild
        once the key is trusted anew, since the rebuild writes the trusted
        key to its server.
        """
        inst = self._inst()
        backend = inst.effective_backup_backend
        self.env["cloud.alert"].raise_alert(
            self._host_key_alert_code(),
            _lt(
                "Continuous recovery of '%(name)s' cannot reach its archive: "
                "the SFTP server of the backup destination '%(backend)s' "
                "presents another key than the one trusted for it. Nothing is "
                "archived meanwhile; the database keeps its log until it is. "
                "Read the server's key on the destination's page, compare it "
                "with the one your provider shows and trust it, then rebuild "
                "the instance.",
                name=inst.name, backend=backend.name,
            ),
            level="critical", instance=inst,
            payload={"backup_backend_id": backend.id},
        )

    def _resolve_host_key_changed(self):
        """The agent reaches the SFTP server again: close the instance's alert."""
        self.env["cloud.alert"].resolve_alert(
            self._host_key_alert_code(), instance=self._inst(),
        )


class PitrRestoreExecutor(_PitrExecutor):
    """Restore the database to a moment, and the filestore with it.

    The restore itself runs on the host, on its own (``pitr.sh
    restore-start``): it stops the instance for as long as it takes, which
    can be longer than one job may run. This job starts it and follows
    it; when it runs out of time, a job of the same type (payload
    ``follow``) takes over, so the instance stays busy until it ends.
    """

    _job_type = "pitr_restore"
    #: ``on_abort`` decides with them whether the restore may run on the
    #: host: an attempt that takes the job up after a park, which calls
    #: no ``before_execute``, has them from the checkpoint.
    _carried = ("_plan", "_rejoined", "_probed")

    #: Set by ``before_execute``: the base copy and timeline to start from.
    _plan = None
    #: Set by ``before_execute``: this job's restore already runs, or ran,
    #: on the host (the job is running again), so it only follows it.
    _rejoined = False
    #: Set by ``before_execute`` once the host said no restore of this job
    #: is there. Unset with no plan, the run never learnt whether one was
    #: started: an executor built anew for a lost job
    #: (``JobWorkerLost``), or a run whose question to the host failed.
    _probed = False

    def on_never_run(self):
        """Say, when the backup taken first failed, why nothing was restored.

        ``action_pitr_restore`` chains a ``backup_create`` before it; the
        line names it, gives its error and says the data is as it was
        (``failed_backup_note``).
        """
        note = failed_backup_note(self.job)
        if note:
            self.env["cloud.job.log.chunk"].sudo().create({
                "job_id": self.job.id, "content": note, "source": "system",
            })

    def _target(self):
        """The payload's target, checked (naive UTC)."""
        raw = (self.job.payload or {}).get("target") or ""
        return self._inst()._pitr_parse_target(raw)

    def _followed(self):
        """The job whose restore this one follows: its own, or the payload's."""
        return int((self.job.payload or {}).get("follow") or self.job.id)

    async def before_execute(self, transport):
        """Pick the base copy and timeline that serve the target.

        First asks the host whether this job's restore is already there:
        queue_job runs a job that died once more, and its restore may be
        under way with the database stopped (where listing the copies
        would fail) or done. A restore that is not refuses to start over
        what a rebuild left unapplied (``_refuse_unapplied_rebuild``).

        :raise ValueError: when no base copy does
        :raise UnappliedRebuild: over a rebuild left unapplied
        """
        if (self.job.payload or {}).get("follow"):
            return
        inst = self._inst()
        target = self._target()
        d, user = self._common()
        probe = self.run_script("pitr.sh", ["restore-wait", d, self.job.id, 0])
        await self._upload_scripts(transport)
        known = parse_restore((await transport.run(probe, timeout=120)).stdout)
        if known.get("state") not in (None, "lost"):
            self._rejoined = True
            self._sys("This job's restore is already on the host: following it.")
            return
        # A lock of its own with no process is a restore of this job that
        # was lost: not "nothing there".
        self._probed = known.get("lock") != str(self.job.id)
        # A restore not started yet: before it stops anything, as its
        # update and its ``up`` would use what a rebuild left unapplied on
        # the server (#96). One already under way is followed above.
        await self._refuse_unapplied_rebuild(transport, d, "restoring it")
        command = self.run_script("pitr.sh", ["list", d, user])
        result = await transport.run(command, timeout=300)
        cluster, bases = parse_bases(result.stdout)
        if not cluster:
            raise ValueError(f"Could not list the base copies of '{inst.name}'.")
        switches = [
            s for s in inst.pitr_timelines or [] if s.get("cluster") == cluster
        ]
        chosen, timeline = choose_base(bases, target, switches)
        if not chosen:
            raise ValueError(
                f"No base copy of '{inst.name}' serves {target} UTC yet: "
                f"the first one after a restore is taken right after it."
            )
        self._plan = {
            "cluster": cluster,
            "backup": chosen["backup_name"],
            "timeline": timeline,
        }
        self._sys(
            f"Restoring '{inst.name}' to {target} UTC from base copy "
            f"{chosen['backup_name']} ({chosen['finish_time']} UTC), "
            f"timeline {timeline}."
        )
        if inst.auto_update:
            self._say_update_target(inst)
        # From here the database may be replaced: the instance is to be
        # checked until a closing of the restore keeps what its check
        # found (``keep_admin_password_answer``), whichever job closes it.
        # Durable, as the restore outlives this job on the host.
        self._persist(inst.sudo(), {"admin_password_state": False})

    def get_commands(self):
        """Start the restore on the host (unless following one), then wait.

        The restored database has its modules updated to the code the
        instance runs, on the host once its files are back and before
        Odoo starts, when the instance updates them on a rebuild
        (``auto_update``).

        :raise ValueError: when no base copy was chosen
        """
        d, user = self._common()
        # Up to ``RESTORE_WAIT_S``: apart on the server, so a request cut
        # at 900 s (Odoo.sh) does not cut it, the job parking meanwhile
        # (phase 3, 12-nov-2026). Its ``IC_PITR_RESTORE`` line comes last,
        # in the tail of its stdout the step keeps. The restore itself runs
        # in a session of its own (``restore-start``): stopping the wait
        # never stops it.
        wait = (
            "Wait for the restore",
            self.run_script("pitr.sh", [
                "restore-wait", d, self._followed(), RESTORE_WAIT_S,
            ]),
            {"detached": True},
        )
        if (self.job.payload or {}).get("follow") or self._rejoined:
            return [wait]
        if not self._plan:
            raise ValueError("No base copy was chosen for the restore.")
        inst = self._inst()
        target = self._target()
        return [
            (
                "Start the restore",
                self.run_script("pitr.sh", [
                    "restore-start", d, user, self.job.id,
                    self._plan["cluster"], self._plan["backup"],
                    self._plan["timeline"],
                    target.strftime("%Y-%m-%d %H:%M:%S") + "+00",
                    target.strftime("%Y-%m-%d"),
                    inst.postgres_dbname or "prod",
                    1 if inst.auto_update else 0,
                ]),
                {"stop_on_failure": True},
            ),
            wait,
        ]

    def _restored(self, result):
        """The database is restored: record its timeline, copy it at once.

        Then the addons hear of it, as after any restore (``pitr``): the
        database is the one of a moment before, files restored or not.
        The watch may have recorded it first, and followed it up then. One
        that cannot be recorded (its timeline unread) is followed up here
        all the same: the watch, which cannot record it either, never does.
        Whether its modules were updated is said either way
        (``_judge_modules``), and what the check of Odoo's default admin
        password found (``admin``) is kept: without an answer the
        instance is checked again once it runs. A watch that recorded the
        restore first kept it then, and told a change: it is not kept a
        second time.

        :param dict result: the restore's ``IC_PITR_RESTORE`` fields
        """
        inst = self._inst()
        recorded = inst._pitr_record_restore(result)
        inst.sudo().write({
            "pitr_state": "ok", "status": "ok", **inst._running_confirmed_vals(),
        })
        if recorded is not False:
            keep_admin_password_answer(inst, result, self.job)
            self._follow_up_restore(inst)
        self._judge_modules(result)

    def _follow_on(self, reached=True):
        """Hand the restore, still running, to a job of the same type.

        While the host says its process runs, it is followed for as long
        as it takes: no job holding the instance would let a rebuild start
        a second database on the same data. One that cannot be reached is
        given up after a few jobs.

        :param bool reached: whether this job heard from the host
        :return: whether a job took it over
        """
        payload = dict(self.job.payload or {})
        rounds = int(payload.get("round") or 0) + 1
        missed = 0 if reached else int(payload.get("missed") or 0) + 1
        if missed > RESTORE_UNREACHABLE_MAX:
            return False
        if rounds == RESTORE_FOLLOW_MAX:
            inst = self._inst()
            self._pitr_alert(
                ALERT_FAILING,
                _lt(
                    "The restore of '%(name)s' has been running for hours; it is "
                    "still followed. Its host's .walg/restore/log names the step it"
                    " is in: an update of its modules, the last one, is cut after "
                    "an hour and the instance started. Do not touch the instance "
                    "meanwhile.",
                    name=inst.name,
                ),
            )
        payload |= {"follow": self._followed(), "round": rounds, "missed": missed}
        inst = self._inst()
        # With ``sudo``: a restore asked for without superuser rights runs
        # without them, and follows itself for hours.
        self.env["cloud.job"].sudo().enqueue(
            inst.host_id.id, inst.id, "pitr_restore",
            payload=payload, bypass_running_check=True,
        )
        return True

    async def on_success(self, results):
        """Restored, or still restoring and followed by the next job."""
        inst = self._inst()
        result = parse_restore(_stdout(results))
        if result.get("state") == "running":
            self._follow_on()
            self._sys("The restore goes on on the host; the next job follows it.")
            return
        self._restored(result)
        self._pitr_resolve(ALERT_FAILING)
        if result.get("cancelled") == "1":
            self._sys(
                "The cancel came once the restored database was up: the "
                "restore had already been applied, and went on to the end."
            )
        self._sys(f"✓ '{inst.name}' restored to {self._target()} UTC.")

    async def on_failure(self, results, errors):
        """Say what state the instance was left in, which the host recorded.

        A restore a person cancelled and the host put back (``cancelled=1``)
        ended as asked: its database is as it was, and no alert is raised.
        """
        self._log_errors(errors)
        inst = self._inst()
        result = parse_restore(_stdout(results))
        state = result.get("state")
        when = self._target()
        if state == "failed" and result.get("cancelled") == "1":
            inst.sudo().write(inst._running_confirmed_vals())
            self._sys(
                f"✓ The restore of '{inst.name}' was cancelled at "
                f"'{result.get('stopped_at', '?')}' and undone: its database "
                f"is as it was and it runs again."
            )
            self._pitr_resolve(ALERT_FAILING)
            return
        if state == "db-only":
            self._restored(result)
            message = _lt(
                "'%(name)s' was restored to %(when)s UTC, but not its files: "
                "attachments may be missing. See the job's log.",
                name=inst.name, when=when,
            )
        elif state == "failed":
            # The script's ``finish`` brings the stack up whatever
            # happened: a stop the metrics cron reads now is the restart.
            # A failure after the promotion checked the database it
            # promoted (``admin=``).
            inst.sudo().write(inst._running_confirmed_vals())
            keep_admin_password_answer(inst, result, self.job)
            message = _lt(
                "Restoring '%(name)s' to %(when)s UTC failed at '%(step)s'. Its "
                "database is as it was and it runs again. See the job's log.",
                name=inst.name, when=when, step=result.get("stopped_at", "?"),
            )
        elif not result and not _ran(results, "Start the restore"):
            message = _lt(
                "The restore of '%(name)s' to %(when)s UTC could not start; "
                "nothing was changed. See the job's log.",
                name=inst.name, when=when,
            )
        else:
            message = _lt(
                "Restoring '%(name)s' to %(when)s UTC ended in an unknown state "
                "(%(state)s): check .walg/restore/log on its host. The instance "
                "may be stopped.",
                name=inst.name, when=when, state=state or _lt("no answer"),
            )
        self._pitr_alert(ALERT_FAILING, message, level="critical")

    def _in_own_run(self):
        """Whether a hook runs inside the job's own run (``run``).

        Not for an executor built anew by the reconciliation of lost jobs
        (``cloud.job._cron_reconcile_lost_jobs``), nor for a job closed
        before its attempt began (``cloud.job._close_stopped_before_run``):
        both call the hook through ``asyncio.run``, outside ``run``'s loop.

        :rtype: bool
        """
        return self._loop is not None

    def _cancel_wait_in_run(self):
        """Return how long a cancel in the job's run waits on the host, in s.

        ``CANCEL_WAIT_S``, cut so that it and ``CANCEL_SSH_MARGIN_S`` fit in
        what a step run in the request may last
        (``attached_step_limit_seconds``, 0.4 of the server's
        ``limit_time_real``): the stop may come at the end of the attempt's
        budget. Never below ``CANCEL_WAIT_OUTSIDE_RUN_S``; the whole wait
        on a server without a limit. A cancel the host has not finished
        within it is followed by the next job.

        :rtype: int
        """
        limit = attached_step_limit_seconds({
            "limit_time_real": self.env["cloud.job"]._server_limit_time_real(),
        })
        if limit <= 0:
            return CANCEL_WAIT_S
        return max(
            CANCEL_WAIT_OUTSIDE_RUN_S,
            min(CANCEL_WAIT_S, limit - CANCEL_SSH_MARGIN_S),
        )

    async def on_cancelled_running(self, results, exc):
        """Stop the restore on the host and wait for it to put back what it did.

        Always asked of the host, whatever the run reached: the restore
        runs there on its own, and an executor built anew (the
        reconciliation, a job stopped before its attempt) knows nothing of
        the run that started it. ``restore-cancel`` sends the restore's
        process a TERM, which stops the phase it is in and puts the
        previous data back, and waits for its result; it answers ``none``
        when nothing of this job's started, and asks again of a restore it
        already stopped. From the promotion of the restored database the
        restore goes on to the end instead (``done``).

        The hook holds the job's queue while it waits (``_scope_busy``
        counts a cancelled job whose queue.job runs, or was found dead
        until the reconciliation closes the job). One the host has not
        finished undoing within the wait, or that could not be asked, is
        handed to a job of the same type, which follows it to its end
        (``_follow_on``). Alerts are raised again, for what the stop left
        (``ic_job_cancelled``).

        :param results: what the steps answered, or None before them
        :param JobCancelled exc: the stop
        """
        self._sys(f"✗ {CANCELLED_WHILE_RUNNING}")
        self.job = self.job.with_context(ic_job_cancelled=False)
        self.env = self.job.env
        inst = self._inst()
        d, _user = self._common()
        wait = (
            self._cancel_wait_in_run() if self._in_own_run()
            else CANCEL_WAIT_OUTSIDE_RUN_S
        )
        self._sys(
            f"Asking the host to stop the restore of '{inst.name}' and put "
            f"back what it changed; waiting up to {wait} s."
        )
        self._flush_logs()
        try:
            answer = await self._ask_host(
                ["restore-cancel", d, self._followed(), wait],
                timeout=wait + CANCEL_SSH_MARGIN_S,
            )
        except Exception as err:  # noqa: BLE001 — said, and followed
            self._cancel_unanswered(f"{type(err).__name__}: {err}")
            return
        result = parse_restore(answer.stdout)
        if not result.get("state"):
            self._cancel_unanswered(f"exit {answer.exit_status}, no answer")
            return
        self._judge_cancel(result)

    def _cancel_unanswered(self, why):
        """The host could not be told to stop the restore, or did not answer.

        Whether it got the stop is unknown: the next job follows the
        restore to its end, and the alert says not to touch the instance.

        :param str why: what went wrong, for the log
        """
        inst = self._inst()
        self._sys(f"✗ The host could not be told to stop the restore: {why}.")
        followed = self._follow_on(reached=False)
        self._pitr_alert(
            ALERT_FAILING,
            _lt(
                "The restore of '%(name)s' was cancelled, but its host could "
                "not be asked to stop it: it may still be running%(followed)s. "
                "Check .walg/restore/log there before touching the instance.",
                name=inst.name, followed=_lt(", and the next job follows it") if followed else "",
            ),
            level="critical",
        )

    def _judge_cancel(self, result):
        """Record how a cancelled restore ended on the host, and say so.

        :param dict result: the ``IC_PITR_RESTORE`` fields of
            ``restore-cancel``
        """
        inst = self._inst()
        state = result.get("state")
        when = self._target()
        if state == "failed":
            # ``finish`` started the stack again: a stop the metrics cron
            # reads now is the restart.
            inst.sudo().write(inst._running_confirmed_vals())
            self._pitr_resolve(ALERT_FAILING)
            if result.get("cancelled") == "1":
                self._sys(
                    f"✓ The restore was stopped at "
                    f"'{result.get('stopped_at', '?')}' and undone: the "
                    f"database of '{inst.name}' is as it was before it, and "
                    f"the instance runs again."
                )
            else:
                self._sys(
                    f"The restore had already failed at "
                    f"'{result.get('stopped_at', '?')}' on its own: the "
                    f"database of '{inst.name}' is as it was, and the "
                    f"instance runs again."
                )
        elif state == "none":
            self._sys("The restore had not started on the host: nothing changed.")
            if result.get("held_by"):
                self._sys(
                    f"Another restore (job {result['held_by']}) holds the "
                    f"instance there, and goes on."
                )
        elif state == "done":
            self._restored(result)
            self._pitr_resolve(ALERT_FAILING)
            self._sys(
                f"The restore had already been applied when the cancel came: "
                f"'{inst.name}' is restored to {when} UTC, its files with it."
            )
        elif state == "db-only":
            self._restored(result)
            self._sys("The restore had already been applied when the cancel came.")
            self._pitr_alert(
                ALERT_FAILING,
                _lt(
                    "'%(name)s' was restored to %(when)s UTC before its cancel "
                    "came, but not its files: attachments may be missing. See the "
                    "job's log.",
                    name=inst.name, when=when,
                ),
                level="critical",
            )
        elif state == "running" and result.get("phase") == "update":
            # Past the promotion: the restored database stays, and its
            # update runs to its end or to its time limit (``pitr.sh``).
            self._follow_on()
            self._sys(
                "The restored database is already in place and its modules "
                "are being updated: the cancel cannot undo it. The next job "
                "follows the restore to its end."
            )
            self._pitr_alert(
                ALERT_FAILING,
                _lt(
                    "The restore of '%(name)s' was cancelled after its database "
                    "replaced the previous one, which cannot be undone: its modules"
                    " are being updated on its host, for an hour at most, and the "
                    "instance starts then. A job follows it to its end. Do not "
                    "touch the instance meanwhile.",
                    name=inst.name,
                ),
            )
        elif state == "running":
            self._follow_on()
            self._sys(
                "The host is still undoing the restore; the next job follows "
                "it to its end."
            )
            self._pitr_alert(
                ALERT_FAILING,
                _lt(
                    "The cancelled restore of '%(name)s' is still being undone on "
                    "its host; a job follows it to its end. Do not touch the "
                    "instance meanwhile.",
                    name=inst.name,
                ),
            )
        elif state == "lost":
            self._pitr_alert(
                ALERT_FAILING,
                _lt(
                    "The cancelled restore of '%(name)s' stopped without finishing:"
                    " its process is gone and its lock is left. The instance may be"
                    " stopped. Check .walg/restore/log on its host, then remove "
                    ".walg/restore/lock there.",
                    name=inst.name,
                ),
                level="critical",
            )
        else:
            # ``failed-unknown``: the previous data could not be put back.
            self._pitr_alert(
                ALERT_FAILING,
                _lt(
                    "The cancelled restore of '%(name)s' ended in an unknown state "
                    "(%(state)s): the previous data could not be put back. Do not "
                    "touch the instance: read .walg/restore/log on its host, and "
                    "look for .pre-pitr-* and .pitr-failed-* in its database's data"
                    " directory, which hold the data from before the restore and "
                    "the restored copy.",
                    name=inst.name, state=state,
                ),
                level="critical",
            )

    async def on_abort(self, exc):
        """No base copy, or the job stopped while following the restore.

        Before anything started (no plan, not following, the host said
        nothing of this job was there) nothing changed. Otherwise the
        restore may still be running on the host: another job follows it,
        or the alert says to look.

        An executor that never asked the host — built anew for a job whose
        worker died (``JobWorkerLost``), or whose question failed — asks it
        now (``_abort_unknown``).
        """
        self._sys(f"✗ {type(exc).__name__}: {exc}")
        following = (self.job.payload or {}).get("follow") or self._rejoined
        if not (self._plan or following):
            if not self._probed:
                await self._abort_unknown()
            return
        inst = self._inst()
        if self._follow_on(reached=False):
            self._sys("The restore may go on on the host; the next job follows it.")
            return
        self._pitr_alert(
            ALERT_FAILING,
            _lt(
                "The job following the restore of '%(name)s' stopped "
                "(%(error)s). It may still be running on the host: check "
                ".walg/restore/log there before touching the instance.",
                name=inst.name, error=type(exc).__name__,
            ),
            level="critical",
        )

    async def _abort_unknown(self):
        """Ask the host what became of this job's restore, and act on it.

        For a job that ended without knowing whether its restore started:
        one still running is followed by the next job, one that ended is
        recorded as a wait for it would have, and nothing is done when no
        restore of this job is there. A host that cannot be asked leaves
        the restore to the next job, which gives it up in the end.
        """
        d, _user = self._common()
        try:
            answer = await self._ask_host(
                ["restore-wait", d, self._followed(), 0], timeout=120,
            )
        except Exception as err:  # noqa: BLE001 — said, and followed
            self._sys(
                f"✗ The host could not be asked whether this job's restore "
                f"started: {type(err).__name__}: {err}."
            )
            if self._follow_on(reached=False):
                self._sys("The restore may go on on the host; the next job follows it.")
            return
        result = parse_restore(answer.stdout)
        state = result.get("state")
        if not state:
            self._sys(
                f"✗ The host gave no answer about this job's restore "
                f"(exit {answer.exit_status})."
            )
            if self._follow_on(reached=False):
                self._sys("The restore may go on on the host; the next job follows it.")
        elif state == "running":
            self._follow_on()
            self._sys("This job's restore goes on on the host; the next job follows it.")
        elif state == "lost" and result.get("lock") != str(self._followed()):
            self._sys("No restore of this job is on the host: nothing changed.")
        else:
            results = {"Wait for the restore": {
                "stdout": answer.stdout, "exit_status": answer.exit_status,
            }}
            if answer.exit_status == 0:
                await self.on_success(results)
            else:
                await self.on_failure(results, [])
